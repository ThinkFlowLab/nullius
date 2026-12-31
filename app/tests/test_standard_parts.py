"""A standard trial scored over several parts weighs as many in the job's mean.

LoCoMo's Original setup scores a whole conversation at once, 81 to 199
questions each; the paper's number is over every question. The driver says
how many parts a score covers (``parts``), and the reader, which already
weighs by ``verifier_result.parts.n``, then gives the paper's number.
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest

from nullius.runs import parse
from nullius.standard.runner import job

BENCH = {"key": "locomo", "family": "module", "needs": [], "score": {"kind": "score", "says": "mean token F1"}}


class Parts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="nullius-parts-"); self.addCleanup(shutil.rmtree, self.tmp, True)
        self.job = os.path.join(self.tmp, "job"); os.makedirs(self.job)
        with open(os.path.join(self.job, "config.json"), "w") as f:
            json.dump({"job_name": "job", "runner": "standard"}, f)

    def trial(self, name, f1s, **more):
        d = os.path.join(self.job, name)
        parts = {"n": len(f1s), "by": "category",
                 "parts": [{"n": i + 1, "text": f"q{i}", "group": 1 + i % 2, "score": s} for i, s in enumerate(f1s)]}
        job.write_trial(d, job="job", bench=BENCH, other={"key": "original", "_kind": "upstream"}, model="m", unit=name,
                        t0=0, t1=1, produce=(0, 1), score={"reward": sum(f1s) / len(f1s), "parts": parts, "detail": {}, **more},
                        exception=None, calls=[], trajectory=None)
        return d

    def test_pass_parts_agree_on_disk_and_in_the_live_feed(self):
        bench = dict(BENCH, score={"kind": "pass", "says": "all correct"})
        score = {"reward": 0, "parts": {"n": 4, "right": 3}}
        job.write_trial(os.path.join(self.job, "case"), job="job", bench=bench, other={"key": "original", "_kind": "upstream"},
                        model="m", unit="case", t0=0, t1=1, produce=(0, 1), score=score, exception=None, calls=[], trajectory=None)
        parsed = parse.parse_job(self.job)
        self.assertEqual((parsed.n_resolved, parsed.part_totals["n_parts_right"], parsed.adjusted_solve_rate), (0, 3, 0.0))
        for reward, right in ((1.0, 3), (0.0, 4)):
            bad = {"reward": reward, "parts": {"n": 4, "right": right}}
            self.assertNotIn("right", job.feed_outcome("pass", bad, None))
        end = job.feed_outcome("pass", score, None)
        self.assertEqual((end["outcome"], end["right"], end["parts"]), ("unresolved", 3, 4))

    def test_a_stopped_score_says_so_in_the_result(self):
        for name, score in (("stopped", {"reward": 0.5, "stopped": "batch cap"}), ("whole", {"reward": 0.5})):
            job.write_trial(os.path.join(self.job, name), job="job", bench=BENCH, other={"key": "original", "_kind": "upstream"},
                            model="m", unit=name, t0=0, t1=1, produce=(0, 1), score=score, exception=None, calls=[], trajectory=None)
        with open(os.path.join(self.job, "stopped", "result.json")) as f:
            self.assertEqual(json.load(f)["verifier_result"]["stopped"], "batch cap")
        with open(os.path.join(self.job, "whole", "result.json")) as f:
            self.assertNotIn("stopped", json.load(f)["verifier_result"])

    def test_the_mean_is_over_every_question(self):
        self.trial("conv-a", [1.0] * 4)                 # 4 questions, all right
        self.trial("conv-b", [0.0] * 12)                # 12 questions, all wrong
        j = parse.parse_job(self.job)
        self.assertAlmostEqual(j.mean_score, 4 / 16)    # not (1.0 + 0.0) / 2
        self.assertEqual(sorted(g["group"] for g in j.score_by_group), ["1", "2"])
        with open(os.path.join(self.job, "conv-a", "verifier", "score.json")) as f:
            self.assertNotIn("parts", json.load(f))      # the parts live in parts.json, said once

    def test_score_attempts_are_best_per_input_then_equal_weight_per_task(self):
        from nullius.standard.runner import merge
        records = []
        # Task A has two inputs; task B one. Either answer solves A's first input.
        for unit, group, scores in (("a1", "A", [0, 1]), ("a2", "A", [0, 0]), ("b1", "B", [1, 1])):
            for i, score in enumerate(scores):
                d = os.path.join(self.job, unit + str(i))
                job.write_trial(d, job="job", bench=BENCH, other={"key": "agent"}, model="m", unit=unit,
                                t0=0, t1=1, produce=(0, 1), score={"reward": score, "group": group},
                                exception=None, calls=[], trajectory=None)
                with open(os.path.join(d, "result.json")) as f:
                    records.append(json.load(f))
        summary = job.score_summary(records, 2)
        self.assertEqual(summary["attempts"], 2)
        self.assertEqual(summary["mean"], .5)
        self.assertAlmostEqual(summary["best"], 2 / 3)
        self.assertEqual(summary["grouped_mean"], .625)
        self.assertEqual(summary["grouped_best"], .75)
        self.assertIsNone(job.pass_hat(records))
        job.write_result(self.job, "job", 0, 1, records, 6, repeat=2)
        with open(os.path.join(self.job, "result.json")) as f:
            self.assertEqual(json.load(f)["score_summary"], summary)
        parsed = parse.parse_job(self.job)
        self.assertEqual(parsed.mean_score, .5)  # old headline is unchanged
        self.assertEqual(parsed.score_summary, summary)
        merged = merge.result_of([{"result": {"score_summary": summary}, "trials": records}], records)
        self.assertEqual(merged["score_summary"], summary)

    def test_score_summary_excludes_incomplete_invalid_and_inconsistent_groups(self):
        from nullius.runs.attempts import score_summary
        rows = [("a", "A", .2), ("a", "A", .8), ("b", "B", .5), ("b", "B", None),
                ("c", "C", 1), ("d", "D", float("nan")), ("d", "D", 1)]
        summary = score_summary(rows, 2)
        self.assertEqual((summary["units"], summary["excluded_units"]), (1, 3))
        self.assertEqual((summary["mean"], summary["best"]), (.5, .8))
        self.assertEqual((summary["groups"], summary["excluded_groups"]), (1, 3))
        self.assertIsNone(score_summary([("a", None, 1)], 2))
        changed = score_summary([("a", "A", 0), ("a", "B", 1)], 2)
        self.assertNotIn("groups", changed)
        self.assertEqual(changed["best"], 1)

    def test_a_complement_is_weighed_by_its_own_count_and_kept_apart_from_the_mean(self):
        self.trial("conv-a", [1.0] * 4, complement={"label": "Judge", "score": 1.0, "n": 2, "why": "w"})
        self.trial("conv-b", [0.0] * 12, complement={"label": "Judge", "score": 0.25, "n": 8, "why": "w"})
        self.trial("conv-c", [0.5] * 2, complement={"label": "Judge", "score": 0.5, "n": 0})   # over nothing: none
        j = parse.parse_job(self.job)
        self.assertEqual(j.complement, {"label": "Judge", "score": (2 * 1.0 + 8 * 0.25) / 10, "n": 10, "why": "w"})
        self.assertAlmostEqual(j.mean_score, 5 / 18)                                         # the F1, unchanged
        self.trial("conv-d", [1.0], complement={"label": "another judge", "score": 1.0, "n": 1})
        self.assertEqual(parse.parse_job(self.job).complement, {})                           # two judges: no one number


if __name__ == "__main__":
    unittest.main()
