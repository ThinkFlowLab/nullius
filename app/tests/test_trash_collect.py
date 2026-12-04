"""Cleaning the trash entry of a deleted run (``execution.TRASHED``) or workspace
(``workspace.TRASHED``): on entries made by hand as a Delete will leave them, stopped at
every step and taken up again, and the form of ``forget`` a step uses under the profile lock."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import time
import uuid
import unittest
from unittest.mock import patch

from nullius import execution, identity, ondisk, paths, trash, workspace
from nullius.judge import questions as Q, store
from nullius.runs import failure_analysis, parse, uid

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
            {"identity": identity.workspace(ws.dir), "roots": [jobs], "jobs": dirs} for ws in spaces]}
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


KEPT = [workspace.UNSUPPORTED]


def stopped(where, name, at, nth):
    """*where.name* raising, as a kill would end it, at its *nth* call on a path holding *at*."""
    real, calls = getattr(where, name), []

    def stop(path, *args, **kw):
        calls.extend([path] if at in str(path) else [])
        if at in str(path) and len(calls) == nth:
            raise KeyboardInterrupt
        return real(path, *args, **kw)
    return patch.object(where, name, stop)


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
            store.save(ws.dir, "job-a", TRIAL, rec(f"{ws.name} job-a"))
        self.u = self.uid(self.job)
        store.save(self.data, self.u, TRIAL, rec("mine", "2026-02-01T00:00:00Z"))
        store.save(self.data, self.u, TRIAL, rec("mine"), lane="llm")
        self.judged = tree(os.path.join(self.data, "judgements")), tree(os.path.join(self.data, "judgements-llm"))
        self.entry = self.trash_run("r1", host=host, spaces=(self.a, self.b))

    def collect(self, **kw):
        return trash.collect(execution.TRASHED, **kw)

    def cleaned(self, entry=False):
        """What a finished cleanup leaves, whatever stopped it on the way."""
        self.assertEqual(os.path.lexists(self.entry), entry)
        a, b, c = (workspace.load(self.home, n) for n in "abc")
        self.assertEqual((a.roots, b.roots, c.roots), ([self.others], [], [self.others]))
        for ws in (a, b, c):
            self.assertNotIn(self.job, workspace.job_index(ws))
            self.assertEqual(len(store.job_dirs(ws.dir, ["job-a"])), 1)        # no judgement is removed or moved
        self.assertEqual((tree(os.path.join(self.data, "judgements")), tree(os.path.join(self.data, "judgements-llm"))), self.judged)

    def test_it_detaches_keeps_the_judgements_and_says_so_then_frees_the_bytes(self):
        self.assertEqual(self.collect(), [{"entry": f"r1.{T1}", "done": True, "step": None, "reason": "", "kept": KEPT}])
        self.cleaned()
        self.assertEqual(sorted(os.listdir(self.root)), [".trash", "r0"])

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
        for at, when in (*((at, when) for at in (1, 2, 3) for when in ("before", "after")), (0, "last")):   # detach, judgements, bytes
            with self.subTest(at=at, when=when):
                self.world()
                self.assertEqual(killed(self.env, "nullius.execution.TRASHED", at, when), 9)
                self.assertEqual([(r["done"], r["kept"]) for r in self.collect()], [(True, KEPT if at else [])])   # said once
                self.cleaned()

    def test_a_detach_stopped_between_two_workspaces_is_done_again(self):
        with stopped(ondisk, "write_whole", os.path.join("ws", "b"), 1), self.assertRaises(KeyboardInterrupt):
            self.collect()
        self.assertEqual((workspace.load(self.home, "a").roots, workspace.load(self.home, "b").roots), ([self.others], [self.jobs]))
        self.assertTrue(os.path.isdir(os.path.join(self.entry, "jobs", "job-a")))
        self.collect()
        self.cleaned()

    def test_no_folder_is_walked_or_parsed_under_the_profile_lock(self):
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
        with patch.object(os, "walk", probed(os.walk)), patch.object(uid, "strict_of", probed(uid.strict_of)), \
                patch.object(parse, "find_job_dirs", probed(parse.find_job_dirs)):
            self.assertTrue(self.collect()[0]["done"])
        self.assertEqual((held, "strict_of" in seen), ([], True))

    def test_a_busy_profile_leaves_the_step_pending_and_nothing_changed(self):
        whole = tree(self.home)
        with ondisk.locked(paths.profile_lock()), patch.object(ondisk, "deadline", time.monotonic):
            [found] = self.collect()
        self.assertEqual((found["done"], found["step"], found["reason"], found["kept"]), (False, "detach", trash.BUSY, []))
        intent = trash.read("run", f"r1.{T1}")[1]
        self.assertEqual((intent["steps"], intent["pending"]["step"], intent["pending"]["reason"]), ({}, "detach", trash.BUSY))
        self.assertEqual(tree(self.home), whole)
        self.collect()
        self.cleaned()

    def test_a_run_made_under_the_name_since_keeps_its_roots(self):
        self.run_("r1")                                            # no barrier held the name: its roots read the same
        [found] = self.collect()
        self.assertEqual((found["done"], found["step"]), (False, "detach"))
        self.assertIn("is there again", found["reason"])
        self.assertEqual(workspace.load(self.home, "b").roots, [self.jobs])
        self.assertTrue(os.path.isdir(os.path.join(self.entry, "jobs", "job-a")))

    def test_a_job_that_is_not_the_one_its_intent_names_holds_the_detach(self):
        intent = trash.read("run", f"r1.{T1}")[1]
        named = {"another job": {"uid": str(uuid.uuid4()), "source": "derived"}, "another source": {"uid": self.u, "source": "declared"}}
        for name, job in named.items():
            with self.subTest(name):
                _write_json(os.path.join(self.entry, trash.INTENT), {**intent, "payload": {**intent["payload"], "jobs": {self.job: job}}})
                whole = tree(self.home)
                [found] = self.collect()
                self.assertEqual((found["done"], found["step"]), (False, "detach"))
                self.assertIn("is not the job its intent names", found["reason"])
                self.assertEqual(tree(self.home), whole)
        _write_json(os.path.join(self.entry, trash.INTENT), intent)
        self.collect()
        self.cleaned()

    def test_a_job_that_is_gone_or_cannot_be_told_holds_its_entry_alone(self):
        def gone():
            shutil.rmtree(os.path.join(self.entry, "jobs", "job-a"))
            return {"uid": "", "source": "pending"}                # claimed as never begun

        def shapeless():
            _write_json(os.path.join(self.entry, "jobs", "job-a", "config.json"), {"agents": [None], "datasets": 3})
            return None
        for make in (gone, shapeless):
            with self.subTest(make.__name__):
                self.world()
                self.run_("r2")
                self.trash_run("r2", token=T2)                     # a sibling, whole
                intent, claimed = trash.read("run", f"r1.{T1}")[1], make()
                if claimed:
                    _write_json(os.path.join(self.entry, trash.INTENT), {**intent, "payload": {**intent["payload"], "jobs": {self.job: claimed}}})
                first, second = self.collect()
                self.assertEqual((first["done"], first["step"], second["done"]), (False, "detach", True))
                self.assertEqual(workspace.load(self.home, "b").roots, [self.jobs])

    def test_a_workspaces_folder_that_is_not_there_holds_the_detach(self):
        os.rename(self.home, self.home + ".away")                  # put back, its workspaces would show the run again
        [found] = self.collect()
        self.assertEqual((found["done"], found["step"], found["reason"]), (False, "detach", f"{self.home} is not there"))
        os.rename(self.home + ".away", self.home)
        self.collect()
        self.cleaned()

    def test_a_payload_that_names_what_is_not_the_run_s_is_not_acted_on(self):
        away = os.path.join(self.tmp, "offline", "jobs")           # nobody's to detach
        workspace.add_roots(self.c, [away])
        intent = trash.read("run", f"r1.{T1}")[1]
        held, job = intent["payload"]["workspaces"][0], intent["payload"]["jobs"][self.job]
        bad = {"a root elsewhere": {"workspaces": [{**held, "identity": identity.workspace(self.c.dir), "roots": [away]}]},
               "a job elsewhere": {"jobs": {os.path.join(away, "job-a"): job}, "workspaces": []},
               "no identity": {"jobs": {self.job: {"uid": "../../judgements", "source": "derived"}}},
               "a pending job with one": {"jobs": {self.job: {**job, "source": "pending"}}},
               "judgements to remove": {"workspaces": [{**held, "judged": ["judgements/job-a"]}]},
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

        def damaged_record():                                      # c may be one that held the run
            path = os.path.join(self.c.dir, "workspace.json")
            os.rename(path, path + ".whole")
            with open(path, "w") as f:
                f.write("{")
            return lambda: os.replace(path + ".whole", path)

        def record_gone_from_its_folder():                         # put back, it would show the run again
            path = os.path.join(self.b.dir, "workspace.json")
            os.rename(path, os.path.join(self.tmp, "kept.json"))
            return lambda: os.rename(os.path.join(self.tmp, "kept.json"), path)

        def index(text):
            path = os.path.join(self.a.jobs_dir, "index.json")
            os.rename(path, path + ".whole")
            with open(path, "w") as f:
                f.write(text)
            return lambda: os.replace(path + ".whole", path)

        def damaged_index():
            return index("{")

        def index_row_not_one():                                   # left out by a page, never by a removal
            return index(json.dumps({"version": workspace.INDEX_VERSION, "jobs": {self.job: "x"}}))

        def index_version_not_a_number():
            return index(json.dumps({"version": True, "jobs": {self.job: {"job_id": "j1"}}}))

        def refused_parse():
            patcher = patch.object(workspace.os, "remove", side_effect=PermissionError(13, "Permission denied", "parse")); patcher.start()
            return patcher.stop
        for make in (unsearchable_workspace, unsearchable_run, damaged_state, damaged_record, record_gone_from_its_folder, damaged_index,
                     index_row_not_one, index_version_not_a_number, refused_parse):
            with self.subTest(make.__name__):
                self.world()
                if os.geteuid() == 0 and make.__name__.startswith("unsearchable"):
                    continue                                       # root searches a folder of mode 0
                repair = make()
                [found] = self.collect()
                self.assertEqual((found["done"], found["step"]), (False, "detach"), found)
                if make is damaged_state:                          # never written again from what could be read of it
                    self.assertEqual(os.path.getsize(os.path.join(self.b.dir, "state.json")), 1)
                if make is damaged_index:
                    self.assertEqual(os.path.getsize(os.path.join(self.a.jobs_dir, "index.json")), 1)
                repair()
                if make is refused_parse or "index" in make.__name__:
                    self.assertIn(self.job, workspace.job_index(workspace.load(self.home, "a")))
                self.assertEqual(workspace.load(self.home, "b").roots, [self.jobs])
                self.assertTrue(os.path.isdir(os.path.join(self.entry, "jobs", "job-a")))
                self.assertTrue(self.collect()[0]["done"])
                self.cleaned()

    def test_a_host_copy_is_never_removed_and_keeps_the_entry_pending(self):
        self.world(host="gpu-1")
        with patch.object(execution, "subprocess_run") as ran, patch.object(execution.subprocess, "run") as raw:
            for _ in range(2):
                [found] = self.collect()
                self.assertEqual((found["done"], found["step"], found["reason"], found["kept"]),
                                 (False, "host", "The copy of r1 on gpu-1 stays: remove it there.", KEPT))
        self.assertFalse(ran.called or raw.called)                 # no command is sent to it
        self.assertEqual(os.listdir(self.entry), [trash.INTENT])   # local cleanup is finished without it
        self.assertEqual(list(trash.read("run", f"r1.{T1}")[1]["steps"]), ["detach", "judgements", "bytes"])
        self.cleaned(entry=True)
        os.mkdir(os.path.join(self.entry, "jobs"))                 # its bytes are recorded as gone: these are not its own
        self.assertEqual(self.collect(), [{"entry": f"r1.{T1}", "done": False, "step": None, "reason": trash.UNPROVED, "kept": []}])
        self.assertTrue(os.path.isdir(os.path.join(self.entry, "jobs")))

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
        os.makedirs(os.path.dirname(store._marker(self.ws.dir, self.data)))
        open(store._marker(self.ws.dir, self.data), "w").close()
        self.before, self.subject = tree(self.ws.dir), identity.workspace(self.ws.dir)
        self.entry = self.trash_workspace(self.ws)
        self.archive = os.path.join(self.data, workspace.ARCHIVE, f"w.{T2}")
        self.gone = os.path.join("judgements", "job-gone", TRIAL + ".json")

    def collect(self, **kw):
        return trash.collect(workspace.TRASHED, **kw)

    def cleaned(self):
        self.assertFalse(os.path.lexists(self.entry))
        kept = {k: v for k, v in tree(self.archive).items() if v is not None}
        self.assertEqual(json.loads(kept.pop(workspace.KEPT_OF)), self.subject)   # whose they were
        analysis = os.path.join("imported", "atif__x", failure_analysis.FILE)
        self.assertEqual(kept, {k: v for k, v in self.before.items() if k.startswith(("judgements", analysis)) and v is not None})
        self.assertTrue({self.gone, analysis} <= set(kept))
        self.assertEqual(os.listdir(os.path.join(self.data, "judgements")), [store.MOVED])    # none copied to a job
        self.assertEqual(os.listdir(os.path.join(self.data, "judgements", store.MOVED)), [])
        self.assertFalse(os.path.exists(os.path.join(self.data, workspace.ARCHIVE, f".w.{T2}.staged")))

    def test_it_archives_its_judgements_whole_and_says_so_then_frees_the_bytes(self):
        self.assertEqual(self.collect(), [{"entry": f"w.{T2}", "done": True, "step": None, "reason": "", "kept": KEPT}])
        self.cleaned()
        self.assertTrue(os.path.isdir(self.job))                   # the roots it read are not its own

    def test_a_kill_at_any_write_of_the_intent_is_resumed(self):
        for at, when in (*((at, when) for at in (1, 2, 3) for when in ("before", "after")), (0, "last")):   # archive, marker, bytes
            with self.subTest(at=at, when=when):
                self.world()
                self.assertEqual(killed(self.env, "nullius.workspace.TRASHED", at, when), 9)
                self.assertEqual([(r["done"], r["kept"]) for r in self.collect()], [(True, KEPT if at else [])])
                self.cleaned()

    def test_a_step_stopped_part_way_is_done_again(self):
        stops = ((os, "rename", os.path.join(".trash", "workspace"), 2), (ondisk, "write_whole", workspace.ARCHIVE, 2),
                 (os, "rename", workspace.ARCHIVE, 1), (os, "remove", store.MOVED, 1), (os, "unlink", os.path.join(".trash", "workspace"), 2))
        for where, name, at, nth in stops:
            with self.subTest(name=name, at=at):
                self.world()
                with stopped(where, name, at, nth), self.assertRaises(KeyboardInterrupt):
                    self.collect()
                found = [os.path.isfile(os.path.join(d, self.gone)) for d in (self.entry, os.path.join(self.entry, workspace.SET_ASIDE), self.archive)]
                self.assertTrue(any(found), found)                 # where a writer put it, set aside, or in an archive that is whole
                self.collect()
                self.cleaned()

    def test_it_ends_whether_or_not_the_roots_it_read_are_still_there(self):
        os.rename(os.path.join(self.root, "r0"), os.path.join(self.root, "away"))     # deleted, or out of reach: it reads none
        self.assertTrue(self.collect()[0]["done"])
        self.cleaned()

    def test_one_with_no_judgement_of_its_own_ends(self):
        shutil.rmtree(os.path.join(self.entry, "judgements"))
        for name in os.listdir(os.path.join(self.entry, "imported", "atif__x")):
            if name.startswith(failure_analysis.FILE):
                os.unlink(os.path.join(self.entry, "imported", "atif__x", name))
        self.assertEqual(self.collect(), [{"entry": f"w.{T2}", "done": True, "step": None, "reason": "", "kept": KEPT}])
        self.assertEqual((os.path.lexists(self.entry), os.path.exists(self.archive)), (False, False))

    def test_an_archive_moved_since_it_was_made_keeps_what_was_set_aside(self):
        with stopped(os, "remove", store.MOVED, 1), self.assertRaises(KeyboardInterrupt):
            self.collect()                                         # archived, recorded
        os.rename(self.archive, self.archive + ".away")
        for _ in range(2):
            [found] = self.collect()
            self.assertEqual((found["done"], found["step"], found["reason"]), (False, "bytes", f"{self.archive} is not the archive of this workspace"))
            self.assertTrue(os.path.isfile(os.path.join(self.entry, workspace.SET_ASIDE, self.gone)))
        os.rename(self.archive + ".away", self.archive)
        self.collect()
        self.cleaned()

    def test_a_name_taken_again_is_another_workspace(self):
        other = workspace.create(self.home, [], label="w")
        self.assertEqual(other.dir, self.ws.dir)
        store.save(other.dir, "job-a", TRIAL, rec("its own"))
        whole = tree(other.dir)
        self.collect()
        self.assertEqual(tree(other.dir), whole)
        self.cleaned()

    def test_a_rename_not_finished_leaves_it_whole(self):
        _write_json(os.path.join(self.entry, "rename.json"), {"version": 1})
        whole = tree(self.entry)
        [found] = self.collect()
        self.assertEqual((found["done"], found["step"], found["reason"]), (False, "archive", "its rename was not finished"))
        self.assertEqual({k: v for k, v in tree(self.entry).items() if k != trash.INTENT}, {k: v for k, v in whole.items() if k != trash.INTENT})
        os.unlink(os.path.join(self.entry, "rename.json"))
        self.collect()
        self.cleaned()

    def test_a_verdict_saved_after_its_archive_was_begun_holds_the_bytes(self):
        real, late = ondisk.write_whole, os.path.join(self.entry, "judgements", "job-late", TRIAL + ".json")

        def write(path, *args, **kw):                              # as the copy begins, nothing held: a save gets in
            if workspace.ARCHIVE in path and not os.path.exists(late):
                store.save(self.entry, "job-late", TRIAL, rec("late"))
            return real(path, *args, **kw)
        with patch.object(ondisk, "write_whole", write):
            [found] = self.collect()
        for _ in range(2):
            self.assertEqual((found["done"], found["step"]), (False, "bytes"))
            self.assertIn("was written after its archive", found["reason"])
            self.assertTrue(os.path.isfile(late) and os.path.isfile(os.path.join(self.entry, "workspace.json")))
            self.assertTrue(os.path.isfile(os.path.join(self.archive, self.gone)))
            [found] = self.collect()                               # until it is moved out
        shutil.move(os.path.join(self.entry, "judgements"), os.path.join(self.tmp, "late"))
        self.assertTrue(self.collect()[0]["done"])
        self.cleaned()

    def test_an_archive_of_that_name_that_is_another_workspace_s_is_not_taken_for_its_own(self):
        self.collect()
        aside = tempfile.mkdtemp(prefix="nullius-collect-")
        shutil.copytree(self.archive, os.path.join(aside, "kept"))
        self.world()                                               # the same bytes, kept from another folder
        self.addCleanup(shutil.rmtree, aside, True)
        shutil.copytree(os.path.join(aside, "kept"), self.archive)
        [found] = self.collect()
        self.assertEqual((found["done"], found["step"], found["reason"]), (False, "archive", f"{self.archive} is not the archive of this workspace"))
        self.assertTrue(os.path.isfile(os.path.join(self.entry, workspace.SET_ASIDE, self.gone)))
        shutil.rmtree(self.archive)
        self.collect()
        self.cleaned()

    def test_bookkeeping_that_would_skip_a_step_or_name_another_folder_is_not_acted_on(self):
        intent, path = trash.read("workspace", f"w.{T2}")[1], os.path.join(self.entry, trash.INTENT)
        done = dict.fromkeys(("archive", "marker", "bytes"), intent["written"])
        bad = {"a later step alone": ({"steps": {"marker": intent["written"]}}, trash.DAMAGED),
               "another folder": ({"payload": {**intent["payload"], "prefix": os.path.join(self.home, "other")}}, trash.DAMAGED),
               "records to hand over": ({"payload": {**intent["payload"], "owners": {}}}, trash.DAMAGED),
               "its bytes recorded as gone, all there": ({"steps": done}, trash.UNPROVED)}
        for name, (change, reason) in bad.items():
            with self.subTest(name):
                _write_json(path, {**intent, **change})
                whole = tree(self.entry)
                self.assertEqual(self.collect(), [{"entry": f"w.{T2}", "done": False, "step": None, "reason": reason, "kept": []}])
                self.assertEqual((tree(self.entry), os.path.exists(self.archive)), (whole, False))

    def test_a_copy_of_its_record_elsewhere_is_not_it(self):
        shutil.copytree(self.entry, self.entry + ".copy")
        os.rename(self.entry, os.path.join(self.tmp, "away")); os.rename(self.entry + ".copy", self.entry)
        whole = tree(self.entry)
        self.assertEqual(self.collect(), [{"entry": f"w.{T2}", "done": False, "step": None, "reason": trash.UNPROVED, "kept": []}])
        self.assertEqual(tree(self.entry), whole)


if __name__ == "__main__":
    unittest.main()
