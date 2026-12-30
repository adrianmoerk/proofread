"""The popup without a window: selection, preview, wording, and proofread-popup's exit codes."""

from __future__ import annotations

import io
import os
import string
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from proofread import i18n, popup_cli
from proofread.client import CancelToken, CompletionResult, Progress, ProofreadClientError
from proofread.config import EndpointConfig, ProofreadConfig
from proofread.desktop.windows import Window, Windows
from proofread.dictionary import default_dictionary_path
from proofread.diff_guard import Hunk, ProofreadPlan, build_plan
from proofread.messages import error_text, hunk_explanation, hunk_label, warning_text
from proofread.popup import (
    PopupResult,
    PopupState,
    add_to_dictionary,
    build_preview_segments,
    build_stream_segments,
    can_apply_unseen,
    endpoint_labels,
    format_apply,
    format_count,
    format_held_back,
    format_hunk_detail,
    format_hunk_label,
    format_progress,
    preset_loaders,
    used_endpoint,
)
from proofread.prompts import PRESETS
from proofread.review import build_streaming_plan, check_loader


class PopupStateTests(unittest.TestCase):
    def test_vim_navigation_toggle_enable_all_and_undo(self) -> None:
        orig = "ich muss das deployen und testen"
        model = "Ich muss das bereitstellen und testen."
        plan = build_plan(orig, model)
        state = PopupState(plan=plan)

        # Hunks: 0="ich->Ich" (case, True), 1="deployen->bereitstellen" (rewrite, False), 2="->." (punct, True)
        self.assertEqual(len(state.hunks), 3)
        self.assertEqual(state.counts(), (2, 3, 1))
        self.assertEqual(state.current_text(), "Ich muss das deployen und testen.")

        # Disable hunk 0 with x/Space
        state.toggle_current()
        self.assertEqual(state.current_text(), "ich muss das deployen und testen.")

        # j -> hunk 1 (blocked rewrite), Space enables it explicitly
        state.select_next()
        self.assertEqual(state.selected_index, 1)
        state.toggle_current()
        self.assertEqual(state.current_text(), "ich muss das bereitstellen und testen.")

        # u -> undo restores rewrite back to blocked
        self.assertTrue(state.undo())
        self.assertEqual(state.current_text(), "ich muss das deployen und testen.")

        # a -> re-enables all safe hunks (keeps rewrite blocked!)
        self.assertTrue(state.enable_all_safe())
        self.assertEqual(state.current_text(), "Ich muss das deployen und testen.")
        self.assertFalse(state.hunks[1].enabled)

        # u -> undoes enable_all_safe
        self.assertTrue(state.undo())
        self.assertEqual(state.current_text(), "ich muss das deployen und testen.")

        # k -> back to 0
        state.select_prev()
        self.assertEqual(state.selected_index, 0)

    def test_preview_segments_and_labels(self) -> None:
        plan = build_plan("hallo welt", "Hallo, Welt.")
        # Default 'output' mode shows exact clean output (no glued del_active old word).
        out_segs = build_preview_segments(plan.original, plan.hunks, selected_index=0, mode="output")
        self.assertEqual("".join(t for t, _, _ in out_segs), "Hallo, Welt.")
        self.assertEqual([tag for _, tag, idx in out_segs if idx == 0], ["ins_active"])

        # 'plain' mode returns a single unstyled segment of the exact final text.
        plain_segs = build_preview_segments(plan.original, plan.hunks, selected_index=0, mode="plain")
        self.assertEqual(plain_segs, [("Hallo, Welt.", "plain", None)])

        # 'diff' mode shows the struck-through original before every applied replacement.
        diff_segs = build_preview_segments(plan.original, plan.hunks, selected_index=0, mode="diff")
        self.assertEqual([t.strip() for t, tag, _ in diff_segs if tag == "del"], ["welt"])
        rendered = "".join(t for t, tag, _ in diff_segs if not tag.startswith("del"))
        self.assertEqual(rendered, "Hallo, Welt.")
        tags = [tag for _, tag, idx in diff_segs if idx == 0]
        self.assertEqual(tags, ["del_active", "ins_active"])

        comma_hunk = next(h for h in plan.hunks if h.new_text == ",")
        self.assertEqual(format_hunk_label(comma_hunk), "hallo → hallo,")

        # Pure insertions (e.g. ',' and '.') use distinct 'added' / 'added_active' tags.
        comma_idx = next(i for i, h in enumerate(plan.hunks) if h.new_text == ",")
        out_segs_comma = build_preview_segments(plan.original, plan.hunks, selected_index=comma_idx, mode="output")
        self.assertEqual([tag for _, tag, idx in out_segs_comma if idx == comma_idx], ["added_active"])
        period_idx = next(i for i, h in enumerate(plan.hunks) if h.new_text == ".")
        self.assertEqual([tag for _, tag, idx in out_segs_comma if idx == period_idx], ["added"])

        # Typo hunks get their own 'typo' tag when unselected, distinct from 'ins' (case).
        typo_plan = build_plan("das ouput", "Das Output")
        typo_segs = build_preview_segments(typo_plan.original, typo_plan.hunks, selected_index=0, mode="output")
        self.assertEqual([tag for _, tag, idx in typo_segs if idx == 0], ["ins_active"])
        self.assertEqual([tag for _, tag, idx in typo_segs if idx == 1], ["typo"])

        # Blocked newline deletion renders visibly in hunk list, detail strip, and preview.
        nl_plan = build_plan("zeile eins,\nund zwei", "zeile eins, und zwei")
        nl_idx = next(i for i, h in enumerate(nl_plan.hunks) if "\n" in h.orig_text)
        nl_hunk = nl_plan.hunks[nl_idx]
        self.assertFalse(nl_hunk.enabled)
        self.assertIn("↵", format_hunk_label(nl_hunk))
        self.assertIn("Zeilenumbruch", format_hunk_detail(nl_hunk))
        nl_segs = build_preview_segments(nl_plan.original, nl_plan.hunks, selected_index=nl_idx, mode="output")
        self.assertTrue(any(text == "↵" and tag == "rewrite_active" for text, tag, _ in nl_segs))

    def test_enable_all_never_enables_protected_spans(self) -> None:
        plan = build_plan("https://example.com/foo", "https://example.com/Foo")
        state = PopupState(plan=plan)
        self.assertEqual(len(state.hunks), 1)
        self.assertEqual(state.hunks[0].reason, "protected")
        self.assertFalse(state.enable_all_safe())
        self.assertFalse(state.hunks[0].enabled)
        self.assertFalse(state.enable_rewrites())
        self.assertEqual(state.held_back, [])
        self.assertFalse(state.hunks[0].enabled)

    def test_enable_rewrites_leaves_other_choices_alone_and_can_be_undone(self) -> None:
        orig = "ich muss das deployen und /tmp/liste fixen"
        model = "Ich muss das bereitstellen und /tmp/Liste reparieren."
        state = PopupState(plan=build_plan(orig, model))
        self.assertEqual(
            format_held_back(state.held_back), ("2 Umformulierungen sind noch aus", "Umformulierungen einschalten")
        )
        state.toggle_index(0)  # the user doesn't want "Ich"
        self.assertTrue(state.enable_rewrites())
        self.assertEqual(state.current_text(), "ich muss das bereitstellen und /tmp/liste reparieren.")
        self.assertEqual(state.held_back, [])
        self.assertFalse(state.enable_rewrites())  # nothing left, so nothing to undo either
        self.assertTrue(state.undo())
        self.assertEqual(state.current_text(), "ich muss das deployen und /tmp/liste fixen.")

    def test_held_back_line_names_other_kinds_too(self) -> None:
        plan = build_plan("der server24 soll das deployen", "Der Server25 soll das bereitstellen")
        self.assertEqual(
            format_held_back(PopupState(plan=plan).held_back),
            ("Noch aus: 1× Zahl geändert, 1× Umformulierung", "Alle einschalten"),
        )
        plan = build_plan("ich deploye das", "Ich veröffentliche das")
        self.assertEqual(format_held_back(PopupState(plan=plan).held_back)[0], "1 Umformulierung ist noch aus")

    def test_counts_and_buttons_read_naturally(self) -> None:
        self.assertEqual(format_count(3, 3), "Alle 3 Änderungen ausgewählt")
        self.assertEqual(format_count(1, 3), "1 von 3 Änderungen ausgewählt")
        self.assertEqual(format_count(1, 1), "1 Änderung ausgewählt")
        self.assertEqual(format_apply(1, copies=False), "1 Änderung übernehmen")
        self.assertEqual(format_apply(0, copies=True), "Nichts ändern")

    def test_progress_only_moves_forward_and_never_claims_to_be_done(self) -> None:
        steps = [("asking", 0.0), ("reading", 0.5), ("reading", 1.0), ("writing", 0.1), ("writing", 1.0)]
        positions = [format_progress(Progress(*step), 0.5)[1] for step in steps]
        self.assertIsNone(positions[0])
        self.assertEqual(positions[1:], sorted(positions[1:]))
        self.assertLess(positions[-1], 1.0)
        self.assertIn("startet", format_progress(Progress("starting"), 0.5)[0])
        self.assertTrue(format_progress(Progress("writing", 0.5), 12.3)[0].endswith("12 s"))


    def test_held_back_changes_come_first_and_tab_wraps_around(self) -> None:
        state = PopupState(plan=build_plan("ich muss das deployen und /tmp/liste fixen",
                                           "Ich muss das bereitstellen und /tmp/Liste reparieren."))
        self.assertEqual([h.enabled for h in state.hunks], [True, False, False, False, True])
        self.assertEqual(state.select_first_held_back(), 1)
        self.assertEqual([state.select_held_back(1) for _ in range(3)], [2, 3, 1])
        self.assertEqual([state.select_held_back(-1) for _ in range(3)], [3, 2, 1])
        for index in (2, 3):
            state.hunks[index].enabled = True
        self.assertEqual(state.select_held_back(1), 1)  # the only one
        state.hunks[1].enabled = True
        state.selected_index = 3
        self.assertEqual((state.select_held_back(1), state.select_first_held_back()), (3, 0))
        empty = PopupState(plan=build_plan("Gut.", "Gut."))
        self.assertEqual((empty.select_held_back(1), empty.select_first_held_back()), (0, 0))

    def test_own_wording_is_used_and_undone_together_with_toggles(self) -> None:
        state = PopupState(plan=build_plan("ich muss das deployen", "Ich muss das bereitstellen"))
        self.assertTrue(state.edit_hunk(1, "ausrollen"))
        self.assertEqual(state.current_text(), "Ich muss das ausrollen")
        state.toggle_index(0)
        self.assertTrue(state.edit_hunk(1, "verteilen"))
        self.assertFalse(state.edit_hunk(1, "verteilen"))  # nothing new, so nothing to undo
        self.assertFalse(state.edit_hunk(7, "x"))
        texts = [state.current_text()]
        while state.undo():
            texts.append(state.current_text())
        self.assertEqual(texts, [
            "ich muss das verteilen", "ich muss das ausrollen", "Ich muss das ausrollen", "Ich muss das deployen",
        ])
        self.assertEqual(state.hunks[1].new_text, "bereitstellen")

    def test_ignoring_a_word_turns_off_every_change_of_it(self) -> None:
        state = PopupState(plan=build_plan("das ouput und ouput hier", "Das Output und Output hier"))
        self.assertEqual([h.orig_text for h in state.hunks], ["das", "ouput", "ouput"])
        self.assertTrue(state.ignore_word(1))
        self.assertEqual([h.enabled for h in state.hunks], [True, False, False])
        self.assertFalse(state.ignore_word(2))  # off already
        self.assertTrue(state.undo())
        self.assertEqual([h.enabled for h in state.hunks], [True, True, True])
        self.assertFalse(state.undo())

    def test_grammar_is_held_back_like_a_rewrite(self) -> None:
        hunks = [
            Hunk(0, 0, 3, "das", "Das", "case", False),
            Hunk(1, 4, 8, "gute", "guten", "grammar", False, "inflection"),
        ]
        state = PopupState(plan=ProofreadPlan("das gute", "Das guten", hunks))
        self.assertEqual(format_held_back(state.held_back), ("Noch aus: 1× Wortform", "Alle einschalten"))
        self.assertTrue(state.enable_all_safe())
        self.assertEqual(state.current_text(), "Das gute")
        self.assertTrue(state.enable_rewrites())
        self.assertEqual(state.current_text(), "Das guten")

    def test_both_halves_of_a_moved_word_go_together(self) -> None:
        def moved(reason: str = "moved-word") -> PopupState:
            hunks = [
                Hunk(0, 0, 6, "heute ", "", "rewrite", False, "moved-word", group=1),
                Hunk(1, 10, 10, "", " heute", "rewrite", False, reason, group=1),
            ]
            return PopupState(plan=ProofreadPlan("heute geht", "geht heute", hunks))

        state = moved()
        state.toggle_index(1)
        self.assertEqual(state.current_text(), "geht heute")
        state.toggle_index(0)
        self.assertEqual(state.current_text(), "heute geht")
        state.edit_hunk(1, " morgen")
        self.assertEqual(state.current_text(), "geht morgen")
        state.ignore_word(0)
        self.assertEqual(state.current_text(), "heute geht")
        while state.undo():
            pass
        self.assertTrue(state.enable_rewrites())
        self.assertEqual(state.current_text(), "geht heute")
        self.assertEqual(moved("protected").held_back, [])  # never only one half
        self.assertEqual(format_held_back(moved().held_back)[0], "Noch aus: 1× Wort verschoben")

    def test_dictionary_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": f"{directory}/new"}):
                path = default_dictionary_path()
                self.assertEqual(path, Path(directory) / "new/proofread/dictionary.txt")
                self.assertFalse(add_to_dictionary(""))
                self.assertFalse(add_to_dictionary(" , "))
                self.assertFalse(path.exists())
                for word in ("deployen", "Grüße", "deployen"):
                    self.assertTrue(add_to_dictionary(word))
                self.assertEqual(path.read_text(encoding="utf-8"), "deployen\nGrüße\n")
                path.write_text("von Hand", encoding="utf-8")  # without a newline at the end
                self.assertTrue(add_to_dictionary("nix"))
                self.assertEqual(path.read_text(encoding="utf-8"), "von Hand\nnix\n")
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "", "HOME": directory}):
                self.assertEqual(default_dictionary_path(), Path(directory) / ".config/proofread/dictionary.txt")

    def test_only_a_harmless_result_is_applied_unseen(self) -> None:
        self.assertTrue(can_apply_unseen(build_plan("hallo welt", "Hallo, Welt.")))
        self.assertTrue(can_apply_unseen(build_plan("Hallo.", "Hallo.")))
        self.assertFalse(can_apply_unseen(build_plan("ich deploye das", "Ich veröffentliche das")))
        self.assertFalse(can_apply_unseen(build_plan("Hallo.", "")))  # suspicious
        self.assertFalse(can_apply_unseen(ProofreadPlan("a", "a", [], warning="Nicht alles geprüft")))

    def test_preview_while_the_model_writes(self) -> None:
        text = "hallo zusammen, das ergebniss ist da\n\nbis bald"
        self.assertEqual(build_stream_segments(text, ""), [(text, "pending")])
        self.assertEqual(
            build_stream_segments(text, "Hallo zusammen, das Ergeb"),
            # The unfinished word isn't marked yet, and stands for the one it will replace.
            [("Hallo", "ins"), (" zusammen, das Ergeb", "plain"), (" ist da\n\nbis bald", "pending")],
        )
        self.assertEqual(
            build_stream_segments(text, "Hallo zusammen, das Ergebnis "),
            [("Hallo", "ins"), (" zusammen, das ", "plain"), ("Ergebnis", "ins"), (" ", "plain"),
             ("ist da\n\nbis bald", "pending")],
        )
        answer = "Hallo zusammen, das Ergebnis ist da.\n\nBis bald!"
        for end in range(len(answer) + 1):
            segments = build_stream_segments(text, answer[:end])
            self.assertEqual("".join(part for part, tag in segments if tag != "pending"), answer[:end])
        self.assertNotIn("pending", [tag for _, tag in segments])


class EndpointTests(unittest.TestCase):
    SMALL = EndpointConfig("lokal", "http://127.0.0.1:1/v1", "gemma4:e2b")
    LARGE = EndpointConfig("lokal", "http://127.0.0.1:1/v1", "gemma4:e4b")
    REMOTE = EndpointConfig("pc", "http://192.0.2.7:1/v1", "gemma4:e4b")

    def test_labels(self) -> None:
        self.assertEqual(endpoint_labels([self.SMALL, self.LARGE]), ["Gemma 4 E2B", "Gemma 4 E4B"])
        self.assertEqual(
            endpoint_labels([self.SMALL, self.LARGE, self.REMOTE]),
            ["Gemma 4 E2B", "Gemma 4 E4B · lokal", "Gemma 4 E4B · pc"],
        )
        self.assertEqual(len(endpoint_labels([EndpointConfig("x", "http://x/v1", "m" * 99)])[0]), 28)

    def test_who_answered(self) -> None:
        endpoints = [self.SMALL, self.LARGE, self.REMOTE]
        for name, model, expected in (
            ("lokal", "gemma4:e4b", 1), ("pc", "gemma4:e4b", 2), ("pc", "/models/x.gguf", 2), ("weg", "gemma4:e2b", None),
        ):  # fmt: skip
            self.assertEqual(used_endpoint(endpoints, CompletionResult("", name, model)), expected)

    def test_a_chosen_server_is_the_only_one_asked_and_the_config_stays(self) -> None:
        config = ProofreadConfig(endpoints=[self.SMALL, self.REMOTE], prompt_preset="custom", system_prompt="Nur Kommas.")
        loaders = preset_loaders("hallo", config)
        self.assertEqual(loaders.endpoints, (self.SMALL, self.REMOTE))
        with mock.patch("proofread.popup.check_loader") as check, mock.patch("proofread.popup.format_loader") as split:
            loaders("custom", self.REMOTE)
            used = check.call_args.args[1]
            self.assertEqual((used.endpoints, used.system_prompt), ([self.REMOTE], "Nur Kommas."))
            loaders("de")
            used = check.call_args.args[1]
            self.assertEqual((used.endpoints, used.system_prompt), ([self.SMALL, self.REMOTE], PRESETS["de"]))
            loaders(None, self.REMOTE)  # nothing but paragraphs was asked for
            self.assertEqual(split.call_args.args[1].endpoints, [self.REMOTE])
        self.assertEqual(config.endpoints, [self.SMALL, self.REMOTE])


class PersonalDictionaryTests(unittest.TestCase):
    """Words that the user added are never offered as a mistake again."""

    TEXT = "das ouput ist hier. und das ouput auch."
    ANSWER = "Das Output ist hier. Und das Output auch."

    def setUp(self) -> None:
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.dir)}))

    def result(self, **options: object) -> str:
        completion = CompletionResult(self.ANSWER, "stub", "m")
        with mock.patch("proofread.review.proofread_with_fallback", return_value=completion):
            checked = check_loader(self.TEXT, ProofreadConfig(), **options)(CancelToken(), lambda _progress: None)
        return checked.plan.apply()

    def test_the_review_leaves_them_alone(self) -> None:
        self.assertEqual(self.result(), self.ANSWER)
        add_to_dictionary("Ouput")
        self.assertEqual(self.result(), "Das ouput ist hier. Und das ouput auch.")
        streamed = build_streaming_plan(self.TEXT, self.ANSWER)
        self.assertNotIn("ouput", [h.orig_text for h in streamed.hunks])

    def test_another_file_can_be_named(self) -> None:
        add_to_dictionary("ouput")
        self.assertEqual(self.result(dictionary=self.dir / "none.txt"), self.ANSWER)
        streamed = build_streaming_plan(self.TEXT, self.ANSWER, dictionary=self.dir / "none.txt")
        self.assertIn("ouput", [h.orig_text for h in streamed.hunks])


class LanguageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.addCleanup(i18n.set_language, i18n.language())

    def test_automatic_language_follows_the_locale(self) -> None:
        for env, expected in (
            ({}, "de"),
            ({"LANG": "en_US.UTF-8"}, "en"),
            ({"LANG": "de_AT.UTF-8"}, "de"),
            ({"LANG": "fr_FR.UTF-8"}, "de"),
            ({"LANG": "C.UTF-8"}, "de"),
            ({"LANG": "de_DE.UTF-8", "LC_MESSAGES": "en_GB.UTF-8"}, "en"),
            ({"LANG": "en_US", "LC_MESSAGES": "en_US", "LC_ALL": "de_DE"}, "de"),
            ({"LANG": "en_US", "LC_ALL": ""}, "en"),
        ):
            with self.subTest(env):
                self.assertEqual(i18n.resolve_language("auto", env), expected)
                self.assertEqual(i18n.resolve_language("de", env), "de")
                self.assertEqual(i18n.resolve_language("en", env), "en")

    def test_both_languages_have_the_same_texts_and_values(self) -> None:
        def fields(text: str) -> set[str]:
            return {name for _, name, _, _ in string.Formatter().parse(text) if name}

        german, english = i18n.CATALOG["de"], i18n.CATALOG["en"]
        self.assertEqual(set(german), set(english))
        for key, text in german.items():
            self.assertTrue(text and english[key], key)
            self.assertEqual(fields(text), fields(english[key]), key)

    def test_english_wording(self) -> None:
        i18n.set_language("en")
        self.assertEqual(format_count(3, 3), "All 3 changes selected")
        self.assertEqual(format_count(1, 3), "1 of 3 changes selected")
        self.assertEqual((format_apply(1, copies=False), format_apply(2, copies=False)),
                         ("Apply 1 change", "Apply 2 changes"))
        self.assertIn("Checking", format_progress(Progress("reading", 0.5), 0.0)[0])
        plan = build_plan("ich deploye das", "Ich veröffentliche das")
        held_back = PopupState(plan=plan).held_back
        # The kind decides, not a German label.
        self.assertEqual(format_held_back(held_back), ("1 rewording is still off", "Turn on rewording"))
        self.assertEqual(format_hunk_detail(plan.hunks[0]),
                         "Will be applied. Capitalization: Corrected upper or lower case.")
        plan = build_plan("der server24 soll das deployen", "Der Server25 soll das bereitstellen")
        self.assertEqual(
            format_held_back(PopupState(plan=plan).held_back),
            ("Still off: 1× Number changed, 1× Rewording", "Turn all on"),
        )

    def test_every_kind_and_error_is_translated(self) -> None:
        for kind in ("case", "punctuation", "typo", "grammar", "rewrite"):
            for language in i18n.LANGUAGES:
                i18n.set_language(language)
                hunk = Hunk(0, 0, 1, "a", "b", kind, True)
                self.assertTrue(hunk_label(hunk) and hunk_explanation(hunk), kind)
        self.assertEqual(hunk_label(Hunk(0, 0, 1, "a", "b", "new-kind", True)), "new-kind")
        error = error_text(ProofreadClientError("x", kind="off"))
        self.assertEqual((error.title, error.command), ("Proofreading is switched off", "proofread-llm-on"))
        error = error_text(ProofreadClientError("x", kind="model-missing", command="ollama pull m"))
        self.assertEqual(error.command, "ollama pull m")
        self.assertEqual(error_text(ValueError("x")).title, "The check didn't work")

    def test_what_the_guard_found_is_named(self) -> None:
        def known(_word: str) -> bool:
            return True

        for old, new, reason, enabled, german, english in (
            ("Das geht gut.", "Das geht nicht gut.", "negation", False, "Verneinung", "Negation"),
            ("We adapt it.", "We adopt it.", "real-word-swap", False, "Anderes Wort", "Different word"),
            ("ich habe heute das buch gelesen", "ich habe das buch heute gelesen", "moved-word", False, "Wort verschoben", "Word moved"),
            ("Das ist ist gut.", "Das ist gut.", "doubled-word", True, "Doppeltes Wort", "Repeated word"),
            ("Das ist garnicht gut.", "Das ist gar nicht gut.", "word-split", True, "Getrenntschreibung",
             "Separate words"),
            ("Ich sehe der Mann.", "Ich sehe den Mann.", "inflection", False, "Wortform", "Word form"),
        ):
            with self.subTest(reason):
                hunk = next(h for h in build_plan(old, new, is_known=known).hunks if h.reason == reason)
                self.assertEqual(hunk.enabled, enabled)
                i18n.set_language("de")
                self.assertEqual(hunk_label(hunk), german)
                self.assertEqual("zunächst aus" in hunk_explanation(hunk), not enabled)
                i18n.set_language("en")
                self.assertEqual(hunk_label(hunk), english)
                self.assertEqual("switched off" in hunk_explanation(hunk), not enabled)
        grammar = Hunk(0, 0, 1, "a", "b", "grammar", False)
        self.assertEqual(hunk_label(grammar), "Grammar")
        self.assertIn("sentence", hunk_explanation(grammar))

    def test_warnings_of_the_plan_are_translated(self) -> None:
        plans = (
            build_plan("Ein ganz normaler Satz mit Text.", ""),
            build_plan("Ein ganz normaler Satz mit Text.", "Ein"),
            build_plan("eins zwei drei vier fünf", "Apfel Birne Kirsche Traube Melone"),
        )
        partial = "Nicht alles geprüft: 1 von 3 Absätzen sind unverändert (zu lang)"
        for warning in (*(plan.warning for plan in plans), partial):
            with self.subTest(warning):
                self.assertTrue(warning)
                i18n.set_language("de")
                self.assertEqual(warning_text(warning), warning)
                i18n.set_language("en")
                self.assertRegex(warning_text(warning), "^(The|Not everything) ")
        self.assertEqual(warning_text(f"{partial}\nNeu"),
                         "Not everything was checked: 1 of 3 paragraphs are unchanged (zu lang)\nNeu")


class PopupCliTests(unittest.TestCase):
    """zsh and Neovim rely on these exit codes: 0 changed, 3 unchanged, 1 error."""

    def run_cli(self, text: str, popup: object, config: ProofreadConfig = ProofreadConfig()) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        self.windows = mock.Mock(spec=Windows)
        self.windows.active.return_value = Window(7, "foot")
        with (
            mock.patch.object(popup_cli, "load_config", return_value=config),
            mock.patch.object(popup_cli, "_open_windows", return_value=self.windows),
            mock.patch.object(popup_cli, "run_gtk_popup", side_effect=popup) as self.popup,
            mock.patch("sys.stdin", io.StringIO(text)),
            mock.patch("sys.stdout", out),
            mock.patch("sys.stderr", err),
        ):
            return popup_cli.main([]), out.getvalue(), err.getvalue()

    def test_accepted_text_is_written_exactly(self) -> None:
        self.assertEqual(self.run_cli("hallo welt\n", [PopupResult("Hallo, Welt.\n")]), (0, "Hallo, Welt.\n", ""))
        self.windows.focus.assert_called_once_with(7)

    def test_cancelled_or_unchanged_text_is_3(self) -> None:
        self.assertEqual(self.run_cli("hallo welt", [PopupResult(None)]), (3, "", ""))
        self.windows.focus.assert_called_once_with(7)
        self.assertEqual(self.run_cli("  \n", AssertionError), (3, "", ""))

    def test_failures_are_not_mistaken_for_unchanged_text(self) -> None:
        code, out, err = self.run_cli("hallo welt", RuntimeError("Das Fenster konnte nicht geöffnet werden."))
        self.assertEqual((code, out), (1, ""))
        self.assertIn("Fenster", err)
        self.windows.focus.assert_called_once_with(7)
        code, out, err = self.run_cli("hallo welt " * 3, AssertionError, ProofreadConfig(max_input_chars=20))
        self.assertEqual((code, out), (1, ""))
        self.assertIn("zu lang", err)

    def test_the_model_starts_before_the_desktop_is_asked(self) -> None:
        order: list[str] = []
        task = mock.Mock()
        task.start.side_effect = lambda: order.append("model") or task
        with mock.patch.object(popup_cli, "LoadTask", return_value=task):
            def popup(_text: str, _load: object, **options: object) -> PopupResult:
                self.windows.active.assert_called_once_with()
                self.assertIs(options["task"], task)
                return PopupResult("Hallo.")

            with mock.patch.object(Windows, "active", side_effect=AssertionError):
                self.assertEqual(self.run_cli("hallo", popup)[0], 0)
            self.assertEqual(order, ["model"])
            # If asking the desktop fails, the request must not go on.
            with (
                mock.patch.object(popup_cli, "load_config", return_value=ProofreadConfig()),
                mock.patch.object(popup_cli, "_open_windows", side_effect=lambda _d: order.append("desktop") or 1 / 0),
                mock.patch("sys.stdin", io.StringIO("hallo")),
                self.assertRaises(ZeroDivisionError),
            ):
                popup_cli.main([])
        self.assertEqual(order, ["model", "model", "desktop"])
        task.cancel.assert_called_once_with()

    def test_popup_gets_the_language_and_a_loader_for_each_preset(self) -> None:
        config = ProofreadConfig(prompt_preset="en", system_prompt=PRESETS["en"], ui_language="en")
        self.run_cli("hallo", [PopupResult(None)], config)
        options = self.popup.call_args.kwargs
        self.assertEqual((options["current_preset"], options["ui_language"]), ("en", "en"))
        self.assertTrue(callable(options["make_loader"]("de")))
        with mock.patch("proofread.popup.check_loader") as check:
            for preset, prompt in PRESETS.items():
                preset_loaders("hallo", config)(preset)
                text, used = check.call_args.args
                self.assertEqual((text, used.prompt_preset, used.system_prompt), ("hallo", preset, prompt))
                self.assertEqual(used.ui_language, "en")

    def test_missing_display_and_broken_config_in_a_real_process(self) -> None:
        env = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY", "NIRI_SOCKET")}

        def run(**extra: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [sys.executable, "-m", "proofread.popup_cli"], input="hallo welt", text=True, capture_output=True,
                env={**env, **extra}, timeout=60, check=False,
            )

        done = run(PROOFREAD_BASE_URL="http://127.0.0.1:1/v1")
        self.assertEqual((done.returncode, done.stdout), (1, ""), done.stderr)
        self.assertIn("Schreibprüfung:", done.stderr)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text("{", encoding="utf-8")
            done = run(PROOFREAD_CONFIG=str(path))
        self.assertEqual((done.returncode, done.stdout), (1, ""), done.stderr)
        self.assertIn("ist nicht lesbar", done.stderr)
        self.assertNotIn("Traceback", done.stderr)


if __name__ == "__main__":
    unittest.main()
