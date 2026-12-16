"""Every skill's description is one plain YAML line under 400 characters: assistants read each one into every session."""

import re
import unittest
from pathlib import Path

AGENTS = Path(__file__).resolve().parents[2] / ".agents"


class Descriptions(unittest.TestCase):
    def test_each_description_is_one_plain_line_under_400_characters(self):
        skills = {p.resolve() for p in AGENTS.rglob("SKILL.md")}
        self.assertGreater(len(skills), 10)
        for skill in sorted(skills):
            with self.subTest(skill=str(skill.relative_to(AGENTS.parent))):
                front = skill.read_text(encoding="utf-8").split("---")[1]
                line = re.search(r"^description:(.*)\n(?=\S|\Z)", front, re.M)
                self.assertIsNotNone(line, "no description, or one that runs onto a second line")
                text = line.group(1).strip()
                self.assertNotRegex(text[:1], r"[>|'\"]", "a block or quoted scalar")
                self.assertNotRegex(text, r": | #", "breaks a plain YAML scalar")
                self.assertLess(len(text), 400)


if __name__ == "__main__":
    unittest.main()
