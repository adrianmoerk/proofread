"""Starts the desktop's helper programs: never through a shell, always with a time limit."""

from __future__ import annotations

import shutil
import subprocess
import sys
from typing import Mapping, Sequence


def which(program: str) -> str | None:
    return shutil.which(program)


def capture(
    argv: Sequence[str], *, timeout: float = 1.5, env: Mapping[str, str] | None = None
) -> subprocess.CompletedProcess[bytes] | None:
    """Run and collect the output. None: not installed, not startable, or too slow."""
    try:
        return subprocess.run(
            list(argv), stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, check=False, env=env
        )
    except (OSError, subprocess.SubprocessError):
        return None


def output(argv: Sequence[str], *, timeout: float = 1.5) -> bytes | None:
    """The output of a successful run, else None."""
    done = capture(argv, timeout=timeout)
    return done.stdout if done is not None and done.returncode == 0 else None


def succeeds(
    argv: Sequence[str], *, data: bytes = b"", timeout: float = 1.5, env: Mapping[str, str] | None = None
) -> bool:
    """Run with `data` on stdin. Doesn't collect output, because clipboard tools stay in
    the background as the owner of the selection and would keep a pipe open."""
    try:
        done = subprocess.run(
            list(argv), input=data, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=timeout, check=False, env=env,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def notify(summary: str, body: str = "", *, urgency: str = "low", timeout_ms: int = 2500) -> None:
    argv = ["notify-send", "-a", "Schreibprüfung", "-u", urgency, "-t", str(timeout_ms), summary]
    if body:
        argv.append(body)
    if not succeeds(argv, timeout=3.0):
        print(f"{summary}: {body}" if body else summary, file=sys.stderr)
