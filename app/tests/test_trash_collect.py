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
        _write_json(os.path.join(self.data, execution.PUBLISHERS), {"version": 1, "roots": [self.root]})   # the one runs folder of the profile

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
        owners = {os.path.relpath(src, ws.dir): [os.path.relpath(d, self.data) if isinstance(d, str) else None for d in dests]
                  for src, dests in store.owners(ws).items()}     # who claimed each older file, as its Delete found them
        payload = {"prefix": ws.dir, "roots": workspace.walked(ws), "owners": owners}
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

    def test_a_merge_does_not_wait_past_its_deadline_for_the_list_of_folders(self):
        uid = "6f0f3a52-5c1e-4d39-9a2b-6a4c1f0e7d21"               # a folder the list would note
        path, start = os.path.join(self.data, "judgements", uid, "t0.json"), time.monotonic()
        os.makedirs(os.path.join(self.data, "judgements"))
        waited = threading.Thread(target=store.merge_held, args=(path, [{Q.VERSION: rec("older")}], start + 0.1), daemon=True)
        with ondisk.locked(os.path.join(self.data, "judgements", store.CURRENT + ".lock")):
            waited.start()
            waited.join(3)
            self.assertFalse(waited.is_alive())                    # the note is skipped, the merge made
        self.assertEqual((self.shown(uid), time.monotonic() - start < 3), (["older"], True))


class Run(Case):
    def world(self, host=None):
        """r1, deleted, held by workspaces a (with r0) and b, each with an older record of its
        job; c never held it. Its job is judged in the user's store."""
        super().world()
        self.jobs, self.job = self.run_("r1")
        self.others, _ = self.run_("r0", "job-b")
        self.a = workspace.create(self.home, [self.jobs, self.others], label="a")
        self.b = workspace.create(self.home, [self.jobs], label="b")
        self.c = workspace.create(self.home, [self.others], label="c")
        for ws in (self.a, self.b, self.c):
            workspace.load_jobs(ws, ws.roots)                      # parsed, as a page leaves them
            for job in ("job-a", "job-b"):
                store.save(ws.dir, job, TRIAL, rec(f"{ws.name} {job}", f"2026-01-0{'abc'.index(ws.name) + 1}T00:00:00Z"))
        self.u = self.uid(self.job)
        store.save(self.data, self.u, TRIAL, rec("mine", "2026-02-01T00:00:00Z"))
        store.save(self.data, self.u, TRIAL, rec("mine"), lane="llm")
        self.judged = store.job_dirs(self.data, [self.u])
        self.entry = self.trash_run("r1", host=host, spaces=(self.a, self.b))

    def collect(self, **kw):
        return trash.collect(execution.TRASHED, **kw)

    def twin(self, name="r2"):
        """Another run holding a copy of the job: its judgements are not the deleted run's alone."""
        jobs, job = self.run_(name)
        self.assertEqual(self.uid(job), self.u)
        return jobs

    def cleaned(self, kept=False, entry=False):
        """What a finished cleanup leaves, whatever stopped it on the way."""
        self.assertEqual(os.path.lexists(self.entry), entry)
        a, b, c = (workspace.load(self.home, n) for n in "abc")
        self.assertEqual((a.roots, b.roots, c.roots), ([self.others], [], [self.others]))
        for ws in (a, b):
            self.assertNotIn(self.job, workspace.job_index(ws))
            self.assertEqual(store.job_dirs(ws.dir, ["job-a"]), [])            # handed over
            self.assertEqual(len(store.job_dirs(ws.dir, ["job-b"])), 1)        # another run's stay
        self.assertEqual(len(store.job_dirs(c.dir, ["job-a"])), 1)             # c never held the run
        self.assertEqual(store.job_dirs(self.data, [self.u]), self.judged if kept else [])
        if kept:
            self.assertEqual(self.shown(self.u), ["a job-a", "b job-a", "mine"])   # no record lost on the way

    def test_it_detaches_hands_over_removes_then_frees_the_bytes(self):
        self.assertEqual(self.collect(), [{"entry": f"r1.{T1}", "done": True, "step": None, "reason": "", "kept": []}])
        self.cleaned()
        self.assertEqual(sorted(os.listdir(self.root)), [".trash", "r0"])

    def test_a_copy_of_a_job_keeps_its_judgements_with_the_older_ones(self):
        self.twin()
        self.assertEqual(self.collect()[0]["kept"], [])            # a copy is found: nothing to explain
        self.cleaned(kept=True)

    def test_a_run_saved_before_generations_is_proved_by_its_folder(self):
        self.run_("old", id="20260101-000000", started=1.5)
        entry = self.trash_run("old", token=T2)
        self.assertEqual(set(trash.read("run", f"old.{T2}")[1]["subject"]), {"id", "started", "device", "inode"})
        shutil.copytree(entry, entry + ".copy")                    # the same record in another folder is not it
        os.rename(entry, entry + ".away"); os.rename(entry + ".copy", entry)
        self.assertEqual(self.collect(only=T2), [{"entry": f"old.{T2}", "done": False, "step": None, "reason": trash.UNPROVED, "kept": []}])
        os.rename(entry, entry + ".copy"); os.rename(entry + ".away", entry)
        self.assertTrue(self.collect(only=T2)[0]["done"])

    def test_a_kill_at_any_write_of_the_intent_is_resumed(self):
        for at, when in (*((at, when) for at in (1, 2, 3, 4) for when in ("before", "after")), (0, "last")):   # detach, evidence, judgements, bytes
            for kept in (False, True):
                with self.subTest(at=at, when=when, kept=kept):
                    self.world()
                    if kept:
                        self.twin()
                    self.assertEqual(killed(self.env, "nullius.execution.TRASHED", at, when), 9)
                    self.assertEqual([r["done"] for r in self.collect()], [True])
                    self.cleaned(kept)

    def test_a_step_stopped_part_way_is_done_again(self):
        stops = {"detach": (workspace, "_update_index", ""), "evidence": (os, "unlink", os.path.join("ws", "a", "judgements")),
                 "judgements": (store, "remove_held", ""), "judgements, one gone": (store, "remove_held", "")}
        for step, (where, name, at) in stops.items():
            for kept in (False, True):
                with self.subTest(step=step, kept=kept):
                    self.world()
                    if kept:
                        self.twin()
                    real, calls = getattr(where, name), []

                    def stop(*args, **kw):                         # as a kill: nothing after it runs, nothing is recorded
                        calls.extend([args] if at in str(args[0]) else [])
                        if not calls or step.endswith("one gone") and len(calls) == 1:
                            return real(*args, **kw)
                        raise KeyboardInterrupt
                    with patch.object(where, name, stop):
                        if kept and step.startswith("judgements"):
                            self.collect()                         # nothing of them to remove: not reached
                        else:
                            with self.assertRaises(KeyboardInterrupt):
                                self.collect()
                            self.assertTrue(os.path.isdir(os.path.join(self.entry, "jobs", "job-a")))
                            if step == "evidence":         # merged, its source not yet removed: no last copy went
                                self.assertEqual(self.shown(self.u), ["a job-a", "mine"])
                                self.assertEqual(len(store.job_dirs(self.a.dir, ["job-a"])), 1)
                    self.collect()
                    self.cleaned(kept)

    def test_a_copy_that_appears_after_the_scan_keeps_the_judgements(self):
        seen = execution._seen

        def then_a_copy_lands(*args):
            try:
                return seen(*args)
            finally:
                self.twin()
        with patch.object(execution, "_seen", then_a_copy_lands):
            [found] = self.collect()
        self.assertEqual((found["done"], found["kept"]), (True, [f"Judgements kept because {self.root} changed during cleanup"]))
        self.cleaned(kept=True)

    def test_judgements_are_kept_whenever_the_jobs_are_not_proved_the_runs_alone(self):
        def outside():
            away = os.path.join(self.tmp, "elsewhere"); _job_dir(away, "job-z")
            workspace.add_roots(self.c, [away])
            return f"{away}, a root of workspace c, is written outside this Nullius"

        def alive():
            self.run_("r5", "job-z", state="running")
            return "r5 may still write its jobs"

        def reserved():
            self.run_("r5", "job-z")
            open(os.path.join(self.root, "r5", execution.RESERVED), "w").close()
            return "r5 may still write its jobs"

        def pending():
            _write_json(os.path.join(self.root, "r5", "jobs", "job-z", "config.json"), {"job_name": "job-z", "agents": []})   # preparing: whose it will be is unknown
            return "a job has no identity yet"

        def unread():
            self.c.roots = [self.others, 1]; workspace.save(self.c)   # what it holds is unknown
            return "workspace c cannot be read"

        def missing():
            gone = os.path.join(self.root, "r7", "jobs")
            workspace.create(self.home, [gone], label="d")
            return f"{gone}, a root of workspace d, cannot be found"

        def unrecorded():
            os.unlink(os.path.join(self.data, execution.PUBLISHERS))
            return "the runs folders of this profile are not recorded, and one may hold a copy"

        def another_ui():                                          # a second web UI of the profile, on a runs folder of its own
            _write_json(os.path.join(self.data, execution.PUBLISHERS), {"version": 1, "roots": [self.root, os.path.join(self.tmp, "runs2")]})
            return "another runs folder of this profile may hold a copy"

        def late():
            patcher = patch.object(execution, "_changed", lambda *args: time.sleep(0.01) or ""); patcher.start(); self.addCleanup(patcher.stop)
            patcher = patch.object(ondisk, "deadline", lambda: time.monotonic() + 0.005); patcher.start(); self.addCleanup(patcher.stop)
            return "it could not be checked in time"
        for make in (outside, alive, reserved, pending, unread, missing, unrecorded, another_ui, late):
            with self.subTest(make.__name__):
                self.world()
                why = make()
                [found] = self.collect()
                self.assertEqual((found["done"], found["kept"]), (True, [f"Judgements kept because {why}"]))
                self.assertEqual(store.job_dirs(self.data, [self.u]), self.judged)
                self.assertFalse(os.path.lexists(self.entry))      # its bytes go all the same

    def test_no_folder_is_walked_or_parsed_under_the_profile_lock(self):
        self.twin()
        held, seen = [], []

        def probed(real):
            def call(*args, **kw):
                seen.append(real.__name__)
                try:
                    with ondisk.locked(paths.profile_lock(), time.monotonic()):
                        pass                                       # had at once: nobody holds it
                except ondisk.Busy:
                    held.append(real.__name__)
                return real(*args, **kw)
            return call
        with patch.object(os, "walk", probed(os.walk)), patch.object(parse, "parse_job", probed(parse.parse_job)), \
                patch.object(parse, "find_job_dirs", probed(parse.find_job_dirs)):
            self.assertTrue(self.collect()[0]["done"])
        self.assertEqual((held, {"parse_job", "find_job_dirs"} <= set(seen)), ([], True))

    def test_a_busy_profile_leaves_the_step_pending_and_nothing_changed(self):
        whole = tree(self.home)
        with ondisk.locked(paths.profile_lock()), patch.object(ondisk, "deadline", time.monotonic):
            [found] = self.collect()
        self.assertEqual((found["done"], found["step"], found["reason"]), (False, "detach", trash.BUSY))
        intent = trash.read("run", f"r1.{T1}")[1]
        self.assertEqual((intent["steps"], intent["pending"]["step"], intent["pending"]["reason"]), ({}, "detach", trash.BUSY))
        self.assertEqual((tree(self.home), store.job_dirs(self.data, [self.u])), (whole, self.judged))
        self.collect()
        self.cleaned()

    def test_a_run_made_under_the_name_since_keeps_its_roots(self):
        self.run_("r1")                                            # no barrier held the name: its roots read the same
        [found] = self.collect()
        self.assertEqual((found["done"], found["step"]), (False, "detach"))
        self.assertIn("is there again", found["reason"])
        self.assertEqual(workspace.load(self.home, "b").roots, [self.jobs])
        self.assertEqual(store.job_dirs(self.data, [self.u]), self.judged)
        self.assertTrue(os.path.isdir(os.path.join(self.entry, "jobs", "job-a")))

    def test_a_workspace_that_cannot_be_told_leaves_the_detach_pending(self):
        path = os.path.join(self.c.dir, "workspace.json")
        with open(path) as f:
            raw = f.read()
        with open(path, "w") as f:
            f.write("{")                                           # may be one that held the run
        [found] = self.collect()
        self.assertEqual((found["done"], found["step"], found["reason"]), (False, "detach", f"{self.c.dir} cannot be read"))
        self.assertEqual(workspace.load(self.home, "b").roots, [self.jobs])
        with open(path, "w") as f:
            f.write(raw)
        self.collect()
        self.cleaned()

    def test_a_record_saved_or_a_source_changed_meanwhile_is_never_lost(self):
        self.twin()
        hand_over, older = store.hand_over, os.path.join(self.a.dir, "judgements", "job-a", TRIAL + ".json")

        def meanwhile(base, jobs, folders, into, lock, still):
            def then():                                            # after the copy was read, before it is merged
                if base == self.a.dir and not os.path.exists(os.path.join(self.tmp, "once")):
                    open(os.path.join(self.tmp, "once"), "w").close()
                    store.save(self.data, self.u, TRIAL, rec("saved meanwhile", "2026-03-01T00:00:00Z"))
                    _write_json(older, {Q.VERSION: rec("changed meanwhile", "2026-03-02T00:00:00Z")})
                return still()
            return hand_over(base, jobs, folders, into, lock, then)
        with patch.object(store, "hand_over", meanwhile):
            [found] = self.collect()
            self.assertEqual((found["done"], found["step"]), (False, "evidence"))
            self.assertIn("as it was read", found["reason"])
            with open(older) as f:
                self.assertIn("changed meanwhile", f.read())       # left whole, nothing of it merged
            self.assertEqual(self.shown(self.u), ["saved meanwhile"])
            self.assertTrue(os.path.isdir(os.path.join(self.entry, "jobs")))     # no byte before its evidence
            self.collect()
        self.assertFalse(os.path.lexists(self.entry))
        self.assertEqual(self.shown(self.u), ["b job-a", "changed meanwhile", "saved meanwhile"])

    def test_a_folder_holding_more_than_was_read_is_left_whole_and_pending(self):
        self.twin()
        folder = os.path.join(self.a.dir, "judgements", "job-a")
        def text(path, what="{"):
            with open(path, "w") as f:
                f.write(what)
        made = {"damaged.json": text, "note.txt": text, "nested": lambda p: _write_json(os.path.join(p, TRIAL + ".json"), {Q.VERSION: rec("nested")})}
        for name, make in made.items():
            with self.subTest(name):
                make(os.path.join(folder, name))
                whole = tree(folder)
                [found] = self.collect()
                self.assertEqual((found["done"], found["step"]), (False, "evidence"))
                self.assertIn(os.path.join(folder, name), found["reason"])
                self.assertEqual((tree(folder), "a job-a" in self.shown(self.u)), (whole, False))
                shutil.rmtree(os.path.join(folder, name)) if name == "nested" else os.unlink(os.path.join(folder, name))
        self.assertTrue(self.collect()[0]["done"])
        self.cleaned(kept=True)

    def detached(self):
        """Its roots gone from the workspaces, its older judgements not yet handed over."""
        with patch.object(store, "hand_over", side_effect=trash.Pending("later")):
            self.assertEqual(self.collect()[0]["step"], "evidence")
        return workspace.load(self.home, "a")

    def test_a_renamed_workspace_hands_its_older_records_over(self):
        self.twin()
        workspace.rename(self.home, self.detached(), "elsewhere")
        self.assertTrue(self.collect()[0]["done"])
        self.assertEqual(self.shown(self.u), ["a job-a", "b job-a", "mine"])

    def test_a_workspace_in_the_trash_is_read_by_its_own_cleanup_alone(self):
        for valid in (True, False):
            with self.subTest(valid=valid):
                self.world()
                self.twin()
                held = self.trash_workspace(self.detached())
                if not valid:                                      # written by a later Nullius: nobody here acts on it
                    _write_json(os.path.join(held, trash.INTENT), {**ondisk.read_record(os.path.join(held, trash.INTENT)), "version": 2})
                whole = tree(held)
                [found] = self.collect()
                self.assertEqual((found["done"], found["step"], tree(held)), (False, "evidence", whole))
                self.assertEqual((self.shown(self.u), trash.collect(workspace.TRASHED)[0]["done"]), (["mine"], valid))
                [found] = self.collect()
                self.assertEqual(found["done"], valid)
                if valid:                                          # deleted: its archive keeps them whole, unattributed
                    archive = os.path.join(self.data, workspace.ARCHIVE, os.path.basename(held))
                    self.assertEqual(found["kept"], [f"Older judgements of the jobs of r1 stay in {archive}"])
                    self.assertEqual(sorted(os.listdir(os.path.join(archive, "judgements"))), ["job-a", "job-b"])
                    self.assertEqual(self.shown(self.u), ["b job-a", "mine"])

    def test_a_job_of_the_same_name_that_joined_since_leaves_the_older_records_where_they_are(self):
        self.twin()
        a = self.detached()
        again = _job_dir(os.path.join(self.root, "r3", "jobs"), "job-a")           # the name, another job
        _write_json(os.path.join(again, "config.json"), {"job_name": "another", "agents": [{"name": "b", "model_name": "m"}]})
        self.assertNotEqual(self.uid(again), self.u)
        workspace.add_roots(a, [os.path.dirname(again)])
        whole = tree(os.path.join(a.dir, "judgements"))
        [found] = self.collect()
        self.assertEqual((found["done"], found["step"]), (False, "evidence"))
        self.assertIn("has the name of one of r1", found["reason"])
        self.assertEqual((tree(os.path.join(a.dir, "judgements")), self.shown(self.uid(again))), (whole, []))

    def test_a_workspace_that_moves_as_it_is_read_is_checked_all_the_same(self):
        self.twin()
        a, places = self.detached(), store._places

        def moved(base, *args):
            if os.path.isdir(self.a.dir):
                workspace.rename(self.home, a, "elsewhere")        # between its lookup and its read: nothing is found there
            return places(base, *args)
        with patch.object(store, "_places", moved):
            [found] = self.collect()
        self.assertEqual((found["done"], found["step"]), (False, "evidence"))
        self.assertTrue(self.collect()[0]["done"])
        self.assertEqual(self.shown(self.u), ["a job-a", "b job-a", "mine"])

    def test_what_tells_a_copy_is_read_once_and_read_again_under_the_locks(self):
        def first_jobs():                                          # a run listed without jobs gets its first
            shutil.copytree(os.path.join(self.entry, "jobs", "job-a"), os.path.join(self.root, "r3", "jobs", "job-a"))
            return f"{os.path.join(self.root, 'r3', 'jobs')} changed during cleanup"

        def in_place():                                            # a job there becomes another, its folder's name the same
            _write_json(os.path.join(self.others, "job-b", "config.json"), {"job_name": "another", "agents": [{"name": "b", "model_name": "m"}]})
            return f"{os.path.join(self.others, 'job-b')} changed during cleanup"
        for make in (first_jobs, in_place):
            with self.subTest(make.__name__):
                self.world()
                _write_json(os.path.join(self.root, "r3", execution.RECORD), {"state": "done", "generation": "g3"})
                seen, why = execution._seen, []

                def then(*args):
                    try:
                        return seen(*args)
                    finally:
                        why.append(make())
                with patch.object(execution, "_seen", then):
                    [found] = self.collect()
                self.assertEqual((found["done"], found["kept"]), (True, [f"Judgements kept because {why[0]}"]))
                self.assertEqual(store.job_dirs(self.data, [self.u]), self.judged)
        listed, real = [], os.listdir
        with patch.object(os, "listdir", lambda path=".": listed.append(path) or real(path)):
            execution._seen(self.home, self.root)
        self.assertEqual(listed.count(self.root), 1)               # one listing names the runs scanned and those read again

    def test_a_lane_that_appears_under_the_locks_goes_with_the_others(self):
        shutil.rmtree(os.path.join(self.data, "judgements-llm"))
        changed = execution._changed

        def then(*args):
            store.save(self.data, self.u, TRIAL, rec("late"), lane="llm")
            return changed(*args)
        with patch.object(execution, "_changed", then):
            self.assertTrue(self.collect()[0]["done"])
        self.assertEqual(store.job_dirs(self.data, [self.u]), [])

    def test_a_payload_that_names_what_is_not_the_run_s_is_not_acted_on(self):
        away = os.path.join(self.tmp, "offline", "jobs")           # nobody's to detach
        workspace.add_roots(self.c, [away])
        intent = trash.read("run", f"r1.{T1}")[1]
        held, job = intent["payload"]["workspaces"][0], intent["payload"]["jobs"][self.job]
        bad = {"a root elsewhere": {"workspaces": [{**held, "identity": identity.workspace(self.c.dir), "roots": [away]}]},
               "a job elsewhere": {"jobs": {os.path.join(away, "job-a"): job}, "workspaces": []},
               "no identity": {"jobs": {self.job: {"uid": "../../judgements", "source": "derived"}}},
               "a pending job with one": {"jobs": {self.job: {**job, "source": "pending"}}},
               "a job no run names": {"workspaces": [{**held, "jobs": [os.path.join(self.jobs, "job-z")]}]}}
        for name, change in bad.items():
            with self.subTest(name):
                _write_json(os.path.join(self.entry, trash.INTENT), {**intent, "payload": {**intent["payload"], **change}})
                whole = {k: v for k, v in tree(self.tmp).items() if not k.endswith(trash.LOCK)}
                self.assertEqual(self.collect(), [{"entry": f"r1.{T1}", "done": False, "step": None, "reason": trash.DAMAGED, "kept": []}])
                self.assertEqual({k: v for k, v in tree(self.tmp).items() if not k.endswith(trash.LOCK)}, whole)

    def test_what_cannot_be_read_is_not_taken_for_gone(self):
        def unsearchable_workspace():
            os.chmod(self.b.dir, 0); self.addCleanup(os.chmod, self.b.dir, 0o700)
            return lambda: os.chmod(self.b.dir, 0o700)

        def unsearchable_run():                                    # one made under the name since
            os.mkdir(os.path.join(self.root, "r1"), 0)
            return lambda: os.rmdir(os.path.join(self.root, "r1"))

        def damaged_state():
            with open(os.path.join(self.b.dir, "state.json"), "w") as f:
                f.write("{")
            return lambda: workspace.save(self.b)

        def refused_parse():
            patcher = patch.object(workspace.os, "remove", side_effect=PermissionError(13, "Permission denied", "parse")); patcher.start()
            return patcher.stop
        for make in (unsearchable_workspace, unsearchable_run, damaged_state, refused_parse):
            with self.subTest(make.__name__):
                self.world()
                if os.geteuid() == 0 and make.__name__.startswith("unsearchable"):
                    continue                                       # root searches a folder of mode 0
                repair = make()
                [found] = self.collect()
                self.assertEqual((found["done"], found["step"]), (False, "detach"), found)
                if make is damaged_state:                          # never written again from what could be read of it
                    self.assertEqual(os.path.getsize(os.path.join(self.b.dir, "state.json")), 1)
                if make is refused_parse:
                    self.assertIn(self.job, workspace.job_index(workspace.load(self.home, "a")))
                repair()
                self.assertEqual(workspace.load(self.home, "b").roots, [self.jobs])
                self.assertEqual(store.job_dirs(self.data, [self.u]), self.judged)
                self.assertTrue(self.collect()[0]["done"])
                self.cleaned()

    def test_a_host_copy_is_never_removed_and_keeps_the_entry_pending(self):
        self.world(host="gpu-1")
        with patch.object(execution, "subprocess_run") as ran, patch.object(execution.subprocess, "run") as raw:
            for _ in range(2):
                [found] = self.collect()
                self.assertEqual((found["done"], found["step"], found["reason"]), (False, "host", "The copy of r1 on gpu-1 stays: remove it there."))
        self.assertFalse(ran.called or raw.called)                 # no command is sent to it
        self.assertEqual(os.listdir(self.entry), [trash.INTENT])   # local cleanup is finished without it
        self.assertEqual(list(trash.read("run", f"r1.{T1}")[1]["steps"]), ["detach", "evidence", "judgements", "bytes"])
        self.cleaned(entry=True)

    def test_another_profile_on_the_same_roots_cleans_nothing(self):
        far, whole = {**self.env, "NULLIUS_HOME": os.path.join(self.tmp, "far")}, tree(self.tmp)
        os.makedirs(paths.data_dir(far))
        self.assertEqual(trash.collect(execution.TRASHED, env=far),
                         [{"entry": f"r1.{T1}", "done": False, "step": None, "reason": trash.FOREIGN, "kept": []}])
        self.assertEqual({k: v for k, v in tree(self.tmp).items() if not k.startswith("far") and not k.endswith(trash.LOCK)}, whole)


class Workspaces(Case):
    def world(self):
        """w, deleted: it read a run's jobs and a conversion kept in its ``imported/``, and kept
        records from before for both, for a job it no longer reaches, and a failure analysis."""
        super().world()
        self.jobs, self.job = self.run_("r0")
        self.ws = workspace.create(self.home, [self.jobs], label="w")
        self.kept = _job_dir(self.ws.imports_dir, "atif__x")
        self.ws.job_roots = [self.ws.imports_dir]; workspace.save(self.ws)
        failure_analysis.update(self.kept, lambda a: a.set_label("t0", "agent", by="me"))
        for job in ("job-a", "atif__x", "job-gone"):
            store.save(self.ws.dir, job, TRIAL, rec(job))
        self.uids = self.uid(self.job), self.uid(self.kept)
        os.makedirs(os.path.dirname(store._marker(self.ws.dir, self.data)))
        open(store._marker(self.ws.dir, self.data), "w").close()
        self.before, self.subject = tree(self.ws.dir), identity.workspace(self.ws.dir)
        self.entry = self.trash_workspace(self.ws)
        self.archive = os.path.join(self.data, workspace.ARCHIVE, f"w.{T2}")

    def collect(self, **kw):
        return trash.collect(workspace.TRASHED, **kw)

    def cleaned(self):
        self.assertFalse(os.path.lexists(self.entry))
        self.assertEqual([self.shown(u) for u in self.uids], [["job-a"], ["atif__x"]])     # each under the one job that owns it
        kept = tree(self.archive)
        self.assertEqual(json.loads(kept.pop(workspace.KEPT_OF)), self.subject)   # whose they were
        analysis = os.path.join("imported", "atif__x", failure_analysis.FILE)
        self.assertEqual(kept, {k: v for k, v in self.before.items() if k.startswith(("judgements", analysis)) or k in (".", "imported", "imported/atif__x")})
        self.assertEqual(os.listdir(os.path.join(self.data, "judgements", store.MOVED)), [])
        self.assertTrue(os.path.isdir(self.job))                   # the roots it read are not its own

    def test_it_keeps_its_judgements_archives_them_whole_then_frees_the_bytes(self):
        self.assertEqual(self.collect(), [{"entry": f"w.{T2}", "done": True, "step": None, "reason": "", "kept": []}])
        self.cleaned()

    def test_a_kill_at_any_write_of_the_intent_is_resumed(self):
        for at, when in (*((at, when) for at in (1, 2, 3, 4) for when in ("before", "after")), (0, "last")):   # evidence, archive, marker, bytes
            with self.subTest(at=at, when=when):
                self.world()
                self.assertEqual(killed(self.env, "nullius.workspace.TRASHED", at, when), 9)
                self.assertEqual([r["done"] for r in self.collect()], [True])
                self.cleaned()

    def test_a_step_stopped_part_way_is_done_again(self):
        stops = ((store, "merge_held", "judgements", 2), (ondisk, "write_whole", workspace.ARCHIVE, 2),
                 (os, "unlink", os.path.join(".trash", "workspace"), 2), (os, "remove", store.MOVED, 1))
        for where, name, at, nth in stops:                         # the *nth* call on a path holding *at*
            with self.subTest(name):
                self.world()
                real, calls = getattr(where, name), []

                def stop(path, *args, **kw):                       # as a kill: nothing after it runs, nothing is recorded
                    calls.extend([path] if at in path else [])
                    if at in path and len(calls) == nth:
                        raise KeyboardInterrupt
                    return real(path, *args, **kw)
                with patch.object(where, name, stop), self.assertRaises(KeyboardInterrupt):
                    self.collect()
                gone = os.path.join("judgements", "job-gone", TRIAL + ".json")
                if name != "unlink":                               # stopped among the removals: some are left
                    self.assertEqual(os.path.isfile(os.path.join(self.entry, gone)), name in ("merge_held", "write_whole"))
                self.assertEqual(os.path.isfile(os.path.join(self.archive, gone)), name in ("unlink", "remove"))   # in one or the other, the archive whole or not there
                self.assertEqual(workspace.located(self.subject)["archive"], [self.archive] if name in ("unlink", "remove") else [])
                self.collect()
                self.cleaned()

    def test_its_imports_are_read_where_they_are_now_never_under_its_old_name(self):
        other = workspace.create(self.home, [], label="w")         # the name is taken again at once
        self.assertEqual(other.dir, self.ws.dir)
        again = _job_dir(other.imports_dir, "atif__x")
        _write_json(os.path.join(again, "config.json"), {"job_name": "another", "agents": [{"name": "b", "model_name": "m"}]})
        self.assertNotEqual(self.uid(again), self.uids[1])
        whole = tree(other.dir)
        self.collect()
        self.assertEqual((self.shown(self.uids[1]), self.shown(self.uid(again))), (["atif__x"], []))
        self.assertEqual(tree(other.dir), whole)

    def test_a_root_that_cannot_be_read_or_a_rename_not_finished_leaves_it_whole(self):
        os.rename(os.path.join(self.root, "r0"), os.path.join(self.root, "away"))
        whole = tree(self.entry)
        [found] = self.collect()
        self.assertEqual((found["done"], found["step"], found["reason"]),
                         (False, "evidence", f"{self.jobs}, a root of w, cannot be read, so its judgements cannot be kept"))
        os.rename(os.path.join(self.root, "away"), os.path.join(self.root, "r0"))
        _write_json(os.path.join(self.entry, "rename.json"), {"version": 1})
        [found] = self.collect()
        self.assertEqual((found["done"], found["step"], found["reason"]), (False, "evidence", "its rename was not finished"))
        os.unlink(os.path.join(self.entry, "rename.json"))
        self.assertEqual({k: v for k, v in tree(self.entry).items() if k != trash.INTENT}, {k: v for k, v in whole.items() if k != trash.INTENT})
        self.assertFalse(os.path.exists(self.archive))
        self.collect()
        self.cleaned()

    def test_a_verdict_saved_after_the_copy_was_read_is_not_lost(self):
        kept, source = workspace._to_keep, os.path.join(self.entry, "judgements", "job-gone", TRIAL + ".json")
        added = os.path.join(self.entry, "judgements", "job-late", TRIAL + ".json")
        for late in (lambda: _write_json(source, {Q.VERSION: rec("newer")}), lambda: _write_json(added, {Q.VERSION: rec("added")})):
            calls = []

            def then(path):                                        # read with nothing held, then again under the profile lock
                calls.append(path)
                if len(calls) == 2:
                    late()
                return kept(path)
            with patch.object(workspace, "_to_keep", then):
                [found] = self.collect()
            self.assertEqual((found["done"], found["step"]), (False, "archive"))
            self.assertIn("changed during cleanup", found["reason"])
            self.assertEqual((os.path.exists(self.archive), os.path.isfile(source)), (False, True))   # nothing published, nothing removed
        self.assertTrue(self.collect()[0]["done"])
        with open(os.path.join(self.archive, "judgements", "job-gone", TRIAL + ".json")) as f:
            self.assertIn("newer", f.read())
        self.assertTrue(os.path.isfile(os.path.join(self.archive, "judgements", "job-late", TRIAL + ".json")))

    def test_a_job_made_since_under_a_name_it_read_owns_none_of_its_records(self):
        _write_json(os.path.join(self.job, "config.json"), {"job_name": "another", "agents": [{"name": "b", "model_name": "m"}]})
        self.assertNotEqual(self.uid(self.job), self.uids[0])      # the root it read, the job's name, another job
        self.collect()
        self.assertEqual((self.shown(self.uids[0]), self.shown(self.uid(self.job))), (["job-a"], []))

    def test_bookkeeping_that_would_skip_a_step_or_name_another_folder_is_not_acted_on(self):
        intent, path = trash.read("workspace", f"w.{T2}")[1], os.path.join(self.entry, trash.INTENT)
        bad = {"a later step alone": {"steps": {"archive": intent["written"]}},
               "another folder": {"payload": {**intent["payload"], "prefix": os.path.join(self.home, "other")}},
               "a file outside its store": {"payload": {**intent["payload"], "owners": {"../x/y.json": ["judgements/u/t.json"]}}},
               "a place outside the store": {"payload": {**intent["payload"], "owners": {"judgements/job-a/t.json": ["../u/t.json"]}}}}
        for name, change in bad.items():
            with self.subTest(name):
                _write_json(path, {**intent, **change})
                whole = tree(self.entry)
                self.assertEqual(self.collect(), [{"entry": f"w.{T2}", "done": False, "step": None, "reason": trash.DAMAGED, "kept": []}])
                self.assertEqual((tree(self.entry), os.path.exists(self.archive)), (whole, False))

    def test_a_root_that_cannot_be_read_holds_it_even_with_no_judgement_folder(self):
        for lane in store.ROOTS.values():
            shutil.rmtree(os.path.join(self.entry, lane), True)    # only the failure analysis of an import
        os.rename(os.path.join(self.root, "r0"), os.path.join(self.root, "away"))
        [found] = self.collect()
        self.assertEqual((found["done"], found["step"], os.path.exists(self.archive)), (False, "evidence", False))

    def test_a_copy_of_its_record_elsewhere_is_not_it(self):
        shutil.copytree(self.entry, self.entry + ".copy")
        os.rename(self.entry, os.path.join(self.tmp, "away")); os.rename(self.entry + ".copy", self.entry)
        whole = tree(self.entry)
        self.assertEqual(self.collect(), [{"entry": f"w.{T2}", "done": False, "step": None, "reason": trash.UNPROVED, "kept": []}])
        self.assertEqual(tree(self.entry), whole)


if __name__ == "__main__":
    unittest.main()
