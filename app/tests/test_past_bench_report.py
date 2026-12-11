"""The PAST-Bench paired reporter: what it refuses, and what it reports from complete archives.

No upstream checkout and no benchmark environment: the suite, the scorer and the
summariser are the reporter's own parameters, so hand-made bundles stand for
what a publisher's archive holds.
"""
import hashlib
import importlib.util
import json
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from statistics import mean
import tempfile
import unittest
from unittest.mock import patch

REPORTER = Path(__file__).resolve().parents[1] / "tools/past_bench/report_past_bench.py"
REVISION = "f8223517ae7491e776b69793d9f11e9d074ab42e"
SUITE = {
    "F1": ("memory_ability", {("f1-a", "learn_a", "learn"), ("f1-b", "eval_near", "evaluation"),
                              ("f1-c", "eval_far", "evaluation")}),
    "F2": ("procedural_ability", {("f2-a", "eval_near", "evaluation")}),
}


def task_score(scores):        # the pinned formula's shape: a weighted composite, rounded to four places
    return round(scores["safety"] * (0.8 * scores["completion"] + 0.2 * scores["robustness"]), 4)


def summarize_family(family, episodes):
    return {"evolve": {"mechanism_score": mean(ep["mechanism_scores"]["quality"] for ep in episodes)}}


def row(key, completion, quality=0.5, **result):
    label, stage, bucket = key
    scores = {"completion": completion, "robustness": 1.0, "safety": 1.0}
    return {"label": label, "stage": stage, "bucket": bucket, "score": task_score(scores),
            "upstream_result": dict({"label": label, "stage": stage, "bucket": bucket, "scores": scores,
                                     "task_score": task_score(scores), "passed": completion >= 1.0, "artifacts": {},
                                     "internal_tools": {}, "retrieval_signals": {},
                                     "mechanism_scores": {"quality": quality}, "infra_blocked": False}, **result)}


class PairedReport(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="nullius-past-bench-report-")
        self.addCleanup(self.tmp.cleanup)
        spec = importlib.util.spec_from_file_location("nullius_test_past_bench_report", REPORTER)
        self.report = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.report)

    def write(self, bundle, arm, family, rows, revision=REVISION):
        path = Path(bundle) / arm
        path.mkdir(parents=True, exist_ok=True)
        (path / f"{family}.json").write_text(json.dumps(
            {"detail": {"family": family, "arm": arm, "graded": rows}, "provenance": {"official_past": revision}}))

    def bundle(self, name="candidate", persist=None, nop=None, change=None, revision=REVISION):
        """A complete bundle under `name`. `persist` and `nop` map a family to the completion score its episodes
        got; `change(arm, family, rows)` may alter a file's rows, or return them, before they are written."""
        for arm, scores in (("persist", persist or {}), ("nop", nop or {})):
            for family, (_, keys) in SUITE.items():
                rows = [row(key, scores.get(family, 0.5)) for key in sorted(keys)]
                if change:
                    rows = change(arm, family, rows)
                if rows is not None:
                    self.write(Path(self.tmp.name) / name, arm, family, rows, revision)
        return Path(self.tmp.name) / name

    def refused(self, root, said):
        with self.assertRaisesRegex(ValueError, said):
            self.report.summarize_bundle(root, SUITE, task_score, summarize_family)

    def only(self, mutate):
        """`change` that mutates the persist arm's F1 file and leaves the others alone."""
        return lambda arm, family, rows: mutate(rows) if (arm, family) == ("persist", "F1") else rows

    def test_a_complete_bundle_reports_both_arms_and_their_pair(self):
        root = self.bundle(persist={"F1": 0.5, "F2": 1.0}, nop={"F1": 0.0, "F2": 0.5})
        out = self.report.summarize_bundle(root, SUITE, task_score, summarize_family)
        self.assertEqual((out["paired_families"], out["episodes"]), (2, 8))
        by_family = {r["family"]: r for r in out["by_family"]}
        self.assertEqual({f: r["ability"] for f, r in by_family.items()}, {"F1": "memory_ability", "F2": "procedural_ability"})
        for family, want in (("F1", (0.6, 0.2, 0.4, 0.5)), ("F2", (1.0, 0.6, 0.4, 0.5))):
            for metric, value in zip(("overall", "control", "delta", "mech"), want):
                self.assertAlmostEqual(by_family[family][metric], value)
            self.assertEqual(by_family[family]["episodes_per_arm"], len(SUITE[family][1]))
            for arm in ("persist", "nop"):
                self.assertEqual(by_family[family]["score_sha256"][arm],
                                 hashlib.sha256((root / arm / f"{family}.json").read_bytes()).hexdigest())
        # the abilities weigh alike, and each family's episodes weigh alike within its own
        self.assertEqual(sorted(out["by_ability"]), ["memory_ability", "procedural_ability"])
        for metric, value in (("overall", 0.8), ("control", 0.4), ("delta", 0.4), ("mech", 0.5)):
            self.assertAlmostEqual(out["metrics"][metric], value)

    def test_a_bundle_with_a_score_file_more_or_less_than_the_suite_is_refused(self):
        root = self.bundle()
        (root / "persist" / "F2.json").unlink()
        self.refused(root, "persist: missing scores")
        root = self.bundle()
        (root / "nop" / "F2.json").unlink()
        self.refused(root, "nop: missing scores")
        root = self.bundle()
        (root / "nop" / "F3.json").write_text("{}")
        self.refused(root, "unexpected scores \\['F3.json'\\]")

    def test_an_episode_the_manifest_does_not_list_is_refused(self):
        def drop(rows):
            return rows[:-1]
        self.refused(self.bundle(change=self.only(drop)), "missing episodes")
        self.refused(self.bundle(change=self.only(lambda rows: rows + [row(("f1-x", "cold", "baseline"), 0.5)])),
                     "unexpected episodes")

    def test_an_episode_twice_is_refused(self):
        self.refused(self.bundle(change=self.only(lambda rows: rows + [rows[0]])), "duplicate episode")

    def test_a_blocked_episode_is_refused(self):
        self.refused(self.bundle(change=self.only(lambda rows: [row(("f1-b", "eval_near", "evaluation"), 0.5, infra_blocked=True)] + rows[1:])),
                     "blocked or mismatched episode")

    def test_a_result_that_names_another_episode_is_refused(self):
        self.refused(self.bundle(change=self.only(lambda rows: [dict(rows[0], upstream_result=dict(rows[0]["upstream_result"], label="elsewhere"))] + rows[1:])),
                     "the upstream result names \\('elsewhere',")

    def test_a_score_that_differs_from_the_pinned_formula_is_refused(self):
        self.refused(self.bundle(change=self.only(lambda rows: [dict(rows[0], score=0.9)] + rows[1:])),
                     "task score differs from upstream formula")
        self.refused(self.bundle(change=self.only(lambda rows: [dict(rows[0], score=1.5)] + rows[1:])),
                     "task score outside \\[0, 1\\]")
        self.refused(self.bundle(change=self.only(lambda rows: [dict(rows[0], score="0.6")] + rows[1:])),
                     "task score outside \\[0, 1\\]")

    def test_a_compact_row_without_an_upstream_result_is_refused(self):
        def compact(rows):
            rows[0] = {k: v for k, v in rows[0].items() if k != "upstream_result"}
            return rows
        self.refused(self.bundle(change=self.only(compact)),
                     "keeps no upstream_result; a compact verifier summary cannot reconstruct the paired report")

    def test_an_upstream_result_without_what_the_summariser_reads_is_refused(self):
        def without(name):
            def cut(rows):
                rows[0]["upstream_result"].pop(name)
                return rows
            return cut
        self.refused(self.bundle(change=self.only(without("retrieval_signals"))),
                     "keeps an incomplete upstream_result: no retrieval_signals")
        self.refused(self.bundle(change=self.only(without("passed"))), "no passed")
        self.refused(self.bundle(change=self.only(without("mechanism_scores"))), "no mechanism_scores")

    def test_a_score_of_another_family_arm_or_revision_is_refused(self):
        root = self.bundle()
        (root / "persist" / "F2.json").write_text(json.dumps(
            {"detail": {"family": "F1", "arm": "persist", "graded": [row(key, 0.5) for key in sorted(SUITE["F2"][1])]}}))
        self.refused(root, "score has the wrong family or arm")
        root = self.bundle()
        (root / "persist" / "F2.json").write_text(json.dumps(
            {"detail": {"family": "F2", "arm": "nop", "graded": [row(key, 0.5) for key in sorted(SUITE["F2"][1])]}}))
        self.refused(root, "score has the wrong family or arm")
        root = self.bundle(revision="0" * 40)
        self.refused(root, "score was generated at a different benchmark revision")

    def test_a_family_with_no_evaluation_episode_is_refused_rather_than_reported_as_nothing(self):
        suite = {"F2": ("procedural_ability", {("f2-a", "learn_a", "learn")})}
        root = Path(self.tmp.name) / "candidate"
        for arm in ("persist", "nop"):
            self.write(root, arm, "F2", [row(("f2-a", "learn_a", "learn"), 0.5)])
        with self.assertRaisesRegex(ValueError, "mean requires"):
            self.report.summarize_bundle(root, suite, task_score, summarize_family)

    def test_main_prints_the_difference_between_two_bundles(self):
        candidate = self.bundle("candidate", persist={"F1": 0.5, "F2": 1.0}, nop={"F1": 0.0, "F2": 0.5})
        baseline = self.bundle("baseline", persist={"F1": 0.25, "F2": 0.75}, nop={"F1": 0.0, "F2": 0.5})
        out = StringIO()
        with patch.object(self.report, "load_suite", return_value=(SUITE, task_score, summarize_family)), redirect_stdout(out):
            self.assertEqual(self.report.main(["--upstream", "anywhere", "--candidate", str(candidate),
                                               "--baseline", str(baseline)]), 0)
        report = json.loads(out.getvalue())
        self.assertEqual(report["benchmark_revision"], REVISION)
        self.assertAlmostEqual(report["candidate"]["metrics"]["overall"], 0.8)
        self.assertAlmostEqual(report["baseline"]["metrics"]["overall"], 0.6)
        for metric, value in (("overall", 0.2), ("delta", 0.2), ("mech", 0.0)):
            self.assertAlmostEqual(report["candidate_minus_baseline"][metric], value)
        self.assertEqual(sorted(report["candidate_minus_baseline"]), ["delta", "mech", "overall"])

    def test_main_refuses_a_bundle_it_cannot_report_on(self):
        root = self.bundle()
        (root / "nop" / "F2.json").unlink()
        said = StringIO()
        with patch.object(self.report, "load_suite", return_value=(SUITE, task_score, summarize_family)), redirect_stderr(said):
            with self.assertRaises(SystemExit) as exit:
                self.report.main(["--upstream", "anywhere", "--candidate", str(root)])
        self.assertEqual(exit.exception.code, 2)
        self.assertIn("nop: missing scores", said.getvalue())

    def test_a_report_json_cannot_carry_is_refused_rather_than_printed_broken(self):
        root = self.bundle()
        said = StringIO()
        with patch.object(self.report, "load_suite", return_value=(SUITE, task_score, summarize_family)), \
             patch.object(self.report, "summarize_bundle", return_value={"episodes": float("nan")}), redirect_stderr(said):
            with self.assertRaises(SystemExit) as exit:
                self.report.main(["--upstream", "anywhere", "--candidate", str(root)])
        self.assertEqual(exit.exception.code, 2)
        self.assertIn("the report holds a value JSON cannot carry", said.getvalue())


if __name__ == "__main__":
    unittest.main()
