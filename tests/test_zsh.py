"""The zsh widget against a stand-in for proofread-popup and its exit codes."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

HERE = Path(__file__).parent


@unittest.skipUnless(shutil.which("zsh"), "needs zsh")
class ZshWidgetTests(unittest.TestCase):
    def test_widget(self) -> None:
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        popup = directory / "popup"
        popup.write_text(
            '#!/bin/sh\ncat > "$POPUP_INPUT"\nprintf %s "$POPUP_STDOUT"\nprintf %s "$POPUP_STDERR" >&2\nexit "$POPUP_CODE"\n',
            encoding="utf-8",
        )
        popup.chmod(0o755)
        env = {k: v for k, v in os.environ.items() if k != "DISPLAY"}
        env |= {
            "WAYLAND_DISPLAY": "none", "TMPDIR": str(directory), "HOME": str(directory), "LC_ALL": "C.UTF-8",
            "POPUP_INPUT": str(directory / "input"), "PROOFREAD_POPUP": str(popup),
        }
        done = subprocess.run(
            ["zsh", "-f", str(HERE / "zsh_widget.zsh"), str(HERE.parent / "shell/proofread.zsh")],
            env=env, capture_output=True, text=True, timeout=120, check=False,
        )
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        self.assertEqual(done.stdout.count("ok: "), 11, done.stdout)


if __name__ == "__main__":
    unittest.main()
