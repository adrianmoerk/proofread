"""Binds Super+P and its variants to proofread-desktop, for each desktop in its own way.

Rules for touching someone else's configuration: our bindings go into a file of our own,
the main config gets one include line, only after the user agreed, with a backup, and it
is taken back if the desktop's own check then rejects the config.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sys
from typing import Callable, Mapping

from .desktop import DesktopError, detect, session_names
from .desktop.run import capture, output, succeeds, which
from .popup import APP_ID

TARGETS = ("niri", "hyprland", "sway", "kde", "gnome", "x11")
Confirm = Callable[[str], bool]

# (mode, title), for Super with P, Shift+P, Alt+P, Ctrl+P and Ctrl+Shift+P. nix/keybinds.nix has the same.
_ACTIONS = (
    ("selection", "Schreibprüfung: markierter Text"),
    ("field", "Schreibprüfung: ganzes Eingabefeld"),
    ("quick", "Schreibprüfung: markierten Text sofort korrigieren"),
    ("format", "Schreibprüfung: markierten Text in Absätze gliedern"),
    ("both", "Schreibprüfung: markierten Text korrigieren und gliedern"),
)
KEYS = "Super+P, Super+Shift+P, Super+Alt+P, Super+Ctrl+P und Super+Ctrl+Shift+P"
_WIDTH, _HEIGHT = 780, 540
_MARK = "Von „proofread setup-keybinds“ geschrieben. Änderungen hier gehen beim nächsten Mal verloren."


def find_target(env: Mapping[str, str]) -> str:
    """The desktop whose shortcuts have to be set. Unlike detect(), X11 or not doesn't matter."""
    name = detect(env)
    if name in ("x11", "wayland"):
        return next((known for known in ("kde", "gnome") if known in session_names(env)), name)
    return name


def program() -> str:
    """How a desktop can start proofread-desktop. Its PATH may lack ~/.local/bin, and a
    path into the Nix store stops working after a garbage collection."""
    name = "proofread-desktop"
    sibling = Path(sys.argv[0]).absolute().with_name(name)
    found = which(name) or (str(sibling) if sibling.is_file() else name)
    return name if found.startswith("/nix/store/") else found


def _argv(mode: str) -> list[str]:
    return [program(), "--mode", mode, "--settle-ms", "200"]


def _quoted(text: str) -> str:
    """A string literal for KDL and Lua."""
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _config_home(env: Mapping[str, str]) -> Path:
    return Path(env.get("XDG_CONFIG_HOME") or Path.home() / ".config")


# ----- niri, Hyprland and Sway: an own file and an include line -----


@dataclass(frozen=True)
class Include:
    own: Path
    content: str
    main: Path
    line: str
    comment: str  # what starts a comment in this language
    check: tuple[str, ...]  # asks the desktop whether the main config is valid
    after: str = ""  # what else the user should know

    def is_included(self) -> bool:
        keyword = re.split(r"[\s(=]", self.line, maxsplit=1)[0]
        for line in self.main.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith(keyword) and re.search(rf"[\s\"'/.(=]{re.escape(self.own.stem)}\b", line):
                return True
        return False


def _version(argv: list[str]) -> tuple[int, int] | None:
    found = re.search(r"(\d+)\.(\d+)", (output(argv) or b"").decode("utf-8", errors="replace"))
    return (int(found[1]), int(found[2])) if found else None


def _niri(env: Mapping[str, str]) -> Include:
    folder = _config_home(env) / "niri"
    binds = "\n".join(
        f"    {keys} repeat=false hotkey-overlay-title={_quoted(title)} "
        f"{{ spawn {' '.join(_quoted(arg) for arg in _argv(mode))}; }}"
        for keys, (mode, title) in zip(
            ("Mod+P", "Mod+Shift+P", "Mod+Alt+P", "Mod+Ctrl+P", "Mod+Ctrl+Shift+P"), _ACTIONS, strict=True
        )
    )
    regex = APP_ID.replace(".", r"\.")
    content = (
        f"// {_MARK}\nbinds {{\n{binds}\n}}\n\nwindow-rule {{\n"
        f'    match app-id=r#"^{regex}$"#\n    open-floating true\n'
        f"    default-column-width {{ fixed {_WIDTH}; }}\n    default-window-height {{ fixed {_HEIGHT}; }}\n}}\n"
    )
    main = folder / "config.kdl"
    return Include(
        folder / "proofread.kdl", content, main, 'include "proofread.kdl"', "//",
        ("niri", "validate", "--config", str(main)),
        "Die Zeile muss am Ende stehen: Sie ersetzt frühere Belegungen, in niris Vorlage zum Beispiel "
        "Mod+Shift+P (Bildschirme aus).",
    )


def _hyprland(env: Mapping[str, str]) -> Include:
    folder = _config_home(env) / "hypr"
    commands = [(title, shlex.join(_argv(mode))) for mode, title in _ACTIONS]
    regex = "^(" + APP_ID.replace(".", r"\.") + ")$"
    after = f"Frühere Belegungen von {KEYS} werden damit aufgehoben."
    if (folder / "hyprland.lua").exists():  # since 0.55
        lines = [f"-- {_MARK}"]
        shortcuts = ("SUPER + P", "SUPER + SHIFT + P", "SUPER + ALT + P", "SUPER + CTRL + P", "SUPER + CTRL + SHIFT + P")
        for keys, (title, command) in zip(shortcuts, commands, strict=True):
            lines += [
                f'hl.unbind("{keys}")',
                f'hl.bind("{keys}", hl.dsp.exec_cmd({_quoted(command)}), {{ description = {_quoted(title)} }})',
            ]
        lines.append(
            f"hl.window_rule({{ match = {{ class = {_quoted(regex)} }}, "
            f"float = true, size = {{ {_WIDTH}, {_HEIGHT} }}, center = true }})"
        )
        main, own, line, comment = folder / "hyprland.lua", folder / "proofread.lua", 'require("proofread")', "--"
    else:
        lines = [f"# {_MARK}"]
        shortcuts = ("SUPER, P", "SUPER SHIFT, P", "SUPER ALT, P", "SUPER CTRL, P", "SUPER CTRL SHIFT, P")
        for keys, (_title, command) in zip(shortcuts, commands, strict=True):
            lines += [f"unbind = {keys}", f"bind = {keys}, exec, {command}"]
        if (_version(["hyprctl", "version"]) or (0, 54)) < (0, 53):
            lines += [f"windowrule = {rule}, class:{regex}" for rule in ("float", f"size {_WIDTH} {_HEIGHT}", "center")]
        else:
            lines.append(f"windowrule = float on, size {_WIDTH} {_HEIGHT}, center on, match:class {regex}")
        main, own, comment = folder / "hyprland.conf", folder / "proofread.conf", "#"
        line = f"source = {own}"
    return Include(
        own, "\n".join(lines) + "\n", main, line, comment, ("Hyprland", "--verify-config", "--config", str(main)), after
    )


def _sway(env: Mapping[str, str]) -> Include:
    folder = _config_home(env) / "sway"
    regex = APP_ID.replace(".", r"\.")
    binds = "\n".join(
        f"bindsym --no-warn --no-repeat {keys} exec {shlex.join(_argv(mode))}"
        for keys, (mode, _title) in zip(
            ("Mod4+p", "Mod4+Shift+p", "Mod4+Mod1+p", "Mod4+Ctrl+p", "Mod4+Ctrl+Shift+p"), _ACTIONS, strict=True
        )
    )
    rule = f'for_window [app_id="^{regex}$"] floating enable, resize set {_WIDTH} {_HEIGHT}'
    own, main = folder / "proofread.conf", folder / "config"
    return Include(
        own, f"# {_MARK}\n{binds}\n{rule}\n", main, f"include {own}", "#",
        ("sway", "--validate", "--config", str(main)), "Danach Sway neu laden: swaymsg reload",
    )


_INCLUDES: dict[str, Callable[[Mapping[str, str]], Include]] = {"niri": _niri, "hyprland": _hyprland, "sway": _sway}


def _in_nix_store(path: Path) -> bool:
    return str(path.resolve()).startswith("/nix/store/")


def _describe_include(plan: Include) -> str:
    return (
        f"Datei {plan.own}:\n\n{plan.content}\n"
        f"Und ans Ende von {plan.main}:\n\n{plan.line}\n\n{plan.after}\n"
    )


def _apply_include(plan: Include, confirm: Confirm) -> int:
    if _in_nix_store(plan.main) or _in_nix_store(plan.own):
        print(
            f"{plan.main} verwaltet Nix. Bitte dort eintragen, am einfachsten mit dem Home-Manager-Modul "
            f"von proofread.\n\n{_describe_include(plan)}"
        )
        return 1
    if not plan.main.is_file():
        print(f"{plan.main} gibt es nicht, deshalb wurde nichts geändert.\n\n{_describe_include(plan)}")
        return 1
    if plan.main.name == "config.kdl" and (_version(["niri", "--version"]) or (99, 0)) < (25, 11):
        print(f"Dieses niri kennt „include“ noch nicht (erst ab 25.11). Bitte von Hand eintragen:\n\n{plan.content}")
        return 1
    if plan.own.exists() and _MARK not in plan.own.read_text(encoding="utf-8"):
        print(f"{plan.own} gibt es schon und stammt nicht von proofread. Es wurde nichts geändert.")
        return 1

    before = {path: path.read_bytes() if path.exists() else None for path in (plan.own, plan.main)}

    def is_valid() -> bool:
        # Sway starts a display backend even to validate; this one stays off the screen.
        env = {**os.environ, "WLR_BACKENDS": "headless", "WLR_LIBINPUT_NO_DEVICES": "1"}
        done = capture(plan.check, timeout=20, env=env) if which(plan.check[0]) else None
        # Sway reports errors in an included file only in its log.
        return done is None or (done.returncode == 0 and b"Error(s) loading config" not in done.stderr)

    was_valid = is_valid()
    plan.own.write_text(plan.content, encoding="utf-8")
    print(f"Geschrieben: {plan.own}")
    if not plan.is_included():
        if not confirm(f"Soll diese Zeile ans Ende von {plan.main}?\n  {plan.line}\n"):
            print(f"Die Kürzel gelten erst, wenn diese Zeile am Ende von {plan.main} steht:\n\n  {plan.line}\n")
            return 0
        backup = plan.main.with_name(plan.main.name + ".before-proofread")
        shutil.copyfile(plan.main, backup)
        with plan.main.open("a", encoding="utf-8") as config:
            newline = "" if (before[plan.main] or b"\n").endswith(b"\n") else "\n"
            config.write(f"{newline}\n{plan.comment} proofread: {KEYS}\n{plan.line}\n")
        print(f"Ergänzt: {plan.main} (vorher: {backup})")
    if was_valid and not is_valid():
        for path, content in before.items():
            if content is None:
                path.unlink()
            else:
                path.write_bytes(content)
        print(f"{plan.check[0]} lehnt die neue Konfiguration ab, deshalb ist alles wieder wie vorher.")
        return 1
    print(plan.after)
    return 0


# ----- GNOME: gsettings -----

_MEDIA_KEYS = "org.gnome.settings-daemon.plugins.media-keys"
_CUSTOM_PATH = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/"
_MONITOR_KEY = ("org.gnome.mutter.keybindings", "switch-monitor")  # Super+P by default


def _gvariant(value: str | list[str]) -> str:
    if isinstance(value, list):
        return "[" + ", ".join(_gvariant(item) for item in value) + "]" if value else "@as []"
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _gsettings_get(schema: str, key: str) -> str | list[str] | None:
    raw = (output(["gsettings", "get", schema, key]) or b"").decode("utf-8", errors="replace").strip()
    try:
        return ast.literal_eval(raw.removeprefix("@as ")) if raw else None
    except (SyntaxError, ValueError):
        return None


def _gnome_changes() -> list[tuple[str, str, str | list[str]]]:
    """(schema, key, new value) of everything that isn't set yet."""
    wanted: list[tuple[str, str, str | list[str]]] = []
    paths = []
    shortcuts = ("<Super>p", "<Super><Shift>p", "<Super><Alt>p", "<Super><Control>p", "<Super><Control><Shift>p")
    for keys, (mode, title) in zip(shortcuts, _ACTIONS, strict=True):
        path = f"{_CUSTOM_PATH}proofread-{mode}/"
        paths.append(path)
        schema = f"{_MEDIA_KEYS}.custom-keybinding:{path}"
        wanted += [(schema, "name", title), (schema, "command", shlex.join(_argv(mode))), (schema, "binding", keys)]
    listed = _gsettings_get(_MEDIA_KEYS, "custom-keybindings")
    listed = listed if isinstance(listed, list) else []
    # Last, so that GNOME never sees half a shortcut.
    wanted.append((_MEDIA_KEYS, "custom-keybindings", listed + [path for path in paths if path not in listed]))
    return [change for change in wanted if _gsettings_get(*change[:2]) != change[2]]


def _monitor_change() -> tuple[str, str, list[str]] | None:
    """GNOME switches between screens with Super+P. Free that key, but keep the special one."""
    current = _gsettings_get(*_MONITOR_KEY)
    if not isinstance(current, list):
        return None
    rest = [keys for keys in current if keys.lower() != "<super>p"]
    return (*_MONITOR_KEY, rest) if rest != current else None


def _set_command(change: tuple[str, str, str | list[str]]) -> list[str]:
    return ["gsettings", "set", change[0], change[1], _gvariant(change[2])]


def _shown(argv: list[str]) -> str:
    """Like shlex.join, but readable for values that are full of single quotes."""
    return " ".join(
        f'"{arg}"' if "'" in arg and not set('"$`\\!') & set(arg) else shlex.quote(arg) for arg in argv
    )


def _describe_gnome() -> str:
    changes = _gnome_changes()
    monitor = _monitor_change()
    text = "\n".join(_shown(_set_command(change)) for change in changes) or "Die Kürzel sind schon eingerichtet."
    if monitor:
        text += (
            "\n\nSuper+P schaltet unter GNOME bisher zwischen Bildschirmen um. So wird die Taste frei:\n\n"
            + _shown(_set_command(monitor))
        )
    return text + "\n"


def _apply_gnome(env: Mapping[str, str], confirm: Confirm) -> int:
    if not which("gsettings") or _gsettings_get(_MEDIA_KEYS, "custom-keybindings") is None:
        print("gsettings oder die GNOME-Einstellungen fehlen hier. Es wurde nichts geändert.")
        return 1
    changes: list[tuple[str, str, str | list[str]]] = list(_gnome_changes())
    monitor = _monitor_change()
    if monitor and confirm(
        "Super+P schaltet unter GNOME bisher zwischen Bildschirmen um. Soll die Taste stattdessen "
        "die Schreibprüfung öffnen?"
    ):
        changes.append(monitor)
        monitor = None
    if changes:
        state = Path(env.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "proofread"
        backup = state / "gnome-before-setup.json"
        if not backup.exists():  # keep the state from before the first time
            state.mkdir(parents=True, exist_ok=True)
            old = [[*key, _gsettings_get(*key)] for key in ((_MEDIA_KEYS, "custom-keybindings"), _MONITOR_KEY)]
            backup.write_text(json.dumps(old, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        for change in changes:
            if not succeeds(_set_command(change), timeout=5):
                print(f"Das hat nicht geklappt: {_shown(_set_command(change))}\nVorherige Werte: {backup}")
                return 1
        print(f"Tastenkürzel eingerichtet. Vorherige Werte: {backup}")
    else:
        print("Die Kürzel sind schon eingerichtet.")
    if monitor:
        print(f"Super+P bleibt beim Bildschirm-Umschalter. Freigeben:\n  {_shown(_set_command(monitor))}")
    return 0


# ----- where the user has to do it -----


def _describe_kde() -> str:
    # On Wayland the shortcut service is part of KWin: it only reads kglobalshortcutsrc
    # at login and may write its own state over it, so editing the file isn't reliable.
    commands = "\n".join(
        f"   {keys}:  {shlex.join(_argv(mode))}"
        for keys, (mode, _t) in zip(
            ("Meta+P", "Meta+Umschalt+P", "Meta+Alt+P", "Meta+Strg+P", "Meta+Strg+Umschalt+P"), _ACTIONS, strict=True
        )
    )
    return f"""KDE Plasma übernimmt Kürzel nur aus den Systemeinstellungen zuverlässig. Für jedes Kürzel:

1. Systemeinstellungen → Tastatur → Kurzbefehle → Neu hinzufügen → Befehl oder Skript
2. Den Befehl eintragen und ihm die Taste geben:

{commands}

3. Meta+P gehört bisher dem Umschalten der Anzeige. Bei der Nachfrage „Neu zuweisen“ wählen.
"""


def _describe_generic() -> str:
    selection, field, quick, format_, both = (shlex.join(_argv(mode)) for mode, _title in _ACTIONS)
    return f"""In den Tastatur-Einstellungen des Desktops eigene Kürzel anlegen:

   Super+P:             {selection}
   Super+Shift+P:       {field}
   Super+Alt+P:         {quick}
   Super+Ctrl+P:        {format_}
   Super+Ctrl+Shift+P:  {both}

i3 (~/.config/i3/config):

bindsym Mod4+p exec --no-startup-id {selection}
bindsym Mod4+Shift+p exec --no-startup-id {field}
bindsym Mod4+Mod1+p exec --no-startup-id {quick}
bindsym Mod4+Ctrl+p exec --no-startup-id {format_}
bindsym Mod4+Ctrl+Shift+p exec --no-startup-id {both}
for_window [class="^{APP_ID.replace(".", chr(92) + ".")}$"] floating enable
"""


def describe(target: str, env: Mapping[str, str] | None = None) -> str:
    """The exact text or commands, without changing anything."""
    env = os.environ if env is None else env
    if target in _INCLUDES:
        return _describe_include(_INCLUDES[target](env))
    if target == "gnome":
        return _describe_gnome()
    return _describe_kde() if target == "kde" else _describe_generic()


def apply(target: str, confirm: Confirm, env: Mapping[str, str] | None = None) -> int:
    """Set the shortcuts up, or explain what the user has to do. Safe to repeat."""
    env = os.environ if env is None else env
    if target in _INCLUDES:
        return _apply_include(_INCLUDES[target](env), confirm)
    if target == "gnome":
        return _apply_gnome(env, confirm)
    print(describe(target, env))
    return 0


__all__ = ["DesktopError", "TARGETS", "apply", "describe", "find_target"]
