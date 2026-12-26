"""Which window has the focus, and giving it back: one class for each way to ask."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any, Iterator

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


def _json(argv: list[str]) -> Any:
    raw = output(argv)
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def _is_xwayland_bridge(pid: object) -> bool:
    """X11 apps reach niri through xwayland-satellite, which then owns their windows."""
    try:
        return "xwayland-sat" in Path(f"/proc/{int(pid)}/comm").read_text(encoding="utf-8")  # type: ignore[call-overload]
    except (OSError, TypeError, ValueError):
        return False


class NiriWindows(Windows):
    can_identify = True

    def active(self) -> Window:
        data = _json(["niri", "msg", "--json", "focused-window"])
        if not isinstance(data, dict):
            return Window()
        return Window(data.get("id"), str(data.get("app_id") or ""), _is_xwayland_bridge(data.get("pid")))

    def focus(self, window_id: WindowId | None) -> bool:
        return window_id is not None and succeeds(["niri", "msg", "action", "focus-window", "--id", str(window_id)])

    def popups(self) -> list[tuple[WindowId, int | None]]:
        data = _json(["niri", "msg", "--json", "windows"])
        rows = data if isinstance(data, list) else []
        return [(row["id"], row.get("pid")) for row in rows if row.get("app_id") == APP_ID]


class HyprlandWindows(Windows):
    can_identify = True

    def active(self) -> Window:
        data = _json(["hyprctl", "-j", "activewindow"])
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
            if (output(["hyprctl", "dispatch", *dispatcher]) or b"").strip() == b"ok":
                return True
        return False

    def popups(self) -> list[tuple[WindowId, int | None]]:
        data = _json(["hyprctl", "-j", "clients"])
        rows = data if isinstance(data, list) else []
        return [(str(row["address"]), row.get("pid")) for row in rows if row.get("class") == APP_ID]


class SwayWindows(Windows):
    can_identify = True

    def _windows(self) -> Iterator[dict[str, Any]]:
        todo = [_json(["swaymsg", "-t", "get_tree", "--raw"])]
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
        return window_id is not None and succeeds(["swaymsg", f"[con_id={window_id}] focus"])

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
