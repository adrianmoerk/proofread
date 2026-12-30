"""Clipboard access with wl-clipboard, xclip or xsel, without ever losing what was in it.

These tools offer one format at a time. HTML alone would be worse than none: a terminal or a
plain text field would get nothing, or the tags. So set_html() starts a process of its own,
which owns the clipboard until something else is copied, just like wl-copy and xclip do:

- Wayland: it speaks ext_data_control_v1, or wlr's older version of it, with the compositor.
  That is how wl-copy works too, and needs no window and no focus. GTK can offer several
  formats (Gdk.ContentProvider.new_union), but not here: it uses wl_data_device, for which
  the compositor wants the serial number of a key press in a focused window of the same
  process. After the popup has closed there is none, and the request is ignored silently.
- X11, and GNOME through XWayland: GDK, because X11 doesn't ask for the focus.

The process only reports success once it has the clipboard, and gives up after a short time.
Without data control (GNOME without xclip), without GDK, or when anything else goes wrong,
set_html() copies the plain text the usual way. So it never waits long, and there is always
at least what set_text() would have copied.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
import select
import signal
import socket
import struct
import sys
import threading
import time
from typing import Callable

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
_HTML = "text/html"
MAX_BACKUP_BYTES = 10 * 1024 * 1024
# How long the process of set_html() may take to get the clipboard, and to start and end.
_OWNER_TIMEOUT_S = 1.5
_OWNER_START = (
    "import json, sys; sys.path[:0] = json.loads(sys.argv[1]); "
    "from proofread.desktop.clipboard import own_clipboard; sys.exit(own_clipboard(sys.argv[2]))"
)


@dataclass(frozen=True)
class Snapshot:
    """What was in the clipboard. Not `ok`: unknown, so it must not be overwritten."""

    ok: bool
    was_empty: bool = False
    mime_type: str = ""
    data: bytes = b""
    sensitive: bool = False
    error: str = ""
    html: bytes = b""  # offered together with `data`, which is plain text then


def _is_sensitive(types: list[str]) -> bool:
    """Password managers mark their entries, for example with x-kde-passwordManagerHint."""
    return any("password" in t.lower() or "secret" in t.lower() for t in types)


def _best_type(content: list[str]) -> str:
    # Browsers offer an image together with HTML that only links to it.
    if "image/png" in content and not any(t in content for t in (*_PREFERRED_TYPES[:2], *_TEXT_TYPES)):
        return "image/png"
    return next((t for t in _PREFERRED_TYPES if t in content), content[0] if content else "")


def _decoded_html(data: bytes) -> str:
    """Some versions of Firefox write UTF-16. Empty if it's neither that nor UTF-8."""
    try:
        text = data.decode("utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig")
    except UnicodeDecodeError:
        return ""
    text = text.rstrip("\0")
    return "" if "\0" in text else text


class Clipboard:
    """Shared logic; the subclasses only know their tool."""

    # Whether the tool lists the offered types. Without them a password can't be told
    # from normal text, so nothing may be read, overwritten or restored automatically.
    can_inspect = True
    # What set_marker() wrote last. It may be marked like a password, but is none.
    _marker = ""
    # How own_clipboard() can offer several formats here; empty where it can't.
    _owner = ""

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
        html = b""
        if chosen in _TEXT_TYPES and _HTML in content and self._owner:
            html = self._read(_HTML) or b""
            if len(html) + len(data) > MAX_BACKUP_BYTES:
                html = b""  # as before: the text alone
        return Snapshot(ok=True, mime_type=chosen, data=data, html=html)

    def holds_secret(self) -> bool:
        """Whether a password is in the clipboard now, without reading it."""
        return _is_sensitive(self._types()[0])

    def restore(self, snapshot: Snapshot) -> None:
        self._marker = ""
        if not snapshot.ok or snapshot.sensitive:
            return
        if snapshot.was_empty:
            self.clear()
        elif not (snapshot.html and self._write_both(snapshot.html, snapshot.data)):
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

    def html(self, *, primary: bool = False) -> str:
        """The formatted version of text(), or empty if there is none."""
        types, error = self._types(primary=primary)
        if error or not self._owner or _HTML not in types or _is_sensitive(types):
            return ""
        data = self._read(_HTML, primary=primary) or b""
        return _decoded_html(data) if len(data) <= MAX_BACKUP_BYTES else ""

    def highlighted(self) -> str | None:
        """The primary selection, or None if there is no way to know what is highlighted."""
        types, error = self._types(primary=True)
        return None if error or _is_sensitive(types) else self.text(primary=True)

    def set_text(self, text: str) -> bool:
        self._marker = ""
        return self._write(text.encode("utf-8"), "text/plain;charset=utf-8")

    def _write_both(self, html: bytes, plain: bytes) -> bool:
        """Offer both formats. False: not possible here, and the clipboard has to be written again."""
        if not self._owner:
            return False
        # Isolated, so that nothing in the current directory gets imported. But it needs the
        # same modules, and Nix doesn't put those where Python looks for them.
        path = json.dumps([entry for entry in sys.path if os.path.isabs(entry)])
        argv = [sys.executable, "-I", "-c", _OWNER_START, path, self._owner]
        if succeeds(argv, data=struct.pack("=I", len(html)) + html + plain, timeout=_OWNER_TIMEOUT_S + 1.0):
            return True
        self._owner = ""  # don't wait for it again
        return False

    def set_html(self, html: str, plain: str) -> bool:
        """Copy formatted text. Apps that don't know HTML get `plain`, and where only one
        format is possible, every app does. False: nothing was copied at all."""
        self._marker = ""
        return self._write_both(html.encode("utf-8"), plain.encode("utf-8")) or self.set_text(plain)

    def set_marker(self, marker: str) -> bool:
        """Like set_text(), for text that only shows whether the app has copied something.
        Where it's possible, clipboard managers are told not to keep it."""
        self._marker = marker
        return self._write(marker.encode("utf-8"), "text/plain;charset=utf-8")


class WlClipboard(Clipboard):
    _owner = "wayland"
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

    _owner = "x11"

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


# ----- the process that owns the clipboard for set_html() -----

_Offers = dict[str, bytes]


def own_clipboard(kind: str) -> int:
    """Runs in a new process: read the content from stdin, leave a process behind that offers
    it, and return 0 as soon as that has the clipboard."""
    content = sys.stdin.buffer.read()
    size = struct.unpack_from("=I", content)[0] + 4
    html, plain = content[4:size], content[size:]
    names = ["text/plain;charset=utf-8", "text/plain"]
    if kind == "wayland":  # GDK adds the names that X11 apps ask for by itself
        names += ["UTF8_STRING", "STRING", "TEXT"]
    offers = {_HTML: html, **dict.fromkeys(names, plain)}
    serve = {"wayland": _serve_wayland, "x11": _serve_x11}[kind]

    ready, report = os.pipe()
    child = os.fork()
    if child:
        os.close(report)
        if select.select([ready], [], [], _OWNER_TIMEOUT_S)[0] and os.read(ready, 1):
            return 0
        # It must not take the clipboard later, after the plain text was copied instead.
        os.kill(child, signal.SIGKILL)
        os.waitpid(child, 0)
        return 1
    code = 1
    try:
        os.close(ready)
        os.setsid()
        os.chdir("/")
        null = os.open(os.devnull, os.O_RDWR)
        for stream in (0, 1, 2):
            os.dup2(null, stream)

        def announce() -> None:
            os.write(report, b"1")
            os.close(report)

        serve(offers, announce)
        code = 0
    finally:
        os._exit(code)  # also after an exception: only the parent may return


def _serve_x11(offers: _Offers, announce: Callable[[], None]) -> None:
    import gi

    os.environ["GDK_BACKEND"] = "x11"  # also on GNOME, where it would take Wayland
    gi.require_version("Gdk", "4.0")
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gdk, GLib, Gtk

    display = Gdk.Display.get_default() if Gtk.init_check() else None
    if display is None:
        return
    clipboard = display.get_clipboard()
    providers = [Gdk.ContentProvider.new_for_bytes(name, GLib.Bytes.new(data)) for name, data in offers.items()]
    if not clipboard.set_content(Gdk.ContentProvider.new_union(providers)):
        return
    loop = GLib.MainLoop()
    clipboard.connect("notify::local", lambda *_args: None if clipboard.is_local() else loop.quit())
    display.sync()
    if clipboard.is_local():
        announce()
        loop.run()


class _WaylandConnection:
    """The few messages of the Wayland protocol that are needed here."""

    def __init__(self) -> None:
        if inherited := os.environ.get("WAYLAND_SOCKET"):
            self.socket = socket.socket(fileno=int(inherited))
        else:
            self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            name = os.environ.get("WAYLAND_DISPLAY") or "wayland-0"
            self.socket.connect(os.path.join(os.environ.get("XDG_RUNTIME_DIR", ""), name))
        self._data = b""
        self.fds: list[int] = []
        self._last_id = 1

    def new_id(self) -> int:
        self._last_id += 1
        return self._last_id

    def send(self, target: int, opcode: int, *args: int | str) -> None:
        body = b""
        for arg in args:
            if isinstance(arg, int):
                body += struct.pack("=I", arg)
            else:
                text = arg.encode() + b"\0"
                body += struct.pack("=I", len(text)) + text + b"\0" * (-len(text) % 4)
        self.socket.sendall(struct.pack("=II", target, (len(body) + 8) << 16 | opcode) + body)

    def receive(self) -> tuple[int, int, bytes]:
        """The next (object, opcode, arguments). File descriptors go to `fds`."""
        while True:
            if len(self._data) >= 8:
                target, size = struct.unpack_from("=II", self._data)
                size, opcode = size >> 16, size & 0xFFFF
                if len(self._data) >= size:
                    body, self._data = self._data[8:size], self._data[size:]
                    if target == 1 and opcode == 0:
                        raise OSError("Wayland protocol error")
                    return target, opcode, body
            data, fds, _flags, _address = socket.recv_fds(self.socket, 65536, 28)
            if not data:
                raise OSError("The compositor closed the connection")
            self._data += data
            self.fds += fds


def _text_argument(body: bytes, start: int = 0) -> str:
    size = struct.unpack_from("=I", body, start)[0]
    return body[start + 4 : start + 3 + size].decode()


def _send_content(fd: int, data: bytes) -> None:
    try:
        with open(fd, "wb") as pipe:
            pipe.write(data)
    except OSError:
        pass  # the app didn't want all of it


def _serve_wayland(offers: _Offers, announce: Callable[[], None]) -> None:
    connection = _WaylandConnection()
    send, receive = connection.send, connection.receive

    registry, synced = connection.new_id(), connection.new_id()
    send(1, 1, registry)
    send(1, 0, synced)
    found: dict[str, int] = {}
    while (event := receive())[0] != synced:
        target, opcode, body = event
        if target == registry and opcode == 0:
            found.setdefault(_text_argument(body, 4), struct.unpack_from("=I", body)[0])

    interface = next(name for name in ("ext_data_control_manager_v1", "zwlr_data_control_manager_v1") if name in found)
    seat, manager, source, device = (connection.new_id() for _ in range(4))
    send(registry, 0, found["wl_seat"], "wl_seat", 1, seat)
    send(registry, 0, found[interface], interface, 1, manager)
    send(manager, 0, source)
    for name in offers:
        send(source, 0, name)
    send(manager, 1, device, seat)
    send(device, 0, source)
    synced = connection.new_id()
    send(1, 0, synced)

    transfers: list[threading.Thread] = []
    while True:
        target, opcode, body = receive()
        if target == synced:
            announce()  # no protocol error until here, so the compositor accepted it
        elif target == source and opcode == 0:
            # In a thread, because an app that doesn't read must not block the others.
            data = offers.get(_text_argument(body), b"")
            thread = threading.Thread(target=_send_content, args=(connection.fds.pop(0), data), daemon=True)
            thread.start()
            transfers = [t for t in transfers if t.is_alive()] + [thread]
        elif target == source and opcode == 1:  # something else was copied
            break
        elif target == device and opcode == 2:  # the seat is gone
            break
        elif target == device and opcode in (1, 3) and body != b"\0\0\0\0":
            # What others offer, such as each newly highlighted text. Not needed: destroy it.
            send(struct.unpack("=I", body)[0], 1)
    deadline = time.monotonic() + 5
    for thread in transfers:
        thread.join(max(0.0, deadline - time.monotonic()))
