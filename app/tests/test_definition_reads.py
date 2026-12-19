"""Bounded catalogue reads preserve caller ownership and refresh between operations."""
import copy
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import shutil
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from nullius.standard.contract import definitions
from tests.test_standard_definitions import AGENT, BENCH


class Reading(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / "agents/bot/agent.json"
        self.path.parent.mkdir(parents=True)
        self.write(AGENT)

    def write(self, body):
        self.path.write_text(json.dumps(body))

    def load(self, **kw):
        return definitions.load("agent", str(self.root), **kw)

    def test_reads_once_but_nested_data_and_errors_belong_to_each_caller(self):
        broken = self.root / "agents/broken/agent.json"
        broken.parent.mkdir()
        broken.write_text("{")
        with patch.object(definitions, "_read", wraps=definitions._read) as read:
            with definitions.reading():
                got, bad = self.load()
                expected = copy.deepcopy((got, bad))
                got[0]["proven"].clear()
                got[0]["start"]["acp"].append("changed")
                got.clear()
                bad.clear()
                self.assertEqual(self.load(), expected)
                self.assertEqual(read.call_count, 2)
            self.load()
            self.assertEqual(read.call_count, 4)

    def test_new_scopes_and_unscoped_reads_see_edits_deletion_and_repaired_errors(self):
        with definitions.reading():
            self.assertEqual(self.load()[0][0]["label"], "Bot")
            self.write(dict(AGENT, label="Changed"))
            with definitions.reading():
                self.assertEqual(self.load()[0][0]["label"], "Changed")
            self.assertEqual(self.load()[0][0]["label"], "Bot")
        self.assertEqual(self.load()[0][0]["label"], "Changed")
        self.path.write_text("{")
        with definitions.reading():
            self.assertTrue(self.load()[1])
        self.write(AGENT)
        with definitions.reading():
            self.assertEqual(self.load()[1], [])
        self.path.unlink()
        with definitions.reading():
            self.assertEqual(self.load()[0], [])
            self.assertIn("missing", self.load()[1][0])

    def test_proof_changes_are_visible_to_the_next_operation(self):
        with definitions.reading():
            d = self.load()[0][0]
        offers = d["offers"]
        self.assertTrue(d["proven"])
        definitions.save(d, lambda work: work.update(proven={}))
        with definitions.reading():
            changed = self.load()[0][0]
        self.assertTrue(d["start"])
        self.assertEqual(changed["proven"], {})
        self.assertEqual(changed["offers"], offers)                  # what it can be given, whatever its kits scored

    def test_root_kind_and_version_selection_do_not_collide(self):
        other = self.root / "other"
        p = other / "agents/bot/agent.json"
        p.parent.mkdir(parents=True)
        p.write_text(json.dumps(dict(AGENT, label="Other")))
        bench = self.root / "benchmarks/toy/standard.json"
        bench.parent.mkdir(parents=True)
        bench.write_text(json.dumps(dict(BENCH, upstream={"license": "unknown"}, default="1",
                                         versions={"1": {}, "2": {}})))
        with definitions.reading():
            self.assertEqual(self.load()[0][0]["label"], "Bot")
            self.assertEqual(definitions.load("agent", str(other))[0][0]["label"], "Other")
            self.assertEqual(len(definitions.load("benchmark", str(self.root))[0]), 1)
            self.assertEqual(len(definitions.load("benchmark", str(self.root), every=True)[0]), 2)

    def test_relative_and_absolute_roots_keep_their_own_returned_paths(self):
        relative = os.path.relpath(self.root)
        expected = definitions.load("agent", relative)
        with definitions.reading():
            self.load()
            self.assertEqual(definitions.load("agent", relative), expected)

    def test_overlapping_operations_do_not_share_snapshots(self):
        read = threading.Event()
        changed = threading.Event()
        def first():
            with definitions.reading():
                before = self.load()
                read.set()
                self.assertTrue(changed.wait(5))
                self.assertEqual(self.load(), before)
                return before[0][0]["label"]
        def second():
            self.assertTrue(read.wait(5))
            try:
                self.write(dict(AGENT, label="Second"))
                with definitions.reading():
                    return self.load()[0][0]["label"]
            finally:
                changed.set()
        with ThreadPoolExecutor(max_workers=2) as pool:
            a, b = pool.submit(first), pool.submit(second)
            self.assertEqual((a.result(timeout=10), b.result(timeout=10)), ("Bot", "Second"))

    def test_user_overlay_switches_do_not_reuse_another_catalogue(self):
        user = self.root / "user"
        override = user / "agents/bot/agent.json"
        override.parent.mkdir(parents=True)
        override.write_text(json.dumps(dict(AGENT, label="Override")))
        with patch.object(definitions, "CATALOGUE", str(self.root)):
            with definitions.reading():
                with patch.dict(os.environ, NULLIUS_CATALOGUE=str(user)):
                    self.assertEqual(definitions.load("agent")[0][0]["label"], "Override")
                with patch.dict(os.environ, NULLIUS_CATALOGUE=str(self.root / "empty")):
                    self.assertEqual(definitions.load("agent")[0][0]["label"], "Bot")
            override.write_text("{")
            with definitions.reading(), patch.dict(os.environ, NULLIUS_CATALOGUE=str(user)):
                found, bad = definitions.load("agent")
                self.assertEqual(found, [])  # a broken override must never fall back to the bundle
                self.assertTrue(bad)

    def test_failure_restores_scope_and_does_not_cache_a_raised_exception(self):
        with self.assertRaisesRegex(RuntimeError, "render failed"):
            with definitions.reading():
                self.load()
                raise RuntimeError("render failed")
        self.write(dict(AGENT, label="Recovered"))
        self.assertEqual(self.load()[0][0]["label"], "Recovered")
        with definitions.reading(), patch.object(definitions, "_kits", side_effect=[ValueError("bad kit"), []]) as read:
            with self.assertRaisesRegex(ValueError, "bad kit"):
                definitions.kits()
            self.assertEqual(definitions.kits(), [])
            self.assertEqual(definitions.kits(), [])
            self.assertEqual(read.call_count, 2)

    def test_kit_returns_independent_data_and_refreshes(self):
        with patch.object(definitions, "_kits", return_value=[{"key": "toy", "skills": {"x": "X"}}]) as read:
            with definitions.reading():
                definitions.kits()[0]["skills"].clear()
                self.assertEqual(definitions.kits()[0]["skills"], {"x": "X"})
                self.assertEqual(read.call_count, 1)
            with definitions.reading():
                definitions.kits()
            self.assertEqual(read.call_count, 2)

    def test_port_lookup_copies_only_its_kit_and_cannot_poison_other_reads(self):
        with definitions.reading(), patch.object(definitions, "_kits", return_value=[
                {"key": "agent-task-v1", "skills": {"x": "X"}}]) as read:
            definitions.kit("agent.task/v1")["skills"].clear()
            self.assertEqual(definitions.kit("agent.task/v1")["skills"], {"x": "X"})
            self.assertEqual(definitions.kits()[0]["skills"], {"x": "X"})
            self.assertIsNone(definitions.kit("not-a-port"))
            self.assertEqual(read.call_count, 1)


class Unchanged(unittest.TestCase):
    """The catalogue is read again only once a file a load reads has changed."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.bundle, self.user = self.root / "bundle", self.root / "user"
        self.path = self.bundle / "agents/bot/agent.json"
        self.write(self.path, AGENT)
        for p in (patch.object(definitions, "CATALOGUE", str(self.bundle)), patch.dict(definitions._LOADS, clear=True),
                  patch.dict(os.environ, NULLIUS_HOME=str(self.root / "home"), NULLIUS_CATALOGUE=str(self.user))):
            p.start()
            self.addCleanup(p.stop)

    def write(self, path, body):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(body))

    def later(self):
        """The files are old enough to be kept."""
        return patch.object(definitions.time, "time_ns", return_value=time.time_ns() + 10**10)

    def reads(self, kind="agent"):
        with patch.object(definitions, "_read", wraps=definitions._read) as read:
            got = definitions.load(kind)
        self.assertEqual(got, definitions._load(kind, None, False))
        return read.call_count

    def test_a_second_load_reads_nothing_and_owns_its_data(self):
        with self.later():
            for _ in range(2):                  # the read that is kept, then the kept one
                definitions.load("agent")[0][0]["start"].clear()
            self.assertEqual(self.reads(), 0)

    def test_every_change_shows_on_the_next_load(self):
        def same_size_and_time():
            st = os.stat(self.path)
            self.path.write_text(self.path.read_text().replace('"Bot"', '"Bat"'))
            os.utime(self.path, ns=(st.st_atime_ns, st.st_mtime_ns))

        def proof():
            definitions.save(definitions.get("agent", "bot"), lambda d: d["proven"].clear())
        mine = self.user / "agents/mine/agent.json"
        changes = {
            "an edit": same_size_and_time,
            "a proof": proof,
            "a user entry": lambda: self.write(mine, dict(AGENT, key="mine", model=dict(AGENT["model"], files={"{home}/c": "c.tmpl"}))),
            "a file it names": lambda: (mine.parent / "c.tmpl").write_text("x"),
            "that file removed": lambda: (mine.parent / "c.tmpl").unlink(),
            "the entry removed": lambda: shutil.rmtree(mine.parent),
            "an invalid override": lambda: self.write(self.user / "agents/bot/agent.json", {}),
            "the bundled entry restored": lambda: definitions.use_bundled("agents", "bot"),
        }
        with self.later():
            definitions.load("agent")
            for what, change in changes.items():
                with self.subTest(what):
                    change()
                    self.assertGreater(self.reads(), 0)
                    self.assertEqual(self.reads(), 0)

    def test_a_benchmark_is_read_again_when_a_kit_changes(self):
        kit = self.root / "kits/toy/standard.json"
        self.write(kit, {})
        self.write(self.bundle / "benchmarks/toy/standard.json", BENCH)
        with self.later(), patch.object(definitions, "KITS", str(self.root / "kits")):
            definitions.load("benchmark")
            self.assertEqual(self.reads("benchmark"), 0)
            self.write(kit, {"key": "toy"})
            self.assertGreater(self.reads("benchmark"), 0)

    def test_a_file_just_changed_or_behind_a_folder_link_is_not_kept(self):
        definitions.load("agent")
        self.assertGreater(self.reads(), 0)
        (self.path.parent / "linked").symlink_to(self.root, target_is_directory=True)
        with self.later():
            definitions.load("agent")
            self.assertGreater(self.reads(), 0)
