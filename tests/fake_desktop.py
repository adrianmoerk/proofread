"""A stand-in for a whole desktop, so that the real code can run its real commands.

FakeDesktop.run() takes the place of subprocess.run() and plays every tool: niri, hyprctl,
swaymsg, xdotool, kdotool, wtype, dotool, ydotool, wl-copy, wl-paste, xclip, xsel,
gsettings and notify-send. They share the windows, the clipboard and the text in the
active window: pressing Ctrl+C there really copies, and Ctrl+V really pastes.
"""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import socket
import subprocess
import sys
from types import SimpleNamespace

KEY_NAMES = {29: "ctrl", 42: "shift", 30: "a", 46: "c", 47: "v", 110: "insert"}
TEXT_TYPES = ["text/plain", "text/plain;charset=utf-8", "UTF8_STRING", "STRING"]


def text_entry(text: str) -> dict:
    return {"types": TEXT_TYPES, "data": text}


class FakeDesktop(SimpleNamespace):
    """The state is in the attributes. `patch` is the environment for this desktop."""

    def __init__(self, directory: str, kind: str, *tools: str, **state: object) -> None:
        super().__init__(
            dir=Path(directory), kind=kind, calls=[], notes=[],
            windows=[{"id": 7, "app": "org.example.Editor", "pid": 70}], active=7,
            content="hallo welt", selection="", clipboard=text_entry("alt"), primary=None,
            gsettings={}, version="0.55.4", lua=True,
            broken=[],  # tools that fail
            hanging=[],  # tools that never end
            deaf=False,  # whether the window ignores keys
        )
        self.write(**state)
        (self.dir / "bin").mkdir()
        for tool in tools:
            self.add(tool)

    def write(self, **changes: object) -> None:
        vars(self).update(changes)

    def add(self, tool: str) -> None:
        """Install a tool: shutil.which() finds this file, run() plays it."""
        (self.dir / "bin" / tool).touch(mode=0o755)

    def run(self, argv: list[str], *, input: bytes = b"", timeout: float = 0, **_options: object) -> object:
        """Takes the place of subprocess.run()."""
        assert isinstance(argv, list) and all(isinstance(arg, str) for arg in argv), argv
        name, *args = argv
        if not (self.dir / "bin" / name).exists():
            raise FileNotFoundError(name)
        self.calls.append(" ".join(argv))
        if name in self.hanging:
            raise subprocess.TimeoutExpired(argv, timeout)
        stdout, stderr, code = io.TextIOWrapper(io.BytesIO(), encoding="utf-8"), "", 0
        try:
            with contextlib.redirect_stdout(stdout):
                sys.exit(1) if name in self.broken else self._play(name, args, input)
        except SystemExit as exc:
            stderr, code = (exc.code, 1) if isinstance(exc.code, str) else ("", exc.code or 0)
        stdout.flush()
        return subprocess.CompletedProcess(argv, code, stdout.buffer.getvalue(), stderr.encode())

    def _play(self, name: str, args: list[str], data: bytes) -> None:
        tools = {
            "niri": niri, "hyprctl": hyprctl, "swaymsg": swaymsg, "xdotool": xdotool, "kdotool": xdotool,
            "wtype": wtype, "ydotool": ydotool, "gsettings": gsettings,
        }
        if name in tools:
            tools[name](self, args)
        elif name in ("dotool", "dotoolc"):
            dotool(self, data)
        elif name == "notify-send":
            self.notes.append(": ".join(args[6:]))
        elif name in ("wl-copy", "wl-paste", "xclip", "xsel"):
            clipboard_tool(self, name, args, data)

    @property
    def patch(self) -> dict[str, str]:
        """Environment variables, with real sockets where the detection looks for them."""
        env = {
            "PATH": str(self.dir / "bin"), "HOME": str(self.dir), "XDG_RUNTIME_DIR": str(self.dir),
            "XDG_CONFIG_HOME": str(self.dir / "config"), "XDG_STATE_HOME": str(self.dir / "state"),
        }
        wayland = {"WAYLAND_DISPLAY": "wayland-9", "XDG_SESSION_TYPE": "wayland"}
        if self.kind == "niri":
            return {**env, **wayland, "NIRI_SOCKET": self.socket("niri.sock")}
        if self.kind == "hyprland":
            self.socket("hypr/sig/.socket.sock")
            return {**env, **wayland, "HYPRLAND_INSTANCE_SIGNATURE": "sig"}
        if self.kind == "sway":
            return {**env, **wayland, "SWAYSOCK": self.socket("sway.sock")}
        return {**env, **{
            "kde": {**wayland, "XDG_CURRENT_DESKTOP": "KDE", "DISPLAY": ":9"},
            "gnome": {**wayland, "XDG_CURRENT_DESKTOP": "ubuntu:GNOME", "DISPLAY": ":9"},
            "wayland": wayland,
            "x11": {"DISPLAY": ":9", "XDG_SESSION_TYPE": "x11", "XDG_CURRENT_DESKTOP": "XFCE"},
        }[self.kind]}

    def socket(self, name: str, kind: int = socket.SOCK_STREAM) -> str:
        path = self.dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with socket.socket(socket.AF_UNIX, kind) as listener:
            if not path.exists():
                listener.bind(str(path))
        return str(path)


# ----- from here on: what the tools do -----


def press(state: FakeDesktop, keys: str) -> None:
    keys = keys.lower()
    if state.deaf:
        return
    if keys == "ctrl+a":
        state.selection = state.content
    elif keys in ("ctrl+c", "ctrl+shift+c", "ctrl+insert") and state.selection:
        state.clipboard = text_entry(state.selection)
    elif keys == "ctrl+v" and state.clipboard:
        old = state.selection
        state.content = state.content.replace(old, state.clipboard["data"]) if old else state.clipboard["data"]


def wtype(state: FakeDesktop, args: list[str]) -> None:
    held: list[str] = []
    while args:
        option, value, *args = args
        if option == "-M":
            held.append(value)
        elif option == "-m":
            held.remove(value)
        elif option == "-k":
            press(state, "+".join([*held, value]))
    if held:
        sys.exit("a modifier stays pressed")


def ydotool(state: FakeDesktop, args: list[str]) -> None:
    held: list[str] = []
    for event in args[args.index("key") + 1:]:
        if ":" not in event:
            continue
        code, down = event.split(":")
        name = KEY_NAMES[int(code)]
        if down == "0":
            held.remove(name)
        elif name in ("ctrl", "shift"):
            held.append(name)
        else:
            press(state, "+".join([*held, name]))
            held.append(name)
    if held:
        sys.exit("a key stays pressed")


def dotool(state: FakeDesktop, data: bytes) -> None:
    for line in data.decode().splitlines():
        action, *values = line.split()
        if action == "key":
            press(state, values[0])


def clipboard_tool(state: FakeDesktop, name: str, args: list[str], data: bytes) -> None:
    where = "primary" if "primary" in args or "--primary" in args else "clipboard"
    entry = vars(state)[where]
    mime = next((args[i + 1] for i, arg in enumerate(args) if arg in ("-t", "--type")), "")
    if name == "wl-copy" or "-i" in args or "--input" in args or "--clear" in args:
        text = data.decode("utf-8", errors="surrogateescape")
        types = TEXT_TYPES if mime in ("", *TEXT_TYPES) else [mime]
        vars(state)[where] = None if "--clear" in args else {"types": types, "data": text}
    elif entry is None:
        sys.exit("Nothing is copied" if name == "wl-paste" else "Error: target TARGETS not available")
    elif "--list-types" in args or mime == "TARGETS":
        print("\n".join((["TARGETS", "TIMESTAMP"] if name == "xclip" else []) + entry["types"]))
    else:
        if mime and mime not in entry["types"]:
            sys.exit(f"{mime} not available")
        sys.stdout.buffer.write(entry["data"].encode("utf-8", errors="surrogateescape"))


def activate(state: FakeDesktop, window_id: str) -> None:
    if window_id not in [str(w["id"]) for w in state.windows]:
        sys.exit("no such window")
    state.active = next(w["id"] for w in state.windows if str(w["id"]) == window_id)


def xdotool(state: FakeDesktop, args: list[str]) -> None:
    command, *args = args
    windows = {str(w["id"]): w for w in state.windows}
    if command == "getactivewindow":
        print(state.active)
    elif command == "getwindowclassname":
        print(windows[args[0]]["app"])
    elif command == "getwindowpid":
        print(windows[args[0]].get("pid") or "")
    elif command == "windowactivate":
        activate(state, args[0])
    elif command == "search":
        wanted = args[-1].strip("^$").replace("\\", "")
        print("\n".join(str(w["id"]) for w in state.windows if w["app"] == wanted))
    elif command == "key":
        for keys in args[args.index("--delay") + 2:]:
            press(state, keys)


def niri(state: FakeDesktop, args: list[str]) -> None:
    rows = [{"id": w["id"], "app_id": w["app"], "pid": w.get("pid"), "title": "geheimer Titel"} for w in state.windows]
    if args[-1] == "focused-window":
        print(json.dumps(next((r for r in rows if r["id"] == state.active), None)))
    elif args[-1] == "windows":
        print(json.dumps(rows))
    elif args[:3] == ["msg", "action", "focus-window"]:
        activate(state, args[-1])


def hyprctl(state: FakeDesktop, args: list[str]) -> None:
    rows = [
        {"address": f"0x{w['id']}", "class": w["app"], "pid": w.get("pid"), "xwayland": w.get("x11", False)}
        for w in state.windows
    ]
    if args[-1] == "activewindow":
        print(json.dumps(next((r for r in rows if r["address"] == f"0x{state.active}"), {})))
    elif args[-1] == "clients":
        print(json.dumps(rows))
    elif args[0] == "version":
        print(f"Hyprland {state.version} built from branch")
    elif args[0] == "dispatch":
        old = args[1] == "focuswindow"
        if old == state.lua:  # the wrong syntax for this version
            print("error: syntax" if old else "Invalid dispatcher")
            sys.exit(7 if old else 0)
        activate(state, args[-1].split("address:0x")[1].split('"')[0])
        print("ok")


def swaymsg(state: FakeDesktop, args: list[str]) -> None:
    if "get_tree" not in args:
        activate(state, args[0].removeprefix("[con_id=").removesuffix("] focus"))
        return
    nodes = [
        {
            "id": w["id"], "pid": w.get("pid"), "focused": w["id"] == state.active, "nodes": [], "floating_nodes": [],
            **(
                {"app_id": None, "shell": "xwayland", "window_properties": {"class": w["app"]}}
                if w.get("x11") else {"app_id": w["app"], "shell": "xdg_shell"}
            ),
        }
        for w in state.windows
    ]
    workspace = {"id": 2, "type": "workspace", "focused": state.active is None, "nodes": nodes[:1], "floating_nodes": nodes[1:]}
    print(json.dumps({"id": 1, "type": "root", "focused": False, "nodes": [{"id": 3, "type": "output", "nodes": [workspace]}]}))


def gsettings(state: FakeDesktop, args: list[str]) -> None:
    command, schema, key, *value = args
    name = f"{schema} {key}"
    if command == "set":
        state.gsettings[name] = value[0]
    elif name in state.gsettings or ":" in schema:
        print(state.gsettings.get(name, "''"))
    else:
        sys.exit("No such schema")
