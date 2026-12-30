package org.proofread.android.core

import java.util.Locale

/*
 * Token-level diff and safety guard, ported from src/proofread/diff_guard.py. Keep both in
 * step: the function names are the same, so a change there is easy to find here.
 */

enum class HunkKind { CASE, PUNCTUATION, TYPO, GRAMMAR, REWRITE }

/** One reviewable edit of the original text. */
data class Hunk(
    val id: Int,
    val origStart: Int,
    val origEnd: Int,
    val origText: String,
    val newText: String,
    val kind: HunkKind,
    val reason: String = "",
    val enabled: Boolean,
    val contextBefore: String = "",
    val contextAfter: String = "",
    /** Hunks that only make sense together, like the two ends of a moved word. */
    val group: Int? = null,
)

data class ProofreadPlan(
    val original: String,
    val modelOutput: String,
    val hunks: List<Hunk>,
    val suspicious: Boolean = false,
    /** In German, as in Python. [warningText] translates it. */
    val warning: String = "",
) {
    val hasChanges: Boolean get() = hunks.isNotEmpty()

    fun apply(): String = applyHunks(original, hunks)
}

internal enum class TokenKind { WORD, SPACE, NEWLINE, PUNCT }

internal data class Token(val kind: TokenKind, val text: String, val start: Int, val end: Int)

internal enum class SpanTag { PROTECTED, URL, CAMEL }

internal data class Span(val start: Int, val end: Int, val tag: SpanTag)

private class RawEdit(val start: Int, val end: Int, val origText: String, val newText: String)

private class Verdict(val kind: HunkKind, val enabled: Boolean, val reason: String)

private val PUNCT_CHARS = ".,?!:;„“”\"'‚‘’()[]{}–—-…/\\".toSet()

// "gut.ich" is a missing space after a sentence, "foo.bar" is a name.
private const val NOT_AFTER_DOT =
    "ich|du|er|sie|es|wir|ihr|man|der|die|das|den|dem|ein|eine|und|oder|aber|also|dann|danach|wenn|weil|" +
        "dass|ob|wie|was|wer|wo|wann|warum|kannst|kann|bitte|danke|hallo|ja|nein|nicht|noch|mal|jetzt|heute|" +
        "morgen|leider|vielleicht|the|we|you|they|he|she|this|that|there|and|but|or|so|then|if|when|what|" +
        "how|why|please|thanks|can|could|now|not|no|yes|my|your|our"
private const val FILE_EXTENSIONS =
    "md|txt|rst|log|json5?|jsonl|toml|ya?ml|ini|cfg|conf|env|lock|xml|csv|tsv|sql|db|sqlite|" +
        "py|pyi|ipynb|jsx?|tsx?|mjs|cjs|html?|s?css|vue|svelte|rs|go|java|kt|swift|rb|php|lua|nix|cpp|hpp|cs|" +
        "sh|bash|zsh|fish|ps1|bat|exe|msi|dll|so|deb|rpm|apk|iso|img|zip|tar|t?gz|xz|7z|jar|" +
        "pdf|docx?|xlsx?|pptx?|odt|ods|epub|png|jpe?g|gif|webp|svg|ico|mp[34]|mkv|wav|flac|ogg|webm|gguf|service"

/** URLs, emails, code, paths, flags, signed numbers, file names and technical identifiers. */
private val PROTECTED_PATTERNS: List<Pair<SpanTag, Regex>> = run {
    val w = WORD_CLASS
    val s = SPACE_CLASS
    listOf(
        SpanTag.PROTECTED to Regex("""```[\s\S]*?```"""),
        SpanTag.PROTECTED to Regex("""`[^`\n]+`"""),
        SpanTag.URL to Regex("""https?://[^$s<>()]+"""),
        SpanTag.URL to Regex("""${EDGE}www\.[^$s<>()]+"""),
        SpanTag.PROTECTED to Regex("""$EDGE[$w.+\-]+@[$w\-]+\.[$w.\-]+$EDGE"""),
        SpanTag.PROTECTED to Regex("""(?<![$w.])(?:~/|/|\./|\.\./)[$w./~\-]+"""),
        SpanTag.PROTECTED to Regex("""(?<![$w])--?[A-Za-z][A-Za-z0-9_\-]*"""),
        SpanTag.PROTECTED to Regex("""$EDGE[A-Za-z0-9]+_[A-Za-z0-9_]+$EDGE"""),
        SpanTag.CAMEL to Regex("""$EDGE[a-z]+[A-Z][A-Za-z0-9]*$EDGE"""),
        SpanTag.PROTECTED to Regex("""${EDGE}0x[0-9a-fA-F]+$EDGE"""),
        SpanTag.PROTECTED to
            Regex("""${EDGE}v?\p{Nd}+\.\p{Nd}+(?:\.\p{Nd}+)*(?:-[A-Za-z0-9.\-]+)?$EDGE"""),
        // "-5", but not the full stop or comma after it.
        SpanTag.PROTECTED to Regex("""(?<![$w])[\-+−–]\p{Nd}+(?:[.,]\p{Nd}+)*"""),
        SpanTag.PROTECTED to Regex(
            """(?<![$w.\-])[$w\-]+(?:\.[$w\-]+)*\.(?:$FILE_EXTENSIONS)$EDGE""",
            RegexOption.IGNORE_CASE,
        ),
        SpanTag.PROTECTED to Regex("""(?<![$w.\-])[$w]{2,}\.[ch]$EDGE"""),
        // Two letters or more on both sides, so "z.b." can still become "z. B.".
        SpanTag.PROTECTED to
            Regex("""(?<![$w.])[A-Za-z_][$w]+(?:\.(?!(?:$NOT_AFTER_DOT)$EDGE)[a-z_][$w]+)+$EDGE"""),
    )
}

// Full stops and quotes after a URL belong to the sentence.
private val AFTER_URL = ".,;:!?\"'“”‘’".toSet()

// Names that start with a small letter on purpose.
private val LOWERCASE_BRAND = Regex("^(?:[a-z][A-Z]|macOS)")

// "dont" -> "don't". An apostrophe before "s" only counts after these words, because
// elsewhere it may be wrong ("Omas" -> "Oma's") and is left to the user.
private val CONTRACTION_ENDINGS = setOf("t", "re", "ve", "ll", "d", "m")
private val BEFORE_APOSTROPHE_S =
    setOf("it", "that", "what", "there", "here", "who", "let", "he", "she", "how", "where", "when")

private const val VOWELS = "aeiouyäöü"
private const val GERMAN_SPECIAL = "äöüß"

private fun words(text: String): Set<String> = text.trim().split(Regex(" +")).toSet()

// Words of three letters where one more letter often changes the meaning or the tone.
private val PROTECTED_SHORT_WORDS = words(
    "hab geh seh sag hol leg ruf bau las nix ein der die das den dem des und mit von " +
        "auf aus bei für vor hat ist war bin bis wir ihr mir dir sie was wer wie wem wen " +
        "nur mal nie oft nun hin her weg als zum zur ins ans neu alt gut rot los eng nah " +
        "the and for not you are but all any can had has her his him how its let may new " +
        "now old one our out own put run say see set she too two use was way who why yes yet",
)

// Edits between these stay off: they change the grammar, and small models often get it wrong.
private val INFLECTIONS = listOf(
    "der die das den dem des",
    "ein eine einen einem einer eines",
    "kein keine keinen keinem keiner keines",
    "in im ins",
    "an am ans",
    "zu zum zur",
    "von vom",
    "bei beim",
).map(::words)

// One word that is always written as two. "sodass" is fine too, but so is the correction.
private val WORD_SPLITS = setOf(
    "gar nicht", "gar nichts", "gar kein", "gar keine", "gar keinen", "gar keinem", "gar keiner",
    "gar keines", "gar nie", "so dass", "zum beispiel", "vor allem", "wie viel", "wie viele", "auf einmal",
    "immer noch", "noch nicht", "darüber hinaus", "ein bisschen", "ein paar", "vielen dank",
    "guten morgen", "guten tag", "guten abend",
    "a lot", "a bit", "at least", "in fact", "as well", "of course", "in case", "each other", "no one",
    "thank you", "all right", "even though",
)

// These are correct twice in a row ("Leute, die die Tür ...", "that that") or repeated for emphasis.
private val FINE_TWICE =
    words("der die das den dem sie ihr that had sehr ganz viel so very really bla ha no nein ja yes")

private val NEGATIONS = words(
    "nicht nichts nie niemals niemand niemanden niemandem nirgends nirgendwo " +
        "ohne weder nein no not never nothing nobody none neither nor nowhere " +
        "without cannot dont doesnt didnt isnt arent wasnt werent hasnt havent " +
        "hadnt cant couldnt shouldnt wouldnt wont mustnt neednt aint",
)

// Real words one typo away from a negation. "nciht" -> "nicht" is a fix, "Licht" -> "nicht" is not.
private val NOT_A_MISSPELT_NEGATION = words(
    "licht sicht dicht nichte note knot ever either jemand jemanden jemandem " +
        "jemals irgendwo irgends wieder klein kleine kleinen kleinem kleiner kleines",
)
private val NEGATING_PREFIXES = listOf("un", "in", "im", "il", "ir", "dis", "non", "nicht", "miss")

// Pairs of real words that are typed wrong all the time.
private val COMMON_SWAPS: Set<Set<String>> = listOf(
    "das/dass", "seit/seid", "den/denn", "wen/wenn", "wieder/wider", "im/in", "dan/dann", "wan/wann",
    "fur/für", "uber/über", "hall/hallo", "leide/leider", "form/from",
    "dan/dank", "par/paar", "gemach/gemacht",
).map { it.split("/").toSet() }.toSet()

// Combining marks belong to the letter before them: "a" + U+0308 is "ä".
private const val MARKS = """\u0300-\u036f\u1ab0-\u1aff\u1dc0-\u1dff\u20d0-\u20ff\ufe20-\ufe2f"""
private val TOKEN_RE = Regex(
    """\r?\n|\r|[$INLINE_SPACE_CLASS]+|[\p{L}\p{N}][\p{L}\p{N}$MARKS]*|_|[^$SPACE_CLASS$WORD_CLASS]""",
)
private val CLUSTER_RE = Regex("""[\s\S][$MARKS]*""")
private val LINE_BREAK_RE = Regex("""\r\n|[\n\r\u000b\u000c\u0085\u2028\u2029]""")

// What makes a line part of a list: the indentation, quote marks and bullets, a number or letter
// ("1.", "1.2.", "1.)", "(a)", "ii)"), and a checkbox. "z. B." and "3.5" are no markers.
private val LINE_START_RE = Regex(
    """^[$INLINE_SPACE_CLASS\r]*(?=[^$SPACE_CLASS])""" +
        """((?:[>*+•‣◦▪▫●○■□·–—\-][$INLINE_SPACE_CLASS\r]*)*""" +
        """(?:(?:\p{Nd}{1,3}(?:\.\p{Nd}{1,3})*\.\)?|\(?(?:\p{Nd}{1,3}|[ivxIVX]{1,5}|[A-Za-z])\))""" +
        """[$INLINE_SPACE_CLASS\r]+)?""" +
        """(?:\[[ xX]\][$INLINE_SPACE_CLASS\r]*)?)""",
)

// Longer than any indentation and marker.
private const val LINE_START_REACH = 200
private val SENTENCE_BREAK_RE = Regex("""[\n\r\u2028\u2029]|[.!?…](?=[$SPACE_CLASS])""")
private val NEGATED_VERB_RE = Regex("""n?['’]t$EDGE""")

private const val MAX_COMPOUND_WORDS = 4

/** Losslessly split text into words, spaces, line breaks and punctuation. */
internal fun tokenize(text: String): List<Token> = TOKEN_RE.findAll(text).map { match ->
    val value = match.value
    val kind = when {
        value == "\n" || value == "\r\n" || value == "\r" -> TokenKind.NEWLINE
        value.isPyBlank() -> TokenKind.SPACE
        isAlnum(value.codePointAt(0)) -> TokenKind.WORD
        else -> TokenKind.PUNCT
    }
    Token(kind, value, match.range.first, match.range.last + 1)
}.toList()

/** Composed text, and for each of its positions the one in the original (null: the same). */
private fun nfcWithOffsets(text: String): Pair<String, List<Int>?> {
    if (nfc(text) == text) return text to null
    val composed = StringBuilder()
    val offsets = mutableListOf<Int>()
    for (match in CLUSTER_RE.findAll(text)) {
        val cluster = nfc(match.value)
        composed.append(cluster)
        repeat(cluster.length) { offsets += match.range.first }
    }
    offsets += text.length
    return composed.toString() to offsets
}

/** Sorted spans that must not be edited automatically. */
internal fun findProtectedSpans(text: String): List<Span> {
    val (composed, offsets) = nfcWithOffsets(text)
    val spans = mutableListOf<Span>()
    for ((tag, pattern) in PROTECTED_PATTERNS) {
        for (match in pattern.findAll(composed)) {
            var start = match.range.first
            var end = match.range.last + 1
            if (tag == SpanTag.URL) end = start + match.value.trimEnd { it in AFTER_URL }.length
            if (offsets != null) {
                start = offsets[start]
                end = offsets[end]
            }
            spans += Span(start, end, tag)
        }
    }
    return spans.sortedWith(compareBy({ it.start }, { it.end }))
}

private fun touchesProtected(
    start: Int,
    end: Int,
    origText: String,
    newText: String,
    span: Span,
    endsSentence: Boolean,
): Boolean {
    if (start == end) {
        // An insertion strictly inside a protected span is always protected.
        if (span.start < start && start < span.end) return true
        // Do not glue punctuation onto URLs (breaks clickable links), except to end the sentence.
        return span.tag == SpanTag.URL && start == span.end && newText.isNotEmpty() &&
            !newText[0].isPySpace() && !(endsSentence && newText in setOf(".", "!", "?"))
    }
    if (start >= span.end || end <= span.start) return false
    if (span.tag == SpanTag.CAMEL && start == span.start && end == span.end &&
        !LOWERCASE_BRAND.containsMatchIn(origText)
    ) {
        // "gitHub" -> "GitHub"
        return newText != origText.take(1).uppercase() + origText.drop(1)
    }
    return true
}

/** Fold umlauts and eszett to ASCII digraphs for typo matching. */
internal fun foldGerman(word: String): String =
    nfc(word).casefold().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")

/** Optimal string alignment (Damerau-Levenshtein) distance. */
internal fun damerauLevenshtein(a: String, b: String): Int {
    if (a == b) return 0
    if (a.isEmpty()) return b.length
    if (b.isEmpty()) return a.length
    var prev2 = IntArray(b.length + 1)
    var prev = IntArray(b.length + 1) { it }
    var curr = IntArray(b.length + 1)
    for (i in 1..a.length) {
        curr[0] = i
        for (j in 1..b.length) {
            val cost = if (a[i - 1] == b[j - 1]) 0 else 1
            var best = minOf(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
            if (i > 1 && j > 1 && a[i - 1] == b[j - 2] && a[i - 2] == b[j - 1]) {
                best = minOf(best, prev2[j - 2] + 1) // transposition
            }
            curr[j] = best
        }
        val oldest = prev2
        prev2 = prev
        prev = curr
        curr = oldest
    }
    return prev[b.length]
}

private fun isAdjacentTransposition(a: String, b: String): Boolean {
    if (a.length != b.length) return false
    val diffs = a.indices.filter { a[it] != b[it] }
    return diffs.size == 2 && diffs[1] == diffs[0] + 1 && a[diffs[0]] == b[diffs[1]] && a[diffs[1]] == b[diffs[0]]
}

private fun isPurePunctOrSpace(text: String): Boolean = text.all { it in PUNCT_CHARS || it.isPySpace() }

private fun isCaseOnly(orig: String, new: String): Boolean = orig != new && orig.lowercase() == new.lowercase()

private fun countGermanSpecial(text: String): Int = text.count { it in GERMAN_SPECIAL }

private fun isUmlautOrEszettFix(orig: String, new: String): Boolean {
    val ol = orig.lowercase()
    val nl = new.lowercase()
    // "ae" -> "ä" is fine, but never silently the other way round.
    return ol != nl && foldGerman(ol) == foldGerman(nl) && countGermanSpecial(nl) >= countGermanSpecial(ol)
}

private fun withoutDiacritics(text: String): String =
    text.replace('ä', 'a').replace('ö', 'o').replace('ü', 'u').replace('ß', 's')

/** Allow upgrading bare a/o/u/s to ä/ö/ü/ß ("fur" -> "für", "grose" -> "Größe"). */
private fun isDiacriticUpgrade(orig: String, new: String): Boolean {
    val ol = orig.lowercase()
    val nl = new.lowercase()
    if (ol.length != nl.length || ol.length < 3 || ol == nl) return false
    if (withoutDiacritics(ol) != withoutDiacritics(nl)) return false
    return ol.zip(nl).all { (a, b) -> a == b || (a in "aous" && b in GERMAN_SPECIAL) }
}

/** Whether one word is the other with a single adjacent duplicate added or removed. */
private fun isDoubledLetterFix(a: String, b: String): Boolean {
    if (kotlin.math.abs(a.length - b.length) != 1) return false
    val (short, long) = if (a.length < b.length) a to b else b to a
    return (1 until long.length).any { long[it] == long[it - 1] && long.removeRange(it, it + 1) == short }
}

/** Allow obvious missing vowels from two to three letters ("fr" -> "für", "fr" -> "for"). */
private fun isMissingInnerVowel(orig: String, new: String): Boolean {
    if (!orig.isAllLower()) return false
    val nl = new.lowercase()
    return orig.length == 2 && nl.length == 3 && orig[0] !in VOWELS && orig[1] !in VOWELS &&
        nl[0] == orig[0] && nl[2] == orig[1] && nl[1] in VOWELS
}

/** (is a typo, reason) for the replacement of a single word. */
private fun isAllowedTypo(orig: String, new: String): Pair<Boolean, String> {
    val ol = orig.lowercase()
    val nl = new.lowercase()
    if (ol == nl) return false to ""
    val fol = foldGerman(ol)
    val fnl = foldGerman(nl)
    if (fol == fnl) {
        return if (isUmlautOrEszettFix(orig, new)) true to "umlaut/eszett" else false to "umlaut-downgrade"
    }
    // usb3 -> usb4, 2080 -> 3080
    if (ol.any { it.isPyDigit() } || nl.any { it.isPyDigit() }) return false to "contains-digits"
    if (isDiacriticUpgrade(orig, new)) return true to "umlaut/eszett"
    if (isMissingInnerVowel(orig, new)) return true to "edit-distance-1"
    val maxLen = maxOf(ol.length, nl.length)
    val minLen = minOf(ol.length, nl.length)
    if (minLen <= 2) return false to "short-word"
    val noUmlautDowngrade = countGermanSpecial(nl) >= countGermanSpecial(ol)
    if (minLen == 3 && maxLen == 3) {
        return if (isAdjacentTransposition(ol, nl)) true to "transposition" else false to "short-word-sub"
    }
    val dist = damerauLevenshtein(ol, nl)
    if (minLen == 3 && maxLen == 4) {
        // Umlaut and transposition ("fure" -> "für").
        if (noUmlautDowngrade && isAdjacentTransposition(fol, fnl)) return true to "transposition"
        if (dist == 1) {
            if (orig.isAllUpper()) return false to "short-word"
            if (isDoubledLetterFix(ol, nl)) return true to "edit-distance-1"
            if (ol.length == 3 && nl.length == 4 && ol !in PROTECTED_SHORT_WORDS && nl != ol + "e") {
                return true to "edit-distance-1"
            }
        }
        return false to "edit-distance-$dist"
    }
    val effDist = if (noUmlautDowngrade) minOf(dist, damerauLevenshtein(fol, fnl)) else dist
    val effMax = if (effDist < dist) maxOf(fol.length, fnl.length) else maxLen
    if (maxLen <= 5) {
        return if (effDist == 1 && minLen >= 4) true to "edit-distance-1" else false to "edit-distance-$dist"
    }
    // From six letters on: up to two edits, if that is at most 35 % of the word.
    if (effDist <= 2 && effDist.toDouble() / effMax <= 0.35) return true to "edit-distance-$effDist"
    return false to "edit-distance-$dist"
}

private fun isContractionFix(newWords: List<String>, newText: String): Boolean {
    val (first, second) = newWords.map { it.lowercase() }
    return newText.lowercase() in setOf("$first'$second", "$first’$second") &&
        (second in CONTRACTION_ENDINGS || (second == "s" && first in BEFORE_APOSTROPHE_S))
}

private fun letters(text: String): String = buildString {
    foldGerman(text).codePointList().filter(::isAlnum).forEach(::appendCodePoint)
}

private fun wordsOf(text: String): List<String> =
    tokenize(text).filter { it.kind == TokenKind.WORD }.map { it.text }

private fun isLineChange(origText: String, newText: String): Boolean =
    LINE_BREAK_RE.findAll(origText).count() != LINE_BREAK_RE.findAll(newText).count()

/** Indentation and list marker of every line. A line of spaces has none. */
private fun lineStarts(text: String): List<String> =
    text.split("\n").map { LINE_START_RE.find(it)?.value.orEmpty() }

/** Whether an edit adds, removes or changes a list marker or the indentation. */
private fun changesLineStart(origText: String, newText: String, start: Int, end: Int, context: String): Boolean {
    val before = context.substring(maxOf(0, start - LINE_START_REACH), start).substringAfterLast('\n')
    val after = context.substring(end, minOf(context.length, end + LINE_START_REACH)).substringBefore('\n')
    return lineStarts(before + origText + after) != lineStarts(before + newText + after)
}

private fun countNegations(text: String): Int =
    wordsOf(text).map(::foldGerman).count { it in NEGATIONS || it.startsWith("kein") } +
        NEGATED_VERB_RE.findAll(text.casefold()).count()

/** Whether an edit adds or removes a "not". A misspelt negation may be corrected. */
private fun flipsNegation(origText: String, newText: String): Boolean {
    if (letters(origText) == letters(newText)) return false // "garnicht" -> "gar nicht", "dont" -> "don't"
    val origWord = wordsOf(origText).singleOrNull()
    val newWord = wordsOf(newText).singleOrNull()
    val single = origWord != null && newWord != null
    val a = origWord?.let(::foldGerman).orEmpty()
    val b = newWord?.let(::foldGerman).orEmpty()
    if (single && NEGATING_PREFIXES.any { b == it + a || a == it + b }) return true
    val before = countNegations(origText)
    val after = countNegations(newText)
    if (before == after) return false
    if (after > before && origWord != null && newWord != null) {
        val realWord = a in NOT_A_MISSPELT_NEGATION || a.startsWith("ein")
        return realWord || !isAllowedTypo(origWord, newWord).first
    }
    return true
}

private fun isInflection(orig: String, new: String): Boolean {
    val a = orig.casefold()
    val b = new.casefold()
    return INFLECTIONS.any { a in it && b in it }
}

/** Whether the deleted text only repeats the word right before or after it. */
private fun isDoubledWordDeletion(origText: String, start: Int, end: Int, context: String): Boolean {
    val tokens = tokenize(origText)
    val word = tokens.filter { it.kind == TokenKind.WORD }.map { foldGerman(it.text) }.toSet().singleOrNull()
        ?: return false
    if (tokens.any { it.kind != TokenKind.WORD && it.kind != TokenKind.SPACE }) return false
    if (LINE_BREAK_RE.containsMatchIn(origText)) return false
    if (!word.isAllLetters() || word in FINE_TWICE) return false
    // Far enough for the neighbour word: only an equal one counts, and that is as long as this one.
    val reach = end - start + 8
    val before = tokenize(
        context.substring(maxOf(0, start - reach), start) + origText.takeWhile { it.isPySpace() },
    )
    val after = tokenize(
        origText.takeLastWhile { it.isPySpace() } + context.substring(end, minOf(context.length, end + reach)),
    )
    return listOf(before.reversed(), after).any { side ->
        side.size >= 2 && side[0].kind == TokenKind.SPACE && !LINE_BREAK_RE.containsMatchIn(side[0].text) &&
            side[1].kind == TokenKind.WORD && foldGerman(side[1].text) == word
    }
}

/** Whether punctuation gives a number another value: "5" -> "-5", "3,5" -> "3.5". */
private fun changesNumber(origText: String, newText: String, start: Int, end: Int, context: String): Boolean {
    val before = context.getOrNull(start - 1)
    val after = context.getOrNull(end)
    if (after == null || !after.isPyDigit()) return false
    if (before != null && before.isPyDigit()) return !origText.isPyBlank() || !newText.isPyBlank()
    return (before == null || !isAlnum(before.code)) && newText.isNotEmpty() && newText.last() in "-+−–"
}

private fun isWordSplit(origWords: List<String>, newText: String): Boolean =
    origWords.size == 1 && nfc(newText).casefold() in WORD_SPLITS

private fun isCompoundJoin(origText: String, origWords: List<String>): Boolean {
    val separators = tokenize(origText).filter { it.kind != TokenKind.WORD }.map { it.text }
    return origWords.size in 2..MAX_COMPOUND_WORDS &&
        !LINE_BREAK_RE.containsMatchIn(origText) &&
        // "3,5" or "10 000" must not become another number.
        origWords.zipWithNext().none { (a, b) -> a.last().isPyDigit() && b.first().isPyDigit() } &&
        separators.all { it.isPyBlank() || it in setOf("-", "'", "’") }
}

/** Whether both are words of a dictionary, so that the edit may change the meaning. */
private fun isRealWordSwap(orig: String, new: String, isKnown: (String) -> Boolean): Boolean {
    val a = nfc(orig).lowercase()
    val b = nfc(new).lowercase()
    // Dictionaries also have abbreviations like "Fr", but "fr" -> "für" is a typo.
    if (a.length <= 2 || setOf(a, b) in COMMON_SWAPS) return false
    return isKnown(a) && isKnown(b)
}

private fun classifyEdit(
    rawOrig: String,
    rawNew: String,
    start: Int,
    end: Int,
    protectedSpans: List<Span>,
    context: String,
    endsSentence: Boolean,
    isKnown: (String) -> Boolean,
): Verdict {
    val origText = nfc(rawOrig)
    val newText = nfc(rawNew)
    if (protectedSpans.any { touchesProtected(start, end, origText, newText, it, endsSentence) }) {
        return Verdict(HunkKind.REWRITE, false, "protected")
    }
    val isPunct = isPurePunctOrSpace(origText) && isPurePunctOrSpace(newText)
    val isLineChange = isLineChange(origText, newText)
    if (isPunct && !isLineChange && changesNumber(origText, newText, start, end, context)) {
        return Verdict(HunkKind.REWRITE, false, "contains-digits")
    }
    // Lists stay as they are: no "- " -> "– ", "1." -> "1)" or other indentation.
    if (!isLineChange && changesLineStart(origText, newText, start, end, context)) {
        return Verdict(HunkKind.REWRITE, false, "newline-change")
    }
    if (isCaseOnly(origText, newText)) return Verdict(HunkKind.CASE, true, "capitalization")

    if (isPunct) {
        // Never delete line breaks, or add or remove blank lines, without asking.
        if (isLineChange) return Verdict(HunkKind.REWRITE, false, "newline-change")
        if (origText.any { it in PUNCT_CHARS } || newText.any { it in PUNCT_CHARS }) {
            return Verdict(HunkKind.PUNCTUATION, true, "punctuation")
        }
        return Verdict(HunkKind.PUNCTUATION, true, "whitespace")
    }

    if (newText.isEmpty() && isDoubledWordDeletion(origText, start, end, context)) {
        return Verdict(HunkKind.TYPO, true, "doubled-word")
    }
    if (flipsNegation(origText, newText)) return Verdict(HunkKind.REWRITE, false, "negation")

    // One word becomes one other word.
    val origTokens = tokenize(origText)
    val newTokens = tokenize(newText)
    if (origTokens.singleOrNull()?.kind == TokenKind.WORD && newTokens.singleOrNull()?.kind == TokenKind.WORD) {
        if (isInflection(origText, newText)) return Verdict(HunkKind.GRAMMAR, false, "inflection")
        val (isTypo, reason) = isAllowedTypo(origText, newText)
        return when {
            !isTypo -> Verdict(HunkKind.REWRITE, false, reason.ifEmpty { "word-replacement" })
            isRealWordSwap(origText, newText, isKnown) -> Verdict(HunkKind.REWRITE, false, "real-word-swap")
            else -> Verdict(HunkKind.TYPO, true, reason)
        }
    }

    // Words are joined or split, but keep their letters ("druck platte" -> "Druckplatte").
    val origWords = origTokens.filter { it.kind == TokenKind.WORD }.map { it.text }
    val newWords = newTokens.filter { it.kind == TokenKind.WORD }.map { it.text }
    if (origWords.isNotEmpty() && newWords.isNotEmpty() &&
        foldGerman(origWords.joinToString("")) == foldGerman(newWords.joinToString("")) &&
        (origTokens + newTokens).all { it.kind == TokenKind.WORD || isPurePunctOrSpace(it.text) }
    ) {
        if (newTokens.size == 1 && isCompoundJoin(origText, origWords)) {
            return Verdict(HunkKind.TYPO, true, "compound-join")
        }
        if (isWordSplit(origWords, newText)) return Verdict(HunkKind.TYPO, true, "word-split")
        if (origWords.size == 1 && newWords.size == 2) {
            if ('-' in newText) return Verdict(HunkKind.PUNCTUATION, true, "hyphenation")
            if (isContractionFix(newWords, newText)) return Verdict(HunkKind.PUNCTUATION, true, "apostrophe")
        }
    }
    return Verdict(HunkKind.REWRITE, false, "rewrite")
}

private fun List<Token>.joined(): String = joinToString("") { it.text }

/** What the diff compares. Equal keys can still differ in case, umlauts or kind of space. */
private data class Key(val kind: TokenKind, val text: String)

private fun key(token: Token): Key = when (token.kind) {
    // A word merged by mergeCompounds() contains spaces or hyphens.
    TokenKind.WORD -> foldGerman(token.text).let { Key(TokenKind.WORD, if (it.isAllAlnum()) it else letters(it)) }
    TokenKind.NEWLINE -> Key(TokenKind.NEWLINE, "\n")
    else -> Key(token.kind, nfc(token.text.map(::plainSpace).joinToString("")))
}

private fun plainSpace(char: Char): Char =
    if (Character.getType(char) == Character.SPACE_SEPARATOR.toInt()) ' ' else char

/**
 * Whether there is nothing to correct. Models can't keep non-breaking spaces or the Unicode
 * normalization, so such a difference is no edit and the original stays.
 */
private fun sameText(a: Token, b: Token): Boolean =
    if (a.kind == TokenKind.WORD || b.kind == TokenKind.WORD) nfc(a.text) == nfc(b.text) else key(a) == key(b)

/** The tokens of a word merged by [mergeCompounds]; any other token as it is. */
private fun parts(token: Token): List<Token> =
    if (token.kind != TokenKind.WORD) {
        listOf(token)
    } else {
        tokenize(token.text).map { Token(it.kind, it.text, token.start + it.start, token.start + it.end) }
    }

private class Compound(val first: Int, val end: Int, val key: String)

/** Two to four words with one space or hyphen in between. */
private fun compoundCandidates(tokens: List<Token>): List<Compound> {
    val result = mutableListOf<Compound>()
    tokens.forEachIndexed { first, token ->
        if (token.kind != TokenKind.WORD) return@forEachIndexed
        var key = foldGerman(token.text)
        for (last in first + 2 until minOf(tokens.size, first + 2 * MAX_COMPOUND_WORDS - 1) step 2) {
            val gap = tokens[last - 1]
            if (tokens[last].kind != TokenKind.WORD || !(gap.kind == TokenKind.SPACE || gap.text == "-")) break
            key += foldGerman(tokens[last].text)
            result += Compound(first, last + 1, key)
        }
    }
    return result
}

/**
 * Turn words that the other side writes as one word into a single token.
 *
 * Otherwise the diff pairs the spaces inside "daten bank verbindung" with the ones around
 * "Datenbankverbindung", and the words next to it end up in the same change.
 */
private fun mergeCompounds(orig: List<Token>, corr: List<Token>): Pair<List<Token>, List<Token>> {
    fun joinedIn(tokens: List<Token>, other: List<Token>): List<String> {
        val single = other.filter { it.kind == TokenKind.WORD }.map { foldGerman(it.text) }.toSet()
        return compoundCandidates(tokens).map { it.key }.filter { it in single }
    }
    val joined = (joinedIn(orig, corr) + joinedIn(corr, orig)).toSet()
    if (joined.isEmpty()) return orig to corr

    fun merge(tokens: List<Token>): List<Token> {
        val ends = compoundCandidates(tokens).filter { it.key in joined }.associate { it.first to it.end }
        val merged = mutableListOf<Token>()
        var i = 0
        while (i < tokens.size) {
            val end = ends[i] ?: (i + 1)
            val group = tokens.subList(i, end)
            merged += Token(group.first().kind, group.joined(), group.first().start, group.last().end)
            i = end
        }
        return merged
    }
    return merge(orig) to merge(corr)
}

// Above this many comparisons, SequenceMatcher gets slow on texts that repeat their words.
private const val SMALL_BLOCK = 10_000L
private const val RESYNC_DISTANCE = 32
private const val CHUNK = 64

// distance -> how to divide it between both sides. The most even split comes first, because a
// replaced word is more common than an added one.
private val SPLITS = (0..RESYNC_DISTANCE).map { distance ->
    (0..distance).sortedBy { kotlin.math.abs(2 * it - distance) }
}

private fun <T> alignBlock(a: List<T>, b: List<T>, i1: Int, i2: Int, j1: Int, j2: Int): List<Opcode> =
    SequenceMatcher(a.subList(i1, i2), b.subList(j1, j2)).opcodes()
        .map { Opcode(it.op, i1 + it.i1, i1 + it.i2, j1 + it.j1, j1 + it.j2) }

/** Closest place after a difference where both sides go on with the same run of keys. */
private fun <T> findResync(a: List<T>, b: List<T>, i1: Int, i2: Int, j1: Int, j2: Int, run: Int): Pair<Int, Int>? {
    for (distance in 1..RESYNC_DISTANCE) {
        for (x in SPLITS[distance]) {
            val i = i1 + x
            val j = j1 + distance - x
            if (i + run <= i2 && j + run <= j2 && (0 until run).all { a[i + it] == b[j + it] }) return i to j
        }
    }
    return null
}

/** Like [alignBlock], but cuts large blocks into small ones, so the time stays linear. */
private fun <T> alignKeys(
    a: List<T>,
    b: List<T>,
    aStart: Int,
    i2: Int,
    bStart: Int,
    j2: Int,
    run: Int = 4,
): List<Opcode> {
    val result = mutableListOf<Opcode>()
    var i1 = aStart
    var j1 = bStart
    while ((i2 - i1).toLong() * (j2 - j1) > SMALL_BLOCK) {
        var size = 0
        while (i1 + size < i2 && j1 + size < j2 && a[i1 + size] == b[j1 + size]) size++
        if (size > 0) {
            result += Opcode(Op.EQUAL, i1, i1 + size, j1, j1 + size)
            i1 += size
            j1 += size
            continue
        }
        val found = findResync(a, b, i1, i2, j1, j2, run)
        var block = if (found != null) {
            alignBlock(a, b, i1, found.first, j1, found.second)
        } else {
            alignBlock(a, b, i1, minOf(i2, i1 + CHUNK), j1, minOf(j2, j1 + CHUNK))
        }
        // Hardly anything in common here. Go on after the last match of this chunk.
        if (found == null && block.size > 1 && block.last().op != Op.EQUAL) block = block.dropLast(1)
        result += block
        i1 = block.last().i2
        j1 = block.last().j2
    }
    result += alignBlock(a, b, i1, i2, j1, j2)
    return result
}

/** Start of every line in keys[start, end), and the end. */
private fun lines(keys: List<Key>, start: Int, end: Int): List<Int> {
    if (start >= end) return listOf(start)
    return listOf(start) + (start until end - 1).filter { keys[it].kind == TokenKind.NEWLINE }.map { it + 1 } + end
}

/** Whether one line can be the corrected version of the other. */
private fun isSameLine(a: List<Key>, b: List<Key>): Boolean {
    val aWords = a.filter { it.kind == TokenKind.WORD }.toSet()
    val bWords = b.filter { it.kind == TokenKind.WORD }.toSet()
    return aWords.any { it in bWords } || (aWords.isEmpty() && bWords.isEmpty())
}

/** Align two texts: first what is the same at both ends, then by line, then by word. */
private fun align(a: List<Key>, b: List<Key>): List<Opcode> {
    val shortest = minOf(a.size, b.size)
    var prefix = 0
    while (prefix < shortest && a[prefix] == b[prefix]) prefix++
    var suffix = 0
    while (suffix < shortest - prefix && a[a.lastIndex - suffix] == b[b.lastIndex - suffix]) suffix++

    val result = mutableListOf<Opcode>()
    if (prefix > 0) result += Opcode(Op.EQUAL, 0, prefix, 0, prefix)
    val aLines = lines(a, prefix, a.size - suffix)
    val bLines = lines(b, prefix, b.size - suffix)
    val aRows = aLines.zipWithNext { x, y -> a.subList(x, y).toList() }
    val bRows = bLines.zipWithNext { x, y -> b.subList(x, y).toList() }
    for (row in alignKeys(aRows, bRows, 0, aRows.size, 0, bRows.size, run = 2)) {
        val aFrom = aLines[row.i1]
        val aTo = aLines[row.i2]
        val bFrom = bLines[row.j1]
        val bTo = bLines[row.j2]
        val count = row.i2 - row.i1
        if (row.op == Op.EQUAL) {
            result += Opcode(Op.EQUAL, aFrom, aTo, bFrom, bTo)
        } else if (count == row.j2 - row.j1 &&
            (0 until count).all { isSameLine(aRows[row.i1 + it], bRows[row.j1 + it]) }
        ) {
            for (k in 0 until count) {
                val i = row.i1 + k
                val j = row.j1 + k
                result += alignKeys(a, b, aLines[i], aLines[i + 1], bLines[j], bLines[j + 1])
            }
        } else {
            result += alignKeys(a, b, aFrom, aTo, bFrom, bTo)
        }
    }
    if (suffix > 0) result += Opcode(Op.EQUAL, a.size - suffix, a.size, b.size - suffix, b.size)
    return result
}

/**
 * Cut a replaced block into small edits: punctuation at both ends on its own, and words in
 * pairs, so typos next to punctuation or rewrites stay independent hunks.
 */
private fun splitReplaceBlock(
    origSlice: List<Token>,
    corrSlice: List<Token>,
    origStart: Int,
    origEnd: Int,
): List<RawEdit> {
    val edits = mutableListOf<RawEdit>()
    val o = ArrayDeque(origSlice)
    val c = ArrayDeque(corrSlice)

    fun addPairs(origTokens: List<Token>, corrTokens: List<Token>) {
        for ((a, b) in origTokens.zip(corrTokens)) {
            if (!sameText(a, b)) edits += RawEdit(a.start, a.end, a.text, b.text)
        }
    }

    // 1. Punctuation on both sides at the start.
    var afterPopped = origStart
    while (o.firstOrNull()?.kind == TokenKind.PUNCT && c.firstOrNull()?.kind == TokenKind.PUNCT) {
        val old = o.removeFirst()
        val new = c.removeFirst()
        if (old.text != new.text) edits += RawEdit(old.start, old.end, old.text, new.text)
        afterPopped = old.end
    }
    if (o.isEmpty() && c.isNotEmpty()) return edits + RawEdit(afterPopped, afterPopped, "", c.joined())
    if (o.isNotEmpty() && c.isEmpty()) return edits + RawEdit(o.first().start, o.last().end, o.joined(), "")

    // 2. Punctuation on one side at the end.
    val tail = ArrayDeque<RawEdit>()
    while (c.lastOrNull()?.kind == TokenKind.PUNCT && o.lastOrNull()?.kind != TokenKind.PUNCT) {
        val punct = c.removeLast()
        val pos = o.lastOrNull()?.end ?: origEnd
        tail.addFirst(RawEdit(pos, pos, "", punct.text))
    }
    while (o.lastOrNull()?.kind == TokenKind.PUNCT && c.lastOrNull()?.kind != TokenKind.PUNCT) {
        val punct = o.removeLast()
        tail.addFirst(RawEdit(punct.start, punct.end, punct.text, ""))
    }

    // 3. Punctuation added before a replaced word, such as quotes.
    while (c.firstOrNull()?.kind == TokenKind.PUNCT && o.firstOrNull()?.kind != TokenKind.PUNCT) {
        val punct = c.removeFirst()
        val pos = o.firstOrNull()?.start ?: afterPopped
        edits += RawEdit(pos, pos, "", punct.text)
    }
    if (o.isEmpty() && c.isEmpty()) return edits + tail

    // 4. Several tokens: align them once more, if they have anything in common.
    if (o.size > 1 || c.size > 1) {
        val opcodes = alignBlock(o.map(::key), c.map(::key), 0, o.size, 0, c.size)
        if (opcodes.any { it.op == Op.EQUAL }) {
            for (code in opcodes) {
                val oPart = o.subList(code.i1, code.i2)
                val cPart = c.subList(code.j1, code.j2)
                if (code.op == Op.EQUAL) {
                    addPairs(oPart, cPart)
                } else {
                    val start = o.getOrNull(code.i1)?.start ?: o.lastOrNull()?.end ?: origEnd
                    val end = oPart.lastOrNull()?.end ?: start
                    edits += RawEdit(start, end, oPart.joined(), cPart.joined())
                }
            }
            return edits + tail
        }
        // The same sequence of words and spaces ("laeuft gut" -> "läuft super").
        if (o.size == c.size && o.zip(c).all { (a, b) -> a.kind == b.kind }) {
            addPairs(o, c)
            return edits + tail
        }
    }

    // 5. One replacement for all that is left.
    val oldText = o.joined()
    val newText = c.joined()
    if (nfc(oldText) != nfc(newText)) {
        edits += RawEdit(o.firstOrNull()?.start ?: afterPopped, o.lastOrNull()?.end ?: afterPopped, oldText, newText)
    }
    return edits + tail
}

private const val CONTEXT_RADIUS = 18

private fun contextSnippet(text: String, start: Int, end: Int): Pair<String, String> {
    val before = text.substring(maxOf(0, start - CONTEXT_RADIUS), start).replace('\n', '↵')
    val after = text.substring(end, minOf(text.length, end + CONTEXT_RADIUS)).replace('\n', '↵')
    return Pair(
        if (start > CONTEXT_RADIUS) "…$before" else before,
        if (end + CONTEXT_RADIUS < text.length) "$after…" else after,
    )
}

/** Remove what models wrap around their answer, without altering real text. */
fun sanitizeModelOutput(original: String, rawOutput: String): String {
    var text = rawOutput.replace("\r\n", "\n")
    val stripped = text.pyStrip()
    if ("```" !in original && stripped.startsWith("```") && stripped.endsWith("```")) {
        val rows = stripped.split("\n")
        if (rows.size >= 2) text = rows.subList(1, rows.size - 1).joinToString("\n")
    }
    val core = text.pyStrip()
    if (core.isEmpty()) return text
    return original.takeWhile { it.isPySpace() } + core + original.takeLastWhile { it.isPySpace() }
}

/** All differences, in the order of the text. */
private fun rawEdits(original: String, corrected: String): List<RawEdit> {
    val (origTokens, corrTokens) = mergeCompounds(tokenize(original), tokenize(corrected))
    // Case and umlauts are folded, so that capitalization fixes act as anchors.
    val edits = mutableListOf<RawEdit>()
    for (code in align(origTokens.map(::key), corrTokens.map(::key))) {
        if (code.op == Op.EQUAL) {
            for (k in 0 until code.i2 - code.i1) {
                val old = origTokens[code.i1 + k]
                val new = corrTokens[code.j1 + k]
                if (sameText(old, new)) continue
                val oldParts = parts(old)
                val newParts = parts(new)
                if (oldParts.size > 1 && newParts.size > 1) {
                    edits += splitReplaceBlock(oldParts, newParts, old.start, old.end)
                } else {
                    edits += RawEdit(old.start, old.end, old.text, new.text)
                }
            }
            continue
        }
        val oldSlice = origTokens.subList(code.i1, code.i2).flatMap(::parts)
        val newSlice = corrTokens.subList(code.j1, code.j2).flatMap(::parts)
        val start = origTokens.getOrNull(code.i1)?.start ?: original.length
        val end = oldSlice.lastOrNull()?.end ?: start
        if (code.op == Op.REPLACE) {
            edits += splitReplaceBlock(oldSlice, newSlice, start, end)
        } else {
            edits += RawEdit(start, end, oldSlice.joined(), newSlice.joined())
        }
    }
    return edits.filter { it.origText != it.newText }.sortedWith(compareBy({ it.start }, { it.end }))
}

/** Whether the text or line ends here, or the next word is capitalized after the correction. */
private fun sentenceMayEnd(original: String, pos: Int, replacements: Map<Int, String>): Boolean {
    var next = pos
    while (next < original.length && original[next].isPySpace() && original[next] !in "\r\n") next++
    if (next == original.length || original[next] in "\r\n") return true
    if (next == 0 || !original[next - 1].isPySpace()) return false
    val char = original[next]
    if (!isAlnum(original.codePointAt(next)) || Character.isDigit(char)) return false
    return (replacements[next]?.firstOrNull() ?: char).isUpperCase()
}

/**
 * Give the deletion and the insertion of a moved word the same group.
 *
 * Only one of the two would lose the word or double it, so both start switched off.
 */
private fun groupMovedWords(original: String, hunks: MutableList<Hunk>) {
    val openEnds = HashMap<List<String>, MutableList<Int>>()
    var lastGroup = 0
    for (index in hunks.indices) {
        val h = hunks[index]
        if (h.origText.isEmpty() == h.newText.isEmpty()) continue
        val moved = wordsOf(h.origText.ifEmpty { h.newText }).map(::foldGerman)
        if (moved.isEmpty()) continue
        val candidates = openEnds.getOrPut(moved) { mutableListOf() }
        val partner = candidates.lastOrNull { hunks[it].origText.isEmpty() != h.origText.isEmpty() }
        if (partner == null || SENTENCE_BREAK_RE.containsMatchIn(
                original.substring(hunks[partner].origEnd, minOf(original.length, h.origStart + 1)),
            )
        ) {
            candidates += index
            continue
        }
        candidates.remove(partner)
        lastGroup++
        for (end in listOf(partner, index)) {
            val hunk = hunks[end]
            hunks[end] = hunk.copy(
                group = lastGroup,
                kind = HunkKind.REWRITE,
                enabled = false,
                reason = if (hunk.reason == "protected") hunk.reason else "moved-word",
            )
        }
    }
}

/** Switch off the comma of "- a, - b" if the line break it replaces stays. */
private fun holdMergedItems(original: String, hunks: MutableList<Hunk>) {
    for (index in 0 until hunks.size - 1) {
        val h = hunks[index]
        val following = hunks[index + 1]
        if (h.enabled && h.kind == HunkKind.PUNCTUATION && h.origEnd == following.origStart &&
            following.reason == "newline-change" &&
            following.origText.count { it == '\n' } > following.newText.count { it == '\n' }
        ) {
            val nextLine = original.substring(original.indexOf('\n', following.origStart) + 1).substringBefore('\n')
            if (!LINE_START_RE.find(nextLine)?.groupValues?.get(1).isNullOrEmpty()) {
                hunks[index] = h.copy(kind = HunkKind.REWRITE, enabled = false, reason = "newline-change")
            }
        }
    }
}

/**
 * Diff the model's answer against the original and classify every hunk.
 *
 * [isKnown] tells whether a word is in a dictionary. Android has none that apps can ask, so
 * by default no word is known, as on a Linux system without hunspell.
 */
fun buildPlan(original: String, rawModelOutput: String, isKnown: (String) -> Boolean = { false }): ProofreadPlan {
    val text = original.replace("\r\n", "\n")
    val cleaned = sanitizeModelOutput(text, rawModelOutput)
    if (text.isPyBlank()) return ProofreadPlan(text, cleaned, emptyList())
    if (cleaned.isPyBlank()) {
        return ProofreadPlan(
            text, cleaned, emptyList(), suspicious = true, warning = "Leere Antwort vom Modell erhalten.",
        )
    }

    val protectedSpans = findProtectedSpans(text)
    val edits = rawEdits(text, cleaned)
    val replacements = edits.filter { it.origText.isNotEmpty() }.associate { it.start to it.newText }
    var hunks = edits.mapIndexedTo(mutableListOf()) { id, edit ->
        val verdict = classifyEdit(
            edit.origText,
            edit.newText,
            edit.start,
            edit.end,
            protectedSpans,
            context = text,
            endsSentence = sentenceMayEnd(text, edit.end, replacements),
            isKnown = isKnown,
        )
        val (before, after) = contextSnippet(text, edit.start, edit.end)
        Hunk(
            id, edit.start, edit.end, edit.origText, edit.newText,
            verdict.kind, verdict.reason, verdict.enabled, before, after,
        )
    }
    groupMovedWords(text, hunks)
    holdMergedItems(text, hunks)

    var warning = ""
    val length = text.pyStrip().length
    val ratio = cleaned.pyStrip().length.toDouble() / maxOf(1, length)
    val wordCount = wordsOf(text).size
    if (length >= 20 && (ratio < 0.55 || ratio > 1.75)) {
        warning = "Modellantwort weicht stark in der Länge ab (Faktor ${"%.2f".format(Locale.ROOT, ratio)}) — " +
            "alle Änderungen standardmäßig deaktiviert."
        hunks = hunks.mapTo(mutableListOf()) { it.copy(enabled = false) }
    } else if (wordCount >= 5) {
        // A changed list marker rewords nothing.
        val rewritten = hunks.filter { it.kind == HunkKind.REWRITE && it.reason != "protected" }
            .sumOf { maxOf(if (it.reason == "newline-change") 0 else 1, wordsOf(it.origText).size) }
        if (rewritten.toDouble() / wordCount > 0.45) {
            warning = "Modell hat große Teile umformuliert — Umformulierungen bleiben blockiert."
        }
    }
    return ProofreadPlan(text, cleaned, hunks, suspicious = warning.isNotEmpty(), warning = warning)
}

/** The original with only the enabled hunks applied. */
fun applyHunks(original: String, hunks: List<Hunk>): String = buildString {
    var cursor = 0
    for (h in hunks.filter { it.enabled }.sortedWith(compareBy({ it.origStart }, { it.origEnd }, { it.id }))) {
        if (h.origStart < cursor) continue // never apply overlapping spans
        append(original, cursor, h.origStart)
        append(h.newText)
        cursor = h.origEnd
    }
    append(original, cursor, original.length)
}

// --- personal dictionary ---

internal fun foldWord(word: String): String = nfc(word.pyStrip()).casefold()

/** The word as it can be put in the dictionary, or null if there is no word in the text. */
fun dictionaryWord(text: String): String? =
    text.splitWords().joinToString(" ").takeIf { word ->
        !word.startsWith("#") && word.codePointList().any(::isAlnum)
    }

/**
 * A plan without the changes to words from the personal dictionary.
 *
 * The other half of a moved word goes too, otherwise the word would end up doubled.
 */
fun filterWithDictionary(plan: ProofreadPlan, personalDictionary: Collection<String>): ProofreadPlan {
    val known = personalDictionary.map(::foldWord).toSet() - ""
    val dropped = plan.hunks.filter { foldWord(it.origText) in known }
    if (dropped.isEmpty()) return plan
    val droppedIds = dropped.map { it.id }.toSet()
    val groups = dropped.mapNotNull { it.group }.toSet()
    val kept = plan.hunks.filter { it.id !in droppedIds && it.group !in groups }
    return plan.copy(hunks = kept.mapIndexed { index, hunk -> hunk.copy(id = index) })
}
