"""Unit tests for the German/Denglisch diff-guard engine."""

from __future__ import annotations

import random
import re
import time
import unicodedata
import unittest
from unittest import mock

from proofread.diff_guard import Hunk, apply_hunks, build_plan, damerau_levenshtein, find_protected_spans, tokenize


class GuardTestCase(unittest.TestCase):
    """Without the dictionaries of the system, so that every machine gets the same results."""

    def setUp(self) -> None:
        patcher = mock.patch("proofread.diff_guard.is_known_word", lambda word: False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def assert_applied(self, orig: str, model: str, reason: str | None = None) -> None:
        plan = build_plan(orig, model)
        self.assertEqual(plan.apply(), model)
        if reason:
            self.assertIn(reason, [h.reason for h in plan.hunks if h.enabled])

    def assert_held(self, orig: str, model: str, reason: str | None = None, kind: str = "rewrite") -> None:
        plan = build_plan(orig, model)
        self.assertTrue(plan.hunks)
        self.assertEqual(plan.apply(), orig)
        if reason:
            self.assertEqual({(h.kind, h.reason) for h in plan.hunks}, {(kind, reason)})


class DiffGuardTests(GuardTestCase):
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


class TokenizerTests(GuardTestCase):
    def test_nothing_gets_lost(self) -> None:
        for text in (
            "10\u00a0km", "z.\u202fB.", "a\rb\r\nc\nd", "a\fb\vc", "a\u2028b\u2029c\x85d", "a\u200bb\u00adc",
            "a\u0308pfel \u0308", "foo_bar 👩‍💻 ½", "", " \t\u3000 ",
        ):  # fmt: skip
            with self.subTest(text=text):
                tokens = tokenize(text)
                self.assertEqual("".join(t.text for t in tokens), text)
                self.assertTrue(all(text[t.start : t.end] == t.text for t in tokens))

    def test_kinds(self) -> None:
        self.assertEqual(
            [t.kind for t in tokenize("a\u0308b\u00a0\u202fc\r\u2028.")],
            ["WORD", "SPACE", "WORD", "NEWLINE", "SPACE", "PUNCT"],
        )

    def test_non_breaking_spaces_survive(self) -> None:
        plan = build_plan("es sind 10\u00a0km bis z.\u202fB. koeln", "Es sind 10 km bis z. B. Köln")
        self.assertEqual(plan.apply(), "Es sind 10\u00a0km bis z.\u202fB. Köln")
        self.assertEqual(len(plan.hunks), 2)

    def test_decomposed_unicode(self) -> None:
        orig = unicodedata.normalize("NFD", "die größe läuft über das ding")
        self.assertFalse(build_plan(orig, "die größe läuft über das ding").has_changes)

        plan = build_plan(orig, "Die Größe läuft über das Ding.")
        self.assertEqual([h.new_text for h in plan.hunks], ["Die", "Größe", "Ding", "."])
        for h in plan.hunks:
            self.assertEqual(orig[h.orig_start : h.orig_end], h.orig_text)
        self.assertEqual(unicodedata.normalize("NFC", plan.apply()), "Die Größe läuft über das Ding.")

    def test_protected_spans_in_decomposed_unicode(self) -> None:
        orig = unicodedata.normalize("NFD", "schön: ~/bücher/liste.txt")
        start, end, _ = find_protected_spans(orig)[0]
        self.assertEqual(unicodedata.normalize("NFC", orig[start:end]), "~/bücher/liste.txt")


class SafetyTests(GuardTestCase):
    def test_negation_is_never_flipped(self) -> None:
        for orig, model in (
            ("das ist möglich", "das ist unmöglich"),
            ("das ist unmöglich", "das ist möglich"),
            ("das ist unmoeglich", "das ist möglich"),
            ("ich habe keine zeit", "ich habe eine zeit"),
            ("ich habe eine zeit", "ich habe keine zeit"),
            ("mit keinem wort", "mit einem wort"),
            ("keine häuser", "kleine häuser"),
            ("das geht nicht mehr", "das geht mehr"),
            ("das geht mehr", "das geht nicht mehr"),
            ("this is not good", "this is good"),
            ("i do know", "i don't know"),
            ("it can't work", "it can work"),
            ("it doesnt work", "it does work"),
            ("this is possible", "this is impossible"),
            ("i never saw it", "i ever saw it"),
            ("niemand war da", "jemand war da"),
        ):
            with self.subTest(orig=orig, model=model):
                self.assert_held(orig, model, "negation")

    def test_misspelt_negations_are_fixed(self) -> None:
        for orig, model in (
            ("das geht nciht mehr", "das geht nicht mehr"),
            ("ich habe kiene zeit", "ich habe keine zeit"),
            ("das ist unmöglch", "das ist unmöglich"),
            ("das ist unmoeglich", "das ist unmöglich"),
            ("i dont know", "i don't know"),
        ):
            with self.subTest(orig=orig):
                self.assert_applied(orig, model)

    def test_numbers_keep_their_value(self) -> None:
        for orig, model in (
            ("es sind -5 Grad", "es sind 5 Grad"),
            ("-5 Grad", "5 Grad"),
            ("es sind −5,5 Grad", "es sind 5,5 Grad"),
            ("es sind +5 Grad", "es sind -5 Grad"),
            ("es sind 5 Grad", "es sind -5 Grad"),
            ("es sind 3,5 Grad", "es sind 35 Grad"),
            ("es sind 3,5 Grad", "es sind 3.5 Grad"),
            ("es sind 10 000 Euro", "es sind 10000 Euro"),
        ):
            with self.subTest(orig=orig, model=model):
                self.assert_held(orig, model)
        self.assert_applied("es sind -5", "es sind -5.")

    def test_file_names_and_dotted_names_are_protected(self) -> None:
        for orig, model in (
            ("siehe readme.md dazu", "siehe README.md dazu"),
            ("config.json fehlt", "Config.json fehlt"),
            ("siehe Notizen.TXT dazu", "siehe Notizen.txt dazu"),
            ("nimm foo.bar dafür", "nimm Foo.bar dafür"),
            ("nimm os.path dafür", "nimm os. Path dafür"),
            ("siehe main.c dazu", "siehe main.C dazu"),
        ):
            with self.subTest(orig=orig):
                self.assert_held(orig, model, "protected")
        self.assert_applied("siehe readme.md", "siehe readme.md.")

    def test_missing_space_after_a_sentence_is_no_dotted_name(self) -> None:
        self.assert_applied("alles gut.ich komme", "Alles gut. Ich komme.")
        self.assert_applied("z.b. morgen", "z. B. morgen")

    def test_two_real_words_are_not_swapped(self) -> None:
        for orig, new in (("Meier", "Meyer"), ("adapt", "adopt"), ("machte", "macht"), ("contract", "contact")):
            with self.subTest(orig=orig):
                plan = build_plan(orig, new, is_known=lambda word: True)
                self.assertEqual([(h.kind, h.enabled, h.reason) for h in plan.hunks], [
                    ("rewrite", False, "real-word-swap"),
                ])
                # A typo is not in the dictionary, and without a dictionary nothing changes.
                self.assertEqual(build_plan(orig, new, is_known=lambda word: word == new.lower()).apply(), new)
                self.assertEqual(build_plan(orig, new).apply(), new)

    def test_common_real_word_typos_are_still_fixed(self) -> None:
        for orig, new in (("das", "dass"), ("seit", "seid"), ("den", "denn"), ("wen", "wenn"), ("wieder", "wider")):
            for a, b in ((orig, new), (new, orig)):
                with self.subTest(orig=a, new=b):
                    self.assertEqual(build_plan(a, b, is_known=lambda word: True).apply(), b)
        for orig, new in (("fr", "für"), ("par", "paar"), ("gemach", "gemacht"), ("form", "from")):
            with self.subTest(orig=orig):
                self.assertEqual(build_plan(orig, new, is_known=lambda word: True).apply(), new)


class ValidFixTests(GuardTestCase):
    def test_word_splits(self) -> None:
        for orig, model in (
            ("das laeuft garnicht gut", "das läuft gar nicht gut"),
            ("Garkeinen plan", "Gar keinen plan"),
            ("thanks alot for it", "thanks a lot for it"),
            ("atleast it works", "at least it works"),
            ("zumbeispiel morgen", "zum Beispiel morgen"),
            ("sodass es geht", "so dass es geht"),
        ):
            with self.subTest(orig=orig):
                self.assert_applied(orig, model, "word-split")
        self.assert_held("das autohaus da", "das auto haus da", "rewrite")
        self.assert_held("nachdem essen", "nach dem essen", "rewrite")

    def test_compound_joins(self) -> None:
        self.assert_applied(
            "die daten bank verbindung laeuft", "Die Datenbankverbindung läuft.", "compound-join"
        )
        self.assert_applied("der fest netz anschluss kasten", "der Festnetzanschlusskasten")
        self.assert_held("a bc de fg hi", "abcdefghi")
        self.assert_held("Hallo. Welt", "HalloWelt")

    def test_doubled_words(self) -> None:
        for orig, model in (
            ("das ist ist gut", "das ist gut"),
            ("the the server", "the server"),
            ("The the server", "The server"),
            ("ich komme komme", "ich komme"),
            ("das geht nicht nicht", "das geht nicht"),
            ("es ist ist ist so", "es ist so"),
        ):
            with self.subTest(orig=orig):
                self.assert_applied(orig, model, "doubled-word")
        for orig, model in (
            ("Leute, die die Tür öffnen", "Leute, die Tür öffnen"),
            ("i know that that works", "i know that works"),
            ("das ist, ist gut", "das ist, gut"),
            ("das ist mal gut", "das ist gut"),
        ):
            with self.subTest(orig=orig):
                self.assertIn(("rewrite", False), [(h.kind, h.enabled) for h in build_plan(orig, model).hunks])

    def test_grammar_is_its_own_kind_and_off(self) -> None:
        for orig, model in (
            ("mit den hund", "mit dem hund"),
            ("ich sehe ein hund", "ich sehe einen hund"),
            ("ich sehe eine hund", "ich sehe einen hund"),
            ("er ist in haus", "er ist im haus"),
            ("er ist an see", "er ist am see"),
            ("wir gehen zu schule", "wir gehen zur schule"),
        ):
            with self.subTest(orig=orig):
                self.assert_held(orig, model, "inflection", kind="grammar")

    def test_capital_letter_of_a_camel_case_name(self) -> None:
        self.assert_applied("das liegt auf gitHub", "das liegt auf GitHub")
        for orig, model in (
            ("mein iPhone da", "mein IPhone da"),
            ("nimm enableThinking da", "nimm enablethinking da"),
            ("siehe gitHub.com/a da", "siehe GitHub.com/a da"),
        ):
            with self.subTest(orig=orig):
                self.assert_held(orig, model, "protected")

    def test_full_stop_after_a_url(self) -> None:
        for orig, model in (
            ("siehe https://example.com/a", "siehe https://example.com/a."),
            ("siehe https://example.com/a\ndanke", "siehe https://example.com/a.\ndanke"),
            ("siehe https://example.com/a dann geht es", "siehe https://example.com/a. Dann geht es"),
            ("siehe https://example.com/a, Danke", "siehe https://example.com/a. Danke"),
        ):
            with self.subTest(orig=orig):
                self.assert_applied(orig, model)
        self.assert_held("siehe https://example.com/a dann", "siehe https://example.com/a. dann", "protected")
        self.assert_held("siehe https://example.com/a", "siehe https://example.com/a/", "protected")


class ListTests(GuardTestCase):
    def assert_result(self, orig: str, model: str, expected: str) -> None:
        self.assertEqual(build_plan(orig, model).apply(), expected)

    def test_a_list_turned_into_prose_stays_a_list(self) -> None:
        for orig, model, expected in (
            ("- point 1\n- point 2", "Point 1, point 2.", "- Point 1\n- point 2."),
            ("- point 1\n- point 2", "- Point 1, - Point 2", "- Point 1\n- Point 2"),
            ("- point 1.\n- point 2", "- Point 1, - Point 2", "- Point 1.\n- Point 2"),
            ("- point 1\n- point 2", "Point 1\nPoint 2", "- Point 1\n- Point 2"),
            ("- point 1\n- point 2", "1. Point 1\n2. Point 2", "- Point 1\n- Point 2"),
            ("hallo anna\n- milch\n- brot\ndanke", "Hallo Anna,\n\n* Milch\n* Brot\n\nDanke",
             "Hallo Anna\n- Milch\n- Brot\nDanke"),
        ):  # fmt: skip
            with self.subTest(model=model):
                self.assert_result(orig, model, expected)

    def test_markers_and_indentation_are_held(self) -> None:
        for orig, model in (
            ("- eins\n- zwei", "– eins\n— zwei"),
            ("– eins", "eins"),
            ("* eins", "- eins"),
            ("• eins", "eins"),
            ("- eins", "-  eins"),
            ("- eins", "- - eins"),
            ("> - eins", "> eins"),
            ("1. eins\n2. zwei", "1) eins\n2) zwei"),
            ("1. eins", "1 eins"),
            ("1.) eins", "1. eins"),
            ("(1) eins", "1) eins"),
            ("1.2. eins", "1.2 eins"),
            ("a) eins", "A) eins"),
            ("a) eins", "a. eins"),
            ("ii) eins", "ii. eins"),
            ("- [ ] eins", "- [] eins"),
            ("- [ ] eins", "- eins"),
            ("- [x] eins", "- [X] eins"),
            ("- eins\n  - zwei", "- eins\n- zwei"),
            ("- eins\n- zwei", "- eins\n  - zwei"),
            ("eins\n    zwei", "eins\nzwei"),
            ("eins\n\tzwei", "eins\n    zwei"),
        ):
            with self.subTest(orig=orig, model=model):
                self.assert_held(orig, model)

    def test_no_new_markers(self) -> None:
        for orig, model in (
            ("eins\nzwei", "- eins\n- zwei"),
            ("eins\nzwei", "• eins\n• zwei"),
            ("1 eins\n2 zwei", "1. eins\n2. zwei"),
            ("eins\nzwei", "  eins\n  zwei"),
        ):
            with self.subTest(model=model):
                self.assert_result("so:\n" + orig, "so:\n" + model, "so:\n" + orig)
        # The dash alone would be left if the word behind it is replaced too.
        self.assertFalse(build_plan("so\nfoo", "so\n- völlig").apply().startswith("so\n-"))

    def test_the_text_of_an_item_is_still_corrected(self) -> None:
        for orig, model in (
            ("- das haus", "- Das Haus"),
            ("- https://example.org/a laeuft nich", "- https://example.org/a läuft nicht."),
            ("- hallo  welt", "- hallo welt"),
            ("- eins\n- zwei", "- eins,\n- zwei."),
            ("- hallo", '- "hallo"'),
            ("- das ist gut , oder", "- Das ist gut, oder?"),
            ("  - das laeuft garnicht\n    - udn das", "  - Das läuft gar nicht.\n    - Und das."),
            ("1. das haus\n2. die tuer", "1. Das Haus\n2. Die Tür"),
            ("a) das haus", "a) Das Haus"),
            ("- [ ] das haus", "- [ ] Das Haus"),
            ("- eins \n- zwei", "- eins\n- zwei"),
        ):
            with self.subTest(orig=orig):
                self.assert_applied(orig, model)

    def test_prose_is_no_list(self) -> None:
        for orig, model in (
            ("hallo  welt", "hallo welt"),
            ("z.b. morgen", "z. B. morgen"),
            ("z. b. morgen", "z. B. morgen"),
            ("Dr Mueller kommt", "Dr. Müller kommt"),
            ("gut\nDr. mueller kommt", "Gut.\nDr. Müller kommt."),
            ("es waren\n5", "Es waren\n5."),
            ("das ist gut - oder", "Das ist gut – oder?"),
            ("hallo welt", "(hallo) „welt“"),
            ("hallo anna\nich komme", "Hallo Anna,\nich komme."),
        ):
            with self.subTest(orig=orig):
                self.assert_applied(orig, model)
        self.assert_held("-5 Grad", "5 Grad", "protected")
        # Without a list, punctuation at a line break the model removed is still welcome.
        self.assert_result("das war gut\nbis dann", "Das war gut. Bis dann.", "Das war gut.\nBis dann.")

    def test_reformatted_lists_are_no_rewording(self) -> None:
        plan = build_plan("- rote milch\n- altes brot\n- neues bier", "rote milch\naltes brot\nneues bier")
        self.assertFalse(plan.suspicious)

    def test_random_changes_never_break_a_list(self) -> None:
        rnd = random.Random(11)
        markers = ["- ", "* ", "• ", "– ", "1. ", "2) ", "a) ", "- [ ] ", "  - ", "    ", "> - ", ""]
        words = ["haus", "laeuft", "gut", "das", "druck", "platte", "z. B."]
        noise = [*markers, "\n", " ", "  ", ", ", ".", "-", "–", ")", "Haus", "\n\n", "1"]
        line_start = re.compile(r"[ >]*(?:[-*•–] |\d[.)] |a\) )?(?:\[ \] )?")
        for _ in range(3000):
            orig = "\n".join(rnd.choice(markers) + " ".join(rnd.sample(words, 3)) for _ in range(4))
            tokens = [t.text for t in tokenize(orig)]
            for _ in range(rnd.randint(1, 5)):
                at = rnd.randrange(len(tokens))
                tokens[at : at + rnd.randint(0, 2)] = rnd.choices(noise, k=rnd.randint(0, 1))
            result = build_plan(orig, "".join(tokens)).apply()
            self.assertEqual(
                [line_start.match(line)[0] for line in result.split("\n")],
                [line_start.match(line)[0] for line in orig.split("\n")],
                (orig, "".join(tokens), result),
            )


class GroupTests(GuardTestCase):
    def test_both_ends_of_a_moved_word(self) -> None:
        plan = build_plan("ich habe heute das buch gelesen", "ich habe das buch heute gelesen")
        self.assertEqual([(h.group, h.enabled) for h in plan.hunks], [(1, False), (1, False)])
        self.assertEqual(plan.to_dict()["hunks"][0]["group"], 1)
        for h in plan.hunks:
            h.enabled = True
        self.assertEqual(plan.apply(), "ich habe das buch heute gelesen")

    def test_only_within_a_sentence_or_line(self) -> None:
        for gap in (". ", "\n"):
            plan = build_plan(f"ich kam heute an{gap}wir gehen dann", f"ich kam an{gap}wir gehen heute dann")
            self.assertEqual([h.group for h in plan.hunks], [None, None])

    def test_default(self) -> None:
        self.assertIsNone(Hunk(0, 0, 0, "", "a", "rewrite", False).group)


class AlignmentTests(GuardTestCase):
    def test_all_hunks_together_give_the_model_output(self) -> None:
        rnd = random.Random(7)
        parts = [
            "ich", "Ich", "daten", "bank", "datenbank", "größe", "groesse", "garnicht", "gar", "nicht", "-", "5",
            ".", ",", "!", " ", " ", " ", "\n", "\n\n", "https://example.com/a", "foo.bar", "don't", "dont",
        ]  # fmt: skip
        for length in [12] * 400 + [500] * 10:
            orig = [rnd.choice(parts) for _ in range(length)]
            model = [rnd.choice(parts) if rnd.random() < 0.1 else part for part in orig if rnd.random() > 0.05]
            plan = build_plan("".join(orig), "".join(model))
            if not plan.original.strip() or not plan.model_output.strip():
                continue
            for h in plan.hunks:
                self.assertEqual(plan.original[h.orig_start : h.orig_end], h.orig_text)
                h.enabled = True
            self.assertEqual(plan.apply(), plan.model_output)

    def test_insertion_stays_behind_replaced_punctuation(self) -> None:
        plan = build_plan("dont!! da", "dont-5 da")
        for h in plan.hunks:
            h.enabled = True
        self.assertEqual(plan.apply(), "dont-5 da")

    def test_long_repetitive_text_is_fast(self) -> None:
        line = "ich hab das eben getestet und es laeuft leider nciht "
        fixed = "Ich hab das eben getestet, und es läuft leider nicht. "
        for end in ("", "\n"):
            started = time.perf_counter()
            plan = build_plan((line + end) * 75, (fixed + end) * 75)
            # Usually 0.04 s, and it was over 1 s before.
            self.assertLess(time.perf_counter() - started, 0.5)
            self.assertEqual(plan.apply().strip(), ((fixed + end) * 75).strip())

    def test_changed_lines_are_compared_with_their_own_line(self) -> None:
        plan = build_plan("- das haus\n- das auto\n- das rad", "- Das Haus\n- Das Auto\n- Das Rad")
        self.assertEqual(plan.apply(), "- Das Haus\n- Das Auto\n- Das Rad")


if __name__ == "__main__":
    unittest.main()
