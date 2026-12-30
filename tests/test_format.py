"""Paragraph breaks: the guard that lets only blank lines through, the loaders and the commands."""

from __future__ import annotations

import contextlib
from functools import cached_property
import io
import json
import os
import random
import tempfile
import unittest
from unittest import mock

from proofread import cli, daemon, desktop_cli, i18n, messages
from proofread.client import (
    CancelToken,
    CompletionResult,
    Progress,
    ProofreadClientError,
    RequestCancelled,
    clear_cache,
)
from proofread.config import ProofreadConfig
from proofread.diff_guard import (
    Hunk,
    ProofreadPlan,
    build_format_plan,
    build_plan,
    format_material,
    merge_format_plan,
)
from proofread.popup import PopupState, can_apply_unseen, hunk_parts, preset_loaders
from proofread.prompts import DE, DE_EN, EN, FORMAT, PRESETS
from proofread.review import add_format_loader, check_loader, format_loader, proofread_and_format_loader
from tests.stub_server import StubServer

# "¶" marks the paragraphs that a good answer has.
MAIL = (
    "Hallo zusammen,¶ das Release v2.4.1 verschiebt sich um 3 Tage, weil im Test noch Fehler aufgetaucht sind. "
    "Details stehen unter https://example.org/a?b=1.¶ Außerdem brauchen wir einen Termin, z. B. am 3. Mai um 14:30 Uhr. "
    "Passt euch das?¶ Viele Grüße Jonas"
)
SHORT = "Ich bin heute etwas später da. Fangt ruhig schon ohne mich an."


def plain(marked: str) -> str:
    return marked.replace("¶", "")


def split(marked: str) -> str:
    return marked.replace("¶ ", "\n\n")


class FormatPlanTests(unittest.TestCase):
    def assert_only_spaces_differ(self, original: str, plan: ProofreadPlan) -> None:
        self.assertEqual(plan.apply().split(), original.split())
        for h in plan.hunks:
            self.assertEqual((h.orig_text.strip(), h.new_text), ("", "\n\n"))

    def test_breaks_are_inserted_and_nothing_else(self) -> None:
        plan = build_format_plan(plain(MAIL), split(MAIL))
        self.assertEqual(plan.apply(), split(MAIL))
        self.assertEqual([(h.kind, h.reason, h.enabled) for h in plan.hunks], [("format", "paragraph-break", True)] * 3)
        self.assertEqual([h.id for h in plan.hunks], [0, 1, 2])
        self.assertFalse(plan.suspicious or plan.warning)

    def test_the_words_of_the_model_never_get_in(self) -> None:
        """A few changed words don't matter, because only the blank lines are taken over."""
        answer = split(MAIL).replace("Fehler", "Bugs").replace("14:30", "15:30").replace("example.org/a", "example.org/b")
        plan = build_format_plan(plain(MAIL), answer)
        self.assertEqual(plan.apply(), split(MAIL))

    def test_another_text_is_rejected(self) -> None:
        text = plain(MAIL)
        for answer in (
            "",
            "Klar, der 3. Mai passt mir gut!\n\nBis dann.",
            "Zusammenfassung:\n\n- Release verschoben\n- Termin am 3. Mai",
            split(MAIL).replace("Außerdem brauchen wir einen Termin, z. B. am 3. Mai um 14:30 Uhr. ", ""),
            split(MAIL) + "\n\nHier ist der gegliederte Text, ich hoffe, er gefällt dir so besser als vorher.",
        ):
            with self.subTest(answer[:30]):
                plan = build_format_plan(text, answer)
                self.assertEqual((plan.hunks, plan.apply(), plan.suspicious), ([], text, True))
                self.assertTrue(plan.warning.startswith("Keine Absätze gesetzt"))
                self.assertFalse(can_apply_unseen(plan))

    def test_a_break_next_to_a_dropped_word_doesnt_count(self) -> None:
        answer = split(MAIL).replace("\n\nAußerdem brauchen", "\n\nbrauchen")
        self.assertEqual(len(build_format_plan(plain(MAIL), answer).hunks), 2)

    def test_breaks_only_between_sentences(self) -> None:
        text = plain(MAIL)
        for before, after in (("z.", " B."), ("3.", " Mai"), ("verschiebt", " sich"), ("Grüße", " Jonas"), ("Test", " noch")):
            with self.subTest(before):
                self.assertIn(before + after, text)
                answer = text.replace(before + after, before + "\n\n" + after.strip())
                self.assertEqual(build_format_plan(text, answer).hunks, [])

    def test_random_answers_never_change_a_word(self) -> None:
        rng = random.Random(1)
        words = plain(MAIL).split()
        for _ in range(300):
            answer = "".join(word + rng.choice((" ", " ", "\n", "\n\n")) for word in words if rng.random() > 0.04)
            self.assert_only_spaces_differ(plain(MAIL), build_format_plan(plain(MAIL), answer))

    def test_short_texts_stay(self) -> None:
        for text in ("", "  \n", SHORT, "Ein Satz ohne Ende " * 20):
            self.assertEqual(format_material(text), "")
            plan = build_format_plan(text, text.replace(". ", ".\n\n"))
            self.assertEqual((plan.hunks, plan.apply(), plan.suspicious), ([], text, False))

    def test_lists_code_and_the_rest_of_the_structure_stay(self) -> None:
        sentences = "Das ist der erste Satz. Hier steht der zweite Satz. Und dann noch ein dritter Satz. "
        long = (sentences * 3).strip()
        for block in (
            f"- {long}\n- kurz",
            f"1. {long}",
            f"* a\n  {long}",
            f"- der Punkt geht\nweiter. {long}",
            f"```\n{long}\n```",
            f"~~~py\n{long}",  # never closed
            f"    {long}",
            f"> {long}",
            f"# {long}",
            f"| {long} |",
        ):
            with self.subTest(block[:20]):
                self.assertEqual(format_material(block), "")
                if block.startswith("~~~"):  # everything after it is code, too
                    self.assertEqual(format_material(f"{plain(MAIL)}\n\n{block}"), plain(MAIL))
                    continue
                text = f"{block}\n\n{plain(MAIL)}"
                self.assertEqual(format_material(text), plain(MAIL))
                answer = f"{block.replace('. ', f'.{chr(10) * 2}')}\n\n{split(MAIL)}"
                self.assertEqual(build_format_plan(text, answer).apply(), f"{block}\n\n{split(MAIL)}")
                # The model only gets the material, so its answer has no lists or code.
                self.assertEqual(build_format_plan(text, split(MAIL)).apply(), f"{block}\n\n{split(MAIL)}")

    def test_inline_code_is_not_split(self) -> None:
        text = f"{plain(MAIL)} Nimm `echo Eins. Zwei` dafür."
        answer = text.replace("Eins. Zwei", "Eins.\n\nZwei")
        self.assertEqual(build_format_plan(text, answer).hunks, [])

    def test_existing_paragraphs_and_line_ends_stay(self) -> None:
        text = f"{SHORT}\n\n{plain(MAIL)}\r\nNoch eine Zeile.\n"
        plan = build_format_plan(text, split(MAIL) + "\nNoch eine Zeile.")
        self.assertEqual(plan.apply(), f"{SHORT}\n\n{split(MAIL)}\nNoch eine Zeile.\n")
        wrapped = plain(MAIL).replace(". Außerdem", ".\nAußerdem")
        self.assertEqual(build_format_plan(wrapped, split(MAIL)).apply(), split(MAIL))

    def test_a_long_text_is_fast_enough(self) -> None:
        text = " ".join([plain(MAIL).replace("Jonas", "Jonas.")] * 45)[:12000]
        answer = text.replace(" Außerdem", "\n\nAußerdem")
        plan = build_format_plan(text, answer)
        self.assertEqual(plan.apply(), answer)


class MergeTests(unittest.TestCase):
    ORIGINAL = plain(MAIL).replace("Hallo", "hallo").replace("Fehler", "Feler").replace("Außerdem", "ausserdem")

    def merged(self, original: str, corrected: str, answer: str) -> ProofreadPlan:
        plan = build_plan(original, corrected)
        return merge_format_plan(plan, build_format_plan(plan.apply(), answer))

    def test_corrections_and_breaks_in_one_plan(self) -> None:
        plan = self.merged(self.ORIGINAL, plain(MAIL), split(MAIL))
        self.assertEqual(plan.original, self.ORIGINAL)
        self.assertEqual(plan.apply(), split(MAIL))
        self.assertEqual([h.kind for h in plan.hunks].count("format"), 3)
        self.assertEqual([h.id for h in plan.hunks], list(range(len(plan.hunks))))

    def test_every_change_can_be_switched_alone(self) -> None:
        plan = self.merged(self.ORIGINAL, plain(MAIL), split(MAIL))
        for h in plan.hunks:
            h.enabled = False
        self.assertEqual(plan.apply(), self.ORIGINAL)
        for h in plan.hunks:
            h.enabled = True
            expected = self.ORIGINAL[: h.orig_start] + h.new_text + self.ORIGINAL[h.orig_end :]
            self.assertEqual(plan.apply(), expected)
            h.enabled = False

    def test_no_combination_loses_a_change(self) -> None:
        """apply_hunks() skips what overlaps, so nothing may overlap, whatever the model wrote."""
        rng = random.Random(2)
        words = self.ORIGINAL.split()
        for _ in range(200):
            corrected = " ".join(
                rng.choice((word, word, word, word.capitalize(), f"{word}.", f"{word},", f"neu {word}", "", f"{word}  "))
                for word in words
            )
            plan = build_plan(self.ORIGINAL, corrected, is_known=lambda _word: False)
            text = plan.apply()
            answer = "".join(word + rng.choice((" ", " ", "\n\n")) for word in text.split())
            plan = merge_format_plan(plan, build_format_plan(text, answer))
            for h in plan.hunks:
                h.enabled = rng.random() < 0.7 if h.group is None else h.enabled
            cursor, expected = 0, ""
            for h in plan.hunks:
                self.assertGreaterEqual(h.orig_start, cursor)
                expected += self.ORIGINAL[cursor : h.orig_start] + (h.new_text if h.enabled else h.orig_text)
                cursor = h.orig_end
            self.assertEqual(plan.apply(), expected + self.ORIGINAL[cursor:])

    def test_a_break_replaces_a_change_of_the_same_space(self) -> None:
        for original, corrected in (
            (plain(MAIL).replace(". Außerdem", ".  Außerdem"), plain(MAIL)),  # one space too many
            (plain(MAIL).replace("das? Viele", "das?Viele"), plain(MAIL)),  # and none
            (plain(MAIL), plain(MAIL).replace(". Außerdem", ".\n\nAußerdem")),  # held back as a line change
        ):
            with self.subTest(original[100:150]):
                plan = self.merged(original, corrected, split(MAIL))
                self.assertEqual(plan.apply(), split(MAIL))
                self.assertEqual([h.kind for h in plan.hunks], ["format"] * 3)

    def test_asking_twice_changes_nothing(self) -> None:
        plan = self.merged(self.ORIGINAL, plain(MAIL), split(MAIL))
        again = merge_format_plan(plan, build_format_plan(plan.apply(), split(MAIL)))
        self.assertEqual(again.to_dict(), plan.to_dict())
        # What the user switched off doesn't come back.
        off = next(h for h in plan.hunks if h.kind == "format")
        off.enabled = False
        again = merge_format_plan(plan, build_format_plan(plan.apply(), split(MAIL)))
        self.assertEqual(again.apply(), plan.apply())

    def test_breaks_for_another_text_are_an_error(self) -> None:
        with self.assertRaises(ValueError):
            merge_format_plan(build_plan("hallo", "Hallo"), build_format_plan("hallo", ""))


class LoaderTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_cache()
        self.mocked = False
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": directory}))
        self.progress: list[Progress] = []

    @cached_property
    def stub(self) -> StubServer:
        stub = StubServer()
        self.addCleanup(stub.close)
        return stub

    def config(self) -> ProofreadConfig:
        return ProofreadConfig() if self.mocked else self.stub.config()

    def answers(self, *answers: str | Exception) -> mock.Mock:
        """What proofread_with_fallback() gets, one after the other."""
        self.mocked = True
        replies = [a if isinstance(a, Exception) else CompletionResult(a, "stub", "gemma-4-e2b") for a in answers]
        return self.enterContext(mock.patch("proofread.review.proofread_with_fallback", side_effect=replies))

    def run_loader(self, load: object) -> object:
        return load(CancelToken(), self.progress.append)

    def test_format_sends_the_text_once_with_its_own_instruction(self) -> None:
        self.stub.answer = split(MAIL)
        checked = self.run_loader(format_loader(plain(MAIL), self.config()))
        self.assertEqual(checked.plan.apply(), split(MAIL))
        self.assertTrue(checked.format_only)
        self.assertIn("Gemma 4 E2B", checked.meta)
        (request,) = self.stub.requests
        self.assertEqual([m["content"] for m in request["messages"]], [FORMAT, plain(MAIL)])

    def test_short_texts_never_reach_the_model(self) -> None:
        checked = self.run_loader(format_loader(SHORT, self.config()))
        self.assertEqual((checked.plan.hunks, checked.completion, self.stub.requests), ([], None, []))

    def test_both_corrects_first_and_splits_the_result(self) -> None:
        ask = self.answers(plain(MAIL), split(MAIL))
        checked = self.run_loader(proofread_and_format_loader(MergeTests.ORIGINAL, self.config()))
        self.assertEqual(checked.plan.original, MergeTests.ORIGINAL)
        self.assertEqual(checked.plan.apply(), split(MAIL))
        self.assertFalse(checked.format_only)
        first, second = ask.call_args_list
        self.assertEqual((first.args[0], first.args[1].system_prompt), (MergeTests.ORIGINAL, DE_EN))
        self.assertEqual((second.args[0], second.args[1].system_prompt), (plain(MAIL), FORMAT))

    def test_both_with_a_short_text_only_corrects_it(self) -> None:
        self.stub.answer = SHORT
        checked = self.run_loader(proofread_and_format_loader(SHORT.replace("Ich", "ich"), self.config()))
        self.assertEqual((checked.plan.apply(), len(self.stub.requests)), (SHORT, 1))

    def test_held_back_changes_stay_held_back(self) -> None:
        reworded = plain(MAIL).replace("Passt euch das", "Geht das bei euch")
        self.answers(reworded, split(MAIL))
        plan = self.run_loader(proofread_and_format_loader(plain(MAIL), self.config())).plan
        self.assertEqual(plan.apply(), split(MAIL))
        self.assertTrue(any(h.kind == "rewrite" and not h.enabled for h in plan.hunks))

    def test_a_failure_while_splitting_keeps_the_corrections(self) -> None:
        for failure in (ProofreadClientError("weg", kind="down"), "Ein ganz anderer Text."):
            with self.subTest(str(failure)):
                self.answers(plain(MAIL), failure)
                plan = self.run_loader(proofread_and_format_loader(MergeTests.ORIGINAL, self.config())).plan
                self.assertEqual(plan.apply(), plain(MAIL))
                self.assertIn("Keine Absätze gesetzt", plan.warning)
                self.assertFalse(plan.suspicious)

    def test_a_failed_check_or_a_cancelled_one_is_an_error(self) -> None:
        for answers, error in (
            ([ProofreadClientError("weg")], ProofreadClientError),
            ([plain(MAIL), RequestCancelled()], RequestCancelled),
        ):
            self.answers(*answers)
            with self.assertRaises(error):
                self.run_loader(proofread_and_format_loader(plain(MAIL), self.config()))

    def test_the_bar_never_goes_back(self) -> None:
        self.stub.answer = plain(MAIL)
        self.run_loader(proofread_and_format_loader(plain(MAIL), self.config()))
        written = [p.fraction for p in self.progress if p.phase == "writing"]
        self.assertEqual(written, sorted(written))
        self.assertGreater(written[-1], 0.9)

    def test_adding_paragraphs_keeps_what_the_user_switched(self) -> None:
        self.answers(plain(MAIL), split(MAIL).replace("Hallo", "hallo"))
        checked = self.run_loader(check_loader(MergeTests.ORIGINAL, self.config()))
        checked.plan.hunks[0].enabled = False
        checked = self.run_loader(add_format_loader(checked, self.config()))
        self.assertEqual(checked.plan.apply(), split(MAIL).replace("Hallo", "hallo"))

    def test_a_second_try_replaces_the_warning(self) -> None:
        self.answers(plain(MAIL), ProofreadClientError("weg"), ProofreadClientError("weg"), split(MAIL))
        config = self.config()
        checked = self.run_loader(proofread_and_format_loader(plain(MAIL), config))
        checked = self.run_loader(add_format_loader(checked, config))
        self.assertEqual(checked.plan.warning.count("Keine Absätze"), 1)
        self.assertEqual(self.run_loader(add_format_loader(checked, config)).plan.warning, "")

    def test_the_presets_can_do_both(self) -> None:
        ask = self.answers(plain(MAIL), split(MAIL))
        self.run_loader(preset_loaders(plain(MAIL), self.config(), proofread_and_format_loader)("en"))
        self.assertEqual([call.args[1].system_prompt for call in ask.call_args_list], [EN, FORMAT])


class WordingTests(unittest.TestCase):
    def test_a_break_is_named_in_both_languages(self) -> None:
        self.addCleanup(i18n.set_language, "de")
        plan = build_format_plan(plain(MAIL), split(MAIL))
        for language, label in (("de", "Absatz"), ("en", "Paragraph")):
            i18n.set_language(language)
            self.assertEqual(messages.hunk_label(plan.hunks[0]), label)
            self.assertTrue(messages.hunk_explanation(plan.hunks[0]))
        self.assertEqual(hunk_parts(plan.hunks[0]), ("zusammen, das", "zusammen, ↵↵ das"))

    def test_the_warnings_are_translated(self) -> None:
        self.addCleanup(i18n.set_language, "de")
        i18n.set_language("en")
        for answer in ("", "Ganz anders."):
            warning = messages.warning_text(build_format_plan(plain(MAIL), answer).warning)
            self.assertTrue(warning.startswith("No paragraphs were added: the model"), warning)

    def test_breaks_count_as_safe(self) -> None:
        state = PopupState(build_format_plan(plain(MAIL), split(MAIL)))
        state.toggle_current()
        self.assertEqual(state.held_back, [])
        self.assertTrue(state.enable_all_safe())
        self.assertEqual(state.current_text(), split(MAIL))

    def test_the_instruction_is_no_preset(self) -> None:
        self.assertEqual(PRESETS, {"de-en": DE_EN, "de": DE, "en": EN})


class CommandTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_cache()
        self.stub = StubServer(split(MAIL))
        self.addCleanup(self.stub.close)
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": directory, "XDG_RUNTIME_DIR": directory}))
        self.enterContext(mock.patch.object(cli, "load_config", return_value=self.stub.config()))

    def proofread(self, *args: str, text: str) -> tuple[str, str]:
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch("sys.stdin", io.StringIO(text)),
            mock.patch.object(cli, "send_daemon_request") as ask_daemon,
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            self.assertEqual(cli.main(list(args)), 0)
        ask_daemon.assert_not_called()  # it only knows how to proofread
        return out.getvalue(), err.getvalue()

    def test_format(self) -> None:
        self.assertEqual(self.proofread("--format", text=plain(MAIL) + "\n"), (split(MAIL) + "\n", ""))

    def test_a_short_text_comes_back_unchanged(self) -> None:
        self.assertEqual(self.proofread("--format", text=SHORT), (SHORT, ""))
        data = json.loads(self.proofread("--format", "--json", text=SHORT)[0])
        self.assertEqual((data["result"], data["hunks"], data["endpoint"], data["model"]), (SHORT, [], None, None))
        self.assertEqual(self.stub.requests, [])

    def test_a_rejected_answer_changes_nothing_and_says_so(self) -> None:
        self.stub.answer = "Gerne, der Termin passt mir!"
        out, err = self.proofread("--format", text=plain(MAIL))
        self.assertEqual(out, plain(MAIL))
        self.assertIn("Keine Absätze gesetzt", err)

    def test_both(self) -> None:
        for option in ("--both", "--format-too"):
            data = json.loads(self.proofread(option, "--json", text=MergeTests.ORIGINAL)[0])
            self.assertEqual(data["result"], split(MAIL))
            self.assertEqual({h["reason"] for h in data["hunks"]} & {"paragraph-break"}, {"paragraph-break"})
            self.assertEqual(data["endpoint"], "stub")

    def test_only_one_of_the_two(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cli.build_parser().parse_args(["--format", "--both"])


class DesktopTests(unittest.TestCase):
    """Around the popup, --mode format and both work like selection."""

    def test_the_modes_exist_everywhere(self) -> None:
        for mode in ("format", "both"):
            self.assertIn(mode, desktop_cli._MODES)
            self.assertIn(mode, daemon.TRIGGER_MODES)

    def test_the_popup_always_opens_with_the_right_loader(self) -> None:
        from tests.test_desktop import DesktopTestCase

        case = DesktopTestCase()
        case.setUp()
        self.addCleanup(case.doCleanups)
        for mode, name, preset in (("format", "format_loader", None), ("both", "proofread_and_format_loader", "de-en")):
            with self.subTest(mode):
                fake = case.fake("niri", selection="hallo welt")
                with mock.patch.object(desktop_cli, name) as loader:
                    code, popup = case.check("--mode", mode)
                self.assertEqual(code, 0)
                loader.assert_called_once()
                self.assertEqual(loader.call_args.args[0], "hallo welt")
                self.assertIs(popup.call_args.args[1], loader.return_value)
                self.assertEqual(popup.call_args.kwargs["current_preset"], preset)
                self.assertEqual(fake.clipboard["data"], "alt")  # pasted and restored


class HunkTests(unittest.TestCase):
    def test_an_edited_break_is_shown_as_it_is(self) -> None:
        h = Hunk(0, 3, 4, " ", "\n", "format", True, "paragraph-break", "Aus.", "Neu")
        self.assertEqual(hunk_parts(h), ("Aus. Neu", "Aus. ↵ Zeilenumbruch Neu"))


if __name__ == "__main__":
    unittest.main()
