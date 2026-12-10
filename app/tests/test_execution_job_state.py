"""One standard process can write several jobs, each with its own end."""
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from nullius import execution
from nullius.standard.runner import job


class SharedStep(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.plan = execution.Plan(name="kits", script="conform", runner="standard",
                                   jobs=[{"name": "kit-ok"}, {"name": "kit-next"}])
        self.ex = execution.Execution(self.plan, root=self.temp.name)
        self.ex.state = "running"
        self.ex.launched = "run"
        self.folder = Path(self.ex.jobs) / "kit-ok"
        self.folder.mkdir(parents=True)
        job.write_result(str(self.folder), "kit-ok", 1, 2, [{}, {}], 2)

    def test_a_finished_kit_keeps_its_own_end_while_its_sibling_runs_or_fails(self):
        for state in ("running", "failed", "stopped", "done"):
            with self.subTest(state=state):
                self.ex.state = state
                self.ex.finished = 3 if state != "running" else None
                self.ex.ends = {} if state == "running" else {"run": {"rc": 1, "at": 3}}
                self.assertEqual(self.ex.job_state("kit-ok"), ("done", datetime.fromtimestamp(2, timezone.utc)))
                self.assertEqual(self.ex.job_state("kit-next"), None if state == "running" else
                                 ("failed", datetime.fromtimestamp(3, timezone.utc)))
                self.assertEqual(self.ex.state, state)  # the launch's state is untouched
        restored = execution.Execution(self.plan, root=self.temp.name,
                                       record={"state": "failed", "finished": 3, "ends": {"run": {"rc": 1, "at": 3}}})
        self.assertEqual(restored.job_state("kit-ok")[0], "done")
        self.assertEqual(restored.job_state("kit-next")[0], "failed")

    def test_incomplete_errored_or_unreadable_results_keep_the_runner_state(self):
        path = self.folder / "result.json"
        original = path.read_text()
        variants = ["", "{", "null", "[]", "{}"]
        for field, value in (("n_completed_trials", 1), ("n_errored_trials", 1),
                             ("n_cancelled_trials", 1), ("n_running_trials", 1), ("n_pending_trials", 1)):
            result = json.loads(original)
            result["stats"][field] = value
            variants.append(json.dumps(result))
        for field, value in (("finished_at", None), ("finished_at", "bad"), ("id", "another")):
            result = json.loads(original)
            result[field] = value
            variants.append(json.dumps(result))
        for contents in variants:
            with self.subTest(contents=contents):
                path.write_text(contents)
                self.ex.state, self.ex.finished = "running", None
                self.assertIsNone(self.ex.job_state("kit-ok"))
                self.ex.state, self.ex.finished = "stopped", 3
                self.assertEqual(self.ex.job_state("kit-ok")[0], "stopped")

    def test_single_job_and_harbor_steps_keep_their_exit_status(self):
        self.ex.state, self.ex.finished = "failed", 3
        self.plan.runner = "harbor"
        self.assertEqual(self.ex.job_state("kit-ok")[0], "failed")
        self.plan.runner = "standard"
        self.plan.jobs = [{"name": "kit-ok"}]
        self.assertEqual(self.ex.job_state("kit-ok")[0], "failed")


class SuiteParts(unittest.TestCase):
    """A suite run: a part per participant, each writing a job per member, one after the other; a part named by the
    participant's word, its jobs' agent by its ref."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        parts = [{"id": w, "label": w, "script": "true"} for w in ("goose-1.53.0", "opencode")]
        jobs = [{"name": f"s-{w}__{m}", "agent": ref, "part": w} for w, ref in (("goose-1.53.0", "goose@1.53.0"), ("opencode", "opencode"))
                for m in ("done", "now", "next")]
        self.ex = execution.Execution(execution.Plan(name="s", script="", runner="standard", parts=parts, jobs=jobs), root=self.temp.name)
        self.ex.state, self.ex.launched = "running", "goose-1.53.0"
        first = Path(self.ex.jobs) / "s-goose-1.53.0__done"
        first.mkdir(parents=True)
        job.write_result(str(first), "s-goose-1.53.0__done", 1, 2, [{}, {}], 2)
        (Path(self.ex.jobs) / "s-goose-1.53.0__now").mkdir()
        (Path(self.ex.jobs) / "s-goose-1.53.0__now" / "config.json").write_text("{}")

    def test_each_member_of_the_part_under_way_says_its_own_state(self):
        self.assertEqual(self.ex.job_state("s-goose-1.53.0__done")[0], "done")
        self.assertEqual([self.ex.live_state(f"s-{w}__{m}") for w in ("goose-1.53.0", "opencode") for m in ("done", "now", "next")],
                         ["finished", "running", "queued", "queued", "queued", "queued"])

    def test_after_a_stop_a_finished_member_keeps_its_end_and_one_never_begun_was_not_run(self):
        self.ex.state, self.ex.finished, self.ex.part = "stopped", 3, 1
        self.ex.ends = {"goose-1.53.0": {"rc": 130, "at": 3}}
        self.assertEqual(self.ex.job_state("s-goose-1.53.0__done")[0], "done")
        self.assertEqual([self.ex.never_ran(f"s-{w}__{m}") for w in ("goose-1.53.0", "opencode") for m in ("done", "now", "next")],
                         [False, False, True, True, True, True])

    def test_run_again_is_the_part_s_own_command_for_its_members_not_begun_and_their_end_is_its(self):
        self.ex.state, self.ex.finished, self.ex.part = "stopped", 3, 1
        self.ex.ends = {"goose-1.53.0": {"rc": 130, "at": 3}}
        goose = [f"s-goose-1.53.0__{m}" for m in ("done", "now", "next")]
        (Path(self.ex.jobs) / goose[0] / "config.json").write_text("{}")         # skipped as the command skips it: its config is there
        self.assertIsNone(self.ex.rest(["s-goose-1.53.0__done"]))                 # every one named is written
        part = self.ex.rest(goose)
        self.assertEqual(part, {"id": "again-1", "label": "goose-1.53.0 again", "again": "goose-1.53.0", "jobs": ["s-goose-1.53.0__next"], "script": "true"})
        self.ex.plan.parts.append(part)
        self.ex.state, self.ex.part, self.ex.launched = "running", 2, "again-1"
        self.assertEqual([self.ex.again_of(n) is not None for n in goose], [False, False, True])
        self.assertEqual(self.ex.live_state("s-goose-1.53.0__next"), "queued")      # its folder not made yet
        self.assertEqual(self.ex.job_state("s-goose-1.53.0__now")[0], "failed")   # skipped: its own part's end
        self.ex.state, self.ex.finished, self.ex.ends["again-1"] = "done", 4, {"rc": 0, "at": 4}
        self.assertEqual(self.ex.job_state("s-goose-1.53.0__next")[0], "done")
        self.assertEqual(self.ex.job_state("s-goose-1.53.0__now")[0], "failed")
        self.assertEqual(self.ex.rest(goose)["id"], "again-2")
