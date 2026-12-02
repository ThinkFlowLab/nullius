"""The /fix-flawed-tasks skill's script: agreed patches apply all or nothing to a copy, and a frozen copy is checked."""

import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / ".agents/skills/fix-flawed-tasks/scripts/fix.py"
spec = importlib.util.spec_from_file_location("fix_flawed_tasks_script", SCRIPT)
script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(script)

QUOTE = {"file": "fees.md", "text": "Fees are waived for gold customers only."}


def patch(task, label="strict", edits=None, **more):
    if edits is None:
        edits = [{"file": "tests/config.json", "old": '"amount": 50', "new": '"amount": 49'}]
    quotes = [] if label == "no-fix" else [QUOTE]
    return dict({"task": task, "label": label, "review": "agree", "quotes": quotes, "decisions": [],
                 "edits": edits}, **more)


class FixTasks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="nullius-fix-flawed-tasks-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.dataset, self.out = self.root / "ds", self.root / "fixed"
        for t in ("t1", "t2"):
            (self.dataset / t / "tests").mkdir(parents=True)
            (self.dataset / t / "tests" / "config.json").write_text('{"amount": 50}')
        (self.root / "material").mkdir()
        (self.root / "material" / "fees.md").write_text("Fees are waived\n for gold customers only.\n")
        self.n = 0

    def patches(self, *ps):
        self.n += 1
        d = self.root / f"patches{self.n}"
        d.mkdir()
        for i, p in enumerate(ps):
            (d / f"p{i}.json").write_text(json.dumps(p))
        return d

    def run_script(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            script.main([str(a) for a in argv])
        return out.getvalue()

    def checks(self, out, results=None, unchecked=(), nop_exceptions=()):
        results = {"t1": "SAFE"} if results is None else results
        (Path(out) / "CHECKS.json").write_text(json.dumps(
            {"results": results, "unchecked": list(unchecked), "nop_exceptions": list(nop_exceptions)}))

    def apply(self, *ps, dataset=None, out=None, material=False):
        argv = ["apply", dataset or self.dataset, out or self.out, "--patches", self.patches(*ps)]
        return self.run_script(*argv, *(["--material", self.root / "material"] if material else []))

    def test_edits_go_to_the_copy_and_the_original_is_untouched(self):
        before = script._hashes(self.dataset)
        self.apply(patch("t1"), patch("t2", label="no-fix", edits=[]), material=True)
        self.assertEqual(script._hashes(self.dataset), before)
        self.assertEqual((self.out / "t1/tests/config.json").read_text(), '{"amount": 49}')
        self.assertEqual((self.dataset / "t1/tests/config.json").read_text(), '{"amount": 50}')
        applied = {r["task"]: r for r in json.loads((self.out / "APPLIED.json").read_text())}
        self.assertEqual((applied["t1"]["label"], applied["t2"]["edits"]), ("strict", []))

    def test_one_bad_edit_writes_nothing(self):
        with self.assertRaisesRegex(SystemExit, "occurs 0 times"):
            self.apply(patch("t1"), patch("t2", edits=[{"file": "tests/config.json", "old": "absent", "new": "x"}]))
        self.assertFalse(self.out.exists())

    def test_patches_that_are_wrong_are_named(self):
        escape = [{"file": "x.txt", "old": None, "new": "x"}]
        for bad, msg in ((patch("t1", label="maybe"), "label"), (patch("t9"), "no such task"),
                         (patch("t1", edits=[]), "no-fix"), (patch("t1", round="peeked"), "round"),
                         (patch("t1", review="partly"), "agreed review"), (patch("t1", quotes=[]), "quotes"),
                         (patch("t1", edits=[{"file": "../../x", "old": None, "new": "x"}]), "outside"),
                         (patch("../outside", edits=escape), "task folder name"), (patch("t1/", edits=escape), "task"),
                         (patch("t1", edits=[{"file": "tests/config.json", "old": 5, "new": "x"}]), "old"),
                         (patch("t1", edits=[{"file": "tests/config.json", "new": "x"}]), 'needs "old"'),
                         (patch("t1", quotes=[{"file": 3, "text": QUOTE["text"]}]), "quotes must be a list"),
                         (patch("t1", quotes=[QUOTE["text"]]), "quotes must be a list"),
                         (patch("t1", quotes=[{"file": "fees.md"}]), "quotes must be a list"),
                         (patch("t1", quotes=[dict(QUOTE, text="Fees waived.")]), "too short")):
            with self.assertRaisesRegex(SystemExit, msg):
                self.apply(bad)
            self.assertFalse(self.out.exists())
        self.assertFalse((self.root / "outside").exists())

    def test_a_quote_must_be_in_the_material(self):
        with self.assertRaisesRegex(SystemExit, "quote not found"):
            self.apply(patch("t1", quotes=[dict(QUOTE, text="Fees are waived for silver customers only.")]),
                       material=True)

    def test_a_short_quote_is_too_short_even_when_found(self):
        with self.assertRaisesRegex(SystemExit, "too short") as caught:
            self.apply(patch("t1", quotes=[dict(QUOTE, text="gold customers")]), material=True)
        self.assertNotIn("not found", str(caught.exception))
        self.assertEqual(script.SHORTEST_QUOTE, 15)

    def test_the_same_file_under_two_spellings_keeps_both_edits(self):
        (self.dataset / "t1/tests/config.json").write_text('{"amount": 50, "fee": 5}')
        self.apply(patch("t1", edits=[{"file": "tests/config.json", "old": '"amount": 50', "new": '"amount": 49'},
                                      {"file": "./tests/config.json", "old": '"fee": 5', "new": '"fee": 0'},
                                      {"file": "environment/data.json", "old": None, "new": "{}"}]))
        self.assertEqual((self.out / "t1/tests/config.json").read_text(), '{"amount": 49, "fee": 0}')
        self.assertEqual((self.out / "t1/environment/data.json").read_text(), "{}")

    def test_a_tasks_own_record_named_files_are_kept_and_hashed(self):
        (self.dataset / "t1/CHECKS.json").write_text("task file")
        (self.dataset / "t1/sub").mkdir()
        (self.dataset / "t1/sub/MANIFEST.json").write_text("task file")
        self.apply(patch("t1"))
        self.assertEqual((self.out / "t1/CHECKS.json").read_text(), "task file")
        self.assertEqual((self.out / "t1/sub/MANIFEST.json").read_text(), "task file")
        self.checks(self.out)
        self.run_script("freeze", self.out)
        files = json.loads((self.out / "MANIFEST.json").read_text())["files"]
        self.assertIn("t1/CHECKS.json", files)
        self.assertIn("t1/sub/MANIFEST.json", files)
        self.assertNotIn("MANIFEST.json", files)

    def test_line_endings_are_kept(self):
        (self.dataset / "t1/tests/config.json").write_bytes(b'{\r\n"amount": 50\r\n}')
        self.apply(patch("t1"))
        self.assertEqual((self.out / "t1/tests/config.json").read_bytes(), b'{\r\n"amount": 49\r\n}')

    def test_the_copy_must_be_outside_the_dataset(self):
        with self.assertRaisesRegex(SystemExit, "outside the dataset"):
            self.apply(patch("t1"), out=self.dataset / "fixed")

    def test_freeze_verify_and_a_second_round(self):
        self.apply(patch("t1", round="evidence-informed"))
        with self.assertRaisesRegex(SystemExit, "no CHECKS.json"):
            self.run_script("freeze", self.out)
        self.checks(self.out, results={})
        with self.assertRaisesRegex(SystemExit, "no result for fixed task t1"):
            self.run_script("freeze", self.out)
        self.checks(self.out, unchecked=["t1"])
        with self.assertRaisesRegex(SystemExit, "t1 listed both with a result and as unchecked"):
            self.run_script("freeze", self.out)
        self.checks(self.out, results={"t1": "UNSAFE"})
        with self.assertRaisesRegex(SystemExit, "blocked, not frozen: UNSAFE t1"):
            self.run_script("freeze", self.out)
        self.checks(self.out, nop_exceptions=["t2"])
        out = self.run_script("freeze", self.out)
        manifest = json.loads((self.out / "MANIFEST.json").read_text())
        self.assertIn(manifest["hash"], out)
        self.assertEqual(manifest["tasks"], {"t1": [{"label": "strict", "round": "evidence-informed", "copy": 1}]})
        self.assertEqual(manifest["checks"]["nop_exceptions"], ["t2"])
        self.assertIn("CHECKS.json", manifest["files"])
        self.assertIn("unchanged", self.run_script("verify", self.out))
        with self.assertRaisesRegex(SystemExit, "exists"):
            self.run_script("freeze", self.out)
        second = self.root / "fixed2"
        self.apply(patch("t2"), patch("t1", label="clarifying", edits=[
            {"file": "tests/config.json", "old": "49", "new": "48"}]), dataset=self.out, out=second)
        self.assertEqual([r["task"] for r in json.loads((second / "APPLIED.json").read_text())], ["t1", "t2", "t1"])
        self.assertFalse((second / "MANIFEST.json").exists())
        self.assertFalse((second / "CHECKS.json").exists())
        self.checks(second, results={"t1": "SAFE"}, unchecked=["t2"])
        self.run_script("freeze", second)
        rounds = json.loads((second / "MANIFEST.json").read_text())["tasks"]["t1"]
        self.assertEqual([(r["label"], r["copy"]) for r in rounds], [("strict", 1), ("clarifying", 2)])
        (self.out / "t1/tests/config.json").write_text("changed")
        with self.assertRaisesRegex(SystemExit, "changed since freeze"):
            self.run_script("verify", self.out)

    def test_verify_sees_an_added_or_a_removed_file(self):
        self.apply(patch("t1"))
        self.checks(self.out, results={"t1": "SAFE"})
        self.run_script("freeze", self.out)
        extra = self.out / "t1/extra.txt"
        extra.write_text("new")
        with self.assertRaisesRegex(SystemExit, "changed since freeze"):
            self.run_script("verify", self.out)
        extra.rename(self.root / "extra-moved-aside.txt")
        self.assertIn("unchanged", self.run_script("verify", self.out))
        (self.out / "t1/tests/config.json").rename(self.root / "config-moved-aside.json")
        with self.assertRaisesRegex(SystemExit, "changed since freeze"):
            self.run_script("verify", self.out)


if __name__ == "__main__":
    unittest.main()
