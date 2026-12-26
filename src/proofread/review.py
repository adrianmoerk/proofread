"""One proofreading run: ask the model in the background, review in the popup."""

from __future__ import annotations

from dataclasses import dataclass
import re
import threading
import time
from typing import Callable

from .client import CancelToken, CompletionResult, Progress, proofread_with_fallback
from .config import ProofreadConfig
from .diff_guard import ProofreadPlan, build_plan


@dataclass(frozen=True)
class Checked:
    """A finished check, ready for review."""

    plan: ProofreadPlan
    meta: str


Loader = Callable[[CancelToken, Callable[[Progress], None]], Checked]


def format_model(model: str) -> str:
    """'gemma-4-e2b' and Ollama's 'gemma4:e2b' become 'Gemma 4 E2B'; other names stay."""
    if model == "proofread":  # what the proofread-llm service calls whatever it runs
        return "Lokales Modell"
    name = re.fullmatch(r"gemma-?(\d+)[-:](e?\d+b)", model.lower())
    return f"Gemma {name[1]} {name[2].upper()}" if name else model.rsplit("/", 1)[-1][:32]


def format_meta(completion: CompletionResult, seconds: float) -> str:
    """For example 'Gemma 4 E2B · 0,8 s'."""
    parts = [format_model(completion.model), f"{seconds:.1f} s".replace(".", ",")]
    if completion.backend_note:
        parts.append(completion.backend_note)
    return " · ".join(parts)


def check_loader(text: str, cfg: ProofreadConfig) -> Loader:
    def load(cancel: CancelToken, on_progress: Callable[[Progress], None]) -> Checked:
        started = time.monotonic()
        completion = proofread_with_fallback(text, cfg, cancel=cancel, on_progress=on_progress)
        return Checked(build_plan(text, completion.text), format_meta(completion, time.monotonic() - started))

    return load


class LoadTask:
    """Runs a loader in a thread. The popup polls it; cancel() aborts the request."""

    def __init__(self, load: Loader) -> None:
        self._load = load
        self._cancel = CancelToken()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._started = time.monotonic()
        self.progress = Progress("asking")
        self.result: Checked | None = None
        self.error: Exception | None = None

    def start(self) -> LoadTask:
        self._thread.start()
        return self

    @property
    def done(self) -> bool:
        return self.result is not None or self.error is not None

    @property
    def elapsed(self) -> float:
        return time.monotonic() - self._started

    def cancel(self) -> None:
        self._cancel.cancel()

    def join(self, timeout: float | None = None) -> bool:
        self._thread.join(timeout)
        return not self._thread.is_alive()

    def _set_progress(self, progress: Progress) -> None:
        self.progress = progress

    def _run(self) -> None:
        try:
            result = self._load(self._cancel, self._set_progress)
            self._cancel.raise_if_cancelled()
            self.result = result
        except Exception as exc:  # also a bug must show up in the popup, not hang it
            self.error = exc
