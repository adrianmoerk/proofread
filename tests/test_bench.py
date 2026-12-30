"""The benchmark's own arithmetic, its texts, and the report of a run."""

from __future__ import annotations

from collections import Counter
import contextlib
import io
import json
import unittest
from unittest import mock

from proofread import bench
from proofread.bench import CASES, Case, Quality, evaluate_guard, judge
from proofread.diff_guard import build_plan
from tests.stub_server import StubServer


class CaseTests(unittest.TestCase):
    def test_there_are_enough_different_texts(self) -> None:
        self.assertGreaterEqual(len(CASES), 60)
        self.assertEqual(len({case.original for case in CASES}), len(CASES))
        counts = Counter(case.category for case in CASES)
        self.assertEqual(set(counts), set(bench._CATEGORIES))
        self.assertGreaterEqual(min(counts.values()), 3)

    def test_the_texts_make_sense(self) -> None:
        for case in CASES:
            with self.subTest(case.original):
                self.assertIn(case.language, ("de", "en", "mix"))
                self.assertFalse({case.expected, *case.also} & set(case.bad))
                if case.category in ("clean", "meaning"):  # nothing to correct, but a trap
                    self.assertEqual(case.original, case.expected)
                    self.assertTrue(case.bad)
                perfect = judge(case, case.expected)
                self.assertEqual((perfect.wrong_applied, perfect.errors > 0), (0, case.expected != case.original))

    def test_each_preset_gets_its_languages(self) -> None:
        self.assertEqual({case.language for case in bench.cases_for("en")}, {"en"})
        self.assertEqual({case.language for case in bench.cases_for("de")}, {"de"})
        for preset in ("de-en", "custom"):
            self.assertEqual(len(bench.cases_for(preset)), len(CASES))


class JudgeTests(unittest.TestCase):
    case = Case("typos", "de", "der hund laeuft", "Der Hund läuft.", also=("Der Hund läuft",))

    def test_fixed_missed_and_wrong(self) -> None:
        for answer, quality in (
            ("Der Hund läuft.", Quality(errors=4, fixed=4)),
            ("Der Hund läuft", Quality(errors=3, fixed=3)),  # the other correct variant
            ("der hund laeuft", Quality(errors=3)),
            ("Der Hund laeuft!", Quality(errors=3, fixed=2, wrong_applied=1)),
        ):
            with self.subTest(answer):
                self.assertEqual(judge(self.case, answer), quality)

    def test_a_valid_fix_that_the_guard_blocks(self) -> None:
        def strict(original: str, answer: str) -> object:
            plan = build_plan(original, answer)
            for hunk in plan.hunks:
                hunk.enabled = hunk.kind == "case"
            return plan

        with mock.patch.object(bench, "build_plan", strict):
            self.assertEqual(judge(self.case, "Der Hund läuft"), Quality(errors=3, fixed=2, valid_blocked=1))

    def test_the_guard_alone(self) -> None:
        case = Case("meaning", "de", "ich komme nicht", "Ich komme nicht.", bad=("Ich komme.",))
        report = evaluate_guard([case])
        self.assertEqual(report.total, Quality(errors=2, fixed=2))
        self.assertEqual((report.categories, report.problems), ({"meaning": report.total}, []))

        def careless(original: str, answer: str) -> object:
            plan = build_plan(original, answer)
            for hunk in plan.hunks:
                hunk.enabled = True
            return plan

        with mock.patch.object(bench, "build_plan", careless):
            report = evaluate_guard([case])
        self.assertEqual((report.total.wrong_applied, report.problems[0]["result"]), (1, "Ich komme."))

    def test_the_real_guard_lets_nearly_all_valid_fixes_through(self) -> None:
        total = evaluate_guard().total
        self.assertGreater(total.errors, 50)
        self.assertGreaterEqual(total.fixed / total.errors, 0.9)


class ReportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.stub = StubServer()
        self.addCleanup(self.stub.close)

    def run_bench(self, **options: object) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(bench.run_bench(self.stub.config(), rounds=1, **options), 0)
        return out.getvalue()

    def test_json_has_speed_and_quality(self) -> None:
        data = json.loads(self.run_bench(as_json=True))
        self.assertEqual(set(data), {"model", "runs", "quality", "guard"})
        self.assertEqual(len(data["quality"]["cases"]), len(CASES))
        for key in ("first_word_s", "total_s", "tokens_per_s", "fixed", "wrong_applied", "valid_blocked", "category"):
            self.assertIn(key, data["quality"]["cases"][0])
        for part in ("quality", "guard"):
            self.assertEqual(set(data[part]["total"]), {"errors", "fixed", "wrong_applied", "valid_blocked"})

    def test_the_table_names_all_three_numbers(self) -> None:
        text = self.run_bench()
        for words in ("Token/s", "1. Wort", "fertig", "behoben", "falsch geändert", "zu Unrecht blockiert", "Gesamt"):
            self.assertIn(words, text)

    def test_the_guard_report_needs_no_server(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(bench.main(["--json"]), 0)
            self.assertEqual(self.stub.requests, [])
        data = json.loads(out.getvalue())
        self.assertIn("wrong_applied", data["total"])
        self.assertEqual((data["format"]["wrong_breaks"], data["format"]["changed_words"]), (0, 0))
        self.assertEqual(data["format"]["found"], data["format"]["breaks"])


if __name__ == "__main__":
    unittest.main()
