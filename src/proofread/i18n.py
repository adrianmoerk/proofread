"""The popup's words in German and English.

`t("key", name=value)` looks a text up in the language that `set_language` chose. Until
then it is German, which is also what the command line programs speak.
"""

from __future__ import annotations

import os
from typing import Mapping

LANGUAGES = ("de", "en")
UI_LANGUAGES = ("auto", *LANGUAGES)
DEFAULT_LANGUAGE = "de"

_DE = {
    # window
    "app.title": "Schreibprüfung",
    "clean.title": "Alles korrekt",
    "clean.body": "Es gibt nichts zu ändern.",
    "clean.format.title": "Keine neuen Absätze",
    "clean.format.body": "Der Text ist kurz oder schon gut gegliedert. Rechtschreibung wurde nicht geprüft.",
    "loading.starting": "Das Sprachmodell startet …",
    "loading.checking": "Dein Text wird geprüft …",
    "loading.queued": "Wird übernommen…",
    "loading.queue_hint": "übernehmen, sobald fertig",
    # buttons
    "button.cancel": "Abbrechen",
    "button.close": "Schließen",
    "button.retry": "Noch einmal",
    "button.undo": "Rückgängig",
    "button.format.tooltip": "Den Text in Absätze gliedern. Die Wörter bleiben, wie sie sind.",
    "button.safe": "Alle sicheren",
    "button.safe.tooltip": "Alle unbedenklichen Änderungen einschalten",
    "button.rewrites.tooltip": (
        "Schaltet alle ein, die hier noch aus sind. Geschützte Stellen wie URLs und Code bleiben aus."
    ),
    "apply.none": "Nichts ändern",
    "apply.copy": "Korrigierten Text kopieren",
    "apply.one": "1 Änderung übernehmen",
    "apply.many": "{count} Änderungen übernehmen",
    # presets
    "preset.de-en": "DE+EN",
    "preset.de": "DE",
    "preset.en": "EN",
    "preset.de-en.tooltip": "Als Deutsch mit englischen Fachwörtern prüfen",
    "preset.de.tooltip": "Als Deutsch prüfen",
    "preset.en.tooltip": "Als Englisch prüfen",
    "endpoint.tooltip": "Mit einem anderen Sprachmodell prüfen",
    # shortcuts
    "key.space": "Leertaste",
    "hint.select": "wählen",
    "hint.toggle": "ein/aus",
    "hint.held_back": "nächste, die aus ist",
    "hint.edit": "bearbeiten",
    "hint.ignore": "Wort ignorieren",
    "hint.rerun": "neu prüfen",
    "hint.format": "Absätze",
    # review
    "review.changes": "Änderungen",
    "review.no_changes": "Keine Änderungen",
    "review.result": "So sieht dein Text danach aus",
    "review.comparison": "Das ändert sich",
    "mode.output": "Ergebnis",
    "mode.diff": "Vergleich",
    "mode.plain": "Nur Text",
    "count.one_on": "1 Änderung ausgewählt",
    "count.one_off": "1 Änderung, nicht ausgewählt",
    "count.all": "Alle {total} Änderungen ausgewählt",
    "count.some": "{enabled} von {total} Änderungen ausgewählt",
    "held_back.one": "1 Umformulierung ist noch aus",
    "held_back.one.button": "Umformulierung einschalten",
    "held_back.many": "{count} Umformulierungen sind noch aus",
    "held_back.many.button": "Umformulierungen einschalten",
    "held_back.mixed": "Noch aus: {kinds}",
    "held_back.mixed.button": "Alle einschalten",
    # one change
    "hunk.off": "{label} · aus",
    "hunk.used": "Wird übernommen.",
    "hunk.unused": "Wird nicht übernommen.",
    "hunk.removed": "(entfernt)",
    "hunk.newline": "↵ Zeilenumbruch",
    "hunk.blank_line": "↵↵ Leerzeile",
    "hunk.spaces": "{marks} Leerzeichen",
    # personal dictionary
    "dictionary.added": "Wort ignoriert",
    "dictionary.no_word": "Kein Wort zum Ignorieren",
    "dictionary.failed": "Wörterbuch nicht gespeichert",
    # what an edit is, and why it is on or off
    "reason.capitalization.label": "Groß-/Kleinschreibung",
    "reason.capitalization.text": "Groß- oder Kleinschreibung berichtigt.",
    "reason.punctuation.label": "Zeichensetzung",
    "reason.punctuation.text": "Satzzeichen ergänzt, geändert oder entfernt.",
    "reason.whitespace.label": "Leerzeichen",
    "reason.whitespace.text": "Überflüssige Leerzeichen entfernt.",
    "reason.umlaut/eszett.label": "Umlaut/ß",
    "reason.umlaut/eszett.text": "Umlaut oder ß eingesetzt.",
    "reason.transposition.label": "Tippfehler",
    "reason.transposition.text": "Vertauschte Buchstaben berichtigt.",
    "reason.compound-join.label": "Zusammenschreibung",
    "reason.compound-join.text": "Zusammengesetztes Wort zusammengeschrieben.",
    "reason.word-split.label": "Getrenntschreibung",
    "reason.word-split.text": "Zwei Wörter getrennt geschrieben.",
    "reason.doubled-word.label": "Doppeltes Wort",
    "reason.doubled-word.text": "Versehentlich doppeltes Wort entfernt.",
    "reason.hyphenation.label": "Bindestrich",
    "reason.hyphenation.text": "Bindestrich ergänzt.",
    "reason.apostrophe.label": "Apostroph",
    "reason.apostrophe.text": "Apostroph eingesetzt.",
    "reason.newline-change.label": "Zeilenumbruch",
    "reason.newline-change.text": "Ändert die Zeilenaufteilung und ist deshalb zunächst aus.",
    "reason.paragraph-break.label": "Absatz",
    "reason.paragraph-break.text": "Beginnt hier einen neuen Absatz. Die Wörter bleiben, wie sie sind.",
    "reason.protected.label": "Geschützt",
    "reason.protected.text": "Steht in einer URL, einem Pfad oder Code und ist deshalb zunächst aus.",
    "reason.contains-digits.label": "Zahl geändert",
    "reason.contains-digits.text": "Ändert eine Zahl oder Typenbezeichnung und ist deshalb zunächst aus.",
    "reason.negation.label": "Verneinung",
    "reason.negation.text": "Kann den Sinn ins Gegenteil verkehren und ist deshalb zunächst aus.",
    "reason.real-word-swap.label": "Anderes Wort",
    "reason.real-word-swap.text": (
        "Beide Wörter gibt es, deshalb zunächst aus. Nur einschalten, wenn das neue gemeint war."
    ),
    "reason.moved-word.label": "Wort verschoben",
    "reason.moved-word.text": "Ändert die Wortstellung und ist deshalb zunächst aus.",
    "reason.inflection.label": "Wortform",
    "reason.inflection.text": "Ändert Fall oder Geschlecht, etwa „der“ zu „den“, und ist deshalb zunächst aus.",
    "kind.typo.label": "Tippfehler",
    "kind.typo.text": "Tippfehler berichtigt.",
    "kind.grammar.label": "Grammatik",
    "kind.grammar.text": "Ändert die Grammatik des Satzes und ist deshalb zunächst aus.",
    "kind.rewrite.label": "Umformulierung",
    "kind.rewrite.text": (
        "Ändert die Wortwahl und ist deshalb zunächst aus. Nur einschalten, wenn der Sinn stimmt."
    ),
    # errors
    "error.off.title": "Die Schreibprüfung ist ausgeschaltet",
    "error.off.body": "Einschalten im Terminal:",
    "error.downloading.title": "Das Sprachmodell wird noch heruntergeladen",
    "error.downloading.body": "Danach startet die Schreibprüfung von selbst. Fortschritt ansehen:",
    "error.weights-missing.title": "Das Sprachmodell fehlt noch",
    "error.weights-missing.body": (
        "Der Download beginnt, sobald eine Internetverbindung besteht. Status ansehen:"
    ),
    "error.not-set-up.title": "Die Schreibprüfung ist noch nicht eingerichtet",
    "error.not-set-up.body": "Server und Tastenkürzel einrichten, im Terminal:",
    "error.not-ready.title": "Das Sprachmodell ist noch nicht bereit",
    "error.not-ready.body": "Der Server startet erst, wenn sein Modell vollständig da ist.",
    "error.model-missing.title": "Der Server kennt dieses Sprachmodell nicht",
    "error.model-missing.body": "Den Modellnamen in config.json prüfen oder das Modell auf dem Server laden.",
    "error.starting.title": "Das Sprachmodell startet noch",
    "error.starting.body": "Bitte gleich noch einmal versuchen.",
    "error.down.title": "Die Schreibprüfung läuft nicht",
    "error.down.body": "Der lokale Server antwortet nicht. Status ansehen:",
    "error.foreign.title": "Auf dem Port der Schreibprüfung läuft ein fremdes Programm",
    "error.foreign.body": "Dein Text wurde nicht gesendet. Status des Servers ansehen:",
    "error.unreachable.title": "Der Server antwortet nicht",
    "error.unreachable.body": "Läuft er, und stimmt die Adresse in config.json? Alle Server prüfen:",
    "error.auth.title": "Kein Zugriff auf den Server",
    "error.auth.body": (
        "Den API-Key in config.json prüfen. Nach der ersten Einrichtung unter NixOS einmal ab- und "
        "wieder anmelden, damit die neue Gruppe gilt."
    ),
    "error.timeout.title": "Das Sprachmodell antwortet nicht mehr",
    "error.timeout.body": "Noch einmal versuchen oder einen kürzeren Text markieren.",
    "error.too-long.title": "Der Text ist zu lang für eine Antwort",
    "error.too-long.body": "Bitte einen kürzeren Abschnitt markieren.",
    "error.generic.title": "Die Prüfung hat nicht geklappt",
    "error.generic.body": "Dein Text ist unverändert. Bitte noch einmal versuchen.",
}

_EN = {
    # window
    "app.title": "Proofreading",
    "clean.title": "All correct",
    "clean.body": "There is nothing to change.",
    "clean.format.title": "No new paragraphs",
    "clean.format.body": "The text is short or already well structured. Spelling was not checked.",
    "loading.starting": "The language model is starting …",
    "loading.checking": "Checking your text …",
    "loading.queued": "Will apply…",
    "loading.queue_hint": "apply when ready",
    # buttons
    "button.cancel": "Cancel",
    "button.close": "Close",
    "button.retry": "Try again",
    "button.undo": "Undo",
    "button.format.tooltip": "Split the text into paragraphs. The words stay as they are.",
    "button.safe": "All safe ones",
    "button.safe.tooltip": "Turn on all changes that are safe",
    "button.rewrites.tooltip": (
        "Turns on everything that is still off here. Protected parts such as URLs and code stay off."
    ),
    "apply.none": "Change nothing",
    "apply.copy": "Copy corrected text",
    "apply.one": "Apply 1 change",
    "apply.many": "Apply {count} changes",
    # presets
    "preset.de-en": "DE+EN",
    "preset.de": "DE",
    "preset.en": "EN",
    "preset.de-en.tooltip": "Check as German with English technical terms",
    "preset.de.tooltip": "Check as German",
    "preset.en.tooltip": "Check as English",
    "endpoint.tooltip": "Check with another language model",
    # shortcuts
    "key.space": "Space",
    "hint.select": "select",
    "hint.toggle": "on/off",
    "hint.held_back": "next one that is off",
    "hint.edit": "edit",
    "hint.ignore": "ignore word",
    "hint.rerun": "check again",
    "hint.format": "paragraphs",
    # review
    "review.changes": "Changes",
    "review.no_changes": "No changes",
    "review.result": "Your text afterwards",
    "review.comparison": "What changes",
    "mode.output": "Result",
    "mode.diff": "Compare",
    "mode.plain": "Text only",
    "count.one_on": "1 change selected",
    "count.one_off": "1 change, not selected",
    "count.all": "All {total} changes selected",
    "count.some": "{enabled} of {total} changes selected",
    "held_back.one": "1 rewording is still off",
    "held_back.one.button": "Turn on rewording",
    "held_back.many": "{count} rewordings are still off",
    "held_back.many.button": "Turn on rewordings",
    "held_back.mixed": "Still off: {kinds}",
    "held_back.mixed.button": "Turn all on",
    # one change
    "hunk.off": "{label} · off",
    "hunk.used": "Will be applied.",
    "hunk.unused": "Will not be applied.",
    "hunk.removed": "(removed)",
    "hunk.newline": "↵ line break",
    "hunk.blank_line": "↵↵ blank line",
    "hunk.spaces": "{marks} space",
    # personal dictionary
    "dictionary.added": "Word ignored",
    "dictionary.no_word": "No word to ignore",
    "dictionary.failed": "Dictionary not saved",
    # what an edit is, and why it is on or off
    "reason.capitalization.label": "Capitalization",
    "reason.capitalization.text": "Corrected upper or lower case.",
    "reason.punctuation.label": "Punctuation",
    "reason.punctuation.text": "Added, changed or removed punctuation.",
    "reason.whitespace.label": "Spaces",
    "reason.whitespace.text": "Removed extra spaces.",
    "reason.umlaut/eszett.label": "Umlaut/ß",
    "reason.umlaut/eszett.text": "Put in an umlaut or ß.",
    "reason.transposition.label": "Typo",
    "reason.transposition.text": "Corrected swapped letters.",
    "reason.compound-join.label": "Compound word",
    "reason.compound-join.text": "Joined a compound word.",
    "reason.word-split.label": "Separate words",
    "reason.word-split.text": "Wrote two words separately.",
    "reason.doubled-word.label": "Repeated word",
    "reason.doubled-word.text": "Removed a word that was there twice.",
    "reason.hyphenation.label": "Hyphen",
    "reason.hyphenation.text": "Added a hyphen.",
    "reason.apostrophe.label": "Apostrophe",
    "reason.apostrophe.text": "Added an apostrophe.",
    "reason.newline-change.label": "Line break",
    "reason.newline-change.text": "Changes the line layout, so it starts switched off.",
    "reason.paragraph-break.label": "Paragraph",
    "reason.paragraph-break.text": "Starts a new paragraph here. The words stay as they are.",
    "reason.protected.label": "Protected",
    "reason.protected.text": "Is part of a URL, path or code, so it starts switched off.",
    "reason.contains-digits.label": "Number changed",
    "reason.contains-digits.text": "Changes a number or model name, so it starts switched off.",
    "reason.negation.label": "Negation",
    "reason.negation.text": "Could turn the meaning into its opposite, so it starts switched off.",
    "reason.real-word-swap.label": "Different word",
    "reason.real-word-swap.text": (
        "Both words exist, so it starts switched off. Only turn it on if you meant the new one."
    ),
    "reason.moved-word.label": "Word moved",
    "reason.moved-word.text": "Changes the word order, so it starts switched off.",
    "reason.inflection.label": "Word form",
    "reason.inflection.text": "Changes the case or gender, such as “der” to “den”, so it starts switched off.",
    "kind.typo.label": "Typo",
    "kind.typo.text": "Corrected a typo.",
    "kind.grammar.label": "Grammar",
    "kind.grammar.text": "Changes the grammar of the sentence, so it starts switched off.",
    "kind.rewrite.label": "Rewording",
    "kind.rewrite.text": "Changes the wording, so it starts switched off. Only turn it on if the meaning is right.",
    # errors
    "error.off.title": "Proofreading is switched off",
    "error.off.body": "Switch it on in a terminal:",
    "error.downloading.title": "The language model is still downloading",
    "error.downloading.body": "Proofreading starts by itself afterwards. See the progress:",
    "error.weights-missing.title": "The language model is still missing",
    "error.weights-missing.body": "The download begins once there is an internet connection. See the status:",
    "error.not-set-up.title": "Proofreading is not set up yet",
    "error.not-set-up.body": "Set up a server and shortcuts, in a terminal:",
    "error.not-ready.title": "The language model is not ready yet",
    "error.not-ready.body": "The server only starts once its model is complete.",
    "error.model-missing.title": "The server doesn't know this language model",
    "error.model-missing.body": "Check the model name in config.json, or load the model on the server.",
    "error.starting.title": "The language model is still starting",
    "error.starting.body": "Please try again in a moment.",
    "error.down.title": "Proofreading is not running",
    "error.down.body": "The local server doesn't answer. See the status:",
    "error.foreign.title": "Another program is using the proofreading port",
    "error.foreign.body": "Your text was not sent. See the status of the server:",
    "error.unreachable.title": "The server doesn't answer",
    "error.unreachable.body": "Is it running, and is the address in config.json right? Check all servers:",
    "error.auth.title": "No access to the server",
    "error.auth.body": (
        "Check the API key in config.json. After the first setup on NixOS, log out and in again once, "
        "so that the new group counts."
    ),
    "error.timeout.title": "The language model stopped answering",
    "error.timeout.body": "Try again, or select a shorter text.",
    "error.too-long.title": "The text is too long for one answer",
    "error.too-long.body": "Please select a shorter passage.",
    "error.generic.title": "The check didn't work",
    "error.generic.body": "Your text is unchanged. Please try again.",
}

CATALOG: dict[str, dict[str, str]] = {"de": _DE, "en": _EN}
_language = DEFAULT_LANGUAGE


def resolve_language(ui_language: str = "auto", env: Mapping[str, str] | None = None) -> str:
    """Turn the `ui_language` setting into "de" or "en"; "auto" asks the locale."""
    if ui_language in LANGUAGES:
        return ui_language
    env = os.environ if env is None else env
    # The first one that is set counts, as in every other program.
    locale = next((env[name] for name in ("LC_ALL", "LC_MESSAGES", "LANG") if env.get(name)), "")
    code = locale.lower()[:2]
    return code if code in LANGUAGES else DEFAULT_LANGUAGE


def set_language(ui_language: str) -> str:
    """Choose the language for every later `t()`, and return it."""
    global _language
    _language = resolve_language(ui_language)
    return _language


def language() -> str:
    return _language


def t(key: str, **values: object) -> str:
    text = CATALOG[_language].get(key) or CATALOG[DEFAULT_LANGUAGE][key]
    return text.format(**values) if values else text
