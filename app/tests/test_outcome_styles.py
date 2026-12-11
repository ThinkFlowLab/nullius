"""Every outcome the reader can produce has a colour in this stylesheet.

The failure it catches is quiet: an outcome with no stylesheet entry paints a
colourless dot, which reads as "no data" rather than as the outcome it is.
Both palettes need every outcome.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

from nullius.runs import classify as C

STYLESHEET = Path(__file__).resolve().parents[1] / "static" / "style.css"


class OutcomeStyles(unittest.TestCase):
    def test_every_outcome_is_styled_in_both_themes(self):
        # An empty list would pass the loop vacuously, so the source of truth
        # is asserted rather than assumed.
        self.assertTrue(C.ORDER)
        self.assertTrue(set(C.INFRA_OUTCOMES).issubset(set(C.ORDER)))
        css = STYLESHEET.read_text(encoding="utf-8")
        for outcome in C.ORDER:
            with self.subTest(outcome):
                self.assertIn(f".oc-{outcome}", css, "no dot/segment/tag rule")
                self.assertEqual(css.count(f"--{outcome}:"), 2,
                                 "expected one colour definition per theme")

    def test_the_agent_error_colour_paints_that_outcome_alone(self):
        # Panels and alerts take --bad. The agent's error colour stands only in
        # rules whose selector names that outcome, in stylesheets and templates.
        app = STYLESHEET.parents[1]
        sheets = [p.read_text(encoding="utf-8") for p in sorted(app.glob("static/**/*.css"))]
        sheets += [block for p in sorted(app.glob("templates/**/*.html"))
                   for block in re.findall(r"<style[^>]*>(.*?)</style>", p.read_text(encoding="utf-8"), re.S)]
        rules = [rule for sheet in sheets
                 for rule in re.findall(r"([^{}]+)\{([^{}]*)\}", re.sub(r"/\*.*?\*/", "", sheet, flags=re.S))]
        painted = [" ".join(selector.split()) for selector, body in rules if "var(--agent_error)" in body]
        self.assertTrue(painted and all("agent_error" in selector for selector in painted), painted)


if __name__ == "__main__":
    unittest.main()
