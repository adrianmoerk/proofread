"""proofread setup, setup-models and setup-keybinds."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Any, Mapping
from urllib.parse import urlsplit

from . import keybinds, setup_models
from .client import check_endpoint_health
from .config import (
    DEFAULT_ENDPOINT,
    DESKTOPS,
    PROMPT_PRESETS,
    ConfigError,
    checked_base_url,
    config_path,
    parse_config,
)
from .desktop import NAMES, DesktopError, detect, open_desktop
from .desktop.run import which
from .prompts import CUSTOM, DEFAULT_PRESET, PRESET_LABELS

OLLAMA_URL = "http://127.0.0.1:11434/v1"
OLLAMA_MODEL = "gemma4:e2b"


class Dialog:
    """Asks on a terminal. Without one, or with --yes, every question gets its default."""

    def __init__(self, *, yes: bool) -> None:
        self.yes = yes
        self.interactive = not yes and sys.stdin.isatty()

    def ask(self, question: str, default: str = "") -> str:
        if not self.interactive:
            return default
        return input(f"{question}{f' [{default}]' if default else ''}: ").strip() or default

    def confirm(self, question: str) -> bool:
        """For changes to someone else's settings: only an explicit yes counts."""
        if not self.interactive:
            return self.yes
        return input(f"{question} [j/N] ").strip().lower() in ("j", "ja", "y", "yes")

    def choose(self, question: str, options: list[tuple[str, str]], default: str) -> str:
        if not self.interactive:
            return default
        print(f"\n{question}")
        for number, (_value, label) in enumerate(options, 1):
            print(f"  {number}) {label}")
        values = [value for value, _label in options]
        while True:
            answer = self.ask("Nummer", str(values.index(default) + 1))
            if answer.isdigit() and 1 <= int(answer) <= len(values):
                return values[int(answer) - 1]
            print(f"Bitte eine Zahl von 1 bis {len(values)} eingeben.")


def _user_service(env: Mapping[str, str]) -> Path:
    """The directory of the server that scripts/install-linux.sh sets up."""
    return Path(env.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "proofread-llm"


def _local_endpoint(env: Mapping[str, str], old: list[dict[str, Any]]) -> dict[str, Any]:
    """The proofread-llm service, with the files that tell the popup why it doesn't answer."""
    address: dict[str, Any] = {
        "name": DEFAULT_ENDPOINT.name,
        "base_url": DEFAULT_ENDPOINT.base_url,
        "model": DEFAULT_ENDPOINT.model,
        "api_key_file": DEFAULT_ENDPOINT.api_key_file,
    }
    state: dict[str, Any] = {"off_file": DEFAULT_ENDPOINT.off_file, "backend_file": DEFAULT_ENDPOINT.backend_file}
    service = _user_service(env)
    if (service / "api-key").is_file():
        address["api_key_file"] = str(service / "api-key")
        state = {"off_file": str(service / "off"), "backend_file": str(service / "backend")}
        models = sorted(service.glob("models/*/*.gguf"), key=lambda path: path.stat().st_mtime)
        if models:
            state |= {"weights_file": str(models[-1]), "weights_bytes": models[-1].stat().st_size}

    # What the installer or the user wrote for this very service is better than a guess.
    for entry in old:
        same_key = entry.get("api_key_file") in (None, "", address["api_key_file"])
        if str(entry.get("base_url")).rstrip("/") == address["base_url"] and same_key:
            state |= {key: value for key, value in entry.items() if value not in (None, "")}
            break
    return {**state, **address}


def _choose_endpoint(args: argparse.Namespace, dialog: Dialog, old: dict[str, Any]) -> dict[str, Any] | None:
    """The new endpoint, or None to keep what is in the config."""
    env = os.environ
    old_endpoints = [e for e in old.get("endpoints") or [] if isinstance(e, dict)]
    kept = [e.get("base_url") for e in old_endpoints]
    choice = args.endpoint
    if choice is None:
        options = [
            ("local", "proofread-llm auf diesem Rechner (NixOS-Modul oder scripts/install-linux.sh)"),
            ("ollama", f"Ollama auf diesem Rechner, Modell {OLLAMA_MODEL}"),
            ("custom", "ein anderer OpenAI-kompatibler Server (LM Studio, vLLM, entfernt …)"),
        ]
        if kept:
            options.insert(0, ("keep", f"behalten: {', '.join(map(str, kept))}"))
            default = "keep"
        elif os.path.exists(DEFAULT_ENDPOINT.api_key_file) or (_user_service(env) / "api-key").is_file():
            default = "local"
        else:
            default = "ollama" if which("ollama") else "local"
        choice = dialog.choose("Welcher Server soll den Text prüfen?", options, default)
    if choice == "keep":
        if not kept:
            raise ConfigError("In der Konfiguration steht noch kein Server, den man behalten könnte.")
        if args.model or args.api_key_file:
            raise ConfigError("--model und --api-key-file gehören zu einem neuen Server, also mit --endpoint.")
        return None
    if choice == "local":
        endpoint = _local_endpoint(env, old_endpoints)
    elif choice == "ollama":
        endpoint = {"name": "ollama", "base_url": OLLAMA_URL, "model": OLLAMA_MODEL}
    else:
        url = checked_base_url(dialog.ask("Adresse mit /v1", "http://127.0.0.1:1234/v1") if choice == "custom" else choice)
        endpoint = {"name": urlsplit(url).hostname, "base_url": url}
        endpoint["model"] = args.model or dialog.ask("Name des Modells auf dem Server")
        if not endpoint["model"]:
            raise ConfigError("Für diesen Server fehlt der Name des Modells (--model).")
        key_file = "" if args.api_key_file else dialog.ask("Datei mit dem API-Key (leer: keiner nötig)")
        if key_file:
            endpoint["api_key_file"] = _absolute(key_file)
        if urlsplit(url).scheme == "http" and urlsplit(url).hostname not in ("127.0.0.1", "localhost", "::1"):
            print("Achtung: Über http gehen deine Texte und der API-Key unverschlüsselt durchs Netz.")
    if args.model:
        endpoint["model"] = args.model
    if args.api_key_file:
        endpoint["api_key_file"] = _absolute(args.api_key_file)
    return endpoint


def _absolute(path: str) -> str:
    return str(Path(path).expanduser().absolute())


def _choose_prompt(args: argparse.Namespace, dialog: Dialog, data: dict[str, Any]) -> None:
    """Put the preset into `data`, and a file with the user's own instruction if there is one."""
    has_own = bool(data.get("system_prompt") or data.get("system_prompt_file"))
    preset = args.preset or (CUSTOM if args.prompt_file else None)
    if preset is None:
        options = [(name, PRESET_LABELS[name]) for name in PROMPT_PRESETS]
        default = data.get("prompt_preset")
        if default not in PROMPT_PRESETS:
            default = CUSTOM if has_own else DEFAULT_PRESET
        preset = dialog.choose("In welcher Sprache schreibst du meistens?", options, default)
    data["prompt_preset"] = preset
    path = args.prompt_file
    if preset == CUSTOM and not path and not has_own:
        path = dialog.ask("Textdatei mit deiner Anweisung an das Sprachmodell")
    if path:
        data.pop("system_prompt", None)  # it would win over the file
        data["system_prompt_file"] = _absolute(path)


def _read_old(path: Path) -> dict[str, Any]:
    if not os.path.isfile(path):
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"{path} ist nicht lesbar: {exc}. Bitte erst reparieren oder umbenennen.") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path} enthält kein JSON-Objekt. Bitte erst reparieren oder umbenennen.")
    return data


def _write_config(path: Path, data: dict[str, Any], old: dict[str, Any]) -> bool:
    """Write it only for this user to read, and keep the previous file. False: Nix owns it."""
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    if data == old:
        print(f"\nUnverändert: {path}")
        return True
    target = path.resolve()  # a dotfiles repository may link here
    if str(target).startswith("/nix/store/"):
        print(f"\n{path} verwaltet Home Manager. Bitte dort bei programs.proofread eintragen:\n\n{text}")
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        backup = target.with_name(target.name + ".bak")
        _write_private(backup, target.read_text(encoding="utf-8"))
        print(f"\nDie vorige Konfiguration liegt in {backup}")
    _write_private(target, text)
    print(f"Geschrieben: {path}")
    return True


def _write_private(path: Path, text: str) -> None:
    """Replace the file in one step. It can hold an API key."""
    part = path.with_name(f".{path.name}.{os.getpid()}")
    try:
        with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as file:
            file.write(text)
        os.replace(part, path)
    finally:
        part.unlink(missing_ok=True)


def tool_report(name: str, env: Mapping[str, str] | None = None) -> str:
    """What works on this desktop with the installed tools, and what is missing."""
    env = os.environ if env is None else env
    lines = [f"\nDesktop: {NAMES.get(name, name)}"]
    try:
        desktop = open_desktop(name, env)
    except DesktopError as exc:
        return "\n".join([*lines, f"  fehlt: {exc}"])
    typer = desktop.typer if desktop.clipboard.can_inspect else None
    if typer is not None:
        lines.append(f"  ok: ersetzt den Text direkt (Tasten über {typer.tool})")
    else:
        lines.append("  ok: kopiert den korrigierten Text, du fügst ihn mit Strg+V ein")
        reason = desktop.typer_problem or "xsel erkennt Passwörter nicht, dafür braucht es xclip"
        lines.append(f"      Direkt ersetzen geht noch nicht: {reason}.")
    if not desktop.windows.can_identify:
        tool = {"kde": "kdotool", "x11": "xdotool"}.get(name)
        missing = f"dafür fehlt {tool}" if tool else "dieser Desktop verrät es keinem Programm"
        lines.append(f"  Hinweis: Das aktive Fenster ist nicht erkennbar ({missing}).")
        lines.append("      Passwortmanager werden dann nur an ihrer Markierung in der Zwischenablage erkannt.")
    if name == "gnome" and not which("xclip"):
        lines.append("  empfohlen: xclip (wl-clipboard kann unter GNOME hängen bleiben)")
    if not which("notify-send"):
        lines.append("  fehlt: notify-send (Paket libnotify oder libnotify-bin), sonst siehst du keine Hinweise")
    try:
        import gi

        gi.require_version("Gtk", "4.0")
    except (ImportError, ValueError):
        lines.append("  fehlt: GTK 4 und PyGObject, ohne sie öffnet sich kein Fenster")
    return "\n".join(lines)


def _desktop_name(chosen: str | None) -> str | None:
    if chosen and chosen != "auto":
        return chosen
    try:
        return detect(os.environ)
    except DesktopError:
        return None


def run_setup(args: argparse.Namespace) -> int:
    dialog = Dialog(yes=args.yes)
    path = config_path(args.config)
    old = _read_old(path)
    data = dict(old)

    endpoint = _choose_endpoint(args, dialog, old)
    if endpoint is not None:
        data["endpoints"] = [endpoint]
    _choose_prompt(args, dialog, data)
    if args.desktop:
        data["desktop"] = args.desktop
    config = parse_config(data)  # never write something that can't be read again
    written = _write_config(path, data, old)

    name = _desktop_name(args.desktop or config.desktop)
    if name is None:
        print("\nKeine grafische Sitzung gefunden. Die Tastenkürzel richtet dort „proofread setup-keybinds“ ein.")
    else:
        print(tool_report(name))
        target = args.desktop if args.desktop not in (None, "auto") else keybinds.find_target(os.environ)
        print(
            "\nTastenkürzel: Super+P für markierten Text, Super+Shift+P für das ganze Eingabefeld,\n"
            "Super+Alt+P korrigiert markierten Text sofort, Super+Ctrl+P gliedert ihn in Absätze,\n"
            "Super+Ctrl+Shift+P macht beides\n"
        )
        if args.apply or (target != "kde" and dialog.confirm("Jetzt einrichten?")):
            keybinds.apply(target, dialog.confirm)
        else:
            print(keybinds.describe(target))

    for warning in config.warnings:
        print(f"Hinweis: {warning}")
    server = config.endpoints[0]
    if args.check or (dialog.interactive and dialog.ask("\nServer kurz fragen, ob er läuft? (j/n)", "j")[:1].lower() in "jy"):
        ok, detail = check_endpoint_health(server)
        print(f"Server {server.base_url}: {'läuft' if ok else 'antwortet nicht richtig'} ({detail})")
        if server.base_url == OLLAMA_URL and (not ok or detail != "ok"):
            print(f"Modell laden: ollama pull {server.model} (oder geführt: proofread setup-models)")
    print('\nAusprobieren: proofread "das ist ein tset"')
    return 0 if written else 1


def run_keybinds(args: argparse.Namespace) -> int:
    target = args.desktop if args.desktop != "auto" else keybinds.find_target(os.environ)
    if args.apply:
        return keybinds.apply(target, Dialog(yes=args.yes).confirm)
    print(keybinds.describe(target))
    if not args.print_only and target not in ("kde", "x11", "wayland"):
        print("„proofread setup-keybinds --apply“ trägt das ein.", file=sys.stderr)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="proofread")
    commands = p.add_subparsers(dest="command", required=True)

    s = commands.add_parser(
        "setup",
        help="Server, Sprache und Tastenkürzel einrichten",
        description="Fragt nach Server und Sprache, schreibt config.json, prüft die nötigen Programme und zeigt "
        "die Tastenkürzel. Ohne Terminal gelten die Vorgaben.",
        epilog="Noch kein Modell? „proofread setup-models“ lädt eines für Ollama oder llama-server.",
    )
    s.add_argument("--endpoint", metavar="ZIEL", help="local, ollama, keep oder eine Adresse mit /v1")
    s.add_argument("--model", help="Name des Modells auf dem Server")
    s.add_argument("--api-key-file", metavar="DATEI", help="Datei, die nur den API-Key enthält")
    s.add_argument("--preset", choices=PROMPT_PRESETS, help="Sprache der Texte")
    s.add_argument("--prompt-file", metavar="DATEI", help="eigene Anweisung (setzt --preset custom)")
    s.add_argument("--desktop", choices=DESKTOPS, help="Erkennung des Desktops überschreiben")
    s.add_argument("--config", type=Path, help="Pfad zur config.json")
    s.add_argument("--apply", action="store_true", help="Tastenkürzel gleich einrichten")
    s.add_argument("--check", action="store_true", help="danach den Server fragen, ob er läuft")
    s.add_argument("--yes", action="store_true", help="nichts fragen; erlaubt auch Änderungen an der Desktop-Konfiguration")
    s.set_defaults(run=run_setup)

    m = commands.add_parser(
        "setup-models",
        help="ein lokales Modell laden, mit Ollama oder als GGUF",
        description="Sets up a local model with Ollama or llama-server and puts it into config.json. "
        "Asks before it installs, downloads or writes anything.",
    )
    setup_models.add_arguments(m)
    m.set_defaults(run=setup_models.run_args)

    k = commands.add_parser(
        "setup-keybinds",
        help="nur die Tastenkürzel",
        description=f"Zeigt, wie {keybinds.KEYS} auf diesem Desktop belegt werden. --apply trägt sie ein: "
        "in eine eigene Datei, und erst nach Rückfrage als Zeile in die Konfiguration des Desktops.",
    )
    k.add_argument("--desktop", choices=("auto", *keybinds.TARGETS), default="auto")
    mode = k.add_mutually_exclusive_group()
    mode.add_argument("--print", dest="print_only", action="store_true", help="nur anzeigen (Standard)")
    mode.add_argument("--apply", action="store_true", help="eintragen")
    k.add_argument("--yes", action="store_true", help="ohne Rückfrage, auch in der Konfiguration des Desktops")
    k.set_defaults(run=run_keybinds)
    return p


def main(argv: list[str]) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.run(args)
    except (ConfigError, DesktopError, OSError) as exc:
        print(f"Fehler: {exc}", file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        print("\nAbgebrochen.", file=sys.stderr)
        return 1
