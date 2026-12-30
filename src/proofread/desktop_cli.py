"""proofread-desktop: take the text from the focused window, review it, put it back.

Where keys can't be pressed for the user, or where that wouldn't be safe, the corrected
text goes to the clipboard and the popup says so. docs/desktops.md explains the modes.

--mode quick only opens the popup if there is something to decide. Otherwise it replaces the
text by itself, and never takes the focus. --mode format and both split the highlighted text
into paragraphs, and always show the popup.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, replace
import fcntl
import os
from pathlib import Path
import tempfile
import time
from typing import Callable, TextIO
import uuid

from .client import CancelToken, Progress
from .config import ConfigError, ProofreadConfig, config_path, load_config
from .daemon import TRIGGER_MODES, send_daemon_request
from .desktop import Desktop, DesktopError, detect, open_desktop, open_windows
from .desktop.clipboard import Clipboard, Snapshot
from .desktop.keys import Typer
from .desktop.run import notify
from .desktop.windows import Window
from .diff_guard import ProofreadPlan
from .html_preserve import corrected_html, with_list_markers
from .messages import error_text
from .popup import preload_gtk, preset_loaders, run_gtk_popup
from .review import Checked, Loader, add_format_loader, check_loader, format_loader, proofread_and_format_loader

# Loading GTK takes roughly this long; do it while waiting for the modifier keys.
_PRELOAD_MIN_SETTLE_MS = 150
_MODES = ("selection", "field", "clipboard", "quick", "format", "both")
_COPY_TIMEOUT_MS = 520
# The default of paste_delay_ms also covers a focus that is still moving. Once the window is
# known to have it, this is enough. Any other value is what the user wants.
_MIN_PASTE_DELAY_S = 0.04


@dataclass(frozen=True)
class Captured:
    text: str
    # Whether the corrected text may replace the original. Otherwise it is only copied.
    replace: bool
    # Whether the clipboard was used on the way and has to be restored.
    touched: bool = False
    # Why pressing keys didn't work, if it was tried.
    why_not: str = ""
    # The same text with its formatting, if the app offers that and it may be pasted there.
    html: str = ""
    # What the app copied, if `text` has list markers that were missing there.
    copied: str = ""

    def with_list_markers(self) -> Captured:
        text = with_list_markers(self.html, self.text)
        return self if text == self.text else replace(self, text=text, copied=self.text)


def _choose_typer(cfg: ProofreadConfig, desktop: Desktop, win: Window) -> tuple[Typer | None, str]:
    """What may press keys in this window, or why nothing may."""
    if cfg.paste_mode == "clipboard-safe":
        return None, ""
    if desktop.typer is None:
        return None, f"Automatisch ersetzen geht hier nicht: {desktop.typer_problem}."
    if not desktop.clipboard.can_inspect:
        return None, "Automatisch ersetzen geht nur mit xclip, denn xsel erkennt Passwörter nicht."
    if win.xwayland and not desktop.typer.reaches_xwayland:
        return None, "Dieses Programm läuft über XWayland, deshalb geht automatisch ersetzen nicht."
    return desktop.typer, ""


def _copy_shortcut(win: Window) -> str:
    if win.is_terminal:
        return "ctrl+shift+c"
    # Ctrl+C would interrupt the program in a terminal, and this could be one.
    return "ctrl+c" if win.app_id else "ctrl+Insert"


def _shortcuts(win: Window, mode: str) -> list[str]:
    return (["ctrl+a"] if mode == "field" else []) + [_copy_shortcut(win)]


def _is_elsewhere(desktop: Desktop, win: Window) -> bool:
    """Whether another window is active now. Where nobody can tell, it's assumed not to."""
    return win.id is not None and desktop.windows.active_id() != win.id


def _copy_by_keys(
    desktop: Desktop, win: Window, mode: str, typer: Typer, *, timeout_ms: int = _COPY_TIMEOUT_MS
) -> tuple[str, str]:
    """Let the window copy its text. Returns (text, why there is none).

    The reason is empty if the focus moved. Afterwards the clipboard has to be restored.
    """
    clipboard = desktop.clipboard
    marker = f"__PROOFREAD_SENTINEL_{uuid.uuid4().hex}__"
    if not clipboard.set_marker(marker):
        # What is in the clipboard now could be mistaken for the text of the window.
        return "", "Die Zwischenablage ließ sich nicht benutzen."
    shortcuts = _shortcuts(win, mode)
    pressed = typer.press(*shortcuts)

    # If the user was still releasing Super, press once more, but only while the original
    # window has the focus and enough time remains.
    retry_after = time.monotonic() + 0.22
    retried = False
    deadline = time.monotonic() + timeout_ms / 1000.0
    while pressed and time.monotonic() < deadline:
        current = clipboard.text()
        if current and current != marker:
            return current, ""
        now = time.monotonic()
        if not retried and retry_after <= now < deadline - 0.08:
            if _is_elsewhere(desktop, win):
                return "", ""
            typer.press(*shortcuts)
            retried = True
        time.sleep(0.025)
    if _is_elsewhere(desktop, win):
        return "", ""
    return "", (
        "Das Programm hat auf Strg+C nicht reagiert." if pressed else f"{typer.tool} konnte keine Tasten drücken."
    )


def _is_same(text: str, other: str) -> bool:
    return text.replace("\r\n", "\n") == other.replace("\r\n", "\n")


def capture_text(
    desktop: Desktop,
    win: Window,
    mode: str,
    typer: Typer | None,
    *,
    settle_ms: int = 100,
    poll_timeout_ms: int = _COPY_TIMEOUT_MS,
    while_settling: Callable[[], None] | None = None,
) -> Captured:
    """Get the text the user means. `while_settling` runs during a long enough settle time."""
    clipboard = desktop.clipboard

    def html(*, primary: bool = False) -> str:
        return "" if win.is_terminal else clipboard.html(primary=primary)

    if mode == "clipboard":
        return Captured(clipboard.text(), replace=False, html=html())
    if typer is None:
        # The highlighted text, or else what the user copied. The caller already made
        # sure that it isn't marked as a password.
        text = clipboard.text(primary=True)
        if text.strip():
            return Captured(text, replace=False, html=html(primary=True))
        return Captured(clipboard.text(), replace=False, html=html())

    if settle_ms > 0:
        settled = time.monotonic() + settle_ms / 1000.0
        if while_settling is not None and settle_ms >= _PRELOAD_MIN_SETTLE_MS:
            while_settling()
        time.sleep(max(0.0, settled - time.monotonic()))

    if _is_elsewhere(desktop, win):
        return Captured("", replace=True)

    text, why_not = _copy_by_keys(desktop, win, mode, typer, timeout_ms=poll_timeout_ms)
    if text:
        formatted = html()
        if mode != "field" and not win.is_terminal and text.endswith("\n"):
            # With nothing highlighted, VS Code and others copy the whole line. Pasting
            # would then add the line once more instead of replacing it.
            highlighted = clipboard.highlighted()
            if highlighted is not None and not _is_same(highlighted, text):
                why_not = "Wahrscheinlich war nichts markiert, und das Programm hat die ganze Zeile kopiert."
                return Captured(text, replace=False, touched=True, why_not=why_not, html=formatted)
        # What the mouse selects in a terminal is output, or it was typed already.
        # Pasting would only add it once more at the cursor.
        return Captured(text, replace=not win.is_terminal, touched=True, html=formatted)
    if not why_not:
        return Captured("", replace=True, touched=True)
    # The app ignored the shortcut, or the keys never arrived: use what is highlighted.
    text = clipboard.text(primary=True)
    return Captured(text, replace=False, touched=True, why_not=why_not, html=html(primary=True))


def _lock_path() -> Path:
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime:
        return Path(runtime) / "proofread-desktop.lock"
    return Path(tempfile.gettempdir()) / f"proofread-desktop-{os.getuid()}.lock"


def _acquire_lock() -> TextIO | None:
    """One check at a time. The file names this process, so the next start finds its window."""
    descriptor = os.open(_lock_path(), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    lock = os.fdopen(descriptor, "r+", encoding="utf-8")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        return None
    lock.truncate(0)
    lock.write(str(os.getpid()))
    lock.flush()
    return lock


def show_running_check(configured_desktop: str) -> None:
    """Another check is running: bring its window to the front, or at least say so."""
    try:
        name = detect(os.environ) if configured_desktop == "auto" else configured_desktop
        windows = open_windows(name)
        holder = _lock_path().read_text(encoding="utf-8").strip()
        if windows.focus(windows.find_popup(holder)):
            return
    except (DesktopError, OSError):
        pass
    notify(
        "Schreibprüfung läuft schon",
        "Ihr Fenster ließ sich nicht nach vorn holen. Bitte mit Alt+Tab dorthin wechseln oder kurz warten.",
        urgency="normal",
    )


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="proofread-desktop",
        description="Schreibprüfung für den Text im aktiven Fenster, mit Popup und Schutz der Zwischenablage.",
    )
    p.add_argument(
        "--mode",
        choices=_MODES,
        default="selection",
        help="selection: markierter Text; field: ganzes Eingabefeld; clipboard: Zwischenablage; "
        "quick: markierter Text, sichere Korrekturen sofort und ohne Popup; "
        "format: markierten Text nur in Absätze gliedern; both: korrigieren und gliedern.",
    )
    p.add_argument(
        "--settle-ms",
        type=int,
        default=200,
        help="Wartezeit in ms, bis die Tasten des Kürzels losgelassen sind (25 reicht für Kürzel ohne Super).",
    )
    p.add_argument("--config", type=Path, default=None, help="Pfad zur config.json.")
    return p


def _nothing_found(desktop: Desktop, mode: str, *, by_hand: bool, why_not: str) -> None:
    if not by_hand:
        body = "Bitte Text markieren, oder mit Super+Umschalt+P das ganze Feld prüfen."
    elif not desktop.clipboard.can_inspect:
        body = "Bitte den Text zuerst mit der Maus markieren."
    elif mode == "field":
        body = "Bitte erst das Feld mit Strg+A markieren und mit Strg+C kopieren, dann noch einmal."
    else:
        body = "Bitte erst den Text markieren und mit Strg+C kopieren, dann noch einmal."
    notify("Kein Text gefunden", f"{body} {why_not}".strip(), timeout_ms=5000 if by_hand else 2500)


def _copy_notice(win: Window, why_not: str) -> str:
    if win.is_terminal:
        return (
            "Im Terminal wird der Text nur kopiert, nicht ersetzt. "
            "Direkt ersetzen: in zsh Strg+X p, in Neovim <leader>p."
        )
    notice = "Der korrigierte Text wird kopiert: Enter drücken, dann mit Strg+V einfügen."
    return f"{notice}\n{why_not}" if why_not else notice


def _set_clipboard(clipboard: Clipboard, text: str, html: str) -> bool:
    return clipboard.set_html(html, text) if html else clipboard.set_text(text)


def _copy_result(
    desktop: Desktop, win: Window, text: str, *, html: str = "", title: str = "Text kopiert", body: str = ""
) -> int:
    if not _set_clipboard(desktop.clipboard, text, html):
        notify(
            "Kopieren hat nicht geklappt",
            "Der korrigierte Text ging verloren, der ursprüngliche ist unverändert."
            + (" Unter GNOME hilft es meist, xclip zu installieren." if desktop.name == "gnome" else ""),
            urgency="critical",
            timeout_ms=6000,
        )
        return 1
    keys = "Strg+Umschalt+V" if win.is_terminal else "Strg+V"
    notify(title, body or f"Mit {keys} einfügen.", urgency="normal", timeout_ms=4000)
    return 0


def _restore_focus(desktop: Desktop, win: Window, paste_delay_s: float) -> bool:
    """Give the focus back to the original window and make sure that it got it."""
    deadline = time.monotonic() + max(desktop.windows.focus_timeout_s, paste_delay_s + 0.25)
    while True:
        if desktop.windows.active_id() == win.id:
            return True
        if time.monotonic() >= deadline:
            return False
        desktop.windows.focus(win.id)
        time.sleep(0.02)


class _ClipboardGuard:
    """Restores the clipboard at the end while `armed`: not if the correction has to stay there."""

    def __init__(self, clipboard: Clipboard, snapshot: Snapshot) -> None:
        self._clipboard = clipboard
        self.snapshot = snapshot
        self.armed = False

    def __enter__(self) -> _ClipboardGuard:
        return self

    def __exit__(self, *_exc: object) -> None:
        if self.armed:
            self.restore()

    def restore(self) -> None:
        self.armed = False
        self._clipboard.restore(self.snapshot)

    def refresh(self) -> bool:
        """The user may have copied something since the start. Whether that can be restored."""
        self.snapshot = self._clipboard.backup()
        return self.snapshot.ok and not self.snapshot.sensitive


@dataclass(frozen=True)
class _Job:
    """One check, from the moment the text is there."""

    cfg: ProofreadConfig
    desktop: Desktop
    win: Window
    typer: Typer | None
    mode: str  # selection, field or clipboard
    captured: Captured
    guard: _ClipboardGuard
    why_not: str  # why the text can't be replaced
    task: str = "check"  # check, format or both

    def is_back(self, *, kept_focus: bool) -> bool:
        """After the popup closed: whether the original window has the focus again."""
        if self.win.id is not None:
            return _restore_focus(self.desktop, self.win, self.cfg.paste_delay_ms / 1000.0)
        # Nobody can say which window is active. If the popup had the focus all the time,
        # closing it gives the focus back to where the text came from.
        if not kept_focus or self.desktop.windows.can_identify:
            return False
        time.sleep(0.25)
        return True

    def paste_delay_s(self) -> float:
        """How long the app gets to notice the new clipboard content before Ctrl+V."""
        delay_ms = self.cfg.paste_delay_ms
        if self.win.id is not None and delay_ms == ProofreadConfig.paste_delay_ms:
            return _MIN_PASTE_DELAY_S
        return max(_MIN_PASTE_DELAY_S, delay_ms / 1000.0)

    def html_for(self, text: str) -> str:
        """The original formatting with the corrected text, or empty: then paste plain text."""
        return corrected_html(self.captured.html, self.captured.text, text) or "" if self.captured.html else ""

    def deselect(self) -> None:
        """Ctrl+A left the whole field highlighted, and the next key would replace all of it.
        Only call this while the original window has the focus."""
        if self.mode == "field" and self.typer is not None and self.captured.touched:
            self.typer.press("Right")

    def put_back(self, text: str, *, back: bool, recheck: bool, done: str = "") -> int:
        """Replace the original with `text`, or only copy it if that isn't safe.

        `back`: the original window has the focus. `recheck`: something else could be
        highlighted there by now, such as in another tab, so look before pasting.
        `done`: what to say afterwards.
        """
        desktop, win, typer, guard = self.desktop, self.win, self.typer, self.guard
        assert typer is not None
        verified = win.id is not None
        html = self.html_for(text)

        # The clipboard must hold the correction when something goes wrong.
        def only_copy(title: str, body: str) -> int:
            guard.armed = False
            return _copy_result(desktop, win, text, html=html, title=title, body=body)

        elsewhere = ("Fokus gewechselt, Korrektur kopiert", "Das Fenster ist nicht mehr aktiv. Mit Strg+V einfügen.")
        if not back:
            return only_copy(*elsewhere)
        if recheck:
            changed = ("Text gewechselt, Korrektur kopiert", "Dort steht jetzt etwas anderes. Mit Strg+V einfügen.")
            if not guard.refresh():
                return only_copy(*changed)
            guard.armed = True
            now, _why = _copy_by_keys(desktop, win, self.mode, typer)
            if _is_elsewhere(desktop, win):
                return only_copy(*elsewhere)
            if not _is_same(now, self.captured.copied or self.captured.text):
                self.deselect()
                return only_copy(*changed)

        guard.armed = verified
        if not _set_clipboard(desktop.clipboard, text, html):
            return only_copy("Text kopiert", "Bitte mit Strg+V einfügen.")
        time.sleep(self.paste_delay_s())
        if _is_elsewhere(desktop, win):
            return only_copy(*elsewhere)
        pressed = True
        if self.mode == "field":
            pressed = typer.press("ctrl+a")
            time.sleep(0.035)
            if _is_elsewhere(desktop, win):
                return only_copy(*elsewhere)
        if not (pressed and typer.press("ctrl+v")):
            return only_copy("Text kopiert", f"{typer.tool} konnte ihn nicht einfügen. Bitte Strg+V drücken.")
        if not verified:
            # It may have gone wrong unnoticed, so the correction stays available.
            body = "Sie liegt auch in der Zwischenablage, falls sie nicht ankam (Strg+V)."
            notify(done or "Korrektur eingefügt", body)
            return 0
        if done:
            notify(done)
        time.sleep(self.cfg.clipboard_restore_delay_ms / 1000.0)
        return 0

    def loader(self) -> Loader:
        text, cfg = self.captured.text, self.cfg
        if self.task == "format":
            return format_loader(text, cfg)
        return proofread_and_format_loader(text, cfg) if self.task == "both" else check_loader(text, cfg)

    def review(self, load: Loader, *, recheck: bool = False) -> int:
        """Let the user decide in the popup. `recheck`: time has passed since the text was
        copied, so the user may have changed it, or may be in another window."""
        captured, desktop, win = self.captured, self.desktop, self.win
        came_from = desktop.windows.active_id() if recheck else win.id
        try:
            result = run_gtk_popup(
                captured.text,
                load,
                notice="" if captured.replace else _copy_notice(win, self.why_not or captured.why_not),
                copies=not captured.replace,
                make_loader=preset_loaders(
                    captured.text, self.cfg, proofread_and_format_loader if self.task == "both" else None
                ),
                # Without a check, no language was used, and each button starts one.
                current_preset=None if self.task == "format" else self.cfg.prompt_preset,
                add_format=lambda checked: add_format_loader(checked, self.cfg),
                ui_language=self.cfg.ui_language,
            )
        except Exception as exc:
            if not _is_elsewhere(desktop, win):
                self.deselect()
            notify("Schreibprüfung nicht möglich", str(exc), urgency="critical", timeout_ms=5000)
            return 1

        if result.text is None:
            if self.mode != "field":
                desktop.windows.focus(came_from)
            elif self.is_back(kept_focus=result.kept_focus):
                self.deselect()
            return 0
        if not captured.replace or self.typer is None:
            desktop.windows.focus(win.id)
            return _copy_result(desktop, win, result.text, html=self.html_for(result.text))
        # Losing the focus alone proves nothing: with focus-follows-mouse that happens
        # all the time. But the user may have switched to another tab or chat.
        back = self.is_back(kept_focus=result.kept_focus)
        return self.put_back(result.text, back=back, recheck=recheck or not result.kept_focus)

    def quick(self) -> int:
        """Replace the text without asking, if every single change is a safe one."""
        load = check_loader(self.captured.text, self.cfg)
        try:
            checked = load(CancelToken(), lambda _progress: None)
        except Exception as exc:
            error = error_text(exc)
            body = " ".join(filter(None, (error.body, error.command, str(exc) if error.show_detail else "")))
            notify(error.title, body, urgency="critical", timeout_ms=6000)
            return 1
        plan = checked.plan
        if _needs_review(plan):
            ready = [checked]

            def loaded(cancel: CancelToken, on_progress: Callable[[Progress], None]) -> Checked:
                """The answer that is there already. The popup can also ask once more."""
                return ready.pop() if ready else load(cancel, on_progress)

            return self.review(loaded, recheck=True)
        if not plan.hunks:
            notify("Alles korrekt")
            return 0

        count = len(plan.hunks)
        corrections = "1 Korrektur" if count == 1 else f"{count} Korrekturen"
        if self.desktop.clipboard.holds_secret():
            notify(
                "Geschützte Zwischenablage erkannt",
                "Dort liegt inzwischen ein Passwort. Der Text wurde deshalb nicht korrigiert.",
                urgency="normal",
                timeout_ms=3500,
            )
            return 0
        if not self.captured.replace or self.typer is None:
            keys = "Strg+Umschalt+V" if self.win.is_terminal else "Strg+V"
            text = plan.apply()
            return _copy_result(
                self.desktop, self.win, text, html=self.html_for(text),
                title=f"{corrections} kopiert", body=f"Mit {keys} einfügen.",
            )
        # A window that can't be named may only be trusted where no window has a name.
        named = self.win.id is not None
        back = not _is_elsewhere(self.desktop, self.win) if named else not self.desktop.windows.can_identify
        return self.put_back(plan.apply(), back=back, recheck=True, done=f"{corrections} angewendet")


def _needs_review(plan: ProofreadPlan) -> bool:
    """Whether the user has to look at it. A warning also says that parts weren't checked."""
    return plan.suspicious or bool(plan.warning) or any(not hunk.enabled for hunk in plan.hunks)


def _check(cfg: ProofreadConfig, desktop: Desktop, args: argparse.Namespace) -> int:
    quick = args.mode == "quick"
    task = args.mode if args.mode in ("format", "both") else "check"
    mode = "selection" if quick or task != "check" else args.mode
    win = desktop.windows.active()
    if win.is_secret(cfg.blocked_apps):
        notify(
            "Passwortmanager geschützt",
            "Hier prüft die Schreibprüfung aus Sicherheitsgründen nichts.",
            urgency="normal",
        )
        return 0
    if mode == "field" and win.is_terminal:
        notify("Terminal erkannt", "In zsh ersetzt Strg+X p die Eingabezeile direkt, ohne Maus und Zwischenablage.")
        return 0

    backup = desktop.clipboard.backup()
    if backup.sensitive:
        notify(
            "Geschützte Zwischenablage erkannt",
            "Dort liegt ein Passwort. Es wird weder gelesen noch überschrieben. Bitte warten, bis es gelöscht ist.",
            urgency="normal",
            timeout_ms=3500,
        )
        return 0

    typer, why_not = _choose_typer(cfg, desktop, win)
    if cfg.paste_mode == "type" and typer is None:
        notify("Automatisch ersetzen geht nicht", why_not, urgency="normal", timeout_ms=6000)
        return 1
    if typer is not None and mode != "clipboard" and not backup.ok:
        notify(
            "Zwischenablage geschützt (Abbruch)",
            f"{backup.error}. Ihr Inhalt bleibt unangetastet.",
            urgency="normal",
            timeout_ms=4000,
        )
        return 1

    with _ClipboardGuard(desktop.clipboard, backup) as guard:
        # Until the text is there, the clipboard may hold the marker.
        guard.armed = typer is not None and mode != "clipboard"
        captured = capture_text(
            desktop, win, mode, typer, settle_ms=args.settle_ms, while_settling=None if quick else preload_gtk
        ).with_list_markers()
        if captured.touched:
            guard.restore()
        guard.armed = False

        job = _Job(cfg, desktop, win, typer, mode, captured, guard, why_not, task)
        text = captured.text
        if not text.strip():
            _nothing_found(desktop, mode, by_hand=typer is None, why_not=why_not)
            return 0
        if len(text) > cfg.max_input_chars:
            if not _is_elsewhere(desktop, win):
                job.deselect()
            notify(
                "Text zu lang",
                f"{len(text)} Zeichen überschreiten das Limit von {cfg.max_input_chars}.",
                urgency="normal",
            )
            return 1
        return job.quick() if quick else job.review(job.loader())


def _hand_over(args: argparse.Namespace) -> bool:
    """Let the daemon do this check, because its popup opens faster. False: do it here.

    Inside the daemon, send_daemon_request() never asks, so this can't go in circles.
    """
    # The daemon has its own environment, so it wouldn't see another server from this one.
    if args.mode not in TRIGGER_MODES or os.environ.get("PROOFREAD_NO_DAEMON") or os.environ.get("PROOFREAD_BASE_URL"):
        return False
    request = {
        "command": "trigger",
        "mode": args.mode,
        "settle_ms": args.settle_ms,
        "activation_token": os.environ.get("XDG_ACTIVATION_TOKEN", ""),
    }
    path = config_path(args.config)
    if args.config or path.is_file():
        request["config"] = str(path.absolute())
    reply = send_daemon_request(request)
    return reply is not None and reply.get("ok") is True


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if _hand_over(args):
        return 0
    try:
        lock = _acquire_lock()
        if lock is None:
            show_running_check(load_config(args.config).desktop)
            return 0
        with lock:
            cfg = load_config(args.config)
            return _check(cfg, open_desktop(cfg.desktop), args)
    except (ConfigError, DesktopError, OSError) as exc:
        notify("Schreibprüfung nicht möglich", str(exc), urgency="critical", timeout_ms=6000)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
