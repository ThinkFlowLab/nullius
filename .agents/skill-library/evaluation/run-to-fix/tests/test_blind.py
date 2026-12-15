"""Eval info hidden or allowed: what a round reads of the benchmark's check, and what reaches its files and output."""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from typing import List, Optional

from agentrepo import RepoCase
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


def systemic_trials() -> List[Trial]:
    """Four passes and three trials whose VerifierError shares one message with the marker: a systemic failure."""
    out = [trial(f"p{i}__s", f"bench/p{i}", 1.0) for i in range(4)]
    for i in range(3):
        err = trial(f"e{i}__s", f"bench/e{i}", None)
        err.exception = ("VerifierError", f"the check failed: expected {MARKER} got nothing")
        out.append(err)
    return out


#: the verdict of a systemic failure with eval info hidden: its counts, without the message
SYSTEMIC_HIDDEN = "systemic failure: 3/7 trials share one error"


def leaks(loop: str) -> List[str]:
    """The files of the loop folder that hold the marker, run-analysis's own files left out."""
    found = []
    for root, _, files in os.walk(loop):
        for name in files:
            if name in RUN_ANALYSIS_FILES:
                continue
            with open(os.path.join(root, name), encoding="utf-8", errors="replace") as fh:
                if MARKER in fh.read():
                    found.append(os.path.relpath(os.path.join(root, name), loop))
    return found


#: the check's start in a trial's result.json, with Harbor's time zone, and a moment before and after it
CHECK_BEGAN = "2026-11-01T14:00:00+00:00"
BEFORE_CHECK = "2026-11-01T13:59:00+00:00"
AFTER_CHECK = "2026-11-01T14:00:05+00:00"


def set_times(job_dir: str, name: str, check_began: Optional[str], occurred: Optional[str]) -> None:
    """Writes into one trial's result.json when its check began and when its exception occurred."""
    path = os.path.join(job_dir, name, "result.json")
    res = load(path)
    if check_began is not None:
        res["verifier"] = {"started_at": check_began, "finished_at": "2026-11-01T14:00:10+00:00"}
    if occurred is not None:
        res["exception_info"]["occurred_at"] = occurred
    write_json(path, res)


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
        return leaks(self.loop)

    def check_hidden(self, runner: str) -> None:
        for r in self.loop_round(runner, "hidden"):
            self.assertNotIn(MARKER, r.out)
            self.assertNotIn(MARKER, r.err)
        self.assertEqual(self.leaks(), [])
        self.assertIn("reward", self.rows()[0])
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


class ExceptionsOfTheCheck(LoopCase):
    """An exception of a trial whose check had begun, unless recorded before it, keeps its type alone when hidden."""

    def one_exception(self, runner: str, failing: Trial, check_began: Optional[str], occurred: Optional[str],
                      eval_info: str) -> List[Result]:
        run_dir = write_job(self.jobs, "run", "alpha", runner,
                            [trial(f"p{i}__x", f"bench/p{i}", 1.0) for i in range(4)] + [failing])
        set_times(run_dir, failing.name, check_began, occurred)
        self.set_adapter(adapter("alpha", NO_LIMITS, {}))
        out = [self.read_in(run_dir, None, eval_info), run(["classify", "--loop", self.loop]),
               run(["compare", "--loop", self.loop, "--new", run_dir, "--against", "run"])]
        for r in out:
            self.assertEqual(r.code, 0, r.out + r.err)
        return out

    def scoring_failure(self) -> Trial:
        t = trial("e__x", "bench/e", None)
        t.exception = ("EnvironmentSetupError", f"score: EnvironmentSetupError: the scorer said {MARKER}")
        return t

    def test_a_standard_scoring_failure_is_its_type_alone_when_hidden(self) -> None:
        for r in self.one_exception("standard", self.scoring_failure(), CHECK_BEGAN, None, "hidden"):
            self.assertNotIn(MARKER, r.out + r.err)
        self.assertEqual(leaks(self.loop), [])
        self.assertEqual(self.by_trial()["e__x"]["signature"], "exception: EnvironmentSetupError")

    def test_a_standard_scoring_failure_keeps_its_message_when_allowed(self) -> None:
        self.one_exception("standard", self.scoring_failure(), CHECK_BEGAN, None, "allowed")
        with open(self.round_file("groups.json"), encoding="utf-8") as fh:
            self.assertIn(MARKER, fh.read())

    def test_a_standard_setup_failure_keeps_its_message_when_hidden(self) -> None:
        t = trial("e__x", "bench/e", None)
        t.exception = ("EnvironmentSetupError", f"the task needs {MARKER}")
        self.one_exception("standard", t, None, None, "hidden")
        self.assertIn(MARKER, self.by_trial()["e__x"]["signature"])

    def test_a_harbor_reward_file_error_after_the_check_began_is_its_type_alone_when_hidden(self) -> None:
        t = trial("e__x", "bench/e", None)
        t.exception = ("RewardFileEmptyError", f"Reward file is empty at /logs/verifier/{MARKER}/reward.txt")
        for r in self.one_exception("harbor", t, CHECK_BEGAN, AFTER_CHECK, "hidden"):
            self.assertNotIn(MARKER, r.out + r.err)
        self.assertEqual(leaks(self.loop), [])
        self.assertEqual(self.by_trial()["e__x"]["signature"], "exception: RewardFileEmptyError")

    def test_a_harbor_agent_timeout_before_the_check_keeps_its_message_when_hidden(self) -> None:
        t = trial("e__x", "bench/e", 0.0)
        t.exception = ("AgentTimeoutError", f"Agent execution timed out after {MARKER} seconds")
        self.one_exception("harbor", t, CHECK_BEGAN, BEFORE_CHECK, "hidden")
        self.assertIn(MARKER, self.by_trial()["e__x"]["signature"])


#: a time that is not ISO 8601
BAD_TIME = "2026-11-01 12:04:10 UTC"


class TimesOfTheCheck(LoopCase):
    """A time of the check that cannot be read stops read with a message, on a trial with an exception only."""

    def job(self, failing: Optional[Trial]) -> str:
        trials = [trial(f"p{i}__x", f"bench/p{i}", 1.0) for i in range(4)]
        self.set_adapter(adapter("alpha", NO_LIMITS, {}))
        return write_job(self.jobs, "run", "alpha", "standard", trials + ([failing] if failing else []))

    def passing_read(self, eval_info: str) -> None:
        run_dir = self.job(None)
        set_times(run_dir, "p0__x", BAD_TIME, None)
        for r in (self.read_in(run_dir, None, eval_info), run(["classify", "--loop", self.loop])):
            self.assertEqual(r.code, 0, r.out + r.err)

    def bad_read(self, check_began: str, occurred: Optional[str], field: str, eval_info: str) -> None:
        failing = trial("e__x", "bench/e", None)
        failing.exception = ("EnvironmentSetupError", f"score: EnvironmentSetupError: the scorer said {MARKER}")
        run_dir = self.job(failing)
        set_times(run_dir, failing.name, check_began, occurred)
        r = self.read_in(run_dir, None, eval_info)
        self.assertNotEqual(r.code, 0, r.out + r.err)
        self.assertIn(f"{os.path.join(run_dir, failing.name, 'result.json')}: {field}", r.err)
        self.assertNotIn("Traceback", r.out + r.err)

    def test_a_passing_trial_with_a_bad_check_start_is_read_hidden(self) -> None:
        self.passing_read("hidden")

    def test_a_passing_trial_with_a_bad_check_start_is_read_allowed(self) -> None:
        self.passing_read("allowed")

    def test_an_exception_with_a_bad_check_start_stops_read_hidden(self) -> None:
        self.bad_read(BAD_TIME, None, "verifier.started_at", "hidden")

    def test_an_exception_with_a_bad_check_start_stops_read_allowed(self) -> None:
        self.bad_read(BAD_TIME, None, "verifier.started_at", "allowed")

    def test_an_exception_with_a_bad_time_of_its_own_stops_read_hidden(self) -> None:
        self.bad_read(CHECK_BEGAN, BAD_TIME, "exception_info.occurred_at", "hidden")

    def test_an_exception_with_a_bad_time_of_its_own_stops_read_allowed(self) -> None:
        self.bad_read(CHECK_BEGAN, BAD_TIME, "exception_info.occurred_at", "allowed")


class SystemicFailure(LoopCase):
    """A refusal of a systemic failure keeps its counts and leaves out the shared message with eval info hidden."""

    def read_systemic(self, runner: str, eval_info: str) -> Result:
        run_dir = write_job(self.jobs, "run", "alpha", runner, systemic_trials())
        self.set_adapter(adapter("alpha", NO_LIMITS, {}))
        r = self.read_in(run_dir, None, eval_info)
        self.assertEqual(r.code, 1, r.out + r.err)
        return r

    def check_read_hidden(self, runner: str) -> None:
        r = self.read_systemic(runner, "hidden")
        self.assertNotIn(MARKER, r.out + r.err)
        self.assertIn(SYSTEMIC_HIDDEN, r.err)
        self.assertIn("health.txt", r.err)
        with open(self.round_file("input.json"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertNotIn(MARKER, text)
        self.assertIn(SYSTEMIC_HIDDEN, load(self.round_file("input.json"))["reason"])

    def test_read_hidden_harbor(self) -> None:
        self.check_read_hidden("harbor")

    def test_read_hidden_standard(self) -> None:
        self.check_read_hidden("standard")

    def test_read_allowed_keeps_the_message(self) -> None:
        r = self.read_systemic("harbor", "allowed")
        self.assertIn(MARKER, r.err)

    def test_the_named_command_shows_the_message_for_a_path_with_a_space(self) -> None:
        run_dir = write_job(self.jobs, "run with space", "alpha", "harbor", systemic_trials())
        self.set_adapter(adapter("alpha", NO_LIMITS, {}))
        r = self.read_in(run_dir, None, "hidden")
        self.assertEqual(r.code, 1, r.out + r.err)
        self.assertNotIn(MARKER, r.out + r.err)
        with open(self.round_file("input.json"), encoding="utf-8") as fh:
            self.assertNotIn(MARKER, fh.read())
        lines = [line for line in r.err.splitlines() if "A person reads it with: " in line]
        self.assertEqual(len(lines), 1, r.err)
        command = shlex.split(lines[0].split("A person reads it with: ", 1)[1])
        self.assertEqual(command, ["python3", rounds.RUNS_PY, "health", run_dir])
        shown = subprocess.run(command, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=120)
        self.assertIn(MARKER, shown.stdout, shown.stdout + shown.stderr)

    def check_compare_hidden(self, runner: str) -> None:
        run_dir = write_job(self.jobs, "run", "alpha", runner, canary_trials())
        self.set_adapter(adapter("alpha", NO_LIMITS, {}))
        r = self.read_in(run_dir, None, "hidden")
        self.assertEqual(r.code, 0, r.out + r.err)
        new = write_job(self.jobs, "new", "alpha", runner, systemic_trials())
        r = run(["compare", "--loop", self.loop, "--new", new, "--against", "run"])
        self.assertEqual(r.code, 1, r.out + r.err)
        self.assertNotIn(MARKER, r.out + r.err)
        self.assertIn(SYSTEMIC_HIDDEN, r.err)
        self.assertIn(f"health {new}", r.err)
        self.assertNotIn("health.txt", r.err)

    def test_compare_hidden_harbor(self) -> None:
        self.check_compare_hidden("harbor")

    def test_compare_hidden_standard(self) -> None:
        self.check_compare_hidden("standard")


class SystemicTrialRun(RepoCase):
    """decide --stop 2 on a trial run with a systemic failure, in a round read with eval info hidden."""

    def read(self, run_dir: str, baseline: Optional[str]) -> Result:
        return self.read_in(run_dir, baseline, "hidden")

    def test_decide_hidden_leaves_out_the_message(self) -> None:
        self.start(self.commands(), ["run_tasks"])
        self.candidate("good", self.repo.good, self.repo.test_ref, "outcome")
        self.check("good")
        run(["decide", "--loop", self.loop, "--stop", "1"])
        r = run(["answer", "--loop", self.loop, "--stop", "1", "--keep", "good", "--text", "Keep good."])
        self.assertEqual(r.code, 0, r.out + r.err)
        r = run(["select", "--loop", self.loop, "--ref", self.repo.good, "--canaries", "1", "--size", "guards",
                 "--budget-usd", "0.5", "--text", "targets and guards"])
        self.assertEqual(r.code, 0, r.out + r.err)
        job = write_job(self.jobs, "trial", "alpha", "harbor", systemic_trials())
        r = run(["decide", "--loop", self.loop, "--stop", "2", "--trial-job", job, "--code-ref", self.repo.good])
        self.assertEqual(r.code, 1, r.out + r.err)
        self.assertNotIn(MARKER, r.out + r.err)
        self.assertIn(SYSTEMIC_HIDDEN, r.err)
        self.assertIn(f"health {job}", r.err)


VERIFIER_FILE = {"file": "verifier/ctrf.json", "regex": "failed"}
LINK_INTO_VERIFIER = {"file": "agent/link.json", "regex": "failed"}
VERIFIER_RESULT_PATH = {"file": "result.json", "json_path": "verifier_result.rewards.reward", "value": 0.0}
REGEX_ON_RESULT = {"file": "result.json", "regex": "reward"}
REGEX_THROUGH_LINK_TO_RESULT = {"file": "agent/r.json", "regex": "reward"}
ANY_REWARD_PATH = {"file": "result.json", "json_path": "*.rewards.reward", "value": 0.37}
EXCEPTION_FILE = {"file": "exception.txt", "regex": MARKER}
EXCEPTION_MESSAGE_PATH = {"file": "result.json", "json_path": "exception_info.exception_message",
                          "value": f"the check failed:\n{MARKER} in the last line"}
COST_PATH = {"file": "result.json", "json_path": "agent_result.cost_usd", "value": 0.01}
VERIFIER_IN_CAPITALS = {"file": "Verifier/ctrf.json", "regex": "failed"}
UP_FROM_AGENT = {"file": "agent/../verifier/ctrf.json", "regex": "failed"}
#: the words of the refusal that name the rule a found class breaks with eval info hidden
ONLY_AGENT = "With eval info hidden a found class reads only files under agent/"


class FoundClassesOfTheCheck(LoopCase):
    """A found class that reads a file outside the trial's agent/ folder is refused with eval info hidden, before
    anything is written."""

    def found_round(self, rule: dict, eval_info: str, agent_is_verifier: bool) -> List[Result]:
        trials = canary_trials()
        for t in trials:
            t.files["agent/notes.txt"] = "plain notes\n"
        run_dir = write_job(self.jobs, "run", "alpha", "harbor", trials)
        for t in trials:
            os.symlink(os.path.join("..", "verifier", "ctrf.json"), os.path.join(run_dir, t.name, "agent", "link.json"))
            os.symlink(os.path.join("..", "result.json"), os.path.join(run_dir, t.name, "agent", "r.json"))
        if agent_is_verifier:
            agent = os.path.join(run_dir, "f__c", "agent")
            shutil.rmtree(agent)
            os.symlink("verifier", agent)
        self.set_adapter(adapter("alpha", NO_LIMITS, {}))
        r = self.read_in(run_dir, None, eval_info)
        self.assertEqual(r.code, 0, r.out + r.err)
        write_json(os.path.join(self.loop, "found-classes.json"),
                   {"schema": "run-to-fix.found-classes/v1", "rules": [dict(rule, id="of_check", meaning="m")]})
        return [run(["classify", "--loop", self.loop]),
                run(["compare", "--loop", self.loop, "--new", run_dir, "--against", "run"])]

    def nothing_written(self) -> None:
        for name in ("trials.csv", "groups.json", "agent-classes.json", "compare-metrics.json", "result.json"):
            self.assertFalse(os.path.exists(self.round_file(name)), name)

    def refused_in(self, rule: dict, agent_is_verifier: bool) -> None:
        for r in self.found_round(rule, "hidden", agent_is_verifier):
            self.assertNotEqual(r.code, 0, r.out)
            self.assertIn("of_check", r.err)
            self.assertIn(ONLY_AGENT, r.err)
            self.assertIn("--eval-info allowed", r.err)
        self.nothing_written()

    def refused(self, rule: dict) -> None:
        self.refused_in(rule, False)

    def accepted(self, rule: dict) -> None:
        for r in self.found_round(rule, "allowed", False):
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

    def test_any_key_to_the_rewards_is_refused_when_hidden(self) -> None:
        self.refused(ANY_REWARD_PATH)

    def test_any_key_to_the_rewards_is_read_when_allowed(self) -> None:
        self.accepted(ANY_REWARD_PATH)

    def test_exception_txt_is_refused_when_hidden(self) -> None:
        self.refused(EXCEPTION_FILE)

    def test_exception_txt_is_read_when_allowed(self) -> None:
        self.accepted(EXCEPTION_FILE)

    def test_an_exception_message_path_is_refused_when_hidden(self) -> None:
        self.refused(EXCEPTION_MESSAGE_PATH)

    def test_an_exception_message_path_is_read_when_allowed(self) -> None:
        self.accepted(EXCEPTION_MESSAGE_PATH)

    def test_the_cost_in_result_json_is_refused_when_hidden(self) -> None:
        self.refused(COST_PATH)

    def test_the_cost_in_result_json_is_read_when_allowed(self) -> None:
        self.accepted(COST_PATH)

    def test_verifier_in_capitals_is_refused_when_hidden(self) -> None:
        self.refused(VERIFIER_IN_CAPITALS)

    def test_verifier_in_capitals_is_read_when_allowed(self) -> None:
        self.accepted(VERIFIER_IN_CAPITALS)

    def test_a_way_up_from_agent_is_refused(self) -> None:
        """`..` in a file is refused in either mode, by the rule that keeps a found class inside the trial folder."""
        for eval_info in ("hidden", "allowed"):
            for r in self.found_round(UP_FROM_AGENT, eval_info, False):
                self.assertNotEqual(r.code, 0, r.out)
                self.assertIn("of_check", r.err)
            self.nothing_written()
            self.tearDown()
            self.setUp()

    def test_an_agent_folder_that_links_to_verifier_is_refused_when_hidden(self) -> None:
        self.refused_in({"file": "agent/ctrf.json", "regex": "failed"}, True)

    def test_a_rule_on_agent_files_runs_when_hidden(self) -> None:
        for r in self.found_round({"file": "agent/notes.txt", "regex": "plain"}, "hidden", False):
            self.assertEqual(r.code, 0, r.out + r.err)

    def compare_with_a_linked_new_run(self, eval_info: str) -> Result:
        """`compare` of a clean run against a new run whose agent/notes.txt links into its verifier/ folder."""
        trials = canary_trials()
        for t in trials:
            t.files["agent/notes.txt"] = "plain notes\n"
        run_dir = write_job(self.jobs, "run", "alpha", "harbor", trials)
        new_trials = canary_trials()
        new = write_job(self.jobs, "new", "alpha", "harbor", new_trials)
        for t in new_trials:
            os.symlink(os.path.join("..", "verifier", "ctrf.json"), os.path.join(new, t.name, "agent", "notes.txt"))
        self.set_adapter(adapter("alpha", NO_LIMITS, {}))
        r = self.read_in(run_dir, None, eval_info)
        self.assertEqual(r.code, 0, r.out + r.err)
        write_json(os.path.join(self.loop, "found-classes.json"),
                   {"schema": "run-to-fix.found-classes/v1",
                    "rules": [{"file": "agent/notes.txt", "regex": "plain", "id": "of_check", "meaning": "m"}]})
        return run(["compare", "--loop", self.loop, "--new", new, "--against", "run"])

    def test_a_link_only_the_new_run_holds_is_refused_when_hidden(self) -> None:
        r = self.compare_with_a_linked_new_run("hidden")
        self.assertEqual(r.code, 1, r.out + r.err)
        self.assertIn("of_check", r.err)
        self.assertIn(ONLY_AGENT, r.err)
        for name in ("compare-metrics.json", "result.json"):
            self.assertFalse(os.path.exists(self.round_file(name)), name)

    def test_a_link_only_the_new_run_holds_is_read_when_allowed(self) -> None:
        r = self.compare_with_a_linked_new_run("allowed")
        self.assertEqual(r.code, 0, r.out + r.err)


class Rewards(LoopCase):
    """`--rewards` controls the `reward` column of trials.csv alone, in either mode of eval info."""

    def classify_with(self, eval_info: str, rewards: str) -> List[str]:
        """The columns of trials.csv of a round read with these two modes."""
        run_dir = write_job(self.jobs, "run", "alpha", "harbor", canary_trials())
        self.set_adapter(adapter("alpha", NO_LIMITS, {}))
        r = self.read_modes(run_dir, None, eval_info, rewards)
        self.assertEqual(r.code, 0, r.out + r.err)
        self.assertIn(f"rewards: {rewards}", r.out)
        r = run(["classify", "--loop", self.loop])
        self.assertEqual(r.code, 0, r.out + r.err)
        return list(self.rows()[0])

    def check(self, eval_info: str, rewards: str) -> None:
        columns = self.classify_with(eval_info, rewards)
        self.assertEqual("reward" in columns, rewards == "visible", columns)
        self.assertIn("class", columns)
        self.assertIn("pair", columns)
        rows = self.by_trial()
        self.assertEqual(rows["p0__c"]["class"], "pass")
        self.assertEqual(rows["f__c"]["class"], "verifier_failed")

    def test_hidden_eval_info_and_visible_rewards(self) -> None:
        self.check("hidden", "visible")

    def test_hidden_eval_info_and_hidden_rewards(self) -> None:
        self.check("hidden", "hidden")

    def test_allowed_eval_info_and_visible_rewards(self) -> None:
        self.check("allowed", "visible")

    def test_allowed_eval_info_and_hidden_rewards(self) -> None:
        self.check("allowed", "hidden")

    def test_every_row_carries_both_modes(self) -> None:
        self.classify_with("allowed", "hidden")
        for row in self.rows():
            self.assertEqual((row["eval_info"], row["rewards"]), ("allowed", "hidden"), row)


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

    def test_read_records_the_rewards_default(self) -> None:
        run_dir = write_job(self.jobs, "run", "alpha", "harbor", canary_trials())
        self.set_adapter(adapter("alpha", NO_LIMITS, {}))
        r = run(["read", "--loop", self.loop, "--run", run_dir, "--budget-usd", "10", "--pass-threshold", "1"])
        self.assertEqual(r.code, 0, r.out + r.err)
        self.assertEqual(load(self.round_file("input.json"))["rewards"], rounds.REWARDS_DEFAULT)
        self.assertIn(f"rewards: {rounds.REWARDS_DEFAULT}", r.out)

    def test_groups_and_result_record_the_rewards_mode(self) -> None:
        run_dir = write_job(self.jobs, "run", "alpha", "harbor", canary_trials())
        self.set_adapter(adapter("alpha", NO_LIMITS, {}))
        for r in (self.read_modes(run_dir, None, "allowed", "hidden"), run(["classify", "--loop", self.loop]),
                  run(["compare", "--loop", self.loop, "--new", run_dir, "--against", "run"])):
            self.assertEqual(r.code, 0, r.out + r.err)
        self.assertEqual(load(self.round_file("groups.json"))["rewards"], "hidden")
        self.assertEqual(load(self.round_file("result.json"))["rewards"], "hidden")

    def test_a_round_with_no_rewards_is_refused(self) -> None:
        run_dir = write_job(self.jobs, "run", "alpha", "harbor", canary_trials())
        self.set_adapter(adapter("alpha", NO_LIMITS, {}))
        r = self.read_in(run_dir, None, "hidden")
        self.assertEqual(r.code, 0, r.out + r.err)
        record = load(self.round_file("input.json"))
        del record["rewards"]
        write_json(self.round_file("input.json"), record)
        r = run(["classify", "--loop", self.loop])
        self.assertNotEqual(r.code, 0)
        self.assertIn("rewards", r.err)
        self.assertIn(self.loop, r.err)
        self.assertIn("start a new loop folder", r.err)
        self.assertFalse(os.path.exists(self.round_file("trials.csv")))
