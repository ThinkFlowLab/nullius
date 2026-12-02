"""A task instruction's score belongs to the instruction it scored: a
changed instruction, or another dataset of the same folder name, is
judged on its own."""
from __future__ import annotations

import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

from nullius import workspace
from nullius.judge import questions as Q, store

from .test_routes import web

SCORED = {"questions": Q.VERSION, "judge": {"model": "m"},
          "answers": {"instruction_quality": {"score": 2, "legend": ["bad", "ok", "good"]}}}


class TaskSlot(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        tmp = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="nullius-task-slot-")))
        stack.enter_context(patch.object(web.shared, "WS_HOME", str(tmp / "workspaces")))
        self.home = str(tmp / "data")
        stack.enter_context(patch.object(store, "home", return_value=self.home))
        stack.enter_context(patch.dict(web.shared.STATE, {"workspace": None, "roots": [], "label": "", "job_roots": []}, clear=True))
        web.shared.open_workspace(workspace.create(web.shared.WS_HOME, [], "w"))
        self.instruction = "Fix the bug in parse.py."
        stack.enter_context(patch.object(web.judge, "_task_instruction", lambda t: self.instruction))
        stack.enter_context(patch.object(web.judge.batch, "ask_states", return_value=dict(SCORED)))

    def job(self, job_id, dataset, path=""):
        trial = NS(task_base="fix-bug", trial_name="fix-bug__1", key="fix-bug__1", has_trajectory=True)
        return NS(job_id=job_id, uid="uid-" + job_id, dir="/jobs/" + job_id, dataset=dataset, dataset_path=path, trials=[trial]), trial

    def test_display_reuses_records_without_sharing_mutable_answers(self):
        job, trial = self.job("run-1", "tasks")
        web.judge.judge_task(job, trial, None)
        with web.app.test_request_context(), patch.object(store, "load", wraps=store.load) as read:
            record = web.judge.task_record(job, trial)
            record["answers"]["instruction_quality"]["legend"].append("changed")
            self.assertEqual(web.judge.task_quality_of(job, trial)["legend"], ["bad", "ok", "good"])
            web.judge.task_summary(job)
            self.assertEqual(read.call_count, 1)
            self.instruction = "A different instruction"
            self.assertIsNone(web.judge.task_record(job, trial))
            self.assertEqual(read.call_count, 2)

    def test_display_reuse_keeps_job_workspace_and_store_contexts_separate(self):
        a, ta = self.job("run-a", "tasks")
        b, tb = self.job("run-b", "tasks")
        with web.app.test_request_context(), patch.object(store, "load", wraps=store.load) as read:
            self.assertIsNone(web.judge.task_record(a, ta))
            self.assertIsNone(web.judge.task_record(b, tb))
            self.assertEqual(read.call_count, 2)
            with patch.object(web.judge, "ws_dir", return_value=self.home + "/other-workspace"):
                self.assertIsNone(web.judge.task_record(a, ta))
            with patch.object(store, "home", return_value=self.home + "/other-store"):
                self.assertIsNone(web.judge.task_record(a, ta))
            self.assertEqual(read.call_count, 4)
            self.assertIsNone(web.judge.task_record(a, ta))
            self.assertEqual(read.call_count, 4)

    def test_next_request_sees_create_edit_corruption_and_removal(self):
        job, trial = self.job("run-1", "tasks")
        def read():
            with web.app.test_request_context():
                return web.judge.task_record(job, trial)
        self.assertIsNone(read())
        web.judge.judge_task(job, trial, None)
        self.assertEqual(read()["judge"]["model"], "m")
        path = Path(store._paths(self.home, web.judge.task_key(job), web.judge.task_slot(trial), store.TASKS)[0])
        path.write_text(path.read_text().replace('"m"', '"n"'))
        self.assertEqual(read()["judge"]["model"], "n")
        path.write_text("{")
        self.assertIsNone(read())
        path.unlink()
        self.assertIsNone(read())

    def test_write_requests_and_background_reads_do_not_reuse_missing_records(self):
        for method in (None, "POST"):
            job, trial = self.job("run-" + str(method), "tasks-" + str(method))
            with ExitStack() as stack:
                if method:
                    stack.enter_context(web.app.test_request_context(method=method))
                self.assertIsNone(web.judge.task_record(job, trial))
                web.judge.judge_task(job, trial, None)
                self.assertEqual(web.judge.task_quality_of(job, trial)["score"], 2)

    def test_a_changed_instruction_is_judged_again(self):
        job, trial = self.job("run-1", "tasks")
        web.judge.judge_task(job, trial, None)
        self.instruction = "Fix the bug in render.py, and add a test."      # the task was edited, same name
        self.assertEqual(web.judge.tasks_todo(job), [trial],
                         "still scored: " + str(web.judge.task_quality_of(job, trial)))

        job, trial = self.job("legacy-run", "tasks", "/x/bench-a/tasks")
        store.save(self.home, web.judge.task_key(job), "fix-bug", dict(SCORED), lane=store.TASKS)     # as kept before the digest
        self.assertIsNone(web.judge.task_quality_of(job, trial))
        self.assertEqual(web.judge.tasks_todo(job), [trial])

    def test_two_datasets_with_one_folder_name_are_judged_apart(self):
        a, ta = self.job("bench-a", "tasks", "/x/bench-a/tasks")      # parse.py keeps the basename as the dataset
        b, tb = self.job("bench-b", "tasks", "/y/bench-b/tasks")
        web.judge.judge_task(a, ta, None)
        self.assertIsNone(web.judge.task_quality_of(b, tb), "bench-b shows bench-a's score, slot " + web.judge.task_key(b))
        again, _ = self.job("run-2", "tasks", "/x/bench-a/tasks")
        self.assertEqual(web.judge.task_quality_of(again, ta)["score"], 2)    # another run of bench-a: judged once for both
        self.assertEqual(os.listdir(os.path.join(self.home, "judgements-tasks")), [store.key("/x/bench-a/tasks")])
        self.assertFalse(os.path.exists(os.path.join(self.home, "judgements")))      # a dataset is no job of the store

    def test_a_score_kept_in_a_workspace_before_is_read(self):
        job, trial = self.job("run-1", "tasks", "/x/bench-a/tasks")
        store.save(web.judge.ws_dir(), "task:/x/bench-a/tasks", web.judge.task_slot(trial), dict(SCORED))
        self.assertEqual(web.judge.task_quality_of(job, trial)["score"], 2)

    def test_two_jobs_of_no_dataset_are_judged_apart(self):
        a, ta = self.job("run-1", "")
        b, tb = self.job("run-2", "")
        web.judge.judge_task(a, ta, None)
        self.assertIsNone(web.judge.task_quality_of(b, tb))


if __name__ == "__main__":
    unittest.main()
