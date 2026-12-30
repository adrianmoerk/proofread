"""`python -m proofread`, for a checkout that isn't installed."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
