"""Suites: the entry and its frozen task list, the members' task sets, the recipe compiled into an ordinary run per
member and participant, and the command. No key, no network, no run: the fake benchmarks, pinned by hand."""
from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from nullius.standard import cli
from nullius.standard.contract import definitions
from nullius.standard.pages import recipe
from nullius.standard.runner import sets, suites

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "standard", "catalogue")
PIN, OTHER_PIN = "a" * 40, "b" * 40
TASKS = [{"benchmark": "fakebench", "version": PIN, "dataset": "all", "task": "good", "axes": ["ignored"]},
         {"benchmark": "fakebench", "version": PIN, "dataset": "all", "task": "wrong"},
         {"benchmark": "fakebench", "version": PIN, "dataset": "more", "task": "slow"},
         {"benchmark": "fakememo", "version": OTHER_PIN, "dataset": "all", "task": "m1"}]


class Scratch(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="nullius-suites-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        patch = mock.patch.dict(os.environ, {"NULLIUS_CATALOGUE": str(self.tmp / "catalogue")})
        patch.start(); self.addCleanup(patch.stop)
        bench = dict(definitions.get("benchmark", "fakebench", ROOT), upstream={"tested": PIN},
                     controls={"nop": {"source": "nullius", "from": "nothing said"}},
                     datasets=[{"id": "all", "units": 4}, {"id": "more", "units": 4}])
        memo = dict(definitions.get("benchmark", "fakememo", ROOT), upstream={"tested": OTHER_PIN})
        # a member whose answers a judge model grades: its check pays, and it needs one more port than Lesser proved
        judged = dict(bench, key="fakejudged", _ref="fakejudged", label="Fake judged", datasets=[{"id": "all", "units": 4}],
                      score=dict(bench["score"], judge={"model": "gpt-4.1", "says": "a model grades the answer"}))
        fake = definitions.get("agent", "fake", ROOT)
        other = dict(fake, key="lesser", _ref="lesser", label="Lesser", offers=[], proven={})
        self.defs = {"benchmark": [bench, memo, judged], "agent": [fake, other], "module": []}

    def suite(self, tasks=TASKS, settings=None, key="demo"):
        folder = self.tmp / "catalogue" / "suites" / key
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "2026-12.json").write_text(json.dumps({"tasks": tasks}))
        (folder / "suite.json").write_text(json.dumps({
            "schema": suites.SCHEMA, "key": key, "label": "Demo", "summary": "Two fakes.", "default": "2026-12",
            "versions": {"2026-12": {"tasks": "2026-12.json", **({"settings": settings} if settings else {})}}}))
        return suites.find(key)

    def recipe(self, **kw):
        s = suites.find(kw.get("benchmark", "demo"))                # every member, said: a launch names what it takes
        return dict({"version": 1, "harness": "standard", "name": "demo-run", "benchmark": "demo", "others": ["fake"], "provider": "openai",
                     "model": "gpt-5-mini", "unsandboxed": True, "where": "local", "datasets": [m["id"] for m in s["members"]] if s else []}, **kw)


class TheEntry(Scratch):
    def test_a_selection_file_is_its_members(self):
        s = self.suite()
        self.assertEqual([(m["id"], m["version"], m["units"]) for m in s["members"]],
                         [("fakebench.all", PIN, ["good", "wrong"]), ("fakebench.more", PIN, ["slow"]), ("fakememo.all", OTHER_PIN, ["m1"])])
        self.assertEqual((suites.tasks(s), s["ref"]), (4, "demo"))

    def test_a_bad_entry_is_left_out_and_said(self):
        self.suite([dict(TASKS[0]), dict(TASKS[1], version=OTHER_PIN)])
        self.assertEqual(suites.load(str(self.tmp / "catalogue")), ([], ["suite demo: version 2026-12: 2026-12.json: fakebench is pinned twice"]))
        self.suite(TASKS + [dict(TASKS[3], task=None)])                   # a task has an id
        self.assertEqual(suites.load(str(self.tmp / "catalogue")),
                         ([], ["suite demo: version 2026-12: 2026-12.json: a task names its benchmark, version, dataset and id"]))

    def test_a_task_file_that_is_no_object_is_left_out_and_said(self):
        self.suite()
        for text in ("[]", '"tasks"', "3"):
            (self.tmp / "catalogue" / "suites" / "demo" / "2026-12.json").write_text(text)
            self.assertEqual(suites.load(str(self.tmp / "catalogue")), ([], ["suite demo: version 2026-12: 2026-12.json: no tasks"]), text)

    def test_a_member_whose_pin_or_dataset_is_gone_or_whose_benchmark_is_not_the_standard_s_is_said_and_the_rest_stay(self):
        s = self.suite()
        gone = lambda benches: {k: v for g in suites.groups(s, benches) for k, v in g["gone"].items()}
        self.assertEqual(gone(self.defs["benchmark"]), {})
        moved = [dict(self.defs["benchmark"][0], upstream={"tested": "c" * 40}), self.defs["benchmark"][1]]
        self.assertEqual(gone(moved), {"fakebench.all": "its pin is gone", "fakebench.more": "its pin is gone"})
        self.assertEqual(gone(self.defs["benchmark"][:1]), {"fakememo.all": "not a standard benchmark"})      # one only Harbor runs
        fewer = [dict(self.defs["benchmark"][0], datasets=[{"id": "all", "units": 4}]), self.defs["benchmark"][1]]
        self.assertEqual(gone(fewer), {"fakebench.more": "dataset gone"})

    def test_a_version_is_any_key_a_benchmark_s_version_may_be(self):
        self.suite()
        entry = self.tmp / "catalogue" / "suites" / "demo" / "suite.json"
        for key, bad in (("v2-rc.1", []), ("a@b", ["suite demo: version a@b: a version's key, as a benchmark's"])):
            d = json.loads(entry.read_text())
            entry.write_text(json.dumps(dict(d, default=key, versions={key: next(iter(d["versions"].values()))})))
            self.assertEqual(([x["version"] for x in suites.load()[0]], suites.load()[1]), ([] if bad else [key], bad))

    def test_a_suite_named_as_a_benchmark_is_left_out_and_said(self):
        (self.tmp / "catalogue" / "benchmarks" / "demo").mkdir(parents=True)
        self.assertIsNone(self.suite())
        self.assertEqual(suites.load(), ([], ["suite demo: a benchmark has this key: give the suite another"]))
        self.suite(key="gsm8k")                                           # a bundled benchmark's key
        self.assertIn("suite gsm8k: a benchmark has this key: give the suite another", suites.load()[1])
        self.assertIsNone(suites.find("gsm8k"))

    def test_the_fixture_suite_finds_every_member_at_its_pin(self):
        shutil.copytree(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "suites"), self.tmp / "catalogue" / "suites")
        found, bad = suites.load()
        self.assertEqual(([s["ref"] for s in found], bad), (["smoke"], []))
        self.assertFalse([g["gone"] for g in suites.groups(found[0], definitions.load("benchmark", every=True)[0]) if g["gone"]])
        with mock.patch.dict(os.environ, {"NULLIUS_CATALOGUE": str(self.tmp / "none")}):
            self.assertEqual(suites.load(), ([], []))                     # none is bundled


if __name__ == "__main__":
    unittest.main()
