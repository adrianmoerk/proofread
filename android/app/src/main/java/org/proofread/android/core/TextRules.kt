package org.proofread.android.core

import java.text.Normalizer

/*
 * What Python's str methods and `re` mean by "letter", "digit" and "space".
 *
 * The regular expressions spell these classes out instead of using \w, \d, \s and \b: on
 * the JVM those only know ASCII, on Android (ICU) they know Unicode, and the flag that
 * would make both agree crashes on Android.
 */
internal const val WORD_CLASS = """\p{L}\p{N}_"""
internal const val INLINE_SPACE_CLASS =
    """\t\u000b\u000c\u001c-\u001f\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000"""
internal const val SPACE_CLASS = INLINE_SPACE_CLASS + """\r\n"""

/** Python's \b. */
internal const val EDGE =
    "(?:(?<=[$WORD_CLASS])(?![$WORD_CLASS])|(?<![$WORD_CLASS])(?=[$WORD_CLASS]))"

private val OTHER_SPACES = "\t\n\u000b\u000c\r\u001c\u001d\u001e\u001f \u0085\u2028\u2029".toSet()

internal fun Char.isPySpace(): Boolean =
    this in OTHER_SPACES || Character.getType(this) == Character.SPACE_SEPARATOR.toInt()

internal fun String.isPyBlank(): Boolean = all { it.isPySpace() }

/** str.strip(). Named pyStrip so Java 11's String.strip() (Android API 33+) never shadows it. */
internal fun String.pyStrip(): String = trim { it.isPySpace() }

/** str.split() without arguments. */
internal fun String.splitWords(): List<String> {
    val words = mutableListOf<String>()
    var start = -1
    for (i in 0..length) {
        val inWord = i < length && !this[i].isPySpace()
        if (inWord && start < 0) start = i
        if (!inWord && start >= 0) {
            words += substring(start, i)
            start = -1
        }
    }
    return words
}

internal fun isAlnum(codePoint: Int): Boolean =
    Character.isLetter(codePoint) || when (Character.getType(codePoint)) {
        Character.DECIMAL_DIGIT_NUMBER.toInt(), Character.LETTER_NUMBER.toInt(), Character.OTHER_NUMBER.toInt() -> true
        else -> false
    }

internal fun String.codePointList(): List<Int> {
    val result = ArrayList<Int>(length)
    var i = 0
    while (i < length) {
        val codePoint = codePointAt(i)
        result += codePoint
        i += Character.charCount(codePoint)
    }
    return result
}

internal fun String.isAllAlnum(): Boolean = isNotEmpty() && codePointList().all(::isAlnum)

internal fun String.isAllLetters(): Boolean = isNotEmpty() && codePointList().all(Character::isLetter)

/** str.isdigit() of one character: also "²" and "①", but not "½". */
internal fun Char.isPyDigit(): Boolean =
    Character.isDigit(this) ||
        (Character.getType(this) == Character.OTHER_NUMBER.toInt() && Character.getNumericValue(this) in 0..9)

internal fun String.isAllLower(): Boolean = any { it.isLowerCase() } && none { it.isUpperCase() || it.isTitleCase() }

internal fun String.isAllUpper(): Boolean = any { it.isUpperCase() } && none { it.isLowerCase() || it.isTitleCase() }

/** str.casefold(), as far as it matters for German and English. */
internal fun String.casefold(): String =
    lowercase().replace("ß", "ss").replace('ς', 'σ').replace('ſ', 's')

internal fun nfc(text: String): String = Normalizer.normalize(text, Normalizer.Form.NFC)
