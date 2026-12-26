"""proofread-desktop: take the text from the focused window, review it, put it back.

Where keys can't be pressed for the user, or where that wouldn't be safe, the corrected
text goes to the clipboard and the popup says so. docs/desktops.md explains the modes.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import fcntl
import os
from pathlib import Path
import tempfile
import time
from typing import Callable, TextIO
import uuid

from .config import ConfigError, ProofreadConfig, load_config
from .desktop import Desktop, DesktopError, detect, open_desktop, open_windows
from .desktop.keys import Typer
from .desktop.run import notify
from .desktop.windows import Window
from .popup import preload_gtk, run_gtk_popup
from .review import check_loader

# Loading GTK takes roughly this long; do it while waiting for the modifier keys.
_PRELOAD_MIN_SETTLE_MS = 150
_MODES = ("selection", "field", "clipboard")


@dataclass(frozen=True)
class Captured:
    text: str
    # Whether the corrected text may replace the original. Otherwise it is only copied.
    replace: bool
    # Whether the clipboard was used on the way and has to be restored.
    touched: bool = False
    # Why pressing keys didn't work, if it was tried.
    why_not: str = ""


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


def capture_text(
    desktop: Desktop,
    win: Window,
    mode: str,
    typer: Typer | None,
    *,
    settle_ms: int = 100,
    poll_timeout_ms: int = 520,
    while_settling: Callable[[], None] | None = None,
) -> Captured:
    """Get the text the user means. `while_settling` runs during a long enough settle time."""
    clipboard = desktop.clipboard
    if mode == "clipboard":
        return Captured(clipboard.text(), replace=False)
    if typer is None:
        # The highlighted text, or else what the user copied. The caller already made
        # sure that it isn't marked as a password.
        text = clipboard.text(primary=True)
        return Captured(text if text.strip() else clipboard.text(), replace=False)

    if settle_ms > 0:
        settled = time.monotonic() + settle_ms / 1000.0
        if while_settling is not None and settle_ms >= _PRELOAD_MIN_SETTLE_MS:
            while_settling()
        time.sleep(max(0.0, settled - time.monotonic()))

    def moved() -> bool:
        return win.id is not None and desktop.windows.active_id() != win.id

    if moved():
        return Captured("", replace=True)

    marker = f"__PROOFREAD_SENTINEL_{uuid.uuid4().hex}__"
    clipboard.set_text(marker)
    shortcuts = (["ctrl+a"] if mode == "field" else []) + [_copy_shortcut(win)]
    pressed = typer.press(*shortcuts)

    # If the user was still releasing Super, press once more, but only while the original
    # window has the focus and enough time remains.
    retry_after = time.monotonic() + 0.22
    retried = False
    deadline = time.monotonic() + poll_timeout_ms / 1000.0
    while pressed and time.monotonic() < deadline:
        current = clipboard.text()
        if current and current != marker:
            # What the mouse selects in a terminal is output, or it was typed already.
            # Pasting would only add it once more at the cursor.
            return Captured(current, replace=not win.is_terminal, touched=True)
        now = time.monotonic()
        if not retried and retry_after <= now < deadline - 0.08:
            if moved():
                return Captured("", replace=True, touched=True)
            typer.press(*shortcuts)
            retried = True
        time.sleep(0.025)

    # The app ignored the shortcut, or the keys never arrived: use what is highlighted.
    if moved():
        return Captured("", replace=True, touched=True)
    why_not = "Das Programm hat auf Strg+C nicht reagiert." if pressed else f"{typer.tool} konnte keine Tasten drücken."
    return Captured(clipboard.text(primary=True), replace=False, touched=True, why_not=why_not)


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
        help="selection: markierter Text; field: ganzes Eingabefeld; clipboard: Zwischenablage.",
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


def _copy_result(desktop: Desktop, win: Window, text: str, *, title: str = "Text kopiert", body: str = "") -> int:
    if not desktop.clipboard.set_text(text):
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


def _wait_for_focus(desktop: Desktop, win: Window, paste_delay_s: float) -> bool:
    """Give the focus back to the original window and make sure that it got it."""
    desktop.windows.focus(win.id)
    deadline = time.monotonic() + max(desktop.windows.focus_timeout_s, paste_delay_s + 0.25)
    while time.monotonic() < deadline:
        time.sleep(0.035)
        if desktop.windows.active_id() == win.id:
            return True
        desktop.windows.focus(win.id)
    return False


def _check(cfg: ProofreadConfig, desktop: Desktop, args: argparse.Namespace) -> int:
    win = desktop.windows.active()
    if win.is_secret(cfg.blocked_apps):
        notify(
            "Passwortmanager geschützt",
            "Hier prüft die Schreibprüfung aus Sicherheitsgründen nichts.",
            urgency="normal",
        )
        return 0
    if args.mode == "field" and win.is_terminal:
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
    if typer is not None and args.mode != "clipboard" and not backup.ok:
        notify(
            "Zwischenablage geschützt (Abbruch)",
            f"{backup.error}. Ihr Inhalt bleibt unangetastet.",
            urgency="normal",
            timeout_ms=4000,
        )
        return 1

    restore_needed = False
    try:
        # Until the text is there, the clipboard may hold the marker.
        restore_needed = typer is not None and args.mode != "clipboard"
        captured = capture_text(
            desktop, win, args.mode, typer, settle_ms=args.settle_ms, while_settling=preload_gtk
        )
        if captured.touched:
            desktop.clipboard.restore(backup)
        restore_needed = False

        text = captured.text
        if not text.strip():
            _nothing_found(desktop, args.mode, by_hand=typer is None, why_not=why_not)
            return 0
        if len(text) > cfg.max_input_chars:
            notify(
                "Text zu lang",
                f"{len(text)} Zeichen überschreiten das Limit von {cfg.max_input_chars}.",
                urgency="normal",
            )
            return 1

        try:
            result = run_gtk_popup(
                text,
                check_loader(text, cfg),
                notice="" if captured.replace else _copy_notice(win, why_not or captured.why_not),
                copies=not captured.replace,
            )
        except Exception as exc:
            notify("Schreibprüfung nicht möglich", str(exc), urgency="critical", timeout_ms=5000)
            return 1

        if result.text is None:
            desktop.windows.focus(win.id)
            return 0
        if not captured.replace or typer is None:
            desktop.windows.focus(win.id)
            return _copy_result(desktop, win, result.text)

        # From here on the clipboard must hold the correction when something goes wrong.
        def only_copy(title: str, body: str) -> int:
            nonlocal restore_needed
            restore_needed = False
            return _copy_result(desktop, win, result.text, title=title, body=body)

        elsewhere = ("Fokus gewechselt, Korrektur kopiert", "Das Fenster ist nicht mehr aktiv. Mit Strg+V einfügen.")
        paste_delay_s = cfg.paste_delay_ms / 1000.0
        verified = win.id is not None
        if verified:
            back = _wait_for_focus(desktop, win, paste_delay_s)
        else:
            # Nobody can say which window is active. If the popup had the focus all the
            # time, closing it gives the focus back to where the text came from.
            back = result.kept_focus and not desktop.windows.can_identify
            time.sleep(0.25 if back else 0.0)
        if not back:
            return only_copy(*elsewhere)

        def still_there() -> bool:
            return not verified or desktop.windows.active_id() == win.id

        restore_needed = verified
        if not desktop.clipboard.set_text(result.text):
            return only_copy("Text kopiert", "Bitte mit Strg+V einfügen.")
        time.sleep(max(0.04, paste_delay_s))
        if not still_there():
            return only_copy(*elsewhere)
        pressed = True
        if args.mode == "field":
            pressed = typer.press("ctrl+a")
            time.sleep(0.035)
            if not still_there():
                return only_copy(*elsewhere)
        if not (pressed and typer.press("ctrl+v")):
            return only_copy("Text kopiert", f"{typer.tool} konnte ihn nicht einfügen. Bitte Strg+V drücken.")
        if not verified:
            # It may have gone wrong unnoticed, so the correction stays available.
            notify("Korrektur eingefügt", "Sie liegt auch in der Zwischenablage, falls sie nicht ankam (Strg+V).")
            return 0
        time.sleep(cfg.clipboard_restore_delay_ms / 1000.0)
        return 0
    finally:
        if restore_needed:
            desktop.clipboard.restore(backup)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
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
