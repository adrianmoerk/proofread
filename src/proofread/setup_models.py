"""proofread setup-models: a guided local model for Windows, Debian/Ubuntu, other Linux, NixOS and macOS.

Nothing is installed, downloaded or written without a confirmation (or ``--yes``), and
``--dry-run`` runs no program, opens no connection and writes no file. The output is plain
ASCII, so that it also prints on legacy Windows code pages.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import dataclass, field, replace
import hashlib
import http.client
import json
import os
from pathlib import Path, PurePath
import re
import shlex
import shutil
import subprocess
import sys
import time
from typing import Any
import urllib.request

from .client import check_endpoint_health
from .config import ConfigError, EndpointConfig, config_path, parse_config

BACKENDS = ("ollama", "gguf")
VARIANTS = ("e2b", "e4b")

OLLAMA_URL = "http://127.0.0.1:11434"
OLLAMA_TAGS_URL = f"{OLLAMA_URL}/api/tags"
OLLAMA_INSTALL_SCRIPT = "curl -fsSL https://ollama.com/install.sh | sh"

# 18475 to 18477 are taken: proofread-llm, gemmaE4bLocal and obsidian-tagger-llm.
# nix/local-model-module.nix has the same default.
LLAMA_PORT = 18478
LLAMA_ALIAS = "proofread"
# Enough for the instruction, the longest text (max_input_chars) and its correction.
CONTEXT_SIZE = 4096

# For an installed package, which has no scripts/pins.env. The tests compare the two.
FALLBACK_PINS = {
    "MODEL_FILE": "gemma-4-E2B-it-qat-UD-Q4_K_XL.gguf",
    "MODEL_URL": "https://huggingface.co/unsloth/gemma-4-E2B-it-qat-GGUF/resolve/"
    "66a399f68ddd113b06dff02fca9523e55465d11d/gemma-4-E2B-it-qat-UD-Q4_K_XL.gguf",
    "MODEL_BYTES": "2620370976",
    "MODEL_SHA256": "e531007218dfab990486a5de7676a6932d6ea8dea233d1f698d7c21cf8a16889",
    "MODEL_E4B_FILE": "gemma-4-E4B-it-qat-UD-Q4_K_XL.gguf",
    "MODEL_E4B_URL": "https://huggingface.co/unsloth/gemma-4-E4B-it-qat-GGUF/resolve/"
    "8c5a9e4fd5482e2be20fe0bf013b4c262a8f4265/gemma-4-E4B-it-qat-UD-Q4_K_XL.gguf",
    "MODEL_E4B_BYTES": "4215695776",
    "MODEL_E4B_SHA256": "df0fd4ee07072c607c29a0a1cb4f98918426cca12f45a2776bdd6ee6d09a4de3",
}
PINS_FILE = Path(__file__).resolve().parents[2] / "scripts" / "pins.env"

PLATFORM_LABELS = {
    "windows": "Windows",
    "macos": "macOS",
    "nixos": "NixOS",
    "debian": "Debian/Ubuntu",
    "linux": "Linux",
}

_CHUNK_SIZE = 1024 * 1024


class SetupError(Exception):
    """A setup step failed; the message is shown to the user."""


# ---------------------------------------------------------------- platform


def _read_os_release() -> str:
    for candidate in ("/etc/os-release", "/usr/lib/os-release"):
        try:
            return Path(candidate).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
    return ""


def detect_platform(sys_platform: str | None = None, os_release: str | None = None) -> str:
    """Return "windows", "macos", "nixos", "debian" (including derivatives) or "linux"."""
    name = sys.platform if sys_platform is None else sys_platform
    if name in ("win32", "cygwin", "msys"):
        return "windows"
    if name == "darwin":
        return "macos"
    ids: set[str] = set()
    for line in (_read_os_release() if os_release is None else os_release).splitlines():
        key, _, value = line.partition("=")
        if key.strip() in ("ID", "ID_LIKE"):
            ids.update(value.strip().strip("\"'").lower().split())
    if "nixos" in ids:
        return "nixos"
    return "debian" if ids & {"debian", "ubuntu"} else "linux"


@dataclass(frozen=True)
class InstallPlan:
    """How to install Ollama. An empty command means that there is only manual guidance."""

    command: tuple[str, ...]
    requires: str
    manual: str


def ollama_install_plan(platform: str) -> InstallPlan:
    if platform == "windows":
        return InstallPlan(
            ("winget", "install", "-e", "--id", "Ollama.Ollama"),
            "winget",
            "Download and run the installer: https://ollama.com/download/windows",
        )
    if platform == "macos":
        return InstallPlan(
            ("brew", "install", "--cask", "ollama-app"),
            "brew",
            "Download and open the app: https://ollama.com/download/mac",
        )
    if platform == "nixos":
        return InstallPlan(
            (),
            "",
            "Add this to your NixOS configuration and rebuild:\n"
            "    services.ollama.enable = true;\n"
            "  Or let one of this flake's modules run the model without Ollama:\n"
            "    services.proofread-llm.enable = true;          # nixosModules.default\n"
            "    services.proofread-local-model.enable = true;  # nixosModules.local-model",
        )
    return InstallPlan(
        ("sh", "-c", OLLAMA_INSTALL_SCRIPT),
        "curl",
        "Follow https://ollama.com/download/linux, or read the script before you run it:\n"
        "    curl -fsSL https://ollama.com/install.sh -o ollama-install.sh\n"
        "    less ollama-install.sh\n"
        "    sh ollama-install.sh",
    )


def ollama_start_hint(platform: str) -> str:
    if platform == "windows":
        return (
            "Start the Ollama app from the Start menu, or run in PowerShell:\n"
            f"    $env:OLLAMA_CONTEXT_LENGTH = {CONTEXT_SIZE}; ollama serve\n"
            "  In the app, the context length is in the settings."
        )
    if platform == "macos":
        return (
            "Open the Ollama app, or run:\n"
            f"    OLLAMA_CONTEXT_LENGTH={CONTEXT_SIZE} ollama serve\n"
            "  In the app, the context length is in the settings."
        )
    if platform == "nixos":
        return (
            "Run: sudo systemctl start ollama\n"
            "  And in your configuration:\n"
            f'    services.ollama.environmentVariables.OLLAMA_CONTEXT_LENGTH = "{CONTEXT_SIZE}";'
        )
    return (
        "Run: sudo systemctl start ollama\n"
        "  Or without systemd:\n"
        f"    OLLAMA_CONTEXT_LENGTH={CONTEXT_SIZE} ollama serve\n"
        "  For the systemd service, run `sudo systemctl edit ollama` and add:\n"
        "    [Service]\n"
        f'    Environment="OLLAMA_CONTEXT_LENGTH={CONTEXT_SIZE}"'
    )


def format_command(command: tuple[str, ...] | list[str], platform: str) -> str:
    return subprocess.list2cmdline(command) if platform == "windows" else shlex.join(command)


# ---------------------------------------------------------------- Ollama


def find_ollama(platform: str) -> str | None:
    """Find the program, also where a fresh installation isn't on our PATH yet."""
    found = shutil.which("ollama")
    if found:
        return found
    candidates: list[Path] = []
    if platform == "windows":
        for variable, parts in (("LOCALAPPDATA", ("Programs", "Ollama")), ("ProgramFiles", ("Ollama",))):
            if os.environ.get(variable):
                candidates.append(Path(os.environ[variable], *parts, "ollama.exe"))
    elif platform == "macos":
        candidates += [
            Path("/Applications/Ollama.app/Contents/Resources/ollama"),
            Path("/opt/homebrew/bin/ollama"),
            Path("/usr/local/bin/ollama"),
        ]
    return next((str(path) for path in candidates if path.is_file()), None)


def ollama_models(timeout_s: float = 2.0) -> list[str] | None:
    """Return the names of the installed models, or None if no server answers."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(OLLAMA_TAGS_URL, timeout=timeout_s) as resp:
            models = json.loads(resp.read()).get("models") or []
        return [str(model.get("name", "")) for model in models]
    except (OSError, ValueError, AttributeError, http.client.HTTPException):
        return None


def wait_for_ollama(seconds: float = 15.0) -> list[str] | None:
    """Give a freshly installed server a moment to come up."""
    deadline = time.monotonic() + seconds
    while (models := ollama_models()) is None and time.monotonic() < deadline:
        time.sleep(1.0)
    return models


# ---------------------------------------------------------------- GGUF


@dataclass(frozen=True)
class GgufModel:
    label: str
    filename: str
    url: str
    size: int
    sha256: str


def load_model(variant: str, pins_file: Path | None = None) -> GgufModel:
    """The pinned weights from scripts/pins.env, or from the constants without that file."""
    pins = dict(FALLBACK_PINS)
    try:
        lines = (pins_file or PINS_FILE).read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    for line in lines:
        match = re.fullmatch(r"([A-Z0-9_]+)=(.*)", line.strip())
        if match:
            pins[match[1]] = match[2]
    prefix = {"e2b": "MODEL", "e4b": "MODEL_E4B"}[variant]
    return GgufModel(
        label=f"Gemma 4 {variant.upper()} QAT",
        filename=pins[f"{prefix}_FILE"],
        url=pins[f"{prefix}_URL"],
        size=int(pins[f"{prefix}_BYTES"]),
        sha256=pins[f"{prefix}_SHA256"].lower(),
    )


def default_gguf_dir(platform: str) -> Path:
    home = Path.home()
    if platform == "windows":
        base = Path(os.environ.get("LOCALAPPDATA") or home / "AppData" / "Local")
    elif platform == "macos":
        base = home / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or home / ".local" / "share")
    return base / "proofread" / "models"


def verify_sha256(path: Path, expected: str) -> bool:
    with open(path, "rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest() == expected.lower()


def _fetch_part(url: str, part: Path, size: int, on_progress: Callable[[int, int], None]) -> None:
    done = part.stat().st_size if part.exists() else 0
    request = urllib.request.Request(url)
    if done:
        request.add_header("Range", f"bytes={done}-")
    with urllib.request.urlopen(request, timeout=60) as resp:
        if done and resp.status == 206:
            match = re.match(r"bytes (\d+)-", resp.headers.get("Content-Range", ""))
            if not match or int(match[1]) != done:
                raise SetupError("the server answered the resume request with the wrong range")
        else:
            done = 0  # The server ignored the Range header and sends the whole file.
        with open(part, "ab" if done else "wb") as file:
            while chunk := resp.read(_CHUNK_SIZE):
                done += len(chunk)
                if done > size:
                    raise SetupError("the server sent more data than expected")
                file.write(chunk)
                on_progress(done, size)


def download_gguf(
    model: GgufModel, directory: Path, on_progress: Callable[[int, int], None] = lambda done, total: None
) -> Path:
    """Download into ``<filename>.part`` (resuming it if it exists), verify it, then rename it."""
    target = directory / model.filename
    part = directory / f"{model.filename}.part"
    try:
        if target.exists():
            if target.stat().st_size == model.size and verify_sha256(target, model.sha256):
                return target
            raise SetupError(f"{target} exists but is not the expected file. Move it away and try again.")
        directory.mkdir(parents=True, exist_ok=True)
        if part.exists() and part.stat().st_size > model.size:
            part.unlink()
        done = part.stat().st_size if part.exists() else 0
        if done < model.size:
            free = shutil.disk_usage(directory).free
            if free < model.size - done:
                raise SetupError(
                    f"not enough free space in {directory}: {(model.size - done) / 1e9:.2f} GB needed, "
                    f"{free / 1e9:.2f} GB free"
                )
            _fetch_part(model.url, part, model.size, on_progress)
        done = part.stat().st_size
        if done < model.size:
            raise SetupError(f"download stopped at {done} of {model.size} bytes. Run setup again to resume.")
        if not verify_sha256(part, model.sha256):
            part.unlink()
            raise SetupError("SHA-256 mismatch. The downloaded file was deleted.")
        os.replace(part, target)
    except (OSError, http.client.HTTPException) as exc:
        raise SetupError(f"download failed ({exc}). Run setup again to resume.") from exc
    return target


def llama_server_command(model_path: PurePath) -> list[str]:
    return [
        "llama-server",
        "--model", str(model_path),
        "--alias", LLAMA_ALIAS,
        "--host", "127.0.0.1",
        "--port", str(LLAMA_PORT),
        "--ctx-size", str(CONTEXT_SIZE),
        "--parallel", "1",
        "--jinja",
    ]  # fmt: skip


def llama_install_hint(platform: str) -> str:
    return {
        "windows": "winget install -e --id ggml.llamacpp",
        "macos": "brew install llama.cpp",
        "nixos": "nix shell nixpkgs#llama-cpp\n"
        "  Or run it as a service: services.proofread-local-model.enable = true;  # nixosModules.local-model",
    }.get(
        platform,
        "download a build from https://github.com/ggml-org/llama.cpp/releases\n"
        "  Or let scripts/install-linux.sh --backend llama set up a service with its own copy of E2B.",
    )


# ---------------------------------------------------------------- config.json


def ollama_endpoint(model: str) -> dict[str, Any]:
    return {"name": "ollama", "base_url": f"{OLLAMA_URL}/v1", "model": model}


def llama_endpoint() -> dict[str, Any]:
    return {"name": "local-gguf", "base_url": f"http://127.0.0.1:{LLAMA_PORT}/v1", "model": LLAMA_ALIAS}


def is_nix_managed(path: Path) -> bool:
    return str(path.resolve()).startswith("/nix/store/")


def read_config(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SetupError(f"could not read {path}: {exc}. Repair or rename it first.") from exc
    if not isinstance(data, dict) or not isinstance(data.get("endpoints") or [], list):
        raise SetupError(f"{path} is not a valid proofread config. Repair or rename it first.")
    return data


def with_endpoint(data: dict[str, Any], endpoint: dict[str, Any]) -> dict[str, Any]:
    """The config with this server in front. Other servers stay as fallbacks, and so does the rest."""
    known: dict[str, Any] = {}
    others = []
    for entry in data.get("endpoints") or []:
        if isinstance(entry, dict) and str(entry.get("base_url")).rstrip("/") == endpoint["base_url"]:
            known = known or entry
        else:
            others.append(entry)
    return {**data, "endpoints": [{**known, **endpoint}, *others]}


def write_config(path: Path, data: dict[str, Any]) -> Path | None:
    """Write the file only for this user to read. Returns the backup of the previous one."""
    from .setup_cli import _write_private  # it imports this module

    try:
        parse_config(data)  # never write something that can't be read again
        target = path.resolve()  # a dotfiles repository may link here
        target.parent.mkdir(parents=True, exist_ok=True)
        backup = None
        if target.exists():
            backup = target.with_name(target.name + ".bak")
            _write_private(backup, target.read_text(encoding="utf-8"))
        _write_private(target, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    except (OSError, ConfigError) as exc:
        raise SetupError(f"could not update {path}: {exc}") from exc
    return backup


# ---------------------------------------------------------------- the guided flow


@dataclass(frozen=True)
class SetupOptions:
    backend: str = "ollama"
    model: str = ""
    variant: str = ""
    gguf_dir: Path | None = None
    config: Path | None = None
    no_config: bool = False
    yes: bool = False
    dry_run: bool = False


@dataclass
class _Setup:
    options: SetupOptions
    platform: str
    pending: list[str] = field(default_factory=list)

    def confirm(self, question: str) -> bool:
        if self.options.yes:
            print(f"{question} yes (--yes)")
            return True
        try:
            return input(f"{question} [y/N] ").strip().lower() in ("y", "yes", "j", "ja")
        except EOFError:
            print("\n  No interactive input, so the answer is no. Pass --yes to accept.")
            return False

    def run_command(self, command: tuple[str, ...]) -> bool:
        print(f"  Running: {format_command(command, self.platform)}", flush=True)
        try:
            code = subprocess.run(command, check=False).returncode
        except OSError as exc:
            print(f"  Could not run it: {exc}")
            return False
        if code:
            print(f"  The command failed with exit code {code}.")
        return code == 0

    # ---- Ollama

    def install_ollama(self) -> str | None:
        plan = ollama_install_plan(self.platform)
        print("\nOllama is not installed.")
        if plan.command and shutil.which(plan.requires):
            if self.platform in ("debian", "linux"):
                print("  The official script installs it for the whole system and may ask for your sudo password.")
            print(f"  Command: {format_command(plan.command, self.platform)}")
            if self.confirm("Install Ollama with this command?"):
                self.run_command(plan.command)
                binary = find_ollama(self.platform)
                if binary:
                    return binary
                print("  The ollama command was not found afterwards. You may need a new terminal.")
        elif plan.command:
            print(f"  {plan.requires} is not available, so you have to install it by hand.")
        print(f"  {plan.manual}")
        return None

    def preview_ollama(self, model: str) -> None:
        binary = find_ollama(self.platform)
        if binary:
            print(f"\nOllama: {binary}")
        else:
            plan = ollama_install_plan(self.platform)
            print("\nOllama is not installed.")
            if plan.command:
                print(f"  [dry-run] would ask, then run: {format_command(plan.command, self.platform)}")
            print(f"  By hand: {plan.manual}")
        print(f"  [dry-run] would check {OLLAMA_TAGS_URL}")
        print(f"  [dry-run] would ask, then run: ollama pull {model}")
        print(f"\nTo start the server:\n  {ollama_start_hint(self.platform)}")

    def setup_ollama(self, model: str) -> bool:
        """True if the model is there."""
        binary = find_ollama(self.platform)
        # A server can also run without a local program, for example in a container.
        models = ollama_models()
        if binary is None and models is None:
            binary = self.install_ollama()
            if binary is None:
                self.pending.append("Install Ollama, then run this setup again")
                return False
            models = wait_for_ollama()
        if models is None:
            print("\nOllama is installed, but its server is not running.")
            print(f"  {ollama_start_hint(self.platform)}")
            self.pending.append("Start Ollama, then run this setup again")
            return False

        print(f"\nOllama is running ({OLLAMA_URL}).")
        if (model if ":" in model else f"{model}:latest") in models:
            print(f"  Model {model} is already installed.")
        elif binary is None:
            self.pending.append(f"There is no ollama command here. Where the server runs, run: ollama pull {model}")
            return False
        elif not (
            self.confirm(f"Download {model} now? This can be several GB.")
            and self.run_command((binary, "pull", model))
        ):
            self.pending.append(f"Run: ollama pull {model}, then run this setup again")
            return False
        print(f"  proofread needs a context length of {CONTEXT_SIZE}; more only costs memory. To set it:")
        print(f"  {ollama_start_hint(self.platform)}")
        return True

    # ---- GGUF

    def setup_gguf(self, model: GgufModel) -> bool:
        """True if the weights are there, or a server that has some."""
        directory = (self.options.gguf_dir or default_gguf_dir(self.platform)).expanduser().absolute()
        target = directory / model.filename
        dry_run = self.options.dry_run

        if not dry_run and not target.exists() and check_endpoint_health(EndpointConfig(**llama_endpoint()))[0]:
            print(f"\nA server already answers on http://127.0.0.1:{LLAMA_PORT}, so no download is needed.")
            return True

        print(f"\n{model.label} ({model.size / 1e9:.2f} GB)")
        print(f"  URL:     {model.url}\n  SHA-256: {model.sha256}\n  Target:  {target}")
        if dry_run:
            print("  [dry-run] would ask, then download the file (resumable) and verify it")
        elif target.exists() or self.confirm("Download the weights now?"):
            print("  Verifying the existing file..." if target.exists() else "  Downloading and verifying...")
            download_gguf(model, directory, _progress_printer())
            print("  SHA-256 verified.")
        else:
            self.pending.append("Download the weights: run this setup again")
            return False

        if not shutil.which("llama-server"):
            print(f"\nllama-server was not found. To install it: {llama_install_hint(self.platform)}")
        print(f"\nStart the server with:\n  {format_command(llama_server_command(target), self.platform)}")
        print("  It has no API key, so every program on this computer can use it while it runs.")
        return True

    # ---- config.json

    def configure(self, endpoint: dict[str, Any]) -> None:
        snippet = json.dumps(endpoint, ensure_ascii=True)
        if self.options.no_config:
            print(f"\nconfig.json stays as it is (--no-config). The entry for \"endpoints\":\n  {snippet}")
            return
        path = config_path(self.options.config).expanduser()
        print(f"\nConfiguration: {path}\n  Server to put first in \"endpoints\": {snippet}")
        if is_nix_managed(path):
            print("  This file belongs to Home Manager, so it stays as it is. Add the server to")
            print("  programs.proofread.endpoints and rebuild.")
            if not self.options.dry_run:
                self.pending.append("Add the server to programs.proofread.endpoints in Home Manager")
            return
        old = read_config(path)
        new = with_endpoint(old, endpoint)
        if new == old:
            print("  Already up to date.")
            return
        if len(new["endpoints"]) > 1:
            print(f"  Your other servers stay as fallbacks: {len(new['endpoints']) - 1}")
        if self.options.dry_run:
            print(f"  [dry-run] would ask, then {'update' if old else 'write'} this file")
            return
        if not self.confirm("Update this file?" if old else "Write this file?"):
            self.pending.append(f"Add the server to {path}")
            return
        backup = write_config(path, new)
        print("  Saved." + (f" The previous file is {backup}" if backup else ""))

    def run(self) -> int:
        options = self.options
        print(f"proofread model setup ({PLATFORM_LABELS[self.platform]}, backend: {options.backend})")
        if options.backend == "gguf":
            endpoint = llama_endpoint()
            ready = self.setup_gguf(load_model(options.variant or "e2b"))
        else:
            model = options.model or f"gemma4:{options.variant or 'e2b'}"
            endpoint = ollama_endpoint(model)
            if options.dry_run:
                self.preview_ollama(model)
                ready = True
            else:
                ready = self.setup_ollama(model)
        # A server without its model must not take the place of one that works.
        if ready:
            self.configure(endpoint)

        if options.dry_run:
            print("\nDry run finished. Nothing was changed.")
            return 0
        if self.pending:
            print("\nStill to do:")
            for step in self.pending:
                print(f"  - {step}")
            return 1
        print("\nSetup finished. To see whether the server answers: proofread --check-health")
        return 0


def _progress_printer() -> Callable[[int, int], None]:
    last = -1

    def show(done: int, total: int) -> None:
        nonlocal last
        percent = done * 100 // total
        if percent != last:
            last = percent
            end = "\n" if done >= total else ""
            print(f"\r  {percent:3d}%  {done / 1e9:.2f} / {total / 1e9:.2f} GB", end=end, flush=True)

    return show


def run_setup(options: SetupOptions, *, platform: str | None = None) -> int:
    """Run the guided setup. Returns 0 when done, 1 when steps are left, 2 on an error."""
    try:
        if options.backend == "gguf" and options.model:
            raise SetupError("--model is a name in Ollama. With --backend gguf, choose --variant e2b or e4b.")
        if options.backend != "gguf" and options.gguf_dir:
            raise SetupError("--gguf-dir needs --backend gguf.")
        if options.model.startswith("-"):
            raise SetupError(f"invalid model name: {options.model}")
        if options.dry_run:
            options = replace(options, yes=False)
        return _Setup(options, platform or detect_platform()).run()
    except SetupError as exc:
        print(f"\nSetup error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nSetup cancelled. A partial download is kept and can be resumed.", file=sys.stderr)
        return 130


def add_arguments(p: argparse.ArgumentParser) -> None:
    p.add_argument("--backend", choices=BACKENDS, default="ollama", help="ollama (default), or gguf for llama-server")
    p.add_argument("--model", default="", metavar="NAME", help="name of the Ollama model (default: gemma4:e2b)")
    p.add_argument("--variant", choices=VARIANTS, default="", help="size of Gemma 4: e2b (default) or the larger e4b")
    p.add_argument("--gguf-dir", type=Path, metavar="DIR", help="where to keep the downloaded weights")
    config = p.add_mutually_exclusive_group()
    config.add_argument("--config", type=Path, metavar="FILE", help="path of config.json")
    config.add_argument("--no-config", action="store_true", help="leave config.json alone")
    p.add_argument("--yes", action="store_true", help="answer every question with yes")
    p.add_argument("--dry-run", action="store_true", help="only show what would happen")


def run_args(args: argparse.Namespace) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")  # a path can have any character
    return run_setup(
        SetupOptions(
            backend=args.backend,
            model=args.model,
            variant=args.variant,
            gguf_dir=args.gguf_dir,
            config=args.config,
            no_config=args.no_config,
            yes=args.yes,
            dry_run=args.dry_run,
        )
    )
