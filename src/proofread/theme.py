"""Colours of the popup for dark and light themes. test_theme.py checks their contrast."""

from __future__ import annotations

from dataclasses import dataclass
from string import Template


@dataclass(frozen=True)
class Palette:
    """Text colours are solid; highlights are translucent, so any theme background works."""

    good: str  # applied change
    warn: str  # held back, please check
    bad: str  # removed text
    good_bg: str
    warn_bg: str
    bad_bg: str
    selected_bg: str


DARK = Palette(
    good="#8fd9a3",
    warn="#f2c56b",
    bad="#ffa198",
    good_bg="rgba(95,200,120,0.20)",
    warn_bg="rgba(240,185,75,0.18)",
    bad_bg="rgba(235,95,95,0.20)",
    selected_bg="rgba(90,150,255,0.36)",
)
LIGHT = Palette(
    good="#146c2e",
    warn="#7a4f00",
    bad="#a8201a",
    good_bg="rgba(40,160,80,0.16)",
    warn_bg="rgba(230,160,20,0.20)",
    bad_bg="rgba(220,60,50,0.13)",
    selected_bg="rgba(40,110,240,0.22)",
)


def is_dark(red: float, green: float, blue: float) -> bool:
    """Whether text of this colour (0..1 per channel) belongs to a dark theme."""
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue > 0.5


_CSS = Template("""
.proofread-root { padding: 14px 16px; }
.proofread-title { font-weight: 700; font-size: 16px; }
.proofread-dim { opacity: 0.75; font-size: 12px; }
.proofread-heading { font-weight: 600; font-size: 13px; }
.proofread-pill {
  font-size: 12px; font-weight: 600; padding: 2px 10px; border-radius: 999px;
  color: $good; background-color: $good_bg;
}
.proofread-pill.is-off { color: $warn; background-color: $warn_bg; }
.proofread-banner {
  padding: 8px 12px; border-radius: 8px; font-size: 13px;
  background-color: $warn_bg; border: 1px solid alpha($warn, 0.55);
}
.proofread-held-back {
  padding: 5px 6px 5px 12px; border-radius: 8px; font-size: 13px;
  color: $warn; background-color: $warn_bg;
}
.proofread-held-back button { padding: 2px 10px; min-height: 22px; }
.proofread-frame {
  border-radius: 8px; border: 1px solid alpha(currentColor, 0.18);
  background-color: alpha(currentColor, 0.04);
}
textview.proofread-preview { font-size: 15px; background-color: transparent; }
textview.proofread-preview text { background-color: transparent; color: inherit; }
textview.proofread-preview.is-waiting { opacity: 0.6; }
.proofread-list { background-color: transparent; }
.proofread-list row {
  padding: 7px 12px; border-left: 3px solid transparent;
  color: inherit; background-color: transparent;
}
.proofread-list row:hover { background-color: alpha(currentColor, 0.06); }
.proofread-list row:selected {
  color: inherit; background-color: $selected_bg; border-left-color: currentColor;
}
.hunk-before { font-size: 14px; color: $bad; text-decoration: line-through; }
.hunk-arrow { font-size: 14px; opacity: 0.7; }
.hunk-after { font-size: 14px; font-weight: 700; color: $good; }
.is-off .hunk-before { color: inherit; text-decoration: none; font-weight: 700; }
.is-off .hunk-after { color: $warn; font-weight: 400; }
.hunk-badge { font-size: 12px; padding: 1px 9px; border-radius: 999px; background-color: alpha(currentColor, 0.10); }
.is-off .hunk-badge { color: $warn; background-color: $warn_bg; }
.hunk-explanation { font-size: 12.5px; }
.proofread-key {
  font-size: 11px; font-weight: 600; padding: 0 6px; border-radius: 5px;
  border: 1px solid alpha(currentColor, 0.45);
}
.proofread-big { font-size: 18px; font-weight: 700; }
.proofread-status { font-size: 14px; }
.proofread-tick { font-size: 34px; font-weight: 700; color: $good; }
.proofread-cross { font-size: 34px; font-weight: 700; color: $warn; }
.proofread-command {
  font-family: monospace; font-size: 14px; padding: 6px 14px; border-radius: 6px;
  background-color: alpha(currentColor, 0.10);
}
""")


def css(palette: Palette) -> str:
    return _CSS.substitute(vars(palette))
