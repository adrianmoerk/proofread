"""Main Windows entrypoint for proofread.exe: tray icon, hotkeys, local server, review popup."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import queue
import sys
import threading
import time
from typing import Callable

from ..client import ProofreadClientError, proofread_with_fallback
from ..config import ConfigError, ProofreadConfig, config_path, load_config
from ..dictionary import default_dictionary_path
from ..popup import can_apply_unseen, preset_loaders
from ..review import Checked, LoadTask, check_loader, format_meta, plan_for
from .llm_manager import LocalLLMManager, write_windows_config
from .win32 import (
    MOD_ALT,
    MOD_CONTROL,
    MOD_NOREPEAT,
    MOD_SHIFT,
    TrayMenuItem,
    Win32TrayAndHotkeys,
    WinWindow,
    WindowsClipboard,
    create_single_instance_mutex,
    enable_dpi_awareness,
    focus_window,
    get_foreground_window,
    make_default_ico_bytes,
    send_ctrl_key,
    wait_modifiers_released,
)

# Hotkey IDs
HK_SELECTION = 1  # Ctrl+Alt+P
HK_FIELD = 2  # Ctrl+Alt+Shift+P
HK_QUICK = 3  # Ctrl+Alt+Q

# Tray menu command IDs
CMD_CHECK_CLIPBOARD = 100
CMD_TOGGLE_SERVER = 101
CMD_TOGGLE_PASTE_MODE = 102
CMD_SETUP = 103
CMD_OPEN_CONFIG = 104
CMD_OPEN_DICT = 105
CMD_QUIT = 199


@dataclass(frozen=True)
class _CapturedText:
    text: str
    replace: bool
    previous_clipboard: str | None
    window: WinWindow
    notice: str = ""


def _ensure_icon_file(data_dir: Path) -> Path:
    icon = data_dir / "proofread.ico"
    data_dir.mkdir(parents=True, exist_ok=True)
    if not icon.is_file():
        icon.write_bytes(make_default_ico_bytes())
    return icon


def _uses_local_manager(cfg: ProofreadConfig, manager: LocalLLMManager) -> bool:
    expected_url = f"http://127.0.0.1:{manager.port}/v1"
    return any(ep.base_url.rstrip("/") == expected_url for ep in cfg.endpoints)


class WindowsProofreadApp:
    """Coordinates the tray icon, global hotkeys, local llama-server, and review popup."""

    def __init__(self) -> None:
        self.manager = LocalLLMManager()
        self.clipboard = WindowsClipboard()
        self.icon_path = _ensure_icon_file(self.manager.data_dir)
        self._ui_queue: queue.Queue[Callable[[], None] | None] = queue.Queue()
        self._busy = threading.Lock()
        self._tray: Win32TrayAndHotkeys | None = None

    def _load_cfg(self) -> ProofreadConfig | None:
        try:
            return load_config()
        except ConfigError as exc:
            self._notify("Konfigurationsfehler", str(exc), warning=True)
            return None

    def _notify(self, title: str, text: str, *, warning: bool = False) -> None:
        if self._tray:
            self._tray.show_balloon(title, text, warning=warning)

    def _maybe_start_local_server(self) -> None:
        cfg = self._load_cfg()
        if cfg is None or not _uses_local_manager(cfg, self.manager):
            return
        if not self.manager.is_installed:
            return
        if self.manager.is_running:
            return
        try:
            backend = self.manager.start()
            label = "Vulkan (GPU)" if backend == "vulkan" else "CPU"
            self._update_tooltip(f"proofread · Lokal ({label}) · Strg+Alt+P")
            threading.Thread(target=self._warm_up_server, args=(cfg,), daemon=True).start()
        except Exception as exc:
            self._notify("Sprachmodell-Fehler", str(exc), warning=True)

    def _warm_up_server(self, cfg: ProofreadConfig) -> None:
        try:
            proofread_with_fallback("Hallo.", cfg)
        except Exception:
            pass

    def _update_tooltip(self, text: str) -> None:
        if self._tray:
            self._tray.set_tooltip(text)

    # ---------------------------------------------------------------- capture & apply

    def _capture(self, mode: str, cfg: ProofreadConfig) -> _CapturedText | None:
        win = get_foreground_window()
        if win.is_secret(cfg.blocked_apps):
            self._notify("Passwort-Schutz", "In diesem Fenster wird kein Text gelesen.", warning=True)
            return None
        if self.clipboard.is_secret():
            self._notify("Passwort-Schutz", "Die Zwischenablage enthält ein Geheimnis und wird nicht gelesen.", warning=True)
            return None

        prev_clip = self.clipboard.get_text()
        if mode == "clipboard":
            if not prev_clip or not prev_clip.strip():
                self._notify("proofread", "In der Zwischenablage ist kein Text.")
                return None
            return _CapturedText(
                text=prev_clip,
                replace=False,
                previous_clipboard=None,
                window=win,
                notice="Zwischenablage-Modus: Ergebnis wird kopiert (Strg+V zum Einfügen).",
            )

        clipboard_safe = cfg.paste_mode == "clipboard-safe" or win.is_terminal
        wait_modifiers_released(timeout_s=0.55)
        time.sleep(0.04)

        seq_before = self.clipboard.sequence_number()
        if mode == "field" and not win.is_terminal:
            send_ctrl_key("A")
            time.sleep(0.06)
        send_ctrl_key("C")

        deadline = time.monotonic() + 0.45
        changed = False
        while time.monotonic() < deadline:
            if self.clipboard.sequence_number() != seq_before:
                changed = True
                break
            time.sleep(0.015)

        if self.clipboard.is_secret():
            self._notify("Passwort-Schutz", "Geheimer Inhalt erkannt – nicht gelesen.", warning=True)
            return None

        copied = self.clipboard.get_text() if changed else None
        if copied and copied.strip():
            notice = ""
            if clipboard_safe:
                notice = (
                    "Im Terminal wird Text nicht automatisch ersetzt – Ergebnis wird kopiert."
                    if win.is_terminal
                    else "Zwischenablage-Modus aktiv – Ergebnis wird kopiert (Strg+V)."
                )
            return _CapturedText(
                text=copied,
                replace=not clipboard_safe,
                previous_clipboard=prev_clip,
                window=win,
                notice=notice,
            )

        # Fallback: nothing was selected, check if user already copied something
        if prev_clip and prev_clip.strip():
            return _CapturedText(
                text=prev_clip,
                replace=False,
                previous_clipboard=None,
                window=win,
                notice="Kein Text markiert – prüfe die Zwischenablage (Strg+V zum Einfügen).",
            )

        self._notify("proofread", "Kein Text markiert und die Zwischenablage ist leer.")
        return None

    def _apply_result(self, captured: _CapturedText, new_text: str, cfg: ProofreadConfig) -> None:
        if captured.replace and captured.window.hwnd:
            if focus_window(captured.window.hwnd, timeout_s=0.45):
                self.clipboard.set_text(new_text)
                seq_after_set = self.clipboard.sequence_number()
                time.sleep(max(0.04, cfg.paste_delay_ms / 1000.0))
                send_ctrl_key("V")
                if captured.previous_clipboard is not None:
                    time.sleep(max(0.12, cfg.clipboard_restore_delay_ms / 1000.0))
                    if self.clipboard.sequence_number() == seq_after_set:
                        self.clipboard.set_text(captured.previous_clipboard)
                return

        # Clipboard-safe fallback
        self.clipboard.set_text(new_text)
        self._notify("proofread", "Korrigierter Text kopiert – mit Strg+V einfügen.")

    # ---------------------------------------------------------------- trigger flows

    def _handle_trigger(self, mode: str) -> None:
        if not self._busy.acquire(blocking=False):
            return
        try:
            cfg = self._load_cfg()
            if cfg is None:
                return
            self._maybe_start_local_server()

            captured = self._capture(mode, cfg)
            if captured is None:
                return

            if len(captured.text) > cfg.max_input_chars:
                self._notify(
                    "Text zu lang",
                    f"{len(captured.text)} Zeichen (höchstens {cfg.max_input_chars} erlaubt).",
                    warning=True,
                )
                return

            if mode == "quick":
                self._run_quick(captured, cfg)
                return

            from .popup_tk import run_tk_popup

            load = check_loader(captured.text, cfg)
            task = LoadTask(load).start()
            result = run_tk_popup(
                captured.text,
                load,
                notice=captured.notice,
                copies=not captured.replace,
                task=task,
                make_loader=preset_loaders(captured.text, cfg),
                current_preset=cfg.prompt_preset,
                ui_language=cfg.ui_language,
                icon_path=str(self.icon_path),
            )
            if result.text is not None:
                self._apply_result(captured, result.text, cfg)
        finally:
            self._busy.release()

    def _run_quick(self, captured: _CapturedText, cfg: ProofreadConfig) -> None:
        started = time.monotonic()
        try:
            completion = proofread_with_fallback(captured.text, cfg)
        except ProofreadClientError as exc:
            self._notify("proofread – Fehler", str(exc), warning=True)
            return

        plan = plan_for(captured.text, completion)
        if not plan.hunks and not plan.warning and not plan.suspicious:
            self._notify("proofread", "Alles korrekt – nichts zu ändern.")
            return

        if can_apply_unseen(plan):
            count = sum(1 for h in plan.hunks if h.enabled)
            # Only auto-paste if user hasn't switched away from the original window
            current_win = get_foreground_window()
            still_there = captured.replace and current_win.hwnd == captured.window.hwnd
            target = _CapturedText(
                text=captured.text,
                replace=still_there,
                previous_clipboard=captured.previous_clipboard,
                window=captured.window,
            )
            self._apply_result(target, plan.apply(), cfg)
            if still_there:
                word = "Änderung" if count == 1 else "Änderungen"
                self._notify("proofread", f"{count} {word} übernommen.")
            return

        # Held-back changes or warning: open review popup with the finished result
        from .popup_tk import run_tk_popup

        checked = Checked(plan, format_meta(completion, time.monotonic() - started))
        load = check_loader(captured.text, cfg)
        ready_task = LoadTask(lambda _c, _p: checked)
        ready_task.result = checked
        result = run_tk_popup(
            captured.text,
            load,
            notice=captured.notice,
            copies=not captured.replace,
            task=ready_task,
            make_loader=preset_loaders(captured.text, cfg),
            current_preset=cfg.prompt_preset,
            ui_language=cfg.ui_language,
            icon_path=str(self.icon_path),
        )
        if result.text is not None:
            self._apply_result(captured, result.text, cfg)

    # ---------------------------------------------------------------- UI worker & tray

    def _ui_worker(self) -> None:
        while True:
            job = self._ui_queue.get()
            if job is None:
                return
            try:
                job()
            except Exception as exc:
                self._notify("proofread – Fehler", str(exc), warning=True)

    def _on_hotkey(self, hotkey_id: int) -> None:
        mode = {
            HK_SELECTION: "selection",
            HK_FIELD: "field",
            HK_QUICK: "quick",
        }.get(hotkey_id)
        if mode:
            self._ui_queue.put(lambda m=mode: self._handle_trigger(m))

    def _build_menu(self) -> list[TrayMenuItem]:
        cfg = self._load_cfg()
        local_mode = cfg is not None and _uses_local_manager(cfg, self.manager)
        if local_mode:
            if self.manager.is_running:
                be = "Vulkan" if self.manager.active_backend == "vulkan" else "CPU"
                status = f"Modell läuft ({be})"
            elif self.manager.is_installed:
                status = "Lokales Modell gestoppt"
            else:
                status = "Lokales Modell nicht geladen"
        else:
            ep_name = cfg.endpoints[0].name if cfg and cfg.endpoints else "nicht konfiguriert"
            status = f"Server: {ep_name}"

        clip_only = cfg is not None and cfg.paste_mode == "clipboard-safe"

        items = [
            TrayMenuItem(1, f"proofread · {status}", enabled=False),
            TrayMenuItem(CMD_CHECK_CLIPBOARD, "Zwischenablage prüfen"),
            TrayMenuItem(0, "", separator=True),
        ]
        if self.manager.is_installed:
            items.append(
                TrayMenuItem(
                    CMD_TOGGLE_SERVER,
                    "Lokales Modell stoppen" if self.manager.is_running else "Lokales Modell starten",
                )
            )
        items.extend(
            [
                TrayMenuItem(
                    CMD_TOGGLE_PASTE_MODE,
                    "Nur Zwischenablage (kein automatisches Einfügen)",
                    checked=clip_only,
                ),
                TrayMenuItem(0, "", separator=True),
                TrayMenuItem(CMD_SETUP, "Einrichtung / Modell …"),
                TrayMenuItem(CMD_OPEN_CONFIG, "config.json öffnen"),
                TrayMenuItem(CMD_OPEN_DICT, "Wörterbuch öffnen"),
                TrayMenuItem(0, "", separator=True),
                TrayMenuItem(CMD_QUIT, "Beenden"),
            ]
        )
        return items

    def _on_menu(self, cmd: int) -> None:
        if cmd == CMD_CHECK_CLIPBOARD:
            self._ui_queue.put(lambda: self._handle_trigger("clipboard"))
        elif cmd == CMD_TOGGLE_SERVER:
            if self.manager.is_running:
                self.manager.stop()
                self._update_tooltip("proofread · Modell gestoppt")
                self._notify("proofread", "Lokales Sprachmodell gestoppt (RAM freigegeben).")
            else:
                threading.Thread(target=self._maybe_start_local_server, daemon=True).start()
        elif cmd == CMD_TOGGLE_PASTE_MODE:
            cfg = self._load_cfg()
            if cfg is not None:
                new_mode = "auto" if cfg.paste_mode == "clipboard-safe" else "clipboard-safe"
                raw_eps = [
                    {k: v for k, v in ep.__dict__.items() if v not in ("", False, 0)}
                    for ep in cfg.endpoints
                ]
                write_windows_config(
                    endpoints=raw_eps,
                    prompt_preset=cfg.prompt_preset,
                    paste_mode=new_mode,
                    ui_language=cfg.ui_language,
                )
        elif cmd == CMD_SETUP:
            def _open_setup() -> None:
                from .popup_tk import run_setup_dialog

                if self._busy.acquire(blocking=False):
                    try:
                        if run_setup_dialog(self.manager, icon_path=str(self.icon_path)):
                            self._maybe_start_local_server()
                    finally:
                        self._busy.release()

            self._ui_queue.put(_open_setup)
        elif cmd == CMD_OPEN_CONFIG:
            path = config_path()
            if path.is_file() and hasattr(os, "startfile"):
                os.startfile(str(path))  # type: ignore[attr-defined]
        elif cmd == CMD_OPEN_DICT:
            dpath = default_dictionary_path()
            dpath.parent.mkdir(parents=True, exist_ok=True)
            if not dpath.is_file():
                dpath.write_text("# Persönliches Wörterbuch (ein Wort pro Zeile)\n", encoding="utf-8")
            if hasattr(os, "startfile"):
                os.startfile(str(dpath))  # type: ignore[attr-defined]
        elif cmd == CMD_QUIT:
            self.manager.stop()
            self._ui_queue.put(None)
            if self._tray:
                self._tray.stop()

    # ---------------------------------------------------------------- run

    def run(self) -> int:
        if sys.platform != "win32":
            print("proofread-windows ist nur für Windows. Unter Linux: proofread-desktop", file=sys.stderr)
            return 1

        enable_dpi_awareness()
        mutex = create_single_instance_mutex()
        if mutex is None:
            return 0

        # First run: open setup wizard if no config.json exists yet
        if not config_path().is_file():
            from .popup_tk import run_setup_dialog

            ok = run_setup_dialog(self.manager, icon_path=str(self.icon_path))
            if not ok:
                return 0

        ui_thread = threading.Thread(target=self._ui_worker, daemon=True)
        ui_thread.start()

        self._tray = Win32TrayAndHotkeys(
            tooltip="proofread · Strg+Alt+P",
            icon_path=self.icon_path,
            on_hotkey=self._on_hotkey,
            build_menu=self._build_menu,
            on_menu=self._on_menu,
        )
        self._tray.create()

        failed_keys: list[str] = []
        if not self._tray.register_hotkey(HK_SELECTION, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, ord("P")):
            failed_keys.append("Strg+Alt+P")
        if not self._tray.register_hotkey(
            HK_FIELD, MOD_CONTROL | MOD_ALT | MOD_SHIFT | MOD_NOREPEAT, ord("P")
        ):
            failed_keys.append("Strg+Alt+Shift+P")
        if not self._tray.register_hotkey(HK_QUICK, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, ord("Q")):
            failed_keys.append("Strg+Alt+Q")

        if failed_keys:
            self._notify(
                "Tastenkürzel belegt",
                f"Bereits vergeben: {', '.join(failed_keys)}.",
                warning=True,
            )
        else:
            self._notify("proofread bereit", "Strg+Alt+P prüft markierten Text, Strg+Alt+Q korrigiert sofort.")

        threading.Thread(target=self._maybe_start_local_server, daemon=True).start()
        try:
            self._tray.run_loop()
        finally:
            self.manager.stop()
            self._ui_queue.put(None)
        return 0


def main() -> int:
    return WindowsProofreadApp().run()


if __name__ == "__main__":
    raise SystemExit(main())
