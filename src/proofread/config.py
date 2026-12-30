"""Reads config.json and the environment overrides. docs/config.md describes every key."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
import json
import os
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlsplit

from .i18n import UI_LANGUAGES
from .prompts import AUTO, CUSTOM, DEFAULT_PRESET, PRESETS, detect_language

DESKTOPS = ("auto", "niri", "hyprland", "sway", "kde", "gnome", "x11")
PASTE_MODES = ("auto", "type", "clipboard-safe")
PROMPT_PRESETS = (*PRESETS, CUSTOM, AUTO)


class ConfigError(ValueError):
    """The configuration can't be used; the message says what to change."""


def _checked_key(raw: str, source: str) -> tuple[str, str]:
    """Accept one printable ASCII word; anything else can't be sent as a header."""
    key = raw.strip()
    if not key:
        return "", f"{source} ist leer"
    if not re.fullmatch(r"[!-~]+", key):
        return "", f"{source} ist ungültig (nur eine Zeile ohne Leer- und Sonderzeichen erlaubt)"
    return key, ""


@dataclass(frozen=True)
class EndpointConfig:
    name: str
    base_url: str
    model: str
    api_key: str = ""
    api_key_file: str = ""
    ready_file: str = ""
    timeout_s: float = 20.0
    health_timeout_s: float = 0.6
    disable_thinking: bool = True
    on_demand: bool = False
    # Written by the proofread-llm service, so a failed request can say why:
    # switched off, still downloading, or running on the CPU instead of the GPU.
    off_file: str = ""
    weights_file: str = ""
    weights_bytes: int = 0
    backend_file: str = ""
    # There is no config file, so this address is only a guess.
    guessed: bool = False

    @property
    def is_managed(self) -> bool:
        """Whether this is the proofread-llm service, with its on, off and status commands."""
        return bool(self.off_file or self.weights_file or self.backend_file)

    def check_ready(self) -> str:
        """Return empty string if ready (or no ready_file configured), else a user-facing hint."""
        if self.ready_file and not os.path.isfile(os.path.expanduser(self.ready_file)):
            return f"noch nicht bereit ({self.ready_file} fehlt)"
        return ""

    def resolve_api_key(self) -> tuple[str, str]:
        """Return (api_key, error_message). Empty error means OK or no key configured.

        The error never contains any part of the key.
        """
        if self.api_key:
            return _checked_key(self.api_key, "API-Key")
        if self.api_key_file:
            path = Path(self.api_key_file).expanduser()
            try:
                return _checked_key(path.read_bytes().decode("ascii", errors="replace"), f"API-Key-Datei {path}")
            except PermissionError:
                return "", f"keine Leserechte für {path}"
            except FileNotFoundError:
                return "", f"API-Key-Datei fehlt: {path}"
            except OSError as exc:
                return "", f"API-Key nicht lesbar ({path}): {exc}"
        return "", ""


@dataclass(frozen=True)
class ProofreadConfig:
    endpoints: list[EndpointConfig] = field(default_factory=list)
    max_input_chars: int = 3500
    request_timeout_s: float = 30.0
    paste_delay_ms: int = 120
    clipboard_restore_delay_ms: int = 250
    prompt_preset: str = DEFAULT_PRESET
    # The resolved text, whatever the preset. With "auto" only a fallback, see for_text().
    system_prompt: str = PRESETS[DEFAULT_PRESET]
    desktop: str = "auto"
    paste_mode: str = "auto"
    ui_language: str = "auto"  # of the popup; "auto" follows the locale
    blocked_apps: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    def with_preset(self, preset: str) -> ProofreadConfig:
        """The same settings with another preset. The one in use keeps its own instruction."""
        if preset == self.prompt_preset:
            return self
        return replace(self, prompt_preset=preset, system_prompt=PRESETS.get(preset, PRESETS[DEFAULT_PRESET]))

    def for_text(self, text: str) -> ProofreadConfig:
        """With "auto", the preset for the language of this text."""
        return self.with_preset(detect_language(text)) if self.prompt_preset == AUTO else self


# Where the NixOS module of proofread-llm listens and what it writes.
DEFAULT_ENDPOINT = EndpointConfig(
    name="local-proofread",
    base_url="http://127.0.0.1:18475/v1",
    model="proofread",
    api_key_file="/var/lib/proofread-llm/api-key",
    off_file="/var/lib/proofread-llm.off",
    backend_file="/run/proofread-llm/backend",
    guessed=True,
)


def default_config_path() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "proofread" / "config.json"


def checked_base_url(raw: object) -> str:
    url = str(raw or "").strip().rstrip("/")
    try:
        parts = urlsplit(url)
        valid = parts.scheme in ("http", "https") and bool(parts.hostname) and parts.port != 0
    except ValueError:  # for example a port that isn't a number
        valid = False
    if "@" in url.split("//", 1)[-1].split("/", 1)[0]:
        raise ConfigError("Zugangsdaten gehören nicht in die base_url, sondern in api_key_file.")
    if not valid:
        raise ConfigError(f"Ungültige base_url „{url}“. Beispiel: http://127.0.0.1:11434/v1")
    return url


def _parse_endpoint(raw: Any) -> EndpointConfig:
    if not isinstance(raw, dict):
        raise ConfigError("Jeder Eintrag in „endpoints“ muss ein Objekt mit „base_url“ sein.")
    base_url = checked_base_url(raw.get("base_url"))
    on_demand = bool(raw.get("on_demand", False))
    return EndpointConfig(
        name=str(raw.get("name") or base_url),
        base_url=base_url,
        model=str(raw.get("model") or "proofread"),
        api_key=str(raw.get("api_key") or ""),
        api_key_file=str(raw.get("api_key_file") or ""),
        ready_file=str(raw.get("ready_file") or ""),
        timeout_s=float(raw.get("timeout_s") or (45.0 if on_demand else 20.0)),
        health_timeout_s=float(raw.get("health_timeout_s") or 0.6),
        disable_thinking=bool(raw.get("disable_thinking", True)),
        on_demand=on_demand,
        off_file=str(raw.get("off_file") or ""),
        weights_file=str(raw.get("weights_file") or ""),
        weights_bytes=int(raw.get("weights_bytes") or 0),
        backend_file=str(raw.get("backend_file") or ""),
    )


def _choice(data: dict[str, Any], key: str, allowed: tuple[str, ...], default: str) -> str:
    value = data.get(key) or default
    if value not in allowed:
        raise ConfigError(f"„{key}“ kennt „{value}“ nicht. Möglich sind: {', '.join(allowed)}.")
    return value


def _resolve_prompt(data: dict[str, Any]) -> tuple[str, str, tuple[str, ...]]:
    """Return (preset, instruction, warnings)."""
    text = str(data.get("system_prompt") or "").strip()
    path = str(data.get("system_prompt_file") or "")
    # Without a preset, an own instruction is what the user wants.
    preset = _choice(data, "prompt_preset", PROMPT_PRESETS, CUSTOM if text or path else DEFAULT_PRESET)
    if preset != CUSTOM:
        unused = " und ".join(key for key in ("system_prompt", "system_prompt_file") if data.get(key))
        warning = f"{unused} bleibt ungenutzt, solange prompt_preset „{preset}“ ist und nicht „custom“."
        return preset, PRESETS.get(preset, PRESETS[DEFAULT_PRESET]), ((warning,) if unused else ())
    if not text and path:
        try:
            text = Path(path).expanduser().read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError) as exc:
            raise ConfigError(f"system_prompt_file ist nicht lesbar: {exc}") from exc
    if not text:
        raise ConfigError("prompt_preset „custom“ braucht einen Text in system_prompt oder system_prompt_file.")
    return preset, text, ()


def _environment_endpoint() -> EndpointConfig | None:
    url = os.environ.get("PROOFREAD_BASE_URL", "").strip()
    if not url:
        return None
    try:
        timeout_s = float(os.environ.get("PROOFREAD_TIMEOUT") or 25)
    except ValueError as exc:
        raise ConfigError("PROOFREAD_TIMEOUT muss eine Zahl in Sekunden sein.") from exc
    return EndpointConfig(
        name="env",
        base_url=checked_base_url(url),
        model=os.environ.get("PROOFREAD_MODEL", "").strip() or "proofread",
        api_key=os.environ.get("PROOFREAD_API_KEY", "").strip(),
        api_key_file=os.environ.get("PROOFREAD_API_KEY_FILE", "").strip(),
        timeout_s=timeout_s,
        disable_thinking=os.environ.get("PROOFREAD_DISABLE_THINKING", "1") != "0",
        # For --warm-up inside the service: these decide whether anything may be sent.
        off_file=os.environ.get("PROOFREAD_OFF_FILE", "").strip(),
        weights_file=os.environ.get("PROOFREAD_WEIGHTS_FILE", "").strip(),
        backend_file=os.environ.get("PROOFREAD_BACKEND_FILE", "").strip(),
    )


def config_path(override: Path | None = None) -> Path:
    return override or Path(os.environ.get("PROOFREAD_CONFIG") or default_config_path())


def parse_config(data: Any) -> ProofreadConfig:
    if not isinstance(data, dict):
        raise ConfigError("config.json muss ein JSON-Objekt sein.")
    raw_endpoints = data.get("endpoints") or []
    if not isinstance(raw_endpoints, list):
        raise ConfigError("„endpoints“ muss eine Liste sein.")
    preset, prompt, warnings = _resolve_prompt(data)
    try:
        return ProofreadConfig(
            endpoints=[_parse_endpoint(e) for e in raw_endpoints],
            max_input_chars=int(data.get("max_input_chars", 3500)),
            request_timeout_s=float(data.get("request_timeout_s", 30.0)),
            paste_delay_ms=int(data.get("paste_delay_ms", 120)),
            clipboard_restore_delay_ms=int(data.get("clipboard_restore_delay_ms", 250)),
            prompt_preset=preset,
            system_prompt=prompt,
            desktop=_choice(data, "desktop", DESKTOPS, "auto"),
            paste_mode=_choice(data, "paste_mode", PASTE_MODES, "auto"),
            ui_language=_choice(data, "ui_language", UI_LANGUAGES, "auto"),
            blocked_apps=tuple(str(app).lower() for app in data.get("blocked_apps") or ()),
            warnings=warnings,
        )
    except ConfigError:
        raise
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"config.json enthält einen falschen Wert: {exc}") from exc


def load_config(override: Path | None = None) -> ProofreadConfig:
    """Load config.json. PROOFREAD_BASE_URL replaces its endpoints, not its other settings."""
    path = config_path(override)
    if os.path.isfile(path):
        try:
            config = parse_config(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ConfigError(f"{path} ist nicht lesbar: {exc}") from exc
        except ConfigError as exc:
            raise ConfigError(f"{path}: {exc}") from exc
    elif override is not None:
        raise ConfigError(f"{path} gibt es nicht.")
    else:
        config = ProofreadConfig(endpoints=[DEFAULT_ENDPOINT])
    endpoint = _environment_endpoint()
    if endpoint is not None:
        config = replace(config, endpoints=[endpoint])
    return config
