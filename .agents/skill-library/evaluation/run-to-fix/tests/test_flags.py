"""Task flags and trial labels of the run's failure analysis: what the loop leaves out of its search."""
from __future__ import annotations

import os
from typing import Dict, List, Optional

from jobs import (NO_LIMITS, LoopCase, Trial, adapter, load, run, set_flag, set_label, trial, write, write_job,
                  write_json)
from agentrepo import REPLAY, RepoCase
from test_decide import Flow

LEFT_OUT = "left-out.json"


def failing(name: str, task: str) -> Trial:
    t = trial(name, task, 0.0)
    t.files = {"verifier/ctrf.json": '{"results": {"tests": [{"name": "test_x", "status": "failed"}]}}'}
    return t


def four_failing(root: str, runner: str) -> str:
    """Tasks a, b, c and d fail with one signature; p0 to p3 pass."""
    trials = [failing(f"{t}__r", f"bench/{t}") for t in "abcd"]
    trials += [trial(f"p{i}__r", f"bench/p{i}", 1.0) for i in range(4)]
    return write_job(root, "run", "alpha", runner, trials)


class FlagsAndLabels(LoopCase):
    def classified(self, run_dir: str) -> str:
        self.set_adapter(adapter("alpha", NO_LIMITS, {}))
        r = self.read(run_dir, None)
        self.assertEqual(r.code, 0, r.out + r.err)
        self.classify_ok()
        return r.out

    def grouped(self) -> List[str]:
        return sorted(n for g in load(self.round_file("groups.json"))["groups"] for n in g["trial_names"])

    def test_an_accepted_flag_leaves_its_task_out(self) -> None:
        run_dir = four_failing(self.jobs, "harbor")
        set_flag(run_dir, "a", "flawed", True, None)
        out = self.classified(run_dir)
        self.assertIn("left out: 1 task with an accepted flag", out)
        self.assertEqual(self.grouped(), ["b__r", "c__r", "d__r"])
        rows = self.by_trial()
        self.assertEqual(len(rows), 8)
        self.assertEqual(rows["a__r"]["left_out"], "flag:flawed")
        self.assertEqual(rows["a__r"]["class"], "verifier_failed")
        self.assertEqual(rows["b__r"]["left_out"], "")
        groups = load(self.round_file("groups.json"))
        self.assertEqual(groups["left_out"], {"flag:flawed": {"tasks": 1, "trials": 1}})
        self.assertEqual(groups["trials"], 8)
        self.assertEqual(groups["failures"], 3)
        record = load(self.round_file(LEFT_OUT))
        self.assertEqual(record["tasks"], {"bench/a": {"name": "a", "reason": "flag:flawed"}})
        self.assertEqual(record["failure_analysis"], os.path.join(run_dir, "failure-analysis.json"))

    def test_a_pending_flag_leaves_nothing_out(self) -> None:
        run_dir = four_failing(self.jobs, "harbor")
        set_flag(run_dir, "a", "ambiguous", False, None)
        set_flag(run_dir, "p0", "flawed", False, None)
        out = self.classified(run_dir)
        self.assertIn("tasks of the run with a pending flag: 2", out)
        self.assertEqual(self.grouped(), ["a__r", "b__r", "c__r", "d__r"])
        self.assertEqual(self.by_trial()["a__r"]["left_out"], "")
        self.assertEqual(load(self.round_file("groups.json"))["left_out"], {})
        self.assertEqual(load(self.round_file(LEFT_OUT))["pending"], ["bench/a", "bench/p0"])

    def test_environment_and_evaluator_labels_leave_the_trial_out(self) -> None:
        run_dir = four_failing(self.jobs, "harbor")
        for name, label in (("a__r", "environment"), ("b__r", "evaluator"), ("c__r", "agent"), ("d__r", "model")):
            set_label(run_dir, name, label)
        self.classified(run_dir)
        self.assertEqual(self.grouped(), ["c__r", "d__r"])
        rows = self.by_trial()
        self.assertEqual([rows[n]["left_out"] for n in ("a__r", "b__r", "c__r", "d__r")],
                         ["label:environment", "label:evaluator", "", ""])
        self.assertEqual(load(self.round_file("groups.json"))["left_out"],
                         {"label:environment": {"tasks": 1, "trials": 1},
                          "label:evaluator": {"tasks": 1, "trials": 1}})

    def test_agent_classes_count_no_left_out_trial(self) -> None:
        run_dir = four_failing(self.jobs, "harbor")
        set_flag(run_dir, "a", "flawed", True, None)
        set_label(run_dir, "b__r", "environment")
        named = os.path.join(self.tmp, "classes.json")
        write_json(named, {"trials": {"a__r": {"classes": ["loops"], "flags": ["slow"]},
                                      "b__r": {"classes": ["loops"], "flags": ["slow"]},
                                      "c__r": {"classes": ["loops"], "flags": ["slow"]}}})
        classes = f"test -d {{job_dir}} && cp {named} {{out_json}}"
        self.set_adapter(adapter("alpha", NO_LIMITS, {"classes": classes}))
        self.read_ok(run_dir, None)
        self.classify_ok()
        agent = load(self.round_file("groups.json"))["agent_classes"]
        self.assertEqual((agent["classes"], agent["flags"]), ({"loops": 1}, {"slow": 1}))
        rows = self.by_trial()
        self.assertEqual([rows[n]["agent_class:loops"] for n in ("a__r", "b__r", "c__r", "d__r")], ["1", "1", "1", "0"])

    def test_a_flag_on_another_version_of_the_task_leaves_nothing_out(self) -> None:
        trials = [failing("a__r", "bench/a"), failing("b__r", "bench/b"), trial("p__r", "bench/p", 1.0)]
        trials[0].checksum, trials[1].checksum, trials[2].checksum = "a-v2", "b-v1", "p-v1"
        run_dir = write_job(self.jobs, "run", "alpha", "harbor", trials)
        set_flag(run_dir, "a", "flawed", True, "a-v1")
        set_flag(run_dir, "b", "flawed", True, "b-v1")
        self.classified(run_dir)
        self.assertEqual(self.grouped(), ["a__r"])
        rows = self.by_trial()
        self.assertEqual((rows["a__r"]["left_out"], rows["b__r"]["left_out"]), ("", "flag:flawed"))

    def test_a_job_of_the_standard_leaves_a_flagged_unit_out(self) -> None:
        run_dir = four_failing(self.jobs, "standard")
        set_flag(run_dir, "a", "flawed", True, None)
        set_label(run_dir, "b__r", "environment")
        self.classified(run_dir)
        self.assertEqual(self.grouped(), ["c__r", "d__r"])
        rows = self.by_trial()
        self.assertEqual((rows["a__r"]["left_out"], rows["b__r"]["left_out"]), ("flag:flawed", "label:environment"))
        self.assertEqual(load(self.round_file(LEFT_OUT))["tasks"], {"bench/a": {"name": "a", "reason": "flag:flawed"}})

    def test_without_a_failure_analysis_nothing_is_left_out(self) -> None:
        run_dir = four_failing(self.jobs, "harbor")
        self.classified(run_dir)
        record = load(self.round_file(LEFT_OUT))
        self.assertEqual((record["failure_analysis"], record["tasks"], record["trials"], record["pending"]),
                         (None, {}, {}, []))
        self.assertEqual(len(self.grouped()), 4)

    def test_a_failure_analysis_the_loader_refuses_stops_read(self) -> None:
        run_dir = four_failing(self.jobs, "harbor")
        write_json(os.path.join(run_dir, "failure-analysis.json"), {"schema": "something/else"})
        self.set_adapter(adapter("alpha", NO_LIMITS, {}))
        r = self.read(run_dir, None)
        self.assertNotEqual(r.code, 0)
        self.assertIn(os.path.join(run_dir, "failure-analysis.json"), r.err)
        self.assertIn("is not a nullius.failure-analysis/v1 file", r.err)
        self.assertFalse(os.path.exists(self.round_file("input.json")))

    def test_a_round_read_before_left_out_was_recorded_is_refused(self) -> None:
        run_dir = four_failing(self.jobs, "harbor")
        new_dir = write_job(self.jobs, "new", "alpha", "harbor", [trial("a__n", "bench/a", 1.0)])
        self.set_adapter(adapter("alpha", NO_LIMITS, {}))
        self.read_ok(run_dir, None)
        # input.json is as an earlier version of the skill wrote it; that version wrote no left-out.json
        os.remove(self.round_file(LEFT_OUT))
        for args in (["classify", "--loop", self.loop],
                     ["compare", "--loop", self.loop, "--new", new_dir, "--against", "run"]):
            r = run(args)
            self.assertNotEqual(r.code, 0)
            self.assertIn(self.loop, r.err)
            self.assertIn("start a new loop folder", r.err)
        self.assertFalse(os.path.exists(self.round_file("trials.csv")))
        self.assertFalse(os.path.exists(self.round_file("result.json")))


class FoundClassCause(Flow):
    def test_a_found_class_counts_no_left_out_trial(self) -> None:
        set_flag(self.run_dir, "f2", "flawed", True, None)
        write_json(os.path.join(self.loop, "found-classes.json"), {
            "schema": "run-to-fix.found-classes/v1",
            "rules": [{"id": "state_test", "meaning": "The state test failed.", "file": "verifier/ctrf.json",
                       "regex": "test_state"}]})
        self.start(self.commands(), ["run_tasks"])
        self.assertEqual(load(self.round_file("groups.json"))["found_classes"]["state_test"]["trials"], 1)
        write(self.round_file(os.path.join("causes", "found.md")), "# The state test fails\n\nRule: state_test\n")
        self.candidate_of("found", "good", self.repo.good, self.repo.test_ref, "outcome")
        cand = load(self.round_file(os.path.join("candidates", "good", "candidate.json")))
        self.assertEqual((cand["prediction"]["trials"], cand["prediction"]["tasks"]), (["f1__r"], ["bench/f1"]))


class SelectAndDecide(Flow):
    def start(self, commands: Dict[str, Optional[str]], paid: List[str]) -> None:
        """The cause names the group of the state test, whose number moves when a flag leaves f2 out."""
        super().start(commands, paid)
        group = next(g["id"] for g in load(self.round_file("groups.json"))["groups"]
                     if g["signature"] == "verifier_failed: test_state")
        write(self.round_file(os.path.join("causes", "state.md")),
              f"# The agent reports done in the wrong state\n\nRule: {group}\n")

    def test_no_flagged_task_is_a_target_guard_canary_or_in_the_full_pass(self) -> None:
        # f2 is a target, p1 the guard the replay marks, p2 a canary the seed draws
        for task in ("f2", "p1", "p2"):
            set_flag(self.run_dir, task, "flawed", True, None)
        self.kept()
        r = self.select([])
        self.assertEqual(r.code, 0, r.out + r.err)
        self.assertIn("targets (1 tasks of the kept causes): bench/f1\n", r.out)
        self.assertIn("guards: none", r.out)
        self.assertIn("canaries (1 passing tasks, seed 20261117): bench/p3\n", r.out)
        r = self.select(["--size", "canaries", "--budget-usd", "1", "--text", "all three"])
        self.assertEqual(r.code, 0, r.out + r.err)
        trials = [trial(f"{task}-{k}__t", f"bench/{task}", 1.0) for task in ("f1", "p3") for k in range(3)]
        trial_dir = write_job(self.jobs, "trial", "alpha", "harbor", trials)
        r = run(["decide", "--loop", self.loop, "--stop", "2", "--trial-job", trial_dir, "--code-ref", self.code_ref()])
        self.assertEqual(r.code, 0, r.out + r.err)
        with open(self.round_file("full-tasks.txt"), encoding="utf-8") as fh:
            self.assertEqual(fh.read().split(), ["bench/f1", "bench/f3", "bench/p3"])
        targets = load(self.round_file("trial.json"))["targets"]
        self.assertEqual((targets["before"], targets["after"]), ({"trials": 1, "passed": 0}, {"trials": 3, "passed": 3}))

    def test_a_pending_flag_keeps_its_task_a_target_guard_canary_and_in_the_full_pass(self) -> None:
        for task in ("f2", "p1", "p2"):
            set_flag(self.run_dir, task, "flawed", False, None)
        self.kept()
        r = self.select([])
        self.assertEqual(r.code, 0, r.out + r.err)
        self.assertIn("targets (2 tasks of the kept causes): bench/f1, bench/f2\n", r.out)
        self.assertIn("guards: bench/p1\n", r.out)
        self.assertIn("canaries (1 passing tasks, seed 20261117): bench/p2\n", r.out)
        r = self.select(["--size", "canaries", "--budget-usd", "1", "--text", "all three"])
        self.assertEqual(r.code, 0, r.out + r.err)
        trials = [trial(f"{task}-{k}__t", f"bench/{task}", 1.0) for task in ("f1", "f2", "p1", "p2") for k in range(3)]
        trial_dir = write_job(self.jobs, "trial", "alpha", "harbor", trials)
        r = run(["decide", "--loop", self.loop, "--stop", "2", "--trial-job", trial_dir, "--code-ref", self.code_ref()])
        self.assertEqual(r.code, 0, r.out + r.err)
        with open(self.round_file("full-tasks.txt"), encoding="utf-8") as fh:
            self.assertEqual(fh.read().split(), ["bench/f1", "bench/f2", "bench/f3", "bench/p1", "bench/p2", "bench/p3"])


class Compare(LoopCase):
    def test_a_flagged_task_is_in_no_pair_on_either_run(self) -> None:
        kinds = ["both"] * 5 + ["won"] * 2 + ["neither"]
        before = [trial(f"t{i}__b", f"bench/t{i}", 1.0 if k == "both" else 0.0) for i, k in enumerate(kinds)]
        new = [trial(f"t{i}__n", f"bench/t{i}", 1.0 if k in ("both", "won") else 0.0) for i, k in enumerate(kinds)]
        before_dir = write_job(self.jobs, "before", "alpha", "harbor", before)
        new_dir = write_job(self.jobs, "new", "alpha", "harbor", new)
        set_flag(before_dir, "t5", "ambiguous", True, None)
        self.set_adapter(adapter("alpha", NO_LIMITS, {}))
        self.read_ok(before_dir, None)
        r = run(["compare", "--loop", self.loop, "--new", new_dir, "--against", "run"])
        self.assertEqual(r.code, 0, r.out + r.err)
        result = load(self.round_file("result.json"))
        self.assertEqual(result["pairs"], {"common_tasks": 7, "both": 5, "won": 1, "lost": 0, "neither": 1})
        self.assertEqual(result["left_out"], {"tasks": ["bench/t5"], "trials": {"before": 1, "new": 1}})
        self.assertEqual(result["pass_rate"]["new"]["trials"], 8)
        self.assertEqual(result["pass_rate"]["outside_left_out"],
                         {"before": {"trials": 7, "passed": 5}, "new": {"trials": 7, "passed": 6}})
        lines = r.out.splitlines()
        note = next(i for i, line in enumerate(lines) if line.startswith("pass rates count every task"))
        self.assertEqual(lines[note], "pass rates count every task, the 1 flagged task included (1 trial before, "
                                      "1 new); outside it, 5 of 7 trials passed before and 6 of 7 new")
        self.assertTrue(lines[note - 1].startswith("pass rate new: "), lines[note - 1])
        self.assertTrue(lines[note + 2].startswith("verdict: "), lines[note + 2])

    def test_with_nothing_left_out_the_pass_rates_carry_no_note(self) -> None:
        before_dir = write_job(self.jobs, "before", "alpha", "harbor", [trial("t0__b", "bench/t0", 1.0)])
        new_dir = write_job(self.jobs, "new", "alpha", "harbor", [trial("t0__n", "bench/t0", 1.0)])
        self.set_adapter(adapter("alpha", NO_LIMITS, {}))
        self.read_ok(before_dir, None)
        r = run(["compare", "--loop", self.loop, "--new", new_dir, "--against", "run"])
        self.assertEqual(r.code, 0, r.out + r.err)
        self.assertNotIn("outside_left_out", load(self.round_file("result.json"))["pass_rate"])
        self.assertNotIn("pass rates count every task", r.out)

    def test_a_task_with_a_pending_flag_stays_in_the_pairs(self) -> None:
        kinds = ["both"] * 5 + ["won"] * 2 + ["neither"]
        before = [trial(f"t{i}__b", f"bench/t{i}", 1.0 if k == "both" else 0.0) for i, k in enumerate(kinds)]
        new = [trial(f"t{i}__n", f"bench/t{i}", 1.0 if k in ("both", "won") else 0.0) for i, k in enumerate(kinds)]
        before_dir = write_job(self.jobs, "before", "alpha", "harbor", before)
        new_dir = write_job(self.jobs, "new", "alpha", "harbor", new)
        set_flag(before_dir, "t5", "ambiguous", False, None)
        self.set_adapter(adapter("alpha", NO_LIMITS, {}))
        self.read_ok(before_dir, None)
        r = run(["compare", "--loop", self.loop, "--new", new_dir, "--against", "run"])
        self.assertEqual(r.code, 0, r.out + r.err)
        result = load(self.round_file("result.json"))
        self.assertEqual(result["pairs"], {"common_tasks": 8, "both": 5, "won": 2, "lost": 0, "neither": 1})
        self.assertEqual(result["left_out"], {"tasks": [], "trials": {"before": 0, "new": 0}})



class Check(RepoCase):
    def test_the_replay_counts_no_trial_of_a_flagged_task(self) -> None:
        # f3 fails and the bad fix makes it a false success; p1 passes and the good fix marks it touched
        for task in ("f3", "p1"):
            set_flag(self.run_dir, task, "flawed", True, None)
        # the replay keeps the recorded label of f1 and of the flagged f3
        write(os.path.join(self.stubs, "replay.py"),
              REPLAY.replace('labels.get("_kept", [])', '["f1__r", "f3__r"]'))
        self.start(self.commands(), ["run_tasks"])
        self.candidate("good", self.repo.good, self.repo.test_ref, "outcome")
        self.candidate("bad", self.repo.bad, self.repo.test_ref, "outcome")
        good, bad = self.check("good")["replay"], self.check("bad")["replay"]
        self.assertEqual(good["before"], {"done_pass": 1, "done_fail": 2, "not_done_pass": 1, "not_done_fail": 0})
        self.assertEqual(good["after"], {"done_pass": 1, "done_fail": 0, "not_done_pass": 1, "not_done_fail": 2})
        self.assertEqual(good["touched"], ["f1__r", "f2__r"])
        self.assertEqual(good["changed_trials"], ["f1__r", "f2__r"])
        self.assertEqual((bad["false_success_after"], bad["false_success_new"]), (0, []))
        self.assertEqual(good["kept_recorded"], {"before": 1, "after": 1})

    def test_the_replay_counts_the_trials_of_a_task_with_a_pending_flag(self) -> None:
        for task in ("f3", "p1"):
            set_flag(self.run_dir, task, "flawed", False, None)
        self.start(self.commands(), ["run_tasks"])
        self.candidate("good", self.repo.good, self.repo.test_ref, "outcome")
        replay = self.check("good")["replay"]
        self.assertEqual(replay["before"], {"done_pass": 2, "done_fail": 2, "not_done_pass": 1, "not_done_fail": 1})
        self.assertEqual(replay["after"], {"done_pass": 2, "done_fail": 0, "not_done_pass": 1, "not_done_fail": 3})
        self.assertEqual(replay["touched"], ["f1__r", "f2__r", "p1__r"])


class OneNameSeveralUnits(LoopCase):
    def test_a_flag_reaches_a_unit_whose_name_differs_from_it(self) -> None:
        t = failing("q__r", "bench/q-1")
        t.unit = "q/1"
        run_dir = write_job(self.jobs, "run", "alpha", "standard", [t, trial("p__r", "bench/p", 1.0)])
        set_flag(run_dir, "q-1", "flawed", True, None)
        self.set_adapter(adapter("alpha", NO_LIMITS, {}))
        self.read_ok(run_dir, None)
        self.assertEqual(load(self.round_file(LEFT_OUT))["tasks"],
                         {"bench/q-1": {"name": "q/1", "reason": "flag:flawed"}})

    def test_two_units_of_one_task_name_are_refused(self) -> None:
        first, second = failing("u1__r", "bench/x-y"), failing("u2__r", "bench/x-y")
        first.unit, second.unit = "x/y", "x-y"
        run_dir = write_job(self.jobs, "run", "alpha", "standard", [first, second, trial("p__r", "bench/p", 1.0)])
        self.set_adapter(adapter("alpha", NO_LIMITS, {}))
        r = self.read(run_dir, None)
        self.assertNotEqual(r.code, 0)
        self.assertIn("bench/x-y", r.err)
        self.assertIn("x-y, x/y", r.err)
        self.assertIn("counts by task name", r.err)
        self.assertNotIn("Traceback", r.err)
        self.assertFalse(os.path.exists(self.round_file("input.json")))

    def test_two_datasets_of_a_harbor_job_with_one_task_name_are_read(self) -> None:
        run_dir = write_job(self.jobs, "run", "alpha", "harbor", [
            failing("a__r", "ds1/foo"), failing("b__r", "ds2/foo"), trial("p__r", "ds1/p", 1.0)])
        set_flag(run_dir, "foo", "flawed", True, None)
        self.set_adapter(adapter("alpha", NO_LIMITS, {}))
        self.read_ok(run_dir, None)
        self.assertEqual(sorted(load(self.round_file(LEFT_OUT))["tasks"]), ["ds1/foo", "ds2/foo"])
