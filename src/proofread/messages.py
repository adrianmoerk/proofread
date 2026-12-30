"""User-facing texts: what an edit is, and what to do about an error. The words are in i18n.py."""

from __future__ import annotations

from dataclasses import dataclass
import re

from .client import ProofreadClientError
from .diff_guard import Hunk
from .i18n import language, t

# Reasons with their own wording. All others are described by the kind of the edit.
_REASONS = frozenset({
    "capitalization", "punctuation", "whitespace", "umlaut/eszett", "transposition", "compound-join",
    "word-split", "doubled-word", "hyphenation", "apostrophe", "newline-change", "protected",
    "contains-digits", "negation", "real-word-swap", "moved-word", "inflection", "paragraph-break",
})  # fmt: skip
_KINDS = {
    "case": "reason.capitalization",
    "punctuation": "reason.punctuation",
    "typo": "kind.typo",
    "grammar": "kind.grammar",
    "rewrite": "kind.rewrite",
    "format": "reason.paragraph-break",
}


def hunk_category(h: Hunk) -> str:
    """What the edit is, the same in every language: for example "kind.rewrite"."""
    return f"reason.{h.reason}" if h.reason in _REASONS else _KINDS.get(h.kind, "")


def hunk_label(h: Hunk) -> str:
    category = hunk_category(h)
    return t(f"{category}.label") if category else h.kind


def hunk_explanation(h: Hunk) -> str:
    """Why the change is on or off."""
    category = hunk_category(h)
    return t(f"{category}.text") if category else ""


# What diff_guard.py and client.py warn about, always in German, line by line.
_WARNINGS_EN = (
    (r"Leere Antwort vom Modell.*", "The model returned an empty answer."),
    (r"Modellantwort weicht stark.*", "The answer has a very different length, so all changes start switched off."),
    (r"Modell hat große Teile umformuliert.*", "The model reworded large parts. Rewordings start switched off."),
    (
        r"Nicht alles geprüft: (\d+) von (\d+) Absätzen sind unverändert \((.*)\)",
        r"Not everything was checked: \1 of \2 paragraphs are unchanged (\3)",
    ),
    (r"Keine Absätze gesetzt: Das Modell hat.*", "No paragraphs were added: the model changed the text instead."),
    (r"Keine Absätze gesetzt: Leere Antwort.*", "No paragraphs were added: the model returned an empty answer."),
    (r"Keine Absätze gesetzt: (.*)", r"No paragraphs were added: \1"),
)


def warning_text(warning: str) -> str:
    """The warning of a plan in the popup's language. Unknown ones stay as they are."""
    if language() == "de":
        return warning
    lines = []
    for line in warning.splitlines():
        for pattern, english in _WARNINGS_EN:
            line = re.sub(rf"^{pattern}$", english, line)
        lines.append(line)
    return "\n".join(lines)


@dataclass(frozen=True)
class ErrorText:
    title: str
    body: str
    command: str = ""
    show_detail: bool = False  # also show the technical message


# kind -> (what to run in a terminal, whether to show the technical message)
_ERRORS = {
    "off": ("proofread-llm-on", False),
    "downloading": ("proofread-llm-status", True),
    "weights-missing": ("proofread-llm-status", False),
    "not-set-up": ("proofread setup", False),
    "not-ready": ("", True),
    "model-missing": ("", True),
    "starting": ("", False),
    "down": ("proofread-llm-status", True),
    "foreign": ("proofread-llm-status", True),
    "unreachable": ("proofread --check-health", True),
    "auth": ("", True),
    "timeout": ("", True),
    "too-long": ("", False),
    "generic": ("", True),
}


def error_text(exc: BaseException) -> ErrorText:
    kind, own_command = "generic", ""
    if isinstance(exc, ProofreadClientError):
        kind = exc.kind if exc.kind in _ERRORS else "generic"
        own_command = exc.command
    command, show_detail = _ERRORS[kind]
    return ErrorText(t(f"error.{kind}.title"), t(f"error.{kind}.body"), own_command or command, show_detail)
