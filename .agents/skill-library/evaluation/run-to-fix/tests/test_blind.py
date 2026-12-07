"""Eval info hidden or allowed: what a round reads of the benchmark's check, and what reaches its files and output."""
from __future__ import annotations

import os
import sys
from typing import List

from jobs import NO_LIMITS, SKILL, LoopCase, Result, Trial, adapter, load, run, trial, write_job, write_json

sys.path.insert(0, os.path.join(SKILL, "scripts"))
import rounds  # noqa: E402  (the skill's own scripts)

MARKER = "quokkacanarymarker"
#: the files run-analysis writes into a round; they hold exception messages and rewards in either mode
RUN_ANALYSIS_FILES = ("health.txt", "metrics.json", "compare-metrics.json", "report.html")


def marked(name: str, task: str, reward: float) -> Trial:
    """A trial whose ctrf.json, test-stdout.txt and score.json name a failing test with the marker."""
    t = trial(name, task, reward)
    t.files = {
        "verifier/ctrf.json": '{"results": {"tests": [{"name": "test_' + MARKER + '", "status": "failed"}]}}',
        "verifier/test-stdout.txt": f"FAILED test_{MARKER}\n",
        "verifier/score.json": '{"reward": %s, "reason": "expected %s"}' % (reward, MARKER),
    }
    return t


def canary_trials() -> List[Trial]:
    """Four passes, one failure, one partial reward of 0.5, one VerifierError whose message holds the marker."""
    out = [marked(f"p{i}__c", f"bench/p{i}", 1.0) for i in range(4)]
    out += [marked("f__c", "bench/f", 0.0), marked("h__c", "bench/h", 0.5)]
    err = marked("e__c", "bench/e", 0.0)
    err.reward = None
    err.exception = ("VerifierError", f"the check failed:\n{MARKER} in the last line")
    return out + [err]


class Canary(LoopCase):
    def loop_round(self, runner: str, eval_info: str) -> List[Result]:
        run_dir = write_job(self.jobs, "run", "alpha", runner, canary_trials())
        self.set_adapter(adapter("alpha", NO_LIMITS, {}))
        out = [self.read_in(run_dir, None, eval_info), run(["classify", "--loop", self.loop]),
               run(["compare", "--loop", self.loop, "--new", run_dir, "--against", "run"])]
        for r in out:
            self.assertEqual(r.code, 0, r.out + r.err)
        return out

    def leaks(self) -> List[str]:
        found = []
        for root, _, files in os.walk(self.loop):
            for name in files:
                if name in RUN_ANALYSIS_FILES:
                    continue
                with open(os.path.join(root, name), encoding="utf-8", errors="replace") as fh:
                    if MARKER in fh.read():
                        found.append(os.path.relpath(os.path.join(root, name), self.loop))
        return found

    def check_hidden(self, runner: str) -> None:
        for r in self.loop_round(runner, "hidden"):
            self.assertNotIn(MARKER, r.out)
            self.assertNotIn(MARKER, r.err)
        self.assertEqual(self.leaks(), [])
        self.assertNotIn("reward", self.rows()[0])
        self.assertEqual(self.by_trial()["f__c"]["signature"], "verifier_failed")
        self.assertEqual(self.by_trial()["e__c"]["signature"], "exception: VerifierError")
        groups = load(self.round_file("groups.json"))
        self.assertEqual(groups["eval_info"], "hidden")
        self.assertEqual({g["example"] for g in groups["groups"]}, {"", "VerifierError"})
        self.assertEqual(load(self.round_file("result.json"))["eval_info"], "hidden")

    def check_allowed(self, runner: str) -> None:
        self.loop_round(runner, "allowed")
        with open(self.round_file("groups.json"), encoding="utf-8") as fh:
            self.assertIn(MARKER, fh.read())
        self.assertEqual(self.by_trial()["h__c"]["reward"], "0.5")
        self.assertEqual(load(self.round_file("groups.json"))["eval_info"], "allowed")
        self.assertEqual(load(self.round_file("result.json"))["eval_info"], "allowed")

    def test_hidden_harbor(self) -> None:
        self.check_hidden("harbor")

    def test_hidden_standard(self) -> None:
        self.check_hidden("standard")

    def test_allowed_harbor(self) -> None:
        self.check_allowed("harbor")

    def test_allowed_standard(self) -> None:
        self.check_allowed("standard")


VERIFIER_FILE = {"file": "verifier/ctrf.json", "regex": "failed"}
LINK_INTO_VERIFIER = {"file": "agent/link.json", "regex": "failed"}
VERIFIER_RESULT_PATH = {"file": "result.json", "json_path": "verifier_result.rewards.reward", "value": 0.0}
REGEX_ON_RESULT = {"file": "result.json", "regex": "reward"}
REGEX_THROUGH_LINK_TO_RESULT = {"file": "agent/r.json", "regex": "reward"}


class FoundClassesOfTheCheck(LoopCase):
    """A found class that reads the benchmark's check is refused with eval info hidden, before anything is written."""

    def found_round(self, rule: dict, eval_info: str) -> List[Result]:
        trials = canary_trials()
        for t in trials:
            t.files["agent/notes.txt"] = "plain notes\n"
        run_dir = write_job(self.jobs, "run", "alpha", "harbor", trials)
        for t in trials:
            os.symlink(os.path.join("..", "verifier", "ctrf.json"), os.path.join(run_dir, t.name, "agent", "link.json"))
            os.symlink(os.path.join("..", "result.json"), os.path.join(run_dir, t.name, "agent", "r.json"))
        self.set_adapter(adapter("alpha", NO_LIMITS, {}))
        r = self.read_in(run_dir, None, eval_info)
        self.assertEqual(r.code, 0, r.out + r.err)
        write_json(os.path.join(self.loop, "found-classes.json"),
                   {"schema": "run-to-fix.found-classes/v1", "rules": [dict(rule, id="of_check", meaning="m")]})
        return [run(["classify", "--loop", self.loop]),
                run(["compare", "--loop", self.loop, "--new", run_dir, "--against", "run"])]

    def refused(self, rule: dict) -> None:
        for r in self.found_round(rule, "hidden"):
            self.assertNotEqual(r.code, 0, r.out)
            self.assertIn("of_check", r.err)
            self.assertIn("--eval-info allowed", r.err)
        for name in ("trials.csv", "groups.json", "agent-classes.json", "compare-metrics.json", "result.json"):
            self.assertFalse(os.path.exists(self.round_file(name)), name)

    def accepted(self, rule: dict) -> None:
        for r in self.found_round(rule, "allowed"):
            self.assertEqual(r.code, 0, r.out + r.err)

    def test_a_verifier_file_is_refused_when_hidden(self) -> None:
        self.refused(VERIFIER_FILE)

    def test_a_verifier_file_is_read_when_allowed(self) -> None:
        self.accepted(VERIFIER_FILE)

    def test_a_link_into_verifier_is_refused_when_hidden(self) -> None:
        self.refused(LINK_INTO_VERIFIER)

    def test_a_link_into_verifier_is_read_when_allowed(self) -> None:
        self.accepted(LINK_INTO_VERIFIER)

    def test_a_verifier_result_path_is_refused_when_hidden(self) -> None:
        self.refused(VERIFIER_RESULT_PATH)

    def test_a_verifier_result_path_is_read_when_allowed(self) -> None:
        self.accepted(VERIFIER_RESULT_PATH)

    def test_a_regex_on_result_json_is_refused_when_hidden(self) -> None:
        self.refused(REGEX_ON_RESULT)

    def test_a_regex_on_result_json_is_read_when_allowed(self) -> None:
        self.accepted(REGEX_ON_RESULT)

    def test_a_regex_through_a_link_to_result_json_is_refused_when_hidden(self) -> None:
        self.refused(REGEX_THROUGH_LINK_TO_RESULT)

    def test_a_regex_through_a_link_to_result_json_is_read_when_allowed(self) -> None:
        self.accepted(REGEX_THROUGH_LINK_TO_RESULT)

    def test_a_rule_on_agent_files_runs_when_hidden(self) -> None:
        for r in self.found_round({"file": "agent/notes.txt", "regex": "plain"}, "hidden"):
            self.assertEqual(r.code, 0, r.out + r.err)


class Recorded(LoopCase):
    def test_read_records_the_default(self) -> None:
        run_dir = write_job(self.jobs, "run", "alpha", "harbor", canary_trials())
        self.set_adapter(adapter("alpha", NO_LIMITS, {}))
        r = run(["read", "--loop", self.loop, "--run", run_dir, "--budget-usd", "10", "--pass-threshold", "1"])
        self.assertEqual(r.code, 0, r.out + r.err)
        self.assertEqual(load(self.round_file("input.json"))["eval_info"], rounds.EVAL_INFO_DEFAULT)
        self.assertIn(f"eval info: {rounds.EVAL_INFO_DEFAULT}", r.out)

    def test_a_round_with_no_eval_info_is_refused(self) -> None:
        run_dir = write_job(self.jobs, "run", "alpha", "harbor", canary_trials())
        self.set_adapter(adapter("alpha", NO_LIMITS, {}))
        r = self.read_in(run_dir, None, "hidden")
        self.assertEqual(r.code, 0, r.out + r.err)
        record = load(self.round_file("input.json"))
        del record["eval_info"]
        write_json(self.round_file("input.json"), record)
        r = run(["classify", "--loop", self.loop])
        self.assertNotEqual(r.code, 0)
        self.assertIn("eval_info", r.err)
        self.assertIn("start a new loop folder", r.err)
        self.assertFalse(os.path.exists(self.round_file("trials.csv")))
