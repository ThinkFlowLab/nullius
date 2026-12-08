"""Deleting a launch Nullius made, one run or a shard per machine: per run its
folder, its roots and parsed jobs in every workspace, the judgements of its
jobs - unless a copy of a job is still found, or a root cannot be read - and
its host copy when asked; never a launch with a run still going, nor a folder
that is not a run's."""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import tempfile
import threading
import unittest
from unittest.mock import patch

from nullius import execution, hosts, workspace
from nullius.judge import store
from nullius.runs import parse

from tests.test_workspace import _job_dir, _write_json


class RunDelete(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="nullius-rundel-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root, self.home = os.path.join(self.tmp, "runs"), os.path.join(self.tmp, "ws")
        patcher = patch.dict(execution.EXECUTIONS, clear=True); patcher.start(); self.addCleanup(patcher.stop)
        self.data = os.path.join(self.tmp, "data")
        patcher = patch.object(store, "home", return_value=self.data); patcher.start(); self.addCleanup(patcher.stop)
        self.jobs = self.run_("r1")
        other = os.path.join(self.tmp, "elsewhere"); _job_dir(other, "job-b")
        self.a = workspace.create(self.home, [self.jobs, other], label="a")
        self.b = workspace.create(self.home, [self.jobs], label="b")
        self.c = workspace.create(self.home, [other], label="c")
        for ws in (self.a, self.b, self.c):
            workspace.load_jobs(ws, ws.roots)                                        # parsed, as a page leaves them
            for job in ("job-a", "job-b"):
                store.save(ws.dir, job, "t0", {"questions": "v", "answers": {"q": 1}})
                store.save(ws.dir, job, "t0", {"questions": "v", "answers": {"q": 1}}, lane="llm")

    def run_(self, name, state="done", host=None, step="run", job="job-a"):
        plan = execution.Plan(name=name, script="true", host=hosts.parse(host) if host else None)
        _write_json(os.path.join(self.root, name, execution.RECORD), {"plan": plan.to_dict(), "state": state, "step": step})
        jobs = os.path.join(self.root, name, "jobs"); _job_dir(jobs, job)
        return jobs

    def test_it_asks_what_goes(self):
        gone = execution.deletion(["r1"], self.home, self.root)
        self.assertEqual((gone["bytes"], gone["judgements"], gone["workspaces"], gone["hosts"]), (gone["runs"][0]["bytes"], 2, ["a", "b"], {}))
        gone = gone["runs"][0]
        self.assertEqual(gone["dir"], os.path.realpath(os.path.join(self.root, "r1")))
        self.assertGreater(gone["bytes"], 0)
        self.assertEqual(sorted(w["ws"].name for w in gone["workspaces"]), ["a", "b"])
        self.assertEqual(gone["judgements"], 2)                                      # job-a's, in both lanes, once however many workspaces held it
        self.assertIsNone(gone["host"])

    def test_it_deletes_the_folder_its_roots_and_its_judgements_only(self):
        uid = self.uid("job-a")
        execution.delete(["r1"], self.home, self.root)
        self.assertFalse(os.path.exists(os.path.join(self.root, "r1")))
        a, b, c = (workspace.load(self.home, n) for n in "abc")
        self.assertEqual(a.roots, [os.path.join(self.tmp, "elsewhere")]); self.assertEqual(b.roots, [])
        self.assertEqual(c.roots, self.c.roots)
        for ws in (a, b):
            self.assertEqual(store.job_dirs(ws.dir, ["job-a"]), [])
            self.assertNotIn(os.path.join(self.jobs, "job-a"), workspace.job_index(ws))
            self.assertEqual([j.job_id for j in workspace.load_jobs(ws, ws.roots)], ["job-b"] if ws is a else [])
        for ws in (a, c):
            self.assertEqual(len(store.job_dirs(ws.dir, ["job-b"])), 2)                # another root's judgements stay
        self.assertEqual(len(store.job_dirs(c.dir, ["job-a"])), 2)                     # c never held the run
        self.assertEqual(store.job_dirs(self.data, [uid]), [])

    def uid(self, name, root=None):
        return parse.parse_job(os.path.join(root or self.jobs, name), trials=False).uid

    def judged(self, root, name):
        """A judgement of the job *name* under *root* in the user's store, as the pages make it."""
        job = parse.parse_job(os.path.join(root, name))
        store.save(self.data, job.uid, "t0", {"questions": "v", "answers": {"q": 1}})
        return job.uid

    def test_a_copy_elsewhere_or_a_root_that_cannot_be_read_keeps_the_judgements(self):
        uid = self.judged(self.jobs, "job-a")
        twin = os.path.join(self.tmp, "twin"); shutil.copytree(os.path.join(self.jobs, "job-a"), os.path.join(twin, "job-a"))
        d = workspace.create(self.home, [twin], label="d")
        self.assertEqual(execution.deletion(["r1"], self.home, self.root)["judgements"], 2)     # asked: its jobs' all, nothing checked
        execution.delete(["r1"], self.home, self.root)
        self.assertTrue(store.job_dirs(self.data, [uid]))                                       # a copy is in d
        shutil.rmtree(twin)                                                          # d's root is gone: who owns them is unknown
        self.run_("r2")
        self.assertEqual(self.uid("job-a", os.path.join(self.root, "r2", "jobs")), uid)
        execution.delete(["r2"], self.home, self.root)
        self.assertTrue(store.job_dirs(self.data, [uid]))
        workspace.delete(self.home, d.name)
        self.run_("r3")
        execution.delete(["r3"], self.home, self.root)
        self.assertEqual(store.job_dirs(self.data, [uid]), [])

    def test_a_workspace_this_nullius_cannot_read_keeps_the_judgements(self):
        uid = self.judged(self.jobs, "job-a")
        twin = os.path.join(self.tmp, "twin"); shutil.copytree(os.path.join(self.jobs, "job-a"), os.path.join(twin, "job-a"))
        d = workspace.create(self.home, [twin], label="d")
        path = os.path.join(d.dir, "workspace.json")
        _write_json(path, dict(json.load(open(path)), version=workspace.RECORD_VERSION + 1))     # its roots unknown here
        execution.delete(["r1"], self.home, self.root)
        self.assertTrue(store.job_dirs(self.data, [uid]))

    def unknown(self, **patches):
        """Delete r1 with job-a judged: its judgements stay, and the result says why."""
        uid = self.judged(self.jobs, "job-a")
        with contextlib.ExitStack() as stack:
            for name, fake in patches.items():
                stack.enter_context(patch(name, fake))
            got = execution.delete(["r1"], self.home, self.root)
        self.assertTrue(store.job_dirs(self.data, [uid]))
        return got["kept"]

    def roots_of(self, roots, **fields):
        d = workspace.create(self.home, [self.tmp], label="d")
        path = os.path.join(d.dir, "workspace.json")
        _write_json(path, dict(json.load(open(path)), roots=roots, **fields))
        return d

    def test_a_workspace_whose_manifest_cannot_be_read_keeps_the_judgements_and_says_so(self):
        d = workspace.create(self.home, [self.tmp], label="d")
        manifest, real_open, real_lstat = os.path.join(d.dir, "workspace.json"), open, os.lstat

        def denied(real):                               # injected: a privileged user reads a 0600 file all the same
            def call(path, *a, **k):
                if isinstance(path, (str, os.PathLike)) and os.fspath(path) == manifest:
                    raise PermissionError(13, "Permission denied", path)
                return real(path, *a, **k)
            return call
        self.assertEqual(self.unknown(**{"builtins.open": denied(real_open), "os.lstat": denied(real_lstat)}),
                         ["Judgements kept because workspace d cannot be read"])

    def test_a_workspace_whose_roots_are_null_keeps_the_judgements_and_says_so(self):
        self.roots_of(None)
        self.assertEqual(self.unknown(), ["Judgements kept because workspace d cannot be read"])

    def test_a_workspace_whose_roots_hold_no_path_keeps_the_judgements_and_says_so(self):
        self.roots_of([self.tmp, 1])
        self.assertEqual(self.unknown(), ["Judgements kept because workspace d cannot be read"])

    def test_a_workspace_whose_roots_hold_a_nul_keeps_the_judgements_and_says_so(self):
        self.roots_of([self.tmp + "\0x"])
        self.assertEqual(self.unknown(), ["Judgements kept because workspace d cannot be read"])

    def job_roots_unread(self, job_roots):
        """r1 in d by its roots, d's job roots *job_roots*, its job judged in d alone: r1 leaves d, d's job roots
        and its records from before stay, and the result says why."""
        d = self.roots_of([self.jobs], job_roots=job_roots)
        for ws in (self.a, self.b):                     # d alone holds r1: none of its records reach the user's store
            workspace.forget(ws, [self.jobs], [])
        for lane in ("", "llm"):
            store.save(d.dir, "job-a", "t0", {"questions": "v", "answers": {"q": 1}}, **({"lane": lane} if lane else {}))
        got = execution.delete(["r1"], self.home, self.root)
        self.assertEqual(got["kept"], ["Judgements kept because workspace d cannot be read"])
        record = json.load(open(os.path.join(d.dir, "workspace.json")))
        self.assertEqual((record["roots"], record["job_roots"]), ([], job_roots))
        self.assertEqual(len(store.job_dirs(d.dir, ["job-a"])), 2)

    def test_a_run_in_a_workspace_whose_job_roots_are_an_object_leaves_it_and_its_records_stay(self):
        self.job_roots_unread({})

    def test_a_run_in_a_workspace_whose_job_roots_are_a_string_leaves_it_and_its_records_stay(self):
        self.job_roots_unread(os.path.join(self.tmp, "imported"))

    def test_a_run_in_a_workspace_whose_job_roots_are_null_leaves_it_and_its_records_stay(self):
        self.job_roots_unread(None)

    def test_a_run_in_a_workspace_whose_job_roots_are_a_number_leaves_it_and_its_records_stay(self):
        self.job_roots_unread(7)

    def test_a_run_in_a_workspace_whose_job_roots_hold_no_path_leaves_it_and_its_records_stay(self):
        self.job_roots_unread([1])

    def test_a_preview_that_ends_after_the_delete_leaves_no_row_for_the_deleted_job(self):
        d = self.roots_of([self.jobs], job_roots=os.path.join(self.tmp, "imported"))
        real, paused, resume = workspace._write_cache, threading.Event(), threading.Event()

        def late(*a, **k):                              # the preview's parse is written once the delete is done
            if threading.current_thread() is preview:
                paused.set(); resume.wait(10)
            return real(*a, **k)
        preview = threading.Thread(target=lambda: execution.deletion(["r1"], self.home, self.root))
        with patch.object(workspace, "_write_cache", late):
            preview.start()
            self.assertTrue(paused.wait(10))
            execution.delete(["r1"], self.home, self.root)
            resume.set(); preview.join(10)
        self.assertEqual(workspace.job_index(workspace.load(self.home, d.name)), {})

    def test_a_refused_delete_of_several_runs_writes_nothing(self):
        r2 = self.run_("r2")
        self.roots_of([r2, 1])
        with self.assertRaisesRegex(ValueError, "r2 is in workspace d"):
            execution.delete(["r1", "r2"], self.home, self.root)
        self.assertFalse(os.path.exists(self.data))                                  # a's records of r1 not copied in
        self.assertTrue(os.path.isdir(self.jobs))

    def test_a_run_among_roots_that_are_not_all_paths_is_not_deleted(self):
        self.roots_of([self.jobs, 1])
        with self.assertRaisesRegex(ValueError, "workspace d.*repair its workspace.json"):
            execution.delete(["r1"], self.home, self.root)
        self.assertTrue(os.path.isdir(self.jobs))

    def test_a_registered_root_gone_keeps_the_judgements_and_says_so(self):
        gone = os.path.join(self.tmp, "gone"); _job_dir(gone, "job-z")
        workspace.create(self.home, [gone], label="d")
        shutil.rmtree(gone)
        self.assertEqual(self.unknown(), [f"Judgements kept because {gone}, a root of workspace d, cannot be found"])

    def test_a_copy_keeps_the_judgements_and_says_nothing(self):
        twin = os.path.join(self.tmp, "twin"); shutil.copytree(os.path.join(self.jobs, "job-a"), os.path.join(twin, "job-a"))
        workspace.create(self.home, [twin], label="d")
        self.assertEqual(self.unknown(), [])

    def test_a_copy_whose_config_cannot_be_read_keeps_the_judgements(self):
        cfg = os.path.join(self.jobs, "job-a", "config.json")
        _write_json(cfg, dict(json.load(open(cfg)), standard={"uuid": "11111111-2222-3333-4444-555555555555"}))
        uid = self.judged(self.jobs, "job-a")
        twin = os.path.join(self.tmp, "twin"); shutil.copytree(os.path.join(self.jobs, "job-a"), os.path.join(twin, "job-a"))
        workspace.create(self.home, [twin], label="d")
        with open(os.path.join(twin, "job-a", "config.json"), "w") as fh:
            fh.write('{"job_name": "job-a", "standard": {"uu')                          # cut short: whose it is, unknown
        self.assertNotEqual(self.uid("job-a", twin), uid)                              # the display parse derives another
        execution.delete(["r1"], self.home, self.root)
        self.assertTrue(store.job_dirs(self.data, [uid]))

    def test_a_copy_whose_folder_cannot_be_searched_keeps_the_judgements(self):
        uid = self.judged(self.jobs, "job-a")
        twin = os.path.join(self.tmp, "twin"); shutil.copytree(os.path.join(self.jobs, "job-a"), os.path.join(twin, "job-a"))
        workspace.create(self.home, [twin], label="d")
        inside = os.path.join(twin, "job-a", "")

        def denied(real):                               # its root listed, the folder without search permission
            def call(path, *a, **k):
                if isinstance(path, (str, os.PathLike)) and os.fspath(path).startswith(inside):
                    raise PermissionError(13, "Permission denied", path)
                return real(path, *a, **k)
            return call
        with patch.object(os, "stat", denied(os.stat)), patch("builtins.open", denied(open)):
            execution.delete(["r1"], self.home, self.root)
        self.assertTrue(store.job_dirs(self.data, [uid]))

    def test_another_job_of_the_same_name_does_not_keep_them(self):
        uid = self.judged(self.jobs, "job-a")
        other = os.path.join(self.tmp, "other"); _job_dir(other, "job-a")
        _write_json(os.path.join(other, "job-a", "result.json"), {"id": "j2", "started_at": "2026-09-05T00:00:00Z", "stats": {}})
        workspace.create(self.home, [other], label="d")
        self.assertNotEqual(self.uid("job-a", other), uid)
        execution.delete(["r1"], self.home, self.root)
        self.assertEqual(store.job_dirs(self.data, [uid]), [])

    def test_runs_of_one_launch_deleted_together_are_no_copy_of_each_other(self):
        uid = self.judged(self.jobs, "job-a")
        self.run_("r2")
        execution.delete(["r1", "r2"], self.home, self.root)
        self.assertEqual(store.job_dirs(self.data, [uid]), [])

    def test_a_run_that_stays_keeps_the_judgements_of_its_jobs(self):
        uid = self.judged(self.jobs, "job-a")
        r2 = os.path.dirname(self.run_("r2"))                                          # a copy of job-a, deleted with r1
        real = shutil.rmtree

        def fails(path, *a, **k):
            if os.path.realpath(path) == os.path.realpath(os.path.join(r2, "jobs")):
                os.remove(os.path.join(r2, "jobs", "job-a", "config.json"))           # its jobs in part: its identity read now is another
                raise PermissionError(13, "Permission denied", path)
            return real(path, *a, **k)
        with patch.object(execution.shutil, "rmtree", fails):
            got = execution.delete(["r1", "r2"], self.home, self.root)
        self.assertEqual((got["stays"], got["kept"]), (["r2"], [f"r2 stays in {os.path.realpath(r2)}: Permission denied"]))
        self.assertTrue(store.job_dirs(self.data, [uid]))
        with self.subTest("a root that cannot be listed when they are decided"), \
                patch.object(execution, "_copies", side_effect=PermissionError(13, "Permission denied")):
            _job_dir(os.path.join(r2, "jobs"), "job-a")                                 # whole again: job-a's last folder
            execution.delete(["r2"], self.home, self.root)
            self.assertTrue(store.job_dirs(self.data, [uid]))

    def test_a_copy_is_told_from_its_files_not_from_a_cached_parse(self):
        start = lambda d, at: _write_json(os.path.join(d, "result.json"), {"id": "j1", "started_at": at, "stats": {}})
        start(os.path.join(self.jobs, "job-a"), "2026-09-04T00:00:00Z")
        uid = self.judged(self.jobs, "job-a")
        twin = os.path.join(self.tmp, "twin"); _job_dir(twin, "job-a"); start(os.path.join(twin, "job-a"), "2026-09-05T00:00:00Z")
        d = workspace.create(self.home, [twin], label="d")
        workspace.load_jobs(d, d.roots)                                              # cached as another job
        res = os.path.join(twin, "job-a", "result.json"); st = os.stat(res)
        start(os.path.join(twin, "job-a"), "2026-09-04T00:00:00Z")                    # now a copy: same size, same time
        os.utime(res, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertEqual(self.uid("job-a", twin), uid)
        execution.delete(["r1"], self.home, self.root)
        self.assertTrue(store.job_dirs(self.data, [uid]))

    def test_a_job_of_the_same_id_under_a_root_that_cannot_be_read_keeps_the_old_records(self):
        twin = os.path.join(self.tmp, "twin"); _job_dir(twin, "job-a")
        self.a.roots.append(twin); workspace.save(self.a); workspace.load_jobs(self.a, self.a.roots)
        os.rename(twin, twin + ".unmounted")
        workspace.load_jobs(self.a, [self.jobs])                                     # a page of the run's root alone
        self.assertEqual(sorted(e.get("job_id") for e in workspace.job_index(self.a).values()), ["job-a", "job-a", "job-b"])
        execution.delete(["r1"], self.home, self.root)
        self.assertEqual(len(store.job_dirs(self.a.dir, ["job-a"])), 2)

    def test_a_job_of_the_same_id_in_another_root_keeps_its_judgements(self):
        twin = os.path.join(self.tmp, "twin"); _job_dir(twin, "job-a")
        self.a.roots.append(twin); workspace.save(self.a); workspace.load_jobs(self.a, self.a.roots)
        execution.delete(["r1"], self.home, self.root)
        self.assertEqual(len(store.job_dirs(self.data, [self.uid("job-a", twin)])), 2)   # a copy: its records follow it
        self.assertEqual(store.job_dirs(self.b.dir, ["job-a"]), [])

    def test_a_job_of_the_same_id_deleted_from_another_root_keeps_none(self):
        twin = os.path.join(self.tmp, "twin"); _job_dir(twin, "job-a")
        self.a.roots.append(twin); workspace.save(self.a); workspace.load_jobs(self.a, self.a.roots)
        shutil.rmtree(os.path.join(twin, "job-a"))                                   # the older copy deleted by hand
        self.assertEqual(execution.deletion(["r1"], self.home, self.root)["judgements"], 2)
        execution.delete(["r1"], self.home, self.root)
        self.assertEqual(store.job_dirs(self.a.dir, ["job-a"]), [])

    def test_a_run_still_going_is_refused(self):
        for state in execution.ALIVE:
            with self.subTest(state=state):
                self.run_("live", state=state)
                with self.assertRaisesRegex(ValueError, f"live is {state}: stop it"):
                    execution.delete(["r1", "live"], self.home, self.root)
                self.assertTrue(os.path.isdir(os.path.join(self.root, "live")))
                self.assertTrue(os.path.isdir(os.path.join(self.root, "r1")))                # nothing of the launch goes
        self.run_("s1", host="ubuntu@10.0.0.4"); self.run_("s2", state="running", host="ubuntu@10.0.0.5")
        calls = []
        with self.assertRaisesRegex(ValueError, "^s2 is running: stop it before you delete it$"):
            execution.delete(["s1", "s2"], self.home, self.root, copies={"ubuntu@10.0.0.4"}, run=lambda argv, timeout: calls.append(argv))
        self.assertEqual(calls, [])                                                          # nor a host's copy
        self.assertTrue(all(os.path.isdir(os.path.join(self.root, n)) for n in ("s1", "s2")))

    def test_the_registry_s_state_wins_over_the_record_s(self):
        ex = execution.Execution(execution.Plan(name="r1", script="true"), root=self.root, record={"state": "done"})
        ex.state = "running"; execution.EXECUTIONS[ex.id] = ex
        with self.assertRaisesRegex(ValueError, "is running"):
            execution.delete(["r1"], self.home, self.root)
        ex.state = "done"
        execution.delete(["r1"], self.home, self.root)
        self.assertNotIn(ex.id, execution.EXECUTIONS)

    def test_a_run_of_the_same_job_name_in_another_folder_leaves_the_job_read_by_its_head(self):
        """A run changes how a job is read only when its jobs folder holds it:
        r2 writes a job-a of its own. r1's, ended, is read by its head alone, by
        a page and by the deletion's read; r2's trial by trial at every load."""
        r2 = execution.Execution(execution.Plan(name="r2", script="true", jobs=[{"name": "job-a"}]), root=self.root)
        mine, its = os.path.join(self.jobs, "job-a"), _job_dir(r2.jobs, "job-a")
        for job in (mine, its):
            _write_json(os.path.join(job, "result.json"), {"id": "j1", "started_at": "2026-09-04T01:00:00Z", "finished_at": "2026-09-04T01:05:00Z",
                                                           "stats": {"n_running_trials": 0, "n_pending_trials": 0}})
        d = workspace.create(self.home, [r2.jobs], label="d")
        for ws in (self.a, self.b, d):
            workspace.load_jobs(ws, ws.roots)                                        # read once, as a page leaves them
        execution.EXECUTIONS[r2.id] = r2
        for state, finished, its_scans in (("running", None, 2), ("stopped", 1789773420.0, 1)):    # once ended, its end read once
            r2.state, r2.finished = state, finished
            with self.subTest(state), patch.object(workspace, "_signatures", wraps=workspace._signatures) as stated:
                for ws in (self.a, d, self.a, d):
                    workspace.load_jobs(ws, ws.roots, execution.run_ends())
                execution.deletion(["r1"], self.home, self.root)
                scans = [c.args[0] for c in stated.call_args_list]
                self.assertEqual((scans.count(mine), scans.count(its)), (0, its_scans))
        self.assertNotIn("run=", workspace.job_index(self.a)[mine]["head"])

    def test_only_a_run_folder_in_the_runs_root_is_deleted(self):
        outside = os.path.join(self.tmp, "outside"); _write_json(os.path.join(outside, execution.RECORD), {"plan": {}, "state": "done"})
        os.symlink(outside, os.path.join(self.root, "link"))
        os.makedirs(os.path.join(self.root, "bare"))                                # no record: not a run
        for name in ("../outside", "link", "bare", "", ".", "r1/jobs", os.path.join(self.tmp, "outside")):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "is not a run Nullius made"):
                execution.delete([name], self.home, self.root)
        self.assertTrue(os.path.isfile(os.path.join(outside, execution.RECORD)))

    def test_a_root_is_a_run_s_own_folder_only_inside_the_runs_root(self):
        outside = os.path.join(self.tmp, "outside"); _write_json(os.path.join(outside, execution.RECORD), {"plan": {}, "state": "done"})
        os.symlink(outside, os.path.join(self.root, "link"))                        # a link out of the runs root
        os.symlink(self.jobs, os.path.join(self.tmp, "alias"))                      # a link into it: the run it resolves to
        os.makedirs(os.path.join(self.jobs, "job-a", "deeper"), exist_ok=True)
        for path, name in ((self.jobs, "r1"), (os.path.dirname(self.jobs), "r1"), (os.path.join(self.tmp, "alias"), "r1"),
                           (self.root, None), (os.path.join(self.root, "link"), None), (outside, None),
                           (os.path.join(self.jobs, "job-a"), None), (os.path.join(self.tmp, "elsewhere"), None)):
            with self.subTest(path=path):
                self.assertEqual(execution.run_of(path, self.root), name)

    def test_the_host_copy_goes_when_asked(self):
        self.run_("far", host="ubuntu@10.0.0.4")
        calls = []
        execution.delete(["far"], self.home, self.root, copies={"ubuntu@10.0.0.4"}, run=lambda argv, timeout: calls.append(argv) or (0, ""))
        self.assertEqual(calls[0][-2:], ["ubuntu@10.0.0.4", 'rm -rf "$HOME/.nullius/runs/far"'])
        self.run_("far", host="ubuntu@10.0.0.4"); calls.clear()
        execution.delete(["far"], self.home, self.root, run=lambda argv, timeout: calls.append(argv) or (0, ""))
        self.assertEqual(calls, [])

    def test_a_host_that_does_not_answer_keeps_its_copy_and_says_so(self):
        self.run_("far", host="ubuntu@10.0.0.4")
        gone = execution.delete(["far"], self.home, self.root, copies={"ubuntu@10.0.0.4"},
                                run=lambda argv, timeout: (255, "ssh: connect to host 10.0.0.4: No route"))
        self.assertEqual(gone["kept"], ["the copy of far on ubuntu@10.0.0.4 stays: ssh: connect to host 10.0.0.4: No route"])
        self.assertFalse(os.path.exists(os.path.join(self.root, "far")))

    def test_a_run_refused_at_the_name_check_leaves_the_host_s_folder(self):
        self.run_("far", state="failed", host="ubuntu@10.0.0.4", step="name")          # that folder on the host is another run's
        self.assertEqual(execution.deletion(["far"], self.home, self.root)["hosts"], {})

    def test_a_run_that_never_had_the_host_s_folder_leaves_it(self):
        for name, fields in (("new", {"checked": False}), ("old", {})):              # failed before its name was checked there
            self.run_(name, state="failed", host="ubuntu@10.0.0.4", step="credentials")
            path = os.path.join(self.root, name, execution.RECORD)
            with open(path) as fh:
                rec = json.load(fh)
            _write_json(path, {**rec, **fields})
        self.assertEqual(execution.deletion(["new", "old"], self.home, self.root)["hosts"], {})

    def test_a_sharded_launch_goes_whole_each_copy_from_its_own_host(self):
        roots = [self.run_(f"s{i}", host=f"ubuntu@10.0.0.{3 + i}", job=f"L-shard-{i}of2") for i in (1, 2)]
        ws = workspace.create(self.home, roots, label="d"); workspace.load_jobs(ws, ws.roots)
        for i in (1, 2):
            store.save(ws.dir, f"L-shard-{i}of2", "t0", {"questions": "v", "answers": {"q": 1}})
        asked = execution.deletion(["s1", "s2"], self.home, self.root)
        self.assertEqual((asked["hosts"], asked["workspaces"]), ({"ubuntu@10.0.0.4": 1, "ubuntu@10.0.0.5": 1}, ["d"]))
        calls = []
        gone = execution.delete(["s1", "s2"], self.home, self.root, copies={"ubuntu@10.0.0.4", "ubuntu@10.0.0.5"},
                                run=lambda argv, timeout: calls.append(argv[-2:]) or (0, ""))
        self.assertEqual(calls, [["ubuntu@10.0.0.4", 'rm -rf "$HOME/.nullius/runs/s1"'], ["ubuntu@10.0.0.5", 'rm -rf "$HOME/.nullius/runs/s2"']])
        self.assertEqual((gone["stays"], gone["kept"]), ([], []))
        for name in ("s1", "s2"):
            self.assertFalse(os.path.exists(os.path.join(self.root, name)))
        self.assertEqual(workspace.load(self.home, "d").roots, [])                     # both runs left it, neither wrote it back
        self.assertEqual(store.job_dirs(ws.dir, ["L-shard-1of2", "L-shard-2of2"]), [])

    def test_a_folder_that_cannot_go_is_said_and_its_run_kept_whole(self):
        self.run_("s1", host="ubuntu@10.0.0.4"); self.run_("s2", host="ubuntu@10.0.0.5")
        real = execution._remove_run
        def remove(path):
            if os.path.basename(path) == "s2":
                raise PermissionError(13, "Permission denied", path)
            return real(path)
        calls = []
        with patch.object(execution, "_remove_run", remove):
            gone = execution.delete(["s1", "s2"], self.home, self.root, copies={"ubuntu@10.0.0.4", "ubuntu@10.0.0.5"},
                                    run=lambda argv, timeout: calls.append(argv[-2]) or (0, ""))
        s2 = os.path.realpath(os.path.join(self.root, "s2"))
        self.assertEqual((gone["stays"], gone["kept"]), (["s2"], [f"s2 stays in {s2}: Permission denied"]))
        self.assertEqual(calls, ["ubuntu@10.0.0.4"])                                     # s2's host copy stays with it
        self.assertFalse(os.path.exists(os.path.join(self.root, "s1"))); self.assertTrue(os.path.isdir(s2))

    def stays_listed_and_deletes_again(self, name, allow, kept):
        folder = os.path.join(self.root, name)
        self.assertEqual(execution.delete([name], self.home, self.root)["stays"], [name])
        self.assertEqual([k for k in kept if not os.path.exists(os.path.join(folder, k))], [])
        execution.EXECUTIONS.clear(); execution.restore(self.root)
        self.assertIn(name, [e.plan.name for e in execution.EXECUTIONS.values()])
        allow()
        self.assertEqual(execution.delete([name], self.home, self.root)["stays"], [])
        self.assertFalse(os.path.exists(folder))

    @unittest.skipIf(os.geteuid() == 0, "root removes a read-only folder's files")
    def test_a_removal_stopped_part_way_keeps_the_record_and_deletes_again(self):
        job = os.path.join("jobs", "job-a", "config.json")
        for i, locked in enumerate(("jobs", "", os.pardir)):                             # a file in its jobs, its folder, the runs root
            with self.subTest(locked=locked):
                name = f"p{i}"; self.run_(name)
                folder = os.path.realpath(os.path.join(self.root, name, locked))
                os.chmod(folder, 0o555)                                                  # as a root-owned container's output
                self.addCleanup(lambda f=folder: os.path.isdir(f) and os.chmod(f, 0o755))
                kept = [execution.RECORD] + ([] if locked == "jobs" else [job])          # a folder whose entries cannot go: nothing goes
                self.stays_listed_and_deletes_again(name, lambda: os.chmod(folder, 0o755), kept)

    def test_a_refused_sticky_removal_keeps_the_run_whole(self):
        folder = os.path.realpath(os.path.join(self.root, "r1"))
        whole = [os.path.relpath(os.path.join(d, f), folder) for d, _, fs in os.walk(folder) for f in fs]
        real, refusing = os.rmdir, [True]
        def rmdir(path, *a, **k):
            if refusing and path == folder:                                              # full or empty, as the kernel does under
                raise PermissionError(1, "Operation not permitted", path)               # a sticky runs root another user owns
            real(path, *a, **k)
        with patch.object(execution.os, "rmdir", rmdir):
            self.stays_listed_and_deletes_again("r1", refusing.clear, whole)

    def test_a_file_that_cannot_go_after_a_script_went_keeps_the_record_whole(self):
        parts = [{"id": i, "label": i, "script": f"printf '{i}\r{i}'"} for i in "abcdefgh"]   # a carriage return, kept as it is
        ex = execution.Execution(execution.Plan(name="p", script="printf 'p\rp'", parts=parts), root=self.root)
        ex.state = "done"; ex._save()
        folder = os.path.join(self.root, "p")
        with open(os.path.join(folder, "aux.sh"), "wb") as fh:
            fh.write("printf 'café\r'\n".encode("latin-1"))                             # not UTF-8
        scripts = {n: open(os.path.join(folder, n), "rb").read() for n in os.listdir(folder) if n.endswith(".sh")}
        real, gone, refusing = os.unlink, [], [True]
        def unlink(path, *a, **k):
            if refusing and any(n.endswith(".sh") for n in gone):
                raise PermissionError(13, "Permission denied", path)                  # the next file once a script went
            real(path, *a, **k); gone.append(os.path.basename(path))
        def allow():
            self.assertEqual({n: open(os.path.join(folder, n), "rb").read() for n in scripts}, scripts)   # as they were written
            refusing.clear()
        with patch.object(execution.os, "unlink", unlink), patch.object(execution.os, "remove", unlink):
            self.stays_listed_and_deletes_again("p", allow, [execution.PLAN, execution.RECORD, *scripts])

    def test_a_file_gone_since_the_listing_counts_as_removed(self):
        folder = os.path.dirname(self.jobs)
        saving = os.path.join(folder, ".0.part"); _write_json(saving, {})               # a save of the record, under way
        real = os.scandir
        def scandir(path=".", *a):
            listed = real(path, *a)
            if path != folder:
                return listed
            with listed:
                entries = list(listed)
            os.replace(saving, os.path.join(folder, execution.RECORD))                  # the save completes once the folder is listed
            return contextlib.nullcontext(entries)
        remove = execution._remove_run
        def removing(path):                                                             # the folder listed by the removal itself
            with patch.object(execution.os, "scandir", scandir):
                return remove(path)
        with patch.object(execution, "_remove_run", removing):
            self.assertEqual(execution.delete(["r1"], self.home, self.root)["stays"], [])
        self.assertFalse(os.path.exists(folder))


class RunSize(unittest.TestCase):
    setUp, run_ = RunDelete.setUp, RunDelete.run_

    def _grow(self):
        with open(os.path.join(self.jobs, "job-a", "tau3-bench__t0__abc", "result.json"), "a") as fh:
            fh.write(" " * 1000)

    def test_a_run_going_is_walked_at_each_ask_an_ended_one_once_it_moves_and_delete_always_afresh(self):
        ex = execution.Execution(execution.Plan(name="r1", script="true"), root=self.root, record={"state": "done"})
        first = execution.run_size(ex)
        self.assertEqual(first, execution.size_of(ex.dir))
        self._grow()                                            # deep in a trial: the listing keeps what it read
        self.assertEqual(execution.run_size(ex), first)
        self.assertEqual(execution.deletion(["r1"], self.home, self.root)["bytes"], first + 1000)
        _write_json(os.path.join(ex.dir, "nullius.log"), {})    # its folder moves: walked again
        self.assertEqual(execution.run_size(ex), execution.size_of(ex.dir))
        ex = execution.Execution(execution.Plan(name="r1", script="true"), root=self.root, record={"state": "running"})
        first = execution.run_size(ex)
        self._grow()                                            # still going: walked at each ask
        self.assertEqual(execution.run_size(ex), first + 1000)


class Owners(unittest.TestCase):
    def test_several_records_naming_a_job_give_it_the_newest_and_the_first_listed_of_a_tie(self):
        def rec(name, started, *jobs):
            plan = execution.Plan(name=name, script="true", jobs=[{"name": j} for j in jobs])
            return execution.Execution(plan, root=tempfile.gettempdir(), record={"id": name, "state": "done", "started": started})
        recs = [rec("old", 1, "a", "b"), rec("tie-1", 5, "b", "c"), rec("tie-2", 5, "b", "c"), rec("new", 9, "a"), rec("older", 3, "a", "c")]
        with patch.dict(execution.EXECUTIONS, {e.id: e for e in recs}, clear=True):
            owner = execution.owners()
            for job in "abcd":
                found = [e for e in recs if any(j["name"] == job for j in e.plan.jobs)]
                before = max(found, key=lambda e: e.started) if found else None     # Reference scan: once per job.
                self.assertIs(owner.get(job), before)
                self.assertIs(execution.writing(execution.writers().get(job, ()), job), before)
        self.assertEqual({j: e.id for j, e in owner.items()}, {"a": "new", "b": "tie-1", "c": "tie-1"})


class SizeOf(unittest.TestCase):
    def test_a_file_gone_since_the_walk_counts_nothing(self):
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d)
        for name, data in (("run.json", b"{}"), ("run.json.tmp", b"12345")):
            with open(os.path.join(d, name), "wb") as fh:
                fh.write(data)
        real = os.walk
        def walk(path):                                         # the run replaces its record between the listing and the stat
            for entry in real(path):
                os.remove(os.path.join(d, "run.json.tmp"))
                yield entry
        with patch.object(execution.os, "walk", walk):
            self.assertEqual(execution.size_of(d), 2)


if __name__ == "__main__":
    unittest.main()
