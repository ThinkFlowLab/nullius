"""The board over labelled tasks: the cohort is applied before scoring, only shared tasks rank, a hidden axis leaves
Overall, a hidden run lets another count, and runs set aside are said once per benchmark version."""
import unittest

from tests.test_leaderboard_labels import BENCH, GOOD, run
from nullius.leaderboard import board, labels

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
        self.assertEqual([(r["agent"], r["rank"]["capabilities"]) for r in got["rows"]], [("codex", 1), ("goose", 1), ("idle", None)])
        self.assertEqual((rows["codex"]["shared"]["axes"]["Safety"]["resolved"], rows["codex"]["every"]["axes"]["Safety"]["n"]), (1, 2))
        self.assertEqual((rows["idle"]["shared"], rows["idle"]["has_runs"], rows["idle"]["evaluated"]), (None, False, 0))
        # an axis no shared task holds has no rate: 0 tasks, never 0%
        self.assertEqual(rows["codex"]["shared"]["axes"]["Memory"], {"n": 0, "resolved": None, "mean_score": None, "benchmarks": []})
        self.assertEqual(build(self.jobs, tasks="every")[0]["tasks"], "every")
        self.assertRaises(ValueError, build, self.jobs, tasks="all")

    def test_the_every_task_view_gives_no_rank_and_orders_evaluated_rows_first_then_by_name(self):
        jobs = [of("codex", "one", {"a": "agent_error"}), of("goose", "two", {"a": "resolved"})]
        self.assertEqual([(r["agent"], r["rank"]["capabilities"]) for r in build(jobs)[0]["rows"]], [("goose", 1), ("codex", 2), ("idle", None)])
        every = build(jobs, tasks="every")[0]
        self.assertEqual([(r["agent"], r["rank"]) for r in every["rows"]],
                         [(agent, {"capabilities": None, "domains": None}) for agent in ("codex", "goose", "idle")])
        self.assertEqual(every["rows"][1]["shared"]["overall"]["capabilities"]["resolved"], 1)      # the shared view is still held

    def test_the_cohort_is_applied_before_anything_is_scored(self):
        alone, rows = build(self.jobs, rows=[next(r["key"] for r in build(self.jobs)[0]["rows"] if r["agent"] == "codex")])
        self.assertEqual((alone["n"]["Safety"], rows["codex"]["shared"]["axes"]["Safety"]["n"], rows["goose"]["shared"]), (2, 2, None))
        self.assertEqual((rows["codex"]["rank"], rows["goose"]["rank"]), ({"capabilities": 1, "domains": 1}, {"capabilities": None, "domains": None}))
        # a row with nothing evaluated leaves no shared task, and no rank
        none, rows = build(self.jobs, rows=[r["key"] for r in alone["rows"]])
        self.assertEqual((none["n_overall"], rows["codex"]["rank"]["capabilities"], rows["codex"]["shared"]["overall"]["capabilities"]["resolved"]),
                         ({"capabilities": 0, "domains": 0}, None, None))
        self.assertRaises(ValueError, build, self.jobs, rows=["nobody"])

    def test_a_hidden_axis_leaves_overall_and_four_are_hidden_unless_asked(self):
        got, rows = build(self.jobs)
        self.assertEqual((got["hidden"], "Coding" in got["domains"]), (list(labels.HIDDEN), False))
        overall = lambda rows: rows["codex"]["shared"]["overall"]["capabilities"]
        self.assertEqual((overall(rows)["n"], overall(rows)["resolved"]), (2, .5))
        less, rows = build(self.jobs, hide_axes=["Execution"])
        self.assertEqual((overall(rows)["n"], overall(rows)["resolved"], "Execution" in less["axes"]), (1, 1, False))
        shown, rows = build(self.jobs, show_axes=["Coding"])
        self.assertEqual((shown["domains"][-1], rows["codex"]["shared"]["axes"]["Coding"]["n"]), ("Coding", 2))
        # with nothing asked, a row no shown axis can score stays out of the cohort
        self.assertEqual([len(build(self.jobs, hide_axes=["Execution", "Shopping", "Safety"], show_axes=shown)[0]["cohort"]) for shown in ([], ["Coding"])], [0, 2])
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
        got = build(self.jobs, show_axes=["Coding"], hide_axes=["Safety"])[0]
        self.assertEqual(got["about"], {a: {"definition": labels.DEFINITIONS[a]} for a in got["axes"]})
        self.assertEqual(("Coding" in got["about"], "Safety" in got["about"]), (True, False))

    def test_time_and_cost_are_read_from_each_view_and_familys_own_trials(self):
        sources = {}
        got = board.build(self.jobs, AGENTS, BENCHMARKS, {"shop": GOOD}, metric_sources=sources)
        row = next(r for r in got["rows"] if r["agent"] == "codex")
        self.assertEqual({v: {f: row[v]["metrics"][f]["cost"]["count"] for f in labels.FAMILIES} for v in board.TASKS},
                         {"shared": {"capabilities": 2, "domains": 2}, "every": {"capabilities": 3, "domains": 3}})
        self.assertEqual({v: sorted(sources[row["key"]][v]) for v in sources[row["key"]]}, {"shared": ["capabilities", "domains"], "every": ["capabilities", "domains"]})
        self.assertEqual(got["empty"], "")
        self.assertEqual(board.build(self.jobs, AGENTS, BENCHMARKS, {})["empty"], "No labelled task in the runs shown")


if __name__ == "__main__":
    unittest.main()
