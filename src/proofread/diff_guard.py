"""Token-level diff engine and consistency guard for copy-editing."""

from __future__ import annotations

from dataclasses import dataclass
import difflib
import re
from typing import Callable, Hashable, Iterable, Iterator, Sequence
import unicodedata

from . import dictionary
from .dictionary import is_known_word

# Characters treated as punctuation/typographic marks.
PUNCT_CHARS = set(".,?!:;„“”\"'‚‘’()[]{}–—-…/\\")

# "gut.ich" is a missing space after a sentence, "foo.bar" is a name.
_NOT_AFTER_DOT = (
    "ich|du|er|sie|es|wir|ihr|man|der|die|das|den|dem|ein|eine|und|oder|aber|also|dann|danach|wenn|weil|"
    "dass|ob|wie|was|wer|wo|wann|warum|kannst|kann|bitte|danke|hallo|ja|nein|nicht|noch|mal|jetzt|heute|"
    "morgen|leider|vielleicht|the|we|you|they|he|she|this|that|there|and|but|or|so|then|if|when|what|"
    "how|why|please|thanks|can|could|now|not|no|yes|my|your|our"
)
_FILE_EXTENSIONS = (
    "md|txt|rst|log|json5?|jsonl|toml|ya?ml|ini|cfg|conf|env|lock|xml|csv|tsv|sql|db|sqlite|"
    "py|pyi|ipynb|jsx?|tsx?|mjs|cjs|html?|s?css|vue|svelte|rs|go|java|kt|swift|rb|php|lua|nix|cpp|hpp|cs|"
    "sh|bash|zsh|fish|ps1|bat|exe|msi|dll|so|deb|rpm|apk|iso|img|zip|tar|t?gz|xz|7z|jar|"
    "pdf|docx?|xlsx?|pptx?|odt|ods|epub|png|jpe?g|gif|webp|svg|ico|mp[34]|mkv|wav|flac|ogg|webm|gguf|service"
)

# Protected spans: URLs, emails, inline/fenced code, Unix paths, CLI flags, signed numbers,
# file names, technical identifiers (snake_case, camelCase, dotted/hex/version tokens).
_PROTECTED_PATTERNS = (
    ("protected", re.compile(r"```[\s\S]*?```")),
    ("protected", re.compile(r"`[^`\n]+`")),
    ("url", re.compile(r"https?://[^\s<>()]+")),
    ("url", re.compile(r"\bwww\.[^\s<>()]+")),
    ("protected", re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")),
    ("protected", re.compile(r"(?<![\w.])(?:~/|/|\./|\.\./)[\w./~-]+")),
    ("protected", re.compile(r"(?<!\w)--?[A-Za-z][A-Za-z0-9_-]*")),
    ("protected", re.compile(r"\b[A-Za-z0-9]+_[A-Za-z0-9_]+\b")),
    ("camel", re.compile(r"\b[a-z]+[A-Z][A-Za-z0-9]*\b")),
    ("protected", re.compile(r"\b0x[0-9a-fA-F]+\b")),
    ("protected", re.compile(r"\bv?\d+\.\d+(?:\.\d+)*(?:-[A-Za-z0-9.-]+)?\b")),
    # "-5", but not the full stop or comma after it.
    ("protected", re.compile(r"(?<!\w)[-+−–]\d+(?:[.,]\d+)*")),
    ("protected", re.compile(rf"(?<![\w.-])[\w-]+(?:\.[\w-]+)*\.(?:{_FILE_EXTENSIONS})\b", re.IGNORECASE)),
    ("protected", re.compile(r"(?<![\w.-])\w{2,}\.[ch]\b")),
    # Two letters or more on both sides, so "z.b." can still become "z. B.".
    ("protected", re.compile(rf"(?<![\w.])[A-Za-z_]\w+(?:\.(?!(?:{_NOT_AFTER_DOT})\b)[a-z_]\w+)+\b")),
)
# Full stops and quotes after a URL belong to the sentence.
_AFTER_URL = ".,;:!?\"'“”‘’"
# Names that start with a small letter on purpose.
_LOWERCASE_BRAND = re.compile(r"[a-z][A-Z]|macOS")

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

# Edits between these stay off: they change the grammar, and small models often get it wrong.
_INFLECTIONS = tuple(
    frozenset(group.split())
    for group in (
        "der die das den dem des",
        "ein eine einen einem einer eines",
        "kein keine keinen keinem keiner keines",
        "in im ins",
        "an am ans",
        "zu zum zur",
        "von vom",
        "bei beim",
    )
)

# One word that is always written as two. "sodass" is fine too, but so is the correction.
_WORD_SPLITS = frozenset({
    "gar nicht", "gar nichts", "gar kein", "gar keine", "gar keinen", "gar keinem", "gar keiner",
    "gar keines", "gar nie", "so dass", "zum beispiel", "vor allem", "wie viel", "wie viele", "auf einmal",
    "immer noch", "noch nicht", "darüber hinaus", "ein bisschen", "ein paar", "vielen dank",
    "guten morgen", "guten tag", "guten abend",
    "a lot", "a bit", "at least", "in fact", "as well", "of course", "in case", "each other", "no one",
    "thank you", "all right", "even though",
})  # fmt: skip

# These are correct twice in a row ("Leute, die die Tür ...", "that that") or repeated for emphasis.
_FINE_TWICE = frozenset({
    "der", "die", "das", "den", "dem", "sie", "ihr", "that", "had", "sehr", "ganz", "viel", "so", "very",
    "really", "bla", "ha", "no", "nein", "ja", "yes",
})  # fmt: skip

_NEGATIONS = frozenset({
    "nicht", "nichts", "nie", "niemals", "niemand", "niemanden", "niemandem", "nirgends", "nirgendwo",
    "ohne", "weder", "nein", "no", "not", "never", "nothing", "nobody", "none", "neither", "nor", "nowhere",
    "without", "cannot", "dont", "doesnt", "didnt", "isnt", "arent", "wasnt", "werent", "hasnt", "havent",
    "hadnt", "cant", "couldnt", "shouldnt", "wouldnt", "wont", "mustnt", "neednt", "aint",
})  # fmt: skip
# Real words one typo away from a negation. "nciht" -> "nicht" is a fix, "Licht" -> "nicht" is not.
_NOT_A_MISSPELT_NEGATION = frozenset({
    "licht", "sicht", "dicht", "nichte", "note", "knot", "ever", "either", "jemand", "jemanden", "jemandem",
    "jemals", "irgendwo", "irgends", "wieder", "klein", "kleine", "kleinen", "kleinem", "kleiner", "kleines",
})  # fmt: skip
_NEGATING_PREFIXES = ("un", "in", "im", "il", "ir", "dis", "non", "nicht", "miss")

# Pairs of real words that are typed wrong all the time. All other swaps of one real word
# for another ("adapt" -> "adopt") are left to the user.
_COMMON_SWAPS = frozenset(
    frozenset(pair.split("/"))
    for pair in (
        "das/dass", "seit/seid", "den/denn", "wen/wenn", "wieder/wider", "im/in", "dan/dann", "wan/wann",
        "fur/für", "uber/über", "hall/hallo", "leide/leider", "form/from",
        "dan/dank", "par/paar", "gemach/gemacht",
    )
)  # fmt: skip

# Combining marks belong to the letter before them: "a" + U+0308 is "ä".
_MARKS = r"\u0300-\u036f\u1ab0-\u1aff\u1dc0-\u1dff\u20d0-\u20ff\ufe20-\ufe2f"
_TOKEN_RE = re.compile(rf"\r?\n|\r|[^\S\r\n]+|[^\W_](?:[^\W_]|[{_MARKS}])*|_|[^\s\w]")
_CLUSTER_RE = re.compile(rf"[\s\S][{_MARKS}]*")
_LINE_BREAK_RE = re.compile(r"\r\n|[\n\r\v\f\x85\u2028\u2029]")
# What makes a line part of a list: the indentation, quote marks and bullets, a number or letter
# ("1.", "1.2.", "1.)", "(a)", "ii)"), and a checkbox. "z. B." and "3.5" are no markers.
_LINE_START_RE = re.compile(
    r"[^\S\n]*(?=\S)"
    r"((?:[>*+•‣◦▪▫●○■□·–—-][^\S\n]*)*"
    r"(?:(?:\d{1,3}(?:\.\d{1,3})*\.\)?|\(?(?:\d{1,3}|[ivxIVX]{1,5}|[A-Za-z])\))[^\S\n]+)?"
    r"(?:\[[ xX]\][^\S\n]*)?)"
)
# Longer than any indentation and marker.
_LINE_START_REACH = 200
_SENTENCE_BREAK_RE = re.compile(r"[\n\r\u2028\u2029]|[.!?…](?=\s)")
_NEXT_WORD_RE = re.compile(r"[^\S\r\n]*(?:([\r\n]|\Z)|(?<=\s)([^\W\d_]))")
_SPACE_CHARS = "\u00a0\u1680" + "".join(map(chr, range(0x2000, 0x200B))) + "\u202f\u205f\u3000"
_PLAIN_SPACES = str.maketrans(dict.fromkeys(_SPACE_CHARS, " "))

_MAX_COMPOUND_WORDS = 4

Span = tuple[int, int, str]
RawEdit = tuple[int, int, str, str]
Opcode = tuple[str, int, int, int, int]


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
    kind: str  # "case", "punctuation", "typo", "grammar", "rewrite", "format"
    enabled: bool
    reason: str = ""
    context_before: str = ""
    context_after: str = ""
    group: int | None = None  # hunks that only make sense together, like the two ends of a moved word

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
            "group": self.group,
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


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def tokenize(text: str) -> list[Token]:
    """Losslessly tokenize text into WORD, SPACE, NEWLINE, and PUNCT tokens."""
    tokens: list[Token] = []
    for match in _TOKEN_RE.finditer(text):
        val = match.group(0)
        start, end = match.span()
        if val in ("\n", "\r\n", "\r"):
            kind = "NEWLINE"
        elif val.isspace():
            kind = "SPACE"
        elif val[0].isalnum():
            kind = "WORD"
        else:
            kind = "PUNCT"
        tokens.append(Token(kind=kind, text=val, start=start, end=end))
    return tokens


def _nfc_with_offsets(text: str) -> tuple[str, list[int] | None]:
    """Composed text, and for each of its positions the one in the original (None: the same)."""
    if unicodedata.is_normalized("NFC", text):
        return text, None
    parts: list[str] = []
    offsets: list[int] = []
    for match in _CLUSTER_RE.finditer(text):
        composed = _nfc(match.group(0))
        parts.append(composed)
        offsets.extend([match.start()] * len(composed))
    offsets.append(len(text))
    return "".join(parts), offsets


def find_protected_spans(text: str) -> list[Span]:
    """Return sorted (start, end, tag) spans that must not be auto-edited."""
    composed, offsets = _nfc_with_offsets(text)
    spans: list[Span] = []
    for tag, pattern in _PROTECTED_PATTERNS:
        for m in pattern.finditer(composed):
            start, end = m.span()
            if tag == "url":
                end = start + len(m.group(0).rstrip(_AFTER_URL))
            if offsets:
                start, end = offsets[start], offsets[end]
            spans.append((start, end, tag))
    spans.sort()
    return spans


def _touches_protected(
    start: int, end: int, orig_text: str, new_text: str, span: Span, ends_sentence: bool
) -> bool:
    s_start, s_end, tag = span
    if start == end:
        # Insertion strictly inside a protected span is always protected.
        if s_start < start < s_end:
            return True
        # Do not glue punctuation onto URLs (breaks clickable links), except to end the sentence.
        return (
            tag == "url"
            and start == s_end
            and bool(new_text)
            and not new_text[0].isspace()
            and not (ends_sentence and new_text in (".", "!", "?"))
        )
    if start >= s_end or end <= s_start:
        return False
    if tag == "camel" and (start, end) == (s_start, s_end) and not _LOWERCASE_BRAND.match(orig_text):
        # "gitHub" -> "GitHub"
        return new_text != orig_text[0].upper() + orig_text[1:]
    return True


def fold_german(word: str) -> str:
    """Fold German umlauts and eszett to ASCII digraphs for typo matching."""
    w = _nfc(word).casefold()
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


def _letters(text: str) -> str:
    return "".join(ch for ch in fold_german(text) if ch.isalnum())


def _words(text: str) -> list[str]:
    return [t.text for t in tokenize(text) if t.kind == "WORD"]


def _is_line_change(orig_text: str, new_text: str) -> bool:
    return len(_LINE_BREAK_RE.findall(orig_text)) != len(_LINE_BREAK_RE.findall(new_text))


def _line_starts(text: str) -> list[str]:
    """Indentation and list marker of every line. A line of spaces has none."""
    matches = (_LINE_START_RE.match(line) for line in text.split("\n"))
    return [m.group(0) if m else "" for m in matches]


def _changes_line_start(orig_text: str, new_text: str, start: int, end: int, context: str) -> bool:
    """Whether an edit adds, removes or changes a list marker or the indentation."""
    before = context[max(0, start - _LINE_START_REACH) : start].rpartition("\n")[2]
    after = context[end : end + _LINE_START_REACH].partition("\n")[0]
    return _line_starts(before + orig_text + after) != _line_starts(before + new_text + after)


def _count_negations(text: str) -> int:
    words = [fold_german(w) for w in _words(text)]
    return sum(w in _NEGATIONS or w.startswith("kein") for w in words) + len(
        re.findall(r"n?['’]t\b", text.casefold())
    )


def _flips_negation(orig_text: str, new_text: str) -> bool:
    """Whether an edit adds or removes a "not". A misspelt negation may be corrected."""
    if _letters(orig_text) == _letters(new_text):
        return False  # "garnicht" -> "gar nicht", "dont" -> "don't"
    orig_words, new_words = _words(orig_text), _words(new_text)
    single = len(orig_words) == len(new_words) == 1
    if single:
        a, b = fold_german(orig_words[0]), fold_german(new_words[0])
        if any(b == prefix + a or a == prefix + b for prefix in _NEGATING_PREFIXES):
            return True
    before, after = _count_negations(orig_text), _count_negations(new_text)
    if before == after:
        return False
    if after > before and single:
        real_word = a in _NOT_A_MISSPELT_NEGATION or a.startswith("ein")
        return real_word or not _is_allowed_typo(orig_words[0], new_words[0])[0]
    return True


def _is_inflection(orig_word: str, new_word: str) -> bool:
    a, b = orig_word.casefold(), new_word.casefold()
    return any(a in group and b in group for group in _INFLECTIONS)


def _is_doubled_word_deletion(orig_text: str, start: int, end: int, context: str) -> bool:
    """Whether the deleted text only repeats the word right before or after it."""
    tokens = tokenize(orig_text)
    words = {fold_german(t.text) for t in tokens if t.kind == "WORD"}
    if len(words) != 1 or any(t.kind not in ("WORD", "SPACE") for t in tokens) or _LINE_BREAK_RE.search(orig_text):
        return False
    word = words.pop()
    if not word.isalpha() or word in _FINE_TWICE:
        return False
    # Far enough for the neighbour word: only an equal one counts, and that is as long as this one.
    reach = end - start + 8
    before = tokenize(context[max(0, start - reach) : start] + orig_text[: len(orig_text) - len(orig_text.lstrip())])
    after = tokenize(orig_text[len(orig_text.rstrip()) :] + context[end : end + reach])
    return any(
        len(side) >= 2
        and side[0].kind == "SPACE"
        and not _LINE_BREAK_RE.search(side[0].text)
        and side[1].kind == "WORD"
        and fold_german(side[1].text) == word
        for side in (before[::-1], after)
    )


def _changes_number(orig_text: str, new_text: str, start: int, end: int, context: str) -> bool:
    """Whether punctuation gives a number another value: "5" -> "-5", "3,5" -> "3.5"."""
    before, after = context[max(0, start - 1) : start], context[end : end + 1]
    if not after.isdigit():
        return False
    if before.isdigit():
        return bool(orig_text.strip() or new_text.strip())
    return not before.isalnum() and new_text[-1:] in tuple("-+−–")


def _is_word_split(orig_words: Sequence[str], new_text: str) -> bool:
    return len(orig_words) == 1 and _nfc(new_text).casefold() in _WORD_SPLITS


def _is_compound_join(orig_text: str, orig_words: Sequence[str]) -> bool:
    separators = [t.text for t in tokenize(orig_text) if t.kind != "WORD"]
    return (
        2 <= len(orig_words) <= _MAX_COMPOUND_WORDS
        and not _LINE_BREAK_RE.search(orig_text)
        # "3,5" or "10 000" must not become another number.
        and not any(a[-1].isdigit() and b[0].isdigit() for a, b in zip(orig_words, orig_words[1:]))
        and all(sep.isspace() or sep in "-'’" for sep in separators)
    )


def _is_real_word_swap(orig_word: str, new_word: str, is_known: Callable[[str], bool]) -> bool:
    """Whether both are words of a dictionary, so that the edit may change the meaning."""
    orig_word, new_word = _nfc(orig_word).lower(), _nfc(new_word).lower()
    # Dictionaries also have abbreviations like "Fr", but "fr" -> "für" is a typo.
    if len(orig_word) <= 2 or frozenset((orig_word, new_word)) in _COMMON_SWAPS:
        return False
    if not (is_known(orig_word) and is_known(new_word)):
        return False
    if is_known is dictionary.is_known_word:
        # "par" is an English word, but "par" -> "paar" in a German text is a typo.
        return bool(dictionary.known_languages(orig_word) & dictionary.known_languages(new_word))
    return True


def classify_edit(
    orig_text: str,
    new_text: str,
    orig_start: int,
    orig_end: int,
    protected_spans: Sequence[Span],
    *,
    context: str = "",
    ends_sentence: bool = False,
    is_known: Callable[[str], bool] | None = None,
) -> tuple[str, bool, str]:
    """Classify a single atomic edit into (kind, default_enabled, reason).

    context is the whole original text that the offsets refer to. ends_sentence says that a
    sentence may end at this position. is_known looks a word up in a dictionary; None uses
    the ones of the system.
    """
    orig_text, new_text = _nfc(orig_text), _nfc(new_text)
    if any(
        _touches_protected(orig_start, orig_end, orig_text, new_text, span, ends_sentence)
        for span in protected_spans
    ):
        return "rewrite", False, "protected"

    is_punct = _is_pure_punct_or_space(orig_text) and _is_pure_punct_or_space(new_text)
    is_line_change = _is_line_change(orig_text, new_text)
    if is_punct and not is_line_change and _changes_number(orig_text, new_text, orig_start, orig_end, context):
        return "rewrite", False, "contains-digits"
    # Lists stay as they are: no "- " -> "– ", "1." -> "1)" or other indentation.
    if not is_line_change and _changes_line_start(orig_text, new_text, orig_start, orig_end, context):
        return "rewrite", False, "newline-change"

    if _is_case_only(orig_text, new_text):
        return "case", True, "capitalization"

    # Pure punctuation / whitespace adjustments (comma, period, hyphen, quotes).
    if is_punct:
        # Do not auto-delete newlines or insert/remove blank lines.
        if is_line_change:
            return "rewrite", False, "newline-change"
        # Allow adding/updating punctuation (and space <-> hyphen, spacing after punct).
        if any(ch in PUNCT_CHARS for ch in orig_text) or any(ch in PUNCT_CHARS for ch in new_text):
            return "punctuation", True, "punctuation"
        # Pure space count fix (e.g., double space -> single space).
        if orig_text.strip() == "" and new_text.strip() == "":
            return "punctuation", True, "whitespace"

    if not new_text and _is_doubled_word_deletion(orig_text, orig_start, orig_end, context):
        return "typo", True, "doubled-word"

    if _flips_negation(orig_text, new_text):
        return "rewrite", False, "negation"

    # Single word -> single word.
    orig_toks = tokenize(orig_text)
    new_toks = tokenize(new_text)
    if (
        len(orig_toks) == 1
        and len(new_toks) == 1
        and orig_toks[0].kind == "WORD"
        and new_toks[0].kind == "WORD"
    ):
        if _is_inflection(orig_text, new_text):
            return "grammar", False, "inflection"
        is_typo, reason = _is_allowed_typo(orig_text, new_text)
        if not is_typo:
            return "rewrite", False, reason or "word-replacement"
        if _is_real_word_swap(orig_text, new_text, is_known or is_known_word):
            return "rewrite", False, "real-word-swap"
        return "typo", True, reason

    # Joining or splitting words while keeping the exact letters (e.g. "druck platte" -> "Druckplatte").
    orig_words = [t.text for t in orig_toks if t.kind == "WORD"]
    new_words = [t.text for t in new_toks if t.kind == "WORD"]
    if (
        orig_words
        and new_words
        and fold_german("".join(orig_words)) == fold_german("".join(new_words))
        and all(t.kind == "WORD" or _is_pure_punct_or_space(t.text) for t in (*orig_toks, *new_toks))
    ):
        if len(new_toks) == 1 and _is_compound_join(orig_text, orig_words):
            return "typo", True, "compound-join"
        if _is_word_split(orig_words, new_text):
            return "typo", True, "word-split"
        if len(orig_words) == 1 and len(new_words) == 2 and "-" in new_text:
            return "punctuation", True, "hyphenation"
        if len(orig_words) == 1 and len(new_words) == 2 and _is_contraction_fix(new_words, new_text):
            return "punctuation", True, "apostrophe"

    return "rewrite", False, "rewrite"


def _join_tokens(tokens: Sequence[Token]) -> str:
    return "".join(t.text for t in tokens)


def _key(token: Token) -> tuple[str, str]:
    """What the diff compares. Equal keys can still differ in case, umlauts or kind of space."""
    if token.kind == "WORD":
        # A word merged by _merge_compounds() contains spaces or hyphens.
        text = fold_german(token.text)
        return "WORD", text if text.isalnum() else _letters(text)
    if token.kind == "NEWLINE":
        return "NEWLINE", "\n"
    return token.kind, _nfc(token.text.translate(_PLAIN_SPACES))


def _same_text(a: Token, b: Token) -> bool:
    """Whether there is nothing to correct. Models can't keep non-breaking spaces or the
    Unicode normalization, so such a difference is no edit and the original stays."""
    if a.kind == "WORD" or b.kind == "WORD":
        return _nfc(a.text) == _nfc(b.text)
    return _key(a) == _key(b)


def _parts(token: Token) -> list[Token]:
    """The tokens of a word merged by _merge_compounds(); any other token as it is."""
    if token.kind != "WORD":
        return [token]
    return [Token(t.kind, t.text, token.start + t.start, token.start + t.end) for t in tokenize(token.text)]


def _compound_candidates(tokens: Sequence[Token]) -> Iterator[tuple[int, int, str]]:
    """(first, last + 1, joined key) of 2 to 4 words with one space or hyphen in between."""
    for first, token in enumerate(tokens):
        if token.kind != "WORD":
            continue
        key = fold_german(token.text)
        for last in range(first + 2, min(len(tokens), first + 2 * _MAX_COMPOUND_WORDS - 1), 2):
            gap = tokens[last - 1]
            if tokens[last].kind != "WORD" or not (gap.kind == "SPACE" or gap.text == "-"):
                break
            key += fold_german(tokens[last].text)
            yield first, last + 1, key


def _merge_compounds(orig: list[Token], corr: list[Token]) -> tuple[list[Token], list[Token]]:
    """Turn words that the other side writes as one word into a single token.

    Otherwise the diff pairs the spaces inside "daten bank verbindung" with the ones around
    "Datenbankverbindung", and the words next to it end up in the same change.
    """
    joined: set[str] = set()
    for tokens, other in ((orig, corr), (corr, orig)):
        single = {fold_german(t.text) for t in other if t.kind == "WORD"}
        joined.update(key for _, _, key in _compound_candidates(tokens) if key in single)
    if not joined:
        return orig, corr

    def merge(tokens: list[Token]) -> list[Token]:
        ends = {first: end for first, end, key in _compound_candidates(tokens) if key in joined}
        merged: list[Token] = []
        i = 0
        while i < len(tokens):
            end = ends.get(i, i + 1)
            group = tokens[i:end]
            merged.append(Token(group[0].kind, _join_tokens(group), group[0].start, group[-1].end))
            i = end
        return merged

    return merge(orig), merge(corr)


# Above this many comparisons, SequenceMatcher gets slow on texts that repeat their words.
_SMALL_BLOCK = 10_000
_RESYNC_DISTANCE = 32
_CHUNK = 64
# distance -> how to divide it between both sides. The most even split comes first, because a
# replaced word is more common than an added one.
_SPLITS = [
    sorted(range(distance + 1), key=lambda x, distance=distance: abs(2 * x - distance))
    for distance in range(_RESYNC_DISTANCE + 1)
]


def _align_block(a: Sequence[Hashable], b: Sequence[Hashable], i1: int, i2: int, j1: int, j2: int) -> list[Opcode]:
    """Opcodes for a[i1:i2] and b[j1:j2]."""
    matcher = difflib.SequenceMatcher(None, a[i1:i2], b[j1:j2], autojunk=False)
    return [(tag, i1 + x1, i1 + x2, j1 + y1, j1 + y2) for tag, x1, x2, y1, y2 in matcher.get_opcodes()]


def _find_resync(
    a: Sequence[Hashable], b: Sequence[Hashable], i1: int, i2: int, j1: int, j2: int, run: int
) -> tuple[int, int] | None:
    """Closest place after a difference where both sides go on with the same run of keys."""
    for distance in range(1, _RESYNC_DISTANCE + 1):
        for x in _SPLITS[distance]:
            i, j = i1 + x, j1 + distance - x
            if i + run <= i2 and j + run <= j2 and a[i : i + run] == b[j : j + run]:
                return i, j
    return None


def _align_keys(
    a: Sequence[Hashable], b: Sequence[Hashable], i1: int, i2: int, j1: int, j2: int, run: int = 4
) -> Iterator[Opcode]:
    """Like _align_block(), but cuts large blocks into small ones, so the time stays linear."""
    while (i2 - i1) * (j2 - j1) > _SMALL_BLOCK:
        size = 0
        while i1 + size < i2 and j1 + size < j2 and a[i1 + size] == b[j1 + size]:
            size += 1
        if size:
            yield "equal", i1, i1 + size, j1, j1 + size
            i1, j1 = i1 + size, j1 + size
            continue
        found = _find_resync(a, b, i1, i2, j1, j2, run)
        if found:
            block = _align_block(a, b, i1, found[0], j1, found[1])
        else:
            # Hardly anything in common here. Go on after the last match of the next chunk.
            block = _align_block(a, b, i1, min(i2, i1 + _CHUNK), j1, min(j2, j1 + _CHUNK))
            if len(block) > 1 and block[-1][0] != "equal":
                block.pop()
        yield from block
        _, _, i1, _, j1 = block[-1]
    yield from _align_block(a, b, i1, i2, j1, j2)


def _lines(keys: Sequence[tuple[str, str]], start: int, end: int) -> list[int]:
    """Start of every line in keys[start:end], and the end."""
    starts = [start, *(i + 1 for i in range(start, end - 1) if keys[i][0] == "NEWLINE")]
    return [*starts, end] if start < end else [start]


def _align(a: Sequence[tuple[str, str]], b: Sequence[tuple[str, str]]) -> Iterator[Opcode]:
    """Align two texts: first what is the same at both ends, then by line, then by word."""
    shortest = min(len(a), len(b))
    prefix = 0
    while prefix < shortest and a[prefix] == b[prefix]:
        prefix += 1
    suffix = 0
    while suffix < shortest - prefix and a[-1 - suffix] == b[-1 - suffix]:
        suffix += 1
    if prefix:
        yield "equal", 0, prefix, 0, prefix
    a_lines, b_lines = _lines(a, prefix, len(a) - suffix), _lines(b, prefix, len(b) - suffix)
    a_rows = [tuple(a[x:y]) for x, y in zip(a_lines, a_lines[1:])]
    b_rows = [tuple(b[x:y]) for x, y in zip(b_lines, b_lines[1:])]
    for tag, i1, i2, j1, j2 in _align_keys(a_rows, b_rows, 0, len(a_rows), 0, len(b_rows), run=2):
        if tag == "equal":
            yield "equal", a_lines[i1], a_lines[i2], b_lines[j1], b_lines[j2]
        elif i2 - i1 == j2 - j1 and all(map(_is_same_line, a_rows[i1:i2], b_rows[j1:j2])):
            for i, j in zip(range(i1, i2), range(j1, j2)):
                yield from _align_keys(a, b, a_lines[i], a_lines[i + 1], b_lines[j], b_lines[j + 1])
        else:
            yield from _align_keys(a, b, a_lines[i1], a_lines[i2], b_lines[j1], b_lines[j2])
    if suffix:
        yield "equal", len(a) - suffix, len(a), len(b) - suffix, len(b)


def _is_same_line(a: Sequence[tuple[str, str]], b: Sequence[tuple[str, str]]) -> bool:
    """Whether one line can be the corrected version of the other."""
    a_words, b_words = ({text for kind, text in row if kind == "WORD"} for row in (a, b))
    return bool(a_words & b_words) or not (a_words or b_words)


def _split_replace_block(
    orig_slice: Sequence[Token],
    corr_slice: Sequence[Token],
    orig_start: int,
    orig_end: int,
) -> list[RawEdit]:
    """Decompose a SequenceMatcher replace block into fine-grained atomic edits.

    Separates trailing/leading punctuation and pairs words using German-folded
    keys so typos next to punctuation or rewrites stay independent hunks.
    """
    edits: list[RawEdit] = []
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
    tail_edits: list[RawEdit] = []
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
        pos = o[0].start if o else after_popped_pos
        edits.append((pos, pos, "", punct.text))

    if not o and not c:
        return edits + tail_edits

    # 4. If both sides have multiple tokens, sub-align using German-folded keys
    #    and space/punct structure so typos and adjacent rewrites split cleanly.
    if len(o) > 1 or len(c) > 1:
        o_keys, c_keys = [_key(t) for t in o], [_key(t) for t in c]
        opcodes = list(_align_block(o_keys, c_keys, 0, len(o), 0, len(c)))
        # Only use sub-alignment if it actually finds an anchor.
        if any(tag == "equal" for tag, *_ in opcodes):
            for tag, i1, i2, j1, j2 in opcodes:
                if tag == "equal":
                    for oi, ci in zip(o[i1:i2], c[j1:j2]):
                        if not _same_text(oi, ci):
                            edits.append((oi.start, oi.end, oi.text, ci.text))
                else:
                    s_start = o[i1].start if i1 < i2 else (o[i1].start if i1 < len(o) else (o[-1].end if o else orig_end))
                    s_end = o[i2 - 1].end if i1 < i2 else s_start
                    edits.append((s_start, s_end, _join_tokens(o[i1:i2]), _join_tokens(c[j1:j2])))
            return edits + tail_edits

        # Check same-length 1-to-1 alternating WORD/SPACE sequences (e.g. "laeuft gut" -> "läuft super").
        if len(o) == len(c) and all(a.kind == b.kind for a, b in zip(o, c)):
            for oi, ci in zip(o, c):
                if not _same_text(oi, ci):
                    edits.append((oi.start, oi.end, oi.text, ci.text))
            return edits + tail_edits

    # 5. Fallback: single atomic replacement for the remaining slice.
    rem_start = o[0].start if o else after_popped_pos
    rem_end = o[-1].end if o else after_popped_pos
    rem_orig = _join_tokens(o)
    rem_corr = _join_tokens(c)
    if _nfc(rem_orig) != _nfc(rem_corr):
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
        lines = stripped.split("\n")
        if len(lines) >= 2:
            text = "\n".join(lines[1:-1])

    # Preserve leading/trailing whitespace of the original text.
    lead_match = re.match(r"\s*", original)
    trail_match = re.search(r"(?<!\s)\s*\Z", original)
    orig_lead = lead_match.group(0) if lead_match else ""
    orig_trail = trail_match.group(0) if trail_match else ""
    core = text.strip()
    if not core:
        return text
    return f"{orig_lead}{core}{orig_trail}"


def _raw_edits(original: str, corrected: str) -> list[RawEdit]:
    """All differences as (start, end, original text, new text), in the order of the text."""
    orig_tokens, corr_tokens = _merge_compounds(tokenize(original), tokenize(corrected))
    # Case and umlauts are folded, so that capitalization fixes act as anchors!
    ops = _align([_key(t) for t in orig_tokens], [_key(t) for t in corr_tokens])
    edits: list[RawEdit] = []
    for tag, i1, i2, j1, j2 in ops:
        if tag == "equal":
            for oi, ci in zip(orig_tokens[i1:i2], corr_tokens[j1:j2]):
                if _same_text(oi, ci):
                    continue
                o_parts, c_parts = _parts(oi), _parts(ci)
                if len(o_parts) > 1 and len(c_parts) > 1:
                    edits.extend(_split_replace_block(o_parts, c_parts, oi.start, oi.end))
                else:
                    edits.append((oi.start, oi.end, oi.text, ci.text))
            continue
        o_slice = [part for t in orig_tokens[i1:i2] for part in _parts(t)]
        c_slice = [part for t in corr_tokens[j1:j2] for part in _parts(t)]
        start = orig_tokens[i1].start if i1 < len(orig_tokens) else len(original)
        end = o_slice[-1].end if o_slice else start
        if tag == "replace":
            edits.extend(_split_replace_block(o_slice, c_slice, start, end))
        else:
            edits.append((start, end, _join_tokens(o_slice), _join_tokens(c_slice)))
    edits = [e for e in edits if e[2] != e[3]]
    edits.sort(key=lambda e: (e[0], e[1]))
    return edits


def _sentence_may_end(original: str, pos: int, replacements: dict[int, str]) -> bool:
    """Whether the text or line ends here, or the next word is capitalized after the correction."""
    following = _NEXT_WORD_RE.match(original, pos)
    if not following:
        return False
    if following[2] is None:
        return True
    return replacements.get(following.start(2), following[2])[:1].isupper()


def _group_moved_words(original: str, hunks: Sequence[Hunk]) -> None:
    """Give the deletion and the insertion of a moved word the same group.

    Only one of the two would lose the word or double it, so both start switched off.
    """
    open_ends: dict[tuple[str, ...], list[Hunk]] = {}
    last_group = 0
    for h in hunks:
        if bool(h.orig_text) == bool(h.new_text):
            continue
        words = tuple(fold_german(w) for w in _words(h.orig_text or h.new_text))
        if not words:
            continue
        candidates = open_ends.setdefault(words, [])
        partner = next((c for c in reversed(candidates) if bool(c.orig_text) != bool(h.orig_text)), None)
        if partner is None or _SENTENCE_BREAK_RE.search(original[partner.orig_end : h.orig_start + 1]):
            candidates.append(h)
            continue
        candidates.remove(partner)
        last_group += 1
        for end in (partner, h):
            end.group = last_group
            end.kind, end.enabled = "rewrite", False
            if end.reason != "protected":
                end.reason = "moved-word"


def _hold_merged_items(original: str, hunks: Sequence[Hunk]) -> None:
    """Switch off the comma of "- a, - b" if the line break it replaces stays."""
    for h, following in zip(hunks, hunks[1:]):
        if (
            h.enabled
            and h.kind == "punctuation"
            and h.orig_end == following.orig_start
            and following.reason == "newline-change"
            and following.orig_text.count("\n") > following.new_text.count("\n")
        ):
            next_line = original.index("\n", following.orig_start) + 1
            marker = _LINE_START_RE.match(original, next_line)
            if marker and marker.group(1):
                h.kind, h.enabled, h.reason = "rewrite", False, "newline-change"


def _look_up_edited_words(edits: Iterable[RawEdit]) -> None:
    """Ask for all words at once. One by one, every word would start hunspell again."""
    words: set[str] = set()
    for _, _, orig_text, new_text in edits:
        if orig_text.isalpha() and new_text.isalpha() and _is_allowed_typo(orig_text, new_text)[0]:
            words.update((orig_text, new_text))
    if words:
        dictionary.preload_words(words)


def build_plan(
    original: str, raw_model_output: str, *, is_known: Callable[[str], bool] | None = None
) -> ProofreadPlan:
    """Diff model output against original and classify every hunk safely.

    is_known tells whether a word is in a dictionary. Without it, the dictionaries of the
    system are used if there are any.
    """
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

    protected_spans = find_protected_spans(norm_orig)
    raw_edits = _raw_edits(norm_orig, cleaned)
    is_known = is_known or is_known_word
    if is_known is dictionary.is_known_word:
        _look_up_edited_words(raw_edits)
    replacements = {start: n_txt for start, _, o_txt, n_txt in raw_edits if o_txt}

    hunks: list[Hunk] = []
    for s_start, s_end, o_txt, n_txt in raw_edits:
        kind, enabled, reason = classify_edit(
            o_txt,
            n_txt,
            s_start,
            s_end,
            protected_spans,
            context=norm_orig,
            ends_sentence=_sentence_may_end(norm_orig, s_end, replacements),
            is_known=is_known,
        )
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

    _group_moved_words(norm_orig, hunks)
    _hold_merged_items(norm_orig, hunks)

    # Sanity guard: flag severe length drift or excessive rewrites.
    suspicious = False
    warning = ""
    orig_word_count = len(_words(norm_orig))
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
            # A changed list marker rewords nothing.
            max(0 if h.reason == "newline-change" else 1, len(_words(h.orig_text)))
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


# ----- paragraph breaks -----

# Shorter than this, or with fewer sentences, a paragraph stays as it is.
_MIN_FORMAT_CHARS = 150
_MIN_FORMAT_SENTENCES = 3
# Above this share of changed words, the model did something else than what it was asked for.
_MAX_FORMAT_DRIFT = 0.1
FORMAT_WARNING = "Keine Absätze gesetzt"

_FENCE_RE = re.compile(r"[ \t]*(`{3,}|~{3,})")
_HEADING_OR_TABLE_RE = re.compile(r"#{1,6}\s|\||<")
_GAP_RE = re.compile(r"\s+")
_BLANK_LINE_RE = re.compile(r"\n[^\S\n]*\n")
_SENTENCE_STOP_RE = re.compile(r"[.!?…][\"'“”‘’»«)\]*_]*\Z")
_SMILEY_RE = re.compile(r"(?:\A|\s)[:;]-?[)(DP]+\Z")
# No sentence ends here, or only if the next word is capitalized.
_TITLE_RE = re.compile(r"(?<!\w)(?:[^\W\d_]|dr|prof|hr|fr|nr|mr|mrs|ms|vgl)\.\Z", re.IGNORECASE)
_ABBREVIATION_RE = re.compile(
    r"(?<!\w)(?:\d{1,2}|ca|bzw|usw|etc|evtl|ggf|inkl|exkl|vs|tel|mio|mrd|bspw|sog|approx|incl)\.\Z", re.IGNORECASE
)
_ORDINAL_RE = re.compile(r"(?<!\w)\d{1,2}\.\Z")
_MONTH_RE = re.compile(
    r"(?:jan|feb|mär|mar|apr|mai|may|jun|jul|aug|sep|okt|oct|nov|dez|dec)[a-zä]*\b", re.IGNORECASE
)
_NAME = r"(?:\s+(?:(?:Dr|Prof|Mr|Mrs|Ms|Hr|Fr)\.|[^\s,.!?;:]+)){1,5}"
_GREETING_RE = re.compile(
    r"(?:hallo|hi|hey|hello|dear|moin|servus|liebe[rs]?|sehr\s+geehrte[rsn]?|guten\s+(?:tag|morgen|abend)|"
    rf"good\s+(?:morning|afternoon|evening))(?:{_NAME})?(?:,\s+(?:liebe[rs]?|sehr\s+geehrte[rsn]?){_NAME})*,",
    re.IGNORECASE,
)


def _prose_blocks(text: str) -> list[tuple[int, int]]:
    """Paragraphs without lists, code, quotes, tables, headings and indented lines."""
    blocks: list[tuple[int, int]] = []
    fence = ""
    is_list = False  # the line before is a part of a list
    start: int | None = None
    position = end = 0
    for line in text.splitlines(keepends=True):
        content = line.rstrip()
        fenced = _FENCE_RE.match(line)
        if fence:
            prose = False
            if fenced and fenced[1].startswith(fence) and content.strip() == fenced[1]:
                fence = ""
        elif fenced:
            prose, fence, is_list = False, fenced[1], False
        elif not content:
            prose = is_list = False
        else:
            marker = _LINE_START_RE.match(content)
            starts_item = bool(marker and marker[1])
            indented = content.startswith(("  ", "\t"))
            goes_on = is_list and (indented or content.lstrip()[:1].islower())
            prose = not (starts_item or indented or goes_on or _HEADING_OR_TABLE_RE.match(content.lstrip()))
            is_list = starts_item or goes_on
        if prose:
            start = position if start is None else start
            end = position + len(content)
        elif start is not None:
            blocks.append((start, end))
            start = None
        position += len(line)
    if start is not None:
        blocks.append((start, end))
    return blocks


def _may_end_paragraph(before: str, following: str) -> bool:
    """Whether a sentence or a greeting ends here. `before` begins with the paragraph, if it is near."""
    if _SENTENCE_STOP_RE.search(before):
        if _TITLE_RE.search(before) or (_ORDINAL_RE.search(before) and _MONTH_RE.match(following)):
            return False
        return not (following[:1].islower() and _ABBREVIATION_RE.search(before))
    if _SMILEY_RE.search(before) or unicodedata.category(before.rstrip("\ufe0f\u200d")[-1:] or " ") == "So":
        return True
    # "Hey, how are you" is no letter, "Hi Tom, how are you" may be one.
    return bool(_GREETING_RE.fullmatch(before.lstrip())) and len(before.split()) >= 2


def _format_blocks(text: str) -> list[tuple[int, int, list[tuple[int, int]]]]:
    """(start, end, spaces where a new paragraph may begin) of every block that is long enough."""
    protected = find_protected_spans(text)
    blocks = []
    for start, end in _prose_blocks(text):
        if end - start < _MIN_FORMAT_CHARS:
            continue
        gaps = [
            gap.span()
            for gap in _GAP_RE.finditer(text, start, end)
            if gap.start() > start
            and _may_end_paragraph(text[max(start, gap.start() - _LINE_START_REACH) : gap.start()], text[gap.end() : end][:20])
            and not any(s < gap.end() and gap.start() < e for s, e, _tag in protected)
        ]
        if len(gaps) >= _MIN_FORMAT_SENTENCES - 1:
            blocks.append((start, end, gaps))
    return blocks


def format_material(text: str) -> str:
    """The parts of a text that may need paragraph breaks. Empty: there is nothing to ask the model."""
    text = text.replace("\r\n", "\n")
    return "\n\n".join(text[start:end] for start, end, _gaps in _format_blocks(text))


def build_format_plan(original: str, raw_model_output: str) -> ProofreadPlan:
    """Take over the blank lines of a model's answer, and nothing else of it.

    Every hunk replaces the space between two sentences of `original` with a blank line, so
    whatever the model did to the words can't get into the result. A blank line only counts
    if the words on both sides of it are the ones of the original.
    """
    original = original.replace("\r\n", "\n")
    answer = raw_model_output.replace("\r\n", "\n")
    blocks = _format_blocks(original)
    if not blocks:
        return ProofreadPlan(original=original, model_output=original, hunks=[])

    old = [token for token in tokenize(original) if token.kind == "WORD"]
    new = [token for token in tokenize(answer) if token.kind == "WORD"]
    partner: dict[int, int] = {}
    old_keys, new_keys = [fold_german(t.text) for t in old], [fold_german(t.text) for t in new]
    for tag, i1, i2, j1, _j2 in _align_keys(old_keys, new_keys, 0, len(old), 0, len(new)):
        if tag == "equal":
            partner.update(zip(range(i1, i2), range(j1, j1 + i2 - i1)))

    sent = [i for i, word in enumerate(old) if any(start <= word.start < end for start, end, _gaps in blocks)]
    changed = max(sum(i not in partner for i in sent), len(new) - len(partner))
    if changed > max(2, _MAX_FORMAT_DRIFT * len(sent)):
        reason = "Das Modell hat den Text verändert, statt ihn nur zu gliedern." if new else "Leere Antwort vom Modell."
        return ProofreadPlan(
            original=original, model_output=answer, hunks=[], suspicious=True, warning=f"{FORMAT_WARNING}: {reason}"
        )

    # The number of the word before each space, to find the same place in the answer.
    breaks: dict[int, tuple[int, int]] = {}
    word = 0
    for start, end in (gap for _start, _end, gaps in blocks for gap in gaps):
        while word + 1 < len(old) and old[word + 1].start < end:
            word += 1
        left, right = partner.get(word), partner.get(word + 1)
        if left is None or right != left + 1 or old[word].end > start:
            continue
        if _BLANK_LINE_RE.search(answer, new[left].end, new[right].start):
            breaks[word] = (start, end)
    hunks = [_break_hunk(original, start, end) for start, end in breaks.values()]
    return ProofreadPlan(original=original, model_output=answer, hunks=_numbered(hunks))


def _break_hunk(text: str, start: int, end: int) -> Hunk:
    before, after = _context_snippet(text, start, end)
    return Hunk(
        id=0,
        orig_start=start,
        orig_end=end,
        orig_text=text[start:end],
        new_text="\n\n",
        kind="format",
        enabled=True,
        reason="paragraph-break",
        context_before=before,
        context_after=after,
    )


def _numbered(hunks: list[Hunk]) -> list[Hunk]:
    hunks.sort(key=lambda h: (h.orig_start, h.orig_end))
    for number, h in enumerate(hunks):
        h.id = number
    return hunks


def merge_format_plan(plan: ProofreadPlan, breaks: ProofreadPlan) -> ProofreadPlan:
    """Add paragraph breaks to a plan. `breaks` was made for what `plan` results in now.

    All hunks refer to the original text of `plan` and none overlap, so each can be switched
    on and off without the others. A break inside of another change is left out.
    """
    if breaks.original != plan.apply():
        raise ValueError("the paragraph breaks belong to another text")
    # (start in the result, start and end in the original, change) of everything the result consists of
    pieces: list[tuple[int, int, int, Hunk | None]] = []
    cursor = length = 0
    for h in sorted((h for h in plan.hunks if h.enabled), key=lambda h: (h.orig_start, h.orig_end, h.id)):
        if h.orig_start < cursor:  # as in apply_hunks()
            continue
        pieces.append((length, cursor, h.orig_start, None))
        length += h.orig_start - cursor
        pieces.append((length, h.orig_start, h.orig_end, h))
        length += len(h.new_text)
        cursor = h.orig_end
    pieces.append((length, cursor, len(plan.original), None))

    hunks = list(plan.hunks)
    for b in breaks.hunks:
        for start, orig_start, orig_end, h in pieces:
            offset = b.orig_start - start
            size = orig_end - orig_start if h is None else len(h.new_text)
            if offset < 0 or offset + len(b.orig_text) > size:
                continue
            if h is None:
                orig_start += offset
                orig_end = orig_start + len(b.orig_text)
            elif h.new_text != b.orig_text:
                break  # a part of a longer change
            touched = [o for o in hunks if _overlaps(o, orig_start, orig_end)]
            # A change to the same space is replaced: a blank line says it all.
            if all(not (o.orig_text + o.new_text).strip() and o.kind != "format" for o in touched) and all(
                orig_start <= o.orig_start and o.orig_end <= orig_end for o in touched
            ):
                hunks = [o for o in hunks if o not in touched]
                hunks.append(_break_hunk(plan.original, orig_start, orig_end))
            break

    warnings = [line for line in plan.warning.splitlines() if not line.startswith(FORMAT_WARNING)]
    return ProofreadPlan(
        original=plan.original,
        model_output=plan.model_output,
        hunks=_numbered(hunks),
        suspicious=plan.suspicious,
        warning="\n".join([*warnings, *breaks.warning.splitlines()]),
    )


def _overlaps(h: Hunk, start: int, end: int) -> bool:
    if h.orig_start == h.orig_end or start == end:
        # Text that is added at the edge of the space is fine, except another space.
        inside = start < h.orig_start < end or h.orig_start < start < h.orig_end
        return inside or (start <= h.orig_start and h.orig_end <= end and not h.new_text.strip())
    return h.orig_start < end and start < h.orig_end
