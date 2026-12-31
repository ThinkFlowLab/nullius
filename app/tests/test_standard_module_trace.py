"""A Module's reply in its trajectory: whole, its ``trace`` with it.

A Module may say what its library did beside the port's fields (Mem0: the
memories it wrote, each hit's score); a recall of twenty hits with their score
details runs past ten thousand characters, and a cut reply is no longer JSON.
"""
from __future__ import annotations

import json
import unittest

from nullius.standard.runner import job


class ModuleTrace(unittest.TestCase):
    def test_a_long_reply_with_its_trace_is_kept_whole(self):
        hits = [{"id": f"m{i}", "score": 0.5, "score_details": {"semantic_score": 0.5, "bm25_score": 0.1}, "session": "s1"}
                for i in range(200)]
        reply = {"memory": "a fact\n" * 100, "trace": {"hits": hits, "held": 200, "warnings": []}}
        t = job.trajectory_from_exchanges([{"op": "recall", "request": {"question": "q"}, "reply": reply, "t0": 0, "t1": 1}],
                                          [], {"key": "mem0"}, "m", "job/u")
        content = t["steps"][0]["observation"]["results"][0]["content"]
        self.assertGreater(len(content), 8000)
        self.assertEqual(json.loads(content), reply)


class Shown(unittest.TestCase):
    """The question and answer are display fields, not recorded calls."""
    SAID = {"question": "q?", "answer": "a!"}

    def trajectory(self, *calls, shown=SAID):
        return job.trajectory_from_exchanges([], list(calls), {"key": "original"}, "m", "s", shown=shown)

    def test_display_fields_do_not_change_the_steps_or_totals(self):
        spoke = {"t0": 0, "t1": 1, "model": "m", "status": 200, "request": {"last": [{"content": "own q"}]}, "reply": {"text": "own a"}}
        t = self.trajectory(spoke, spoke)
        self.assertEqual(t.pop("extra"), {"shown": self.SAID})
        self.assertEqual(t, self.trajectory(spoke, spoke, shown=None))

    def test_a_cut_display_field_says_so(self):
        t = self.trajectory(shown={"answer": "x" * (job.REPLY_CHARS + 1)})
        self.assertTrue(t["extra"]["shown"]["answer"].endswith("[truncated]"))

    def test_the_question_and_answer_survive_without_calls(self):
        t = self.trajectory()
        self.assertEqual(t["extra"]["shown"], self.SAID)
        self.assertEqual((t["steps"], t["final_metrics"]["total_steps"]), ([], 0))
        for bad in (None, "text", ["x"], {"question": 1, "answer": ""}):
            self.assertNotIn("extra", self.trajectory(shown=bad))


if __name__ == "__main__":
    unittest.main()
