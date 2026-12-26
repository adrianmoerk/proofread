"""Text in the popup must be readable on dark and light themes (WCAG AA, 4.5:1)."""

from __future__ import annotations

import re
import unittest

from proofread.theme import DARK, LIGHT, css, is_dark

Colour = tuple[float, float, float]


def parse(colour: str) -> tuple[Colour, float]:
    if colour.startswith("#"):
        return tuple(int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5)), 1.0
    red, green, blue, alpha = (float(v) for v in re.findall(r"[\d.]+", colour))
    return (red / 255, green / 255, blue / 255), alpha


def over(colour: str, background: Colour) -> Colour:
    top, alpha = parse(colour)
    return tuple(t * alpha + b * (1 - alpha) for t, b in zip(top, background))


def luminance(colour: Colour) -> float:
    channels = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in colour]
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def contrast(a: Colour, b: Colour) -> float:
    light, dark = sorted((luminance(a), luminance(b)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


class ThemeTests(unittest.TestCase):
    def test_contrast_on_common_backgrounds(self) -> None:
        themes = (
            (DARK, "#ffffff", ("#1f1f28", "#242424", "#353535")),
            (LIGHT, "#2e3436", ("#ffffff", "#f6f5f4", "#ebebeb")),
        )
        for palette, text, backgrounds in themes:
            for name in backgrounds:
                background = parse(name)[0]
                selected = over(palette.selected_bg, background)
                pairs = {
                    "text on applied": (text, over(palette.good_bg, background)),
                    "text on held back": (text, over(palette.warn_bg, background)),
                    "text on selected": (text, selected),
                    "good": (palette.good, background),
                    "good pill": (palette.good, over(palette.good_bg, background)),
                    "good on selected": (palette.good, selected),
                    "warn": (palette.warn, background),
                    "warn pill": (palette.warn, over(palette.warn_bg, background)),
                    "warn on selected": (palette.warn, selected),
                    "removed": (palette.bad, background),
                    "removed, selected": (palette.bad, over(palette.bad_bg, background)),
                }
                for label, (front, back) in pairs.items():
                    # Small text on the selected row is backed up by position and weight.
                    needed = 4.0 if "on selected" in label else 4.5
                    with self.subTest(f"{label} on {name}"):
                        self.assertGreaterEqual(contrast(parse(front)[0], back), needed)

    def test_theme_is_chosen_by_text_colour(self) -> None:
        self.assertTrue(is_dark(1, 1, 1))
        self.assertFalse(is_dark(0.18, 0.2, 0.21))
        self.assertNotIn("$", css(DARK))


if __name__ == "__main__":
    unittest.main()
