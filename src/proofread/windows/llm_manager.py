"""Self-contained Windows llama-server.exe & Gemma 4 E2B downloader and lifecycle manager."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import threading
import time
from typing import Callable
import urllib.error
import urllib.request
import zipfile

from ..config import config_path
from .win32 import assign_process_to_kill_on_close_job

DEFAULT_PORT = 18475
DEFAULT_CONTEXT = 4096

# Fallback pins (kept in sync with scripts/pins.env; load_pins() reads pins.env when present).
_FALLBACK_PINS = {
    "MODEL_FILE": "gemma-4-E2B-it-qat-UD-Q4_K_XL.gguf",
    "MODEL_URL": (
        "https://huggingface.co/unsloth/gemma-4-E2B-it-qat-GGUF/resolve/"
        "66a399f68ddd113b06dff02fca9523e55465d11d/gemma-4-E2B-it-qat-UD-Q4_K_XL.gguf"
    ),
    "MODEL_BYTES": "2620370976",
    "MODEL_SHA256": "e531007218dfab990486a5de7676a6932d6ea8dea233d1f698d7c21cf8a16889",
    "LLAMA_VERSION": "b12622",
    "LLAMA_URL": "https://github.com/ggml-org/llama.cpp/releases/download/b12622",
}


@dataclass(frozen=True)
class DownloadPins:
    model_file: str
    model_url: str
    model_bytes: int
    model_sha256: str
    llama_version: str
    llama_url: str

    @property
    def llama_win_vulkan_zip(self) -> str:
        return f"llama-{self.llama_version}-bin-win-vulkan-x64.zip"

    @property
    def llama_win_cpu_zip(self) -> str:
        return f"llama-{self.llama_version}-bin-win-cpu-x64.zip"

    @property
    def llama_win_vulkan_url(self) -> str:
        return f"{self.llama_url}/{self.llama_win_vulkan_zip}"

    @property
    def llama_win_cpu_url(self) -> str:
        return f"{self.llama_url}/{self.llama_win_cpu_zip}"


def _find_pins_file() -> Path | None:
    candidates: list[Path] = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        candidates.append(Path(sys._MEIPASS) / "pins.env")  # type: ignore[attr-defined]
    candidates.append(Path(__file__).resolve().parents[3] / "scripts" / "pins.env")
    for path in candidates:
        if path.is_file():
            return path
    return None


def load_pins(pins_file: Path | None = None) -> DownloadPins:
    """Read model & llama.cpp pins from scripts/pins.env (or fallback constants)."""
    raw = dict(_FALLBACK_PINS)
    path = pins_file or _find_pins_file()
    if path and path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            raw[key.strip()] = val.strip()
    return DownloadPins(
        model_file=raw["MODEL_FILE"],
        model_url=raw["MODEL_URL"],
        model_bytes=int(raw["MODEL_BYTES"]),
        model_sha256=raw["MODEL_SHA256"].lower(),
        llama_version=raw["LLAMA_VERSION"],
        llama_url=raw["LLAMA_URL"].rstrip("/"),
    )


def default_data_dir() -> Path:
    """Where Windows stores llama-server.exe, the GGUF model, and runtime files."""
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / "proofread" / "llm"
    return Path.home() / ".local" / "share" / "proofread-llm"


@dataclass(frozen=True)
class DownloadProgress:
    stage: str  # "llama", "model", "verify", "done"
    message: str
    downloaded: int = 0
    total: int = 0

    @property
    def fraction(self) -> float | None:
        if self.total <= 0:
            return None
        return min(1.0, max(0.0, self.downloaded / self.total))


def _sha256_file(path: Path, cancel: threading.Event | None = None) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            if cancel and cancel.is_set():
                raise InterruptedError("Download abgebrochen.")
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def download_file(
    url: str,
    dest: Path,
    *,
    expected_bytes: int = 0,
    expected_sha256: str = "",
    stage: str = "download",
    label: str = "",
    on_progress: Callable[[DownloadProgress], None] | None = None,
    cancel: threading.Event | None = None,
) -> Path:
    """Download `url` to `dest` with `.part` resume support and optional SHA-256 verification."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file():
        if not expected_sha256 or _sha256_file(dest, cancel) == expected_sha256:
            return dest
        dest.unlink(missing_ok=True)

    part = dest.with_name(dest.name + ".part")
    existing = part.stat().st_size if part.is_file() else 0
    headers = {"User-Agent": "proofread-windows/0.1"}
    if existing > 0:
        headers["Range"] = f"bytes={existing}-"

    req = urllib.request.Request(url, headers=headers)
    try:
        resp = urllib.request.urlopen(req, timeout=30)
    except urllib.error.HTTPError as exc:
        if exc.code == 416 and existing > 0:
            # Range not satisfiable: file may already be complete
            part.replace(dest)
            if not expected_sha256 or _sha256_file(dest, cancel) == expected_sha256:
                return dest
            dest.unlink(missing_ok=True)
            req = urllib.request.Request(url, headers={"User-Agent": "proofread-windows/0.1"})
            resp = urllib.request.urlopen(req, timeout=30)
            existing = 0
        else:
            raise

    with resp:
        is_partial = getattr(resp, "status", 200) == 206
        if not is_partial:
            existing = 0
        content_len = int(resp.headers.get("Content-Length") or 0)
        total = (existing + content_len) if content_len else expected_bytes
        mode = "ab" if is_partial else "wb"
        downloaded = existing
        last_report = 0.0
        with part.open(mode) as out:
            while True:
                if cancel and cancel.is_set():
                    raise InterruptedError("Download abgebrochen.")
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                downloaded += len(chunk)
                now = time.monotonic()
                if on_progress and now - last_report >= 0.15:
                    last_report = now
                    on_progress(DownloadProgress(stage, label, downloaded, total))

    if expected_sha256:
        if on_progress:
            on_progress(DownloadProgress("verify", "Prüfe Prüfsumme (SHA-256) …", total, total))
        digest = _sha256_file(part, cancel)
        if digest != expected_sha256.lower():
            part.unlink(missing_ok=True)
            raise RuntimeError(
                f"Prüfsumme für {dest.name} stimmt nicht überein (erwartet {expected_sha256[:12]}…, "
                f"erhalten {digest[:12]}…)."
            )

    part.replace(dest)
    return dest


def build_llama_server_args(
    *,
    server_exe: Path,
    model_path: Path,
    api_key_file: Path,
    port: int = DEFAULT_PORT,
    backend: str = "vulkan",
    context_per_slot: int = DEFAULT_CONTEXT,
) -> list[str]:
    """Build llama-server CLI arguments matching scripts/llm-serve.sh for Gemma 4 E2B."""
    use_gpu = backend == "vulkan"
    draft_tokens = 8 if use_gpu else 3
    parallel = 4 if use_gpu else 1
    total_ctx = context_per_slot * parallel

    args = [
        str(server_exe),
        "--model",
        str(model_path),
        "--alias",
        "proofread",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--api-key-file",
        str(api_key_file),
        "--offline",
        "--no-webui",
        "--no-slots",
        "--parallel",
        str(parallel),
        "--ctx-size",
        str(total_ctx),
        "--cont-batching",
        "--flash-attn",
        "on",
        "--cache-type-k",
        "f16",
        "--cache-type-v",
        "f16",
        "--batch-size",
        "1024",
        "--ubatch-size",
        "512",
        "--fit",
        "off",
        "--no-op-offload",
        "--jinja",
        "--reasoning",
        "off",
        "--swa-full",
        "--cache-ram",
        "0",
        "--spec-type",
        "ngram-simple",
        "--spec-ngram-simple-size-n",
        "1",
        "--spec-ngram-simple-size-m",
        str(draft_tokens),
        "--spec-ngram-simple-min-hits",
        "1",
    ]
    if use_gpu:
        args.extend(
            [
                "--device",
                "Vulkan0",
                "--gpu-layers",
                "99",
                "--override-tensor",
                "(per_layer_token_embd|token_embd)[.]weight=Vulkan0",
            ]
        )
    else:
        args.extend(["--device", "none"])
    return args


def _creation_flags() -> int:
    if sys.platform == "win32":
        return getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    return 0


class LocalLLMManager:
    """Downloads, configures, starts and stops the local llama-server.exe process."""

    def __init__(
        self,
        data_dir: Path | None = None,
        pins: DownloadPins | None = None,
        port: int = DEFAULT_PORT,
    ) -> None:
        self.data_dir = data_dir or default_data_dir()
        self.pins = pins or load_pins()
        self.port = port
        self.bin_dir = self.data_dir / "bin" / self.pins.llama_version
        self.models_dir = self.data_dir / "models"
        self.run_dir = self.data_dir / "run"
        self.api_key_file = self.data_dir / "api-key"
        self.off_file = self.run_dir / "off"
        self.backend_file = self.run_dir / "backend"
        self.log_file = self.run_dir / "llama-server.log"

        self._proc: subprocess.Popen[bytes] | None = None
        self._job_handle: int | None = None
        self._lock = threading.Lock()
        self.active_backend: str = ""

    @property
    def server_exe(self) -> Path:
        return self.bin_dir / "llama-server.exe"

    @property
    def model_path(self) -> Path:
        return self.models_dir / self.pins.model_file

    @property
    def is_installed(self) -> bool:
        return self.server_exe.is_file() and self.model_path.is_file()

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def ensure_api_key(self) -> Path:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        if not self.api_key_file.is_file() or not self.api_key_file.read_text(encoding="ascii").strip():
            self.api_key_file.write_text(secrets.token_hex(32), encoding="ascii")
        return self.api_key_file

    def endpoint_dict(self) -> dict[str, object]:
        """Endpoint config entry for config.json."""
        self.ensure_api_key()
        return {
            "name": "local-proofread",
            "base_url": f"http://127.0.0.1:{self.port}/v1",
            "model": "proofread",
            "api_key_file": str(self.api_key_file),
            "off_file": str(self.off_file),
            "weights_file": str(self.model_path),
            "weights_bytes": self.pins.model_bytes,
            "backend_file": str(self.backend_file),
        }

    def download_all(
        self,
        *,
        on_progress: Callable[[DownloadProgress], None] | None = None,
        cancel: threading.Event | None = None,
    ) -> None:
        """Download llama-server.exe (Vulkan, fallback CPU) and Gemma 4 E2B."""
        self.bin_dir.mkdir(parents=True, exist_ok=True)
        self.models_dir.mkdir(parents=True, exist_ok=True)
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.ensure_api_key()

        if not self.server_exe.is_file():
            zip_dest = self.data_dir / self.pins.llama_win_vulkan_zip
            try:
                download_file(
                    self.pins.llama_win_vulkan_url,
                    zip_dest,
                    stage="llama",
                    label=f"Lade llama.cpp {self.pins.llama_version} (Vulkan) …",
                    on_progress=on_progress,
                    cancel=cancel,
                )
            except urllib.error.HTTPError:
                zip_dest = self.data_dir / self.pins.llama_win_cpu_zip
                download_file(
                    self.pins.llama_win_cpu_url,
                    zip_dest,
                    stage="llama",
                    label=f"Lade llama.cpp {self.pins.llama_version} (CPU) …",
                    on_progress=on_progress,
                    cancel=cancel,
                )
            if on_progress:
                on_progress(DownloadProgress("llama", "Entpacke llama-server.exe …", 0, 0))
            self._extract_llama_zip(zip_dest)
            zip_dest.unlink(missing_ok=True)

        if not self.model_path.is_file():
            download_file(
                self.pins.model_url,
                self.model_path,
                expected_bytes=self.pins.model_bytes,
                expected_sha256=self.pins.model_sha256,
                stage="model",
                label="Lade Gemma 4 E2B (2,6 GB) …",
                on_progress=on_progress,
                cancel=cancel,
            )

        if on_progress:
            on_progress(DownloadProgress("done", "Download abgeschlossen.", 1, 1))

    def _extract_llama_zip(self, zip_path: Path) -> None:
        tmp_dir = self.bin_dir.with_name(self.bin_dir.name + ".tmp")
        shutil.rmtree(tmp_dir, ignore_errors=True)
        tmp_dir.mkdir(parents=True, exist_ok=True)
        try:
            with zipfile.ZipFile(zip_path, "r") as zf:
                for member in zf.infolist():
                    if member.is_dir():
                        continue
                    name = Path(member.filename).name
                    if not name:
                        continue
                    target = tmp_dir / name
                    with zf.open(member) as src, target.open("wb") as dst:
                        shutil.copyfileobj(src, dst)
            if not (tmp_dir / "llama-server.exe").is_file():
                raise RuntimeError("llama-server.exe wurde im Archiv nicht gefunden.")
            shutil.rmtree(self.bin_dir, ignore_errors=True)
            tmp_dir.replace(self.bin_dir)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def detect_backend(self) -> str:
        """Check whether llama-server sees a Vulkan0 device; otherwise fall back to CPU."""
        if not self.server_exe.is_file():
            return "cpu-fallback"
        try:
            out = subprocess.run(
                [str(self.server_exe), "--list-devices"],
                capture_output=True,
                text=True,
                timeout=15,
                creationflags=_creation_flags(),
            )
            combined = f"{out.stdout}\n{out.stderr}"
            if "Vulkan0:" in combined:
                return "vulkan"
        except Exception:
            pass
        return "cpu-fallback"

    def start(self) -> str:
        """Start llama-server.exe in the background. Returns the chosen backend."""
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return self.active_backend
            if not self.is_installed:
                raise RuntimeError("Lokales Sprachmodell ist noch nicht heruntergeladen.")
            self.run_dir.mkdir(parents=True, exist_ok=True)
            self.off_file.unlink(missing_ok=True)
            self.ensure_api_key()

            backend = self.detect_backend()
            args = build_llama_server_args(
                server_exe=self.server_exe,
                model_path=self.model_path,
                api_key_file=self.api_key_file,
                port=self.port,
                backend=backend,
            )
            env = dict(os.environ)
            env["LLAMA_ARG_AGENT"] = "0"
            if backend != "vulkan":
                env["CUDA_VISIBLE_DEVICES"] = ""

            log_fh = self.log_file.open("wb")
            try:
                proc = subprocess.Popen(
                    args,
                    stdout=log_fh,
                    stderr=subprocess.STDOUT,
                    env=env,
                    cwd=str(self.bin_dir),
                    creationflags=_creation_flags(),
                )
            finally:
                log_fh.close()

            self._proc = proc
            self._job_handle = assign_process_to_kill_on_close_job(proc.pid)
            self.active_backend = backend
            self.backend_file.write_text(backend + "\n", encoding="ascii")
            return backend

    def stop(self) -> None:
        """Stop the local llama-server.exe cleanly."""
        with self._lock:
            proc = self._proc
            self._proc = None
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
            self.run_dir.mkdir(parents=True, exist_ok=True)
            self.backend_file.unlink(missing_ok=True)
            self.off_file.write_text("off\n", encoding="ascii")
            self.active_backend = ""


def write_windows_config(
    *,
    endpoints: list[dict[str, object]],
    prompt_preset: str = "de-en",
    paste_mode: str = "auto",
    ui_language: str = "auto",
    target: Path | None = None,
) -> Path:
    """Write ~/.config/proofread/config.json (preserving extra keys if present)."""
    path = target or config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data: dict[str, object] = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            pass
    data["endpoints"] = endpoints
    data["prompt_preset"] = prompt_preset
    data["paste_mode"] = paste_mode
    data["ui_language"] = ui_language
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path
