"""`read --fixed-copy`: a flagged task that /fix-flawed-tasks fixed stays in the search."""
from __future__ import annotations

import hashlib
import os
from typing import List

from jobs import NO_LIMITS, LoopCase, Result, adapter, load, run, set_flag, write, write_json
from test_flags import LEFT_OUT, four_failing


def applied(task: str, label: str) -> dict:
    """A record of APPLIED.json as /fix-flawed-tasks writes it."""
    return {"task": task, "label": label, "round": "blind", "copy": 1, "edits": [] if label == "no-fix" else ["x"]}


class FixedCopy(LoopCase):
    def fixed_copy(self, records: List[dict], manifest: bool) -> str:
        path = os.path.join(self.tmp, "fixed")
        os.makedirs(path)
        if records:
            write_json(os.path.join(path, "APPLIED.json"), records)
        if manifest:
            write(os.path.join(path, "MANIFEST.json"), '{"hash": "abc"}\n')
        return path

    def read_with(self, run_dir: str, copy: str) -> Result:
        self.set_adapter(adapter("alpha", NO_LIMITS, {}))
        return run(["read", "--loop", self.loop, "--run", run_dir, "--budget-usd", "10", "--fixed-copy", copy])

    def flagged_run(self, runner: str) -> str:
        run_dir = four_failing(self.jobs, runner)
        for task in "abc":
            set_flag(run_dir, task, "flawed", True, None)
        return run_dir

    def keeps_the_fixed_task(self, runner: str) -> None:
        run_dir = self.flagged_run(runner)
        copy = self.fixed_copy([applied("a", "strict"), applied("b", "no-fix"), applied("zz", "clarifying")], True)
        r = self.read_with(run_dir, copy)
        self.assertEqual(r.code, 0, r.out + r.err)
        self.assertIn("kept by the fixed copy: 1 flagged task", r.out)
        self.classify_ok()
        rows = self.by_trial()
        self.assertEqual([rows[f"{t}__r"]["left_out"] for t in "abcd"], ["", "flag:flawed", "flag:flawed", ""])
        record = load(self.round_file(LEFT_OUT))
        self.assertEqual(record["kept"], {"bench/a": {"name": "a", "labels": ["strict"]}})
        with open(os.path.join(copy, "MANIFEST.json"), "rb") as fh:
            digest = hashlib.sha256(fh.read()).hexdigest()
        self.assertEqual(record["fixed_copy"], {"dir": copy, "manifest_sha256": digest, "manifest_hash": "abc",
                                                "not_in_run": ["zz"]})

    def test_a_fixed_task_stays_in_the_search(self) -> None:
        self.keeps_the_fixed_task("harbor")

    def test_a_fixed_unit_of_the_standard_stays_in_the_search(self) -> None:
        self.keeps_the_fixed_task("standard")

    def test_a_copy_without_applied_is_refused(self) -> None:
        r = self.read_with(self.flagged_run("harbor"), self.fixed_copy([], True))
        self.assertNotEqual(r.code, 0)
        self.assertIn("APPLIED.json", r.err)
        self.assertFalse(os.path.exists(self.round_file("input.json")))

    def test_a_copy_that_names_no_task_of_the_run_is_refused(self) -> None:
        r = self.read_with(self.flagged_run("standard"), self.fixed_copy([applied("zz", "strict")], False))
        self.assertNotEqual(r.code, 0)
        self.assertIn("zz", r.err)
        self.assertIn("a, b, c, d, p0, p1, p2, p3", r.err)
        self.assertFalse(os.path.exists(self.round_file("input.json")))

    def test_a_copy_without_a_manifest_records_none(self) -> None:
        r = self.read_with(self.flagged_run("harbor"), self.fixed_copy([applied("c", "lenient")], False))
        self.assertEqual(r.code, 0, r.out + r.err)
        record = load(self.round_file(LEFT_OUT))
        self.assertEqual((record["fixed_copy"]["manifest_sha256"], record["fixed_copy"]["manifest_hash"]), (None, None))
        self.assertEqual(sorted(record["tasks"]), ["bench/a", "bench/b"])

    def refused_manifest(self, text: str) -> None:
        copy = self.fixed_copy([applied("a", "strict")], False)
        write(os.path.join(copy, "MANIFEST.json"), text)
        r = self.read_with(self.flagged_run("harbor"), copy)
        self.assertNotEqual(r.code, 0)
        self.assertIn(os.path.join(copy, "MANIFEST.json"), r.err)
        self.assertNotIn("Traceback", r.err)
        self.assertFalse(os.path.exists(self.round_file("input.json")))

    def test_a_manifest_without_its_hash_is_refused(self) -> None:
        self.refused_manifest('{"files": {}}\n')

    def test_a_manifest_that_is_not_json_is_refused(self) -> None:
        self.refused_manifest("not json\n")

    def refused_applied(self, mode: int) -> None:
        copy = self.fixed_copy([], False)
        path = os.path.join(copy, "APPLIED.json")
        write(path, "not json\n")
        run_dir = self.flagged_run("harbor")
        os.chmod(path, mode)
        try:
            r = self.read_with(run_dir, copy)
        finally:
            os.chmod(path, 0o644)
        self.assertNotEqual(r.code, 0)
        self.assertIn(path, r.err)
        self.assertNotIn("Traceback", r.err)
        self.assertFalse(os.path.exists(self.round_file("input.json")))

    def test_an_applied_that_is_not_json_is_refused(self) -> None:
        self.refused_applied(0o644)

    def test_an_applied_that_cannot_be_read_is_refused(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("root reads a file without read permission")
        self.refused_applied(0o000)
