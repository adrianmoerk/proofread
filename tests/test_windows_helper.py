"""The part of contrib/windows that doesn't need Windows."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import unittest
from unittest import mock

from proofread.config import ProofreadConfig
from tests.stub_server import StubServer

SCRIPT = Path(__file__).parent.parent / "contrib/windows/proofread_windows.py"


class WindowsHelperTests(unittest.TestCase):
    def setUp(self) -> None:
        spec = importlib.util.spec_from_file_location("proofread_windows", SCRIPT)
        self.helper = importlib.util.module_from_spec(spec)
        with mock.patch.object(sys, "path", list(sys.path)):
            spec.loader.exec_module(self.helper)
        self.stub = StubServer("Ich muss das bereitstellen und testen.")
        self.addCleanup(self.stub.close)
        self.clipboard = mock.Mock(spec=self.helper.WindowsClipboard)
        self.clipboard.is_secret.return_value = False
        self.clipboard.get.return_value = "ich muss das deployen und testen"

    def check(self, **config: object) -> tuple[bool, str]:
        return self.helper.check(self.clipboard, self.stub.config(**config))

    def test_only_safe_changes_reach_the_clipboard(self) -> None:
        self.assertEqual(self.check(), (True, "2 Änderungen. Mit Strg+V einfügen."))
        self.clipboard.set.assert_called_once_with("Ich muss das deployen und testen.")

    def test_a_password_is_not_read(self) -> None:
        self.clipboard.is_secret.return_value = True
        self.assertFalse(self.check()[0])
        self.clipboard.get.assert_not_called()
        self.assertEqual(self.stub.requests, [])

    def test_something_copied_in_the_meantime_stays(self) -> None:
        self.clipboard.get.side_effect = ["ich teste", "etwas anderes"]
        self.assertIn("inzwischen", self.check()[1])
        self.clipboard.get.side_effect = None
        self.clipboard.is_secret.side_effect = [False, True]
        self.assertIn("inzwischen", self.check()[1])
        self.clipboard.set.assert_not_called()

    def test_problems_are_explained(self) -> None:
        self.assertIn("zu lang", self.check(max_input_chars=5)[1])
        self.assertIn("Fehler", self.helper.check(self.clipboard, ProofreadConfig())[1])
        self.clipboard.get.return_value = " \n"
        self.assertIn("kein Text", self.check()[1])
        self.stub.answer = self.clipboard.get.return_value = "Alles gut."
        self.assertIn("nichts zu ändern", self.check()[1])
        self.clipboard.set.assert_not_called()

    def test_it_refuses_to_run_elsewhere(self) -> None:
        with mock.patch("sys.stderr"):
            self.assertEqual(self.helper.main(), 1)


if __name__ == "__main__":
    unittest.main()
