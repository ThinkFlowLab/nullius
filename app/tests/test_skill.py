"""``nullius skill``: the manual fits its limit, names only commands that exist, and links the published docs."""
from __future__ import annotations

import contextlib
import io
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from nullius import cli, skill

APP = Path(__file__).resolve().parents[1]


def help_of(command: str) -> str:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.suppress(SystemExit):
        __import__(cli.MODULES[command], fromlist=["main"]).main(["--help"])
    return out.getvalue()


class Manual(unittest.TestCase):
    def test_the_manual_stays_under_1500_words_and_each_description_under_400_characters(self):
        self.assertLess(len(skill.manual().split()), 1500)
        every = skill.skills()
        shipped = {p.parent.name for g in skill.SHIPPED for p in (skill.SKILLS / g).glob("*/SKILL.md")}
        self.assertEqual(set(every), shipped)
        for name, s in every.items():
            with self.subTest(skill=name):
                self.assertEqual(s["dir"].name, name)
                self.assertTrue(s["description"])
                self.assertLess(len(s["description"]), 400)
                self.assertIn(f"`nullius skill {name}`: {s['description']}", skill.manual())

    def test_every_command_the_manual_names_exists(self):
        text = skill.manual()
        named = set(re.findall(r"\bnullius ([a-z][a-z-]*)(?: ([a-z][a-z-]*))?", text))
        self.assertIn(("runs", "list"), named)
        for command, sub in sorted(named):
            with self.subTest(command=command, sub=sub):
                self.assertIn(command, cli.COMMANDS)
                if command == "skill" and sub:
                    self.assertIn(sub, skill.skills())
                elif sub and command != "serve":
                    self.assertRegex(help_of(command), rf"\b{sub}\b")

    def test_the_folded_and_the_plain_description_read_the_same(self):
        plain = skill.front("---\nname: a\ndescription: One line. Two.\n---\nbody")
        folded = skill.front("---\nname: a\ndescription: >-\n  One line.\n  Two.\n---\nbody")
        self.assertEqual(plain, folded)

    def test_docs_links_print_as_the_published_pages_of_the_installed_minor_version(self):
        class Dist:
            metadata = type("M", (), {"get_all": lambda self, k: ["Documentation, https://example.org/docs/"],
                                      "__getitem__": lambda self, k: self.version})()

            def __init__(self, version, at):
                self.metadata.version, self.at = version, at

            def locate_file(self, name):
                return self.at
        here = skill.HERE
        for version, at, want in (("0.4.1", here, "https://example.org/docs/0.4/"),
                                  ("0.5.0rc1", here, "https://example.org/docs/main/"),
                                  ("0.4.1", here.parent / "elsewhere", "https://example.org/docs/main/")):
            with self.subTest(version=version, at=at), patch.object(skill.importlib.metadata, "distribution",
                                                                     return_value=Dist(version, at)):
                self.assertEqual(skill.docs_url(), want)
                self.assertEqual(skill.links("see docs/cli/exit-codes.md#a, docs/README.md and ../../docs/standard.md"),
                                 f"see {want}cli/exit-codes/#a, {want} and {want}standard/")
        self.assertNotRegex(skill.manual(), r"(?<![\w/.-])docs/[\w./-]+\.md")
        for target in re.findall(r"\]\(([^)]*)\)", skill.manual()):     # a relative link would not resolve outside the site
            self.assertTrue(target.startswith("https://"), target)
        self.assertIn("## Read a result", skill.manual())

    def test_a_workflow_is_headed_by_its_folder_its_python_and_the_evidence_rule(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(skill.main(["run-analysis"]), 0)
        head = out.getvalue().splitlines()
        self.assertEqual(head[0], f"Skill folder: {skill.SKILLS / 'evaluation' / 'run-analysis'}")
        self.assertEqual(head[1], "Python for its scripts: " + (shlex.quote(sys.executable) if skill._PACKAGED else
                         f"PYTHONPATH={shlex.quote(str(skill.HERE.parent))} {shlex.quote(sys.executable)}"))   # imports this nullius
        self.assertEqual(head[3], skill.EVIDENCE)
        self.assertNotIn("name: run-analysis", out.getvalue())
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(skill.main(["no-such"]), 3)
        self.assertIn("run-analysis", err.getvalue())


class Instructions(unittest.TestCase):
    """What ``nullius mcp`` sends: the shared rules and the tools, for an assistant that may have no shell."""

    def test_the_mcp_text_names_no_shell_command_and_stays_under_400_words(self):
        text = skill.instructions()
        self.assertLess(len(text.split()), 400)
        self.assertNotRegex(text, r"\bnullius [a-z]|(?<![\w-])--[a-z]|\bROOT\b|PYTHONPATH")

    def test_it_names_only_tools_the_server_has_and_shares_its_rules_with_the_manual(self):
        from nullius import mcp_server
        tools = skill.instructions().split("## The tools")[1].split("\n## ")[0]
        named = set(re.findall(r"`([a-z]+_[a-z_]+)`", tools))
        self.assertTrue(named and named <= set(mcp_server.TOOLS), named - set(mcp_server.TOOLS))
        for slot, value in skill.SHARED.items():
            with self.subTest(slot=slot):
                self.assertIn(skill.links(value), skill.instructions())
                self.assertIn(skill.links(value), skill.manual())


class Command(unittest.TestCase):
    def test_help_lists_skill_first_and_a_broken_settings_file_never_hides_the_manual(self):
        with tempfile.TemporaryDirectory(prefix="nullius-skill-") as tmp:
            root = Path(tmp)
            settings = root / "profile/config/settings.json"
            settings.parent.mkdir(parents=True)
            settings.write_text("{broken")
            env = {"PATH": os.environ.get("PATH", ""), "HOME": str(root), "NULLIUS_HOME": str(root / "profile"),
                   "PYTHONPATH": str(APP), "PYTHONDONTWRITEBYTECODE": "1"}

            def run(*args):
                return subprocess.run([sys.executable, "-m", "nullius", *args], cwd=root, env=env,
                                      capture_output=True, text=True)
            listed = [line.split()[0] for line in run("--help").stdout.split("\n\n")[-1].splitlines() if line.strip()]
            self.assertEqual(listed[0], "skill")
            got = run("skill")
            self.assertEqual((got.returncode, got.stderr), (0, ""))
            self.assertEqual(got.stdout, skill.manual())
            self.assertEqual(run("runs", "list", ".").returncode, 2)       # the other commands still refuse


if __name__ == "__main__":
    unittest.main()
