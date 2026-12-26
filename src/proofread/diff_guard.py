"""Token-level diff engine and consistency guard for copy-editing."""

from __future__ import annotations

from dataclasses import dataclass
import difflib
import re
from typing import Iterable, Sequence

# Characters treated as punctuation/typographic marks.
PUNCT_CHARS = set(".,?!:;„“”\"'‚‘’()[]{}–—-…/\\")

# Protected spans: URLs, emails, inline/fenced code, Unix paths, CLI flags,
# technical identifiers (snake_case, camelCase, dotted/hex/version tokens).
_PROTECTED_PATTERNS = (
    re.compile(r"```[\s\S]*?```"),
    re.compile(r"`[^`\n]+`"),
    re.compile(r"https?://[^\s<>()]+"),
    re.compile(r"\bwww\.[^\s<>()]+"),
    re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"),
    re.compile(r"(?<![\w.])(?:~/|/|\./|\.\./)[\w./~-]+"),
    re.compile(r"(?<!\w)--?[A-Za-z][A-Za-z0-9_-]*"),
    re.compile(r"\b[A-Za-z0-9]+_[A-Za-z0-9_]+\b"),
    re.compile(r"\b[a-z]+[A-Z][A-Za-z0-9]*\b"),
    re.compile(r"\b0x[0-9a-fA-F]+\b"),
    re.compile(r"\bv?\d+\.\d+(?:\.\d+)*(?:-[A-Za-z0-9.-]+)?\b"),
)

# "dont" -> "don't". An apostrophe before "s" only counts after these words, because
# elsewhere it may be wrong ("Omas" -> "Oma's") and is left to the user.
_CONTRACTION_ENDINGS = {"t", "re", "ve", "ll", "d", "m"}
_BEFORE_APOSTROPHE_S = {"it", "that", "what", "there", "here", "who", "let", "he", "she", "how", "where", "when"}

_VOWELS = frozenset("aeiouyäöü")
_GERMAN_SPECIAL = frozenset("äöüß")
_DIACRITIC_ASCII = str.maketrans("äöüß", "aous")

# Common 3-letter DE/EN words and colloquialisms where adding one letter often
# changes meaning or formality (e.g. "hab -> habe", "ein -> eine", "hat -> halt",
# "wir -> wird", "the -> they", "you -> your"). Doubled-letter fixes like
# "das -> dass", "den -> denn", "wen -> wenn" are handled separately.
_PROTECTED_SHORT_WORDS = frozenset({
    "hab", "geh", "seh", "sag", "hol", "leg", "ruf", "bau", "las", "nix",
    "ein", "der", "die", "das", "den", "dem", "des", "und", "mit", "von",
    "auf", "aus", "bei", "für", "vor", "hat", "ist", "war", "bin", "bis",
    "wir", "ihr", "mir", "dir", "sie", "was", "wer", "wie", "wem", "wen",
    "nur", "mal", "nie", "oft", "nun", "hin", "her", "weg", "als", "zum",
    "zur", "ins", "ans", "neu", "alt", "gut", "rot", "los", "eng", "nah",
    "the", "and", "for", "not", "you", "are", "but", "all", "any", "can",
    "had", "has", "her", "his", "him", "how", "its", "let", "may", "new",
    "now", "old", "one", "our", "out", "own", "put", "run", "say", "see",
    "set", "she", "too", "two", "use", "was", "way", "who", "why", "yes",
    "yet",
})

_TOKEN_RE = re.compile(r"\r?\n|[ \t]+|[^\W_]+|_|[^\s\w]", re.UNICODE)


@dataclass(frozen=True)
class Token:
    kind: str  # "WORD", "SPACE", "NEWLINE", "PUNCT"
    text: str
    start: int
    end: int


@dataclass
class Hunk:
    """Single reviewable edit against the original text."""

    id: int
    orig_start: int
    orig_end: int
    orig_text: str
    new_text: str
    kind: str  # "case", "punctuation", "typo", "rewrite"
    enabled: bool
    reason: str = ""
    context_before: str = ""
    context_after: str = ""

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "orig_start": self.orig_start,
            "orig_end": self.orig_end,
            "orig_text": self.orig_text,
            "new_text": self.new_text,
            "kind": self.kind,
            "enabled": self.enabled,
            "reason": self.reason,
            "context_before": self.context_before,
            "context_after": self.context_after,
        }


@dataclass(frozen=True)
class ProofreadPlan:
    original: str
    model_output: str
    hunks: list[Hunk]
    suspicious: bool = False
    warning: str = ""

    @property
    def has_changes(self) -> bool:
        return bool(self.hunks)

    @property
    def has_enabled_changes(self) -> bool:
        return any(h.enabled for h in self.hunks)

    def apply(self) -> str:
        return apply_hunks(self.original, self.hunks)

    def to_dict(self) -> dict:
        return {
            "original": self.original,
            "model_output": self.model_output,
            "result": self.apply(),
            "suspicious": self.suspicious,
            "warning": self.warning,
            "hunks": [h.to_dict() for h in self.hunks],
        }


def tokenize(text: str) -> list[Token]:
    """Losslessly tokenize text into WORD, SPACE, NEWLINE, and PUNCT tokens."""
    tokens: list[Token] = []
    for match in _TOKEN_RE.finditer(text):
        val = match.group(0)
        start, end = match.span()
        if val in ("\n", "\r\n"):
            kind = "NEWLINE"
        elif val[0] in (" ", "\t"):
            kind = "SPACE"
        elif val[0].isalnum():
            kind = "WORD"
        else:
            kind = "PUNCT"
        tokens.append(Token(kind=kind, text=val, start=start, end=end))
    return tokens


def find_protected_spans(text: str) -> list[tuple[int, int, str]]:
    """Return sorted (start, end, tag) spans that must not be auto-edited."""
    spans: list[tuple[int, int, str]] = []
    for idx, pattern in enumerate(_PROTECTED_PATTERNS):
        tag = "url" if idx in (2, 3) else "protected"
        for m in pattern.finditer(text):
            spans.append((m.start(), m.end(), tag))
    spans.sort()
    return spans


def _overlaps_protected(
    start: int,
    end: int,
    new_text: str,
    spans: Sequence[tuple[int, int, str]],
) -> bool:
    for s_start, s_end, tag in spans:
        if start == end:
            # Insertion strictly inside a protected span is always protected.
            if s_start < start < s_end:
                return True
            # Do not glue punctuation onto URLs (breaks clickable links).
            if tag == "url" and start == s_end and new_text and not new_text[0].isspace():
                return True
        else:
            if start < s_end and end > s_start:
                return True
    return False


def fold_german(word: str) -> str:
    """Fold German umlauts and eszett to ASCII digraphs for typo matching."""
    w = word.casefold()
    w = w.replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
    return w


def damerau_levenshtein(a: str, b: str) -> int:
    """Optimal string alignment (Damerau-Levenshtein) distance."""
    la, lb = len(a), len(b)
    if a == b:
        return 0
    if la == 0:
        return lb
    if lb == 0:
        return la
    prev2 = [0] * (lb + 1)
    prev = list(range(lb + 1))
    curr = [0] * (lb + 1)
    for i in range(1, la + 1):
        curr[0] = i
        ai = a[i - 1]
        for j in range(1, lb + 1):
            cost = 0 if ai == b[j - 1] else 1
            best = min(
                prev[j] + 1,      # deletion
                curr[j - 1] + 1,  # insertion
                prev[j - 1] + cost,  # substitution
            )
            if i > 1 and j > 1 and ai == b[j - 2] and a[i - 2] == b[j - 1]:
                best = min(best, prev2[j - 2] + 1)  # transposition
            curr[j] = best
        prev2, prev, curr = prev, curr, prev2
    return prev[lb]


def _is_adjacent_transposition(a: str, b: str) -> bool:
    if len(a) != len(b):
        return False
    diffs = [i for i in range(len(a)) if a[i] != b[i]]
    return (
        len(diffs) == 2
        and diffs[1] == diffs[0] + 1
        and a[diffs[0]] == b[diffs[1]]
        and a[diffs[1]] == b[diffs[0]]
    )


def _is_pure_punct_or_space(text: str) -> bool:
    if not text:
        return True
    return all(ch in PUNCT_CHARS or ch.isspace() for ch in text)


def _is_case_only(orig: str, new: str) -> bool:
    return orig != new and orig.lower() == new.lower()


def _is_umlaut_or_eszett_fix(orig: str, new: str) -> bool:
    ol, nl = orig.lower(), new.lower()
    if ol == nl:
        return False
    if fold_german(ol) != fold_german(nl):
        return False
    # Allow normalizing ASCII digraphs (ae/oe/ue/ss) into proper German ä/ö/ü/ß,
    # but do not silently downgrade existing ä/ö/ü/ß back to ASCII.
    orig_german = sum(1 for c in ol if c in _GERMAN_SPECIAL)
    new_german = sum(1 for c in nl if c in _GERMAN_SPECIAL)
    return new_german >= orig_german


def _is_diacritic_upgrade(orig: str, new: str) -> bool:
    """Allow upgrading bare a/o/u/s to ä/ö/ü/ß (e.g. 'fur' -> 'für', 'grose' -> 'Größe')."""
    ol, nl = orig.lower(), new.lower()
    if len(ol) != len(nl) or len(ol) < 3 or ol == nl:
        return False
    if ol.translate(_DIACRITIC_ASCII) != nl.translate(_DIACRITIC_ASCII):
        return False
    return all(a == b or (a in "aous" and b in _GERMAN_SPECIAL) for a, b in zip(ol, nl))


def _is_doubled_letter_fix(a: str, b: str) -> bool:
    """True when one word is the other with a single adjacent duplicate added/removed."""
    if abs(len(a) - len(b)) != 1:
        return False
    short, long = (a, b) if len(a) < len(b) else (b, a)
    for idx in range(1, len(long)):
        if long[idx] == long[idx - 1] and long[:idx] + long[idx + 1 :] == short:
            return True
    return False


def _is_missing_inner_vowel(orig_word: str, new_word: str) -> bool:
    """Allow obvious 2->3 missing-vowel typos (e.g. 'fr' -> 'für', 'fr' -> 'for')."""
    if not orig_word.islower():
        return False
    ol, nl = orig_word, new_word.lower()
    return (
        len(ol) == 2
        and len(nl) == 3
        and ol[0] not in _VOWELS
        and ol[1] not in _VOWELS
        and nl[0] == ol[0]
        and nl[2] == ol[1]
        and nl[1] in _VOWELS
    )


def _is_allowed_typo(orig_word: str, new_word: str) -> tuple[bool, str]:
    """Return (is_typo, reason) for a single-word replacement."""
    ol, nl = orig_word.lower(), new_word.lower()
    if ol == nl:
        return False, ""
    fol, fnl = fold_german(ol), fold_german(nl)
    if fol == fnl:
        if _is_umlaut_or_eszett_fix(orig_word, new_word):
            return True, "umlaut/eszett"
        return False, "umlaut-downgrade"
    # Guard against digit changes (e.g., usb3 -> usb4, 2080 -> 3080).
    if any(c.isdigit() for c in ol) or any(c.isdigit() for c in nl):
        return False, "contains-digits"
    if _is_diacritic_upgrade(orig_word, new_word):
        return True, "umlaut/eszett"
    if _is_missing_inner_vowel(orig_word, new_word):
        return True, "edit-distance-1"
    max_len = max(len(ol), len(nl))
    min_len = min(len(ol), len(nl))
    if min_len <= 2:
        return False, "short-word"
    no_umlaut_downgrade = sum(1 for c in nl if c in _GERMAN_SPECIAL) >= sum(1 for c in ol if c in _GERMAN_SPECIAL)
    if min_len == 3 and max_len == 3:
        if _is_adjacent_transposition(ol, nl):
            return True, "transposition"
        return False, "short-word-sub"
    dist = damerau_levenshtein(ol, nl)
    if min_len == 3 and max_len == 4:
        # Umlaut/ß + transposition (e.g. "fure" -> "für").
        if no_umlaut_downgrade and _is_adjacent_transposition(fol, fnl):
            return True, "transposition"
        if dist == 1:
            if orig_word.isupper():
                return False, "short-word"
            if _is_doubled_letter_fix(ol, nl):
                return True, "edit-distance-1"
            if len(ol) == 3 and len(nl) == 4 and ol not in _PROTECTED_SHORT_WORDS and nl != ol + "e":
                return True, "edit-distance-1"
        return False, f"edit-distance-{dist}"
    eff_dist = min(dist, damerau_levenshtein(fol, fnl)) if no_umlaut_downgrade else dist
    eff_max = max(len(fol), len(fnl)) if eff_dist < dist else max_len
    if max_len <= 5:
        if eff_dist == 1 and min_len >= 4:
            return True, "edit-distance-1"
        return False, f"edit-distance-{dist}"
    # Words of length >= 6: allow edit distance <= 2 if <= 35% of word length.
    if eff_dist <= 2 and (eff_dist / eff_max) <= 0.35:
        return True, f"edit-distance-{eff_dist}"
    return False, f"edit-distance-{dist}"


def _is_contraction_fix(new_words: Sequence[str], new_text: str) -> bool:
    first, second = (w.lower() for w in new_words)
    return new_text.lower() in (f"{first}'{second}", f"{first}’{second}") and (
        second in _CONTRACTION_ENDINGS or (second == "s" and first in _BEFORE_APOSTROPHE_S)
    )


def classify_edit(
    orig_text: str,
    new_text: str,
    orig_start: int,
    orig_end: int,
    protected_spans: Sequence[tuple[int, int, str]],
) -> tuple[str, bool, str]:
    """Classify a single atomic edit into (kind, default_enabled, reason)."""
    if _overlaps_protected(orig_start, orig_end, new_text, protected_spans):
        return "rewrite", False, "protected"

    if _is_case_only(orig_text, new_text):
        return "case", True, "capitalization"

    # Pure punctuation / whitespace adjustments (comma, period, hyphen, quotes).
    if _is_pure_punct_or_space(orig_text) and _is_pure_punct_or_space(new_text):
        # Do not auto-delete newlines or insert/remove blank lines.
        if orig_text.count("\n") != new_text.count("\n"):
            return "rewrite", False, "newline-change"
        # Allow adding/updating punctuation (and space <-> hyphen, spacing after punct).
        if any(ch in PUNCT_CHARS for ch in orig_text) or any(ch in PUNCT_CHARS for ch in new_text):
            return "punctuation", True, "punctuation"
        # Pure space count fix (e.g., double space -> single space).
        if orig_text.strip() == "" and new_text.strip() == "":
            return "punctuation", True, "whitespace"

    # Single word -> single word.
    orig_toks = tokenize(orig_text)
    new_toks = tokenize(new_text)
    if (
        len(orig_toks) == 1
        and len(new_toks) == 1
        and orig_toks[0].kind == "WORD"
        and new_toks[0].kind == "WORD"
    ):
        is_typo, reason = _is_allowed_typo(orig_toks[0].text, new_toks[0].text)
        if is_typo:
            return "typo", True, reason
        return "rewrite", False, reason or "word-replacement"

    # German compound join/split preserving exact letters (e.g. "druck platte" -> "Druckplatte").
    orig_words = [t.text for t in orig_toks if t.kind == "WORD"]
    new_words = [t.text for t in new_toks if t.kind == "WORD"]
    if orig_words and new_words:
        orig_joined = fold_german("".join(orig_words))
        new_joined = fold_german("".join(new_words))
        if orig_joined == new_joined and _is_pure_punct_or_space(
            "".join(t.text for t in orig_toks if t.kind != "WORD")
        ) and _is_pure_punct_or_space(
            "".join(t.text for t in new_toks if t.kind != "WORD")
        ):
            if len(orig_words) == 2 and len(new_words) == 1:
                return "typo", True, "compound-join"
            if len(orig_words) == 1 and len(new_words) == 2 and "-" in new_text:
                return "punctuation", True, "hyphenation"
            if len(orig_words) == 1 and len(new_words) == 2 and _is_contraction_fix(new_words, new_text):
                return "punctuation", True, "apostrophe"

    return "rewrite", False, "rewrite"


def _join_tokens(tokens: Sequence[Token]) -> str:
    return "".join(t.text for t in tokens)


def _token_span(tokens: Sequence[Token], idx1: int, idx2: int, orig_len: int) -> tuple[int, int]:
    if idx1 < idx2:
        return tokens[idx1].start, tokens[idx2 - 1].end
    if idx1 < len(tokens):
        pos = tokens[idx1].start
        return pos, pos
    return orig_len, orig_len


def _split_replace_block(
    orig_slice: Sequence[Token],
    corr_slice: Sequence[Token],
    orig_start: int,
    orig_end: int,
) -> list[tuple[int, int, str, str]]:
    """Decompose a SequenceMatcher replace block into fine-grained atomic edits.

    Separates trailing/leading punctuation and pairs words using German-folded
    keys so typos next to punctuation or rewrites stay independent hunks.
    """
    edits: list[tuple[int, int, str, str]] = []
    o = list(orig_slice)
    c = list(corr_slice)

    # 1. Peel leading pure-punctuation insertions/deletions/replacements.
    after_popped_pos = orig_start
    while o and c and o[0].kind == "PUNCT" and c[0].kind == "PUNCT":
        if o[0].text != c[0].text:
            edits.append((o[0].start, o[0].end, o[0].text, c[0].text))
        after_popped_pos = o[0].end
        o.pop(0)
        c.pop(0)
    if not o and c:
        edits.append((after_popped_pos, after_popped_pos, "", _join_tokens(c)))
        return edits
    if o and not c:
        edits.append((o[0].start, o[-1].end, _join_tokens(o), ""))
        return edits

    # 2. Peel trailing pure-punctuation tokens attached to a replaced word.
    tail_edits: list[tuple[int, int, str, str]] = []
    while c and c[-1].kind == "PUNCT" and (not o or o[-1].kind != "PUNCT"):
        punct = c.pop()
        pos = o[-1].end if o else orig_end
        tail_edits.insert(0, (pos, pos, "", punct.text))
    while o and o[-1].kind == "PUNCT" and (not c or c[-1].kind != "PUNCT"):
        punct = o.pop()
        tail_edits.insert(0, (punct.start, punct.end, punct.text, ""))

    # 3. Peel leading punctuation insertion before a replaced word (e.g. quotes).
    while c and c[0].kind == "PUNCT" and (not o or o[0].kind != "PUNCT"):
        punct = c.pop(0)
        pos = o[0].start if o else orig_start
        edits.append((pos, pos, "", punct.text))

    if not o and not c:
        return edits + tail_edits

    # 4. If both sides have multiple tokens, sub-align using German-folded keys
    #    and space/punct structure so typos and adjacent rewrites split cleanly.
    if len(o) > 1 or len(c) > 1:
        o_keys = [(t.kind, fold_german(t.text) if t.kind == "WORD" else t.text) for t in o]
        c_keys = [(t.kind, fold_german(t.text) if t.kind == "WORD" else t.text) for t in c]
        sub = difflib.SequenceMatcher(None, o_keys, c_keys, autojunk=False)
        opcodes = sub.get_opcodes()
        # Only use sub-alignment if it actually finds an anchor.
        if any(tag == "equal" for tag, *_ in opcodes):
            for tag, i1, i2, j1, j2 in opcodes:
                if tag == "equal":
                    for oi, ci in zip(o[i1:i2], c[j1:j2]):
                        if oi.text != ci.text:
                            edits.append((oi.start, oi.end, oi.text, ci.text))
                else:
                    s_start = o[i1].start if i1 < i2 else (o[i1].start if i1 < len(o) else (o[-1].end if o else orig_end))
                    s_end = o[i2 - 1].end if i1 < i2 else s_start
                    edits.append((s_start, s_end, _join_tokens(o[i1:i2]), _join_tokens(c[j1:j2])))
            return edits + tail_edits

        # Check same-length 1-to-1 alternating WORD/SPACE sequences (e.g. "laeuft gut" -> "läuft super").
        if len(o) == len(c) and all(a.kind == b.kind for a, b in zip(o, c)):
            for oi, ci in zip(o, c):
                if oi.text != ci.text:
                    edits.append((oi.start, oi.end, oi.text, ci.text))
            return edits + tail_edits

    # 5. Fallback: single atomic replacement for the remaining slice.
    rem_start = o[0].start if o else orig_start
    rem_end = o[-1].end if o else orig_start
    rem_orig = _join_tokens(o)
    rem_corr = _join_tokens(c)
    if rem_orig != rem_corr:
        edits.append((rem_start, rem_end, rem_orig, rem_corr))
    return edits + tail_edits


def _context_snippet(text: str, start: int, end: int, radius: int = 18) -> tuple[str, str]:
    before = text[max(0, start - radius) : start].replace("\n", "↵")
    after = text[end : min(len(text), end + radius)].replace("\n", "↵")
    if start > radius:
        before = "…" + before
    if end + radius < len(text):
        after = after + "…"
    return before, after


def sanitize_model_output(original: str, raw_output: str) -> str:
    """Strip harmless model wrapper artifacts without altering real text."""
    text = raw_output.replace("\r\n", "\n")
    # Strip surrounding triple-backtick fences only if original had no fences.
    stripped = text.strip()
    if "```" not in original and stripped.startswith("```") and stripped.endswith("```"):
        lines = stripped.splitlines()
        if len(lines) >= 2:
            text = "\n".join(lines[1:-1])

    # Preserve leading/trailing whitespace of the original text.
    lead_match = re.match(r"^[ \t\n]*", original)
    trail_match = re.search(r"[ \t\n]*$", original)
    orig_lead = lead_match.group(0) if lead_match else ""
    orig_trail = trail_match.group(0) if trail_match else ""
    core = text.strip(" \t\n")
    if not core:
        return text
    return f"{orig_lead}{core}{orig_trail}"


def build_plan(original: str, raw_model_output: str) -> ProofreadPlan:
    """Diff model output against original and classify every hunk safely."""
    norm_orig = original.replace("\r\n", "\n")
    cleaned = sanitize_model_output(norm_orig, raw_model_output)

    if not norm_orig.strip():
        return ProofreadPlan(original=norm_orig, model_output=cleaned, hunks=[])

    if not cleaned.strip():
        return ProofreadPlan(
            original=norm_orig,
            model_output=cleaned,
            hunks=[],
            suspicious=True,
            warning="Leere Antwort vom Modell erhalten.",
        )

    orig_tokens = tokenize(norm_orig)
    corr_tokens = tokenize(cleaned)
    protected_spans = find_protected_spans(norm_orig)

    # Align case-insensitively on WORD tokens so capitalization fixes act as anchors!
    orig_keys = [(t.kind, t.text.casefold() if t.kind == "WORD" else t.text) for t in orig_tokens]
    corr_keys = [(t.kind, t.text.casefold() if t.kind == "WORD" else t.text) for t in corr_tokens]

    matcher = difflib.SequenceMatcher(None, orig_keys, corr_keys, autojunk=False)
    raw_edits: list[tuple[int, int, str, str]] = []

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for oi, ci in zip(orig_tokens[i1:i2], corr_tokens[j1:j2]):
                if oi.text != ci.text:
                    raw_edits.append((oi.start, oi.end, oi.text, ci.text))
        elif tag == "insert":
            pos, _ = _token_span(orig_tokens, i1, i1, len(norm_orig))
            raw_edits.append((pos, pos, "", _join_tokens(corr_tokens[j1:j2])))
        elif tag == "delete":
            s_start, s_end = _token_span(orig_tokens, i1, i2, len(norm_orig))
            raw_edits.append((s_start, s_end, _join_tokens(orig_tokens[i1:i2]), ""))
        elif tag == "replace":
            s_start, s_end = _token_span(orig_tokens, i1, i2, len(norm_orig))
            raw_edits.extend(
                _split_replace_block(orig_tokens[i1:i2], corr_tokens[j1:j2], s_start, s_end)
            )

    # Sort and build Hunk objects.
    raw_edits.sort(key=lambda e: (e[0], e[1]))
    hunks: list[Hunk] = []
    for idx, (s_start, s_end, o_txt, n_txt) in enumerate(raw_edits):
        if o_txt == n_txt:
            continue
        kind, enabled, reason = classify_edit(o_txt, n_txt, s_start, s_end, protected_spans)
        ctx_before, ctx_after = _context_snippet(norm_orig, s_start, s_end)
        hunks.append(
            Hunk(
                id=len(hunks),
                orig_start=s_start,
                orig_end=s_end,
                orig_text=o_txt,
                new_text=n_txt,
                kind=kind,
                enabled=enabled,
                reason=reason,
                context_before=ctx_before,
                context_after=ctx_after,
            )
        )

    # Sanity guard: flag severe length drift or excessive rewrites.
    suspicious = False
    warning = ""
    orig_word_count = sum(1 for t in orig_tokens if t.kind == "WORD")
    if len(norm_orig.strip()) >= 20:
        ratio = len(cleaned.strip()) / max(1, len(norm_orig.strip()))
        if ratio < 0.55 or ratio > 1.75:
            suspicious = True
            warning = (
                f"Modellantwort weicht stark in der Länge ab (Faktor {ratio:.2f}) — "
                "alle Änderungen standardmäßig deaktiviert."
            )
            for h in hunks:
                h.enabled = False
    if not suspicious and orig_word_count >= 5:
        rewrite_words = sum(
            max(1, sum(1 for t in tokenize(h.orig_text) if t.kind == "WORD"))
            for h in hunks
            if h.kind == "rewrite" and h.reason != "protected"
        )
        if rewrite_words / orig_word_count > 0.45:
            suspicious = True
            warning = (
                "Modell hat große Teile umformuliert — Umformulierungen bleiben blockiert."
            )

    return ProofreadPlan(
        original=norm_orig,
        model_output=cleaned,
        hunks=hunks,
        suspicious=suspicious,
        warning=warning,
    )


def apply_hunks(original: str, hunks: Iterable[Hunk]) -> str:
    """Reconstruct text by applying only enabled hunks to original."""
    enabled = sorted(
        (h for h in hunks if h.enabled),
        key=lambda h: (h.orig_start, h.orig_end, h.id),
    )
    parts: list[str] = []
    cursor = 0
    for h in enabled:
        if h.orig_start < cursor:
            # Defensive guard against overlapping spans.
            continue
        parts.append(original[cursor : h.orig_start])
        parts.append(h.new_text)
        cursor = h.orig_end
    parts.append(original[cursor:])
    return "".join(parts)
