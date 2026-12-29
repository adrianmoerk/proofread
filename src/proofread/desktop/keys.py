"""Pressing Ctrl+C and friends with wtype, dotool, ydotool or xdotool."""

from __future__ import annotations

import os
from pathlib import Path
import socket
import stat
from typing import Mapping

from .run import succeeds, which

_PAUSE_MS = 35  # between two shortcuts, so that "select all" is done before "copy"
# Key positions from linux/input-event-codes.h, for ydotool.
_KEY_CODES = {"ctrl": 29, "shift": 42, "a": 30, "c": 46, "v": 47, "Right": 106, "Insert": 110}


class Typer:
    """`press("ctrl+a", "ctrl+c")` presses one shortcut after the other."""

    tool = ""
    # wtype brings its own key map, which X11 apps read wrong: they'd get other keys.
    reaches_xwayland = True

    def __init__(self, env: Mapping[str, str]) -> None:
        self._env = env

    def problem(self) -> str:
        """Why it can't be used, or an empty string."""
        return "" if which(self.tool) else f"{self.tool} ist nicht installiert"

    def press(self, *shortcuts: str) -> bool:
        raise NotImplementedError


class Wtype(Typer):
    """For compositors with the virtual keyboard protocol: niri, Hyprland, Sway and others."""

    tool = "wtype"
    reaches_xwayland = False

    def press(self, *shortcuts: str) -> bool:
        argv = [self.tool]
        for index, shortcut in enumerate(shortcuts):
            *modifiers, key = shortcut.split("+")
            argv += ["-s", str(_PAUSE_MS)] if index else []
            argv += [arg for name in modifiers for arg in ("-M", name)]
            argv += ["-k", key]
            argv += [arg for name in reversed(modifiers) for arg in ("-m", name)]
        return succeeds(argv, timeout=2.0)


class Xdotool(Typer):
    tool = "xdotool"

    def press(self, *shortcuts: str) -> bool:
        return succeeds([self.tool, "key", "--clearmodifiers", "--delay", str(_PAUSE_MS), *shortcuts], timeout=2.0)


class Dotool(Typer):
    """A virtual keyboard in the kernel. Needs write access to /dev/uinput, or dotoold."""

    tool = "dotool"
    uinput = "/dev/uinput"

    def _daemon_is_there(self) -> bool:
        try:
            pipe = self._env.get("DOTOOL_PIPE") or "/tmp/dotool-pipe"
            return stat.S_ISFIFO(os.stat(pipe).st_mode) and os.access(pipe, os.W_OK) and which("dotoolc") is not None
        except OSError:
            return False

    def problem(self) -> str:
        if self._daemon_is_there():
            return ""
        return super().problem() or (
            "" if os.access(self.uinput, os.W_OK) else f"dotool hat keinen Zugriff auf {self.uinput} (Gruppe „input“)"
        )

    def press(self, *shortcuts: str) -> bool:
        actions = f"keydelay {_PAUSE_MS}\n" + "".join(f"key {shortcut.lower()}\n" for shortcut in shortcuts)
        tools = (["dotoolc"] if self._daemon_is_there() else []) + [self.tool]
        return any(succeeds([tool], data=actions.encode(), timeout=4.0) for tool in tools)


class Ydotool(Typer):
    """The same through the ydotoold daemon. Sends key positions, whatever the layout."""

    tool = "ydotool"

    def _socket(self) -> str:
        """The socket of a running ydotoold 1.x. Connecting sends nothing."""
        runtime = self._env.get("XDG_RUNTIME_DIR")
        candidates = (
            self._env.get("YDOTOOL_SOCKET"),
            str(Path(runtime) / ".ydotool_socket") if runtime else None,
            "/tmp/.ydotool_socket",
        )
        for path in filter(None, candidates):
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as probe:
                try:
                    probe.connect(path)
                    return path
                except OSError:
                    continue
        return ""

    def problem(self) -> str:
        return super().problem() or ("" if self._socket() else "ydotoold läuft nicht oder ist nicht erreichbar")

    def press(self, *shortcuts: str) -> bool:
        path = self._socket()
        events = []
        for shortcut in shortcuts:
            codes = [_KEY_CODES[name] for name in shortcut.split("+")]
            events += [f"{code}:1" for code in codes] + [f"{code}:0" for code in reversed(codes)]
        env = {**self._env, "YDOTOOL_SOCKET": path}
        return bool(path) and succeeds([self.tool, "key", "--key-delay", "20", *events], timeout=4.0, env=env)
