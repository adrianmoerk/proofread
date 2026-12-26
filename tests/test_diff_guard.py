"""Unit tests for the German/Denglisch diff-guard engine."""

from __future__ import annotations

import unittest

from proofread.diff_guard import apply_hunks, build_plan, damerau_levenshtein


class DiffGuardTests(unittest.TestCase):
    def test_lowercase_german_case_and_punctuation(self) -> None:
        orig = "ich hab das eben getestet und es funktioniert endlich ohne probleme"
        model = "Ich hab das eben getestet, und es funktioniert endlich ohne Probleme."
        plan = build_plan(orig, model)

        self.assertFalse(plan.suspicious)
        self.assertEqual(plan.apply(), model)
        kinds = {(h.orig_text, h.new_text): (h.kind, h.enabled) for h in plan.hunks}
        self.assertEqual(kinds[("ich", "Ich")], ("case", True))
        self.assertEqual(kinds[("", ",")], ("punctuation", True))
        self.assertEqual(kinds[("probleme", "Probleme")], ("case", True))
        self.assertEqual(kinds[("", ".")], ("punctuation", True))

        # Toggling off the comma keeps capitalization and final period intact.
        for h in plan.hunks:
            if h.new_text == ",":
                h.enabled = False
        self.assertEqual(
            plan.apply(),
            "Ich hab das eben getestet und es funktioniert endlich ohne Probleme.",
        )

    def test_blocks_denglisch_rewrites_and_translations(self) -> None:
        orig = "ich muss das noch schnell deployen und dann den parser fuer das json format fixen"
        bad_model = (
            "Ich muss das noch schnell bereitstellen und dann den Parser für das JSON-Format reparieren."
        )
        plan = build_plan(orig, bad_model)

        self.assertEqual(
            plan.apply(),
            "Ich muss das noch schnell deployen und dann den Parser für das JSON-Format fixen.",
        )
        blocked = [h for h in plan.hunks if not h.enabled]
        self.assertEqual([(h.orig_text, h.new_text, h.kind) for h in blocked], [
            ("deployen", "bereitstellen", "rewrite"),
            ("fixen", "reparieren", "rewrite"),
        ])

    def test_umlaut_eszett_and_transposition_typos(self) -> None:
        orig = "die groesse der festplatte passt wiel der server udn die datenbank laeuft"
        model = "Die Größe der Festplatte passt, weil der Server und die Datenbank läuft."
        plan = build_plan(orig, model)

        self.assertEqual(plan.apply(), model)
        by_orig = {h.orig_text: h for h in plan.hunks if h.orig_text}
        self.assertEqual(by_orig["groesse"].kind, "typo")
        self.assertEqual(by_orig["wiel"].kind, "typo")
        self.assertEqual(by_orig["udn"].kind, "typo")
        self.assertEqual(by_orig["laeuft"].kind, "typo")
        self.assertEqual(by_orig["festplatte"].kind, "case")

    def test_blocks_colloquial_and_short_word_rewrites(self) -> None:
        orig = "ich hab nix gesehen mit dem kabel"
        model = "Ich habe nichts gesehen mir dem Kabel."
        plan = build_plan(orig, model)

        # "hab -> habe", "nix -> nichts", "mit -> mir" must ALL be blocked!
        self.assertEqual(plan.apply(), "Ich hab nix gesehen mit dem Kabel.")

    def test_blocks_digit_mutations(self) -> None:
        orig = "der raid10 haengt an usb und hat 5tb"
        model = "Der RAID11 hängt an USB und hat 3tb."
        plan = build_plan(orig, model)

        self.assertEqual(plan.apply(), "Der raid10 hängt an USB und hat 5tb.")

    def test_atomic_split_word_plus_trailing_punctuation(self) -> None:
        orig = "das laeuft super"
        model = "Das läuft, super!"
        plan = build_plan(orig, model)

        self.assertEqual(plan.apply(), model)
        # Ensure "laeuft -> läuft" (typo) and "" -> "," (punctuation) are separate hunks!
        pairs = [(h.orig_text, h.new_text, h.kind) for h in plan.hunks]
        self.assertIn(("laeuft", "läuft", "typo"), pairs)
        self.assertIn(("", ",", "punctuation"), pairs)
        self.assertIn(("", "!", "punctuation"), pairs)

    def test_protected_spans_urls_paths_flags_code(self) -> None:
        orig = (
            "schau mal in ~/projekt/config/server.toml bei --cache-reuse und "
            "https://example.com/foo_bar nach ob `enable_thinking` auf false steht"
        )
        # Aggressive model tries to mangle paths, flags, URL, and inline code.
        bad_model = (
            "Schau mal in ~/Projekt/config/Server.toml bei --Cache-Reuse und "
            "https://example.com/Foo_bar. nach, ob `Enable_thinking` auf false steht."
        )
        plan = build_plan(orig, bad_model)
        result = plan.apply()

        self.assertIn("~/projekt/config/server.toml", result)
        self.assertIn("--cache-reuse", result)
        self.assertIn("https://example.com/foo_bar ", result)
        self.assertIn("`enable_thinking`", result)
        self.assertTrue(result.startswith("Schau mal"))
        self.assertTrue(result.endswith("steht."))

    def test_german_compound_join_and_hyphenation(self) -> None:
        orig = "der mail server laeuft auf dem fest netz"
        model = "Der mail-server läuft auf dem Festnetz."
        plan = build_plan(orig, model)
        self.assertEqual(plan.apply(), model)

    def test_preserves_whitespace_and_strips_code_fence(self) -> None:
        orig = "  hallo welt\n"
        model = "```\nHallo, Welt!\n```"
        plan = build_plan(orig, model)
        self.assertEqual(plan.apply(), "  Hallo, Welt!\n")

    def test_suspicious_length_drift_disables_all_hunks(self) -> None:
        orig = "ich teste gerade ob der lokale server schnell genug antwortet"
        hallucinated = (
            "Natürlich! Hier ist dein korrigierter Text mit ausführlicher Erklärung, "
            "warum Großschreibung im Deutschen wichtig ist: Ich teste gerade, ob der "
            "lokale Server schnell genug antwortet. Melde dich gerne bei weiteren Fragen!"
        )
        plan = build_plan(orig, hallucinated)
        self.assertTrue(plan.suspicious)
        self.assertFalse(plan.has_enabled_changes)
        self.assertEqual(plan.apply(), orig)

    def test_no_changes_produces_empty_hunk_list(self) -> None:
        orig = "Das ist bereits korrekt geschrieben."
        plan = build_plan(orig, orig)
        self.assertFalse(plan.has_changes)
        self.assertEqual(plan.apply(), orig)

    def test_damerau_levenshtein_transposition(self) -> None:
        self.assertEqual(damerau_levenshtein("wiel", "weil"), 1)
        self.assertEqual(damerau_levenshtein("funktinoiert", "funktioniert"), 1)
        self.assertEqual(damerau_levenshtein("deployen", "bereitstellen"), 10)

    def test_apply_hunks_selective_toggle(self) -> None:
        orig = "hallo welt wie gehts"
        model = "Hallo, Welt! Wie geht's?"
        plan = build_plan(orig, model)
        # Disable only the first hunk ("hallo" -> "Hallo").
        plan.hunks[0].enabled = False
        result = apply_hunks(orig, plan.hunks)
        self.assertTrue(result.startswith("hallo,"))

    def test_leading_punct_replace_plus_insert_preserves_order(self) -> None:
        orig = "test (welt"
        model = "Test [foo welt"
        plan = build_plan(orig, model)
        for h in plan.hunks:
            h.enabled = True
        self.assertEqual(plan.apply(), "Test [foo welt")

    def test_blank_line_mutation_blocked_as_rewrite(self) -> None:
        orig = "erste zeile\nzweite zeile"
        model = "Erste Zeile\n\nZweite Zeile."
        plan = build_plan(orig, model)
        self.assertEqual(plan.apply(), "Erste Zeile\nZweite Zeile.")
        self.assertTrue(any(h.reason == "newline-change" and not h.enabled for h in plan.hunks))

    def test_english_contractions_are_safe_but_other_apostrophes_are_not(self) -> None:
        plan = build_plan("i dont know if its ready, we cant wait", "I don't know if it's ready, we can’t wait")
        self.assertEqual(plan.apply(), "I don't know if it's ready, we can’t wait")
        self.assertEqual({h.reason for h in plan.hunks}, {"capitalization", "apostrophe"})
        self.assertEqual(build_plan("omas kuchen", "Oma's Kuchen").apply(), "omas Kuchen")
        self.assertEqual(build_plan("das autot nicht", "das Auto t nicht").apply(), "das autot nicht")

    def test_eszett_upgrade_allowed_but_downgrade_blocked(self) -> None:
        up = build_plan("die strasse", "Die Straße")
        self.assertEqual(up.apply(), "Die Straße")

        down = build_plan("die Straße", "Die Strasse")
        self.assertEqual(down.apply(), "Die Straße")
        self.assertTrue(any(h.orig_text == "Straße" and not h.enabled for h in down.hunks))

    def test_short_word_typos_allowed_while_rewrites_and_acronyms_stay_blocked(self) -> None:
        # Missing letter, doubled letter, missing inner vowel, and umlaut+typo combinations.
        orig = (
            "hall ich frage wan das kan und vielen dan fr die grose hilfe "
            "fure die ide mit ein par tipps laueft es schon derr test"
        )
        model = (
            "Hallo, ich frage, wann das kann und vielen Dank für die Größe Hilfe "
            "für die Idee mit ein paar Tipps läuft es schon der Test."
        )
        plan = build_plan(orig, model)
        self.assertEqual(plan.apply(), model)
        by_orig = {h.orig_text: h for h in plan.hunks if h.orig_text}
        for word in ("hall", "wan", "kan", "dan", "fr", "grose", "fure", "ide", "par", "laueft", "derr"):
            self.assertEqual(by_orig[word].kind, "typo", word)
            self.assertTrue(by_orig[word].enabled, word)

        # Single-char diacritic upgrades (including 3-letter words), never downgrades.
        self.assertEqual(build_plan("danke fur alles", "Danke für alles").apply(), "Danke für alles")
        self.assertEqual(build_plan("danke für alles", "Danke fur alles").apply(), "Danke für alles")

        # German das/dass, den/denn, wen/wenn doubled-letter spelling fixes.
        self.assertEqual(
            build_plan("ich glaube das er den fehler findet wen es klappt", "Ich glaube, dass er denn Fehler findet, wenn es klappt.").apply(),
            "Ich glaube, dass er denn Fehler findet, wenn es klappt.",
        )

        # Colloquialisms, meaning-changing short words, and acronyms remain blocked.
        for src, bad, expected in (
            ("das is gut", "Das ist gut.", "Das is gut."),
            ("ich geh los", "Ich gehe los.", "Ich geh los."),
            ("ein test", "Eine Test", "ein Test"),
            ("er hat zeit", "Er halt Zeit.", "Er hat Zeit."),
            ("wir testen das", "Wird testen das.", "wir testen das."),
            ("der WAN port", "Der wann Port", "Der WAN Port"),
            ("Dr mueller", "der Müller", "Dr Müller"),
            ("der PR fehlt", "Der per fehlt", "Der PR fehlt"),
            ("the bug you found", "They bug your found", "the bug you found"),
        ):
            with self.subTest(src=src, bad=bad):
                self.assertEqual(build_plan(src, bad).apply(), expected)


if __name__ == "__main__":
    unittest.main()
