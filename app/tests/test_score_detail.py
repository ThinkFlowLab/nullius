"""A standard trial's detail as its page shows it (``parse.score_detail``): the driver's plain values with their
names and nested evidence as groups, without benchmark-specific parsing."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest

from nullius.runs import parse


class PartsRight(unittest.TestCase):
    """How many of a unit's parts were right, where it passes only with all of them."""

    def test_a_sound_count_and_nothing_else(self):
        self.assertEqual(parse._parts_right({"parts": {"n": 4, "right": 3}}), 3)
        self.assertEqual(parse._parts_right({"parts": {"n": 4, "right": 0}}), 0)
        for bad in (None, {}, {"parts": None}, {"parts": {"n": 4}}, {"parts": {"n": 4, "right": 5}}, {"parts": {"n": 4, "right": True}},
                    {"parts": {"right": 1}}, {"parts": {"n": 4, "right": -1}}, {"parts": {"n": 0, "right": 0}}):
            self.assertIsNone(parse._parts_right(bad), bad)


class SolvedParts(unittest.TestCase):
    """Part counts are independent of whole-task solve rates."""

    def test_solved_and_correct_parts_have_their_own_denominators(self):
        from tests.test_comparison import job, trial
        j = job([trial("a", n_parts=4, parts_right=4), trial("b", "failed_verification", n_parts=4, parts_right=1),
                 trial("c", "api_error", exception_type="ApiError")])
        self.assertEqual((j.parts_each, j.part_totals["n_parts_right"], j.part_totals["n_parts"], j.n_resolved), (4, 5, 12, 1))
        self.assertEqual((j.raw_solve_rate, j.adjusted_solve_rate), (1/3, 1/2))
        j.trials[-1].parts_right = 4
        self.assertEqual(j.part_totals["n_parts_right"], 5)

    def test_a_report_can_pass_without_a_numeric_reward_or_part_count(self):
        from tests.test_comparison import job, trial
        j = job([trial("a", reward=None), trial("b", "failed_verification", n_parts=4, parts_right=3)])
        self.assertEqual((j.raw_solve_rate, j.adjusted_solve_rate), (0.5, 0.5))
        self.assertFalse(j.part_totals)

    def test_a_partial_nop_is_an_unexpected_reward(self):
        from nullius.runs.feasibility import summary_of
        from types import SimpleNamespace
        trial = SimpleNamespace(trial_name="a", outcome="failed_verification", reward=0, parts_right=1,
                                exception_type="", p2p_fail=0, p2p_failures=[])
        job = SimpleNamespace(job_id="j", agent_label="nop", is_control=True, trials=[trial], parts_each=4,
                              is_running=False, is_preparing=False)
        summary = summary_of(job)
        self.assertEqual((summary.n_behaved, summary.n, summary.n_unexpected, summary.state), (0, 1, 1, "warn"))
        trial.parts_right = 0
        self.assertTrue(summary_of(job).ok)


class ScoreDetail(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        os.makedirs(os.path.join(self.dir, "verifier"))

    def detail(self, detail, leave_out=(), shown=None):
        with open(os.path.join(self.dir, "verifier", "score.json"), "w") as f:
            json.dump({"reward": 0.0, "detail": detail}, f)
        return parse.score_detail(self.dir, leave_out, shown)

    def test_plain_values_keep_their_names_and_order_and_read_as_written(self):
        got = self.detail({"zeta": "as written", "count": 3, "share": 0.45, "seen": True, "missed": False, "gone": None,
                           "names": ["a", 2, None], "empty": [], "blank": ""})
        self.assertEqual([(f["name"], f["text"]) for f in got["fields"]],
                         [("zeta", "as written"), ("count", "3"), ("share", "0.45"), ("seen", "yes"), ("missed", "no"),
                          ("gone", "none"), ("names", "a, 2, none"), ("empty", "none"), ("blank", "none")])
        self.assertEqual(got["groups"], [])

    def test_an_object_of_plain_values_is_a_list_of_flags(self):
        got = self.detail({"first": 1, "checks": {"b": True, "a": False, "c": "not taken", "d": None}})
        self.assertEqual([f["name"] for f in got["fields"]], ["first"])
        self.assertEqual(got["groups"], [{"name": "checks", "flags": [
            {"name": "b", "held": True, "text": ""}, {"name": "a", "held": False, "text": ""},
            {"name": "c", "held": None, "text": "not taken"}, {"name": "d", "held": None, "text": "none"}]}])

    def test_nested_objects_and_structured_lists_are_groups_and_long_text_is_cut(self):
        deep = {"inner": {"list": [1, {"x": 2}]}}
        got = self.detail({"deep": deep, "rows": [{"kind": "front"}], "long": "x" * (parse.DETAIL_CELL + 1),
                           "short": "y" * parse.DETAIL_CELL, "nothing": {}})
        cells = {f["name"]: f for f in got["fields"]}
        groups = {g["name"]: g["flags"] for g in got["groups"]}
        self.assertEqual(groups["deep.inner.list.2"], [{"name": "x", "text": "2", "held": None}])
        self.assertEqual(groups["deep.inner.list"], [{"name": "1", "text": "1", "held": None}])
        self.assertEqual(groups["rows.1"], [{"name": "kind", "text": "front", "held": None}])
        self.assertEqual((cells["long"]["text"], cells["long"]["cut"]), ("x" * (parse.DETAIL_CELL + 1), "x" * parse.DETAIL_CELL))
        self.assertEqual(cells["short"]["cut"], "")
        self.assertNotIn("nothing", cells)

    def test_the_names_the_page_shows_elsewhere_are_left_out(self):
        got = self.detail({"steps": 3, "steps_limit": 10, "ended": "done", "rank": 7}, ("steps", "steps_limit", "ended"))
        self.assertEqual([f["name"] for f in got["fields"]], ["rank"])
        self.assertIsNone(self.detail({"steps": 3}, ("steps",)))
        shown = {"result": [1.0], "steps": [2]}                                 # the numbers the page shows above
        got = self.detail({"result": 1.0, "steps": 2, "rank": 7}, shown=shown)
        self.assertEqual([f["name"] for f in got["fields"]], ["rank"])
        for said in ("failed: AssertionError", True, None, 0.0):                # text, or a number not shown, stays
            with self.subTest(result=said):
                got = self.detail({"result": said, "steps": 15}, shown=shown)
                self.assertEqual([f["name"] for f in got["fields"]], ["result", "steps"])

    def test_a_long_nonboolean_flag_has_a_preview_and_full_redacted_text(self):
        secret = "sk-" + "example123456789012345"
        text = "x" * 100_000 + " " + secret
        flag = self.detail({"flags": {"explanation": text}})["groups"][0]["flags"][0]
        self.assertEqual(flag.get("cut"), "x" * parse.DETAIL_CELL)
        self.assertEqual(flag["text"], "x" * 100_000 + " [REDACTED]")
        self.assertIsNone(flag["held"])

    def test_no_detail_no_view(self):
        for detail in (None, {}, [1, 2], "said"):
            with self.subTest(detail=detail):
                self.assertIsNone(self.detail(detail))
        os.remove(os.path.join(self.dir, "verifier", "score.json"))
        self.assertIsNone(parse.score_detail(self.dir))

    def test_a_linked_score_is_not_read(self):
        outside = os.path.join(self.dir, "outside.json")
        with open(outside, "w") as f:
            json.dump({"detail": {"rank": 1}}, f)
        os.symlink(outside, os.path.join(self.dir, "verifier", "score.json"))
        self.assertIsNone(parse.score_detail(self.dir))

    def test_credentials_are_redacted_by_shape_and_scrubbed_by_name_at_every_displayed_depth(self):
        key = "sk-" + "a1B2c3D4e5F6g7H8i9J0" * 2
        self.assertNotIn(key, json.dumps(self.detail({"said": f"the key {key}", "flags": {key: True}})))
        hidden = "example12345678901234567890"
        for detail in ({"api_key": hidden}, {"credentials": {"password": hidden}},
                       {"flags": {"password": hidden, "held": True}},
                       {"deep": {"inner": {"Authorization": hidden}}},
                       {"rows": [{"access_token": hidden}]}, {"secret": [hidden]}):
            with self.subTest(detail=detail):
                self.assertNotIn(hidden, json.dumps(self.detail(detail)))
        got = self.detail({"input_tokens": 12, "flags": {"token_count": 4, "held": True}})
        self.assertEqual(got["fields"][0]["text"], "12")
        self.assertEqual(got["groups"][0]["flags"][0]["text"], "4")


if __name__ == "__main__":
    unittest.main()
