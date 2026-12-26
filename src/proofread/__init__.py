"""Local German/English proofreading assistant."""

from .diff_guard import Hunk, ProofreadPlan, apply_hunks, build_plan

__all__ = ["Hunk", "ProofreadPlan", "apply_hunks", "build_plan"]
__version__ = "0.1.0"
