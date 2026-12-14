"""Every outcome the reader can produce has a colour in this stylesheet.

The failure it catches is quiet: an outcome with no stylesheet entry paints a
colourless dot, which reads as "no data" rather than as the outcome it is.
Both palettes need every outcome.
"""
from __future__ import annotations

import re
import unittest
from itertools import combinations
from pathlib import Path

from nullius.runs import classify as C
from nullius.runs import feasibility as F

from . import palette
from .test_palette import scopes

STYLESHEET = Path(__file__).resolve().parents[1] / "static" / "style.css"
FEASIBILITY = STYLESHEET.parents[1] / "templates" / "runs" / "feasibility.html"
# Feasibility's broken task takes the --agent_error colour: both broke. Its tag and its chip, and no other rule.
BROKEN_TASK = {".tag.fv-task_broken", ".chip.fv-task_broken::before"}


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

    def test_every_two_outcome_colours_keep_apart_in_both_themes(self):
        # A chip, a segment or a swatch says its outcome by colour alone. "Rate limited" and "Run stopped" were two
        # greys, 1.4 apart (CIE76) in the dark theme and 4.1 in the light one.
        for theme, tokens in palette.parse_scopes().items():
            for a, b in combinations(C.ORDER, 2):
                apart = palette.delta_e_76(palette.to_rgb(tokens[a]), palette.to_rgb(tokens[b]))
                self.assertGreaterEqual(apart, 18, f"{theme}: {a} and {b} are {apart:.1f} apart")

    def test_a_failed_task_keeps_apart_from_its_neighbours_for_red_green_readers(self):
        # Chips and bars draw a failed task beside a passed one and the two patch failures, with no mark. Under
        # deuteranopia the light theme's red was 1.1 from "Patch failed tests" and 4.0 from "Patch did not apply". A
        # lighter red was 11.9 from the first and, under protanopia, 13.1 from the passed one. The smallest is now 15.0.
        for theme, tokens in palette.parse_scopes().items():
            failed = palette.to_rgb(tokens[C.FAILED_VERIFICATION])
            for other in (C.RESOLVED, C.PATCH_FAILED_TESTS, C.PATCH_NOT_APPLIED):
                for vision in ("deuteranopia", "protanopia"):
                    apart = palette.delta_e_76(palette.simulate(failed, vision), palette.simulate(palette.to_rgb(tokens[other]), vision))
                    self.assertGreaterEqual(apart, 14, f"{theme}, {vision}: {C.FAILED_VERIFICATION} and {other} are {apart:.1f} apart")

    def test_the_agent_error_colour_paints_that_outcome_alone(self):
        # Panels and alerts take --bad. The --agent_error colour stands only in
        # rules whose selector names that outcome, in stylesheets and templates,
        # and on Feasibility's broken task.
        app = STYLESHEET.parents[1]
        sheets = [p.read_text(encoding="utf-8") for p in sorted(app.glob("static/**/*.css"))]
        sheets += [block for p in sorted(app.glob("templates/**/*.html"))
                   for block in re.findall(r"<style[^>]*>(.*?)</style>", p.read_text(encoding="utf-8"), re.S)]
        rules = [rule for sheet in sheets
                 for rule in re.findall(r"([^{}]+)\{([^{}]*)\}", re.sub(r"/\*.*?\*/", "", sheet, flags=re.S))]
        painted = [" ".join(selector.split()) for selector, body in rules if "var(--agent_error)" in body]
        self.assertTrue(painted and all("agent_error" in selector or selector in BROKEN_TASK for selector in painted), painted)
        self.assertEqual(BROKEN_TASK - set(painted), set(), "allowed the colour, and painting with another")

    def test_feasibility_verdicts_keep_apart_in_both_themes(self):
        # Each verdict class has a tag and a chip on one token. Two classes on one colour read as one verdict:
        # "Task broken" and "Reference rejected" were both #f26a62 in the dark theme.
        page = FEASIBILITY.read_text(encoding="utf-8")
        tags = dict(re.findall(r"\.tag\.fv-(\w+) \{ --outcome-color: var\(--([\w-]+)\); \}", page))
        chips = dict(re.findall(r"\.chip\.fv-(\w+)::before \{ background: var\(--([\w-]+)\); \}", page))
        self.assertEqual(set(tags), set(F.ORDER))
        self.assertEqual(chips, tags)
        for theme, tokens in palette.parse_scopes().items():
            for a, b in combinations(F.ORDER, 2):
                apart = palette.delta_e_76(palette.to_rgb(tokens[tags[a]]), palette.to_rgb(tokens[tags[b]]))
                self.assertGreaterEqual(apart, 15, f"{theme}: {a} and {b} are {apart:.1f} apart")

    def test_every_tags_text_clears_aa_on_its_tint(self):
        # A tag writes its words in a share of its token in --text, on a tint of the token. At the shared 75% the deep
        # red of --agent_error left "Execution error" and Feasibility's "Task broken" at 3.69:1 in the dark theme.
        # Measured: of the shared rule and the tag's own `.tag.X` rules, the last colour in the file's order, the one a
        # browser applies between rules of equal specificity. A colour under another selector holding `.tag.X`, or one
        # this test cannot read, fails the tag. Not read: other stylesheets, an at-rule's condition, an ancestor's opacity.
        mix = lambda share, a, b: tuple(share * x + (1 - share) * y for x, y in zip(a, b))   # color-mix in srgb
        readable = r"var\(--([\w-]+)\)|color-mix\(in srgb, var\(--outcome-color\) (\d+)%, var\(--text\)\)"
        themes = scopes()
        for path, prefix, order in ((STYLESHEET, "oc", C.ORDER), (FEASIBILITY, "fv", F.ORDER)):
            css = path.read_text(encoding="utf-8")
            css = re.sub(r"/\*.*?\*/", "", "".join(re.findall(r"<style[^>]*>(.*?)</style>", css, re.S)) or css, flags=re.S)
            token = dict(re.findall(r"\.tag\.%s-(\w+) \{ --outcome-color: var\(--([\w-]+)\); \}" % prefix, css))
            tint = int(re.search(r"background: color-mix\(in srgb, var\(--outcome-color\) (\d+)%, var\(--surface\)\)", css)[1]) / 100
            colours = [(" ".join(selector.split()), value.strip()) for selector, body in re.findall(r"([^{};]+)\{([^{}]*)\}", css)
                       for value in re.findall(r"(?<![\w-])color\s*:([^;]*)", body)]
            for name in order:
                tag = f"{prefix}-{name}"
                own = r"\.tag\.%s(?![\w-])" % tag
                equal = own + r'|\.tag:is\([^)]*\.%s(?![\w-])[^)]*\)|\.tag\[class\*="%s-"\]' % (tag, prefix)
                with self.subTest(tag=tag):
                    named = [(s, v) for s, v in colours if re.search(own, s) or re.fullmatch(equal, s)]
                    self.assertTrue(named, "no rule colours this tag's words")
                    self.assertEqual([(s, v) for s, v in named if not (re.fullmatch(equal, s) and re.fullmatch(readable, v))], [],
                                     "colour rules this test cannot read")
                    rule = re.fullmatch(readable, named[-1][1])
                    for theme, tokens in themes.items():
                        colour, text, surface = (palette.to_rgb(tokens[t]) for t in (token[name], "text", "surface"))
                        ink = palette.to_rgb(tokens[rule[1]]) if rule[1] else mix(int(rule[2]) / 100, colour, text)
                        ratio = palette.contrast(ink, mix(tint, colour, surface))
                        with self.subTest(tag=tag, theme=theme):
                            self.assertGreaterEqual(ratio, 4.5, f"its words are {ratio:.2f}:1 on its tint")


if __name__ == "__main__":
    unittest.main()
