"""Which window has the focus, and giving it back: one class for each way to ask.

Niri, Hyprland and Sway are asked through their socket, which takes less than a millisecond.
Their command line tools take about 30 and are only used if the socket doesn't answer.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import socket
import struct
import time
from typing import Any, Callable, Iterator

from ..popup import APP_ID
from .run import output, succeeds

WindowId = int | str

_TERMINALS = {
    "alacritty",
    "blackbox",
    "com.mitchellh.ghostty",
    "com.raggesilver.blackbox",
    "com.system76.cosmicterm",
    "contour",
    "foot",
    "footclient",
    "ghostty",
    "kgx",
    "kitty",
    "konsole",
    "org.gnome.console",
    "org.gnome.ptyxis",
    "org.kde.konsole",
    "org.kde.yakuake",
    "org.wezfurlong.wezterm",
    "ptyxis",
    "rio",
    "st",
    "st-256color",
    "terminator",
    "tilix",
    "urxvt",
    "xterm",
    "yakuake",
}

# Text must never be captured from these or sent to a language model. Parts of names,
# so that "com.bitwarden.desktop" and "keepassxc" are found alike.
_SECRET_APPS = (
    "1password",
    "askpass",
    "bitwarden",
    "enpass",
    "gcr-prompter",
    "keepass",
    "kwallet",
    "lastpass",
    "onepassword",
    "pinentry",
    "polkit",
    "proton-pass",
    "proton pass",
    "protonpass",
    "qtpass",
    "seahorse",
    "secrets",
)


@dataclass(frozen=True)
class Window:
    """The focused window. Without an id nothing is known about it."""

    id: WindowId | None = None
    app_id: str = ""
    xwayland: bool = False

    @property
    def is_terminal(self) -> bool:
        app = self.app_id.lower()
        return app in _TERMINALS or "terminal" in app

    def is_secret(self, also: tuple[str, ...] = ()) -> bool:
        app = self.app_id.lower()
        return bool(app) and any(name and name in app for name in (*_SECRET_APPS, *also))


class Windows:
    """Fallback for desktops that tell nobody about their windows: all stays unknown."""

    can_identify = False
    focus_timeout_s = 0.4  # how long a window may take to get the focus back

    def active(self) -> Window:
        return Window()

    def active_id(self) -> WindowId | None:
        return self.active().id

    def focus(self, _window_id: WindowId | None) -> bool:
        return False

    def popups(self) -> list[tuple[WindowId, int | None]]:
        """(window id, process id) of every open popup."""
        return []

    def find_popup(self, holder: str) -> WindowId | None:
        """The open popup; the one of process `holder`, if zsh or Neovim have one open too."""
        found = sorted(self.popups(), key=lambda popup: str(popup[1]) != holder)
        return found[0][0] if found else None


def _parsed(raw: bytes | None) -> Any:
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def _json(argv: list[str]) -> Any:
    return _parsed(output(argv))


def _is_xwayland_bridge(pid: object) -> bool:
    """X11 apps reach niri through xwayland-satellite, which then owns their windows."""
    try:
        return "xwayland-sat" in Path(f"/proc/{int(pid)}/comm").read_text(encoding="utf-8")  # type: ignore[call-overload]
    except (OSError, TypeError, ValueError):
        return False


_SOCKET_TIMEOUT_S = 0.5


def _exchange(path: str | Path, request: bytes, is_complete: Callable[[bytes], bool] | None = None) -> bytes | None:
    """Send a request to a Unix socket and return the answer, or None if that didn't work.

    Without `is_complete`, the answer ends when the other side closes the connection.
    """
    deadline = time.monotonic() + _SOCKET_TIMEOUT_S
    answer = b""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(_SOCKET_TIMEOUT_S)
            connection.connect(str(path))
            connection.sendall(request)
            while is_complete is None or not is_complete(answer):
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                connection.settimeout(left)
                chunk = connection.recv(65536)
                if not chunk:
                    return answer if is_complete is None else None
                answer += chunk
    except OSError:
        return None
    return answer


class NiriWindows(Windows):
    """One JSON value per line. The answer is {"Ok": ...} or {"Err": "message"}."""

    can_identify = True

    @staticmethod
    def _request(request: object) -> Any:
        """What is in "Ok", or None."""
        path = os.environ.get("NIRI_SOCKET")
        if not path:
            return None
        raw = _exchange(path, json.dumps(request).encode() + b"\n", lambda answer: answer.endswith(b"\n"))
        reply = _parsed(raw)
        return reply.get("Ok") if isinstance(reply, dict) else None

    def _ask(self, request: str, command: str) -> Any:
        reply = self._request(request)
        if isinstance(reply, dict) and request in reply:
            return reply[request]
        return _json(["niri", "msg", "--json", command])

    def active(self) -> Window:
        data = self._ask("FocusedWindow", "focused-window")
        if not isinstance(data, dict):
            return Window()
        return Window(data.get("id"), str(data.get("app_id") or ""), _is_xwayland_bridge(data.get("pid")))

    def focus(self, window_id: WindowId | None) -> bool:
        if window_id is None:
            return False
        if self._request({"Action": {"FocusWindow": {"id": window_id}}}) is not None:
            return True
        return succeeds(["niri", "msg", "action", "focus-window", "--id", str(window_id)])

    def popups(self) -> list[tuple[WindowId, int | None]]:
        data = self._ask("Windows", "windows")
        rows = data if isinstance(data, list) else []
        return [(row["id"], row.get("pid")) for row in rows if row.get("app_id") == APP_ID]


class HyprlandWindows(Windows):
    """The request is a hyprctl command, with "j/" in front for JSON. Hyprland closes the
    connection after its answer."""

    can_identify = True

    @staticmethod
    def _request(request: str) -> bytes | None:
        signature = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
        if not signature:
            return None
        root = Path(os.environ.get("XDG_RUNTIME_DIR") or "/tmp") / "hypr"
        return _exchange(root / signature / ".socket.sock", request.encode())

    def _ask(self, command: str) -> Any:
        data = _parsed(self._request(f"j/{command}"))
        return _json(["hyprctl", "-j", command]) if data is None else data

    def active(self) -> Window:
        data = self._ask("activewindow")
        if not isinstance(data, dict) or not data.get("address"):
            return Window()
        return Window(str(data["address"]), str(data.get("class") or ""), bool(data.get("xwayland")))

    def focus(self, window_id: WindowId | None) -> bool:
        if window_id is None:
            return False
        # Since 0.55 a dispatcher is a Lua expression. hyprctl reports most errors only
        # in its output, not with its exit code.
        address = f"address:{window_id}"
        for dispatcher in ([f'hl.dsp.focus({{ window = "{address}" }})'], ["focuswindow", address]):
            answer = self._request(" ".join(["dispatch", *dispatcher]))
            if not answer:
                answer = output(["hyprctl", "dispatch", *dispatcher]) or b""
            if answer.strip() == b"ok":
                return True
        return False

    def popups(self) -> list[tuple[WindowId, int | None]]:
        data = self._ask("clients")
        rows = data if isinstance(data, list) else []
        return [(str(row["address"]), row.get("pid")) for row in rows if row.get("class") == APP_ID]


class SwayWindows(Windows):
    """i3's protocol: "i3-ipc", the length and type of the message, and then the message."""

    can_identify = True
    _HEADER = struct.Struct("=6sII")
    _RUN_COMMAND, _GET_TREE = 0, 4

    def _request(self, kind: int, payload: str = "") -> Any:
        path = os.environ.get("SWAYSOCK")
        if not path:
            return None
        header = self._HEADER

        def is_complete(answer: bytes) -> bool:
            return len(answer) >= header.size and len(answer) >= header.size + header.unpack_from(answer)[1]

        data = payload.encode()
        raw = _exchange(path, header.pack(b"i3-ipc", len(data), kind) + data, is_complete)
        if raw is None or header.unpack_from(raw)[::2] != (b"i3-ipc", kind):
            return None
        return _parsed(raw[header.size :])

    def _windows(self) -> Iterator[dict[str, Any]]:
        tree = self._request(self._GET_TREE)
        todo = [tree if isinstance(tree, dict) else _json(["swaymsg", "-t", "get_tree", "--raw"])]
        while todo:
            node = todo.pop()
            if isinstance(node, dict):
                todo += [*(node.get("nodes") or []), *(node.get("floating_nodes") or [])]
                if node.get("pid"):  # outputs, workspaces and containers have none
                    yield node

    @staticmethod
    def _app_id(node: dict[str, Any]) -> str:
        return str(node.get("app_id") or (node.get("window_properties") or {}).get("class") or "")

    def active(self) -> Window:
        for node in self._windows():
            if node.get("focused"):
                return Window(node["id"], self._app_id(node), node.get("shell") == "xwayland")
        return Window()

    def focus(self, window_id: WindowId | None) -> bool:
        if window_id is None:
            return False
        command = f"[con_id={window_id}] focus"
        reply = self._request(self._RUN_COMMAND, command)
        if isinstance(reply, list) and reply:
            return all(isinstance(result, dict) and result.get("success") is True for result in reply)
        return succeeds(["swaymsg", command])

    def popups(self) -> list[tuple[WindowId, int | None]]:
        return [(node["id"], node.get("pid")) for node in self._windows() if self._app_id(node) == APP_ID]


class XdotoolWindows(Windows):
    """X11 with xdotool, and KDE Plasma on Wayland with its look-alike kdotool."""

    can_identify = True

    def __init__(self, tool: str = "xdotool") -> None:
        self._tool = tool
        if tool == "kdotool":  # loads a script into KWin each time
            self.focus_timeout_s = 1.2

    def _line(self, *argv: str) -> str:
        return (output([self._tool, *argv]) or b"").decode("utf-8", errors="replace").strip()

    def active_id(self) -> WindowId | None:
        return self._line("getactivewindow") or None

    def active(self) -> Window:
        window_id = self.active_id()
        if window_id is None:
            return Window()
        app_id = self._line("getwindowclassname", str(window_id))
        if not app_id and self._tool == "xdotool":  # older than 2021
            raw = (output(["xprop", "-id", str(window_id), "WM_CLASS"]) or b"").decode("utf-8", errors="replace")
            app_id = raw.rsplit('"', 2)[1] if raw.count('"') >= 2 else ""
        return Window(window_id, app_id)

    def focus(self, window_id: WindowId | None) -> bool:
        return window_id is not None and succeeds([self._tool, "windowactivate", str(window_id)])

    def popups(self) -> list[tuple[WindowId, int | None]]:
        pattern = "^" + APP_ID.replace(".", r"\.") + "$"
        only_mapped = ["--onlyvisible"] if self._tool == "xdotool" else []
        found = self._line("search", *only_mapped, "--class", pattern).split()
        pids = ((window_id, self._line("getwindowpid", window_id)) for window_id in found)
        return [(window_id, int(pid) if pid.isdigit() else None) for window_id, pid in pids]
