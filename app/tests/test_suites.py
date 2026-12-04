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


class TheFit(Scratch):
    def test_an_agent_runs_the_members_it_fits_the_others_are_unsupported_and_one_that_fits_none_is_unfit(self):
        s = self.suite(TASKS[:3] + [{"benchmark": "fakejudged", "version": PIN, "dataset": "all", "task": "good"}], settings={"fakebench": {"backend": "local"}})
        p = suites.plan(s, self.defs, ["fake", "boxed", "lesser", "nop"])
        self.assertEqual((p["agents"], p["mixed"]), (["fake", "boxed"], ""))      # Boxed cannot run Fake bench on local: unsupported for it, the other runs
        self.assertEqual(p["unsupported"], {"boxed": [("Fake bench", "Boxed runs on the container backend alone, and the suite runs this member on local")]})
        self.assertEqual([label for label, _ in p["unfit"]["lesser"]], ["Fake bench", "Fake judged"])
        # members that take an agent beside one that takes a Module: none runs, none is unfit, and why
        p = suites.plan(self.suite(TASKS[:4]), self.defs, ["fake", "lesser"])
        self.assertEqual((p["agents"], p["unfit"], p["unsupported"]), ([], {}, {}))
        self.assertEqual(p["mixed"], "Fake bench takes an agent and Fake memory bench takes a Module: untick one kind, they run in launches of their own")
        s = self.suite(TASKS[:3] + [{"benchmark": "fakejudged", "version": PIN, "dataset": "all", "task": "good"}])
        p = suites.plan(s, self.defs, ["fake", "lesser", "nop"], chosen=["fakebench.all", "fakejudged.all"])     # the member unticked
        self.assertEqual((p["agents"], list(p["unfit"]), p["unsupported"]), (["fake"], ["lesser"], {}))
        self.assertEqual([r["fit"]["fake"] for r in p["rows"]], [[], []])
        self.assertIn("needs agent.task/v1", p["rows"][0]["fit"]["lesser"][0])
        self.assertEqual([r["controls"] for r in p["rows"]], [["nop"], ["nop"]])

    def test_the_backend_an_agent_needs_is_the_one_its_runs_get(self):
        s = self.suite(TASKS[:3])
        row, = suites.plan(s, self.defs, ["fake", "boxed"])["rows"]
        self.assertEqual((row["backend"], row["fit"]), ({"fake": "local", "boxed": "container"}, {"fake": [], "boxed": []}))
        s = self.suite(TASKS[:3], settings={"fakebench": {"backend": "local"}})                # the suite fixes another for the member
        p = suites.plan(s, self.defs, ["boxed"])
        self.assertEqual(p["unfit"]["boxed"], [("Fake bench", "Boxed runs on the container backend alone, and the suite runs this member on local")])
        self.assertEqual((p["agents"], p["unsupported"]), ([], {}))        # its one member: it fits none

    def test_a_ceiling_is_shared_by_task_count_between_the_runs_that_pay(self):
        self.assertEqual(suites.shares(3, [(2, True), (1, True), (5, False)]), [2.0, 1.0, None])
        self.assertEqual(suites.shares(1, [(1, True), (2, True)]), [0.333333, 0.666666])       # never more than the ceiling in all
        self.assertEqual(suites.shares(0.000001, [(1, True), (9, True)])[0], 0.0)              # too small to hold


class TheRecipe(Scratch):
    MEMBERS = TASKS[:3] + [{"benchmark": "fakejudged", "version": PIN, "dataset": "all", "task": "good"}]

    def compile(self, **kw):
        asks = {k: kw.pop(k) for k in ("unpriced",) if k in kw}
        return recipe.compile(self.recipe(**kw), self.defs, **asks)

    def test_each_member_with_each_participant_is_an_ordinary_run_bound_to_its_list(self):
        s = self.suite(self.MEMBERS)
        out = self.compile(others=["nop", "fake"])
        self.assertEqual(out["errors"], [])
        self.assertEqual([r["name"] for r in out["runs"]],
                         ["demo-run-fakebench-all-nop", "demo-run-fakebench-all-fake", "demo-run-fakebench-more-nop", "demo-run-fakebench-more-fake",
                          "demo-run-fakejudged-nop", "demo-run-fakejudged-fake"])
        one = out["runs"][3]
        mark, set_hash = out["suite"]["digest"], sets.latest(suites.freeze(s, self.defs["benchmark"], save=False)["fakebench"])["hash"]
        self.assertEqual(one["out"]["shards"][0]["command"],
                         f'nullius standard run fakebench fake --model gpt-5-mini --provider openai --dataset more --set demo-2026-12 --set-hash {set_hash} '
                         f'--suite demo@2026-12:{mark}:{s["hash"]}:{suites.pin(self.defs["benchmark"][0], self.defs["agent"][0])} -j 1 --name demo-run-fakebench-more-fake --unsandboxed --from-run --jobs "${{NULLIUS_JOBS:-jobs_standard}}"')
        self.assertEqual(one["recipe"]["suite"]["bound"],                                      # what its command is held to
                         {"benchmark": "fakebench", "other": "fake", "model": "gpt-5-mini", "dataset": "more", "limit": None, "backend": "local", "max_usd": None})
        self.assertEqual([len(r["out"]["parts"]) for r in out["runs"]], [1] * 6)               # one part each: none ever pauses
        self.assertEqual({j["launch"] for j in out["jobs"]}, {"demo-run"})                     # one launch on the Runs page
        self.assertEqual((out["suite"]["workspace"], out["suite"]["tasks"], out["confirm"]), ("suite-demo-2026-12", 4, ""))
        self.assertFalse((self.tmp / "catalogue" / "sets").exists())                           # compiled, nothing written
        self.assertEqual(self.compile(others=["nop", "fake"], name="another")["suite"]["digest"], mark)      # the name is no part of what was reviewed
        self.assertNotEqual(self.compile(others=["fake"])["suite"]["digest"], mark)

    def test_a_check_alone_gets_no_key_and_a_judged_member_s_check_its_judge_s(self):
        self.suite(self.MEMBERS)
        out = self.compile(others=["nop"], model="")
        self.assertEqual(out["errors"], [])
        self.assertEqual([(r["benchmark"], r["out"]["keyless"]) for r in out["runs"]], [("fakebench", True), ("fakebench", True), ("fakejudged", False)])

    def test_an_agent_that_fails_a_member_is_refused_with_the_members_to_untick(self):
        self.suite()
        said, = [e["message"] for e in self.compile(others=["fake"])["errors"]]
        self.assertEqual(said, "Fake bench takes an agent and Fake memory bench takes a Module: untick one kind, they run in launches of their own.")
        self.assertIn("Choose the members of Demo to run.", [e["message"] for e in self.compile(datasets=[])["errors"]])     # never all by default
        self.assertIn("Choose the members of Demo to run.", [e["message"] for e in self.compile(dataset="all")["errors"]])
        out = self.compile(others=["fake", "lesser"], datasets=["fakebench.all", "fakebench.more"])
        self.assertEqual([e["step"] for e in out["errors"]], [recipe.STEP["agent"]])
        self.assertIn("Lesser fits no member chosen: Fake bench (needs agent.task/v1", out["errors"][0]["message"])
        self.assertEqual(out["runs"], [])                                                      # nothing runs for one agent alone

    def test_an_agent_runs_the_members_it_fits_and_each_of_its_runs_records_the_others_as_unsupported(self):
        s = self.suite(self.MEMBERS, settings={"fakebench": {"backend": "local"}})             # Boxed cannot run on local
        out = self.compile(others=["nop", "boxed", "fake"])
        self.assertEqual(out["errors"], [])
        self.assertEqual([r["name"] for r in out["runs"]],
                         ["demo-run-fakebench-all-nop", "demo-run-fakebench-all-fake", "demo-run-fakebench-more-nop", "demo-run-fakebench-more-fake",
                          "demo-run-fakejudged-nop", "demo-run-fakejudged-boxed", "demo-run-fakejudged-fake"])
        why = "Boxed runs on the container backend alone, and the suite runs this member on local"
        record = [{"member": "fakebench.all", "label": "Fake bench all", "tasks": 2, "why": why},
                  {"member": "fakebench.more", "label": "Fake bench more", "tasks": 1, "why": why}]
        # the agent's own runs alone: never a check's, nor another agent's
        self.assertEqual([r["recipe"]["suite"].get("unsupported") for r in out["runs"]], [None] * 5 + [record, None])
        self.assertEqual(out["suite"]["unsupported"], [dict(x, who="boxed", name="Boxed") for x in record])
        # the backend an agent needs moves only the members it runs
        self.assertEqual([r["backend"] for r in out["runs"]], ["local"] * 4 + ["local", "container", "container"])
        rows = {r[1]: r[2] for r in out["review"]}
        self.assertIn("Fake agent · unsupported: Boxed", rows["Fake bench"])
        self.assertNotIn("unsupported", rows["Fake judged"])
        self.assertTrue(rows["Scope"].endswith("7 runs, one after the other · 3 tasks unsupported"), rows["Scope"])
        # what is unsupported is part of what was reviewed, and a launch with none keeps its digest
        runs = [dict(r, recipe=dict(r["recipe"], max_usd=None)) for r in out["runs"]]
        self.assertEqual(suites.digest(s, runs, [dict(member=x["member"], who="boxed", why=why) for x in record]), out["suite"]["digest"])
        self.assertNotEqual(suites.digest(s, runs), out["suite"]["digest"])
        self.assertEqual(suites.digest(s, runs, []), suites.digest(s, runs))
        self.assertEqual(suites.digest(s, runs, [dict(member=x["member"], who="boxed", why=why) for x in record[::-1]]), out["suite"]["digest"])     # in any order
        # the rest of a launch: each run carries the same record, whichever runs are asked for
        rest = self.compile(others=["nop", "boxed", "fake"], only=[["fakejudged.all", "boxed"]])
        self.assertEqual([r["recipe"]["suite"]["unsupported"] for r in rest["runs"]], [record])
        # a member no agent chosen fits is not run, and said; its checks still are
        out = self.compile(others=["nop", "boxed"])
        self.assertEqual(([r["name"] for r in out["runs"]], out["errors"]),
                         (["demo-run-fakebench-all-nop", "demo-run-fakebench-more-nop", "demo-run-fakejudged-nop", "demo-run-fakejudged-boxed"], []))
        self.assertIn("Null control · unsupported: Boxed", {r[1]: r[2] for r in out["review"]}["Fake bench"])

    def test_an_agent_of_one_backend_alone_gets_it_and_review_says_so(self):
        self.suite(TASKS[:3])
        out = self.compile(others=["boxed", "fake"])
        self.assertEqual(out["errors"], [])
        self.assertEqual([(r["who"], r["backend"], "--backend container" in r["out"]["shards"][0]["command"]) for r in out["runs"][:2]],
                         [("boxed", "container", True), ("fake", "container", True)])       # one backend for a member's agents
        self.assertTrue(next(r[2] for r in out["review"] if r[1] == "Fake bench").endswith("Boxed, Fake agent · container backend"))
        self.assertTrue(out["docker"])
        with mock.patch.object(definitions, "boots_vms", lambda b: True):      # Boat would plan such a member by its dataset's count
            said = [e["message"] for e in self.compile(others=["fake"], backend="boat")["errors"]]
        self.assertIn("Fake bench on Boat runs each task whole in a VM, which takes no selection of tasks yet: untick it, or choose another backend.", said)
        ordinary = recipe.compile(self.recipe(benchmark="fakebench", datasets=["all"], others=["boxed"]), self.defs)     # and outside a suite
        self.assertIn("Boxed runs on the container backend alone: choose it.", [e["message"] for e in ordinary["errors"]])

    def test_one_ceiling_is_shared_by_task_count_paid_judges_included_and_a_price_is_asked_for_once(self):
        self.suite(self.MEMBERS)
        asked = []
        out = self.compile(others=["nop", "fake"], max_usd=4, unpriced=lambda models: asked.append(models) or ["gpt-5-mini"])
        self.assertEqual([e["message"] for e in out["errors"]],
                         ["A spending cap needs a price for gpt-5-mini: update the price list in Settings, or set a price there."])
        self.assertGreater(len(asked), 1)
        out = self.compile(others=["nop", "fake"], max_usd=4)
        self.assertEqual(out["errors"], [])
        # 2 + 1 + 1 tasks of the agent and 1 of the judged member's check: five paying tasks
        self.assertEqual([r["max_usd"] for r in out["runs"]], [None, 1.6, None, 0.8, 0.8, 0.8])
        self.assertIn("--max-usd 1.6 ", out["runs"][1]["out"]["shards"][0]["command"])
        self.assertEqual(out["runs"][1]["recipe"]["suite"]["bound"]["max_usd"], 1.6)
        # the rest of a launch: what is left of its ceiling, between the runs asked for alone
        rest = self.compile(others=["nop", "fake"], max_usd=1.5, only=[["fakebench.more", "fake"], ["fakejudged.all", "fake"]])
        self.assertEqual(([r["name"] for r in rest["runs"]], [r["max_usd"] for r in rest["runs"]]),
                         (["demo-run-fakebench-more-fake", "demo-run-fakejudged-fake"], [0.75, 0.75]))
        self.assertNotIn("--max-usd", out["runs"][0]["out"]["shards"][0]["command"])
        rows = {r[1]: r[2] for r in out["review"]}
        self.assertEqual(rows["Spending cap"], "$4.00 in all, shared by task count")
        self.assertTrue(rows["Fake bench"].endswith("cap $2.40") and rows["Fake judged"].endswith("cap $1.60"), rows)

    def test_no_ceiling_at_zero_and_one_too_small_to_share_is_refused(self):
        self.suite(self.MEMBERS)
        out = self.compile(max_usd=0)
        self.assertEqual((out["errors"], [r["max_usd"] for r in out["runs"]]), ([], [None] * 3))
        self.assertNotIn("Spending cap", [r[1] for r in out["review"]])
        said = [e["message"] for e in self.compile(max_usd=0.000003)["errors"]]
        self.assertEqual(said, ["The spending cap is too small to share: demo-run-fakebench-more-fake would get nothing of it.",
                                "The spending cap is too small to share: demo-run-fakejudged-fake would get nothing of it."])

    def test_a_host_a_setup_and_an_unknown_member_are_refused(self):
        self.suite()
        for kw, step, said in (({"where": "me@bench"}, "where", "A suite runs on this machine."),
                               ({"others": ["original"]}, "agent", "Choose an agent for Demo: a member that takes none runs its own procedure."),
                               ({"datasets": ["nope.all"]}, "dataset", "Choose members of Demo (nope.all is not one).")):
            with self.subTest(kw=kw):
                self.assertIn({"step": recipe.STEP[step], "message": said}, self.compile(**kw)["errors"])

    def test_the_builder_reads_a_suite_as_a_benchmark_whose_datasets_are_its_members(self):
        page = recipe.suite_page(self.suite(), self.defs["benchmark"])
        self.assertEqual([(d["id"], d["label"], d["units"]) for d in page["datasets"]],
                         [("fakebench.all", "Fake bench · all", 2), ("fakebench.more", "Fake bench · more", 1), ("fakememo.all", "Fake memory bench", 1)])
        self.assertEqual(set(recipe._bench_page(self.defs["benchmark"][0])) - set(page), set())      # every field the builder reads


class TheCommand(Scratch):
    def said(self, command, **kw):
        out = io.StringIO()
        with mock.patch.object(cli, "_all", lambda: (self.defs, [])), redirect_stdout(out):
            code = command(argparse.Namespace(**{"benchmark": "demo", "dataset": None, "backend": None, **kw}))
        return code, out.getvalue().splitlines()

    def test_run_is_refused_with_the_way_to_the_builder_and_nothing_is_written(self):
        self.suite()
        code, said = self.said(cli.cmd_run, other="fake", model="gpt-5-mini")
        self.assertEqual((code, said), (2, ["refused: demo is a suite: run it from the builder (New run), which starts its runs one after the "
                                            "other; nullius standard fit demo says which agents run it"]))
        self.assertFalse((self.tmp / "catalogue" / "sets").exists())

    def test_the_command_as_typed_names_the_builder_and_a_benchmark_still_asks_for_its_participant(self):
        self.suite()
        out = io.StringIO()
        with redirect_stdout(out), mock.patch("sys.stderr", out), mock.patch.object(cli.settings, "load"):
            self.assertEqual(cli.main(["run", "demo"]), 2)
            self.assertIn("refused: demo is a suite: run it from the builder (New run)", out.getvalue())
            with self.assertRaises(SystemExit) as stopped:
                cli.main(["run", "fakebench"])
        self.assertEqual(stopped.exception.code, 2)
        self.assertIn("the following arguments are required: other", out.getvalue())

    def test_fit_says_who_runs_every_member_and_which_members_fail_the_others(self):
        self.suite(TASKS[:3])
        code, said = self.said(cli.cmd_fit)
        self.assertEqual((code, said[0], said[1], said[-1]),
                         (0, "  ✓ fake: every member", "  ✗ lesser: 0 of 1 benchmarks", "  ✓ boxed: every member, on the container backend"))
        self.assertTrue(said[2].startswith("      Fake bench: needs agent.task/v1"), said)
        self.suite(TASKS[:3] + [{"benchmark": "fakejudged", "version": PIN, "dataset": "all", "task": "good"}], settings={"fakebench": {"backend": "local"}})
        self.assertEqual(self.said(cli.cmd_fit)[1][-2:], ["  ✓ boxed: 1 of 2 benchmarks, on the container backend",
                                                          "      unsupported: Fake bench: Boxed runs on the container backend alone, and the suite runs this member on local"])
        self.suite()                                                         # with a member that takes a Module: refused, as Review refuses it
        self.assertEqual(self.said(cli.cmd_fit), (2, ["refused: Fake bench takes an agent and Fake memory bench takes a Module: untick one kind, they run in launches of their own"]))
        self.assertEqual(self.said(cli.cmd_fit, dataset=["fakebench.all"])[1][0], "  ✓ fake: every member")      # as the page, by the members taken
        self.assertEqual(self.said(cli.cmd_fit, dataset=["nope"]), (2, ["refused: nope is no member of demo: fakebench.all, fakebench.more, fakememo.all"]))


class TheMark(Scratch):
    """``run --suite``: the mark a suite's launch writes is true of the run, or the run is refused."""

    def setUp(self):
        super().setUp()
        self.bench = self.defs["benchmark"][0]
        self.s = self.suite(TASKS[:3])
        self.set_hash = sets.latest(suites.freeze(self.s, self.defs["benchmark"])["fakebench"])["hash"]
        self.mark = suites.mark(self.s, "d" * 64, suites.pin(self.bench))
        for p in (mock.patch.object(cli, "_bench", lambda key: self.bench), mock.patch.object(cli, "_exit_on_term"), mock.patch.object(cli.settings, "load")):
            p.start(); self.addCleanup(p.stop)
        self.jobs = self.tmp / "runs" / "demo-run-fakebench-all-nop" / "jobs"
        self.jobs.mkdir(parents=True)
        self.launched()

    BOUND = {"benchmark": "fakebench", "other": "nop", "model": "", "dataset": "all", "limit": None, "backend": "local", "max_usd": None}

    def launched(self, **plan):
        (self.jobs.parent / "plan.json").write_text(json.dumps(dict({"queue": "one-launch", "recipe": {"suite": self.said()}}, **plan)))

    def said(self, **more):
        return dict({"mark": self.mark, "bound": self.BOUND, "set_hash": self.set_hash}, **more)

    def go(self, *more, mark=None, hashed=True):
        out = io.StringIO()
        words = ["run", "fakebench", "nop", "--dataset", "all", "--set", "demo-2026-12", *(["--set-hash", self.set_hash] if hashed else []),
                 "--suite", mark or self.mark, "--name", "one", "--jobs", str(self.jobs), "--from-run", *more]
        with redirect_stdout(out), mock.patch("sys.stderr", out):
            code = cli.main(words)
        return code, out.getvalue()

    def test_a_run_of_a_suite_s_launch_records_the_suite_its_hash_and_its_member(self):
        code, said = self.go()
        self.assertEqual(code, 0, said)
        with open(self.jobs / "one" / "config.json") as fh:
            got = json.load(fh)["standard"]["suite"]
        self.assertEqual((got["key"], got["version"], got["hash"], got["digest"], got["members"]), ("demo", "2026-12", self.s["hash"], "d" * 64, ["fakebench.all"]))
        self.assertNotIn("unsupported", got)
        # the members unsupported for its agent, as its launch recorded them: the board reads them from the job
        self.launched(recipe={"suite": self.said(unsupported=[{"member": "fakebench.more", "label": "Fake bench more", "tasks": 1, "why": "no"}])})
        self.assertEqual(self.go("--name", "two")[0], 0)
        with open(self.jobs / "two" / "config.json") as fh:
            self.assertEqual(json.load(fh)["standard"]["suite"]["unsupported"], [{"member": "fakebench.more", "why": "no"}])

    def test_a_mark_no_launch_wrote_or_not_true_of_the_run_is_refused_before_anything_runs(self):
        cases = []
        self.launched(queue="")
        cases.append((self.go(), "only a suite's own launch marks a run"))
        self.launched(recipe={"suite": {"mark": self.mark.replace("d" * 64, "e" * 64)}})
        cases.append((self.go(), "only a suite's own launch marks a run"))
        self.launched()
        cases.append((self.go(hashed=False), "a suite's run takes its suite's list, --set demo-2026-12 --set-hash"))
        cases.append((self.go(mark="demo@2026-12:" + "d" * 64), "KEY@VERSION:DIGEST:HASH:PIN"))
        other = suites.mark(dict(self.s, hash="f" * 64), "d" * 64, suites.pin(self.bench))
        self.launched(recipe={"suite": {"mark": other}})
        cases.append((self.go(mark=other), "the suite changed since Review"))
        self.launched()
        # the plan, the mark and the list's hash kept, the command changed: another member, model, limit, cap
        for words in (["--dataset", "more"], ["--model", "gpt-5"], ["--limit", "1"], ["--max-usd", "5"]):
            cases.append((self.go(*words), "the run is not the one reviewed"))
        self.launched(recipe={"suite": self.said(set_hash="0" * 64)})          # the list changed and its new hash given: not the one reviewed
        cases.append((self.go(), "the run is not the one reviewed"))
        self.launched(recipe={"suite": {"mark": self.mark}})                   # a plan from before runs were bound
        cases.append((self.go(), "the run is not the one reviewed"))
        self.launched()
        self.bench = dict(self.bench, limits={"turn_seconds": 7})             # the default moved while the run waited
        cases.append((self.go(), "Fake bench or nop is no longer what was reviewed"))
        self.bench = self.defs["benchmark"][0]
        for record in (["fakebench.more"], [{"member": "nope", "why": "no"}], {"member": "fakebench.more"}):      # a record that is none: refused, never a crash
            self.launched(recipe={"suite": self.said(unsupported=record)})
            cases.append((self.go(), "its launch's record of the members unsupported for its agent is not one"))
        self.launched(recipe={"suite": self.said(bound=dict(self.BOUND, backend="boat"))})
        with mock.patch.object(definitions, "boots_vms", lambda b: True):      # the path that plans by the dataset's count
            cases.append((self.go("--backend", "boat"), "on Boat runs each task whole in a VM, which takes no selection of tasks yet"))
        for (code, said), why in cases:
            self.assertEqual(code, 2, said)
            self.assertIn("refused: --suite: ", said)
            self.assertIn(why, said)
        self.assertFalse((self.jobs / "one").exists())


if __name__ == "__main__":
    unittest.main()
