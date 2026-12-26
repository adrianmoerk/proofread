"""User-facing German texts: what an edit is, and what to do about an error."""

from __future__ import annotations

from dataclasses import dataclass, replace

from .client import ProofreadClientError
from .diff_guard import Hunk

# reason -> (label, explanation). The explanation says why the change is on or off.
_REASONS = {
    "capitalization": ("Groß-/Kleinschreibung", "Groß- oder Kleinschreibung berichtigt."),
    "punctuation": ("Zeichensetzung", "Satzzeichen ergänzt, geändert oder entfernt."),
    "whitespace": ("Leerzeichen", "Überflüssige Leerzeichen entfernt."),
    "umlaut/eszett": ("Umlaut/ß", "Umlaut oder ß eingesetzt."),
    "transposition": ("Tippfehler", "Vertauschte Buchstaben berichtigt."),
    "compound-join": ("Zusammenschreibung", "Zusammengesetztes Wort zusammengeschrieben."),
    "hyphenation": ("Bindestrich", "Bindestrich ergänzt."),
    "apostrophe": ("Apostroph", "Apostroph eingesetzt."),
    "newline-change": ("Zeilenumbruch", "Ändert die Zeilenaufteilung und ist deshalb zunächst aus."),
    "protected": ("Geschützt", "Steht in einer URL, einem Pfad oder Code und ist deshalb zunächst aus."),
    "contains-digits": ("Zahl geändert", "Ändert eine Zahl oder Typenbezeichnung und ist deshalb zunächst aus."),
}
_KINDS = {
    "case": _REASONS["capitalization"],
    "punctuation": _REASONS["punctuation"],
    "typo": ("Tippfehler", "Tippfehler berichtigt."),
    "rewrite": (
        "Umformulierung",
        "Ändert die Wortwahl und ist deshalb zunächst aus. Nur einschalten, wenn der Sinn stimmt.",
    ),
}


def hunk_label(h: Hunk) -> str:
    return (_REASONS.get(h.reason) or _KINDS.get(h.kind) or (h.kind, ""))[0]


def hunk_explanation(h: Hunk) -> str:
    return (_REASONS.get(h.reason) or _KINDS.get(h.kind) or ("", ""))[1]


@dataclass(frozen=True)
class ErrorText:
    title: str
    body: str
    command: str = ""
    show_detail: bool = False  # also show the technical message


_ERRORS = {
    "off": ErrorText(
        "Die Schreibprüfung ist ausgeschaltet",
        "Einschalten im Terminal:",
        "proofread-llm-on",
    ),
    "downloading": ErrorText(
        "Das Sprachmodell wird noch heruntergeladen",
        "Danach startet die Schreibprüfung von selbst. Fortschritt ansehen:",
        "proofread-llm-status",
        show_detail=True,
    ),
    "weights-missing": ErrorText(
        "Das Sprachmodell fehlt noch",
        "Der Download beginnt, sobald eine Internetverbindung besteht. Status ansehen:",
        "proofread-llm-status",
    ),
    "not-set-up": ErrorText(
        "Die Schreibprüfung ist noch nicht eingerichtet",
        "Server und Tastenkürzel einrichten, im Terminal:",
        "proofread setup",
    ),
    "not-ready": ErrorText(
        "Das Sprachmodell ist noch nicht bereit",
        "Der Server startet erst, wenn sein Modell vollständig da ist.",
        show_detail=True,
    ),
    "model-missing": ErrorText(
        "Der Server kennt dieses Sprachmodell nicht",
        "Den Modellnamen in config.json prüfen oder das Modell auf dem Server laden.",
        show_detail=True,
    ),
    "starting": ErrorText(
        "Das Sprachmodell startet noch",
        "Bitte gleich noch einmal versuchen.",
    ),
    "down": ErrorText(
        "Die Schreibprüfung läuft nicht",
        "Der lokale Server antwortet nicht. Status ansehen:",
        "proofread-llm-status",
        show_detail=True,
    ),
    "foreign": ErrorText(
        "Auf dem Port der Schreibprüfung läuft ein fremdes Programm",
        "Dein Text wurde nicht gesendet. Status des Servers ansehen:",
        "proofread-llm-status",
        show_detail=True,
    ),
    "unreachable": ErrorText(
        "Der Server antwortet nicht",
        "Läuft er, und stimmt die Adresse in config.json? Alle Server prüfen:",
        "proofread --check-health",
        show_detail=True,
    ),
    "auth": ErrorText(
        "Kein Zugriff auf den Server",
        "Den API-Key in config.json prüfen. Nach der ersten Einrichtung unter NixOS einmal ab- und "
        "wieder anmelden, damit die neue Gruppe gilt.",
        show_detail=True,
    ),
    "timeout": ErrorText(
        "Das Sprachmodell antwortet nicht mehr",
        "Noch einmal versuchen oder einen kürzeren Text markieren.",
        show_detail=True,
    ),
    "too-long": ErrorText(
        "Der Text ist zu lang für eine Antwort",
        "Bitte einen kürzeren Abschnitt markieren.",
    ),
}
_GENERIC_ERROR = ErrorText(
    "Die Prüfung hat nicht geklappt",
    "Dein Text ist unverändert. Bitte noch einmal versuchen.",
    show_detail=True,
)


def error_text(exc: BaseException) -> ErrorText:
    if isinstance(exc, ProofreadClientError):
        text = _ERRORS.get(exc.kind, _GENERIC_ERROR)
        return replace(text, command=exc.command) if exc.command else text
    return _GENERIC_ERROR
