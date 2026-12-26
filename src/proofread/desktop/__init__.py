"""Finds out which desktop is running and which of its tools can be used.

docs/desktops.md lists what works where.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import stat
from typing import Mapping

from .clipboard import Clipboard, WlClipboard, Xclip, Xsel
from .keys import Dotool, Typer, Wtype, Xdotool, Ydotool
from .run import which
from .windows import HyprlandWindows, NiriWindows, SwayWindows, Windows, XdotoolWindows

# A Wayland compositor that none of the others describes.
OTHER_WAYLAND = "wayland"
NAMES = {
    "niri": "Niri",
    "hyprland": "Hyprland",
    "sway": "Sway",
    "kde": "KDE Plasma (Wayland)",
    "gnome": "GNOME (Wayland)",
    "x11": "X11",
    OTHER_WAYLAND: "Wayland",
}


class DesktopError(RuntimeError):
    """The popup can't work here; the message says what is missing."""


@dataclass(frozen=True)
class Desktop:
    name: str
    windows: Windows
    clipboard: Clipboard
    typer: Typer | None
    typer_problem: str = ""  # why there is no typer


def _is_socket(path: Path | str) -> bool:
    try:
        return stat.S_ISSOCK(os.stat(path).st_mode)
    except OSError:
        return False


def _running_compositors(env: Mapping[str, str]) -> list[str]:
    """Compositors whose socket exists. A variable alone can be left over from another session."""
    found = []
    if env.get("NIRI_SOCKET") and _is_socket(env["NIRI_SOCKET"]):
        found.append("niri")
    signature = env.get("HYPRLAND_INSTANCE_SIGNATURE")
    if signature:
        roots = (Path(env.get("XDG_RUNTIME_DIR") or "/tmp") / "hypr", Path("/tmp/hypr"))
        if any(_is_socket(root / signature / ".socket.sock") for root in roots):
            found.append("hyprland")
    if env.get("SWAYSOCK") and _is_socket(env["SWAYSOCK"]):
        found.append("sway")
    return found


def session_names(env: Mapping[str, str]) -> list[str]:
    """What the session calls itself, such as ["ubuntu", "gnome"]."""
    return [name.strip().lower() for name in (env.get("XDG_CURRENT_DESKTOP") or "").split(":") if name.strip()]


def detect(env: Mapping[str, str]) -> str:
    """The name of the running desktop. Raises DesktopError without a graphical session."""
    session = session_names(env)
    running = _running_compositors(env)
    if running:
        return next((name for name in running if name in session), running[0])
    if env.get("WAYLAND_DISPLAY") and env.get("XDG_SESSION_TYPE") != "x11":
        known = ("niri", "hyprland", "sway", "kde", "gnome")
        return next((name for name in known if name in session), OTHER_WAYLAND)
    if env.get("DISPLAY"):
        return "x11"
    raise DesktopError("Keine grafische Sitzung gefunden (weder WAYLAND_DISPLAY noch DISPLAY ist gesetzt).")


def open_windows(name: str) -> Windows:
    if name == "x11":
        return XdotoolWindows() if which("xdotool") else Windows()
    if name == "kde":
        return XdotoolWindows("kdotool") if which("kdotool") else Windows()
    kinds = {"niri": NiriWindows, "hyprland": HyprlandWindows, "sway": SwayWindows}
    return kinds.get(name, Windows)()


def _open_clipboard(name: str, env: Mapping[str, str]) -> Clipboard:
    if name == "x11":
        if which("xclip"):
            return Xclip()
        if which("xsel"):
            return Xsel()
        raise DesktopError("Für die Zwischenablage fehlt xclip. Bitte installieren.")
    if name == "gnome" and env.get("DISPLAY") and which("xclip"):
        return Xclip()
    if which("wl-copy") and which("wl-paste"):
        return WlClipboard()
    raise DesktopError("Für die Zwischenablage fehlt wl-clipboard. Bitte installieren.")


def _open_typer(name: str, env: Mapping[str, str]) -> tuple[Typer | None, str]:
    # KWin and Mutter don't offer the protocol wtype needs. The other two create a
    # virtual keyboard in the kernel, which works everywhere but needs permission.
    kinds: tuple[type[Typer], ...] = (Wtype, Dotool, Ydotool)
    if name == "x11":
        kinds = (Xdotool,)
    elif name in ("kde", "gnome"):
        kinds = (Dotool, Ydotool)
    problems = []
    for kind in kinds:
        typer = kind(env)
        problem = typer.problem()
        if not problem:
            return typer, ""
        problems.append(problem)
    return None, "; ".join(problems)


def open_desktop(name: str = "auto", env: Mapping[str, str] | None = None) -> Desktop:
    env = os.environ if env is None else env
    name = detect(env) if name == "auto" else name
    typer, problem = _open_typer(name, env)
    return Desktop(name, open_windows(name), _open_clipboard(name, env), typer, problem)
