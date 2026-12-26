"""EXPERIMENTAL proofreading of the Windows clipboard with a global shortcut.

Copy text with Ctrl+C, press Ctrl+Alt+P, wait for the sound, paste with Ctrl+V.
Only safe changes are made. There is no popup, and this never presses keys for you.
See README.md next to this file.
"""

from __future__ import annotations

import ctypes
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from proofread.client import ProofreadClientError, proofread_with_fallback  # noqa: E402
from proofread.config import ConfigError, ProofreadConfig, load_config  # noqa: E402
from proofread.diff_guard import build_plan  # noqa: E402

# Password managers put these next to a password, so that nothing keeps or reads it.
SECRET_FORMATS = (
    "ExcludeClipboardContentFromMonitorProcessing",
    "Clipboard Viewer Ignore",
)
_MOD_ALT, _MOD_CONTROL, _MOD_NOREPEAT = 0x1, 0x2, 0x4000
_WM_HOTKEY = 0x0312


class WindowsClipboard:
    def __init__(self) -> None:
        import tkinter

        self._error = tkinter.TclError
        self._tk = tkinter.Tk()
        self._tk.withdraw()
        self._user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        self._secret = [self._user32.RegisterClipboardFormatW(name) for name in SECRET_FORMATS]

    def is_secret(self) -> bool:
        return any(self._user32.IsClipboardFormatAvailable(number) for number in self._secret)

    def get(self) -> str:
        try:
            return self._tk.clipboard_get()
        except self._error:  # empty, or an image
            return ""

    def set(self, text: str) -> None:
        self._tk.clipboard_clear()
        self._tk.clipboard_append(text)
        self._tk.update()


def check(clipboard: WindowsClipboard, config: ProofreadConfig) -> tuple[bool, str]:
    """Correct the text in the clipboard. Returns (whether it changed, message)."""
    if clipboard.is_secret():
        return False, "Das sieht nach einem Passwort aus und wird nicht gelesen."
    text = clipboard.get()
    if not text.strip():
        return False, "In der Zwischenablage ist kein Text."
    if len(text) > config.max_input_chars:
        return False, f"Der Text ist zu lang ({len(text)} von höchstens {config.max_input_chars} Zeichen)."
    try:
        plan = build_plan(text, proofread_with_fallback(text, config).text)
    except ProofreadClientError as exc:
        return False, f"Fehler: {exc}"
    if not plan.has_enabled_changes:
        return False, "Es gibt nichts zu ändern."
    if clipboard.is_secret() or clipboard.get() != text:
        return False, "In der Zwischenablage liegt inzwischen etwas anderes. Es bleibt dort."
    clipboard.set(plan.apply())
    count = sum(h.enabled for h in plan.hunks)
    return True, f"{count} Änderung{'en' if count != 1 else ''}. Mit Strg+V einfügen."


def main() -> int:
    if sys.platform != "win32":
        print("Das ist nur für Windows. Unter Linux: proofread-desktop", file=sys.stderr)
        return 1
    import ctypes.wintypes
    import winsound

    try:
        config = load_config()
    except ConfigError as exc:
        print(f"Fehler: {exc}", file=sys.stderr)
        return 1
    clipboard = WindowsClipboard()
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    if not user32.RegisterHotKey(None, 1, _MOD_CONTROL | _MOD_ALT | _MOD_NOREPEAT, ord("P")):
        print("Strg+Alt+P ist schon belegt.", file=sys.stderr)
        return 1
    print("Bereit: Strg+C, dann Strg+Alt+P, dann Strg+V. Beenden mit dem Schließen dieses Fensters.")
    message = ctypes.wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
        if message.message == _WM_HOTKEY:
            changed, text = check(clipboard, config)
            print(text)
            winsound.MessageBeep(winsound.MB_OK if changed else winsound.MB_ICONHAND)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
