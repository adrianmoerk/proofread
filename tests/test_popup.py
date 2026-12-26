"""The popup without a window: selection, preview, wording, and proofread-popup's exit codes."""

from __future__ import annotations

import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from proofread import popup_cli
from proofread.client import Progress
from proofread.config import ProofreadConfig
from proofread.desktop.windows import Window, Windows
from proofread.diff_guard import build_plan
from proofread.popup import (
    PopupResult,
    PopupState,
    build_preview_segments,
    format_apply,
    format_count,
    format_held_back,
    format_hunk_detail,
    format_hunk_label,
    format_progress,
)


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


class PopupCliTests(unittest.TestCase):
    """zsh and Neovim rely on these exit codes: 0 changed, 3 unchanged, 1 error."""

    def run_cli(self, text: str, popup: object, config: ProofreadConfig = ProofreadConfig()) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        self.windows = mock.Mock(spec=Windows)
        self.windows.active.return_value = Window(7, "foot")
        with (
            mock.patch.object(popup_cli, "load_config", return_value=config),
            mock.patch.object(popup_cli, "_open_windows", return_value=self.windows),
            mock.patch.object(popup_cli, "run_gtk_popup", side_effect=popup),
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
