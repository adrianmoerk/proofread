"""One proofreading run: ask the model in the background, review in the popup."""

from __future__ import annotations

from dataclasses import dataclass, replace
from functools import lru_cache
import os
import re
import threading
import time
from typing import Callable

from .client import CancelToken, CompletionResult, Progress, ProofreadClientError, RequestCancelled, proofread_with_fallback
from .config import ProofreadConfig
from .dictionary import filter_plan_with_dictionary, load_personal_dictionary
from .diff_guard import (
    FORMAT_WARNING,
    ProofreadPlan,
    build_format_plan,
    build_plan,
    damerau_levenshtein,
    find_protected_spans,
    fold_german,
    format_material,
    merge_format_plan,
)
from .prompts import CUSTOM, FORMAT


@dataclass(frozen=True)
class Checked:
    """A finished check, ready for review."""

    plan: ProofreadPlan
    meta: str
    # The model's answer. None: it wasn't asked, because the text is too short to be split.
    completion: CompletionResult | None = None
    format_only: bool = False  # nobody looked at the spelling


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
    if completion.warning:  # also visible when nothing was found in the other paragraphs
        parts.append("nicht alles geprüft")
    return " · ".join(parts)


def plan_for(
    text: str, completion: CompletionResult, *, dictionary: str | os.PathLike[str] | None = None
) -> ProofreadPlan:
    """What to change in `text`, without the words from the personal dictionary.

    `dictionary` is its file, if it isn't the one next to config.json.
    """
    plan = build_plan(text, completion.text)
    if completion.warning:  # shown above the changes
        plan = replace(plan, warning="\n".join(filter(None, (completion.warning, plan.warning))))
    return filter_plan_with_dictionary(plan, load_personal_dictionary(dictionary))


def check_loader(
    text: str, cfg: ProofreadConfig, *, dictionary: str | os.PathLike[str] | None = None
) -> Loader:
    def load(cancel: CancelToken, on_progress: Callable[[Progress], None]) -> Checked:
        started = time.monotonic()
        completion = proofread_with_fallback(text, cfg, cancel=cancel, on_progress=on_progress)
        plan = plan_for(text, completion, dictionary=dictionary)
        return Checked(plan, format_meta(completion, time.monotonic() - started), completion)

    return load


def _ask_for_breaks(
    text: str, cfg: ProofreadConfig, cancel: CancelToken, on_progress: Callable[[Progress], None]
) -> tuple[ProofreadPlan, CompletionResult | None]:
    """Where new paragraphs begin in `text`. Lists, code and short paragraphs are never sent."""
    material = format_material(text)
    if not material:
        return build_format_plan(text, ""), None
    # The cache of client.py tells the instructions apart, so both can answer the same paragraph.
    completion = proofread_with_fallback(
        material,
        replace(cfg, prompt_preset=CUSTOM, system_prompt=FORMAT),  # "auto" must not replace it
        cancel=cancel,
        on_progress=on_progress,
    )
    plan = build_format_plan(text, completion.text)
    if completion.warning:
        plan = replace(plan, warning="\n".join(filter(None, (completion.warning, plan.warning))))
    return plan, completion


def format_loader(text: str, cfg: ProofreadConfig) -> Loader:
    """Only split the text into paragraphs."""

    def load(cancel: CancelToken, on_progress: Callable[[Progress], None]) -> Checked:
        started = time.monotonic()
        plan, completion = _ask_for_breaks(text, cfg, cancel, on_progress)
        meta = format_meta(completion, time.monotonic() - started) if completion else ""
        return Checked(plan, meta, completion, format_only=True)

    return load


def add_format_loader(checked: Checked, cfg: ProofreadConfig) -> Loader:
    """Split what a check results in now into paragraphs, and add that to its changes.

    If it fails, the check stays as it is, with a warning: its result must not get lost.
    """

    def load(cancel: CancelToken, on_progress: Callable[[Progress], None]) -> Checked:
        started = time.monotonic()
        plan = checked.plan
        text = plan.apply()

        def report(progress: Progress) -> None:
            # Show the finished corrections, not how the same text is written once more.
            fraction = progress.fraction if progress.phase == "writing" else 0.0
            on_progress(Progress("starting" if progress.phase == "starting" else "writing", fraction, text))

        try:
            breaks, completion = _ask_for_breaks(text, cfg, cancel, report)
        except RequestCancelled:
            raise
        except ProofreadClientError as exc:
            breaks, completion = ProofreadPlan(text, text, [], warning=f"{FORMAT_WARNING}: {exc}"), None
        meta = format_meta(completion, time.monotonic() - started) if completion else checked.meta
        return replace(checked, plan=merge_format_plan(plan, breaks), meta=meta)

    return load


def proofread_and_format_loader(
    text: str, cfg: ProofreadConfig, *, dictionary: str | os.PathLike[str] | None = None
) -> Loader:
    """Correct the text, then split the corrected text into paragraphs. One review for both.

    Every change can be switched on and off alone. Corrections that start switched off are
    not in the text that gets split.
    """

    def load(cancel: CancelToken, on_progress: Callable[[Progress], None]) -> Checked:
        started = time.monotonic()
        both = bool(format_material(text))

        def first_half(progress: Progress) -> None:
            on_progress(replace(progress, fraction=progress.fraction / 2) if progress.phase == "writing" else progress)

        def second_half(progress: Progress) -> None:
            on_progress(replace(progress, fraction=0.5 + progress.fraction / 2))

        checked = check_loader(text, cfg, dictionary=dictionary)(cancel, first_half if both else on_progress)
        checked = add_format_loader(checked, cfg)(cancel, second_half)
        assert checked.completion is not None
        return replace(checked, meta=format_meta(checked.completion, time.monotonic() - started))

    return load


# The end of a sentence or line. The space behind it must be there already: "3." may
# still become "3.5".
_SENTENCE_END = re.compile(r"[.!?…:][\"'“”‘’»«)\]*_]*(?=\s)|\S(?=[ \t]*\n)")
_CHUNK = re.compile(r"\S+")
_MARKS = ".,;:!?…\"'„“”‚‘’»«()[]*_"


def _word_key(chunk: str) -> str:
    return fold_german(chunk.strip(_MARKS)) or chunk


@lru_cache(maxsize=8192)
def _word_cost(a: str, b: str) -> float:
    """0 for the same word, 1 for another one, less than 0.5 for a likely typo."""
    if a == b:
        return 0.0
    limit = max(1, min(len(a), len(b)) // 3)
    if min(len(a), len(b)) < 3 or abs(len(a) - len(b)) > limit or damerau_levenshtein(a, b) > limit:
        return 1.0
    return 0.4


def _prefix_ends(written: list[str], original: list[str]) -> list[tuple[int, float]]:
    """For each number of written words: how many original words they stand for, and the cost.

    0 means that the last written word has no counterpart, so the text can't be cut there.
    """
    band = 12 + len(written) // 20  # words that the model may have added or dropped
    infinite = float("inf")
    previous = [float(j) if j <= band else infinite for j in range(len(original) + 1)]
    ends = [(0, 0.0)]
    for i, word in enumerate(written, 1):
        row = [infinite] * (len(original) + 1)
        if i <= band:
            row[0] = float(i)
        best, best_cost = 0, infinite
        for j in range(max(1, i - band), min(len(original), i + band) + 1):
            same = _word_cost(word, original[j - 1])
            paired = previous[j - 1] + same
            row[j] = min(paired, previous[j] + 1, row[j - 1] + 1)
            if row[j] < best_cost:
                best, best_cost = (j if same < 0.5 and paired == row[j] else 0), row[j]
        ends.append((best, best_cost))
        previous = row
    return ends


def build_streaming_plan(
    original: str, streamed_text: str, *, dictionary: str | os.PathLike[str] | None = None
) -> ProofreadPlan | None:
    """Review the finished sentences of an answer that is still being written.

    The rest of `original` stays as it is, so nothing looks deleted only because the model
    hasn't reached it. None: there is no finished sentence yet that fits the original.
    """
    original = original.replace("\r\n", "\n")
    streamed = streamed_text.replace("\r\n", "\n").lstrip()
    if streamed.startswith("```") and "```" not in original:  # the model wrapped its answer
        streamed = streamed.partition("\n")[2]
    written = list(_CHUNK.finditer(streamed))
    source = list(_CHUNK.finditer(original))
    sentence_ends = {match.end() for match in _SENTENCE_END.finditer(streamed)}
    if not sentence_ends or not source:
        return None

    protected = find_protected_spans(original)
    ends = _prefix_ends([_word_key(m[0]) for m in written], [_word_key(m[0]) for m in source])
    for count in range(len(written), 0, -1):
        cut = written[count - 1].end()
        matched, cost = ends[count]
        if cut not in sentence_ends or not matched or cost / count > 0.4:
            continue
        # "das ?" became "das?": the mark on its own is a part of this sentence.
        while matched < len(source) and not source[matched][0].strip(".,;:!?…"):
            matched += 1
        end = source[matched - 1].end()
        if any(start < end < stop for start, stop, _ in protected):
            continue  # half a code block would not count as code
        # Compare only this part: with repeated sentences, the rest could be matched wrongly.
        plan = build_plan(original[:end], streamed[:cut])
        plan = filter_plan_with_dictionary(plan, load_personal_dictionary(dictionary))
        return replace(plan, original=original, model_output=plan.model_output + original[end:])
    return None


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
