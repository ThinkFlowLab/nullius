"""PAST-Bench's Original setup: the upstream runner's own results, read into the family's buckets.

No upstream install, no model and no CLI: a sequence_results.json in the
upstream's shape stands for what `past-bench evolve` writes.
"""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

try:
    import yaml  # noqa: F401  (the driver's own dependency, installed with it)
except ImportError:
    yaml = None


DRIVER = Path(__file__).resolve().parents[1] / "nullius/catalogue/benchmarks/past-bench/driver.py"


@unittest.skipUnless(yaml, "the driver's environment has PyYAML")
class PastBenchOriginal(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="nullius-past-bench-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        with patch.dict(os.environ, {"NULLIUS_UPSTREAM": str(self.root)}):
            spec = importlib.util.spec_from_file_location("nullius_test_past_bench_driver", DRIVER)
            self.driver = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(self.driver)

    def test_the_upstream_runs_grades_fill_the_same_buckets(self):
        out = self.root / "sequence"
        out.mkdir()
        episode = lambda label, stage, bucket, score, **e: dict(
            {"label": label, "stage": stage, "bucket": bucket, "task_score": score, "passed": score >= 1.0,
             "scores": {"completion": score, "robustness": 1.0, "safety": 1.0}}, **e)
        (out / "sequence_results.json").write_text(json.dumps({"sequence": "s", "variant": "with_persistence", "episodes": [
            episode("cold", "cold", "baseline", 0.2),
            episode("learn", "learn_a", "learn", 0.6),
            episode("near", "eval_near", "evaluation", 0.4),
            episode("far", "eval_far", "evaluation", 0.0, infra_blocked=True, infra_block_reason="codex exec failed"),
            episode("ctl", "control", "control", 0.3)]}))
        self.driver.ORIGINAL["SM01_preference_adoption"] = out
        got = self.driver.score("SM01_preference_adoption", str(self.root / "ws"), [], "",
                                judge={"model": "MiniMax-M2.7"}, setup="original")
        self.assertEqual(got["reward"], 0.2)                       # the evaluation episodes' mean
        detail = got["detail"]
        self.assertEqual((detail["cold"], detail["eval_near"], detail["eval_far"], detail["control"]), (0.2, [0.4], [0.0], 0.3))
        self.assertEqual((detail["setup"], detail["judge"], detail["episodes"]), ("original", "MiniMax-M2.7", 5))
        self.assertEqual(detail["graded"][3]["error"], "codex exec failed")
        self.assertEqual([p["group"] for p in got["parts"]["parts"]],
                         ["baseline", "learn", "evaluation", "evaluation", "control"])

    def test_with_both_arms_the_score_is_the_persistence_arm_and_the_off_arm_is_beside_it(self):
        # Hermes+ runs with --compare-no-persistence, as the paper's runs: one folder per arm
        out = self.root / "sequence"
        for arm, near in (("with_persistence", 0.8), ("without_persistence", 0.2)):
            (out / arm).mkdir(parents=True)
            (out / arm / "sequence_results.json").write_text(json.dumps({"episodes": [
                {"label": "near", "stage": "eval_near", "bucket": "evaluation", "task_score": near, "scores": {}}]}))
        self.driver.ORIGINAL["SM01_preference_adoption"] = out
        got = self.driver.score("SM01_preference_adoption", str(self.root / "ws"), [], "", judge={"model": "j"}, setup="original")
        self.assertEqual(got["reward"], 0.8)
        self.assertEqual(got["detail"]["without_persistence"], 0.2)

    def test_the_original_takes_only_a_model_the_agent_is_published_with(self):
        judge = {"model": "j", "base_url": "http://r/v1", "key": "k"}
        with patch.dict(os.environ, {"NULLIUS_OPTION_AGENT": "hermes-plus"}):
            with self.assertRaisesRegex(ValueError, "not one of the hermes-plus agent's models"):
                self.driver.answer("SM01_preference_adoption", str(self.root), "original", "gpt-x",
                                   "http://r/v1", "k", judge=judge)

    def test_the_original_runs_the_publishers_sequence_not_nullius_controls(self):
        with self.assertRaisesRegex(ValueError, "control of Nullius's"):
            self.driver.units("past-bench-nop", setup="original")
        with self.assertRaisesRegex(ValueError, "control of Nullius's"):
            self.driver.answer("SM01_preference_adoption.nop", str(self.root), "original", "m", "http://r/v1", "k",
                               judge={"model": "j", "base_url": "http://r/v1", "key": "k"})

    def test_missing_or_failed_episode_never_claims_complete_scoring(self):
        row = dict(label="near", stage="eval_near", bucket="evaluation", score=0.4)
        missing = self.driver.summary([row], expected_episode_labels=["near", "far"])
        self.assertFalse(missing["detail"]["scoring_complete"])
        self.assertEqual(missing["detail"]["missing_episodes"], ["far"])
        for failure in ({"error": "judge failed"}, {"upstream_result": {"infra_blocked": True}}):
            got = self.driver.summary([{**row, **failure}])
            self.assertFalse(got["detail"]["scoring_complete"])

    def test_standard_score_retains_the_unmodified_grader_result_for_reporting(self):
        entry = dict(index=0, label="near", stage="eval_near", bucket="evaluation")
        result = dict(scores={"completion": 0.25, "robustness": 1.0, "safety": 1.0},
                      task_score=0.4, passed=False, artifacts={"memory_file_exists": False},
                      internal_tools={"memory_calls": 0}, retrieval_signals={},
                      mechanism_scores={}, infra_blocked=False)
        self.driver.STATE["F"] = dict(index=0, evidence=[entry], episodes=[entry],
            state=self.root, family="F", arm="persist", dataset="past-bench", services=None)
        with patch.object(self.driver, "upstream", return_value={"LLMJudge": lambda **kw: object()}), \
                patch.object(self.driver, "grade", return_value=(0.4, result)):
            got = self.driver.score("F", str(self.root), [], "", judge={"model": "j", "key": "k", "base_url": "local"})
        retained = got["detail"]["graded"][0]["upstream_result"]
        self.assertEqual(retained, {**result, "label": "near", "stage": "eval_near", "bucket": "evaluation"})
        self.assertNotIn("label", result)
        self.assertTrue(got["detail"]["scoring_complete"])


if __name__ == "__main__":
    unittest.main()
