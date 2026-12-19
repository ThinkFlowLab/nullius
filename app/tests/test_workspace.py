"""Workspaces: named roots, a parse cache keyed by what the files are.

The cache must be invisible when it is right and absent when it is wrong: a
cached job round-trips to an equal Job, a changed result.json is parsed
again, and a schema bump throws every entry away.
"""
from __future__ import annotations

import contextlib
import itertools
import json
import os
import random
import shutil
import tempfile
import threading
import time
import tracemalloc
import unittest
from dataclasses import replace
from unittest.mock import patch

from nullius.runs import parse, verifier
from nullius import workspace


def _write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh)


def _job_dir(root, name="job-a", n=2):
    d = os.path.join(root, name)
    _write_json(os.path.join(d, "config.json"), {"job_name": name, "agents": [
        {"name": "my_agent:MyAgent", "model_name": "openai/m"}],
        "datasets": [{"path": "/ds/tau3-bench"}]})
    _write_json(os.path.join(d, "result.json"), {"id": "j1", "stats": {}})
    for i in range(n):
        t = os.path.join(d, f"tau3-bench__t{i}__abc")
        _write_json(os.path.join(t, "result.json"), {
            "task_name": f"x/tau3-bench__t{i}", "trial_name": f"tau3-bench__t{i}__abc",
            "source": "tau3-bench", "agent_info": {"version": "0.2.3", "model_info": {"name": "m"}},
            "agent_result": {"n_input_tokens": 10 + i, "n_output_tokens": 2, "n_cache_tokens": 5,
                             "cost_usd": 0.01},
            "verifier_result": {"rewards": {"reward": 1.0 if i == 0 else 0.0}},
            "exception_info": None,
            "started_at": "2026-09-04T01:00:00Z", "finished_at": "2026-09-04T01:02:00Z",
            "environment_setup": {"started_at": "2026-09-04T01:00:00Z", "finished_at": "2026-09-04T01:00:10Z"},
            "agent_execution": {"started_at": "2026-09-04T01:00:10Z", "finished_at": "2026-09-04T01:01:50Z"},
            "config": {"environment": {"type": "docker"}},
        })
    return d


class Names(unittest.TestCase):
    def test_random_names_avoid_taken(self):
        rng = random.Random(7)
        first = workspace.random_name(rng=random.Random(7))
        self.assertRegex(first, r"^[a-z]+-[a-z]+$")
        again = workspace.random_name(taken={first}, rng=rng)
        self.assertNotEqual(first, again)

    def test_slug(self):
        self.assertEqual(workspace.slug("  Tau3 full — Sept! "), "tau3-full-sept")
        self.assertEqual(workspace.slug("***"), "")

    def test_a_label_cut_on_a_separator_is_still_a_name(self):
        """48 characters ended on the hyphen before "label": the name was refused, and its workspace listed nowhere."""
        label = "tau3 runs and fake jobs, a fairly long workspace label"
        name = workspace.slug(label)
        self.assertEqual(name, "tau3-runs-and-fake-jobs-a-fairly-long-workspace")
        self.assertEqual(workspace.slug(name), name)
        home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, home, True)
        a, b = workspace.create(home, ["/r/one"], label=label), workspace.create(home, ["/r/two"], label=label + "s")
        self.assertEqual((a.name, b.name), (name, "tau3-runs-and-fake-jobs-a-fairly-long-workspac-2"))   # suffixed within 48
        self.assertEqual({w.name for w in workspace.list_all(home)}, {a.name, b.name})
        self.assertEqual(workspace.load(home, b.name).roots, ["/r/two"])

    def test_a_name_an_earlier_version_cut_is_read_again_and_nothing_else_is(self):
        home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, home, True)
        olds = {"tau3-runs-and-fake-jobs-a-fairly-long-workspace-", "tau3-runs-and-fake-jobs-a-fairly-long-workspace-label-2"}
        for old in olds:                                                          # as the earlier slug() and _free() named them
            ws = workspace.create(home, ["/r/" + old], label="x")
            shutil.rmtree(ws.dir)
            workspace.save(replace(ws, name=old, dir=os.path.join(home, old)))
        self.assertEqual({w.name for w in workspace.list_all(home)}, olds)
        for unsafe in ("..", "-x", "a/b", "A", "a_b", ".hidden"):
            self.assertIsNone(workspace.load(home, unsafe))


class Lifecycle(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()

    def test_create_load_list(self):
        a = workspace.create(self.home, ["/r/one"], label="Tau3 runs")
        self.assertEqual(a.name, "tau3-runs")
        self.assertEqual(a.label, "Tau3 runs")
        b = workspace.create(self.home, ["/r/two"])
        self.assertRegex(b.name, r"^[a-z]+-[a-z]+$")
        c = workspace.create(self.home, ["/r/three"], label="Tau3 runs")
        self.assertEqual(c.name, "tau3-runs-2")
        self.assertEqual({w.name for w in workspace.list_all(self.home)}, {a.name, b.name, c.name})
        again = workspace.load(self.home, a.name)
        self.assertEqual(again.roots, ["/r/one"])
        self.assertEqual(again.imports_dir, os.path.join(self.home, "tau3-runs", "imported"))
        self.assertIsNone(workspace.load(self.home, "../etc"))
        self.assertIsNone(workspace.load(self.home, "missing"))

    def test_find_by_roots_ignores_order_and_symlinks(self):
        ws = workspace.create(self.home, ["/r/a", "/r/b"])
        self.assertEqual(workspace.find_by_roots(self.home, ["/r/b", "/r/a"]).name, ws.name)
        self.assertIsNone(workspace.find_by_roots(self.home, ["/r/a"]))

    def test_the_runs_a_workspace_started_do_not_hide_it_from_its_own_paths(self):
        """A run started from the page adds its job root to the open workspace;
        a restart with the same paths finds it."""
        ws = workspace.create(self.home, ["/r/jobs", "/data/runs/one/jobs", "/data/runs/two/jobs"])
        self.assertIsNone(workspace.find_by_roots(self.home, ["/r/jobs"]))
        self.assertEqual(workspace.find_by_roots(self.home, ["/r/jobs"], besides="/data/runs").name, ws.name)
        self.assertIsNone(workspace.find_by_roots(self.home, ["/r/other"], besides="/data/runs"))
        self.assertIsNone(workspace.find_by_roots(self.home, ["/r/jobs"], besides="/data/run"))   # a prefix is not the folder

    def test_delete_removes_the_workspace_and_leaves_its_roots(self):
        root = tempfile.mkdtemp(); open(os.path.join(root, "keep"), "w").close()
        a = workspace.create(self.home, [root], label="a")
        os.makedirs(a.imports_dir, exist_ok=True)
        self.assertTrue(workspace.delete(self.home, a.name))
        self.assertIsNone(workspace.load(self.home, a.name)); self.assertFalse(os.path.exists(a.dir))
        self.assertTrue(os.path.exists(os.path.join(root, "keep")))                       # the job root is not the workspace's to remove
        self.assertFalse(workspace.delete(self.home, a.name)); self.assertFalse(workspace.delete(self.home, "../etc"))

    def test_rename_moves_the_name_with_the_label(self):
        """A workspace has one name: renamed, its directory follows the label
        as a new one's would, and everything in it moves along."""
        a = workspace.create(self.home, ["/r/a"], label="sharp lemur")
        os.makedirs(a.imports_dir); open(os.path.join(a.imports_dir, "kept"), "w").close()
        workspace.create(self.home, ["/r/b"], label="tau3 test")
        old = a.dir
        workspace.rename(self.home, a, "tau3 test")
        self.assertEqual((a.name, a.label), ("tau3-test-2", "tau3 test"))                     # taken: suffixed, as create does
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.exists(os.path.join(a.imports_dir, "kept")))
        again = workspace.load(self.home, "tau3-test-2")
        self.assertEqual((again.label, again.roots), ("tau3 test", ["/r/a"]))
        workspace.rename(self.home, a, "Tau3 Test 2")                                        # its own slug: no suffix, the label as typed
        self.assertEqual((a.name, a.label), ("tau3-test-2", "Tau3 Test 2"))
        workspace.rename(self.home, a, "τ³")                                                  # nothing to slug: the name stays
        self.assertEqual((a.name, a.label), ("tau3-test-2", "τ³"))
        self.assertEqual(sorted(w.name for w in workspace.list_all(self.home)), ["tau3-test", "tau3-test-2"])

    def test_rename_never_moves_into_a_directory_already_there(self):
        """A directory at the new name's slug that holds no workspace - left
        behind, or half made - is taken all the same: the rename is
        suffixed and what was there is left alone."""
        a = workspace.create(self.home, ["/r/a"], label="sharp lemur")
        stray = os.path.join(self.home, "tau3-test")
        os.makedirs(stray); open(os.path.join(stray, "left-behind"), "w").close()
        workspace.rename(self.home, a, "tau3 test")
        self.assertEqual(a.name, "tau3-test-2")
        self.assertEqual(os.listdir(stray), ["left-behind"])

    def test_touch_orders_the_list(self):
        a = workspace.create(self.home, ["/r/a"], label="a")
        b = workspace.create(self.home, ["/r/b"], label="b")
        a.opened = "2000-01-01T00:00:00+00:00"
        workspace.save(a)
        self.assertEqual([w.name for w in workspace.list_all(self.home)], ["b", "a"])
        workspace.touch(a)
        self.assertEqual([w.name for w in workspace.list_all(self.home)][0], "a")

    def test_last_open_is_the_latest_unless_the_user_closed_it(self):
        self.assertIsNone(workspace.last_open(self.home))
        a = workspace.create(self.home, ["/r/a"], label="a")
        a.opened = "2000-01-01T00:00:00+00:00"
        workspace.save(a)
        b = workspace.create(self.home, ["/r/b"], label="b")
        self.assertEqual(workspace.last_open(self.home).name, "b")
        b.closed = True
        workspace.save(b)
        self.assertIsNone(workspace.last_open(self.home))                      # not the one opened before it either
        workspace.touch(b)
        self.assertEqual(workspace.last_open(self.home).name, "b")

    def test_one_whose_roots_are_not_all_paths_is_neither_reopened_nor_launched_into(self):
        for roots in ("/r/a", None, ["/r/a\0"], [""]):
            with self.subTest(roots=roots):
                a = workspace.create(self.home, ["/r/a"], label="a")
                path = os.path.join(a.dir, "workspace.json")
                with open(path, encoding="utf-8") as fh:
                    _write_json(path, dict(json.load(fh), roots=roots))
                self.assertIsNone(workspace.last_open(self.home))
                with self.assertRaisesRegex(ValueError, "invalid manifest"):
                    workspace.load(self.home, "a", strict=True)
                workspace.delete(self.home, "a")

    def test_an_unopened_workspace_is_remembered_only_after_it_is_opened(self):
        a = workspace.create(self.home, [], "destination", opened=False)
        self.assertEqual((a.opened, a.closed), ("", True))
        self.assertIsNone(workspace.last_open(self.home))
        with patch.object(workspace, "_now", return_value="2000-01-01T00:00:00+00:00"):
            b = workspace.create(self.home, [], "existing")
        c = workspace.create(self.home, [], "another", opened=False)
        self.assertEqual((workspace.load(self.home, c.name).opened, c.closed), ("", True))
        self.assertEqual(workspace.last_open(self.home).name, b.name)
        b.closed = True
        workspace.save(b)
        self.assertIsNone(workspace.last_open(self.home))
        workspace.touch(a)
        self.assertTrue(a.opened)
        self.assertFalse(a.closed)
        self.assertEqual(workspace.last_open(self.home).name, a.name)

    def test_the_record_holds_the_definition_and_an_open_leaves_it_alone(self):
        a = workspace.create(self.home, ["/r/a"], label="a")
        path = os.path.join(a.dir, "workspace.json")
        with open(path, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), {"version": workspace.RECORD_VERSION, "uid": a.uid, "name": "a", "label": "a",
                                             "roots": ["/r/a"], "created": a.created, "job_roots": []})
        before = os.stat(path)
        with patch.object(workspace, "_now", return_value="2999-01-01T00:00:00+00:00"):
            workspace.touch(a)
        workspace.close(a)
        after = os.stat(path)
        self.assertEqual((after.st_ino, after.st_mtime_ns), (before.st_ino, before.st_mtime_ns))
        again = workspace.load(self.home, "a")
        self.assertEqual((again.opened, again.closed), ("2999-01-01T00:00:00+00:00", True))
        with open(os.path.join(a.dir, "state.json"), "w", encoding="utf-8") as fh:
            fh.write("{broken")
        self.assertTrue(workspace.load(self.home, "a").closed)             # unknown is not open
        self.assertRaisesRegex(ValueError, "invalid state.json", workspace.load, self.home, "a", strict=True)
        os.remove(os.path.join(a.dir, "state.json"))
        self.assertRaisesRegex(ValueError, "no state.json", workspace.load, self.home, "a", strict=True)

    def test_a_handle_read_earlier_changes_only_what_it_was_asked_to(self):
        a = workspace.create(self.home, [], label="a")
        old, other = workspace.load(self.home, "a"), workspace.load(self.home, "a")
        with patch.object(workspace, "_now", return_value="2999-01-01T00:00:00+00:00"):
            workspace.touch(a)
        workspace.close(old)
        self.assertEqual(workspace.load(self.home, "a").opened, "2999-01-01T00:00:00+00:00")
        workspace.rename(self.home, a, "b")
        workspace.close(old); workspace.touch(other)                       # the folder it knew is gone: not made again
        self.assertEqual(os.listdir(self.home), ["b"])
        workspace.create(self.home, ["/r/new"], label="a")                 # another, under the name it knew
        workspace.close(old); workspace.add_roots(other, ["/r/old"]); workspace.rename(self.home, old, "c")
        new = workspace.load(self.home, "a")
        self.assertEqual((new.closed, new.roots, sorted(os.listdir(self.home))), (False, ["/r/new"], ["a", "b"]))
        workspace.delete(self.home, "a")
        with patch.object(workspace, "_folder", return_value=new.folder), patch.object(workspace, "_now", return_value=new.created):
            workspace.create(self.home, [], label="a")                     # made again in the same second, on the same inode
            workspace.close(new)
            new.uid = ""                                                   # one saved before it had a uid
            workspace.close(new)
            self.assertFalse(workspace.load(self.home, "a").closed)

    def test_two_creates_at_once_of_one_label_make_two_workspaces(self):
        list_all = workspace.list_all

        def create_meanwhile(home_dir):                                    # the other request, once this one read the names
            taken = list_all(home_dir)
            if raced.is_set():
                return taken
            raced.set()
            workspace.create(self.home, ["/r/b"], label="Experiment")
            return taken
        raced = threading.Event()
        with patch.object(workspace, "list_all", side_effect=create_meanwhile):
            a = workspace.create(self.home, ["/r/a"], label="Experiment")
        self.assertEqual(sorted((w.name, w.roots) for w in workspace.list_all(self.home)),
                         [("experiment", ["/r/b"]), ("experiment-2", ["/r/a"])])
        self.assertEqual(a.name, "experiment-2")

    def test_a_record_of_another_version_is_not_read_nor_written_over(self):
        a = workspace.create(self.home, ["/r/a"], label="a")
        path = os.path.join(a.dir, "workspace.json")
        later = {"version": workspace.RECORD_VERSION + 1, "name": "a", "label": "a", "roots": ["/r/a"], "created": "", "more": 1}
        _write_json(path, later)
        self.assertIsNone(workspace.load(self.home, "a"))
        with self.assertRaisesRegex(ValueError, "version 2"):
            workspace.load(self.home, "a", strict=True)
        workspace.add_roots(a, ["/r/b"]); workspace.rename(self.home, a, "b")
        with open(path, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), later)

    def test_a_record_saved_before_its_version_opens_as_it_did(self):
        converted = os.path.join(self.home, "old", "imported", "atif")
        _write_json(os.path.join(self.home, "old", "workspace.json"), {
            "name": "old", "label": "Old runs", "roots": ["/r/old"], "created": "2026-01-01T00:00:00+00:00",
            "opened": "2026-02-01T00:00:00+00:00", "closed": False, "job_roots": ["/r/old", converted]})
        ws = workspace.load(self.home, "old", strict=True)
        self.assertEqual((ws.label, ws.roots, ws.opened, ws.closed), ("Old runs", ["/r/old"], "2026-02-01T00:00:00+00:00", False))
        workspace.add_roots(ws, ["/r/more"])                               # the first versioned record: its state goes to state.json
        with open(os.path.join(ws.dir, "workspace.json"), encoding="utf-8") as fh:
            record = json.load(fh)
        self.assertNotIn("opened", record)
        self.assertEqual(record["job_roots"], ["/r/old", converted])       # what was converted before stays read
        self.assertEqual(workspace.walked(workspace.load(self.home, "old")), ["/r/old", "/r/more", converted])
        self.assertEqual(workspace.load(self.home, "old").opened, "2026-02-01T00:00:00+00:00")
        self.assertEqual(workspace.last_open(self.home).name, "old")
        workspace.touch(ws)
        self.assertEqual(workspace.load(self.home, "old").opened, ws.opened)

    def test_a_root_added_and_another_removed_at_once_keep_both(self):
        a = workspace.create(self.home, ["/r/a", "/r/b"], label="a")
        one, two = workspace.load(self.home, "a"), workspace.load(self.home, "a")      # two requests, each its own copy
        workspace.add_roots(one, ["/r/c"])
        workspace.forget(two, ["/r/a"], [])
        self.assertEqual(workspace.load(self.home, a.name).roots, ["/r/b", "/r/c"])
        self.assertEqual(two.roots, ["/r/b", "/r/c"])


class Holding(unittest.TestCase):
    def test_each_folder_lists_the_workspaces_with_a_root_in_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            home, a, b = (os.path.join(tmp, n) for n in ("ws", "runs/a", "runs/b"))
            one = workspace.create(home, [os.path.join(a, "jobs"), os.path.join(b, "jobs")], label="one")
            workspace.create(home, [os.path.join(b, "jobs")], label="two")
            got = workspace.holding_all(home, [a, b, os.path.join(tmp, "runs/c")])
            self.assertEqual([(w.label, r) for w, r in got[a]], [("one", [os.path.join(a, "jobs")])])
            self.assertEqual(sorted(w.label for w, _ in got[b]), ["one", "two"])
            self.assertEqual(got[os.path.join(tmp, "runs/c")], [])
            self.assertEqual([w.name for w, _ in workspace.holding(home, a)], [one.name])


class Cache(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.root = tempfile.mkdtemp()
        self.job_dir = _job_dir(self.root)
        self.ws = workspace.create(self.home, [self.root], label="c")

    def test_round_trip_equals_a_fresh_parse(self):
        fresh = parse.parse_job(self.job_dir)
        first, from_cache = workspace.load_job(self.ws, self.job_dir)
        self.assertFalse(from_cache)
        second, from_cache = workspace.load_job(self.ws, self.job_dir)
        self.assertTrue(from_cache)
        self.assertEqual(second, fresh)
        self.assertEqual(second.trials[0].phases, fresh.trials[0].phases)
        self.assertEqual(second.trials[0].started_at, fresh.trials[0].started_at)
        self.assertEqual(self.ws.n_cached, 1)

    def test_changed_result_is_parsed_again(self):
        workspace.load_job(self.ws, self.job_dir)
        target = os.path.join(self.job_dir, "tau3-bench__t1__abc", "result.json")
        with open(target, encoding="utf-8") as fh:
            data = json.load(fh)
        data["verifier_result"] = {"rewards": {"reward": 1.0}}
        time.sleep(0.01)
        _write_json(target, data)
        job, from_cache = workspace.load_job(self.ws, self.job_dir)
        self.assertFalse(from_cache)
        self.assertEqual([t.reward for t in job.trials], [1.0, 1.0])

    def test_schema_bump_invalidates(self):
        workspace.load_job(self.ws, self.job_dir)
        old = workspace.SCHEMA
        workspace.SCHEMA = old + "-next"
        try:
            _, from_cache = workspace.load_job(self.ws, self.job_dir)
        finally:
            workspace.SCHEMA = old
        self.assertFalse(from_cache)

    def test_a_cache_of_another_field_set_is_not_current(self):
        """Two changes that each add a field and bump parse.SCHEMA to one value: a cache
        written by one is not read as current by the other, whose new field would read blank."""
        with patch.object(workspace, "_JOB_FIELDS", tuple(n for n in workspace._JOB_FIELDS if n != "uid")):
            workspace.load_job(self.ws, self.job_dir)
        job, from_cache = workspace.load_job(self.ws, self.job_dir)
        self.assertFalse(from_cache)
        self.assertEqual(job.uid, parse.parse_job(self.job_dir).uid)

    def test_two_requests_writing_the_same_cache_at_once_both_return(self):
        """The job page and its /live poll both re-parse a job whose files keep
        changing, and both wrote the cache through one shared `<hash>.json.tmp`:
        the first rename took the file away and the second raised
        FileNotFoundError, a 500 on the page. Both writers are held with
        their temp file open until the other has opened its own, then released:
        each must finish, and the cache must be whole."""
        gate = threading.Barrier(2, timeout=5)
        stamp = workspace._now
        def held_now():
            gate.wait()                                   # both are inside the write, temp file open, nothing renamed yet
            return stamp()
        results, errors = [], []
        def load():
            try:
                results.append(workspace.load_job(self.ws, self.job_dir))
            except Exception as e:                        # noqa: BLE001 - the failure under test
                errors.append(e)
        with patch.object(workspace, "_now", held_now):
            threads = [threading.Thread(target=load) for _ in range(2)]
            for t in threads: t.start()
            for t in threads: t.join(10)
        self.assertEqual(errors, [])
        self.assertEqual([from_cache for _, from_cache in results], [False, False])
        job, from_cache = workspace.load_job(self.ws, self.job_dir)
        self.assertTrue(from_cache); self.assertEqual(job, results[0][0])
        self.assertEqual([n for n in os.listdir(self.ws.jobs_dir) if n.endswith(".part")], [])

    def test_the_cache_is_written_a_piece_at_a_time(self):
        job = parse.parse_job(self.job_dir)
        job.trials = [replace(job.trials[0], exception_message="x" * 1000) for _ in range(2000)]   # about 3 MB as JSON
        path = os.path.join(self.ws.jobs_dir, "large.json")
        tracemalloc.start()
        try:
            workspace._write_cache(self.ws, path, "sig", "head", job)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertGreater(os.path.getsize(path), 2_000_000)
        self.assertLess(peak, os.path.getsize(path) / 2)                              # never the whole text in memory
        self.assertEqual(workspace._read_cache(path, job.dir)[2], job)

    def test_the_cache_of_every_fixture_reads_back_equal(self):
        fixtures = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
        jobs = [parse.parse_job(d) for d in parse.find_job_dirs(
            [os.path.join(fixtures, n) for n in sorted(os.listdir(fixtures)) if os.path.isdir(os.path.join(fixtures, n))])]
        self.assertGreater(sum(len(j.trials) for j in jobs), 0)
        for job in jobs:
            self.assertEqual(workspace.job_from_dict(workspace.job_to_dict(job)), job)
            path = workspace._cache_file(self.ws, job.dir)
            workspace._write_cache(self.ws, path, "sig", "head", job)     # the module no longer has asdict to call
            self.assertEqual(workspace._read_cache(path, job.dir), ("sig", "head", job))

    def test_a_cache_written_whole_by_asdict_is_read_by_its_head(self):
        from dataclasses import asdict
        self._end()
        first, _ = workspace.load_job(self.ws, self.job_dir)
        path = workspace._cache_file(self.ws, self.job_dir)
        with open(path, encoding="utf-8") as fh:
            old = json.load(fh)
        with open(path, "w", encoding="utf-8") as fh:                # as the writer before this one left it
            json.dump({**old, "job": asdict(first)}, fh, default=workspace._encode, ensure_ascii=False)
        workspace._DECODED.clear()
        with patch.object(workspace, "_signatures", side_effect=AssertionError("trials stated")):
            again, from_cache = workspace.load_job(self.ws, self.job_dir)
        self.assertTrue(from_cache); self.assertEqual(again, first)

    def test_load_jobs_matches_load_all(self):
        _job_dir(self.root, "job-b", n=1)
        cached = workspace.load_jobs(self.ws, [self.root])
        plain = parse.load_all([self.root])
        self.assertEqual([j.job_id for j in cached], [j.job_id for j in plain])
        self.assertEqual(cached, plain)
        self.assertEqual(workspace.clear_cache(self.ws), 2)
        self.assertEqual(self.ws.n_cached, 0)

    def test_a_load_looks_the_catalogue_up_once_not_once_per_trial(self):
        from nullius.catalogue import catalog
        _job_dir(self.root, "job-b", n=20)
        with patch.object(catalog, "signature", wraps=catalog.signature) as sig:
            jobs = workspace.load_jobs(self.ws, [self.root])
        self.assertEqual(sum(len(j.trials) for j in jobs), 22)
        self.assertEqual(sig.call_count, 1)

    def test_a_catalogue_changed_between_two_loads_is_seen(self):
        from types import SimpleNamespace
        from nullius.catalogue import catalog
        from nullius.runs import verifier
        def cat(report):
            return SimpleNamespace(benchmarks=[SimpleNamespace(key="b", report=report)])
        first, second = {"sources": ["x"], "file": "one.json"}, {"sources": ["x"], "file": "two.json"}
        with patch.dict(verifier._CACHE, clear=True), \
                patch.object(catalog, "signature", side_effect=[(1,), (1,), (2,)]), \
                patch.object(catalog, "load", side_effect=[cat(first), cat(second)]):
            with verifier.held():
                self.assertEqual(verifier.block_for("x"), ("b", first))
                with verifier.held():
                    self.assertEqual(verifier.block_for("X "), ("b", first))
            with verifier.held():
                self.assertEqual(verifier.block_for("x"), ("b", first))
            with verifier.held():
                self.assertEqual(verifier.block_for("x"), ("b", second))

    def test_an_unchanged_job_is_decoded_once_per_process(self):
        from unittest import mock
        first, _ = workspace.load_job(self.ws, self.job_dir)
        with mock.patch.object(workspace, "job_from_dict", side_effect=AssertionError("decoded again")):
            again, from_cache = workspace.load_job(self.ws, self.job_dir)
        self.assertIs(again, first); self.assertTrue(from_cache)
        _job_dir(self.root, os.path.basename(self.job_dir), n=3)       # its files change: read again
        changed, from_cache = workspace.load_job(self.ws, self.job_dir)
        self.assertIsNot(changed, first); self.assertFalse(from_cache)

    def test_a_running_job_reads_only_the_trials_that_moved(self):
        from unittest import mock
        import shutil
        first, _ = workspace.load_job(self.ws, self.job_dir)
        shutil.copytree(os.path.join(self.job_dir, "tau3-bench__t1__abc"), os.path.join(self.job_dir, "tau3-bench__t9__abc"))
        with mock.patch.object(parse, "parse_trial", wraps=parse.parse_trial) as parsed:
            again, from_cache = workspace.load_job(self.ws, self.job_dir)
        self.assertFalse(from_cache)
        self.assertEqual(parsed.call_count, 1)                               # the trial that ended, alone
        self.assertEqual(len(again.trials), 3)
        self.assertIs(again.trials[0], first.trials[0]); self.assertIs(again.trials[1], first.trials[1])

    def _end(self, **stats):
        _write_json(os.path.join(self.job_dir, "result.json"), {
            "id": "j1", "started_at": "2026-09-04T01:00:00Z", "finished_at": "2026-09-04T01:05:00Z",
            "stats": {"n_running_trials": 0, "n_pending_trials": 0, **stats}})

    def _rewrite_trial(self, reward):
        target = os.path.join(self.job_dir, "tau3-bench__t1__abc", "result.json")
        with open(target, encoding="utf-8") as fh:
            data = json.load(fh)
        data["verifier_result"] = {"rewards": {"reward": reward}}
        _write_json(target, data)

    def test_an_ended_job_is_not_stated_trial_by_trial(self):
        self._end()
        first, _ = workspace.load_job(self.ws, self.job_dir)
        with patch.object(workspace, "_signatures", side_effect=AssertionError("trials stated")):
            again, from_cache = workspace.load_job(self.ws, self.job_dir)
            self.assertIs(again, first); self.assertTrue(from_cache)
            workspace._DECODED.clear()                   # a new process: the file on disk, by its head
            again, from_cache = workspace.load_job(self.ws, self.job_dir)
        self.assertTrue(from_cache); self.assertEqual(again, first)

    def _cache_bytes(self):
        path = workspace._cache_file(self.ws, self.job_dir)
        with open(path, "rb") as fh:
            return fh.read(), os.stat(path).st_mtime_ns

    def test_a_moved_head_writes_no_job_cache_and_is_read_by_it_next(self):
        self._end()
        first = workspace.load_jobs(self.ws, [self.root])
        before = self._cache_bytes()
        st = os.stat(self.job_dir)
        os.utime(self.job_dir, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))       # an entry added or removed beside the trials
        for process in ("next", "fresh"):
            workspace._DECODED.clear()
            with patch.object(workspace, "_write_cache", side_effect=AssertionError("cache written")):
                self.assertEqual(workspace.load_jobs(self.ws, [self.root]), first)
            self.assertEqual(self._cache_bytes(), before)
        workspace._DECODED.clear()                       # the process after: the head in the index answers
        with patch.object(workspace, "_signatures", side_effect=AssertionError("trials stated")):
            self.assertEqual(workspace.load_jobs(self.ws, [self.root]), first)
        self.assertEqual(self._cache_bytes(), before)
        noted = workspace.job_index(self.ws)[self.job_dir]
        self.assertEqual((noted["signature"], noted["head"]), (workspace.signature(self.job_dir), workspace._head(self.job_dir)))

    def test_a_head_noted_with_another_signature_answers_nothing(self):
        self._end()
        workspace.load_job(self.ws, self.job_dir)
        st = os.stat(self.job_dir)
        os.utime(self.job_dir, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))
        workspace._DECODED.clear()
        workspace.load_job(self.ws, self.job_dir)            # the head noted in the index
        index = workspace.job_index(self.ws)
        index[self.job_dir]["signature"] = "another"
        workspace._write_index(self.ws, index)
        workspace._DECODED.clear()
        with patch.object(workspace, "_signatures", wraps=workspace._signatures) as stated:
            _, from_cache = workspace.load_job(self.ws, self.job_dir)
        self.assertTrue(from_cache); self.assertEqual(stated.call_count, 1)

    def test_an_ended_job_that_changed_writes_its_cache_again(self):
        self._end()
        workspace.load_job(self.ws, self.job_dir)
        time.sleep(0.01)
        shutil.copytree(os.path.join(self.job_dir, "tau3-bench__t1__abc"), os.path.join(self.job_dir, "tau3-bench__t9__abc"))
        workspace._DECODED.clear()
        with patch.object(workspace, "_write_cache", wraps=workspace._write_cache) as written:
            job, from_cache = workspace.load_job(self.ws, self.job_dir)
        self.assertFalse(from_cache); self.assertEqual(written.call_count, 1)
        workspace._DECODED.clear()
        self.assertEqual(workspace.load_job(self.ws, self.job_dir), (job, True))

    def test_an_ended_job_a_resume_rewrites_is_parsed_again(self):
        self._end()
        workspace.load_job(self.ws, self.job_dir)
        self._rewrite_trial(1.0)
        _write_json(os.path.join(self.job_dir, "result.json"),
                    {"id": "j1", "started_at": "2026-09-04T01:00:00Z", "stats": {"n_running_trials": 1}})
        job, from_cache = workspace.load_job(self.ws, self.job_dir)
        self.assertFalse(from_cache)
        self.assertEqual([t.reward for t in job.trials], [1.0, 1.0])
        self.assertTrue(job.is_running)

    def test_an_ended_job_that_gains_a_trial_is_parsed_again(self):
        self._end()
        workspace.load_job(self.ws, self.job_dir)
        time.sleep(0.01)
        shutil.copytree(os.path.join(self.job_dir, "tau3-bench__t1__abc"), os.path.join(self.job_dir, "tau3-bench__t9__abc"))
        job, from_cache = workspace.load_job(self.ws, self.job_dir)
        self.assertFalse(from_cache); self.assertEqual(len(job.trials), 3)

    def test_a_running_job_updates_with_each_trial(self):
        self._end(n_running_trials=1)
        workspace.load_job(self.ws, self.job_dir)
        for reward in (1.0, 0.5):
            time.sleep(0.01)
            self._rewrite_trial(reward)                  # its result.json, config.json and folder as they were
            job, from_cache = workspace.load_job(self.ws, self.job_dir)
            self.assertFalse(from_cache); self.assertEqual(job.trials[1].reward, reward)

    def test_a_standard_trial_s_stop_reason_follows_its_score_file_alone(self):
        self._end(n_running_trials=1)
        trial = os.path.join(self.job_dir, "tau3-bench__t1__abc")
        with open(os.path.join(trial, "result.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        _write_json(os.path.join(trial, "result.json"), {**data, "standard": {}})       # a standard trial
        score = os.path.join(trial, "verifier", "score.json")
        _write_json(score, {"reward": 0.0, "detail": {"ended": "done"}})
        self.assertEqual(workspace.load_job(self.ws, self.job_dir)[0].trials[1].ended_by, "done")
        time.sleep(0.01)
        _write_json(score, {"reward": 0.0, "detail": {"ended": "steps"}})
        self.assertEqual(workspace.load_job(self.ws, self.job_dir)[0].trials[1].ended_by, "steps")
        os.remove(score)
        workspace._DECODED.clear()                       # a new process: the cache on disk, by its signature
        self.assertEqual(workspace.load_job(self.ws, self.job_dir)[0].trials[1].ended_by, "")

    def test_a_trial_s_parts_and_rate_limits_follow_their_files_alone(self):
        self._end(n_running_trials=1)
        trial = os.path.join(self.job_dir, "tau3-bench__t1__abc")
        parts, log = os.path.join(trial, "verifier", "parts.json"), os.path.join(trial, "agent", "gateway.log")

        def seen():
            t = workspace.load_job(self.ws, self.job_dir)[0].trials[1]
            return t.part_groups, t.n_rate_limited_retries
        self.assertEqual(seen(), ({}, None))
        _write_json(parts, {"by": "category", "parts": [{"group": "a", "score": 1.0}]})
        self.assertEqual(seen(), ({"a": [1.0, 1]}, None))
        os.makedirs(os.path.dirname(log), exist_ok=True)
        with open(log, "w", encoding="utf-8") as fh:
            fh.write("2026-09-04T01:00:20+00:00 openai/m status 429\n")
        self.assertEqual(seen(), ({"a": [1.0, 1]}, 1))
        os.remove(parts)
        self.assertEqual(seen(), ({}, 1))
        os.remove(log)
        workspace._DECODED.clear()                       # a new process: the cache on disk, by its signature
        self.assertEqual(seen(), ({}, None))

    def test_a_trial_s_outcome_follows_its_reward_and_report_files_alone(self):
        self._end(n_running_trials=1)
        verifier_dir = os.path.join(self.job_dir, "tau3-bench__t0__abc", "verifier")
        outcome = lambda: workspace.load_job(self.ws, self.job_dir)[0].trials[0].outcome
        unread = outcome()
        for name, doc in (("reward.txt", None), ("reward.json", {"reward": 1.0}), ("report.json", {"any": 1})):
            with self.subTest(name):
                path = os.path.join(verifier_dir, name)
                if doc is None:
                    os.makedirs(verifier_dir, exist_ok=True)
                    with open(path, "w", encoding="utf-8") as fh:
                        fh.write("1")
                else:
                    _write_json(path, doc)
                self.assertNotEqual(outcome(), unread)
                os.remove(path)
                workspace._DECODED.clear()               # a new process: the cache on disk, by its signature
                self.assertEqual(outcome(), unread)

    def test_a_report_block_s_own_file_moves_the_signature(self):
        block = {"tau3-bench": ("tau3-bench", {"sources": ["tau3-bench"], "file": "verifier/out.json"})}
        with patch.object(verifier, "_blocks", return_value=block):
            before = workspace.signature(self.job_dir)
            _write_json(os.path.join(self.job_dir, "tau3-bench__t0__abc", "verifier", "out.json"), {})
            self.assertNotEqual(workspace.signature(self.job_dir), before)

    def test_a_signature_names_files_as_relpath_does_without_calling_it(self):
        """relpath took a third of the signature's time; the names it gave are kept."""
        for job_dir in (self.job_dir, self.job_dir + os.sep, os.path.join(self.root, ".", "job-a")):
            with patch.object(workspace.os.path, "relpath", side_effect=AssertionError("relpath")):
                sig = workspace._signatures(job_dir)[1]
            self.assertIn(os.path.join("tau3-bench__t0__abc", "result.json") + ":", "\n".join(sig.values()))
            self.assertNotIn(self.root, "\n".join(sig.values()))

    def test_a_changed_report_block_reads_the_job_again(self):
        """Its trials too: one parsed under the old block is not kept."""
        self._end()
        _write_json(os.path.join(self.job_dir, "tau3-bench__t0__abc", "verifier", "report.json"), {"ok": False})
        outcome = lambda: workspace.load_job(self.ws, self.job_dir)[0].trials[0].outcome
        self.assertEqual(outcome(), "resolved")                              # its reward, with no block
        with patch.object(verifier, "_blocks", return_value={"tau3-bench": ("tau3-bench", {"sources": ["tau3-bench"], "succeeded": "ok"})}):
            fresh = parse.parse_job(self.job_dir).trials[0].outcome
            self.assertNotEqual(fresh, "resolved")
            self.assertFalse(workspace.load_job(self.ws, self.job_dir)[1])
            self.assertEqual(outcome(), fresh)
            workspace._DECODED.clear()                   # a new process: the cache on disk
            self.assertEqual(outcome(), fresh)

    def test_a_block_changed_during_one_load_is_read_whole_by_the_next(self):
        """Head, signature and parse of one load see one table: a change between them is not stored as current."""
        self._end(n_running_trials=1)
        _write_json(os.path.join(self.job_dir, "tau3-bench__t0__abc", "verifier", "report.json"), {"ok": False})
        outcome = lambda: workspace.load_job(self.ws, self.job_dir)[0].trials[0].outcome
        self.assertEqual(outcome(), "resolved")
        old, new = verifier._blocks(), {"tau3-bench": ("tau3-bench", {"sources": ["tau3-bench"], "succeeded": "ok"})}
        with patch.object(verifier, "_blocks", return_value=new):
            fresh = parse.parse_job(self.job_dir).trials[0].outcome
            self.assertNotEqual(fresh, "resolved")
        with patch.object(verifier, "_blocks", side_effect=itertools.chain([old], itertools.repeat(new))):
            outcome()                                    # the change lands after the head was taken
            self.assertEqual(outcome(), fresh)
            workspace._DECODED.clear()
            self.assertEqual(outcome(), fresh)

    def test_a_block_whose_file_is_no_name_is_left_out_alone(self):
        from types import SimpleNamespace
        from nullius.catalogue import catalog
        bench = [SimpleNamespace(key=k, report={"sources": [k], **f}) for k, f in
                 (("none", {"file": None}), ("list", {"file": ["a"]}), ("empty", {"file": ""}), ("nul", {"file": "verifier/a\0b"}),
                  ("good", {"file": "verifier/ctrf.json"}))]
        with patch.object(catalog, "load", return_value=SimpleNamespace(benchmarks=bench)), \
                patch.object(catalog, "signature", return_value=("test",)), patch.dict(verifier._CACHE, clear=True):
            self.assertEqual(list(verifier._blocks()), ["good"])
            self.assertEqual(len(workspace.load_job(self.ws, self.job_dir)[0].trials), 2)

    def test_a_block_whose_sources_are_no_names_is_left_out_alone(self):
        from types import SimpleNamespace
        from nullius.catalogue import catalog
        bench = [SimpleNamespace(key=k, report={"sources": v}) for k, v in
                 (("int", [2]), ("none", [None]), ("str", "name"), ("dict", {"a": 1}), ("empty", [""]), ("good", ["good"]), ("bare", None))]
        bench.append(SimpleNamespace(key="notdict", report=["x"]))
        with patch.object(catalog, "load", return_value=SimpleNamespace(benchmarks=bench)), \
                patch.object(catalog, "signature", return_value=("test",)), patch.dict(verifier._CACHE, clear=True):
            self.assertEqual(sorted(verifier._blocks()), ["bare", "good"])
            self.assertEqual(len(workspace.load_job(self.ws, self.job_dir)[0].trials), 2)

    def test_lock_json_moves_both_signatures(self):
        harbor = lambda: workspace.load_job(self.ws, self.job_dir)[0].harbor_version
        for running in (1, 0):
            with self.subTest(running=running):
                self._end(n_running_trials=running)
                lock = os.path.join(self.job_dir, "lock.json")
                with contextlib.suppress(FileNotFoundError):
                    os.remove(lock)
                self.assertEqual(harbor(), "")
                _write_json(lock, {"harbor": {"version": "0.1.11"}})
                self.assertEqual(harbor(), "0.1.11")
                time.sleep(0.01)
                _write_json(lock, {"harbor": {"version": "0.2.22"}})          # in place: the job folder's mtime stays
                self.assertEqual(harbor(), "0.2.22")
                workspace._DECODED.clear()
                self.assertEqual(harbor(), "0.2.22")

    def test_a_retry_with_no_trial_folder_left_moves_the_signature(self):
        """A rerun moves a trial into retried/ before its new try has a folder: the job's agent version is read there."""
        self._end(n_running_trials=1)
        for i in (0, 1):
            path = os.path.join(self.job_dir, f"tau3-bench__t{i}__abc", "result.json")
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            _write_json(path, {**data, "agent_info": {"model_info": {"name": "m"}}})          # no version of its own
        kept = lambda: workspace.load_job(self.ws, self.job_dir)[0].kept_agent_version
        self.assertEqual(kept(), "")
        _write_json(os.path.join(self.job_dir, "retried", "gone.try-1", "result.json"), {"agent_info": {"version": "v2"}})
        self.assertEqual(kept(), "v2")

    def test_a_retry_s_cost_follows_its_result_file(self):
        self._end(n_running_trials=1)
        trial = os.path.join(self.job_dir, "tau3-bench__t0__abc")
        with open(os.path.join(trial, "result.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        _write_json(os.path.join(trial, "result.json"), {**data, "standard": {"retries": 1}})
        tried = os.path.join(self.job_dir, "retried", "tau3-bench__t0__abc.try-1", "result.json")
        _write_json(tried, {"agent_result": {"cost_usd": 0.5}})
        cost = lambda: workspace.load_job(self.ws, self.job_dir)[0].trials[0].retried_cost_usd
        self.assertEqual(cost(), 0.5)
        _write_json(tried, {"agent_result": {"cost_usd": 0.75}})
        self.assertEqual(cost(), 0.75)                   # in this process: the trial is not kept
        workspace._DECODED.clear()                       # a new process: the cache on disk, by its signature
        self.assertEqual(cost(), 0.75)

    def test_a_host_run_s_trial_copied_after_its_job_is_read_once_the_run_ends(self):
        """A host run's copy can bring the job's final result.json with a trial's
        file still mid-write, and the next copy correct the trial alone."""
        self._end()
        workspace.load_job(self.ws, self.job_dir, runs=lambda d: None)        # the stale trial parsed, its run going on
        time.sleep(0.01)
        self._rewrite_trial(1.0)
        done = lambda d: ("done", "2026-09-04T01:06:00Z")                      # marked done after its last copy
        job, from_cache = workspace.load_job(self.ws, self.job_dir, runs=done)
        self.assertFalse(from_cache); self.assertEqual(job.trials[1].reward, 1.0)
        with patch.object(workspace, "_signatures", side_effect=AssertionError("trials stated")):
            again, from_cache = workspace.load_job(self.ws, self.job_dir, runs=done)
        self.assertIs(again, job); self.assertTrue(from_cache)

    def test_heads_move_with_a_job_added_removed_or_rewritten_not_with_a_trial(self):
        before = workspace.heads([self.root])
        _write_json(os.path.join(self.job_dir, "tau3-bench__t0__abc", "result.json"), {"rewritten": True})
        self.assertEqual(workspace.heads([self.root]), before)                    # the shortcut's limit
        _write_json(os.path.join(self.job_dir, "result.json"), {"id": "j1", "stats": {"n_running_trials": 1}})
        rewritten = workspace.heads([self.root])
        self.assertNotEqual(rewritten, before)
        _job_dir(self.root, "job-b")
        self.assertNotEqual(workspace.heads([self.root]), rewritten)
        shutil.rmtree(os.path.join(self.root, "job-b"))
        self.assertNotEqual(workspace.heads([self.root]), rewritten)               # the root's own mtime moved
        gone = os.path.join(self.root, "gone")
        self.assertEqual(workspace.heads([gone]), ((gone, None),))

    def test_stored_counts_answer_their_own_key_alone(self):
        key = ((self.root,), (), workspace.heads([self.root]), (("r1", "done"),), ())
        self.assertIsNone(workspace.stored_counts(self.ws, key))
        workspace.load_job(self.ws, self.job_dir)
        workspace.store_counts(self.ws, key, {"runs": 3, "checks": 1})
        self.assertEqual(workspace.stored_counts(self.ws, key), {"runs": 3, "checks": 1})
        self.assertEqual(self.ws.n_cached, 1)                                      # not a job's cache
        self.assertIsNone(workspace.stored_counts(self.ws, key[:3] + ((("r1", "running"),), ())))
        with patch.object(workspace, "COUNTS_VERSION", workspace.COUNTS_VERSION + 1):
            self.assertIsNone(workspace.stored_counts(self.ws, key))
        path = os.path.join(self.ws.jobs_dir, "counts.json")
        for bad in ("[1]", "{", json.dumps({"version": workspace.COUNTS_VERSION, "key": "x"}),
                    json.dumps({"version": workspace.COUNTS_VERSION, "key": workspace._key_digest(key), "counts": {"runs": "3", "checks": 1}})):
            with self.subTest(bad=bad):
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(bad)
                self.assertIsNone(workspace.stored_counts(self.ws, key))
        workspace.store_counts(self.ws, key, {"runs": 3, "checks": 1})
        workspace.store_counts(self.ws, key, None)
        self.assertFalse(os.path.exists(path))
        workspace.store_counts(self.ws, key, {"runs": 3, "checks": 1})
        self.assertEqual(workspace.clear_cache(self.ws), 1)                        # Refresh drops them with the jobs
        self.assertIsNone(workspace.stored_counts(self.ws, key))

    def test_index_lists_runs_without_a_parse(self):
        self.assertEqual(workspace.job_index(self.ws), {})
        workspace.load_job(self.ws, self.job_dir)
        index = workspace.job_index(self.ws)
        self.assertEqual(list(index.values()), [{"job_id": "job-a", "n_trials": 2,
                                                 "dataset": "tau3-bench", "agent": "MyAgent"}])
        self.assertEqual(list(index), [self.job_dir])
        workspace.load_job(self.ws, self.job_dir)          # a cache hit keeps it
        self.assertEqual(len(workspace.job_index(self.ws)), 1)
        workspace.clear_cache(self.ws)
        self.assertEqual(workspace.job_index(self.ws), {})

    def test_a_job_gone_from_disk_leaves_the_index_its_cache_and_the_counts(self):
        other = tempfile.mkdtemp(); gone = _job_dir(other, "job-b")
        self.ws.roots.append(other); workspace.save(self.ws)
        workspace.load_jobs(self.ws, self.ws.roots)
        cache = workspace._cache_file(self.ws, gone)
        self.assertTrue(os.path.exists(cache))
        workspace.store_counts(self.ws, "k", {"runs": 2, "checks": 0})
        shutil.rmtree(gone)
        workspace.load_jobs(self.ws, [self.root])                    # other roots: a folder gone is dropped too
        self.assertEqual(list(workspace.job_index(self.ws)), [self.job_dir])
        self.assertFalse(os.path.exists(cache))
        self.assertIsNone(workspace.stored_counts(self.ws, "k"))
        self.assertTrue(os.path.exists(workspace._cache_file(self.ws, self.job_dir)))

    def test_a_job_no_longer_found_under_its_root_leaves_the_index(self):
        workspace.load_jobs(self.ws, self.ws.roots)
        os.remove(os.path.join(self.job_dir, "result.json")); os.remove(os.path.join(self.job_dir, "config.json"))
        shutil.rmtree(os.path.join(self.job_dir, "tau3-bench__t0__abc")); shutil.rmtree(os.path.join(self.job_dir, "tau3-bench__t1__abc"))
        self.assertEqual(workspace.load_jobs(self.ws, self.ws.roots), [])
        self.assertEqual(workspace.job_index(self.ws), {})
        self.assertEqual(self.ws.n_cached, 0)

    def test_the_same_folder_by_another_path_keeps_its_cache(self):
        link = os.path.join(tempfile.mkdtemp(), "root"); os.symlink(self.root, link)
        workspace.load_jobs(self.ws, [link])
        workspace.load_jobs(self.ws, [self.root, link])              # found once: the link's entry goes, the cache stays
        self.assertEqual(list(workspace.job_index(self.ws)), [self.job_dir])
        self.assertTrue(os.path.exists(workspace._cache_file(self.ws, self.job_dir)))

    def test_forget_drops_a_root_gone_from_disk(self):
        workspace.load_jobs(self.ws, self.ws.roots)
        shutil.rmtree(self.root)
        workspace.forget(self.ws, [self.root], [])                   # find_job_dirs of a gone root is empty
        self.assertEqual(workspace.job_index(self.ws), {})
        self.assertEqual(self.ws.n_cached, 0)

    def test_the_index_carries_a_version_and_one_without_is_read(self):
        workspace.load_job(self.ws, self.job_dir)
        with open(workspace._index_path(self.ws), encoding="utf-8") as fh:
            data = json.load(fh)
        self.assertEqual((data["version"], list(data["jobs"])), (workspace.INDEX_VERSION, [self.job_dir]))
        bare = {self.job_dir: {"job_id": "job-a", "n_trials": 2, "dataset": "tau3-bench", "agent": "MyAgent"}}
        _write_json(workspace._index_path(self.ws), bare)                 # as written before the version
        self.assertEqual(workspace.job_index(self.ws), bare)
        for damaged in (b"\xff", json.dumps({"version": workspace.INDEX_VERSION, "jobs": {**bare, "/x": None}}).encode(),
                        json.dumps({**bare, "/x": None}).encode()):
            with open(workspace._index_path(self.ws), "wb") as fh:
                fh.write(damaged)
            self.assertIn(workspace.job_index(self.ws), ({}, bare))       # unreadable is no index; a bad entry is left out
        _write_json(workspace._index_path(self.ws), {"/x": {"job_id": "job-a", "agent": 13}})
        self.assertEqual(workspace.job_index(self.ws), {"/x": {"job_id": "job-a"}})      # nor a field of the wrong type

    def test_a_load_and_a_forget_at_once_lose_neither_change(self):
        other = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, other, True)
        gone = _job_dir(other, "job-b")
        workspace.load_jobs(self.ws, [self.root, other])
        late = _job_dir(self.root, "job-c")
        _job_dir(other, "job-d")                                          # first parsed after its root was forgotten
        made = [_job_dir(self.ws.imports_dir, n) for n in ("kept", "stray")]          # converted before: one a job root
        self.ws.job_roots = [self.root, other, made[0]]; workspace.save(self.ws)
        load_job = workspace.load_job

        def forget_meanwhile(ws, job_dir, *rest):                         # the other request, between read and write
            if job_dir == late:
                workspace.forget(workspace.load(self.home, self.ws.name), [other], [gone])
            return load_job(ws, job_dir, *rest)
        with patch.object(workspace, "load_job", side_effect=forget_meanwhile):
            workspace.load_jobs(self.ws, [self.root, other, *made])
        self.assertEqual(sorted(workspace.job_index(self.ws)), sorted([self.job_dir, late, made[0]]))

    def test_a_rename_names_its_kept_conversions_where_they_moved(self):
        """A conversion kept in its own ``imported/`` moves with the folder and is read there; an
        external root keeps its path; the parse of the old path goes."""
        kept, late = _job_dir(self.ws.imports_dir, "kept"), _job_dir(self.ws.imports_dir, "late")
        self.ws.roots, self.ws.job_roots = [self.root, kept], [self.root, kept, late]; workspace.save(self.ws)
        workspace.load_jobs(self.ws, [self.root, kept])
        workspace.load_job(self.ws, late, {})                               # parsed by a load the rename overtook: not in the index
        self.assertEqual(len(workspace.walked(self.ws)), 3)                 # a folder held twice is one
        old = self.ws.dir
        workspace.rename(self.home, self.ws, "moved")
        moved = [os.path.join(self.home, "moved", "imported", n) for n in ("kept", "late")]
        self.assertEqual((workspace.load(self.home, "moved").roots, workspace.load(self.home, "moved").job_roots),
                         ([self.root, moved[0]], [self.root, *moved]))
        self.assertEqual((self.ws.job_roots, workspace.walked(self.ws)), ([self.root, *moved], [self.root, *moved]))
        self.assertEqual(sorted(workspace.job_index(self.ws)), [self.job_dir])
        self.assertEqual(self.ws.n_cached, 1)
        self.assertFalse([p for p in workspace._DECODED if p.startswith(old + os.sep)])

    def test_a_rename_is_made_whole_when_its_parses_cannot_be_dropped(self):
        kept = _job_dir(self.ws.imports_dir, "kept")
        self.ws.job_roots = [kept]; workspace.save(self.ws)
        with patch.object(workspace, "_update_index", side_effect=PermissionError):
            workspace.rename(self.home, self.ws, "moved")
        again = workspace.load(self.home, "moved", strict=True)
        self.assertEqual((self.ws.name, again.job_roots), ("moved", [os.path.join(self.home, "moved", "imported", "kept")]))

    def test_a_rename_under_a_relative_home(self):
        here = os.getcwd(); os.chdir(self.home); self.addCleanup(os.chdir, here)
        ws = workspace.create("ws", [self.root], label="rel")
        kept = os.path.abspath(_job_dir(ws.imports_dir, "kept"))
        ws.job_roots = [kept]; workspace.save(ws)
        workspace.rename("ws", ws, "moved")
        os.chdir(here)                                                      # read again from elsewhere, by the absolute home
        again = workspace.load(os.path.join(self.home, "ws"), "moved", strict=True)
        self.assertEqual(workspace.walked(again), [self.root, os.path.join(self.home, "ws", "moved", "imported", "kept")])

    def test_two_renames_at_once_leave_one_parse(self):
        """A rename that starts while another drops its parses waits for it: none is left under a name passed through."""
        kept = _job_dir(self.ws.imports_dir, "kept")
        self.ws.job_roots = [kept]; workspace.save(self.ws)
        workspace.load_jobs(self.ws, workspace.walked(self.ws))
        paused, go, drop_moved = threading.Event(), threading.Event(), workspace._drop_moved

        def slow(*args):
            paused.set(); go.wait(5)
            return drop_moved(*args)
        with patch.object(workspace, "_drop_moved", side_effect=slow):
            first = threading.Thread(target=workspace.rename, args=(self.home, workspace.load(self.home, self.ws.name), "second"))
            first.start(); paused.wait(5)
            second = threading.Thread(target=workspace.rename, args=(self.home, workspace.load(self.home, "second"), "third"))
            second.start(); second.join(0.3); go.set(); first.join(5); second.join(5)
        final = workspace.load(self.home, "third")
        workspace.load_jobs(final, workspace.walked(final))
        self.assertEqual((sorted(workspace.job_index(final)), final.n_cached),
                         (sorted([self.job_dir, os.path.join(self.home, "third", "imported", "kept")]), 2))

    def test_a_slower_load_leaves_the_entry_a_newer_one_wrote(self):
        parse_job = parse.parse_job

        def newer_meanwhile(*args, **kwargs):                             # the other request, after this parse
            job = parse_job(*args, **kwargs)
            _job_dir(self.root, n=3); os.utime(self.job_dir, None)
            with patch.object(parse, "parse_job", parse_job):
                workspace.load_job(replace(self.ws), self.job_dir)
            return job
        with patch.object(parse, "parse_job", side_effect=newer_meanwhile):
            workspace.load_job(self.ws, self.job_dir)
        self.assertEqual(workspace.job_index(self.ws)[self.job_dir]["n_trials"], 3)

    def test_a_load_that_outlives_a_rename_makes_no_old_folder(self):
        write = workspace._write_cache

        def renamed(ws, *rest):                                           # the other request, before the index write
            kept = write(ws, *rest)
            workspace.rename(self.home, workspace.load(self.home, self.ws.name), "moved")
            return kept
        with patch.object(workspace, "_write_cache", side_effect=renamed), \
                patch.object(workspace, "_update_index", wraps=workspace._update_index) as index_write:
            workspace.load_job(self.ws, self.job_dir)
        self.assertEqual(index_write.call_count, 1)
        self.assertFalse(os.path.exists(self.ws.dir))

    def test_a_parse_that_outlives_a_rename_makes_no_old_folder(self):
        parse_job = parse.parse_job

        def renamed(*args, **kwargs):                                     # the other request, before the cache write
            job = parse_job(*args, **kwargs)
            workspace.rename(self.home, workspace.load(self.home, self.ws.name), "moved")
            return job
        with patch.object(parse, "parse_job", side_effect=renamed):
            job, from_cache = workspace.load_job(self.ws, self.job_dir)
        self.assertEqual((len(job.trials), from_cache), (2, False))
        self.assertFalse(os.path.exists(self.ws.dir))
        self.assertIsNone(workspace.load(self.home, self.ws.name, strict=True))     # the old name is free for a launch

    def test_a_late_write_never_reaches_a_workspace_made_under_its_old_name(self):
        """#798: a load paused in its parse while its workspace is renamed and another made under
        its name with other roots: its cache, index and counts writes are dropped."""
        other = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, other, True)
        new_job = _job_dir(other, "new-job")
        paused, go, parse_job = threading.Event(), threading.Event(), parse.parse_job

        def held_up(*args, **kwargs):
            job = parse_job(*args, **kwargs)
            if threading.current_thread().name == "old":
                paused.set(); go.wait(5)
            return job
        old = workspace.load(self.home, "c")
        with patch.object(parse, "parse_job", side_effect=held_up):
            loader = threading.Thread(target=workspace.load_jobs, args=(old, old.roots), name="old"); loader.start()
            self.assertTrue(paused.wait(5))
            workspace.rename(self.home, workspace.load(self.home, "c"), "moved")
            c = workspace.create(self.home, [other], label="c")
            workspace.load_jobs(c, c.roots)
            go.set(); loader.join(5)
        workspace.store_counts(old, "k", {"runs": 9, "checks": 9})                 # the Workspaces page's, as late
        self.assertEqual((sorted(workspace.job_index(c)), c.n_cached), ([new_job], 1))
        self.assertIsNone(workspace.stored_counts(c, "k"))
        self.assertEqual(workspace.clear_cache(old), 0)                             # nor a Refresh of the old one
        self.assertEqual(c.n_cached, 1)

    def test_a_refresh_waits_for_an_index_write_and_leaves_no_entry(self):
        inside, go = threading.Event(), threading.Event()
        write = workspace._write_index

        def held_up(ws, index):
            inside.set(); go.wait(5)
            write(ws, index)
        with patch.object(workspace, "_write_index", side_effect=held_up):
            writer = threading.Thread(target=workspace.load_job, args=(self.ws, self.job_dir)); writer.start()
            inside.wait(5)
            refresh = threading.Thread(target=workspace.clear_cache, args=(self.ws,)); refresh.start()
            refresh.join(0.2)                                             # held at the lock, or done before the write
            go.set(); writer.join(); refresh.join()
        self.assertEqual(workspace.job_index(self.ws), {})

    def test_a_refresh_between_a_parse_and_its_index_write_leaves_no_entry(self):
        write = workspace._write_cache

        def refreshed(ws, *rest):                                         # the other request, before the index lock is taken
            kept = write(ws, *rest)
            workspace.clear_cache(ws)
            return kept
        with patch.object(workspace, "_write_cache", side_effect=refreshed), \
                patch.object(workspace, "_update_index", wraps=workspace._update_index) as index_write:
            workspace.load_job(self.ws, self.job_dir)
        self.assertEqual(index_write.call_count, 1)
        self.assertEqual((workspace.job_index(self.ws), self.ws.n_cached), ({}, 0))
        self.assertFalse(workspace.load_job(self.ws, self.job_dir)[1])    # parsed again, and listed with its parse
        self.assertEqual((list(workspace.job_index(self.ws)), self.ws.n_cached), ([self.job_dir], 1))

    def test_corrupt_cache_falls_back_to_parse(self):
        workspace.load_job(self.ws, self.job_dir)
        path = workspace._cache_file(self.ws, self.job_dir)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("{not json")
        workspace._DECODED.clear()                       # a new process: only the file on disk
        job, from_cache = workspace.load_job(self.ws, self.job_dir)
        self.assertFalse(from_cache)
        self.assertEqual(len(job.trials), 2)


if __name__ == "__main__":
    unittest.main()
