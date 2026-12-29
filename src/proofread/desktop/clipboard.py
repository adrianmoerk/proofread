"""Clipboard access with wl-clipboard, xclip or xsel, without ever losing what was in it."""

from __future__ import annotations

from dataclasses import dataclass

from .run import capture, output, succeeds

_NOT_CONTENT = ("SAVE_TARGETS", "TARGETS", "TIMESTAMP", "MULTIPLE", "DELETE")
_TEXT_TYPES = ("text/plain;charset=utf-8", "UTF8_STRING", "text/plain")
# The tools can put back only one type. Copied files are more than a list of their names, but
# HTML comes after plain text: on its own, a terminal would paste its tags.
_PREFERRED_TYPES = (
    "x-special/gnome-copied-files",
    "text/uri-list",
    "text/plain;charset=utf-8",
    "text/plain",
    "UTF8_STRING",
    "text/html",
    "image/png",
)
MAX_BACKUP_BYTES = 10 * 1024 * 1024


@dataclass(frozen=True)
class Snapshot:
    """What was in the clipboard. Not `ok`: unknown, so it must not be overwritten."""

    ok: bool
    was_empty: bool = False
    mime_type: str = ""
    data: bytes = b""
    sensitive: bool = False
    error: str = ""


def _is_sensitive(types: list[str]) -> bool:
    """Password managers mark their entries, for example with x-kde-passwordManagerHint."""
    return any("password" in t.lower() or "secret" in t.lower() for t in types)


def _best_type(content: list[str]) -> str:
    # Browsers offer an image together with HTML that only links to it.
    if "image/png" in content and not any(t in content for t in (*_PREFERRED_TYPES[:2], *_TEXT_TYPES)):
        return "image/png"
    return next((t for t in _PREFERRED_TYPES if t in content), content[0] if content else "")


class Clipboard:
    """Shared logic; the subclasses only know their tool."""

    # Whether the tool lists the offered types. Without them a password can't be told
    # from normal text, so nothing may be read, overwritten or restored automatically.
    can_inspect = True
    # What set_marker() wrote last. It may be marked like a password, but is none.
    _marker = ""

    def _types(self, *, primary: bool = False) -> tuple[list[str], str]:
        """(offered types, error message)."""
        raise NotImplementedError

    def _read(self, mime_type: str, *, primary: bool = False, timeout: float = 1.0) -> bytes | None:
        raise NotImplementedError

    def _write(self, data: bytes, mime_type: str) -> bool:
        raise NotImplementedError

    def clear(self) -> bool:
        raise NotImplementedError

    def backup(self) -> Snapshot:
        """Copy the clipboard without disturbing it, and without reading passwords."""
        types, error = self._types()
        if error:
            return Snapshot(ok=False, error=error)
        if not types:
            return Snapshot(ok=True, was_empty=True)
        if _is_sensitive(types):
            return Snapshot(ok=True, sensitive=True)
        content = [t for t in types if not t.startswith(_NOT_CONTENT)]
        chosen = _best_type(content)
        if not chosen:
            return Snapshot(ok=False, error="Unbekannter Zwischenablage-Typ")
        data = self._read(chosen, timeout=2.0)
        if data is None:
            return Snapshot(ok=False, error="Zwischenablage konnte nicht gelesen werden")
        if len(data) > MAX_BACKUP_BYTES:
            return Snapshot(ok=False, error=f"Zwischenablage größer als {MAX_BACKUP_BYTES // (1024 * 1024)} MB")
        return Snapshot(ok=True, mime_type=chosen, data=data)

    def holds_secret(self) -> bool:
        """Whether a password is in the clipboard now, without reading it."""
        return _is_sensitive(self._types()[0])

    def restore(self, snapshot: Snapshot) -> None:
        self._marker = ""
        if not snapshot.ok or snapshot.sensitive:
            return
        if snapshot.was_empty:
            self.clear()
        else:
            self._write(snapshot.data, snapshot.mime_type)

    def text(self, *, primary: bool = False) -> str:
        """The text in the clipboard, or in the primary selection (what is highlighted)."""
        types, error = self._types(primary=primary)
        sensitive = _is_sensitive(types)
        if error or (sensitive and (primary or not self._marker)):
            return ""
        known = [t for t in _TEXT_TYPES if t in types]
        known += [t for t in types if t.lower().startswith("text/plain") or t in ("STRING", "TEXT")]
        text = (self._read(known[0], primary=primary) or b"").decode("utf-8", errors="replace") if known else ""
        return "" if sensitive and text != self._marker else text

    def highlighted(self) -> str | None:
        """The primary selection, or None if there is no way to know what is highlighted."""
        types, error = self._types(primary=True)
        return None if error or _is_sensitive(types) else self.text(primary=True)

    def set_text(self, text: str) -> bool:
        self._marker = ""
        return self._write(text.encode("utf-8"), "text/plain;charset=utf-8")

    def set_marker(self, marker: str) -> bool:
        """Like set_text(), for text that only shows whether the app has copied something.
        Where it's possible, clipboard managers are told not to keep it."""
        self._marker = marker
        return self._write(marker.encode("utf-8"), "text/plain;charset=utf-8")


class WlClipboard(Clipboard):
    _knows_sensitive = True  # until wl-copy turns out to be too old for --sensitive

    def _types(self, *, primary: bool = False) -> tuple[list[str], str]:
        done = capture(["wl-paste", *(["--primary"] if primary else []), "--list-types"])
        if done is None:
            return [], "wl-paste fehlt oder antwortet nicht"
        if done.returncode != 0:
            message = done.stderr.decode("utf-8", errors="replace").strip()
            if "nothing is copied" in message.lower() or "no selection" in message.lower():
                return [], ""
            return [], message or f"wl-paste Fehler ({done.returncode})"
        return [t.strip() for t in done.stdout.decode("utf-8", errors="replace").splitlines() if t.strip()], ""

    def _read(self, mime_type: str, *, primary: bool = False, timeout: float = 1.0) -> bytes | None:
        source = ["--primary"] if primary else []
        return output(["wl-paste", *source, "--no-newline", "--type", mime_type], timeout=timeout)

    def _write(self, data: bytes, mime_type: str) -> bool:
        return succeeds(["wl-copy", "--type", mime_type], data=data)

    def set_marker(self, marker: str) -> bool:
        if self._knows_sensitive:
            self._marker = marker
            argv = ["wl-copy", "--sensitive", "--type", "text/plain;charset=utf-8"]
            if succeeds(argv, data=marker.encode("utf-8")):
                return True
            self._knows_sensitive = False
        return super().set_marker(marker)

    def clear(self) -> bool:
        return succeeds(["wl-copy", "--clear"])


class Xclip(Clipboard):
    """X11, and GNOME on Wayland through XWayland, where wl-paste would need the focus."""

    def _types(self, *, primary: bool = False) -> tuple[list[str], str]:
        done = capture(["xclip", "-selection", "primary" if primary else "clipboard", "-o", "-t", "TARGETS"])
        if done is None:
            return [], "xclip fehlt oder antwortet nicht"
        if done.returncode != 0:
            message = done.stderr.decode("utf-8", errors="replace").strip()
            return [], "" if "not available" in message else message or f"xclip Fehler ({done.returncode})"
        return [t.strip() for t in done.stdout.decode("utf-8", errors="replace").splitlines() if t.strip()], ""

    def _read(self, mime_type: str, *, primary: bool = False, timeout: float = 1.0) -> bytes | None:
        source = "primary" if primary else "clipboard"
        return output(["xclip", "-selection", source, "-o", "-t", mime_type], timeout=timeout)

    def _write(self, data: bytes, mime_type: str) -> bool:
        # xclip offers exactly one type, and UTF8_STRING is what X11 apps ask for.
        target = "UTF8_STRING" if mime_type in _TEXT_TYPES else mime_type
        return succeeds(["xclip", "-selection", "clipboard", "-i", "-t", target], data=data)

    def clear(self) -> bool:
        return self._write(b"", "UTF8_STRING")


class Xsel(Clipboard):
    """Only good for the highlighted text and for copying the result."""

    can_inspect = False

    def _types(self, *, primary: bool = False) -> tuple[list[str], str]:
        return [], "xsel kann den Inhalt nicht prüfen"

    def text(self, *, primary: bool = False) -> str:
        return (output(["xsel", "--primary", "--output"]) or b"").decode("utf-8", errors="replace") if primary else ""

    def _write(self, data: bytes, mime_type: str) -> bool:
        return succeeds(["xsel", "--clipboard", "--input"], data=data)

    def clear(self) -> bool:
        return succeeds(["xsel", "--clipboard", "--clear"])
