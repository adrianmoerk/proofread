package org.proofread.android

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.proofread.android.core.Hunk
import org.proofread.android.core.HunkKind
import org.proofread.android.core.PreviewMode
import org.proofread.android.core.PreviewSegment
import org.proofread.android.core.ProofreadPlan
import org.proofread.android.core.ReviewCounts
import org.proofread.android.core.ReviewState
import org.proofread.android.core.SegmentStyle
import org.proofread.android.core.buildPlan
import org.proofread.android.core.buildPreviewSegments

/** The same cases as PopupStateTests in tests/test_popup.py. */
class ReviewStateTest {
    private fun review(orig: String, model: String) = ReviewState(buildPlan(orig, model))

    private fun moved(reason: String = "moved-word") = ReviewState(
        ProofreadPlan(
            "heute geht", "geht heute",
            listOf(
                Hunk(0, 0, 6, "heute ", "", HunkKind.REWRITE, "moved-word", enabled = false, group = 1),
                Hunk(1, 10, 10, "", " heute", HunkKind.REWRITE, reason, enabled = false, group = 1),
            ),
        ),
    )

    @Test
    fun toggleEnableSafeAndUndo() {
        val state = review("ich muss das deployen und testen", "Ich muss das bereitstellen und testen.")
        assertEquals(ReviewCounts(enabled = 2, total = 3, blockedRewrites = 1), state.counts)
        assertEquals("Ich muss das deployen und testen.", state.currentText())

        assertFalse(state.toggle(0))
        assertTrue(state.toggle(1))
        assertEquals("ich muss das bereitstellen und testen.", state.currentText())
        assertTrue(state.undo())
        assertEquals("ich muss das deployen und testen.", state.currentText())

        assertTrue(state.enableAllSafe())
        assertEquals("Ich muss das deployen und testen.", state.currentText())
        assertFalse(state.enableAllSafe())
        assertTrue(state.undo())
        assertTrue(state.undo())
        assertFalse(state.canUndo)
        assertFalse(state.undo())
        assertFalse(state.toggle(7))
    }

    @Test
    fun changesDoNotTouchThePlanOrOldLists() {
        val state = review("ich", "Ich")
        val before = state.hunks
        state.toggle(0)
        assertTrue(before[0].enabled && state.plan.hunks[0].enabled)
        assertFalse(state.hunks[0].enabled)
    }

    @Test
    fun protectedSpansAreNeverEnabledTogether() {
        val state = review("https://example.com/foo", "https://example.com/Foo")
        assertFalse(state.enableAllSafe())
        assertFalse(state.enableRewrites())
        assertEquals(emptyList<Hunk>(), state.heldBack)
        assertFalse(state.hunks.single().enabled)
    }

    @Test
    fun enablingRewritesLeavesOtherChoicesAlone() {
        val state = review(
            "ich muss das deployen und /tmp/liste fixen", "Ich muss das bereitstellen und /tmp/Liste reparieren.",
        )
        state.toggle(0)
        assertEquals(2, state.heldBack.size)
        assertTrue(state.enableRewrites())
        assertEquals("ich muss das bereitstellen und /tmp/liste reparieren.", state.currentText())
        assertFalse(state.enableRewrites())
        assertTrue(state.undo())
        assertEquals("ich muss das deployen und /tmp/liste fixen.", state.currentText())
    }

    @Test
    fun theFirstHeldBackChangeIsSelected() {
        val state = review("ich muss das deployen", "Ich muss das bereitstellen")
        state.selectFirstHeldBack()
        assertEquals(1, state.selectedIndex)
        state.toggle(1)
        state.selectFirstHeldBack()
        assertEquals(0, state.selectedIndex)
        state.select(99)
        assertEquals(1, state.selectedIndex)
    }

    @Test
    fun ownWordingIsUsedAndUndoneTogetherWithToggles() {
        val state = review("ich muss das deployen", "Ich muss das bereitstellen")
        assertTrue(state.edit(1, "ausrollen"))
        state.toggle(0)
        assertTrue(state.edit(1, "verteilen"))
        assertFalse(state.edit(1, "verteilen"))
        assertFalse(state.edit(7, "x"))
        val texts = mutableListOf(state.currentText())
        while (state.undo()) texts += state.currentText()
        assertEquals(
            listOf(
                "ich muss das verteilen", "ich muss das ausrollen", "Ich muss das ausrollen", "Ich muss das deployen",
            ),
            texts,
        )
        assertEquals("bereitstellen", state.hunks[1].newText)
    }

    @Test
    fun ignoringAWordTurnsOffEveryChangeOfIt() {
        val state = review("das ouput und ouput hier", "Das Output und Output hier")
        assertTrue(state.ignoreWord(1))
        assertEquals(listOf(true, false, false), state.hunks.map { it.enabled })
        assertFalse(state.ignoreWord(2))
        assertTrue(state.undo())
        assertEquals(listOf(true, true, true), state.hunks.map { it.enabled })
    }

    @Test
    fun grammarIsHeldBackLikeARewrite() {
        val state = ReviewState(
            ProofreadPlan(
                "das gute", "Das guten",
                listOf(
                    Hunk(0, 0, 3, "das", "Das", HunkKind.CASE, enabled = false),
                    Hunk(1, 4, 8, "gute", "guten", HunkKind.GRAMMAR, "inflection", enabled = false),
                ),
            ),
        )
        assertEquals(listOf(1), state.heldBack.map { it.id })
        assertTrue(state.enableAllSafe())
        assertEquals("Das gute", state.currentText())
        assertTrue(state.enableRewrites())
        assertEquals("Das guten", state.currentText())
    }

    @Test
    fun bothHalvesOfAMovedWordGoTogether() {
        val state = moved()
        state.toggle(1)
        assertEquals("geht heute", state.currentText())
        state.toggle(0)
        assertEquals("heute geht", state.currentText())
        state.edit(1, " morgen")
        assertEquals("geht morgen", state.currentText())
        state.ignoreWord(0)
        assertEquals("heute geht", state.currentText())
        while (state.undo()) Unit
        assertTrue(state.enableRewrites())
        assertEquals("geht heute", state.currentText())
        assertEquals(emptyList<Hunk>(), moved("protected").heldBack)
    }

    @Test
    fun previewModes() {
        val plan = buildPlan("hallo welt", "Hallo, Welt.")
        fun segments(mode: PreviewMode, selected: Int = 0) =
            buildPreviewSegments(plan.original, plan.hunks, selected, mode)

        val output = segments(PreviewMode.OUTPUT)
        assertEquals("Hallo, Welt.", output.joinToString("") { it.text })
        assertEquals(listOf(SegmentStyle.INS_ACTIVE), output.filter { it.hunkIndex == 0 }.map { it.style })
        assertEquals(
            listOf(PreviewSegment("Hallo, Welt.", SegmentStyle.PLAIN, null)), segments(PreviewMode.PLAIN),
        )

        val diff = segments(PreviewMode.DIFF)
        assertEquals(
            listOf(SegmentStyle.DEL_ACTIVE, SegmentStyle.INS_ACTIVE),
            diff.filter { it.hunkIndex == 0 }.map { it.style },
        )
        val deleted = setOf(SegmentStyle.DEL, SegmentStyle.DEL_ACTIVE)
        assertEquals("Hallo, Welt.", diff.filter { it.style !in deleted }.joinToString("") { it.text })

        val comma = plan.hunks.indexOfFirst { it.newText == "," }
        assertEquals(
            listOf(SegmentStyle.ADDED_ACTIVE),
            segments(PreviewMode.OUTPUT, comma).filter { it.hunkIndex == comma }.map { it.style },
        )
    }

    @Test
    fun aBlockedLineBreakIsVisible() {
        val plan = buildPlan("zeile eins,\nund zwei", "zeile eins, und zwei")
        val index = plan.hunks.indexOfFirst { "\n" in it.origText }
        assertFalse(plan.hunks[index].enabled)
        val segments = buildPreviewSegments(plan.original, plan.hunks, index)
        assertTrue(segments.any { it.text == "↵" && it.style == SegmentStyle.REWRITE_ACTIVE })
    }
}
