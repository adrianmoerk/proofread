"""The user's own words, and an optional lookup in the dictionaries of the system.

The personal dictionary is a text file with one word per line. The system lookup uses
hunspell or the word lists in /usr/share/dict. Without them no word counts as known.
"""

from __future__ import annotations

from dataclasses import replace
from functools import lru_cache
import os
from pathlib import Path
import shutil
import subprocess
from typing import TYPE_CHECKING, Iterable
import unicodedata

if TYPE_CHECKING:
    from .diff_guard import ProofreadPlan

_LOOKUP_TIMEOUT_S = 2.0
_WORD_LIST_DIRS = (Path("/usr/share/dict"), Path("/run/current-system/sw/share/dict"))
# The first one that is installed is used, and any other of the same language if there is none.
_PREFERRED_DICTIONARIES = {"de": ("de_DE", "de_DE_frami", "de_AT", "de_CH"), "en": ("en_US", "en_GB")}

# word -> languages that know it. Filled in batches, because every hunspell start costs time.
_languages: dict[str, frozenset[str]] = {}


def _fold(word: str) -> str:
    return unicodedata.normalize("NFC", word.strip()).casefold()


# --- personal dictionary -------------------------------------------------------------


def default_dictionary_path() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "proofread" / "dictionary.txt"


def load_personal_dictionary(path: str | os.PathLike[str] | None = None) -> frozenset[str]:
    """The words as written in the file. Empty if there is no readable file."""
    source = Path(path) if path is not None else default_dictionary_path()
    try:
        text = source.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return frozenset()
    lines = (line.strip() for line in text.splitlines())
    return frozenset(line for line in lines if line and not line.startswith("#"))


def add_to_personal_dictionary(word: str, path: str | os.PathLike[str] | None = None) -> bool:
    """Append a word. False if it is already there or cannot be an entry.

    Raises OSError if the file cannot be written.
    """
    word = word.strip()
    if word.startswith("#") or len(word.splitlines()) != 1 or not any(ch.isalnum() for ch in word):
        return False
    target = Path(path) if path is not None else default_dictionary_path()
    if _fold(word) in {_fold(known) for known in load_personal_dictionary(target)}:
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a+b") as file:
        separator = b""
        if file.seek(0, os.SEEK_END):
            file.seek(-1, os.SEEK_END)
            separator = b"" if file.read(1) == b"\n" else b"\n"
        file.write(separator + word.encode("utf-8") + b"\n")
    return True


def filter_plan_with_dictionary(plan: ProofreadPlan, words: Iterable[str]) -> ProofreadPlan:
    """A plan without the changes to words from the personal dictionary.

    The other half of a moved word goes too, otherwise the word would end up doubled.
    """
    known = {_fold(word) for word in words} - {""}
    dropped = [h for h in plan.hunks if _fold(h.orig_text) in known]
    if not dropped:
        return plan
    groups = {h.group for h in dropped} - {None}
    kept = [h for h in plan.hunks if _fold(h.orig_text) not in known and h.group not in groups]
    return replace(plan, hunks=[replace(h, id=index) for index, h in enumerate(kept)])


# --- system dictionaries -------------------------------------------------------------


def _lookup_key(word: str) -> str:
    """Not casefold(): "Maße" and "Masse" are different words."""
    return unicodedata.normalize("NFC", word.strip()).lower()


def _run_hunspell(command: str, *args: str, text: str = "") -> str | None:
    """Output of hunspell, or None if it failed. The list of dictionaries is on stderr."""
    try:
        done = subprocess.run(
            [command, *args],
            input=text.encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT if "-D" in args else subprocess.DEVNULL,
            timeout=_LOOKUP_TIMEOUT_S,
            cwd="/",
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.decode("utf-8", errors="replace")


@lru_cache(maxsize=1)
def _hunspell() -> tuple[str, dict[str, str]] | None:
    """(command, language -> dictionary), or None if hunspell or its dictionaries are missing."""
    command = shutil.which("hunspell")
    listing = _run_hunspell(command, "-D") if command else None
    if not command or listing is None:
        return None
    # Only lines with a full path name a dictionary; the search path is one long line with colons.
    installed = {Path(line).name for line in listing.splitlines() if line.startswith("/") and ":" not in line}
    chosen: dict[str, str] = {}
    for lang, preferred in _PREFERRED_DICTIONARIES.items():
        others = sorted(n for n in installed if n.startswith(f"{lang}_") and "." not in n and "hyph" not in n)
        name = next((n for n in (*preferred, *others) if n in installed), None)
        if name:
            chosen[lang] = name
    return (command, chosen) if chosen else None


@lru_cache(maxsize=1)
def _word_lists() -> dict[str, frozenset[str]]:
    """language -> lowercase words from the word lists of the system."""
    found: dict[str, set[str]] = {}
    seen: set[Path] = set()
    for directory in _WORD_LIST_DIRS:
        for name in ("ngerman", "german", "american-english", "british-english", "words"):
            try:
                source = (directory / name).resolve(strict=True)
                if source in seen:
                    continue
                seen.add(source)
                text = source.read_text(encoding="utf-8", errors="replace")
            except (OSError, RuntimeError):
                continue
            lang = "de" if "german" in source.name else "en"
            found.setdefault(lang, set()).update(_lookup_key(line) for line in text.splitlines())
    return {lang: frozenset(words) for lang, words in found.items()}


def _spellings(word: str) -> tuple[str, ...]:
    """Lowercase input is common, but a dictionary has "Haus" only like this."""
    return word, word.capitalize()


def preload_words(words: Iterable[str]) -> None:
    """Look up many words at once, so that known_languages() answers from the cache."""
    missing = {_lookup_key(word) for word in words} - _languages.keys()
    # Numbers and names like "raid10" are not in any dictionary.
    lookup = sorted(word for word in missing if word.isalpha())
    result: dict[str, set[str]] = {word: set() for word in missing}
    backend = _hunspell() if lookup else None
    if backend:
        command, dictionaries = backend
        lines = "\n".join(spelling for word in lookup for spelling in _spellings(word)) + "\n"
        for lang, name in dictionaries.items():
            output = _run_hunspell(command, "-i", "UTF-8", "-d", name, "-l", text=lines)
            if output is None:
                continue
            misspelled = set(output.splitlines())
            for word in lookup:
                if any(spelling not in misspelled for spelling in _spellings(word)):
                    result[word].add(lang)
    elif lookup:
        for lang, known in _word_lists().items():
            for word in lookup:
                if word in known:
                    result[word].add(lang)
    _languages.update((word, frozenset(langs)) for word, langs in result.items())


def known_languages(word: str) -> frozenset[str]:
    """The languages ("de", "en") whose dictionary has the word, whatever its case."""
    key = _lookup_key(word)
    if key not in _languages:
        preload_words((key,))
    return _languages[key]


def is_known_word(word: str) -> bool:
    """Whether a German or English dictionary of the system has the word."""
    return bool(known_languages(word))


def clear_word_cache() -> None:
    """Forget all lookups, for example after installing a dictionary."""
    _languages.clear()
    _hunspell.cache_clear()
    _word_lists.cache_clear()
