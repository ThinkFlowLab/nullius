"""Pinned task lists retain order and refuse changed data or grader code."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


PATH = Path(__file__).resolve().parents[1] / "nullius/catalogue/benchmarks/longmemeval/manifest.py"
spec = importlib.util.spec_from_file_location("longmemeval_manifest", PATH)
manifest = importlib.util.module_from_spec(spec)
spec.loader.exec_module(manifest)


class Manifest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.data = self.root / "data.json"
        self.data.write_text(json.dumps([self.question("second"), self.question("first_abs")]))
        for name in ("grader.py", "driver.py", "standard.json", "manifest.py"):
            (self.root / name).write_text(name)
        self.lane = {"dataset_sha256": manifest.sha256(self.data), "expected_questions": 2,
                     "upstream_files": {"grader.py": manifest.sha256(self.root / "grader.py")},
                     "smoke": ["first_abs"]}
        self.write_lane()
        self.here = patch.object(manifest, "HERE", self.root)
        self.here.start()
        self.addCleanup(self.here.stop)

    def question(self, name):
        return {"question_id": name, "question_type": "single-session-user", "question": "PRIVATE QUESTION",
                "answer": "PRIVATE ANSWER", "answer_session_ids": ["PRIVATE EVIDENCE"],
                "haystack_session_ids": ["s1"], "haystack_dates": ["2023/01/01"],
                "haystack_sessions": [[{"role": "user", "content": "PRIVATE HISTORY"}]]}

    def write_lane(self):
        (self.root / "lane.json").write_text(json.dumps(self.lane))

    def test_full_smoke_and_cases_order_without_hidden_material(self):
        original = self.data.read_bytes()
        for scope, cases, expected in [("full", (), ["second", "first_abs"]),
                                       ("smoke", (), ["first_abs"]),
                                       ("cases", ["first_abs", "second"], ["first_abs", "second"])]:
            got = manifest.manifest(self.data, self.root, scope, cases)
            self.assertEqual(got["units"], expected)
            self.assertNotIn("PRIVATE", json.dumps(got))
            self.assertEqual(got["counts"]["questions"], len(expected))
            self.assertEqual(self.data.read_bytes(), original)

    def test_selection_errors_are_explicit(self):
        for scope, cases in [("cases", []), ("cases", ["second", "second"]),
                             ("cases", ["unknown"]), ("full", ["second"])]:
            with self.subTest(scope=scope, cases=cases), self.assertRaises(ValueError):
                manifest.manifest(self.data, self.root, scope, cases)

    def test_dataset_and_grader_mutations_are_refused(self):
        self.data.write_text(self.data.read_text() + "\n")
        with self.assertRaisesRegex(ValueError, "dataset sha256"):
            manifest.manifest(self.data, self.root, "full")
        self.lane["dataset_sha256"] = manifest.sha256(self.data)
        self.write_lane()
        (self.root / "grader.py").write_text("changed grader")
        with self.assertRaisesRegex(ValueError, "upstream file"):
            manifest.manifest(self.data, self.root, "full")

    def test_duplicate_question_ids_are_refused_even_with_matching_file_hash(self):
        self.data.write_text(json.dumps([self.question("same"), self.question("same")]))
        self.lane["dataset_sha256"] = manifest.sha256(self.data)
        self.write_lane()
        with self.assertRaisesRegex(ValueError, "duplicate question id"):
            manifest.manifest(self.data, self.root, "full")
