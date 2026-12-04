"""Cleaning the trash entry of a deleted run (``execution.TRASHED``) or workspace
(``workspace.TRASHED``): on entries made by hand as a Delete will leave them, stopped at
every step and taken up again, and the forms of ``forget``, merge and remove their steps
use under the profile lock."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from nullius import execution, identity, ondisk, paths, trash, workspace
from nullius.judge import questions as Q, store
from nullius.runs import failure_analysis, parse

from tests.test_trash import T1, T2, killed, tree
from tests.test_workspace import _job_dir, _write_json

TRIAL = "tau3-bench__t0__abc"


def rec(choice="x", asked_at="2026-01-01T00:00:00Z"):
    return {"questions": Q.VERSION, "answers": {"q": {"choice": choice}}, "asked_at": asked_at}


class Case(unittest.TestCase):
    def setUp(self):
        self.world()

    def world(self):
        """A profile of its own, runs and workspaces apart: made again by a test that needs a fresh one."""
        self.doCleanups()
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="nullius-collect-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = {"NULLIUS_HOME": os.path.join(self.tmp, "home"), "WORKSPACES_DIR": os.path.join(self.tmp, "ws"),
                    "RUNS_DIR": os.path.join(self.tmp, "runs")}
        patcher = patch.dict(os.environ, self.env); patcher.start(); self.addCleanup(patcher.stop)
        self.data, self.home, self.root = paths.data_dir(), paths.workspaces_dir(), paths.runs_dir()
        for folder in (self.data, self.home, self.root):
            os.makedirs(folder)

    def run_(self, name, job="job-a", state="done", **record):
        """A run as it ended, live: its record and one job."""
        _write_json(os.path.join(self.root, name, execution.RECORD), {"state": state, **(record or {"generation": f"g-{name}"})})
        return os.path.join(self.root, name, "jobs"), _job_dir(os.path.join(self.root, name, "jobs"), job)

    def uid(self, job_dir):
        return parse.parse_job(job_dir, trials=False).uid

    def trash_run(self, name, token=T1, host=None, spaces=()):
        """The run *name* as its Delete leaves it: an intent naming what to clean, then one rename."""
        path, jobs = os.path.join(self.root, name), os.path.join(self.root, name, "jobs")
        dirs = parse.find_job_dirs([jobs])
        payload = {"jobs": {d: {"uid": self.uid(d), "source": "derived"} for d in dirs}, "host": host, "workspaces": [
            {"identity": identity.workspace(ws.dir), "roots": [jobs], "jobs": dirs,
             "judged": [os.path.relpath(d, ws.dir) for d in store.job_dirs(ws.dir, [os.path.basename(d) for d in dirs])]} for ws in spaces]}
        _write_json(os.path.join(path, trash.INTENT), trash.intent("run", name, token, identity.run(path), payload))
        entry = trash.destination("run", name, token)
        os.rename(path, entry)
        return entry

    def trash_workspace(self, ws, token=T2):
        """The workspace *ws* as its Delete leaves it: intent, its mark moved to the entry's name, one rename."""
        payload = {"prefix": ws.dir, "roots": workspace.walked(ws)}
        _write_json(os.path.join(ws.dir, trash.INTENT), trash.intent("workspace", ws.name, token, identity.workspace(ws.dir), payload))
        entry = trash.destination("workspace", ws.name, token)
        if os.path.exists(store._marker(ws.dir, self.data)):
            os.replace(store._marker(ws.dir, self.data), store._marker(entry, self.data))
        os.rename(ws.dir, entry)
        return entry

    def shown(self, uid, lane="decision"):
        """The choices kept for the job *uid*'s trial in the user's store, every version."""
        return sorted(r["answers"]["q"]["choice"] for _, _, _, r in store.all_records(self.data, uid, lane))


class Held(Case):
    def test_forget_under_the_profile_lock_takes_no_lock_of_its_own(self):
        jobs, job = self.run_("r1")
        ws = workspace.create(self.home, [jobs], label="a")
        workspace.load_jobs(ws, ws.roots)
        done = threading.Thread(target=workspace.forget, args=(ws, [jobs], [job]), kwargs={"held": True}, daemon=True)
        with ondisk.locked(os.path.join(ws.dir, "workspace.json.lock")), ondisk.locked(os.path.join(ws.jobs_dir, "index.json.lock")):
            done.start()
            done.join(5)
            self.assertFalse(done.is_alive())
        now = workspace.load(self.home, ws.name)
        self.assertEqual((now.roots, workspace.job_index(now)), ([], {}))

    def test_a_merge_reads_the_file_again_and_a_removal_says_what_stays(self):
        path = os.path.join(self.data, "judgements", "u1", "t0.json")
        store.save(self.data, "u1", "t0", rec("saved"))
        store.merge_held(path, [{Q.VERSION: rec("older", "2025-01-01T00:00:00Z")}])
        self.assertEqual(self.shown("u1"), ["older", "saved"])     # merged, never written over
        with patch.object(store.ondisk, "write_whole"), self.assertRaisesRegex(OSError, "not read back"):
            store.merge_held(path, [{Q.VERSION: rec("lost", "2025-01-02T00:00:00Z")}])
        with patch.object(store.shutil, "rmtree"), self.assertRaisesRegex(OSError, "still there"):
            store.remove_held(os.path.dirname(path))
        store.remove_held(os.path.dirname(path))
        store.remove_held(os.path.dirname(path))                   # gone already: done
        self.assertFalse(os.path.exists(os.path.dirname(path)))
        with ondisk.locked(os.path.join(self.data, "judgements", "u2.lock")):
            pass
        os.makedirs(os.path.join(self.data, "judgements", "u2"))
        with ondisk.locked(os.path.join(self.data, "judgements", "u2", ".lock")), self.assertRaises(ondisk.Busy):
            store.remove_held(os.path.join(self.data, "judgements", "u2"), time.monotonic())   # its saves' lock, under the deadline


if __name__ == "__main__":
    unittest.main()
