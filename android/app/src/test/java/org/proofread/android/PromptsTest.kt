package org.proofread.android

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.proofread.android.core.Preset
import org.proofread.android.core.Prompts
import org.proofread.android.core.systemPrompt
import java.io.File

class PromptsTest {
    @Test
    fun promptsAreByteIdenticalToTheDesktop() {
        // Gradle runs unit tests in android/app.
        val python = File("../../src/proofread/prompts.py").readText()
        for ((name, prompt) in listOf("DE_EN" to Prompts.DE_EN, "DE" to Prompts.DE, "EN" to Prompts.EN)) {
            assertTrue(name, "\n$name = \"\"\"$prompt\"\"\"\n" in python)
        }
    }

    @Test
    fun customPromptIsUsedUnlessItIsEmpty() {
        assertEquals("Nur Kommas.", systemPrompt(Preset.CUSTOM, " Nur Kommas.\n"))
        assertEquals(Prompts.DE_EN, systemPrompt(Preset.CUSTOM, "  "))
        assertEquals(Prompts.EN, systemPrompt(Preset.EN, "Nur Kommas."))
    }

    @Test
    fun presetIdsAreTheOnesFromConfigJson() {
        assertEquals(listOf("de-en", "de", "en", "custom"), Preset.entries.map { it.id })
        assertEquals(Preset.DE_EN, Preset.fromId("unknown"))
    }
}
