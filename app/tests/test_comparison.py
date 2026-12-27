"""A task cohort changes every aggregate, never the underlying parsed run."""

from dataclasses import asdict
from datetime import datetime, timedelta
import json
import os
import unittest

from nullius.runs import parse
from nullius.compare import comparison


def trial(task, outcome="resolved", **overrides):
    fields = dict(
        job_id="run", dir="/unused", task_name=task, trial_name=task,
        task_base=task, source="swe-bench-verified", model_name="model",
        outcome=outcome, reward=1 if outcome == "resolved" else 0,
        exception_type="", exception_message="", patch_exists=None,
        patch_applied=None, f2p_pass=0, f2p_fail=0, p2p_pass=0, p2p_fail=0,
        n_input_tokens=100, n_output_tokens=10, n_cache_tokens=25,
        cost_usd=1.0, dur_total=60, dur_env=5, dur_agent_setup=5,
        dur_agent=40, dur_verifier=10,
    )
    return parse.Trial(**(fields | overrides))


def job(trials, dataset="swebench-verified@1.0", job_id="run", agent="agent:A"):
    start = datetime(2026, 9, 1)
    return parse.Job(job_id=job_id, dir="/unused", model_name="model", dataset=dataset,
                     n_tasks=len(trials), started_at=start,
                     finished_at=start + timedelta(minutes=10),
                     trials=trials, agent_name=agent)


def selected(*jobs):
    return tuple(comparison.SelectedRun(comparison.RunRef(f"ws-{i}", run.job_id), run, f"Workspace {i}")
                 for i, run in enumerate(jobs))


def timed(folder, firsts):
    """A trial's folder that kept its calls, two seconds each, with each one's time to first token."""
    os.makedirs(os.path.join(folder, "agent"))
    with open(os.path.join(folder, "agent", "calls.jsonl"), "w", encoding="utf-8") as f:
        f.writelines(json.dumps({"status": 200, "t0": 5.0, "t1": 7.0, "ttft": first}) + "\n" for first in firsts)
    return folder


class Parts(unittest.TestCase):
    """Tasks of parts are compared by the parts right, not by the whole task alone."""

    def row(self, *rights):
        jobs = [job([trial("a", "resolved" if r == 4 else "failed_verification", n_parts=4, parts_right=r)], job_id=f"run{i}")
                for i, r in enumerate(rights)]
        return comparison.build(selected(*jobs)).tasks[0]

    def test_differences_smaller_than_one_display_step_still_disagree(self):
        for size, first in ((3000, 0), (10**18, 10**18 - 2)):
            jobs = [job([trial("a", "failed_verification", n_parts=size, parts_right=n)], job_id=str(n))
                    for n in (first, first + 1)]
            self.assertTrue(comparison.build(selected(*jobs)).tasks[0].differs)

    def test_two_failed_tasks_with_different_parts_right_disagree(self):
        self.assertTrue(self.row(2, 0).differs)
        self.assertGreater(self.row(4, 0).movement, self.row(2, 0).movement)

    def test_the_comparison_counts_all_attempts(self):
        from nullius.compare import cli
        trials = [trial("a", "failed_verification", n_parts=4, parts_right=r, trial_name=f"a__{r}") for r in (1, 3)]
        view = comparison.build(selected(job(trials)))
        self.assertEqual(cli.document(view)["tasks"][0]["parts"], [[4, 8]])

    def test_a_timeout_counts_as_zero_parts_beside_a_scored_attempt(self):
        def run(right):
            trials = [trial("a", "failed_verification", n_parts=4, parts_right=right),
                      trial("a", "agent_timeout", trial_name="a__2", reward=None, exception_type="AgentTimeoutError")]
            return job(trials, job_id=f"job{right}")
        row = comparison.build(selected(run(3), run(1))).tasks[0]
        self.assertTrue(row.differs)
        self.assertEqual(row.tried[0].parts, (3, 8))

    def test_as_many_parts_right_agree(self):
        self.assertFalse(self.row(2, 2).differs)

    def test_beside_a_run_without_parts_the_whole_tasks_are_compared(self):
        whole = job([trial("a", "failed_verification")], job_id="whole")
        parts = job([trial("a", "failed_verification", n_parts=4, parts_right=2)], job_id="parts")
        self.assertFalse(comparison.build(selected(whole, parts)).tasks[0].differs)

    def test_the_command_line_says_them(self):
        from nullius.compare import cli
        doc = cli.document(comparison.build(selected(job([trial("a", "failed_verification", n_parts=4, parts_right=3)]))))
        self.assertEqual((doc["runs"][0]["totals"]["n_parts_right"], doc["runs"][0]["totals"]["n_parts"]), (3, 4))
        self.assertEqual(doc["tasks"][0]["parts"], [[3, 4]])


class QualifiedSelections(unittest.TestCase):
    def test_duplicate_run_ids_in_different_workspaces_are_distinct(self):
        first, second = job([trial("a")]), job([trial("b")])
        got = comparison.resolve(["second:run", "first:run", "second:run"],
                                 {"first": [first], "second": [second]})
        self.assertEqual([item.value for item in got], ["second:run", "first:run"])
        self.assertIs(got[0].job, second)
        self.assertIs(got[1].job, first)

    def test_never_falls_back_to_another_workspace(self):
        with self.assertRaises(ValueError):
            comparison.resolve(["missing:run"], {"": [job([])]})
        with self.assertRaises(ValueError):
            comparison.resolve(["first:missing"], {"first": [job([])]})

    def test_ambiguous_ids_inside_a_workspace_are_refused(self):
        with self.assertRaises(ValueError):
            comparison.resolve(["first:run"], {"first": [job([]), job([])]})

    def test_reference_round_trip_keeps_colons_in_run_ids(self):
        ref = comparison.RunRef.parse("first:2026-09-01T12:30:00")
        self.assertEqual(ref.workspace, "first")
        self.assertEqual(ref.value, "first:2026-09-01T12:30:00")
        with self.assertRaises(ValueError):
            comparison.RunRef.parse("../../first:run")


class CohortArithmetic(unittest.TestCase):
    def test_partial_coverage_changes_all_aggregates_together(self):
        left = job([trial("shared", cost_usd=2), trial("only-left", "agent_error", cost_usd=8)])
        right = job([trial("shared", "agent_error", cost_usd=3), trial("only-right", cost_usd=9)])
        originals = [asdict(left), asdict(right)]
        whole = comparison.build(selected(left, right))
        match = comparison.build(selected(left, right), "matched")
        self.assertEqual([len(run.trials) for run in whole.jobs], [2, 2])
        self.assertEqual([run.raw_solve_rate for run in match.jobs], [1, 0])
        self.assertEqual([run.total_cost_usd for run in match.jobs], [2, 3])
        self.assertEqual([run.total_input_tokens for run in match.jobs], [100, 100])
        self.assertEqual([run.total_output_tokens for run in match.jobs], [10, 10])
        self.assertEqual([run.total_cache_tokens for run in match.jobs], [25, 25])
        self.assertEqual(match.excluded_trials, (1, 1))
        self.assertEqual(match.shared_tasks, 1)
        self.assertEqual(match.n_differing, 1)
        self.assertEqual([run.duration_min for run in match.jobs], [None, None])
        self.assertEqual([asdict(left), asdict(right)], originals)

    def test_infra_is_excluded_but_unknown_stays_in_adjusted_denominator(self):
        attempts = [trial("a"), trial("b", "rate_limited"), trial("c", "unknown")]
        result = comparison.build(selected(job(attempts), job(attempts)), "matched")
        self.assertAlmostEqual(result.jobs[0].raw_solve_rate, 1 / 3)
        self.assertEqual(result.jobs[0].adjusted_solve_rate, .5)
        self.assertEqual(result.jobs[0].n_infra, 1)

    def test_repeated_attempts_count_in_metrics_and_rows_disclose_their_projection(self):
        first = trial("a", "agent_error", trial_name="a-1", cost_usd=2)
        last = trial("a", trial_name="a-2", cost_usd=3)
        result = comparison.build(selected(job([first, last]), job([trial("a")])), "matched")
        self.assertEqual(len(result.jobs[0].trials), 2)
        self.assertEqual(result.jobs[0].raw_solve_rate, .5)
        self.assertEqual(result.jobs[0].total_cost_usd, 5)
        self.assertEqual(result.shared_tasks, 1)
        self.assertEqual(result.repeated_trials, (1, 0))
        self.assertEqual(result.tasks[0].attempts, (2, 1))
        self.assertIs(result.tasks[0].trials[0], last)

    def test_a_task_disagrees_by_its_pass_rate_over_every_attempt(self):
        def tries(task, *outcomes):
            return [trial(task, o, trial_name=f"{task}-{i}") for i, o in enumerate(outcomes)]
        fail = "failed_verification"
        # same 2/3 on "same", last attempts differ; 0/3 against 3/3 on "far"; 1/3 against 2/3 on "near"
        left = job(tries("same", "resolved", fail, "resolved") + tries("far", fail, fail, fail) + tries("near", "resolved", fail, fail))
        right = job(tries("same", "resolved", "resolved", fail) + tries("far", "resolved", "resolved", "resolved")
                    + tries("near", "resolved", "resolved", fail))
        result = comparison.build(selected(left, right), "matched")
        self.assertEqual([(r.task, r.differs) for r in result.tasks], [("far", True), ("near", True), ("same", False)])
        self.assertEqual(result.n_differing, 2)
        far = result.tasks[0]
        self.assertEqual(far.attempts, (3, 3))
        self.assertEqual([(a.n_passed, a.n_ran, a.rate, a.has_verdicts) for a in far.tried], [(0, 3, 0.0, True), (3, 3, 1.0, True)])
        self.assertEqual(far.trials[0].trial_name, "far-2")     # the cell still links to the last indexed attempt

    def test_a_single_attempt_that_ended_differently_still_differs(self):
        fail = "failed_verification"
        left = job([trial("moved", "resolved"), trial("timed-out", fail), trial("unscored", "resolved"), trial("same", fail)])
        right = job([trial("moved", fail), trial("timed-out", "agent_error", exception_type="AgentTimeoutError"),
                     trial("unscored", "unknown"), trial("same", fail)])
        result = comparison.build(selected(left, right), "matched")
        # the pass rate moved first, then the rows whose attempts ended differently, then the rest
        self.assertEqual([(r.task, r.differs) for r in result.tasks],
                         [("moved", True), ("timed-out", True), ("unscored", True), ("same", False)])
        self.assertEqual([r.movement for r in result.tasks[1:]], [0.0, 0.0, 0.0])
        self.assertEqual(result.n_differing, 3)

    def test_infra_attempts_are_counted_apart_not_as_failures(self):
        tries = lambda task, *outcomes, **kw: [trial(task, o, trial_name=f"{task}-{i}", **kw) for i, o in enumerate(outcomes)]
        limited = dict(exception_type="ApiRateLimitError")
        left = job(tries("limited", "resolved", "resolved", "resolved") + tries("partly", "resolved", "resolved", "resolved")
                   + tries("moved", "resolved", "resolved", "failed_verification"))
        right = job(tries("limited", "rate_limited", "rate_limited", "rate_limited", **limited)
                    + tries("partly", "resolved", "resolved") + [trial("partly", "rate_limited", trial_name="partly-2", **limited)]
                    + tries("moved", "failed_verification", "failed_verification", "failed_verification"))
        rows = {r.task: r for r in comparison.build(selected(left, right), "matched").tasks}
        never = rows["limited"].tried[1]
        self.assertEqual((never.n_ran, never.n_infra, never.rate), (0, 3, None))
        # nothing ran on one side: it differs, but it has no rate to move, so a real gap comes first
        self.assertEqual((rows["limited"].differs, rows["limited"].movement), (True, 0.0))
        self.assertEqual(list(rows)[0], "moved")
        partly = rows["partly"].tried[1]
        self.assertEqual((partly.n_passed, partly.n_ran, partly.n_infra, partly.rate), (2, 2, 1, 1.0))
        # the attempts that ran ended alike: a rate limit beside them is no disagreement
        self.assertEqual((rows["partly"].movement, rows["partly"].differs), (0.0, False))

    def test_a_steady_gap_outranks_one_flipped_attempt(self):
        fail = "failed_verification"
        left = job([trial("flip", "resolved", trial_name="p0")]
                   + [trial("steady", o, trial_name=f"p{i + 1}") for i, o in enumerate(["resolved", "resolved", fail])])
        right = job([trial("flip", fail, trial_name="q0")] + [trial("steady", fail, trial_name=f"q{i + 1}") for i in range(3)])
        rows = comparison.build(selected(left, right), "matched").tasks
        self.assertEqual([r.task for r in rows], ["steady", "flip"])
        self.assertAlmostEqual(rows[0].movement, 3 / 5 - 1 / 5)     # 2/3 against 0/3, one pass and one fail added
        self.assertAlmostEqual(rows[1].movement, 2 / 3 - 1 / 3)     # 1/1 against 0/1

    def test_a_rate_that_moved_ranks_above_an_ending_alone_even_with_no_adjusted_gap(self):
        fail = "failed_verification"
        left = job([trial("thin", "resolved", trial_name="t0")]
                   + [trial("ended", fail, trial_name="e0")])
        right = job([trial("thin", o, trial_name=f"t{i}") for i, o in enumerate(["resolved", "resolved", "resolved", fail])]
                    + [trial("ended", "agent_error", trial_name="e0", exception_type="AgentTimeoutError")])
        rows = comparison.build(selected(left, right), "matched").tasks
        # 1/1 against 3/4: 67% against 67% once a pass and a fail are added, but the rate did move
        self.assertEqual([(r.task, r.rate_moved, r.movement) for r in rows], [("thin", True, 0.0), ("ended", False, 0.0)])
        self.assertTrue(all(r.differs for r in rows))

    def test_a_pass_rate_is_never_set_against_a_mean_score(self):
        left = job([trial("t", "resolved", trial_name="t-0"), trial("t", "failed_verification", trial_name="t-1")])
        right = job([trial("t", "scored", trial_name="t-0", reward=None, score=.9), trial("t", "scored", trial_name="t-1", reward=None, score=.9)])
        row = comparison.build(selected(left, right), "matched").tasks[0]
        self.assertEqual((row.movement, row.differs), (0.0, True))

    def test_pass_at_k_and_pass_hat_k_match_the_estimators(self):
        from math import comb
        fail = "failed_verification"
        run = job([trial("a", o, trial_name=f"a-{i}") for i, o in enumerate(["resolved", fail, "resolved"])]
                  + [trial("b", o, trial_name=f"b-{i}") for i, o in enumerate(["resolved", fail, fail])]
                  # an agent's timeout is a failure of its own: its task stays in
                  + [trial("c", o, trial_name=f"c-{i}", exception_type="AgentTimeoutError" if i else "") for i, o in enumerate(["resolved", "agent_error", "resolved"])]
                  # an infra attempt leaves its task out
                  + [trial("d", o, trial_name=f"d-{i}", exception_type="ApiRateLimitError" if i else "") for i, o in enumerate(["resolved", "rate_limited", "resolved"])])
        got = comparison.build(selected(run, run)).pass_k[0]
        self.assertEqual((got["units"], got["attempts"]), (3, 3))
        passed = (2, 1, 2)
        for k in (1, 2, 3):
            self.assertAlmostEqual(got["at"][k], sum(1 - comb(3 - c, k) / comb(3, k) for c in passed) / 3)
            self.assertAlmostEqual(got["hat"][k], sum(comb(c, k) / comb(3, k) for c in passed) / 3)
        self.assertAlmostEqual(got["at"][2], (1 + (1 - 1 / 3) + 1) / 3)
        # one attempt per task: no series
        self.assertIsNone(comparison.build(selected(job([trial("a")]), job([trial("a")]))).pass_k[0])

    def test_pass_at_k_reads_the_tasks_the_rows_read(self):
        # one dataset's short name twice in a run: one row, and one task to pass@k too
        run = job([trial("a", trial_name="x", task_name="d1/a"), trial("a", "failed_verification", trial_name="y", task_name="d2/a")])
        view = comparison.build(selected(run, run))
        self.assertEqual(view.tasks[0].attempts, (2, 2))
        self.assertEqual(view.pass_k[0]["units"], 1)

    def test_a_scored_task_moves_by_its_mean_score(self):
        left = job([trial("s", "scored", trial_name=f"s-{i}", score=v) for i, v in enumerate([.2, .4])])
        right = job([trial("s", "scored", trial_name=f"s-{i}", score=v) for i, v in enumerate([.4, .2])])
        row = comparison.build(selected(left, right)).tasks[0]
        self.assertFalse(row.differs)
        self.assertEqual([a.has_verdicts for a in row.tried], [False, False])
        self.assertAlmostEqual(row.tried[0].rate, .3)

    def test_dataset_and_version_differences_do_not_align_same_task_name(self):
        for right_dataset in ("other-dataset", "swebench-verified@2.0", ""):
            with self.subTest(dataset=right_dataset):
                runs = selected(job([trial("a")]), job([trial("a")], dataset=right_dataset))
                whole = comparison.build(runs)
                matched = comparison.build(runs, "matched")
                self.assertEqual(whole.shared_tasks, 0)
                self.assertEqual(len(whole.tasks), 2)
                self.assertEqual([len(run.trials) for run in matched.jobs], [0, 0])
                self.assertEqual(matched.excluded_trials, (1, 1))

    def test_unknown_dataset_names_are_not_proof_of_shared_identity(self):
        result = comparison.build(selected(job([trial("a")], dataset=""),
                                           job([trial("a")], dataset="")), "matched")
        self.assertEqual(result.shared_tasks, 0)
        self.assertFalse(result.datasets_known)

    def test_controls_keep_their_kind_and_real_zeros(self):
        control = job([trial("a", "no_patch", cost_usd=0, n_input_tokens=0,
                             n_output_tokens=0, n_cache_tokens=0)], agent="nop")
        result = comparison.build(selected(job([trial("a")]), control), "matched")
        self.assertTrue(result.jobs[1].is_control)
        self.assertEqual(result.jobs[1].kind, "control")
        self.assertEqual(result.jobs[1].total_cost_usd, 0)
        self.assertEqual(result.jobs[1].total_input_tokens, 0)

    def test_an_unpriced_run_has_no_cost_in_either_cohort(self):
        """Unpriced and free are different claims: a run whose agent reported
        no cost sums to None, whole or matched, while a priced one beside it
        keeps its figure — and an unpriced attempt among priced ones neither
        zeroes nor drops the sum."""
        unpriced = job([trial("a", cost_usd=None), trial("b", cost_usd=None)])
        priced = job([trial("a", cost_usd=2), trial("b", cost_usd=None)])
        for cohort in ("whole", "matched"):
            with self.subTest(cohort=cohort):
                result = comparison.build(selected(unpriced, priced), cohort)
                self.assertIsNone(result.jobs[0].total_cost_usd)
                self.assertEqual(result.jobs[1].total_cost_usd, 2)
                self.assertEqual([len(run.trials) for run in result.jobs], [2, 2])

    def test_empty_and_invalid_cohorts_do_not_invent_rates(self):
        result = comparison.build(selected(job([trial("a")]), job([trial("b")])), "matched")
        self.assertEqual(result.shared_tasks, 0)
        self.assertIsNone(result.jobs[0].raw_solve_rate)
        self.assertIsNone(result.jobs[0].adjusted_solve_rate)
        with self.assertRaises(ValueError):
            comparison.build([], "best-attempt")


class JudgedPair(unittest.TestCase):
    """The pick between two judged sides is made here, from two scores on
    one rubric, never by the model: a margin makes a tie explicit, and
    swapping the sides mirrors the answer."""

    def test_the_higher_score_wins_by_the_margin_or_it_is_a_tie(self):
        self.assertEqual(comparison.better_of(2.7, 1.2), "A")
        self.assertEqual(comparison.better_of(1.2, 2.7), "B")
        self.assertEqual(comparison.better_of(2.0, 2.4), "same")                     # within half a level
        self.assertEqual(comparison.better_of(2.0, 2.5), "B")                        # exactly the margin apart: a pick
        self.assertEqual(comparison.better_of(2.0, 2.0), "same")
        self.assertEqual(comparison.better_of(0.0, 3.0), "B")
        self.assertEqual(comparison.better_of(2.0, 2.4, margin=0.1), "B")            # the margin is the caller's to change
        self.assertEqual(comparison.TIE_MARGIN, 0.5)

    def test_nothing_is_picked_until_both_sides_are_scored(self):
        self.assertIsNone(comparison.better_of(None, 2.0))
        self.assertIsNone(comparison.better_of(2.0, None))
        self.assertIsNone(comparison.better_of(None, None))


class ScoredRuns(unittest.TestCase):
    """A benchmark that gives each task a score and no pass or fail - a
    conversation's mean token F1 - is compared on its scores."""

    def scored(self, task, score, parts):
        return trial(task, outcome="scored", reward=None, score=score, n_parts=parts)

    def test_two_readers_are_told_apart_by_their_scores(self):
        a = job([self.scored("conv-26", 0.6, 150), self.scored("conv-30", 0.4, 50)], dataset="locomo10", job_id="gpt-4-turbo")
        b = job([self.scored("conv-26", 0.6, 150), self.scored("conv-30", 0.7, 50)], dataset="locomo10", job_id="gpt-3.5")
        view = comparison.build(selected(a, b), "matched")
        self.assertEqual([(r.task, r.differs) for r in view.tasks], [("conv-30", True), ("conv-26", False)])   # a score apart, not an outcome
        self.assertEqual([round(j.mean_score, 3) for j in view.jobs], [0.55, 0.625])     # weighted by questions: (0.6*150 + 0.4*50) / 200


class SetupOptions(unittest.TestCase):
    def test_only_the_selected_agent_uses_the_recorded_revision_or_legacy_baseline(self):
        from nullius.compare import cli
        from nullius.runs.names import Names

        bench = "example"
        names = Names()
        names._definitions = {bench: {"options": {"revision": {
            "compare": True, "compare_missing": "baseline", "when": {"agent": ["reader"]}, "setups": ["model", "original"],
            "names": {"baseline": "Baseline · main · 2026-01-01", "v0.2.0": "Release · v0.2.0",
                      "main-20260115": "main · 2026-01-15"}}}}}
        run = job([trial("a")], agent="reader")
        options = {"agent": "reader"}
        run.identity = {"benchmark": bench, "benchmark_options": options,
                        "setup": {"name": "original", "agent": "reader", "label": "Reader"}}
        for key, label in [(None, "Baseline · main · 2026-01-01"), ("v0.2.0", "Release · v0.2.0"),
                           ("main-20260115", "main · 2026-01-15"), ("v0.3.0", "v0.3.0")]:
            if key:
                options["revision"] = key
            column = cli.column(run, "whole", names)
            self.assertEqual(column["agent"], "Reader")
            self.assertEqual(column["setup"], "Reader · " + label)
        run.identity["benchmark"] = "other"
        self.assertEqual(names.setup_options(run), "")
        run.identity["benchmark"] = bench
        run.identity["setup"]["agent"] = "writer"
        self.assertEqual(names.setup_options(run), "")

    def test_comparison_uses_only_declared_options_and_recorded_values(self):
        from nullius.runs.names import Names

        names = Names()
        names._definitions = {"search": {"options": {
            "index": {"compare": True, "names": {"vec": "Vector"}},
            "debug": {},
            "depth": {"compare": True, "when": {"index": ["vec"]}},
            "mode": {"compare": True, "default": "fast"},
        }}}
        run = job([trial("a")])
        options = {"depth": "5", "debug": "on", "index": "vec"}
        run.identity = {"benchmark": "search", "benchmark_options": options}
        self.assertEqual(names.setup_options(run), "Vector · 5")
        options["index"] = "text"
        self.assertEqual(names.setup_options(run), "text")

    def test_legacy_value_must_be_valid_and_scoped_to_the_dataset(self):
        from nullius.runs.names import Names
        from nullius.standard.contract import definitions

        names = Names()
        mode = {"values": ["fast", "exact"], "summary": "The search mode.", "default": "fast",
                "compare": True, "compare_missing": "exact", "datasets": ["archive"]}
        bench = {"options": {"mode": mode}, "datasets": [{"id": "archive"}]}
        names._definitions = {"search": bench}
        run = job([trial("a")], dataset="archive")
        run.identity = {"benchmark": "search"}
        self.assertEqual(definitions._bench_options(bench), [])
        self.assertEqual(names.setup_options(run), "exact")
        run.dataset = "new"
        self.assertEqual(names.setup_options(run), "")
        mode["compare_missing"] = "unavailable"
        self.assertTrue(definitions._bench_options(bench))


if __name__ == "__main__":
    unittest.main()
