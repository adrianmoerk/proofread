# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for a single portable Windows proofread.exe (windowed, no console)."""

from pathlib import Path
import sys

ROOT = Path(SPECPATH).resolve().parents[1]
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))

from proofread.windows.win32 import make_default_ico_bytes

a = Analysis(
    [str(ROOT / "packaging" / "windows" / "entry.py")],
    pathex=[str(SRC)],
    binaries=[],
    datas=[
        (str(ROOT / "scripts" / "pins.env"), "."),
    ],
    hiddenimports=[
        "proofread.windows.app",
        "proofread.windows.llm_manager",
        "proofread.windows.popup_tk",
        "proofread.windows.win32",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "gi",
        "cairo",
        "proofread.popup_gtk",
        "proofread.daemon",
        "proofread.desktop_cli",
        "proofread.keybinds",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data)

# Write after Analysis() so PyInstaller --clean cannot delete the generated icon.
BUILD_ICON = Path(WORKPATH) / "proofread.ico"
BUILD_ICON.parent.mkdir(parents=True, exist_ok=True)
BUILD_ICON.write_bytes(make_default_ico_bytes())

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="proofread",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(BUILD_ICON),
)
