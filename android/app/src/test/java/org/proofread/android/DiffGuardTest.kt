package org.proofread.android

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.proofread.android.core.HunkKind
import org.proofread.android.core.SpanTag
import org.proofread.android.core.TokenKind
import org.proofread.android.core.applyHunks
import org.proofread.android.core.buildPlan
import org.proofread.android.core.damerauLevenshtein
import org.proofread.android.core.dictionaryWord
import org.proofread.android.core.filterWithDictionary
import org.proofread.android.core.findProtectedSpans
import org.proofread.android.core.sanitizeModelOutput
import org.proofread.android.core.tokenize
import org.proofread.android.core.warningText
import java.text.Normalizer
import kotlin.random.Random

/** The same cases as tests/test_diff_guard.py. */
class DiffGuardTest {
    private fun assertApplied(orig: String, model: String, reason: String? = null) {
        val plan = buildPlan(orig, model)
        assertEquals(model, plan.apply())
        if (reason != null) assertTrue("$orig: $reason", plan.hunks.any { it.enabled && it.reason == reason })
    }

    private fun assertHeld(orig: String, model: String, reason: String? = null, kind: HunkKind = HunkKind.REWRITE) {
        val plan = buildPlan(orig, model)
        assertTrue(orig, plan.hunks.isNotEmpty())
        assertEquals(orig, plan.apply())
        if (reason != null) assertEquals(orig, setOf(kind to reason), plan.hunks.map { it.kind to it.reason }.toSet())
    }

    private fun assertResult(orig: String, model: String, expected: String) =
        assertEquals(expected, buildPlan(orig, model).apply())

    private fun nfd(text: String) = Normalizer.normalize(text, Normalizer.Form.NFD)

    private fun nfc(text: String) = Normalizer.normalize(text, Normalizer.Form.NFC)

    @Test
    fun caseAndPunctuationAreSafe() {
        val model = "Ich hab das eben getestet, und es funktioniert endlich ohne Probleme."
        val plan = buildPlan("ich hab das eben getestet und es funktioniert endlich ohne probleme", model)
        assertFalse(plan.suspicious)
        assertEquals(model, plan.apply())
        assertEquals(
            listOf(
                Triple("ich", "Ich", HunkKind.CASE),
                Triple("", ",", HunkKind.PUNCTUATION),
                Triple("probleme", "Probleme", HunkKind.CASE),
                Triple("", ".", HunkKind.PUNCTUATION),
            ),
            plan.hunks.map { Triple(it.origText, it.newText, it.kind) },
        )
        val withoutComma = plan.hunks.map { if (it.newText == ",") it.copy(enabled = false) else it }
        assertEquals(
            "Ich hab das eben getestet und es funktioniert endlich ohne Probleme.",
            applyHunks(plan.original, withoutComma),
        )
    }

    @Test
    fun rewritesAndTranslationsAreHeldBack() {
        val plan = buildPlan(
            "ich muss das noch schnell deployen und dann den parser fuer das json format fixen",
            "Ich muss das noch schnell bereitstellen und dann den Parser für das JSON-Format reparieren.",
        )
        assertEquals("Ich muss das noch schnell deployen und dann den Parser für das JSON-Format fixen.", plan.apply())
        assertEquals(
            listOf("deployen" to "bereitstellen", "fixen" to "reparieren"),
            plan.hunks.filter { !it.enabled }.map { it.origText to it.newText },
        )
    }

    @Test
    fun colloquialAndShortWordsStay() {
        assertResult(
            "ich hab nix gesehen mit dem kabel",
            "Ich habe nichts gesehen mir dem Kabel.",
            "Ich hab nix gesehen mit dem Kabel.",
        )
        for ((orig, model, expected) in listOf(
            Triple("das is gut", "Das ist gut.", "Das is gut."),
            Triple("ich geh los", "Ich gehe los.", "Ich geh los."),
            Triple("er hat zeit", "Er halt Zeit.", "Er hat Zeit."),
            Triple("der WAN port", "Der wann Port", "Der WAN Port"),
            Triple("Dr mueller", "der Müller", "Dr Müller"),
            Triple("the bug you found", "They bug your found", "the bug you found"),
        )) assertResult(orig, model, expected)
    }

    @Test
    fun umlautsTranspositionsAndTyposAreFixed() {
        assertApplied(
            "die groesse der festplatte passt wiel der server udn die datenbank laeuft",
            "Die Größe der Festplatte passt, weil der Server und die Datenbank läuft.",
            "umlaut/eszett",
        )
        assertApplied(
            "hall ich frage wan das kan und vielen dan fr die grose hilfe fure die ide mit ein par tipps " +
                "laueft es schon derr test",
            "Hallo, ich frage, wann das kann und vielen Dank für die Größe Hilfe für die Idee mit ein paar Tipps " +
                "läuft es schon der Test.",
            "transposition",
        )
        assertApplied("danke fur alles", "Danke für alles", "umlaut/eszett")
        assertResult("danke für alles", "Danke fur alles", "Danke für alles")
        assertResult("die Straße", "Die Strasse", "Die Straße")
    }

    @Test
    fun numbersKeepTheirValue() {
        assertResult(
            "der raid10 haengt an usb und hat 5tb",
            "Der RAID11 hängt an USB und hat 3tb.",
            "Der raid10 hängt an USB und hat 5tb.",
        )
        for ((orig, model) in listOf(
            "es sind -5 Grad" to "es sind 5 Grad",
            "es sind −5,5 Grad" to "es sind 5,5 Grad",
            "es sind 5 Grad" to "es sind -5 Grad",
            "es sind 3,5 Grad" to "es sind 35 Grad",
            "es sind 3,5 Grad" to "es sind 3.5 Grad",
            "es sind 10 000 Euro" to "es sind 10000 Euro",
        )) assertHeld(orig, model)
        assertApplied("es sind -5", "es sind -5.")
    }

    @Test
    fun urlsPathsFlagsAndCodeAreProtected() {
        val orig = "schau mal in ~/projekt/config/server.toml bei --cache-reuse und " +
            "https://example.com/foo_bar nach ob `enable_thinking` auf false steht"
        val result = buildPlan(
            orig,
            "Schau mal in ~/Projekt/config/Server.toml bei --Cache-Reuse und " +
                "https://example.com/Foo_bar. nach, ob `Enable_thinking` auf false steht.",
        ).apply()
        for (part in listOf(
            "~/projekt/config/server.toml", "--cache-reuse", "https://example.com/foo_bar ", "`enable_thinking`",
        )) assertTrue(part, part in result)
        assertTrue(result.startsWith("Schau mal") && result.endsWith("steht."))
        for ((before, after) in listOf(
            "siehe readme.md dazu" to "siehe README.md dazu",
            "siehe Notizen.TXT dazu" to "siehe Notizen.txt dazu",
            "nimm foo.bar dafür" to "nimm Foo.bar dafür",
            "nimm os.path dafür" to "nimm os. Path dafür",
            "siehe main.c dazu" to "siehe main.C dazu",
            "nimm enableThinking da" to "nimm enablethinking da",
            "mein iPhone da" to "mein IPhone da",
            "nimm max_tokens da" to "nimm Max_tokens da",
            "mail an anna@example.com da" to "mail an Anna@example.com da",
        )) assertHeld(before, after, "protected")
        assertApplied("das liegt auf gitHub", "das liegt auf GitHub")
        assertApplied("alles gut.ich komme", "Alles gut. Ich komme.")
        assertApplied("z.b. morgen", "z. B. morgen")
    }

    @Test
    fun wordsWithUmlautsHaveTheRightEdges() {
        // Fails if a regular expression only knows ASCII letters, or treats "ü" as a boundary.
        assertEquals(emptyList<Any>(), findProtectedSpans("größeAlt überall"))
        val path = findProtectedSpans("schön: ~/bücher/liste.txt").first()
        assertEquals(Triple(7, 25, SpanTag.PROTECTED), Triple(path.start, path.end, path.tag))
    }

    @Test
    fun fullStopAfterAUrlOnlyAtTheEndOfASentence() {
        assertApplied("siehe https://example.com/a", "siehe https://example.com/a.")
        assertApplied("siehe https://example.com/a dann geht es", "siehe https://example.com/a. Dann geht es")
        assertHeld("siehe https://example.com/a dann", "siehe https://example.com/a. dann", "protected")
        assertHeld("siehe https://example.com/a", "siehe https://example.com/a/", "protected")
    }

    @Test
    fun negationIsNeverFlippedButMayBeSpeltRight() {
        for ((orig, model) in listOf(
            "das ist möglich" to "das ist unmöglich",
            "das ist unmoeglich" to "das ist möglich",
            "ich habe keine zeit" to "ich habe eine zeit",
            "keine häuser" to "kleine häuser",
            "das geht nicht mehr" to "das geht mehr",
            "i do know" to "i don't know",
            "it can't work" to "it can work",
            "niemand war da" to "jemand war da",
        )) assertHeld(orig, model, "negation")
        for ((orig, model) in listOf(
            "das geht nciht mehr" to "das geht nicht mehr",
            "ich habe kiene zeit" to "ich habe keine zeit",
            "das ist unmoeglich" to "das ist unmöglich",
        )) assertApplied(orig, model)
    }

    @Test
    fun inflectionIsGrammarAndOff() {
        for ((orig, model) in listOf(
            "mit den hund" to "mit dem hund",
            "er ist in haus" to "er ist im haus",
            "wir gehen zu schule" to "wir gehen zur schule",
        )) assertHeld(orig, model, "inflection", HunkKind.GRAMMAR)
    }

    @Test
    fun lineBreaksStay() {
        val plan = buildPlan("erste zeile\nzweite zeile", "Erste Zeile\n\nZweite Zeile.")
        assertEquals("Erste Zeile\nZweite Zeile.", plan.apply())
        assertTrue(plan.hunks.any { it.reason == "newline-change" && !it.enabled })
    }

    @Test
    fun aListTurnedIntoProseStaysAList() {
        val list = "- point 1\n- point 2"
        assertResult(list, "Point 1, point 2.", "- Point 1\n- point 2.")
        assertResult(list, "- Point 1, - Point 2", "- Point 1\n- Point 2")
        assertResult("- point 1.\n- point 2", "- Point 1, - Point 2", "- Point 1.\n- Point 2")
        assertResult(list, "Point 1\nPoint 2", "- Point 1\n- Point 2")
        assertResult(list, "1. Point 1\n2. Point 2", "- Point 1\n- Point 2")
        assertResult(
            "hallo anna\n- milch\n- brot\ndanke",
            "Hallo Anna,\n\n* Milch\n* Brot\n\nDanke",
            "Hallo Anna\n- Milch\n- Brot\nDanke",
        )
        assertFalse(
            buildPlan("- rote milch\n- altes brot\n- neues bier", "rote milch\naltes brot\nneues bier").suspicious,
        )
    }

    @Test
    fun listMarkersAndIndentationAreHeld() {
        for ((orig, model) in listOf(
            "- eins\n- zwei" to "– eins\n— zwei",
            "– eins" to "eins",
            "* eins" to "- eins",
            "• eins" to "eins",
            "- eins" to "-  eins",
            "- eins" to "- - eins",
            "> - eins" to "> eins",
            "1. eins\n2. zwei" to "1) eins\n2) zwei",
            "1. eins" to "1 eins",
            "1.) eins" to "1. eins",
            "(1) eins" to "1) eins",
            "1.2. eins" to "1.2 eins",
            "a) eins" to "A) eins",
            "a) eins" to "a. eins",
            "ii) eins" to "ii. eins",
            "- [ ] eins" to "- [] eins",
            "- [ ] eins" to "- eins",
            "- [x] eins" to "- [X] eins",
            "- eins\n  - zwei" to "- eins\n- zwei",
            "- eins\n- zwei" to "- eins\n  - zwei",
            "eins\n    zwei" to "eins\nzwei",
            "eins\n\tzwei" to "eins\n    zwei",
            "so:\neins\nzwei" to "so:\n- eins\n- zwei",
            "so:\neins\nzwei" to "so:\n• eins\n• zwei",
            "so:\n1 eins\n2 zwei" to "so:\n1. eins\n2. zwei",
            "so:\neins\nzwei" to "so:\n  eins\n  zwei",
        )) assertHeld(orig, model)
        assertFalse(buildPlan("so\nfoo", "so\n- völlig").apply().startsWith("so\n-"))
    }

    @Test
    fun theTextOfAListItemIsStillCorrected() {
        for ((orig, model) in listOf(
            "- das haus" to "- Das Haus",
            "- https://example.org/a laeuft nich" to "- https://example.org/a läuft nicht.",
            "- hallo  welt" to "- hallo welt",
            "- eins\n- zwei" to "- eins,\n- zwei.",
            "- hallo" to "- \"hallo\"",
            "- das ist gut , oder" to "- Das ist gut, oder?",
            "  - das laeuft garnicht\n    - udn das" to "  - Das läuft gar nicht.\n    - Und das.",
            "1. das haus\n2. die tuer" to "1. Das Haus\n2. Die Tür",
            "a) das haus" to "a) Das Haus",
            "- [ ] das haus" to "- [ ] Das Haus",
            "- eins \n- zwei" to "- eins\n- zwei",
        )) assertApplied(orig, model)
    }

    @Test
    fun proseIsNoList() {
        for ((orig, model) in listOf(
            "hallo  welt" to "hallo welt",
            "z.b. morgen" to "z. B. morgen",
            "z. b. morgen" to "z. B. morgen",
            "Dr Mueller kommt" to "Dr. Müller kommt",
            "gut\nDr. mueller kommt" to "Gut.\nDr. Müller kommt.",
            "es waren\n5" to "Es waren\n5.",
            "das ist gut - oder" to "Das ist gut – oder?",
            "hallo welt" to "(hallo) „welt“",
            "hallo anna\nich komme" to "Hallo Anna,\nich komme.",
        )) assertApplied(orig, model)
        assertHeld("-5 Grad", "5 Grad", "protected")
        assertResult("das war gut\nbis dann", "Das war gut. Bis dann.", "Das war gut.\nBis dann.")
    }

    @Test
    fun wordsAreJoinedSplitAndHyphenated() {
        assertApplied("die daten bank verbindung laeuft", "Die Datenbankverbindung läuft.", "compound-join")
        assertApplied("der mail server laeuft auf dem fest netz", "Der mail-server läuft auf dem Festnetz.")
        assertApplied("das laeuft garnicht gut", "das läuft gar nicht gut", "word-split")
        assertHeld("nachdem essen", "nach dem essen", "rewrite")
        assertHeld("das autohaus da", "das auto haus da", "rewrite")
    }

    @Test
    fun apostrophesOnlyInContractions() {
        assertApplied(
            "i dont know if its ready, we cant wait", "I don't know if it's ready, we can’t wait", "apostrophe",
        )
        assertResult("omas kuchen", "Oma's Kuchen", "omas Kuchen")
    }

    @Test
    fun doubledWordsAreRemovedUnlessTheyAreFine() {
        assertApplied("das ist ist gut", "das ist gut", "doubled-word")
        assertApplied("The the server", "The server", "doubled-word")
        assertFalse(buildPlan("Leute, die die Tür öffnen", "Leute, die Tür öffnen").hunks.any { it.enabled })
        assertFalse(buildPlan("das ist mal gut", "das ist gut").hunks.any { it.enabled })
    }

    @Test
    fun aDictionaryKeepsRealWordsApart() {
        assertEquals("real-word-swap", buildPlan("adapt", "adopt") { true }.hunks.single().reason)
        assertEquals("adopt", buildPlan("adapt", "adopt") { it == "adopt" }.apply())
        assertEquals("dass", buildPlan("das", "dass") { true }.apply())
    }

    @Test
    fun movedWordsBelongTogether() {
        val plan = buildPlan("ich habe heute das buch gelesen", "ich habe das buch heute gelesen")
        assertEquals(listOf(1 to false, 1 to false), plan.hunks.map { it.group to it.enabled })
        assertEquals("ich habe das buch heute gelesen", applyHunks(plan.original, plan.hunks.map { it.copy(enabled = true) }))
        val other = buildPlan("ich kam heute an. wir gehen dann", "ich kam an. wir gehen heute dann")
        other.hunks.forEach { assertNull(it.group) }
    }

    @Test
    fun wrappedAnswersAreUnwrapped() {
        assertResult("  hallo welt\n", "```\nHallo, Welt!\n```", "  Hallo, Welt!\n")
        assertEquals("```\na\n```", sanitizeModelOutput("```\na\n```", "```\na\n```"))
    }

    @Test
    fun suspiciousAnswersAreSwitchedOff() {
        val orig = "ich teste gerade ob der lokale server schnell genug antwortet"
        val long = buildPlan(
            orig,
            "Natürlich! Hier ist dein korrigierter Text mit ausführlicher Erklärung, warum Großschreibung im Deutschen " +
                "wichtig ist: Ich teste gerade, ob der lokale Server schnell genug antwortet. Melde dich gerne!",
        )
        assertTrue(long.suspicious)
        assertEquals(orig, long.apply())
        assertTrue(long.warning.startsWith("Modellantwort weicht stark in der Länge ab (Faktor "))
        assertTrue(warningText(long.warning, german = false).startsWith("The answer has a very different length"))

        val rewritten = buildPlan("wir sollten morgen darüber reden", "man könnte bald darüber sprechen")
        assertTrue(rewritten.suspicious)
        assertEquals(
            "Modell hat große Teile umformuliert — Umformulierungen bleiben blockiert.", rewritten.warning,
        )

        val empty = buildPlan("hallo", " ")
        assertTrue(empty.suspicious)
        assertFalse(empty.hasChanges)
    }

    @Test
    fun correctTextHasNoHunks() {
        assertFalse(buildPlan("Das ist korrekt.", "Das ist korrekt.").hasChanges)
        assertFalse(buildPlan("a\r\nb", "a\nb").hasChanges)
        assertFalse(buildPlan(" \n", "x").hasChanges)
    }

    @Test
    fun tokenizingLosesNothing() {
        for (text in listOf(
            "10\u00a0km", "a\rb\r\nc\nd", "a\u000cb\u000bc", "a\u2028b\u2029c\u0085d", "a\u200bb\u00adc",
            "a\u0308pfel \u0308", "foo_bar \uD83D\uDC69\u200D\uD83D\uDCBB ½", "", " \t\u3000 ",
        )) {
            val tokens = tokenize(text)
            assertEquals(text, tokens.joinToString("") { it.text })
            tokens.forEach { assertEquals(it.text, text.substring(it.start, it.end)) }
        }
        assertEquals(
            listOf(
                TokenKind.WORD, TokenKind.SPACE, TokenKind.WORD, TokenKind.NEWLINE, TokenKind.SPACE, TokenKind.PUNCT,
            ),
            tokenize("a\u0308b\u00a0\u202fc\r\u2028.").map { it.kind },
        )
    }

    @Test
    fun specialSpacesAndUnicodeNormalizationSurvive() {
        assertResult(
            "es sind 10\u00a0km bis z.\u202fB. koeln",
            "Es sind 10 km bis z. B. Köln",
            "Es sind 10\u00a0km bis z.\u202fB. Köln",
        )
        val orig = nfd("die größe läuft über das ding")
        assertFalse(buildPlan(orig, nfc(orig)).hasChanges)
        val plan = buildPlan(orig, "Die Größe läuft über das Ding.")
        assertEquals(listOf("Die", "Größe", "Ding", "."), plan.hunks.map { it.newText })
        plan.hunks.forEach { assertEquals(it.origText, orig.substring(it.origStart, it.origEnd)) }
    }

    @Test
    fun allHunksTogetherGiveTheModelOutput() {
        val random = Random(7)
        val parts = listOf(
            "ich", "Ich", "daten", "bank", "datenbank", "größe", "groesse", "garnicht", "gar", "nicht", "-", "5",
            ".", ",", "!", " ", " ", " ", "\n", "\n\n", "https://example.com/a", "foo.bar", "don't", "dont",
        )
        for (length in List(400) { 12 } + List(10) { 500 }) {
            val orig = List(length) { parts.random(random) }
            val model = orig.filter { random.nextDouble() > 0.05 }
                .map { if (random.nextDouble() < 0.1) parts.random(random) else it }
            val plan = buildPlan(orig.joinToString(""), model.joinToString(""))
            if (plan.original.isBlank() || plan.modelOutput.isBlank()) continue
            assertEquals(plan.modelOutput, applyHunks(plan.original, plan.hunks.map { it.copy(enabled = true) }))
        }
    }

    @Test
    fun longRepetitiveTextIsAligned() {
        val line = "ich hab das eben getestet und es laeuft leider nciht "
        val fixed = "Ich hab das eben getestet, und es läuft leider nicht. "
        for (end in listOf("", "\n")) {
            assertEquals((fixed + end).repeat(75).trim(), buildPlan((line + end).repeat(75), (fixed + end).repeat(75)).apply().trim())
        }
    }

    @Test
    fun editDistanceCountsSwappedLettersOnce() {
        assertEquals(1, damerauLevenshtein("wiel", "weil"))
        assertEquals(10, damerauLevenshtein("deployen", "bereitstellen"))
    }

    @Test
    fun personalDictionaryDropsHunks() {
        val plan = buildPlan("das ouput ist hier. und das ouput auch.", "Das Output ist hier. Und das Output auch.")
        val filtered = filterWithDictionary(plan, listOf("Ouput", ""))
        assertEquals("Das ouput ist hier. Und das ouput auch.", filtered.apply())
        assertEquals(filtered.hunks.indices.toList(), filtered.hunks.map { it.id })
        assertEquals(plan, filterWithDictionary(plan, listOf("anderes")))

        // The other half of a moved word goes too.
        val moved = buildPlan("ich habe heute das buch gelesen", "ich habe das buch heute gelesen")
        assertFalse(filterWithDictionary(moved, listOf("heute")).hasChanges)
    }

    @Test
    fun onlyWordsGoInTheDictionary() {
        assertEquals("Neu York", dictionaryWord(" Neu \n York "))
        for (text in listOf("", " , ", "# Kommentar")) assertNull(dictionaryWord(text))
    }
}
