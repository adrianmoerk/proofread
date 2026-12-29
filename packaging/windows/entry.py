"""PyInstaller entrypoint for proofread.exe."""

from proofread.windows.app import main

if __name__ == "__main__":
    raise SystemExit(main())
