"""Unit tests for the personal dictionary and the lookup in the system's dictionaries."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from proofread import dictionary
from proofread.dictionary import (
    add_to_personal_dictionary,
    default_dictionary_path,
    filter_plan_with_dictionary,
    is_known_word,
    known_languages,
    load_personal_dictionary,
    preload_words,
)
from proofread.diff_guard import build_plan


class PersonalDictionaryTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "new" / "dictionary.txt"

    def test_default_path(self) -> None:
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "/x"}):
            self.assertEqual(default_dictionary_path(), Path("/x/proofread/dictionary.txt"))
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "", "HOME": "/home/me"}):
            self.assertEqual(default_dictionary_path(), Path("/home/me/.config/proofread/dictionary.txt"))

    def test_load(self) -> None:
        self.assertEqual(load_personal_dictionary(self.path), frozenset())
        self.path.parent.mkdir()
        self.path.write_text("# Namen\n\n  Meier \nC#\nGröße\n", encoding="utf-8")
        self.assertEqual(load_personal_dictionary(self.path), {"Meier", "C#", "Größe"})

    def test_add(self) -> None:
        self.assertTrue(add_to_personal_dictionary(" Meier ", self.path))
        self.assertFalse(add_to_personal_dictionary("meier", self.path))
        for no_entry in ("", "  ", "# x", "a\nb", "?!"):
            self.assertFalse(add_to_personal_dictionary(no_entry, self.path))
        self.assertEqual(self.path.read_text(encoding="utf-8"), "Meier\n")

    def test_add_after_a_line_without_newline(self) -> None:
        self.path.parent.mkdir()
        self.path.write_text("# Namen\nMeier", encoding="utf-8")
        self.assertTrue(add_to_personal_dictionary("Größe", self.path))
        self.assertEqual(self.path.read_text(encoding="utf-8"), "# Namen\nMeier\nGröße\n")

    def test_add_uses_the_default_path(self) -> None:
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.path.parent)}):
            self.assertTrue(add_to_personal_dictionary("Meier"))
            self.assertEqual(load_personal_dictionary(), {"Meier"})


class FilterTests(unittest.TestCase):
    def test_changes_to_own_words_are_dropped(self) -> None:
        plan = build_plan("ich nutze foobr heute", "Ich nutze Foobar heute.", is_known=lambda word: False)
        filtered = filter_plan_with_dictionary(plan, {"FOOBR"})
        self.assertEqual(filtered.apply(), "Ich nutze foobr heute.")
        self.assertEqual([h.id for h in filtered.hunks], [0, 1])
        self.assertEqual(len(plan.hunks), 3)
        self.assertEqual(filter_plan_with_dictionary(plan, ()).hunks, plan.hunks)

    def test_insertions_are_kept(self) -> None:
        plan = build_plan("ja", "ja.")
        self.assertEqual(filter_plan_with_dictionary(plan, {"", " "}).apply(), "ja.")

    def test_moved_words_go_as_a_pair(self) -> None:
        plan = build_plan("ich habe heute das buch gelesen", "ich habe das buch heute gelesen")
        self.assertEqual(len(plan.hunks), 2)
        self.assertFalse(filter_plan_with_dictionary(plan, {"heute"}).has_changes)


class SystemLookupTests(unittest.TestCase):
    """With a fake hunspell and fake word lists, never with those of this machine."""

    WORDS = {"de_DE": {"Meier", "Meyer", "machte", "Maße", "paar"}, "en_US": {"adapt", "adopt", "par"}}
    LISTING = "SEARCH PATH:\n.::/usr/share/hunspell:/x\nAVAILABLE DICTIONARIES:\n/d/de_DE\n/d/hyph_de_DE\n/d/en_US\n"

    def setUp(self) -> None:
        dictionary.clear_word_cache()
        self.addCleanup(dictionary.clear_word_cache)
        self.calls: list[list[str]] = []
        self.patch("shutil.which", lambda name: "/bin/hunspell")
        self.patch("subprocess.run", self.fake_run)
        self.patch("_WORD_LIST_DIRS", ())

    def patch(self, name: str, value: object) -> None:
        patcher = mock.patch(f"proofread.dictionary.{name}", value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def fake_run(self, command: list[str], *, input: bytes, **_: object) -> subprocess.CompletedProcess[bytes]:
        self.calls.append(command)
        if "-D" in command:
            return subprocess.CompletedProcess(command, 0, self.LISTING.encode())
        known = self.WORDS[command[command.index("-d") + 1]]
        unknown = [word for word in input.decode().splitlines() if word not in known]
        return subprocess.CompletedProcess(command, 0, "\n".join(unknown).encode())

    def test_hunspell(self) -> None:
        self.assertEqual(known_languages("meier"), {"de"})
        self.assertEqual(known_languages("Adapt"), {"en"})
        self.assertTrue(is_known_word("maße"))
        for unknown in ("masse", "wiel", "raid10", ""):
            self.assertFalse(is_known_word(unknown), unknown)

    def test_words_are_looked_up_once_and_together(self) -> None:
        preload_words(["Meier", "Meyer", "wiel"])
        self.assertEqual(len(self.calls), 3)  # the list of dictionaries, German, English
        self.assertTrue(is_known_word("meyer"))
        self.assertEqual(len(self.calls), 3)

    def test_guard_uses_the_dictionaries(self) -> None:
        for orig, new, expected in (
            ("Meier", "Meyer", "Meier"),
            ("adapt", "adopt", "adapt"),
            ("mahcte", "machte", "machte"),
            ("par", "paar", "paar"),  # known, but in different languages
        ):
            with self.subTest(orig=orig):
                self.assertEqual(build_plan(orig, new).apply(), expected)

    def test_word_lists_without_hunspell(self) -> None:
        self.patch("shutil.which", lambda name: None)
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "ngerman").write_text("Maße\n", encoding="utf-8")
            Path(directory, "american-english").write_text("adapt\n", encoding="utf-8")
            os.symlink("american-english", Path(directory, "words"))
            self.patch("_WORD_LIST_DIRS", (Path(directory),))
            self.assertEqual((known_languages("maße"), known_languages("adapt")), ({"de"}, {"en"}))
            self.assertFalse(is_known_word("wiel"))

    def test_nothing_installed_or_broken(self) -> None:
        self.patch("shutil.which", lambda name: None)
        self.assertFalse(is_known_word("Meier"))

        dictionary.clear_word_cache()
        self.patch("shutil.which", lambda name: "/bin/hunspell")
        self.patch("subprocess.run", mock.Mock(side_effect=subprocess.TimeoutExpired("hunspell", 2)))
        self.assertFalse(is_known_word("Meier"))
        self.assertEqual(build_plan("Meier", "Meyer").apply(), "Meyer")


if __name__ == "__main__":
    unittest.main()
