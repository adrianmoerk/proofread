"""Review popup without GTK: state machine, wording and preview. See popup_gtk.py."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, replace
import difflib
import re
from typing import Callable, Sequence

from .client import CompletionResult, Progress
from .config import EndpointConfig, ProofreadConfig
from .dictionary import add_to_personal_dictionary
from .diff_guard import Hunk, ProofreadPlan, apply_hunks
from .i18n import set_language, t
from .messages import hunk_category, hunk_explanation, hunk_label
from .review import Checked, Loader, LoadTask, add_format_loader, check_loader, format_loader, format_model

APP_ID = "org.proofread.popup"  # window rules and find_popup() match it


@dataclass(frozen=True)
class PopupResult:
    """What the user decided. No text means: leave the text alone."""

    text: str | None
    # Whether the popup had the focus from the first moment to the last. Then closing it
    # gives the focus back to the window from before, also where nothing can check that.
    kept_focus: bool = False


# The guard switches these off, because they may change what the text says.
_UNSAFE_KINDS = ("rewrite", "grammar")
# (selected index, (enabled, new_text) of every hunk)
_Snapshot = tuple[int, list[tuple[bool, str]]]


@dataclass
class PopupState:
    """Headless state machine for Vim navigation, hunk toggling, inline edits and undo."""

    plan: ProofreadPlan
    selected_index: int = 0
    meta_label: str = ""
    undo_stack: list[_Snapshot] = field(default_factory=list)

    @property
    def hunks(self) -> list[Hunk]:
        return self.plan.hunks

    def _snapshot(self) -> _Snapshot:
        return self.selected_index, [(h.enabled, h.new_text) for h in self.hunks]

    def _push_undo(self) -> None:
        self.undo_stack.append(self._snapshot())

    def _with_partners(self, hunks: list[Hunk]) -> list[Hunk]:
        """Also the other half of each moved word: alone, it would double or lose the word."""
        groups = {h.group for h in hunks} - {None}
        return [h for h in self.hunks if h in hunks or h.group in groups]

    def select_next(self) -> int:
        if self.hunks:
            self.selected_index = min(len(self.hunks) - 1, self.selected_index + 1)
        return self.selected_index

    def select_prev(self) -> int:
        if self.hunks:
            self.selected_index = max(0, self.selected_index - 1)
        return self.selected_index

    def select_first(self) -> int:
        self.selected_index = 0
        return self.selected_index

    def select_last(self) -> int:
        if self.hunks:
            self.selected_index = len(self.hunks) - 1
        return self.selected_index

    def select_index(self, idx: int) -> int:
        if self.hunks:
            self.selected_index = max(0, min(len(self.hunks) - 1, idx))
        return self.selected_index

    def select_first_held_back(self) -> int:
        """Start on the first change that is off, because that one needs a decision."""
        self.selected_index = next((i for i, h in enumerate(self.hunks) if not h.enabled), 0)
        return self.selected_index

    def select_held_back(self, step: int) -> int:
        """Go to the next (step 1) or previous (step -1) change that is off, and wrap around."""
        count = len(self.hunks)
        for distance in range(1, count):
            index = (self.selected_index + step * distance) % count
            if not self.hunks[index].enabled:
                self.selected_index = index
                break
        return self.selected_index

    def toggle_index(self, idx: int) -> bool:
        if not self.hunks or not (0 <= idx < len(self.hunks)):
            return False
        self._push_undo()
        enabled = not self.hunks[idx].enabled
        for h in self._with_partners([self.hunks[idx]]):
            h.enabled = enabled
        return enabled

    def toggle_current(self) -> bool:
        return self.toggle_index(self.selected_index)

    def edit_hunk(self, index: int, new_text: str) -> bool:
        """Use the user's own wording for one change, and switch it on."""
        if not (0 <= index < len(self.hunks)):
            return False
        h = self.hunks[index]
        if h.enabled and h.new_text == new_text:
            return False
        self._push_undo()
        h.new_text = new_text
        for partner in self._with_partners([h]):
            partner.enabled = True
        return True

    def ignore_word(self, index: int) -> bool:
        """Switch off this change and all others of the same word, whatever its case."""
        if not (0 <= index < len(self.hunks)):
            return False
        word = self.hunks[index].orig_text.casefold()
        same = self._with_partners([h for h in self.hunks if h.orig_text.casefold() == word])
        if not any(h.enabled for h in same):
            return False
        self._push_undo()
        for h in same:
            h.enabled = False
        return True

    def enable_all_safe(self) -> bool:
        """Enable every hunk that the guard doesn't hold back because of what it is."""
        if not self.hunks:
            return False
        before = self._snapshot()
        changed = False
        for h in self.hunks:
            if h.kind not in _UNSAFE_KINDS and h.reason != "protected" and not h.enabled:
                h.enabled = True
                changed = True
        if changed:
            self.undo_stack.append(before)
            return True
        return False

    @property
    def held_back(self) -> list[Hunk]:
        """Rewrites and grammar that are still off. Protected spans (URLs, paths, code) don't count."""
        protected = self._with_partners([h for h in self.hunks if h.reason == "protected"])
        return [h for h in self.hunks if h.kind in _UNSAFE_KINDS and not h.enabled and h not in protected]

    def enable_rewrites(self) -> bool:
        """Turn on every held-back rewrite, and nothing the user turned off on purpose."""
        held_back = self.held_back
        if not held_back:
            return False
        self._push_undo()
        for h in held_back:
            h.enabled = True
        return True

    def undo(self) -> bool:
        """Take back the last toggle, edit or ignored word."""
        if not self.undo_stack:
            return False
        self.selected_index, before = self.undo_stack.pop()
        for h, (enabled, new_text) in zip(self.hunks, before):
            h.enabled, h.new_text = enabled, new_text
        return True

    def current_text(self) -> str:
        return apply_hunks(self.plan.original, self.hunks)

    def counts(self) -> tuple[int, int, int]:
        """Return (enabled_count, total_count, blocked_rewrite_count)."""
        total = len(self.hunks)
        enabled = sum(1 for h in self.hunks if h.enabled)
        blocked = sum(1 for h in self.hunks if h.kind == "rewrite" and not h.enabled)
        return enabled, total, blocked


def can_apply_unseen(plan: ProofreadPlan) -> bool:
    """Whether an Enter pressed before the result was there may accept it.

    Not if anything is held back, or if there is a warning that the user has to read.
    """
    return not plan.suspicious and not plan.warning and all(h.enabled for h in plan.hunks)


def add_to_dictionary(text: str) -> bool:
    """Add a word to the personal dictionary, if it is new. False: there is no word in it."""
    word = " ".join(text.split())
    if not any(char.isalnum() for char in word):
        return False
    add_to_personal_dictionary(word)
    return True


def _visible_token(text: str) -> str:
    """Render whitespace/newlines visibly so hunk labels are always readable."""
    if text == "\n":
        return t("hunk.newline")
    if text == "\n\n":
        return t("hunk.blank_line")
    if text and text.strip() == "":
        if "\n" in text:
            return text.replace("\n", "↵").replace(" ", "␣").replace("\t", "⇥")
        return t("hunk.spaces", marks="␣" * len(text))
    return text.replace("\n", "↵").replace("\t", "⇥")


def hunk_parts(h: Hunk) -> tuple[str, str]:
    """What the hunk list shows as (before, after)."""
    if h.reason == "paragraph-break" and not h.new_text.strip():
        left, right = h.context_before.split()[-1:], h.context_after.split()[:1]
        return " ".join(left + right), " ".join([*left, "↵↵" if h.new_text == "\n\n" else _visible_token(h.new_text), *right])
    if not h.orig_text:
        anchor = h.context_before.split()
        tail_word = anchor[-1] if anchor else "…"
        return tail_word, f"{tail_word}{_visible_token(h.new_text)}"
    if not h.new_text:
        return _visible_token(h.orig_text), t("hunk.removed")
    if h.orig_text.isspace() and h.new_text == "-":
        left = h.context_before.split()[-1] if h.context_before.split() else ""
        right = h.context_after.split()[0] if h.context_after.split() else ""
        if left and right:
            return f"{left} {right}", f"{left}-{right}"
    return _visible_token(h.orig_text), _visible_token(h.new_text)


def format_hunk_label(h: Hunk) -> str:
    """Compact human-readable diff label for the hunk list."""
    return " → ".join(hunk_parts(h))


def format_hunk_detail(h: Hunk) -> str:
    """Plain-language explanation of one change: whether it is used, and why."""
    state = t("hunk.used" if h.enabled else "hunk.unused")
    return f"{state} {hunk_label(h)}: {hunk_explanation(h)}"


def format_count(enabled: int, total: int) -> str:
    if total == 1:
        return t("count.one_on" if enabled else "count.one_off")
    if enabled == total:
        return t("count.all", total=total)
    return t("count.some", enabled=enabled, total=total)


def format_held_back(hunks: list[Hunk]) -> tuple[str, str]:
    """(what is still off, button to turn it on), with the words of the badges in the list."""
    # The two ends of a moved word are one change.
    hunks = [h for i, h in enumerate(hunks) if h.group is None or h.group not in {o.group for o in hunks[:i]}]
    if any(hunk_category(h) != "kind.rewrite" for h in hunks):
        kinds = ", ".join(f"{count}× {label}" for label, count in Counter(map(hunk_label, hunks)).items())
        return t("held_back.mixed", kinds=kinds), t("held_back.mixed.button")
    if len(hunks) == 1:
        return t("held_back.one"), t("held_back.one.button")
    return t("held_back.many", count=len(hunks)), t("held_back.many.button")


def format_apply(enabled: int, *, copies: bool) -> str:
    if not enabled:
        return t("apply.none")
    if copies:
        return t("apply.copy")
    return t("apply.one") if enabled == 1 else t("apply.many", count=enabled)


def format_progress(progress: Progress, elapsed: float) -> tuple[str, float | None]:
    """Status line and bar position (None: not known yet) while the model works."""
    label = t("loading.starting" if progress.phase == "starting" else "loading.checking")
    if elapsed >= 2:
        label += f" {elapsed:.0f} s"
    # Reading is the shorter part; writing repeats about as much text as was sent.
    if progress.phase == "reading":
        return label, progress.fraction * 0.2
    if progress.phase == "writing":
        return label, min(0.98, 0.2 + progress.fraction * 0.8)
    return label, None


def selected_preview_offset(original: str, hunks: list[Hunk], selected_index: int) -> int:
    """Compute character offset of selected_index inside the rendered final output."""
    if not hunks or not (0 <= selected_index < len(hunks)):
        return 0
    offset = 0
    cursor = 0
    for idx, h in enumerate(hunks):
        if h.orig_start < cursor:
            continue
        offset += h.orig_start - cursor
        if idx == selected_index:
            return offset
        if h.enabled:
            offset += len(h.new_text)
        else:
            offset += len(h.orig_text)
        cursor = h.orig_end
    return offset


PREVIEW_MODES = ("output", "diff", "plain")

_WORD = re.compile(r"\S+")
# Words the model may have dropped so far and that still count as the same place.
_STREAM_LOOKAHEAD = 8


def build_stream_segments(original: str, written: str) -> list[tuple[str, str]]:
    """Build (text, style_tag) segments while the model is still writing.

    What it has written so far, with new words as 'ins', and then as 'pending' the part of
    the original that it hasn't reached. This is only a preview: nothing here was checked
    by the diff guard yet.
    """
    old = list(_WORD.finditer(original))
    new = list(_WORD.finditer(written))
    if not new:
        return [(original, "pending")]
    matcher = difflib.SequenceMatcher(
        None, [m[0] for m in old[: len(new) + _STREAM_LOOKAHEAD]], [m[0] for m in new], autojunk=False
    )
    changed: set[int] = set()
    old_end = new_end = 0
    for tag, _i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            old_end, new_end = i2, j2
        else:
            changed.update(range(j1, j2))
    unfinished = not written[-1].isspace()
    if unfinished:
        changed.discard(len(new) - 1)  # would light up while half of the word is missing

    segments: list[tuple[str, str]] = []
    cursor = 0
    for index in sorted(changed):
        start, end = new[index].span()
        segments += [(written[cursor:start], "plain"), (written[start:end], "ins")]
        cursor = end
    segments.append((written[cursor:], "plain"))
    # Every new word after the last known one stands for one word of the original.
    reached = min(len(old), old_end + len(new) - new_end)
    rest = original[old[reached - 1].end() if reached else 0 :]
    segments.append((rest if unfinished else rest.lstrip(), "pending"))
    return [segment for segment in segments if segment[0]]


def build_preview_segments(
    original: str,
    hunks: list[Hunk],
    selected_index: int,
    *,
    mode: str = "output",
) -> list[tuple[str, str, int | None]]:
    """Build (text, style_tag, hunk_index) segments for live preview.

    Modes:
      - 'output': exact final text (no struck-through old words or [+...] markers),
        with subtle green highlight on applied changes and stronger focus mark.
      - 'plain': exact final text with zero formatting/highlights.
      - 'diff': inline diff showing the struck-through original before every applied
        replacement and [+...] placeholders for disabled insertions.
    """
    if mode == "plain":
        return [(apply_hunks(original, hunks), "plain", None)]

    segments: list[tuple[str, str, int | None]] = []
    cursor = 0
    for idx, h in enumerate(hunks):
        if h.orig_start < cursor:
            continue
        if h.orig_start > cursor:
            segments.append((original[cursor : h.orig_start], "plain", None))
        active = idx == selected_index
        if h.enabled:
            if mode == "diff" and h.orig_text:
                shown = _visible_token(h.orig_text) if h.orig_text.isspace() else h.orig_text
                if h.new_text:
                    shown += "\u2009"  # keep old and new word apart
                segments.append((shown, "del_active" if active else "del", idx))
            if h.new_text:
                if active:
                    tag = "added_active" if not h.orig_text else "ins_active"
                elif not h.orig_text:
                    tag = "added"
                elif h.kind == "typo":
                    tag = "typo"
                else:
                    tag = "ins"
                segments.append((h.new_text, tag, idx))
        else:
            if h.orig_text == "\n" and active:
                # Show a visible newline marker right before the actual line break so
                # blocked newline deletions are immediately locatable in the preview.
                segments.append(("↵", "rewrite_active" if h.kind == "rewrite" else "disabled_active", idx))
                segments.append(("\n", "plain", None))
                cursor = h.orig_end
                continue
            if mode == "diff":
                shown = h.orig_text if h.orig_text else f"[+{h.new_text}]"
            else:
                shown = h.orig_text
            if shown:
                if h.kind == "rewrite" and active:
                    tag = "rewrite_active"
                elif active:
                    tag = "disabled_active"
                else:
                    tag = "disabled" if mode == "diff" else "plain"
                segments.append((shown, tag, idx))
        cursor = h.orig_end
    if cursor < len(original):
        segments.append((original[cursor:], "plain", None))
    return segments


def preload_gtk() -> None:
    """Import GTK ahead of time, so the window opens sooner."""
    try:
        from . import popup_gtk  # noqa: F401
    except Exception:
        pass  # run_gtk_popup reports the real error


def endpoint_labels(endpoints: Sequence[EndpointConfig]) -> list[str]:
    """What the popup calls each server: its model, and its name if others have the same model."""
    models = [format_model(ep.model) for ep in endpoints]
    labels = [f"{model} · {ep.name}" if models.count(model) > 1 else model for ep, model in zip(endpoints, models)]
    return [label if len(label) <= 28 else f"{label[:27]}…" for label in labels]


def used_endpoint(endpoints: Sequence[EndpointConfig], completion: CompletionResult) -> int | None:
    """Which server gave this answer. Without names, two models of one server share theirs."""
    named = [i for i, ep in enumerate(endpoints) if ep.name == completion.endpoint_name]
    return next((i for i in named if endpoints[i].model == completion.model), named[0] if named else None)


class RecheckLoaders:
    """For `make_loader`: check the same text again with another preset or another server.

    With `endpoint`, only that server is asked: whoever chose a model must not silently get
    the answer of another one.
    """

    def __init__(
        self, text: str, cfg: ProofreadConfig, load: Callable[[str, ProofreadConfig], Loader] | None = None
    ) -> None:
        self._text = text
        self._cfg = cfg
        self._load = load

    @property
    def endpoints(self) -> tuple[EndpointConfig, ...]:
        return tuple(self._cfg.endpoints)

    def _config(self, endpoint: EndpointConfig | None) -> ProofreadConfig:
        return self._cfg if endpoint is None else replace(self._cfg, endpoints=[endpoint])

    def __call__(self, preset: str | None, endpoint: EndpointConfig | None = None) -> Loader:
        """No preset: the text was only split into paragraphs so far, and that is done again."""
        cfg = self._config(endpoint)
        if preset is None:
            return format_loader(self._text, cfg)
        return (self._load or check_loader)(self._text, cfg.with_preset(preset))

    def add_format(self, checked: Checked, endpoint: EndpointConfig) -> Loader:
        return add_format_loader(checked, self._config(endpoint))


preset_loaders = RecheckLoaders


def run_gtk_popup(
    original: str,
    load: Loader,
    *,
    notice: str = "",
    copies: bool = False,
    task: LoadTask | None = None,
    make_loader: Callable[[str], Loader] | None = None,
    current_preset: str | None = None,
    add_format: Callable[[Checked], Loader] | None = None,
    ui_language: str = "auto",
) -> PopupResult:
    """Open the popup at once, load in the background, and return what the user accepted.

    `task` is `load` if it is running already. With `make_loader`, the user can switch to
    another preset, or with several servers to another model if it is a RecheckLoaders, and
    with `add_format` split the text into paragraphs. The result has no text if the user
    cancelled, if there was nothing to change, or after an error that the popup already
    showed. Raises if the window can't be opened at all.
    """
    task = task or LoadTask(load).start()
    try:
        set_language(ui_language)
        try:
            from .popup_gtk import run
        except (ImportError, ValueError) as exc:  # ValueError: the GTK 4 typelib is missing
            raise RuntimeError(f"GTK 4 oder PyGObject fehlt: {exc}") from exc
        return run(
            original,
            load,
            task,
            notice=notice,
            copies=copies,
            make_loader=make_loader,
            current_preset=current_preset,
            add_format=add_format,
        )
    finally:
        task.cancel()
