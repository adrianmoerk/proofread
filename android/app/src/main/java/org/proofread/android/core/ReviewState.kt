package org.proofread.android.core

enum class PreviewMode { OUTPUT, DIFF, PLAIN }

enum class SegmentStyle {
    PLAIN, INS, INS_ACTIVE, ADDED, ADDED_ACTIVE, TYPO, DEL, DEL_ACTIVE,
    DISABLED, DISABLED_ACTIVE, REWRITE_ACTIVE,
}

data class PreviewSegment(val text: String, val style: SegmentStyle, val hunkIndex: Int?)

data class ReviewCounts(val enabled: Int, val total: Int, val blockedRewrites: Int)

/**
 * The review without any UI: selection, toggles, own wording and undo. A port of PopupState
 * in popup.py, except that every change puts new Hunk objects into [hunks], so Compose sees it.
 */
class ReviewState(val plan: ProofreadPlan) {
    private class Snapshot(val selectedIndex: Int, val hunks: List<Hunk>)

    private val undoStack = ArrayDeque<Snapshot>()

    var hunks: List<Hunk> = plan.hunks
        private set
    var selectedIndex: Int = 0
        private set

    val canUndo: Boolean get() = undoStack.isNotEmpty()

    val counts: ReviewCounts
        get() = ReviewCounts(
            enabled = hunks.count { it.enabled },
            total = hunks.size,
            blockedRewrites = hunks.count { it.kind == HunkKind.REWRITE && !it.enabled },
        )

    /** Rewrites and grammar that are still off. Protected spans (URLs, paths, code) don't count. */
    val heldBack: List<Hunk>
        get() {
            val protectedIds = withPartners(hunks.filter { it.reason == PROTECTED })
            return hunks.filter { it.kind in UNSAFE_KINDS && !it.enabled && it.id !in protectedIds }
        }

    fun currentText(): String = applyHunks(plan.original, hunks)

    fun select(index: Int) {
        if (hunks.isNotEmpty()) selectedIndex = index.coerceIn(0, hunks.lastIndex)
    }

    /** Start on the first change that is off, because that one needs a decision. */
    fun selectFirstHeldBack() {
        selectedIndex = hunks.indexOfFirst { !it.enabled }.coerceAtLeast(0)
    }

    /** Returns whether the change is on now. */
    fun toggle(index: Int): Boolean {
        val hunk = hunks.getOrNull(index) ?: return false
        val ids = withPartners(listOf(hunk))
        change { if (it.id in ids) it.copy(enabled = !hunk.enabled) else it }
        return !hunk.enabled
    }

    /** Use the user's own wording for one change, and switch it on. */
    fun edit(index: Int, newText: String): Boolean {
        val hunk = hunks.getOrNull(index) ?: return false
        if (hunk.enabled && hunk.newText == newText) return false
        val ids = withPartners(listOf(hunk))
        change {
            when (it.id) {
                hunk.id -> it.copy(newText = newText, enabled = true)
                in ids -> it.copy(enabled = true)
                else -> it
            }
        }
        return true
    }

    /** Switch off this change and all others of the same word, whatever its case. */
    fun ignoreWord(index: Int): Boolean {
        val word = hunks.getOrNull(index)?.origText?.casefold() ?: return false
        val ids = withPartners(hunks.filter { it.origText.casefold() == word })
        if (hunks.none { it.id in ids && it.enabled }) return false
        change { if (it.id in ids) it.copy(enabled = false) else it }
        return true
    }

    private fun isSafe(hunk: Hunk) = hunk.kind !in UNSAFE_KINDS && hunk.reason != PROTECTED

    val canEnableSafe: Boolean get() = hunks.any { isSafe(it) && !it.enabled }

    /** Enable every hunk that the guard doesn't hold back because of what it is. */
    fun enableAllSafe(): Boolean {
        if (!canEnableSafe) return false
        change { if (isSafe(it)) it.copy(enabled = true) else it }
        return true
    }

    /** Turn on every held-back rewrite, and nothing the user turned off on purpose. */
    fun enableRewrites(): Boolean {
        val ids = heldBack.map { it.id }.toSet()
        if (ids.isEmpty()) return false
        change { if (it.id in ids) it.copy(enabled = true) else it }
        return true
    }

    /** Take back the last toggle, edit or ignored word. */
    fun undo(): Boolean {
        val before = undoStack.removeLastOrNull() ?: return false
        selectedIndex = before.selectedIndex
        hunks = before.hunks
        return true
    }

    private fun change(transform: (Hunk) -> Hunk) {
        undoStack.addLast(Snapshot(selectedIndex, hunks))
        hunks = hunks.map(transform)
    }

    /** Also the other half of each moved word: alone, it would double or lose the word. */
    private fun withPartners(chosen: List<Hunk>): Set<Int> {
        val groups = chosen.mapNotNull { it.group }.toSet()
        return chosen.map { it.id }.toSet() + hunks.filter { it.group in groups }.map { it.id }
    }

    private companion object {
        /** The guard switches these off, because they may change what the text says. */
        val UNSAFE_KINDS = setOf(HunkKind.REWRITE, HunkKind.GRAMMAR)
        const val PROTECTED = "protected"
    }
}

/** Makes a space or line break that a change is about visible. */
internal fun visibleWhitespace(text: String): String = when {
    !text.isPyBlank() -> text.replace('\n', '↵').replace('\t', '⇥')
    '\n' in text -> text.replace('\n', '↵').replace(' ', '␣').replace('\t', '⇥')
    else -> "␣".repeat(text.length) // also for special spaces
}

/**
 * Segments for the live preview.
 *
 * OUTPUT is the exact final text with the changes marked, PLAIN the same without marks, and
 * DIFF also shows what was there before, and what is switched off.
 */
fun buildPreviewSegments(
    original: String,
    hunks: List<Hunk>,
    selectedIndex: Int,
    mode: PreviewMode = PreviewMode.OUTPUT,
): List<PreviewSegment> {
    if (mode == PreviewMode.PLAIN) {
        return listOf(PreviewSegment(applyHunks(original, hunks), SegmentStyle.PLAIN, null))
    }
    val segments = mutableListOf<PreviewSegment>()
    var cursor = 0
    hunks.forEachIndexed { index, h ->
        if (h.origStart < cursor) return@forEachIndexed
        if (h.origStart > cursor) {
            segments += PreviewSegment(original.substring(cursor, h.origStart), SegmentStyle.PLAIN, null)
        }
        cursor = h.origEnd
        val active = index == selectedIndex
        val isRewrite = h.kind == HunkKind.REWRITE
        if (h.enabled) {
            if (mode == PreviewMode.DIFF && h.origText.isNotEmpty()) {
                var shown = if (h.origText.isPyBlank()) visibleWhitespace(h.origText) else h.origText
                if (h.newText.isNotEmpty()) shown += "\u2009" // keep old and new word apart
                segments += PreviewSegment(shown, if (active) SegmentStyle.DEL_ACTIVE else SegmentStyle.DEL, index)
            }
            if (h.newText.isNotEmpty()) {
                val added = h.origText.isEmpty()
                val style = when {
                    active -> if (added) SegmentStyle.ADDED_ACTIVE else SegmentStyle.INS_ACTIVE
                    added -> SegmentStyle.ADDED
                    h.kind == HunkKind.TYPO -> SegmentStyle.TYPO
                    else -> SegmentStyle.INS
                }
                segments += PreviewSegment(h.newText, style, index)
            }
        } else if (h.origText == "\n" && active) {
            // Otherwise nobody would see which line break this is about.
            val style = if (isRewrite) SegmentStyle.REWRITE_ACTIVE else SegmentStyle.DISABLED_ACTIVE
            segments += PreviewSegment("↵", style, index)
            segments += PreviewSegment("\n", SegmentStyle.PLAIN, null)
        } else {
            val shown = if (mode == PreviewMode.DIFF && h.origText.isEmpty()) "[+${h.newText}]" else h.origText
            val style = when {
                active -> if (isRewrite) SegmentStyle.REWRITE_ACTIVE else SegmentStyle.DISABLED_ACTIVE
                mode == PreviewMode.DIFF -> SegmentStyle.DISABLED
                else -> SegmentStyle.PLAIN
            }
            if (shown.isNotEmpty()) segments += PreviewSegment(shown, style, index)
        }
    }
    if (cursor < original.length) {
        segments += PreviewSegment(original.substring(cursor), SegmentStyle.PLAIN, null)
    }
    return segments
}
