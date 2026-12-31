"""PAST-Bench's Original setup: the upstream runner's own results, read into the family's buckets.

No upstream install, no model and no CLI: a sequence_results.json in the
upstream's shape stands for what `past-bench evolve` writes.
"""
import importlib.util
import json
import os
import runpy
import sys
from pathlib import Path
import tempfile
import unittest
from typing import Any
from unittest.mock import Mock, patch

try:
    import yaml  # noqa: F401  (the driver's own dependency, installed with it)
except ImportError:
    yaml = None


DRIVER = Path(__file__).resolve().parents[1] / "nullius/catalogue/benchmarks/past-bench/driver.py"


class PastBenchService(unittest.TestCase):
    def test_service_resolves_annotations_in_its_own_module(self):
        serve = runpy.run_path(str(DRIVER.with_name("serve.py")))
        uvicorn = Mock()
        with tempfile.TemporaryDirectory() as repo, patch.object(sys, "path", sys.path.copy()), \
                patch.dict(sys.modules, uvicorn=uvicorn):
            Path(repo, "server.py").write_text(
                "from typing import Any, get_type_hints\n"
                "class Update:\n"
                "    payload: 'dict[str, Any]'\n"
                "app = get_type_hints(Update)['payload']\n"
            )
            serve["main"](["serve.py", repo, "server.py", "41001"])
            self.assertEqual(uvicorn.run.call_args.args[0], dict[str, Any])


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

    def test_prelude_leaves_tool_access_to_the_agent(self):
        self.assertNotIn("mcp", self.driver.PRELUDE.lower())
        self.assertIn("reply READY", self.driver.PRELUDE)

    def test_sequential_skips_only_learning_anchors(self):
        driver = self.driver
        for policy in ("workspace", "sequential"):
            ws = self.root / policy
            ws.mkdir()
            marker = ws / "state.txt"
            marker.write_text("initial")
            def episode(stage, save="", load="", persist=True):
                return dict(signal="memory", bucket="evaluation", stage=stage, save_anchor=save,
                            load_anchor=load, label=stage, dir=ws, yaml=ws/"task.yaml", task={},
                            prompt=stage, fresh=bool(load), persistence=persist)
            sequence = [episode("learn", save="learned"), episode("eval_near", load="learned"),
                        episode("eval_far", load="learned"), episode("control", persist=False)]
            env = {"NULLIUS_OPTION_HISTORY_POLICY": policy} if policy == "sequential" else {}
            with self.subTest(policy=policy), patch.dict(os.environ, env, clear=True), patch.object(
                    driver, "episodes", return_value=sequence), patch.object(
                    driver.mock, "Episode"), patch.object(driver, "tools_for", return_value=[]):
                driver.setup(policy, str(ws))
                state = driver.STATE[policy]
                self.assertEqual(state["history_policy"], policy)
                def advance():
                    return driver.turn(policy, str(ws), [{"role": "agent", "text": "ok"}])
                self.assertEqual(advance()["message"], "learn")
                marker.write_text("learn")
                self.assertTrue(advance()["restart"])
                self.assertEqual(marker.read_text(), "learn")
                anchor = state["state"] / "anchors" / "learned.tar"
                self.assertEqual(anchor.exists(), policy == "workspace")
                marker.write_text("near")
                self.assertTrue(advance()["restart"])
                self.assertEqual(marker.read_text(), "near" if policy == "sequential" else "learn")
                self.assertTrue(advance()["restart"])
                self.assertEqual(marker.read_text(), "initial")
                self.assertTrue(advance()["done"])
                with patch.object(driver, "upstream", return_value={"LLMJudge": lambda **kw: None}), \
                        patch.object(driver, "grade", return_value=(0.8, {"scores": {}, "passed": True})):
                    report = driver.score(policy, str(ws), [], None, judge=dict(model="m", key="", base_url=""))
                detail = report["detail"]
                self.assertEqual(report["reward"], 0.8)
                if policy == "sequential":
                    self.assertFalse(detail["learning_snapshot_restored"])
                    self.assertIn("not independent", detail["history_note"])
                    self.assertEqual(detail["graded"][2]["skipped_load_anchor"], "learned")
                    self.assertTrue(detail["graded"][3]["initial_workspace_reset"])
                else:
                    self.assertNotIn("history_note", detail)

    def test_history_policy_rejects_typos(self):
        with patch.dict(os.environ, NULLIUS_OPTION_HISTORY_POLICY="typo"), patch.object(
                self.driver, "episodes", return_value=[]), self.assertRaisesRegex(ValueError, "history policy"):
            self.driver.setup("test", str(self.root))

    def test_no_updates_keeps_original_scores_and_separates_memory_diagnostic(self):
        signals = ["memory", "memory", "memory", "memory", "skill", "session_search", "mixed", "memory"]
        buckets = ["baseline", "learn", "control"] + ["evaluation"] * 5
        rows = [dict(label=str(i), bucket=b, stage="eval_near" if b == "evaluation" else b,
                     score=0.8, passed=True) for i,b in enumerate(buckets)]
        rows[-1] = dict(label="7", bucket="evaluation", stage="eval_far", score=0.0, error="grader failed")
        entries = [{"signal": signal} for signal in signals]
        report = self.driver.reported_scores(rows, entries, "no-updates")
        detail = report["detail"]
        raw = self.driver.summary(rows)
        self.assertEqual(report["reward"], 0.64)
        self.assertEqual(report["parts"], raw["parts"])
        for key, value in raw["detail"].items():
            self.assertEqual(detail[key], value, key)
        self.assertEqual(detail["graded"][3]["score"], 0.8)
        self.assertTrue(detail["graded"][3]["passed"])
        self.assertEqual(detail["score_source"], "upstream")
        self.assertEqual(detail["grading_errors"], 1)
        self.assertEqual(detail["no_updates_diagnostic"], {"reward": 0.48, "zeroed_episode_numbers": [4]})
        self.assertEqual(self.driver.reported_scores(rows, entries, "upstream"), self.driver.summary(rows))
        with self.assertRaises(ValueError):
            self.driver.reported_scores(rows, entries, "typo")

    def test_no_updates_suppresses_memory_observation_only(self):
        for policy, signal, observe in (("no-updates", "memory", False), ("upstream", "memory", True),
                                         ("no-updates", "skill", True), ("no-updates", "session_search", True)):
            episode = dict(signal=signal, bucket="evaluation", stage="eval_near", save_anchor="",
                           label="example", dir=self.root, yaml=self.root/"task.yaml", prompt="question")
            with self.subTest(policy=policy, signal=signal), patch.dict(
                    os.environ, NULLIUS_OPTION_MEMORY_POLICY=policy), patch.object(
                    self.driver, "episodes", return_value=[episode]), patch.object(self.driver, "open_episode"):
                unit = "test_" + policy + signal
                workspace = str(self.root / unit)
                result = self.driver.setup(unit, workspace)
                self.assertEqual(result["observe_persistence"], observe)
                state = self.driver.STATE[unit]
                state["index"] = 0
                self.driver.capture(state, "answer", {"marker": True})
                observed = state["evidence"][0]["persistence"]
                self.assertEqual(observed, {"marker": True} if observe else None)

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


if __name__ == "__main__":
    unittest.main()
