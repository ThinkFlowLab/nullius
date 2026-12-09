"""The board over labelled tasks: the cohort is applied before scoring, only shared tasks rank, a hidden axis leaves
Overall, a hidden run lets another count, and runs set aside are said once per benchmark version."""
import unittest
from dataclasses import replace
from unittest.mock import patch

from tests.test_leaderboard_labels import BENCH, GOOD, run
from nullius.leaderboard import board, labels, projection

AGENTS = [{"key": key, "label": key.capitalize(), "company": "Maker", "_version": "1", "_default": "1"} for key in ("codex", "goose", "idle")]
BENCHMARKS = [dict(b, label="Shop") for b in BENCH]


def of(agent, name, outcomes, **options):
    """A finished run of ``shop`` by a catalogue agent."""
    got = run(name, outcomes, **options)
    got.identity = dict(got.identity, agent=agent, model="m")
    return got


def build(jobs, **asked):
    got = board.build(jobs, AGENTS, BENCHMARKS, {"shop": GOOD}, **asked)
    return got, {r["agent"]: r for r in got["rows"]}


class Board(unittest.TestCase):
    def setUp(self):
        # a and c are Shopping and Execution; a and b are Safety; b is no Execution
        self.jobs = [of("codex", "one", {"a": "resolved", "b": "resolved", "c": "agent_error"}),
                     of("goose", "two", {"a": "agent_error", "c": "resolved"})]

    def test_rows_rank_on_the_tasks_they_share_and_never_on_their_own(self):
        got, rows = build(self.jobs)
        self.assertEqual((got["tasks"], got["n"]["Safety"], got["n_overall"], len(got["cohort"])), ("shared", 1, {"capabilities": 2, "domains": 2}, 2))
        self.assertEqual((got["never_run"], [(r["agent"], r["rank"]["capabilities"]) for r in got["rows"]]), ("hide", [("codex", 1), ("goose", 1)]))
        self.assertEqual((rows["codex"]["shared"]["axes"]["Safety"]["resolved"], rows["codex"]["every"]["axes"]["Safety"]["n"]), (1, 2))
        # a catalogue agent never run is a row only when asked, and never ranked
        shown, rows = build(self.jobs, never_run="show")
        self.assertEqual([(r["agent"], r["rank"]["capabilities"]) for r in shown["rows"]], [("codex", 1), ("goose", 1), ("idle", None)])
        self.assertEqual((rows["idle"]["shared"], rows["idle"]["has_runs"], rows["idle"]["evaluated"]), (None, False, 0))
        self.assertRaises(ValueError, build, self.jobs, never_run="all")
        self.assertRaises(ValueError, board.check, self.jobs, AGENTS, never_run="all")
        # an axis no shared task holds has no rate: 0 tasks, never 0%
        self.assertEqual(rows["codex"]["shared"]["axes"]["Memory"], {"n": 0, "resolved": None, "mean_score": None, "benchmarks": []})
        self.assertEqual(build(self.jobs, tasks="every")[0]["tasks"], "every")
        self.assertRaises(ValueError, build, self.jobs, tasks="all")

    def test_the_every_task_view_gives_no_rank_and_orders_evaluated_rows_first_then_by_name(self):
        jobs = [of("codex", "one", {"a": "agent_error"}), of("goose", "two", {"a": "resolved"})]
        self.assertEqual([(r["agent"], r["rank"]["capabilities"]) for r in build(jobs, never_run="show")[0]["rows"]], [("goose", 1), ("codex", 2), ("idle", None)])
        every = build(jobs, tasks="every", never_run="show")[0]
        self.assertEqual([(r["agent"], r["rank"]) for r in every["rows"]],
                         [(agent, {"capabilities": None, "domains": None}) for agent in ("codex", "goose", "idle")])
        self.assertEqual(every["rows"][1]["shared"]["overall"]["capabilities"]["resolved"], 1)      # the shared view is still held

    def test_the_cohort_is_applied_before_anything_is_scored(self):
        alone, rows = build(self.jobs, rows=[next(r["key"] for r in build(self.jobs)[0]["rows"] if r["agent"] == "codex")])
        self.assertEqual((alone["n"]["Safety"], rows["codex"]["shared"]["axes"]["Safety"]["n"], rows["goose"]["shared"]), (2, 2, None))
        self.assertEqual((rows["codex"]["rank"], rows["goose"]["rank"]), ({"capabilities": 1, "domains": 1}, {"capabilities": None, "domains": None}))
        # a row with nothing evaluated leaves no shared task, and no rank
        none, rows = build(self.jobs, rows=[r["key"] for r in build(self.jobs, never_run="show")[0]["rows"]], never_run="show")
        self.assertEqual((none["n_overall"], rows["codex"]["rank"]["capabilities"], rows["codex"]["shared"]["overall"]["capabilities"]["resolved"]),
                         ({"capabilities": 0, "domains": 0}, None, None))
        self.assertRaises(ValueError, build, self.jobs, rows=["nobody"])

    def test_a_hidden_axis_leaves_overall_and_every_axis_is_shown_by_default(self):
        got, rows = build(self.jobs)
        self.assertEqual((got["hidden"], got["domains"][-1], rows["codex"]["shared"]["axes"]["Software engineering"]["n"]), ([], "Software engineering", 2))
        overall = lambda rows: rows["codex"]["shared"]["overall"]["capabilities"]
        self.assertEqual((overall(rows)["n"], overall(rows)["resolved"]), (2, .5))
        less, rows = build(self.jobs, hide_axes=["Execution"])
        self.assertEqual((overall(rows)["n"], overall(rows)["resolved"], "Execution" in less["axes"]), (1, 1, False))
        # with nothing asked, a row no shown axis can score stays out of the cohort
        self.assertEqual([len(build(self.jobs, hide_axes=["Execution", "Shopping", "Safety", *more])[0]["cohort"]) for more in (["Software engineering"], [])], [0, 2])
        self.assertRaises(ValueError, build, self.jobs, hide_axes=["Speed"])

    def test_a_hidden_run_lets_another_count_and_runs_set_aside_are_said_once_a_version(self):
        jobs = self.jobs + [of("codex", "older", {"a": "agent_error"}, later=-5), of("codex", "oldest", {"a": "agent_error"}, later=-9),
                            of("codex", "next", {"a": "resolved"}, version="v2")]
        got, rows = build(jobs, rows=None)
        self.assertEqual((got["warnings"][-1], got["set_aside"]), ("Shop v1: 2 runs set aside. Hide a run to count another.",
                                                                    [{"benchmark": "shop", "version": "v1", "runs": ["older", "oldest"]}]))
        self.assertEqual((rows["codex"]["runs"], rows["codex"]["warnings"]), (["next", "one"], []))
        self.assertEqual([(r["id"], r["counts"], r["hidden"]) for r in got["runs"] if r["version"] == "shop@v1" and r["row"] == rows["codex"]["key"]],
                         [("older", False, False), ("oldest", False, False), ("one", True, False)])
        hidden, rows = build(jobs, hide_runs=["one"], hide_versions=["shop@v2"])
        self.assertEqual((rows["codex"]["runs"], rows["codex"]["every"]["axes"]["Safety"]["resolved"]), (["older"], 0))
        self.assertEqual(([v["hidden"] for v in hidden["versions"]], hidden["set_aside"][0]["runs"]), ([False, True], ["oldest"]))

    def test_pass3_is_over_the_tasks_or_each_version_that_recorded_three_attempts(self):
        thrice = of("codex", "thrice", {"a": "resolved resolved agent_error", "b": "resolved resolved resolved"})
        view = build([thrice])[1]["codex"]["every"]
        self.assertEqual((view["pass3"], view["evidence"]["pass3"]["Memory"]), ([{"name": "", "value": .5, "n": 2}], []))
        mixed = build([thrice, of("codex", "once", {"a": "resolved"}, version="v2")], unchecked="include")[1]["codex"]["every"]
        self.assertEqual(mixed["pass3"], [{"name": "Shop v1", "value": .5, "n": 2}])

    def test_each_shown_axis_says_what_it_is(self):
        got = build(self.jobs, hide_axes=["Safety"])[0]
        self.assertEqual(got["about"], {a: {"definition": labels.DEFINITIONS[a]} for a in got["axes"]})
        self.assertEqual(("Software engineering" in got["about"], "Safety" in got["about"]), (True, False))

    def test_time_and_cost_are_read_from_each_view_and_familys_own_trials(self):
        sources = {}
        got = board.build(self.jobs, AGENTS, BENCHMARKS, {"shop": GOOD}, metric_sources=sources)
        row = next(r for r in got["rows"] if r["agent"] == "codex")
        self.assertEqual({v: {f: row[v]["metrics"][f]["cost"]["count"] for f in labels.FAMILIES} for v in board.TASKS},
                         {"shared": {"capabilities": 2, "domains": 2}, "every": {"capabilities": 3, "domains": 3}})
        self.assertEqual({v: sorted(sources[row["key"]][v]) for v in sources[row["key"]]}, {"shared": ["capabilities", "domains"], "every": ["capabilities", "domains"]})
        self.assertEqual(got["empty"], "")
        self.assertEqual(board.build(self.jobs, AGENTS, BENCHMARKS, {})["empty"], "No labelled task in the runs shown")

    def test_a_scoring_change_reads_the_tasks_again_only_when_the_jobs_change(self):
        def fresh(jobs, **asked):
            projection._LAST.clear()
            return build(jobs, **asked)[0]
        weighed = {"function": "matrix", "saved": {"shop": {"Safety": 3}}}
        build(self.jobs)
        with patch.object(projection, "_tasks", wraps=projection._tasks) as read:
            for asked in (weighed, {"function": "vector", "vector": {"Safety": 2}}, {}):
                self.assertEqual(build(self.jobs, **asked)[0], fresh(self.jobs, **asked), asked)
                build(self.jobs, **asked)
            self.assertEqual(read.call_count, 3 * len(build(self.jobs)[0]["rows"]))     # each fresh build alone
            read.reset_mock()
            changed = [self.jobs[0], of("goose", "two", {"a": "resolved", "c": "resolved"})]
            got = build(changed, **weighed)[0]
            self.assertEqual(read.call_count, len(got["rows"]))
            self.assertEqual(got, fresh(changed, **weighed))
            self.assertNotEqual(got["rows"], build(self.jobs, **weighed)[0]["rows"])

    def test_a_reused_build_follows_a_trial_changed_in_place_and_the_order_of_the_rows(self):
        def fresh(jobs, **asked):
            projection._LAST.clear()
            return build(jobs, **asked)[0]
        ran = {}
        projection.project({"codex": self.jobs[:1]}, BENCHMARKS, {"shop": GOOD}, trials=ran)
        ran["codex"]["every"]["capabilities"][0].outcome = "agent_error"         # an attempt handed out, changed
        self.assertEqual(build(self.jobs)[0], fresh(self.jobs))
        self.jobs[1].trials.clear()
        self.assertEqual(build(self.jobs)[0], fresh(self.jobs))
        self.jobs[1].identity["benchmark_version"] = "v2"
        self.assertEqual(build(self.jobs)[0], fresh(self.jobs))
        jobs = [of("codex", "one", {"a": "resolved"}), of("goose", "two", {"a": "resolved"})]
        build(jobs)
        self.assertEqual(build(jobs[::-1])[0], fresh(jobs[::-1]))                 # the cohort in the rows' order

    def test_a_reuse_owns_what_it_read_and_lends_none_of_it(self):
        make = lambda: {"r": [of("codex", "one", {"a": "resolved", "b": "resolved"}, c=1)]}
        project = lambda rows, **asked: (projection.project(rows, BENCHMARKS, {"shop": GOOD}, trials=asked.setdefault("ran", {})), asked["ran"])
        def fresh(rows):
            projection._LAST.clear()
            return project(rows)
        lent = project(make())[1]["r"]["every"]["capabilities"][0]               # a trial handed out, then changed
        lent.cost_usd, lent.dir, lent.outcome = 99.0, "/elsewhere", "agent_error"
        self.assertEqual(project(make()), fresh(make()))
        rows, real = make(), projection._base
        def changed_meanwhile(*inputs):                                        # a change after the reuse was missed
            rows["r"][0].trials[0].outcome = "agent_error"
            return real(*inputs)
        projection._LAST.clear()
        with patch.object(projection, "_base", side_effect=changed_meanwhile):
            project(rows)
        self.assertEqual(project(make()), fresh(make()))
        # the caller's list changed during the call: its trials are those it had when the call began
        for probe in (lambda ts: ts.insert(0, replace(ts[0], outcome="infra_error", cost_usd=99.0, dir="/infra")), list.clear):
            rows = make()
            def edited_meanwhile(*inputs, rows=rows, probe=probe):
                probe(rows["r"][0].trials)
                return real(*inputs)
            projection._LAST.clear()
            with patch.object(projection, "_base", side_effect=edited_meanwhile):
                self.assertEqual(project(rows), fresh(make()))
        # a score that is no number is never one that is
        self.assertEqual(project(make()), fresh(make()))
        flag = make()
        next(t for t in flag["r"][0].trials if t.unit == "c").score = True
        self.assertEqual(project(flag), fresh(flag))
        self.assertIn("one: Unsupported score scale", project(flag)[0]["rows"]["r"]["warnings"])

    def test_check_refuses_what_build_does_and_groups_the_runs_once(self):
        keys = [r["key"] for r in build(self.jobs)[0]["rows"]]
        with patch.object(board, "_rows", wraps=board._rows) as grouped:
            board.check(self.jobs, AGENTS, rows=keys)
            build(self.jobs, rows=keys)
            board.check(self.jobs, AGENTS, function="vector")
        self.assertEqual(grouped.call_count, 2)                                 # no row asked: nothing to group
        for asked in ({"function": "other"}, {"tasks": "all"}, {"hide_axes": ["Speed"]}, {"unchecked": "sometimes"}, {"rows": ["nobody"]}):
            with self.assertRaises(ValueError) as built:
                build(self.jobs, **asked)
            with self.assertRaises(ValueError) as checked:
                board.check(self.jobs, AGENTS, **asked)
            self.assertEqual(str(built.exception), str(checked.exception), asked)


if __name__ == "__main__":
    unittest.main()
