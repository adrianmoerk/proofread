"""Review popup without GTK: state machine, wording and preview. See popup_gtk.py."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from .client import Progress
from .diff_guard import Hunk, ProofreadPlan, apply_hunks
from .messages import hunk_explanation, hunk_label
from .review import Loader, LoadTask

APP_ID = "org.proofread.popup"  # window rules and find_popup() match it


@dataclass(frozen=True)
class PopupResult:
    """What the user decided. No text means: leave the text alone."""

    text: str | None
    # Whether the popup had the focus from the first moment to the last. Then closing it
    # gives the focus back to the window from before, also where nothing can check that.
    kept_focus: bool = False


@dataclass
class PopupState:
    """Headless state machine for Vim navigation, hunk toggling and undo."""

    plan: ProofreadPlan
    selected_index: int = 0
    meta_label: str = ""
    undo_stack: list[tuple[int, list[bool]]] = field(default_factory=list)

    @property
    def hunks(self) -> list[Hunk]:
        return self.plan.hunks

    def _snapshot(self) -> tuple[int, list[bool]]:
        return self.selected_index, [h.enabled for h in self.hunks]

    def _push_undo(self) -> None:
        self.undo_stack.append(self._snapshot())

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

    def toggle_index(self, idx: int) -> bool:
        if not self.hunks or not (0 <= idx < len(self.hunks)):
            return False
        self._push_undo()
        h = self.hunks[idx]
        h.enabled = not h.enabled
        return h.enabled

    def toggle_current(self) -> bool:
        return self.toggle_index(self.selected_index)

    def enable_all_safe(self) -> bool:
        """Enable all safe (non-rewrite, non-protected) hunks."""
        if not self.hunks:
            return False
        before = self._snapshot()
        changed = False
        for h in self.hunks:
            if h.kind != "rewrite" and h.reason != "protected" and not h.enabled:
                h.enabled = True
                changed = True
        if changed:
            self.undo_stack.append(before)
            return True
        return False

    @property
    def held_back(self) -> list[Hunk]:
        """Rewrites that are still off. Protected spans (URLs, paths, code) don't count."""
        return [h for h in self.hunks if h.kind == "rewrite" and h.reason != "protected" and not h.enabled]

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
        """Take back the last change of the selection."""
        if not self.undo_stack:
            return False
        self.selected_index, flags = self.undo_stack.pop()
        for h, flag in zip(self.hunks, flags):
            h.enabled = flag
        return True

    def current_text(self) -> str:
        return apply_hunks(self.plan.original, self.hunks)

    def counts(self) -> tuple[int, int, int]:
        """Return (enabled_count, total_count, blocked_rewrite_count)."""
        total = len(self.hunks)
        enabled = sum(1 for h in self.hunks if h.enabled)
        blocked = sum(1 for h in self.hunks if h.kind == "rewrite" and not h.enabled)
        return enabled, total, blocked


def _visible_token(text: str) -> str:
    """Render whitespace/newlines visibly so hunk labels are always readable."""
    if text == "\n":
        return "↵ Zeilenumbruch"
    if text == "\n\n":
        return "↵↵ Leerzeile"
    if text and text.strip() == "":
        if "\n" in text:
            return text.replace("\n", "↵").replace(" ", "␣").replace("\t", "⇥")
        return "␣" * len(text) + " Leerzeichen"
    return text.replace("\n", "↵").replace("\t", "⇥")


def hunk_parts(h: Hunk) -> tuple[str, str]:
    """What the hunk list shows as (before, after)."""
    if not h.orig_text:
        anchor = h.context_before.split()
        tail_word = anchor[-1] if anchor else "…"
        return tail_word, f"{tail_word}{_visible_token(h.new_text)}"
    if not h.new_text:
        return _visible_token(h.orig_text), "(entfernt)"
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
    state = "Wird übernommen." if h.enabled else "Wird nicht übernommen."
    return f"{state} {hunk_label(h)}: {hunk_explanation(h)}"


def format_count(enabled: int, total: int) -> str:
    if total == 1:
        return "1 Änderung ausgewählt" if enabled else "1 Änderung, nicht ausgewählt"
    if enabled == total:
        return f"Alle {total} Änderungen ausgewählt"
    return f"{enabled} von {total} Änderungen ausgewählt"


def format_held_back(hunks: list[Hunk]) -> tuple[str, str]:
    """(what is still off, button to turn it on), with the words of the badges in the list."""
    counts = Counter(hunk_label(h) for h in hunks)
    if list(counts) != ["Umformulierung"]:
        listed = ", ".join(f"{count}× {label}" for label, count in counts.items())
        return f"Noch aus: {listed}", "Alle einschalten"
    if len(hunks) == 1:
        return "1 Umformulierung ist noch aus", "Umformulierung einschalten"
    return f"{len(hunks)} Umformulierungen sind noch aus", "Umformulierungen einschalten"


def format_apply(enabled: int, *, copies: bool) -> str:
    if not enabled:
        return "Nichts ändern"
    if copies:
        return "Korrigierten Text kopieren"
    return "1 Änderung übernehmen" if enabled == 1 else f"{enabled} Änderungen übernehmen"


def format_progress(progress: Progress, elapsed: float) -> tuple[str, float | None]:
    """Status line and bar position (None: not known yet) while the model works."""
    label = "Das Sprachmodell startet …" if progress.phase == "starting" else "Dein Text wird geprüft …"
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
PREVIEW_MODE_LABELS = {"output": "Ergebnis", "diff": "Vergleich", "plain": "Nur Text"}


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


def run_gtk_popup(original: str, load: Loader, *, notice: str = "", copies: bool = False) -> PopupResult:
    """Open the popup at once, load in the background, and return what the user accepted.

    The result has no text if the user cancelled, if there was nothing to change, or after
    an error that the popup already showed. Raises if the window can't be opened at all.
    """
    task = LoadTask(load).start()
    try:
        try:
            from .popup_gtk import run
        except (ImportError, ValueError) as exc:  # ValueError: the GTK 4 typelib is missing
            raise RuntimeError(f"GTK 4 oder PyGObject fehlt: {exc}") from exc
        return run(original, load, task, notice=notice, copies=copies)
    finally:
        task.cancel()
