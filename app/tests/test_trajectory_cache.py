"""Parsed trajectory reuse stays bounded, current and private to each caller."""
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from nullius.traces import trajectory


class ParsedTrajectories(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root / "trajectory.json"
        self.addCleanup(trajectory._PARSED.clear)
        trajectory._PARSED.clear()
        self.write()

    def write(self, message="first", path=None):
        (path or self.path).write_text(json.dumps({"steps": [{"step_id": 9, "source": "agent", "message": message,
            "tool_calls": [{"function_name": "Read", "tool_call_id": "c", "arguments": {"token": "abcdefghijk"}}]}],
            "final_metrics": {"extra": {"note": [1]}}}))

    def test_hits_preserve_redaction_and_return_independent_nested_data(self):
        with patch.object(trajectory, "_parse", wraps=trajectory._parse) as parse:
            first = trajectory.load(self.path)
            expected = trajectory.load(self.path)
            first.steps[0].message = "changed"
            first.steps[0].tool_calls[0]["name"] = "changed"
            first.final_metrics["extra"]["note"].append(2)
            first.category_freq.clear()
            self.assertEqual(trajectory.load(self.path), expected)
            self.assertEqual(parse.call_count, 1)
        self.assertIn("[REDACTED]", expected.calls[0]["arguments"])
        self.assertNotIn("abcdefghijk", expected.calls[0]["arguments"])
        self.assertIs(expected.steps[0].tool_calls[0], expected.calls[0])

    def test_rewrite_same_size_and_mtime_and_atomic_replacement_refresh(self):
        self.assertEqual(trajectory.load(self.path).steps[0].message, "first")
        st = self.path.stat()
        self.write("other")
        os.utime(self.path, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertEqual(self.path.stat().st_size, st.st_size)
        self.assertEqual(trajectory.load(self.path).steps[0].message, "other")
        replacement = self.root / "replacement.json"
        self.write("third", replacement)
        os.utime(replacement, ns=(st.st_atime_ns, st.st_mtime_ns))
        os.replace(replacement, self.path)
        self.assertEqual(trajectory.load(self.path).steps[0].message, "third")
        self.assertEqual(len(trajectory._PARSED), 1)

    def test_appends_and_symlink_retargeting_refresh(self):
        other = self.root / "other.json"
        self.write("other", other)
        link = self.root / "link.json"
        link.symlink_to(self.path)
        self.assertEqual(trajectory.load(link).steps[0].message, "first")
        link.unlink(); link.symlink_to(other)
        self.assertEqual(trajectory.load(link).steps[0].message, "other")
        doc = json.loads(other.read_text())
        doc["steps"].append({"step_id": 10, "message": "appended"})
        other.write_text(json.dumps(doc))
        self.assertEqual(trajectory.load(link).n_steps, 2)

    def test_missing_denied_and_malformed_files_never_serve_a_previous_value(self):
        trajectory.load(self.path)
        with patch("builtins.open", side_effect=PermissionError("denied")):
            self.assertIn("denied", trajectory.load(self.path).error)
        self.assertEqual(len(trajectory._PARSED), 0)
        self.assertFalse(trajectory.load(self.path).error)
        self.path.unlink()
        self.assertTrue(trajectory.load(self.path).error)
        for raw in (b'{', b'\xff'):
            self.path.write_bytes(raw)
            self.assertTrue(trajectory.load(self.path).error)
            self.assertEqual(len(trajectory._PARSED), 0)
            self.write("repaired")
            self.assertEqual(trajectory.load(self.path).steps[0].message, "repaired")

    def test_parent_after_symlink_keeps_filesystem_path_resolution(self):
        nested = self.root / "nested"
        (nested / "child").mkdir(parents=True)
        (self.root / "alias").symlink_to(nested / "child", target_is_directory=True)
        target = nested / "trajectory.json"
        self.write("symlink parent", target)
        absolute = str(self.root / "alias/../trajectory.json")
        relative = os.path.join(os.path.relpath(self.root), "alias/../trajectory.json")
        for path in (absolute, relative):
            self.assertEqual(trajectory.load(path).steps[0].message, "symlink parent")
            self.assertEqual(trajectory.load(path).steps[0].message, "symlink parent")
        self.write("updated target", target)
        for path in (absolute, relative):
            self.assertEqual(trajectory.load(path).steps[0].message, "updated target")
        self.assertEqual(trajectory.load(self.path).steps[0].message, "first")

    def test_write_during_parse_is_not_retained(self):
        original = trajectory._parse
        def changed(data):
            self.write("updated while parsing")
            return original(data)
        with patch.object(trajectory, "_parse", side_effect=changed):
            self.assertEqual(trajectory.load(self.path).steps[0].message, "first")
        self.assertEqual(len(trajectory._PARSED), 0)
        self.assertEqual(trajectory.load(self.path).steps[0].message, "updated while parsing")

    def test_parse_exception_releases_locks_and_is_not_retained(self):
        with patch.object(trajectory, "_parse", side_effect=RuntimeError("parse failed")):
            with self.assertRaisesRegex(RuntimeError, "parse failed"):
                trajectory.load(self.path)
        self.assertEqual(len(trajectory._PARSED), 0)
        with ThreadPoolExecutor(max_workers=1) as pool:
            self.assertEqual(pool.submit(trajectory.load, self.path).result(timeout=5).n_steps, 1)

    def test_simultaneous_readers_parse_once_and_own_their_results(self):
        ready = threading.Barrier(4)
        def read():
            ready.wait(timeout=5)
            return trajectory.load(self.path)
        with patch.object(trajectory, "_parse", wraps=trajectory._parse) as parse:
            with ThreadPoolExecutor(max_workers=4) as pool:
                values = list(pool.map(lambda _: read(), range(4)))
            self.assertEqual(parse.call_count, 1)
        values[0].steps[0].tool_calls.clear()
        for value in values[1:]:
            self.assertEqual(len(value.steps[0].tool_calls), 1)
        self.assertEqual(len(trajectory.load(self.path).steps[0].tool_calls), 1)

    def test_entry_eviction_is_lru_and_memory_budget_is_enforced(self):
        paths = [self.root / f"{i}.json" for i in range(3)]
        for p in paths:
            self.write(path=p)
        with patch.object(trajectory, "_PARSED_MAX", 2):
            for p in (paths[0], paths[1], paths[0], paths[2]):
                trajectory.load(p)
            self.assertEqual(list(trajectory._PARSED), [str(paths[0]), str(paths[2])])
        size = next(iter(trajectory._PARSED.values()))[2]
        trajectory._PARSED.clear()
        with patch.object(trajectory, "_PARSED_BYTES", size * 3 // 2):
            for p in paths:
                trajectory.load(p)
            self.assertEqual(len(trajectory._PARSED), 1)
            self.assertLessEqual(sum(v[2] for v in trajectory._PARSED.values()), size * 3 // 2)
        trajectory._PARSED.clear()
        with patch.object(trajectory, "_PARSED_BYTES", 1), patch.object(trajectory, "_parse", wraps=trajectory._parse) as parse:
            self.assertEqual(trajectory.load(paths[0]).n_steps, 1)
            trajectory.load(paths[0])
            self.assertEqual(parse.call_count, 2)
            self.assertEqual(len(trajectory._PARSED), 0)

    def test_parsed_graph_larger_than_budget_is_not_retained(self):
        source_size = self.path.stat().st_size
        with patch.object(trajectory, "_PARSED_BYTES", source_size + 1):
            self.assertEqual(trajectory.load(self.path).n_steps, 1)
            self.assertEqual(len(trajectory._PARSED), 0)

    def test_deep_valid_metadata_loads_uncached_with_caller_owned_data(self):
        nested = '{"nested":' * 500 + '"leaf"' + '}' * 500
        self.path.write_text('{"steps":[],"final_metrics":{"extra":{"data":' + nested + '}}}')
        first = trajectory.load(self.path)
        self.assertFalse(first.error)
        first.final_metrics["extra"]["data"]["nested"] = "changed"
        second = trajectory.load(self.path)
        value = second.final_metrics["extra"]["data"]
        for _ in range(500):
            value = value["nested"]
        self.assertEqual(value, "leaf")
        self.assertEqual(len(trajectory._PARSED), 0)

    def test_copy_failure_on_a_hit_reparses_and_releases_the_cached_graph(self):
        trajectory.load(self.path)
        retained = trajectory._PARSED[str(self.path)][1]
        with patch.object(trajectory, "deepcopy", side_effect=RecursionError):
            got = trajectory.load(self.path)
        self.assertIsNot(got, retained)
        self.assertEqual(got.steps[0].message, "first")
        self.assertEqual(len(trajectory._PARSED), 0)
        got.steps[0].message = "changed"
        self.assertEqual(trajectory.load(self.path).steps[0].message, "first")
