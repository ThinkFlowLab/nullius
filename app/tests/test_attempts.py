"""A task's attempts in one job: grouped by task, numbered by start."""

from datetime import datetime, timedelta, timezone
import json
import os
import tempfile
import unittest

from nullius.runs import attempts, parse
from nullius.standard.runner import job as runner, merge
from tests.test_comparison import job, trial

T0 = datetime(2026, 9, 1, tzinfo=timezone.utc)


# the exception each outcome below is recorded with, as Harbor writes it
EXCEPTION = {"agent_error": "AgentTimeoutError", "rate_limited": "ApiRateLimitError", "setup_error": "EnvironmentSetupError"}


def at(task, name, outcome="resolved", minutes=None, **overrides):
    return trial(task, outcome, trial_name=name, task_name=f"bench/{task}",
                 started_at=None if minutes is None else T0 + timedelta(minutes=minutes),
                 **({"exception_type": EXCEPTION[outcome]} if outcome in EXCEPTION else {}) | overrides)


def tries(task, *outcomes):
    return [at(task, f"{task}__{i}", o, minutes=i) for i, o in enumerate(outcomes)]


class Attempts(unittest.TestCase):
    def test_attempts_are_numbered_by_start_then_name_with_no_start_last(self):
        run = job([at("a", "a__z", minutes=5), at("a", "a__y"), at("a", "a__x", "agent_error", minutes=1),
                   at("a", "a__w")])
        got = attempts.of(run, run.trials[0])
        self.assertEqual([t.trial_name for t in got.trials], ["a__x", "a__z", "a__w", "a__y"])
        self.assertEqual(got.number(run.trials[0]), 2)
        self.assertEqual((got.n, got.n_passed), (4, 3))

    def test_spread_is_the_mean_low_and_high_over_attempts_that_recorded_it(self):
        group = attempts.Attempts((at("a", "a__1", n_input_tokens=100, n_output_tokens=None, dur_total=4.0, dur_agent=None),
                                   at("a", "a__2", n_input_tokens=None, n_output_tokens=None, dur_total=2.0, dur_agent=None),
                                   at("a", "a__3", n_input_tokens=300, n_output_tokens=None, dur_total=None, dur_agent=None)))
        self.assertEqual(group.spread("tokens"), {"mean": 200, "lo": 100, "hi": 300, "n": 2})
        self.assertEqual(group.spread("dur_total"), {"mean": 3.0, "lo": 2.0, "hi": 4.0, "n": 2})
        self.assertIsNone(group.spread("dur_agent"))
        self.assertEqual(set(group.means()), set(attempts.MEANS))

    def test_an_agents_zero_tokens_is_not_captured_and_a_controls_is_real(self):
        group = attempts.Attempts((at("a", "a__1", n_input_tokens=200, n_output_tokens=0),
                                   at("a", "a__2", n_input_tokens=0, n_output_tokens=0),
                                   at("a", "a__3", n_input_tokens=300, n_output_tokens=0)))
        self.assertEqual(group.spread("tokens")["mean"], 250)
        self.assertAlmostEqual(group.spread("tokens", "control")["mean"], 500 / 3)

    def test_an_infra_attempt_is_counted_apart_and_left_out_of_the_means(self):
        group = attempts.Attempts(tuple(tries("a", "resolved", "rate_limited", "failed_verification")))
        self.assertEqual((group.n, group.n_ran, group.n_infra, group.n_passed), (3, 2, 1, 1))
        self.assertEqual(group.rate, .5)
        self.assertEqual(group.spread("dur_total")["n"], 2)
        never = attempts.Attempts(tuple(tries("a", "rate_limited", "setup_error")))
        self.assertEqual((never.n_ran, never.n_infra, never.has_verdicts, never.rate), (0, 2, False, None))
        self.assertIsNone(never.spread("dur_total"))

    def test_an_unknown_outcome_has_no_verdict_but_stays_in_the_count(self):
        self.assertFalse(attempts.Attempts(tuple(tries("a", "unknown", "unknown"))).has_verdicts)
        some = attempts.Attempts(tuple(tries("a", "resolved", "unknown")))
        self.assertEqual((some.has_verdicts, some.n_ran, some.rate), (True, 2, .5))

    def test_a_runs_own_numbers_order_its_attempts_whatever_their_start(self):
        # attempt 2 was rate-limited and retried after attempt 3: it keeps its number
        run = job([at("a", "0001__u0000r1", minutes=0), at("a", "0001__u0000r3", "failed_verification", minutes=1),
                   at("a", "0001__u0000r2", minutes=2)])
        self.assertEqual([t.trial_name for t in attempts.of(run, run.trials[0]).trials],
                         ["0001__u0000r1", "0001__u0000r2", "0001__u0000r3"])
        # names without the run's number (Harbor's), or with one missing: by start
        mixed = job([at("a", "a__zz", minutes=2), at("a", "0001__u0000r1", minutes=1), at("a", "a__aa", minutes=0)])
        self.assertEqual([t.trial_name for t in attempts.of(mixed, mixed.trials[0]).trials], ["a__aa", "0001__u0000r1", "a__zz"])

    def test_a_task_attempted_once_has_no_attempts(self):
        run = job([at("a", "a__1"), at("a", "a__2", "patch_failed_tests"), at("b", "b__1")])
        self.assertIsNone(attempts.of(run, run.trials[2]))
        self.assertEqual(list(attempts.by_task(run)), ["bench/a"])
        self.assertEqual([(t.trial_name, g and g.n) for t, g in attempts.grouped(run)],
                         [("a__1", 2), ("a__2", 2), ("b__1", None)])

    def test_grouped_keeps_each_task_together_where_it_first_appears(self):
        run = job([at("b", "b__2", minutes=4), at("a", "a__1"), at("b", "b__1", minutes=2), at("c", "c__1")])
        self.assertEqual([t.trial_name for t, _ in attempts.grouped(run)], ["b__1", "b__2", "a__1", "c__1"])

    def test_the_same_short_name_in_two_datasets_is_two_tasks(self):
        one = trial("a", trial_name="x", task_name="d1/a")
        two = trial("a", trial_name="y", task_name="d2/a")
        self.assertEqual([g for _, g in attempts.grouped(job([one, two]))], [None, None])

    def test_a_scored_only_task_has_no_pass_count(self):
        run = job([at("a", "a__1", "scored", score=.2), at("a", "a__2", "scored", score=.6), at("a", "a__3", "scored", score=None)])
        group = attempts.of(run, run.trials[0])
        self.assertFalse(group.has_verdicts)
        self.assertEqual((group.n_scored, round(group.mean_score, 3), round(group.rate, 3)), (2, .4, .4))
        crashed = job([at("a", "a__1", "scored", score=1.0), at("a", "a__2", "agent_error")])
        group = attempts.of(crashed, crashed.trials[0])                                          # its score, never 0 passed of 2
        self.assertEqual((group.has_verdicts, group.rate, group.n_scored), (False, 1.0, 1))
        self.assertFalse(attempts.Attempts(tuple(tries("a", "agent_error", "agent_error")), scored_only=True).has_verdicts)
        verified = attempts.Attempts((at("a", "a__1", "resolved"), at("a", "a__2", "failed_verification"), at("a", "a__3", "scored", score=.2)))
        self.assertEqual((verified.has_verdicts, round(verified.rate, 3)), (True, .333))
        mixed = job([at("a", "a__1", "scored"), at("a", "a__2", "patch_failed_tests")])
        self.assertTrue(attempts.of(mixed, mixed.trials[0]).has_verdicts)

    def test_naive_and_aware_starts_order_together(self):
        naive = trial("a", trial_name="n", task_name="t", started_at=datetime(2026, 9, 1, 0, 2))
        aware = trial("a", trial_name="w", task_name="t", started_at=T0 + timedelta(minutes=1))
        self.assertEqual([t.trial_name for t in attempts.ordered([naive, aware])], ["w", "n"])


class TaskIdentity(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name

    def written(self, name, units, key="b", version="1", dataset="set", config=True):
        """A job the runner wrote: one trial per (unit, reward)."""
        bench = {"key": key, "family": "agent", "needs": [], "score": {"kind": "pass", "says": "passed"}, "_version": version, "_ref": f"{key}@{version}"}
        where = os.path.join(self.tmp, name)
        os.makedirs(where)
        if config:
            with open(os.path.join(where, "config.json"), "w") as f:
                json.dump({"job_name": name, "runner": "standard", "standard": {"benchmark": key, "benchmark_version": version, "plugged": "original"},
                           "datasets": [{"name": f"{key}/{dataset}"}]}, f)
        for i, (unit, reward) in enumerate(units):
            runner.write_trial(os.path.join(where, f"{name}-u{i}"), job=name, bench=bench, other={"key": "original", "_kind": "upstream"},
                               model="m", unit=unit, t0=0, t1=1, produce=(0, 1), score={"reward": reward, "detail": {}},
                               exception=None, calls=[], trajectory=None)
        return where

    def test_units_whose_names_collide_stay_two_tasks(self):
        run = parse.parse_job(self.written("job", [("group/1", 1.0), ("group-1", 0.0)]))
        one, two = sorted(run.trials, key=lambda t: t.trial_name)
        self.assertEqual((one.task_name, two.task_name), ("b/group-1", "b/group-1"))      # the display name collides
        self.assertEqual((one.unit, two.unit), ("group/1", "group-1"))
        self.assertNotEqual(one.outcome, two.outcome)
        self.assertEqual([g for _, g in attempts.grouped(run)], [None, None])
        self.assertEqual(parse.shared_tasks([run, run]), {("b", "1", "set", "group/1"), ("b", "1", "set", "group-1")})

    def test_a_merge_forced_over_two_datasets_is_unresolved_and_still_groups_by_unit(self):
        made = merge.merge([self.written("one", [("group/1", 1.0)]), self.written("two", [("group-1", 0.0)], version="2", dataset="other")],
                           os.path.join(self.tmp, "merged"), force=True)
        run, alone = parse.parse_job(made["out"]), parse.parse_job(self.written("alone", [("group-1", 1.0)]))
        self.assertEqual({t.benchmark_version for t in run.trials}, {"1", "2"})          # each trial keeps its own
        self.assertEqual([run.task_id(t) for t in run.trials], [None, None])
        self.assertEqual(parse.shared_tasks([run, alone]), set())                         # not v1/set's group-1
        self.assertEqual([g for _, g in attempts.grouped(run)], [None, None])

    def test_a_forced_merge_is_unresolved_whatever_differed_and_an_ordinary_one_keeps_its_matches(self):
        def shard(name, units, i, **kw):
            where = self.written(name, units, **kw)
            with open(os.path.join(where, "config.json"), "r+") as f:
                cfg = json.load(f)
                cfg["standard"]["shard"] = {"index": i, "of": 2}
                f.seek(0), json.dump(cfg, f), f.truncate()
            return where
        alone = parse.parse_job(self.written("alone", [("0", 1.0), ("6", 1.0)]))
        plain = parse.parse_job(merge.merge([shard("s1", [("0", 1.0)], 1), shard("s2", [("6", 0.0)], 2)], os.path.join(self.tmp, "plain"))["out"])
        self.assertEqual(parse.shared_tasks([plain, alone]), {("b", "1", "set", "0"), ("b", "1", "set", "6")})
        # a trial of another dataset's job, copied in: its record names the benchmark and version, never the dataset
        host, other = shard("h1", [("0", 1.0)], 1), self.written("other", [("6", 1.0)], dataset="other")
        os.rename(os.path.join(other, "other-u0"), os.path.join(host, "other-u0"))
        forced = parse.parse_job(merge.merge([host, shard("h2", [("1", 0.0)], 2)], os.path.join(self.tmp, "forced"), force=True)["out"])
        self.assertEqual(len(forced.trials), 3)
        self.assertEqual(parse.shared_tasks([forced, alone]), set())

    def test_an_empty_unit_or_a_redacted_version_is_unresolved(self):
        empty = [parse.parse_job(self.written(n, [("", 1.0)])) for n in ("e1", "e2")]
        self.assertIsNone(empty[0].trials[0].unit)
        self.assertEqual(parse.shared_tasks(empty), set())
        keyed = [parse.parse_job(self.written(n, [("0", 1.0)], version=v)) for n, v in (("r1", "sk-release01"), ("r2", "sk-release02"))]
        self.assertEqual([run.task_id(run.trials[0]) for run in keyed], [None, None])   # both would read [REDACTED]

    def test_a_tree_with_no_config_is_unresolved(self):
        runs = [parse.parse_job(self.written(key, [("0", 1.0)], key=key, config=False)) for key in ("alpha", "beta")]
        self.assertEqual([run.task_id(run.trials[0]) for run in runs], [None, None])
        self.assertEqual(parse.shared_tasks(runs), set())

    def test_the_same_unit_in_two_datasets_is_two_tasks(self):
        first, second, again = (parse.parse_job(self.written(n, [("0", 1.0)], dataset=d)) for n, d in (("x", "a"), ("y", "b"), ("z", "a")))
        self.assertNotEqual(first.task_id(first.trials[0]), second.task_id(second.trials[0]))
        self.assertEqual(parse.shared_tasks([first, second]), set())
        self.assertEqual(parse.shared_tasks([first, again]), {("b", "1", "a", "0")})

    def test_a_job_without_units_is_unresolved_and_matches_nothing(self):
        run = job([trial("0")])
        self.assertIsNone(run.task_id(run.trials[0]))
        self.assertEqual(parse.shared_tasks([run, run]), set())


class PassAtK(unittest.TestCase):
    def test_a_timeout_is_a_failure_so_pass_hat_one_is_the_adjusted_rate(self):
        run = job(tries("a", "resolved", "resolved", "resolved") + tries("b", "resolved", "resolved", "agent_error")
                  + tries("c", "agent_error", "agent_error", "agent_error") + tries("d", "unknown", "resolved", "failed_verification"))
        got = attempts.for_job(run)
        self.assertEqual((got["units"], got["attempts"]), (4, 3))
        self.assertAlmostEqual(got["hat"][1], run.adjusted_solve_rate)
        self.assertAlmostEqual(got["hat"][1], (3 + 2 + 0 + 1) / 12)
        self.assertAlmostEqual(got["hat"][3], (1 + 0 + 0 + 0) / 4)
        self.assertAlmostEqual(got["at"][3], (1 + 1 + 0 + 1) / 4)

    def test_a_task_with_an_infra_attempt_is_left_out(self):
        run = job(tries("a", "resolved", "failed_verification") + tries("b", "resolved", "rate_limited"))
        got = attempts.for_job(run)
        self.assertEqual((got["units"], got["hat"][1]), (1, .5))

    def test_nothing_passed_or_failed_has_no_pass_at_k(self):
        self.assertIsNone(attempts.for_job(job(tries("a", "unknown", "unknown"))))
        self.assertIsNone(attempts.for_job(job([at("a", "a__1", "scored", score=.5), at("a", "a__2", "scored", score=.7)])))
        self.assertIsNone(attempts.for_job(job(tries("a", "rate_limited", "rate_limited"))))
        self.assertIsNone(attempts.for_job(job(tries("a", "resolved"))), "one attempt each")


if __name__ == "__main__":
    unittest.main()
