"""Suspects: tasks unsolved on the run and on the baseline, and the warning `fails_on_baseline` of a group."""
from __future__ import annotations

from typing import List, Optional

from jobs import NO_LIMITS, LoopCase, Trial, adapter, load, set_flag, trial, write_job
from test_flags import failing


class Suspects(LoopCase):
    def classified(self, with_baseline: bool, flag: Optional[bool]) -> dict:
        """Tasks a, b and c fail on the run with one signature; on the baseline only a fails. With *flag*, a has an
        accepted (True) or pending (False) flag."""
        run_trials: List[Trial] = [failing(f"{t}__r", f"bench/{t}") for t in "abc"] + [trial("p__r", "bench/p", 1.0)]
        base_trials = [failing("a__b", "bench/a"), trial("b__b", "bench/b", 1.0), trial("c__b", "bench/c", 1.0),
                       trial("p__b", "bench/p", 1.0)]
        run_dir = write_job(self.jobs, "run", "alpha", "harbor", run_trials)
        base_dir = write_job(self.jobs, "base", "alpha", "harbor", base_trials)
        if flag is not None:
            set_flag(run_dir, "a", "flawed", flag, None)
        self.set_adapter(adapter("alpha", NO_LIMITS, {}))
        self.read_ok(run_dir, base_dir if with_baseline else None)
        self.classify_ok()
        return load(self.round_file("groups.json"))

    def test_one_task_of_three_that_fails_on_the_baseline_is_a_suspect(self) -> None:
        groups = self.classified(True, None)
        self.assertEqual(groups["suspects"], [{"task": "bench/a", "pending_flag": False}])
        warning = next(w for w in groups["groups"][0]["warnings"] if w["kind"] == "fails_on_baseline")
        self.assertEqual((warning["tasks"], warning["suspects"]), (1, ["bench/a"]))
        self.assertIn("/find-flawed-tasks", warning["text"])
        self.assertIn("stays in this search", warning["text"])

    def test_a_suspect_shows_its_pending_flag(self) -> None:
        groups = self.classified(True, False)
        self.assertEqual(groups["suspects"], [{"task": "bench/a", "pending_flag": True}])

    def test_a_left_out_task_is_no_suspect(self) -> None:
        groups = self.classified(True, True)
        self.assertEqual(groups["suspects"], [])
        self.assertEqual([w["kind"] for w in groups["groups"][0]["warnings"]], [])

    def test_without_a_baseline_there_is_no_suspect(self) -> None:
        groups = self.classified(False, None)
        self.assertEqual(groups["suspects"], [])
        self.assertNotIn("fails_on_baseline", [w["kind"] for w in groups["groups"][0]["warnings"]])
