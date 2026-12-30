"""proofread-popup: stdin -> review popup -> stdout, for zsh, Neovim and scripts.

Exit codes, which shell/proofread.zsh and editors/nvim rely on:
0: the corrected text is on stdout. 3: the text stays as it is (cancelled, or nothing
to change); ignore stderr, GTK may have written warnings there. Anything else: it
failed, and stderr says why.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

from .config import ConfigError, load_config
from .desktop import DesktopError, detect, open_windows
from .desktop.windows import Windows
from .popup import preset_loaders, run_gtk_popup
from .review import LoadTask, add_format_loader, check_loader

UNCHANGED = 3


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="proofread-popup",
        description="Schreibprüfungs-Popup als Filter: Text auf stdin, korrigierter Text auf stdout. "
        "Exit-Code 0: korrigiert, 3: unverändert, 1: Fehler (Grund auf stderr).",
    )
    p.add_argument("--config", type=Path, default=None, help="Pfad zur config.json.")
    return p


def _open_windows(desktop: str) -> Windows:
    try:
        return open_windows(detect(os.environ) if desktop == "auto" else desktop)
    except DesktopError:
        return Windows()  # opening the popup will say what is wrong


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    text = sys.stdin.read()
    if not text.strip():
        return UNCHANGED
    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        print(f"Schreibprüfung: {exc}", file=sys.stderr)
        return 1
    if len(text) > cfg.max_input_chars:
        print(f"Text zu lang ({len(text)} von höchstens {cfg.max_input_chars} Zeichen).", file=sys.stderr)
        return 1

    load = check_loader(text, cfg)
    task = LoadTask(load).start()  # first, so the model works while the desktop is asked
    try:
        windows = _open_windows(cfg.desktop)
        win = windows.active()
    except BaseException:
        task.cancel()
        raise
    try:
        result = run_gtk_popup(
            text,
            load,
            task=task,
            make_loader=preset_loaders(text, cfg),
            current_preset=cfg.prompt_preset,
            add_format=lambda checked: add_format_loader(checked, cfg),
            ui_language=cfg.ui_language,
        )
    except Exception as exc:
        print(f"Schreibprüfung: {exc}", file=sys.stderr)
        return 1
    finally:
        windows.focus(win.id)
    if result.text is None:
        return UNCHANGED

    sys.stdout.write(result.text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
