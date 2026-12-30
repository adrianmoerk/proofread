"""Applies corrections inside the text of an HTML clipboard, so that its formatting survives.

The model never sees HTML. It checks the plain text, and its changes are made here: only in
the text between the tags, never in a tag. Whenever it isn't certain where a change belongs,
the answer is None, and the caller pastes plain text as it would without this module.

The plain text and the HTML come from the same app but differ in their whitespace, so every
visible character of one is paired with one of the other. Whitespace is paired where both
sides have the same amount of it. The result is read once more and has to say exactly what
the corrected plain text says.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import difflib
import html
from html.parser import HTMLParser
import re
from typing import Iterable, Sequence

from .diff_guard import Hunk, apply_hunks, tokenize

# Pasted pictures are part of the HTML. Beyond this, parsing takes noticeably long.
MAX_HTML_CHARS = 2_000_000

# A larger block was rewritten. It stays one change, instead of a second or more of comparing.
_MAX_COMPARISONS = 40_000

_HIDDEN_TAGS = frozenset(("head", "noscript", "script", "style", "template", "title"))
# These separate words, although there is no whitespace in the source.
_BREAKING_TAGS = frozenset(
    "address article aside blockquote body br caption center dd details div dl dt fieldset figcaption figure "
    "footer form h1 h2 h3 h4 h5 h6 header hr html legend li main nav ol p pre section summary table tbody td "
    "tfoot th thead tr ul".split()
)
_INLINE_TAGS = frozenset(
    "a abbr b big cite code del dfn em font i ins kbd mark q s samp small span strike strong sub sup tt u var".split()
)
# What some apps write in front of a list item in plain text. The HTML only has the <li>.
_LIST_MARKER_RE = re.compile(r"(?:[*•◦▪‣·○■-]|\d{1,4}[.)])(?=\s)")
_LIST_STYLE_RE = re.compile(r"(?:^|;)\s*list-style(?:-type)?\s*:([^;]*)", re.IGNORECASE)


@dataclass(frozen=True)
class _Char:
    """A character of the text, and the part of the source that stands for it."""

    text: str
    start: int
    end: int
    node: int  # the same number: no tag or comment in between
    depth: int  # how many formatting tags are around it


@dataclass
class _Gap:
    """The whitespace between two visible characters."""

    spaces: list[_Char]
    breaks: bool = False  # a new line, list item or table cell begins
    list_item: bool = False
    marker: str = ""  # what stands in front of the list item: "-" or "1."


@dataclass
class _List:
    """A <ul> or <ol> that is still open."""

    number: int | None  # of the next item, None for a list without numbers
    bare: bool  # shown without markers


class _Unclear(Exception):
    """There is no certain answer."""


def _number(value: str | None, default: int) -> int:
    return int(value) if value and re.fullmatch(r"-?[0-9]{1,6}", value.strip()) else default


def _is_bare(attrs: dict[str, str | None], default: bool) -> bool:
    """Whether the style hides the list markers."""
    styles = _LIST_STYLE_RE.findall(attrs.get("style") or "")
    return "none" in styles[-1].lower().split() if styles else default


class _TextParser(HTMLParser):
    """Collects the visible characters, with a gap before each and one after the last."""

    def __init__(self, source: str) -> None:
        super().__init__(convert_charrefs=False)
        self._source = source
        self._lines = [0, *(match.end() for match in re.finditer("\n", source))]
        self._node = 0
        self._depth = 0
        self._hidden: list[str] = []
        self._ended = False
        self._lists: list[_List] = []
        self.chars: list[_Char] = []
        self.gaps = [_Gap([])]
        self.feed(source)
        self.close()

    def _add(self, raw: str, decoded: str, *, reference: bool = False) -> None:
        if self._hidden or self._ended:
            return
        line, column = self.getpos()
        start = self._lines[line - 1] + column
        if not self._source.startswith(raw, start):
            raise _Unclear
        for offset, text in enumerate(decoded):
            span = (start, start + len(raw)) if reference else (start + offset, start + offset + 1)
            char = _Char(text, *span, self._node, self._depth)
            if text.isspace():
                self.gaps[-1].spaces.append(char)
            else:
                self.chars.append(char)
                self.gaps.append(_Gap([]))

    def handle_data(self, data: str) -> None:
        self._add(data, data)

    def _add_reference(self, raw: str) -> None:
        line, column = self.getpos()
        end = self._lines[line - 1] + column + len(raw)
        raw += ";" if self._source.startswith(";", end) else ""
        self._add(raw, html.unescape(raw), reference=True)

    def handle_entityref(self, name: str) -> None:
        self._add_reference(f"&{name}")

    def handle_charref(self, name: str) -> None:
        self._add_reference(f"&#{name}")

    def _tag(self, tag: str) -> None:
        self._node += 1
        if tag in _BREAKING_TAGS and not self._hidden and not self._ended:
            self.gaps[-1].breaks = True

    def _start_item(self, attrs: dict[str, str | None]) -> None:
        gap = self.gaps[-1]
        gap.list_item, gap.marker = True, ""
        if not self._lists:
            # Only items were copied, not the list around them. The first may be the rest of
            # an item, or gets pasted into one that still has its marker.
            gap.marker = "-" if self.chars else ""
            return
        current = self._lists[-1]
        if current.number is not None:
            current.number = _number(attrs.get("value"), current.number) + 1
        if not _is_bare(attrs, current.bare):
            gap.marker = "-" if current.number is None else f"{current.number - 1}."

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._tag(tag)
        if tag in _HIDDEN_TAGS:
            self._hidden.append(tag)
        elif tag in _INLINE_TAGS:
            self._depth += 1
        elif tag in ("ul", "ol") and not self._hidden:
            values = dict(attrs)
            number = _number(values.get("start"), 1) if tag == "ol" else None
            self._lists.append(_List(number, _is_bare(values, False)))
        elif tag == "li" and not self._hidden and not self._ended:
            self._start_item(dict(attrs))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        # HTML ignores the slash, except in the elements that never have an end.
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        self._tag(tag)
        if tag in self._hidden:
            del self._hidden[self._hidden.index(tag):]
        elif tag in _INLINE_TAGS:
            self._depth = max(0, self._depth - 1)
        elif tag in ("li", "ul", "ol") and not self._hidden:
            self.gaps[-1].marker = ""  # an empty item: what follows is none
            if tag != "li" and self._lists:
                self._lists.pop()

    def handle_comment(self, data: str) -> None:
        """Only what is between these two comments of Windows and Office gets pasted."""
        self._node += 1
        if data.strip() == "StartFragment":
            self.chars, self.gaps = [], [_Gap([])]
        elif data.strip() == "EndFragment":
            self._ended = True

    def handle_decl(self, decl: str) -> None:
        self._node += 1

    def handle_pi(self, data: str) -> None:
        self._node += 1

    def unknown_decl(self, data: str) -> None:  # such as Word's <![if !supportLists]>
        self._node += 1


def _collapsed(spaces: Sequence[_Char]) -> list[_Char]:
    """What a browser shows of it: one space for each run, but every non-breaking space."""
    shown: list[_Char] = []
    in_run = False
    for char in spaces:
        ordinary = char.text in " \t\n\r\f"
        if not (ordinary and in_run):
            shown.append(char)
        elif shown[-1].node == char.node and shown[-1].end == char.start:
            shown[-1] = replace(shown[-1], end=char.end)
        in_run = ordinary
    return shown


def _spells(parser: _TextParser, index: int, marker: str) -> bool:
    """Whether a list marker is a part of the text of the item, as in "<li>- a</li>"."""
    end = index + len(marker)
    return "".join(char.text for char in parser.chars[index:end]) == marker and bool(
        parser.gaps[end].spaces or parser.gaps[end].breaks
    )


def _pair(parser: _TextParser, plain: str) -> list[_Char | None]:
    """For each character of `plain` the one in the HTML. None: whitespace or a list marker
    without a counterpart. Raises _Unclear if the two don't say the same."""
    paired: list[_Char | None] = [None] * len(plain)

    def pair_gap(gap: _Gap, start: int, end: int, *, inside: bool) -> None:
        # Two words must not become one, or the other way around. Around the text, anything goes.
        if inside and bool(gap.spaces or gap.breaks) != (end > start):
            raise _Unclear
        if gap.breaks:
            return
        for spaces in (_collapsed(gap.spaces), gap.spaces):  # the latter: preformatted text
            if len(spaces) == end - start:
                paired[start:end] = spaces
                return

    def skip_space(position: int) -> int:
        while position < len(plain) and plain[position].isspace():
            position += 1
        return position

    position = 0
    for index, char in enumerate(parser.chars):
        gap, start = parser.gaps[index], position
        position = skip_space(position)
        if gap.list_item and (marker := _LIST_MARKER_RE.match(plain, position)):
            if not _spells(parser, index, marker[0]):
                position = skip_space(marker.end())
        if not plain.startswith(char.text, position):
            raise _Unclear
        pair_gap(gap, start, position, inside=index > 0)
        paired[position] = char
        position += 1
    if skip_space(position) != len(plain):
        raise _Unclear
    pair_gap(parser.gaps[-1], position, len(plain), inside=False)
    return paired


def _trimmed(old: str, new: str, start: int) -> tuple[int, int, str]:
    """(start, end, new text) of what really changes."""
    head = 0
    while head < min(len(old), len(new)) and old[head] == new[head]:
        head += 1
    tail = 0
    while tail < min(len(old), len(new)) - head and old[-1 - tail] == new[-1 - tail]:
        tail += 1
    return start + head, start + len(old) - tail, new[head : len(new) - tail]


def _insert_position(before: _Char | None, after: _Char | None, new: str) -> int:
    """Where to insert text between two characters that may be formatted differently."""
    if before is None or after is None:
        if before is None and after is None:
            raise _Unclear
        return before.end if before else after.start  # type: ignore[union-attr]
    if before.start == after.start:  # one entity that stands for two characters
        raise _Unclear
    if before.node == after.node:
        return before.end
    # The rest of a word looks like the word. Anything else, such as a comma after a link,
    # goes where there is less formatting.
    if before.text.isalnum() and new[0].isalnum():
        return before.end
    if after.text.isalnum() and new[-1].isalnum():
        return after.start
    return after.start if after.depth < before.depth else before.end


def _source_span(paired: Sequence[_Char | None], start: int, end: int, new: str) -> tuple[int, int]:
    before = paired[start - 1] if start else None
    after = paired[end] if end < len(paired) else None
    if start == end:
        position = _insert_position(before, after, new)
        return position, position
    covered = paired[start:end]
    first, last = covered[0], covered[-1]
    if first is None or last is None or any(char is None or char.node != first.node for char in covered):
        raise _Unclear  # a tag, line break or list marker is in between
    if (before and before.start == first.start) or (after and after.start == last.start):
        raise _Unclear  # half an entity
    return first.start, last.end


def _patch(source: str, plain: str, hunks: Iterable[Hunk]) -> str:
    paired = _pair(_TextParser(source), plain)
    parts: list[str] = []
    applied: list[Hunk] = []
    cursor = plain_cursor = 0
    for hunk in sorted((h for h in hunks if h.enabled), key=lambda h: (h.orig_start, h.orig_end, h.id)):
        if hunk.orig_start < plain_cursor:
            continue  # apply_hunks() skips it as well
        if plain[hunk.orig_start : hunk.orig_end] != hunk.orig_text:
            raise _Unclear
        plain_cursor = hunk.orig_end
        applied.append(hunk)
        start, end, new = _trimmed(hunk.orig_text, hunk.new_text, hunk.orig_start)
        if start == end and not new:
            continue
        if "\n" in new or "\r" in new:
            raise _Unclear  # a new line needs a tag, and which one is a matter of taste
        source_start, source_end = _source_span(paired, start, end, new)
        if source_start < cursor:
            raise _Unclear
        parts += [source[cursor:source_start], html.escape(new, quote=False)]
        cursor = source_end
    patched = "".join([*parts, source[cursor:]])
    _pair(_TextParser(patched), apply_hunks(plain, applied))
    return patched


def _is_usable(orig_html: str, orig_plain: str) -> bool:
    return bool(orig_plain.strip()) and len(orig_html) <= MAX_HTML_CHARS and not orig_html.startswith("Version:")


def with_list_markers(orig_html: str, plain: str) -> str:
    """`plain` with the list markers that only its HTML has, or unchanged if there are none.

    Firefox copies a list as "    a\\n    b". Pasted as plain text, only the indentation
    would be left of it.
    """
    if not _is_usable(orig_html, plain) or "<li" not in orig_html.lower():
        return plain
    try:
        parser = _TextParser(orig_html)
        paired = _pair(parser, plain)
    except (_Unclear, AssertionError, ValueError):
        return plain
    parts: list[str] = []
    cursor = end = 0  # what is copied, and the end of the last visible character
    visible = (i for i, char in enumerate(paired) if char is not None and not char.text.isspace())
    for position, gap in zip(visible, parser.gaps):
        has_marker = plain[end:position].strip() or _LIST_MARKER_RE.match(plain, position)
        if gap.marker and not has_marker:
            parts += [plain[cursor:position], gap.marker, " "]
            cursor = position
        end = position + 1
    return "".join([*parts, plain[cursor:]])


def patch_html_with_hunks(orig_html: str, orig_plain: str, hunks: Iterable[Hunk]) -> str | None:
    """`orig_html` with the enabled hunks applied to its text, or None if that isn't safe.

    The positions of the hunks refer to `orig_plain`. The raw CF_HTML format of Windows isn't
    accepted: its header contains byte offsets, which would be wrong afterwards.
    """
    if not _is_usable(orig_html, orig_plain):
        return None
    try:
        return _patch(orig_html, orig_plain, hunks)
    except (_Unclear, AssertionError, ValueError):  # the latter two: the parser gave up
        return None


def hunks_between(original: str, corrected: str) -> list[Hunk]:
    """The changes that lead from one text to the other, all of them enabled.

    The popup only returns the finished text, in which the user may have edited changes.
    """
    old, new = tokenize(original), tokenize(corrected)
    old_words, new_words = [t.text for t in old], [t.text for t in new]
    offsets = [*(t.start for t in old), len(original)]
    hunks: list[Hunk] = []

    def add(start: int, end: int, text: str) -> None:
        hunks.append(Hunk(len(hunks) + 1, start, end, original[start:end], text, "typo", True))

    def compare(i1: int, i2: int, j1: int, j2: int, *, fast: bool) -> None:
        # The fast way ignores frequent tokens, such as spaces, and finds too large blocks.
        matcher = difflib.SequenceMatcher(None, old_words[i1:i2], new_words[j1:j2], autojunk=fast)
        for tag, a1, a2, b1, b2 in matcher.get_opcodes():
            if tag == "equal":
                continue
            if fast and tag == "replace" and (a2 - a1) * (b2 - b1) <= _MAX_COMPARISONS:
                compare(i1 + a1, i1 + a2, j1 + b1, j1 + b2, fast=False)
                continue
            start, end = offsets[i1 + a1], offsets[i1 + a2]
            before, after = old[i1 + a1 : i1 + a2], new[j1 + b1 : j1 + b2]
            if len(before) + len(after) > 2 and all(
                [i for i, t in enumerate(side) if t.kind == "WORD"] == [0] for side in (before, after)
            ):
                # "hallo" became "Hallo,", or "hallo ," became "Hallo,": what follows the word
                # is a change of its own, and may be formatted differently.
                add(start, before[0].end, after[0].text)
                start, after = before[0].end, after[1:]
            add(start, end, "".join(t.text for t in after))

    compare(0, len(old), 0, len(new), fast=True)
    return hunks


def corrected_html(orig_html: str, original: str, corrected: str) -> str | None:
    """`orig_html` with its text changed from `original` to `corrected`, or None."""
    original, corrected = original.replace("\r\n", "\n"), corrected.replace("\r\n", "\n")
    return patch_html_with_hunks(orig_html, original, hunks_between(original, corrected))
