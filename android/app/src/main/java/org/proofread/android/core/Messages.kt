package org.proofread.android.core

/** Reasons with their own wording. All others are described by the kind of the edit. */
private val REASONS = setOf(
    "capitalization", "punctuation", "whitespace", "umlaut/eszett", "transposition", "compound-join",
    "word-split", "doubled-word", "hyphenation", "apostrophe", "newline-change", "protected",
    "contains-digits", "negation", "real-word-swap", "moved-word", "inflection",
)

/** What an edit is, the same in every language: for example "rewrite" or "umlaut/eszett". */
fun hunkCategory(hunk: Hunk): String = if (hunk.reason in REASONS) {
    hunk.reason
} else {
    when (hunk.kind) {
        HunkKind.CASE -> "capitalization"
        HunkKind.PUNCTUATION -> "punctuation"
        HunkKind.TYPO -> "typo"
        HunkKind.GRAMMAR -> "grammar"
        HunkKind.REWRITE -> "rewrite"
    }
}

// What DiffGuard.kt and ProofreadClient.kt warn about, always in German, line by line.
private val WARNINGS_EN = listOf(
    Regex("^Leere Antwort vom Modell.*$") to { _: MatchResult -> "The model returned an empty answer." },
    Regex("^Modellantwort weicht stark.*$") to
        { _: MatchResult -> "The answer has a very different length, so all changes start switched off." },
    Regex("^Modell hat große Teile umformuliert.*$") to
        { _: MatchResult -> "The model reworded large parts. Rewordings start switched off." },
    Regex("""^Nicht alles geprüft: (\d+) von (\d+) Absätzen sind unverändert \((.*)\)$""") to { m: MatchResult ->
        "Not everything was checked: ${m.groupValues[1]} of ${m.groupValues[2]} paragraphs are unchanged " +
            "(${m.groupValues[3]})"
    },
)

/** The warning of a plan in the language of the UI. Unknown ones stay as they are. */
fun warningText(warning: String, german: Boolean): String =
    if (german) {
        warning
    } else {
        warning.lines().joinToString("\n") { line ->
            WARNINGS_EN.firstNotNullOfOrNull { (pattern, english) -> pattern.find(line)?.let(english) } ?: line
        }
    }
