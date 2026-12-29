"""The zsh widget against a stand-in for proofread-popup and its exit codes."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

HERE = Path(__file__).parent
WIDGET = HERE.parent / "shell/proofread.zsh"

# Runs the widget once on $LINE_BUFFER, and prints the new line and where the cursor is.
ONCE = r"""
zle() { return 0 }
bindkey() { : }
source "$1"
BUFFER="$LINE_BUFFER" CURSOR=$LINE_CURSOR MARK=0 REGION_ACTIVE=${LINE_REGION:-0} KEYMAP=emacs PREBUFFER="$LINE_BEFORE"
_proofread_zle
print -rn -- "$CURSOR:$BUFFER"
"""


@unittest.skipUnless(shutil.which("zsh"), "needs zsh")
class ZshWidgetTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        popup = self.dir / "popup"
        popup.write_text(
            '#!/bin/sh\ncat > "$POPUP_INPUT"\nprintf %s "$POPUP_STDOUT"\nprintf %s "$POPUP_STDERR" >&2\nexit "$POPUP_CODE"\n',
            encoding="utf-8",
        )
        popup.chmod(0o755)
        self.env = {k: v for k, v in os.environ.items() if k != "DISPLAY"}
        self.env |= {
            "WAYLAND_DISPLAY": "none", "TMPDIR": str(self.dir), "HOME": str(self.dir), "LC_ALL": "C.UTF-8",
            "POPUP_INPUT": str(self.dir / "input"), "PROOFREAD_POPUP": str(popup),
        }

    def zsh(self, *args: str, **env: str) -> str:
        done = subprocess.run(
            ["zsh", "-f", *args], env={**self.env, **env}, capture_output=True, text=True, timeout=120, check=False
        )
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        return done.stdout

    def once(self, line: str, answer: str, code: int = 0, **env: str) -> tuple[str, str]:
        """Return what was checked and the line afterwards. Both lines show the cursor as |."""
        cursor = line.index("|")
        cursor_and_line = self.zsh(
            "-c", ONCE, "zsh", str(WIDGET), LINE_BUFFER=line.replace("|", "", 1), LINE_CURSOR=str(cursor),
            POPUP_STDOUT=answer, POPUP_STDERR="", POPUP_CODE=str(code), **env,
        )  # fmt: skip
        position, _, after = cursor_and_line.partition(":")
        checked = Path(self.env["POPUP_INPUT"]).read_text(encoding="utf-8")
        return checked, f"{after[: int(position)]}|{after[int(position):]}"

    def test_widget(self) -> None:
        out = self.zsh(str(HERE / "zsh_widget.zsh"), str(WIDGET))
        self.assertEqual(out.count("ok: "), 11, out)

    def test_in_a_quoted_string_only_its_text_is_checked(self) -> None:
        for line, checked, answer, after in (
            ('git commit -m "das ist| ein tset"', "das ist ein tset", "Das ist ein Test.", 'git commit -m "Das ist ein Test.|"'),
            ("git commit -m '|das tset' -a", "das tset", "Das Test", "git commit -m 'Das Test|' -a"),
            ('echo "eins" "zwei tset|" drei', "zwei tset", "Zwei Test", 'echo "eins" "Zwei Test|" drei'),
            ('echo "für ünd| so"', "für ünd so", "Für und so", 'echo "Für und so|"'),
            ("echo \"it's a| tset\"", "it's a tset", "It's a test", "echo \"It's a test|\""),
            ("echo 'a \"b\" tset|'", 'a "b" tset', 'A "b" Test', "echo 'A \"b\" Test|'"),
            ('echo "ein \\"tset\\" hi|er"', 'ein \\"tset\\" hier', 'Ein \\"Test\\" hier', 'echo "Ein \\"Test\\" hier|"'),
            ("echo $'ein\\' tset|'", "ein\\' tset", "Ein\\' Test", "echo $'Ein\\' Test|'"),
            ('git commit -m "das tset|', "das tset", "Das Test", 'git commit -m "Das Test|'),
            ('echo \\" "das tset|"', "das tset", "Das Test", 'echo \\" "Das Test|"'),
            ('git commit -m "eins\nzwei tset|"', "eins\nzwei tset", "Eins\nzwei Test\n", 'git commit -m "Eins\nzwei Test\n|"'),
        ):
            with self.subTest(line):
                self.assertEqual(self.once(line, answer), (checked, after))

    def test_elsewhere_the_whole_line_is_checked(self) -> None:
        for line in (
            'git commit| -m "das tset"',
            'git commit -m "das tset"|',
            'git commit -m |"das tset"',
            'echo "eins" |und "zwei"',
            "das ist's halt| so",
            'echo ""|',
            'echo "|"',
            'echo "a $(git log "tset|") b"',
            'echo "a `date` tset|"',
            "ohne alles|",
        ):
            with self.subTest(line):
                self.assertEqual(self.once(line, "Neu"), (line.replace("|", ""), "Neu|"))
        # This may be the end of a string that began in the line before.
        self.assertEqual(self.once('tset" "das|', "Neu", LINE_BEFORE='echo "ein\n')[0], 'tset" "das')

    def test_a_correction_cannot_leave_the_string(self) -> None:
        for line, answer, after in (
            ("echo 'dont|'", "don't", "echo 'don'\\''t|'"),
            ('echo "sag hallo|"', 'Sag "Hallo"', 'echo "Sag \\"Hallo\\"|"'),
            ('echo "das $x|"', "`Das` $(x) $x", 'echo "\\`Das\\` \\$(x) $x|"'),
            ('echo "das|"', "Das\\", 'echo "Das\\\\|"'),
            ("echo $'das|'", "Da's", "echo $'Da\\'s|'"),
        ):
            with self.subTest(line):
                self.assertEqual(self.once(line, answer)[1], after)

    def test_a_selection_and_a_cancelled_check_in_a_string(self) -> None:
        self.assertEqual(self.once('echo "das| tset"', "Neu", LINE_REGION="1")[0], 'echo "das')
        self.assertEqual(self.once('echo "das| tset"', "", 3)[1], 'echo "das| tset"')


if __name__ == "__main__":
    unittest.main()
