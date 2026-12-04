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
         {"benchmark": "fakememo", "version": OTHER_PIN, "dataset": "all", "task": "m1"},
         {"benchmark": "fakememo", "version": OTHER_PIN, "dataset": "all", "task": None, "draw": "1 of 1"}]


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
        boxed = dict(fake, key="boxed", _ref="boxed", label="Boxed", backends=["container"])       # an agent of the container backend alone
        self.defs = {"benchmark": [bench, memo, judged], "agent": [fake, other, boxed], "module": []}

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
    def test_a_selection_file_is_its_members_and_a_task_without_an_id_is_left_out(self):
        s = self.suite()
        self.assertEqual([(m["id"], m["version"], m["units"]) for m in s["members"]],
                         [("fakebench.all", PIN, ["good", "wrong"]), ("fakebench.more", PIN, ["slow"]), ("fakememo.all", OTHER_PIN, ["m1"])])
        self.assertEqual((s["left_out"], suites.tasks(s), s["ref"], suites.workspace(s)), (1, 4, "demo", "suite-demo-2026-12"))

    def test_another_list_is_another_hash_and_an_order_is_not(self):
        first = self.suite()["hash"]
        self.assertEqual(self.suite(list(reversed(TASKS)))["hash"], first)
        self.assertNotEqual(self.suite(TASKS[1:])["hash"], first)

    def test_a_bad_entry_is_left_out_and_said(self):
        self.suite([dict(TASKS[0]), dict(TASKS[1], version=OTHER_PIN)])
        self.assertEqual(suites.load(str(self.tmp / "catalogue")), ([], ["suite demo: version 2026-12: 2026-12.json: fakebench is pinned twice"]))

    def test_a_task_file_that_is_no_object_is_left_out_and_said(self):
        self.suite()
        for text in ("[]", '"tasks"', "3"):
            (self.tmp / "catalogue" / "suites" / "demo" / "2026-12.json").write_text(text)
            self.assertEqual(suites.load(str(self.tmp / "catalogue")), ([], ["suite demo: version 2026-12: 2026-12.json: no tasks"]), text)

    def test_a_moved_pin_or_a_benchmark_outside_the_standard_is_refused(self):
        s = self.suite()
        moved = [dict(self.defs["benchmark"][0], upstream={"tested": "c" * 40}), self.defs["benchmark"][1]]
        with self.assertRaisesRegex(suites.Refused, "a moved pin is another version of the suite"):
            suites.groups(s, moved)
        with self.assertRaisesRegex(suites.Refused, "has no definition of the standard"):      # a benchmark only Harbor runs
            suites.groups(s, self.defs["benchmark"][:1])

    def test_what_a_version_fixes_for_a_benchmark_is_part_of_its_hash(self):
        self.assertNotEqual(self.suite()["hash"], self.suite(settings={"fakebench": {"backend": "container"}})["hash"])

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
        suites.groups(found[0], definitions.load("benchmark", every=True)[0])
        with mock.patch.dict(os.environ, {"NULLIUS_CATALOGUE": str(self.tmp / "none")}):
            self.assertEqual(suites.load(), ([], []))                     # none is bundled


class TheSets(Scratch):
    def test_each_benchmark_taken_gets_one_set_made_once_with_the_same_id(self):
        s = self.suite()
        made = suites.freeze(s, self.defs["benchmark"], ["fakebench.more"])
        self.assertEqual(list(made), ["fakebench"])                       # no member of fakememo taken: no set of it
        first = sets.load("fakebench", "demo-2026-12")
        self.assertEqual((sets.parts(first), first["label"]), ({"all": ["good", "wrong"], "more": ["slow"]}, "Demo 2026-12"))
        self.assertFalse(os.path.exists(sets.path_of("fakememo", "demo-2026-12")))
        os.remove(sets.path_of("fakebench", "demo-2026-12"))
        again = suites.freeze(s, self.defs["benchmark"])                  # made again, anywhere: the same set
        self.assertEqual((again["fakebench"]["id"], sets.latest(again["fakebench"])["hash"]), (first["id"], sets.latest(first)["hash"]))
        self.assertEqual(sets.parts(sets.load("fakememo", "demo-2026-12")), {"all": ["m1"]})

    def test_the_same_settings_in_another_order_are_the_same_version_and_freeze_again(self):
        one = self.suite(settings={"fakebench": {"backend": "container", "setup": "model"}, "fakememo": {"backend": "container"}})
        first = suites.freeze(one, self.defs["benchmark"])
        two = self.suite(settings={"fakememo": {"backend": "container"}, "fakebench": {"setup": "model", "backend": "container"}})
        self.assertEqual(one["hash"], two["hash"])
        again = suites.freeze(two, self.defs["benchmark"])
        self.assertEqual({k: sets.latest(e)["hash"] for k, e in first.items()}, {k: sets.latest(e)["hash"] for k, e in again.items()})

    def test_a_preview_writes_nothing_and_says_the_same_list(self):
        s = self.suite()
        seen = suites.freeze(s, self.defs["benchmark"], save=False)
        self.assertFalse((self.tmp / "catalogue" / "sets").exists())
        made = suites.freeze(s, self.defs["benchmark"])
        self.assertEqual({k: (e["id"], sets.latest(e)["hash"]) for k, e in seen.items()}, {k: (e["id"], sets.latest(e)["hash"]) for k, e in made.items()})

    def test_a_name_that_holds_another_list_is_refused_previewed_or_not(self):
        sets.create(self.defs["benchmark"][0], "demo 2026-12", dataset="all", units=["good"])
        for save in (False, True):
            with self.assertRaisesRegex(suites.Refused, "holds another list"):
                suites.freeze(self.suite(), self.defs["benchmark"], save=save)


if __name__ == "__main__":
    unittest.main()
