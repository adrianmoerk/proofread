package org.proofread.android.ui

import android.content.res.Resources
import androidx.annotation.StringRes
import org.proofread.android.R
import org.proofread.android.core.ErrorKind
import org.proofread.android.core.Hunk
import org.proofread.android.core.Phase
import org.proofread.android.core.Progress
import org.proofread.android.core.ReviewCounts
import org.proofread.android.core.hunkCategory
import org.proofread.android.core.visibleWhitespace

/* What the review says, with the same wording as the popup on the desktop. */

private class CategoryText(@StringRes val label: Int, @StringRes val explanation: Int)

private val CATEGORIES = mapOf(
    "capitalization" to CategoryText(R.string.reason_capitalization_label, R.string.reason_capitalization_text),
    "punctuation" to CategoryText(R.string.reason_punctuation_label, R.string.reason_punctuation_text),
    "whitespace" to CategoryText(R.string.reason_whitespace_label, R.string.reason_whitespace_text),
    "umlaut/eszett" to CategoryText(R.string.reason_umlaut_eszett_label, R.string.reason_umlaut_eszett_text),
    "transposition" to CategoryText(R.string.reason_transposition_label, R.string.reason_transposition_text),
    "compound-join" to CategoryText(R.string.reason_compound_join_label, R.string.reason_compound_join_text),
    "word-split" to CategoryText(R.string.reason_word_split_label, R.string.reason_word_split_text),
    "doubled-word" to CategoryText(R.string.reason_doubled_word_label, R.string.reason_doubled_word_text),
    "hyphenation" to CategoryText(R.string.reason_hyphenation_label, R.string.reason_hyphenation_text),
    "apostrophe" to CategoryText(R.string.reason_apostrophe_label, R.string.reason_apostrophe_text),
    "newline-change" to CategoryText(R.string.reason_newline_change_label, R.string.reason_newline_change_text),
    "protected" to CategoryText(R.string.reason_protected_label, R.string.reason_protected_text),
    "contains-digits" to CategoryText(R.string.reason_contains_digits_label, R.string.reason_contains_digits_text),
    "negation" to CategoryText(R.string.reason_negation_label, R.string.reason_negation_text),
    "real-word-swap" to CategoryText(R.string.reason_real_word_swap_label, R.string.reason_real_word_swap_text),
    "moved-word" to CategoryText(R.string.reason_moved_word_label, R.string.reason_moved_word_text),
    "inflection" to CategoryText(R.string.reason_inflection_label, R.string.reason_inflection_text),
    "typo" to CategoryText(R.string.kind_typo_label, R.string.kind_typo_text),
    "grammar" to CategoryText(R.string.kind_grammar_label, R.string.kind_grammar_text),
    "rewrite" to CategoryText(R.string.kind_rewrite_label, R.string.kind_rewrite_text),
)

fun Resources.hunkLabel(hunk: Hunk): String = getString(CATEGORIES.getValue(hunkCategory(hunk)).label)

fun Resources.hunkExplanation(hunk: Hunk): String = getString(CATEGORIES.getValue(hunkCategory(hunk)).explanation)

private fun Resources.visibleToken(text: String): String = when {
    text == "\n" -> getString(R.string.hunk_newline)
    text == "\n\n" -> getString(R.string.hunk_blank_line)
    text.isNotEmpty() && text.isBlank() && '\n' !in text ->
        getString(R.string.hunk_spaces, "␣".repeat(text.length))
    else -> visibleWhitespace(text)
}

private val WHITESPACE = Regex("\\s+")

/** What the list of changes shows as (before, after). */
fun Resources.hunkParts(hunk: Hunk): Pair<String, String> {
    val wordBefore = hunk.contextBefore.trim().split(WHITESPACE).last()
    val wordAfter = hunk.contextAfter.trim().split(WHITESPACE).first()
    return when {
        hunk.origText.isEmpty() -> {
            val anchor = wordBefore.ifEmpty { "…" }
            anchor to anchor + visibleToken(hunk.newText)
        }
        hunk.newText.isEmpty() -> visibleToken(hunk.origText) to getString(R.string.hunk_removed)
        hunk.origText.isBlank() && hunk.newText == "-" && wordBefore.isNotEmpty() && wordAfter.isNotEmpty() ->
            "$wordBefore $wordAfter" to "$wordBefore-$wordAfter"
        else -> visibleToken(hunk.origText) to visibleToken(hunk.newText)
    }
}

fun Resources.countText(counts: ReviewCounts): String = when {
    counts.total == 1 -> getString(if (counts.enabled == 1) R.string.count_one_on else R.string.count_one_off)
    counts.enabled == counts.total -> getString(R.string.count_all, counts.total)
    else -> getString(R.string.count_some, counts.enabled, counts.total)
}

/** (what is still off, the button to turn it on). */
fun Resources.heldBackText(heldBack: List<Hunk>): Pair<String, String> {
    // The two ends of a moved word are one change.
    val seen = mutableSetOf<Int>()
    val hunks = heldBack.filter { it.group == null || seen.add(it.group) }
    return when {
        hunks.any { hunkCategory(it) != "rewrite" } -> {
            val kinds = hunks.groupingBy { hunkLabel(it) }.eachCount().entries
                .joinToString { (label, count) -> "$count× $label" }
            getString(R.string.held_back_mixed, kinds) to getString(R.string.held_back_mixed_button)
        }
        hunks.size == 1 -> getString(R.string.held_back_one) to getString(R.string.held_back_one_button)
        else -> getString(R.string.held_back_many, hunks.size) to getString(R.string.held_back_many_button)
    }
}

fun Resources.applyText(enabled: Int, copies: Boolean): String = when {
    enabled == 0 -> getString(R.string.apply_none)
    copies -> getString(R.string.apply_copy)
    enabled == 1 -> getString(R.string.apply_one)
    else -> getString(R.string.apply_many, enabled)
}

/** Status line, and the position of the bar (null: not known yet) while the model works. */
fun Resources.progressText(progress: Progress, seconds: Int): Pair<String, Float?> {
    val starting = progress.phase == Phase.STARTING
    val label = getString(if (starting) R.string.loading_starting else R.string.loading_checking)
    // Reading is the shorter part; writing repeats about as much text as was sent.
    val position = when (progress.phase) {
        Phase.READING -> progress.fraction * 0.2
        Phase.WRITING -> minOf(0.98, 0.2 + progress.fraction * 0.8)
        else -> null
    }
    return Pair(
        if (seconds >= 2) getString(R.string.loading_seconds, label, seconds) else label,
        position?.toFloat(),
    )
}

/** (title, what to do about it). */
fun Resources.errorText(kind: ErrorKind): Pair<String, String> {
    val (title, body) = when (kind) {
        ErrorKind.NOT_SET_UP -> R.string.error_not_set_up_title to R.string.error_not_set_up_body
        ErrorKind.BAD_URL -> R.string.error_bad_url_title to R.string.error_bad_url_body
        ErrorKind.UNREACHABLE -> R.string.error_unreachable_title to R.string.error_unreachable_body
        ErrorKind.AUTH -> R.string.error_auth_title to R.string.error_auth_body
        ErrorKind.TIMEOUT -> R.string.error_timeout_title to R.string.error_timeout_body
        ErrorKind.TOO_LONG -> R.string.error_too_long_title to R.string.error_too_long_body
        ErrorKind.MODEL_MISSING -> R.string.error_model_missing_title to R.string.error_model_missing_body
        ErrorKind.STARTING -> R.string.error_starting_title to R.string.error_starting_body
        ErrorKind.GENERIC, ErrorKind.CANCELLED -> R.string.error_generic_title to R.string.error_generic_body
    }
    return getString(title) to getString(body)
}

private val GEMMA = Regex("gemma-?(\\d+)[-:](e?\\d+b)")

/** "gemma-4-e2b" and Ollama's "gemma4:e2b" become "Gemma 4 E2B"; other names stay. */
fun formatModel(model: String): String {
    val (version, size) = GEMMA.matchEntire(model.lowercase())?.destructured
        ?: return model.substringAfterLast('/').take(32)
    return "Gemma $version ${size.uppercase()}"
}
