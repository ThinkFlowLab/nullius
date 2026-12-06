"""The board over labelled tasks: the cohort is applied before scoring, only shared tasks rank, a hidden axis leaves
Overall, a hidden run lets another count, and runs set aside are said once per benchmark version."""
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from unittest.mock import patch

from tests.test_leaderboard_labels import BENCH, GOOD, run
from nullius.leaderboard import board, cli, labels, projection, weights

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


class Unsupported(unittest.TestCase):
    """A suite's board: each row's Suite line counts every task of the suite, the members its runs record as
    unsupported for its agent and the tasks it did not measure as misses, apart; outside the suite they count nowhere."""
    SUITE = {"key": "demo", "version": "2026-12", "hash": "h", "members": [
        {"id": "shop.retail", "benchmark": "shop", "version": "v1", "dataset": "retail", "units": ["a", "b", "c"]},
        {"id": "desk.all", "benchmark": "desk", "version": "d1", "dataset": "all", "units": ["x", "y"]}]}
    BENCHMARKS = BENCHMARKS + [{"key": "desk", "_version": "d1", "label": "Desk", "datasets": [{"id": "all"}]}]
    LABELS = {"shop": GOOD, "desk": labels.check({"schema": 1, "labels": [{"axes": ["Execution"]}]}, BENCHMARKS)}

    def desk(self, outcomes):
        desk = of("codex", "desk", {})
        desk.trials = [replace(t, task_name=f"desk/{t.unit}", benchmark="desk", benchmark_version="d1") for t in of("codex", "desk", outcomes).trials]
        return replace(desk, dataset="all", identity=dict(desk.identity, benchmark="desk", benchmark_version="d1", backend="container"),
                       suite=self.mark("desk.all"))

    def mark(self, *members, **more):
        return dict({k: self.SUITE[k] for k in ("key", "version", "hash")}, members=list(members), **more)

    def setUp(self):
        self.jobs = [replace(of("codex", "one", {"a": "resolved", "b": "resolved", "c": "agent_error"}), suite=self.mark("shop.retail")),
                     self.desk({"x": "resolved", "y": "agent_error"}),
                     replace(of("goose", "two", {"a": "resolved", "b": "resolved", "c": "resolved"}),
                             suite=self.mark("shop.retail", unsupported=[{"member": "desk.all", "why": "needs a desktop"}]))]

    def build(self, labels_=None, **asked):
        got = board.build(self.jobs, AGENTS, self.BENCHMARKS, labels_ or self.LABELS, **asked)
        return got, {r["agent"]: r for r in got["rows"] if r["has_runs"]}

    def goose(self, suite):
        return {k: v for k, v in suite.items() if k != "shared_rank"} == {"n": 5, "resolved": .6, "mean_score": .6, "supported": 3, "unsupported": 2, "unmeasured": 0, "rank": 1,
                "adjusted": {"n": 3, "resolved": 1, "mean_score": 1}, "benchmarks": [{"benchmark": "desk", "version": "d1", "name": "Desk d1"}]}

    def test_the_suite_line_counts_every_task_with_the_unsupported_ones_apart_and_the_adjusted_rates(self):
        got, rows = self.build(suite=self.SUITE)
        self.assertTrue(self.goose(rows["goose"]["suite"]), rows["goose"]["suite"])
        self.assertEqual({k: rows["codex"]["suite"][k] for k in ("n", "resolved", "supported", "unsupported", "unmeasured")},
                         {"n": 5, "resolved": .6, "supported": 5, "unsupported": 0, "unmeasured": 0})
        # the axes compare the measured tasks, as anywhere: Goose's own three, never ranked on the record
        self.assertEqual((rows["goose"]["every"]["overall"]["capabilities"]["n"], rows["goose"]["evaluated"]), (3, 3))
        self.assertIn({"id": "desk@d1", "name": "Desk d1", "hidden": False}, got["versions"])
        lines = list(cli._lines(got, rows["goose"]))
        self.assertIn("  Suite: 60% · mean score 60% · rank 1 · 5 tasks · 3 supported · 2 unsupported: Desk d1 · 0 unmeasured", lines)
        self.assertIn("  Suite adjusted: 100% · mean score 100% · 3 supported", lines)
        self.assertFalse(any("Suite adjusted" in line for line in cli._lines(got, rows["codex"])))
        # a hidden version takes its tasks out of every row's line, and stays listed to show again
        got, rows = self.build(suite=self.SUITE, hide_versions=["desk@d1"])
        self.assertEqual({k: rows["goose"]["suite"][k] for k in ("n", "resolved", "unsupported", "benchmarks")}, {"n": 3, "resolved": 1, "unsupported": 0, "benchmarks": []})
        self.assertIn({"id": "desk@d1", "name": "Desk d1", "hidden": True}, got["versions"])

    def test_the_suite_line_is_the_rows_own_whatever_the_others_measured_the_view_or_the_axes(self):
        self.jobs[1] = self.desk({"x": "setup_error", "y": "setup_error"})             # Codex measured no Desk task
        got, rows = self.build(suite=self.SUITE)
        self.assertTrue(self.goose(rows["goose"]["suite"]), rows["goose"]["suite"])
        # Codex fits Desk: its failed setups are misses, of the Suite and of Suite adjusted alike, and still said
        self.assertEqual({k: rows["codex"]["suite"][k] for k in ("resolved", "supported", "unsupported", "unmeasured", "adjusted")},
                         {"resolved": .4, "supported": 5, "unsupported": 0, "unmeasured": 2, "adjusted": {"n": 5, "resolved": .4, "mean_score": .4}})
        self.assertIn("  Suite: 40% · mean score 40% · rank 2 · 5 tasks · 5 supported · 0 unsupported · 2 unmeasured", list(cli._lines(got, rows["codex"])))
        # Desk with no axis, or Execution hidden: the line still counts it
        bare = dict(self.LABELS, desk=labels.check({"schema": 1, "labels": []}, self.BENCHMARKS))
        for asked in ({"labels_": bare, "tasks": "every"}, {"hide_axes": ["Execution"]}):
            got, rows = self.build(suite=self.SUITE, **asked)
            self.assertTrue(self.goose(rows["goose"]["suite"]), (asked, rows["goose"]["suite"]))
            self.assertIn("  Suite: 60% · mean score 60% · rank 1 · 5 tasks · 3 supported · 2 unsupported: Desk d1 · 0 unmeasured", list(cli._lines(got, rows["goose"])))

    def test_under_a_suite_the_suite_line_leads_and_ranks_and_overall_is_the_shared_one(self):
        self.jobs[1] = self.desk({"x": "resolved", "y": "resolved"})               # Codex: 4 of 5, Goose: 3 of 5
        got, rows = self.build(suite=self.SUITE)
        # the row's rank, which the table's rank column and medals draw, is the Suite rank in either family; Overall's
        # is kept apart for the Shared Overall line
        self.assertEqual([(r["agent"], r["suite"]["rank"], r["rank"], r["suite"]["shared_rank"]) for r in got["rows"]],
                         [("codex", 1, {"capabilities": 1, "domains": 1}, {"capabilities": 2, "domains": 2}),
                          ("goose", 2, {"capabilities": 2, "domains": 2}, {"capabilities": 1, "domains": 1})])
        self.assertIn("  Capabilities Shared Overall: 66.7% · mean score 66.7% · 3 shared · Shared Overall rank 2", list(cli._lines(got, rows["codex"])))
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as root, patch.object(cli.parse, "load_all", return_value=[]), patch.object(cli.service, "weigh"), \
                patch.object(cli.service, "document", return_value=dict(got, notice="", suites=[{"id": got["suite"], "name": "Demo"}])), redirect_stdout(out):
            self.assertEqual(cli.main([root, "--suite", got["suite"]]), 0)
        # the table's rank and Overall columns, and the command's lines, name what they show
        self.assertEqual(got["heads"], {"rank": "Suite rank", "overall": "Shared Overall", "lead": "Suite score"})
        self.assertIn("Suite rank · agent · company · version · Suite score", out.getvalue().splitlines())
        heads = [line.split("\t") for line in out.getvalue().splitlines() if "\t" in line]
        self.assertEqual([(h[0], h[1], h[-1]) for h in heads], [("1", "Codex", "80%"), ("2", "Goose", "60%")])
        # every view: the Suite line still ranks, Overall does not
        got, rows = self.build(suite=self.SUITE, tasks="every")
        self.assertEqual([(r["agent"], r["rank"]["capabilities"], r["suite"]["shared_rank"]["capabilities"]) for r in got["rows"]], [("codex", 1, None), ("goose", 2, None)])
        self.assertEqual((got["heads"]["overall"], build(self.jobs)[0]["heads"]), ("Overall", {"rank": "#", "overall": "Overall", "lead": "Overall"}))
        self.assertIn("  Capabilities Overall: 80% · mean score 80% · 5 tasks, not comparable", list(cli._lines(got, rows["codex"])))
        self.assertEqual(weights.percent(1 / 16), "6.3%")                     # a tie rounds as the page's toFixed does

    def test_a_hidden_version_leaves_what_its_runs_recorded_unsupported_elsewhere(self):
        # Goose: 3 of 3 Shop, 1 of 1 Mail; its Shop run records Desk unsupported. Shop hidden: Mail and Desk remain
        three = dict(self.SUITE, members=self.SUITE["members"] + [{"id": "mail.all", "benchmark": "mail", "version": "m1", "dataset": "all", "units": ["p"]}])
        benchmarks = self.BENCHMARKS + [{"key": "mail", "_version": "m1", "label": "Mail", "datasets": [{"id": "all"}]}]
        mail = of("goose", "mail", {})
        mail.trials = [replace(t, task_name=f"mail/{t.unit}", benchmark="mail", benchmark_version="m1") for t in of("goose", "mail", {"p": "resolved"}).trials]
        mail = replace(mail, dataset="all", identity=dict(mail.identity, benchmark="mail", benchmark_version="m1"), suite=self.mark("mail.all"))
        shop = replace(self.jobs[2], suite=dict(self.jobs[2].suite, members=["shop.retail"]))
        labels_ = dict(self.LABELS, mail=labels.check({"schema": 1, "labels": [{"axes": ["Execution"]}]}, benchmarks))
        got = board.build([shop, mail], AGENTS, benchmarks, labels_, suite=three, hide_versions=["shop@v1"])
        goose = next(r for r in got["rows"] if r["agent"] == "goose")["suite"]
        self.assertEqual({k: goose[k] for k in ("n", "resolved", "supported", "unsupported", "unmeasured", "adjusted")},
                         {"n": 3, "resolved": 1 / 3, "supported": 1, "unsupported": 2, "unmeasured": 0, "adjusted": {"n": 1, "resolved": 1, "mean_score": 1}})
        # a hidden run is left out whole, its record too
        got = board.build([shop, mail], AGENTS, benchmarks, labels_, suite=three, hide_runs=[shop.job_id])
        self.assertEqual(next(r for r in got["rows"] if r["agent"] == "goose")["suite"]["unsupported"], 0)

    def test_every_version_the_suite_pins_is_offered_and_its_labels_said(self):
        del self.jobs[1]                                                       # Desk recorded only as unsupported
        copied = labels.Labels(self.LABELS["desk"].rules, copies=(labels.Copies("all", "more", frozenset({"d2"}), (("x", "z"),)),))
        got, _ = self.build(dict(self.LABELS, desk=copied), suite=self.SUITE)
        self.assertIn("desk d1: 1 task copies not checked at this version, counted apart", got["warnings"])
        self.jobs[1] = replace(self.jobs[1], suite=dict(self.jobs[1].suite, unsupported=[]))   # and now not even that
        got, _ = self.build(suite=self.SUITE)
        self.assertIn({"id": "desk@d1", "name": "Desk d1", "hidden": False}, got["versions"])

    def test_a_run_of_the_member_wins_over_a_record_and_a_change_of_the_record_is_read_again(self):
        self.jobs[2] = replace(self.jobs[2], suite=dict(self.jobs[2].suite, unsupported=[]))        # the same runs, another record
        _, rows = self.build(suite=self.SUITE)
        self.assertEqual({k: rows["goose"]["suite"][k] for k in ("resolved", "unsupported", "unmeasured")}, {"resolved": .6, "unsupported": 0, "unmeasured": 2})
        self.jobs[0] = replace(self.jobs[0], suite=dict(self.jobs[0].suite, unsupported=[{"member": "desk.all", "why": "once"}]))
        _, rows = self.build(suite=self.SUITE)                                 # codex ran Desk: its run counts, not the record
        self.assertEqual((rows["codex"]["suite"]["unsupported"], rows["codex"]["suite"]["resolved"]), (0, .6))

    def test_a_member_a_run_names_counts_as_run_only_on_its_own_benchmark_version_and_dataset(self):
        self.jobs[2] = replace(self.jobs[2], suite=dict(self.jobs[2].suite, members=["shop.retail", "desk.all"]))
        _, rows = self.build(suite=self.SUITE)
        self.assertTrue(self.goose(rows["goose"]["suite"]), rows["goose"]["suite"])

    def test_under_a_suite_an_agent_is_one_row_whatever_backend_each_member_got(self):
        got, rows = self.build(suite=self.SUITE)
        self.assertEqual((sorted(r["agent"] for r in got["rows"]), rows["codex"]["runs"], "backend" in rows["codex"]["identity"]),
                         (["codex", "goose"], ["desk", "one"], False))
        board.check(self.jobs, AGENTS, suite=self.SUITE, rows=[rows["codex"]["key"]])       # the key the board gave is one it knows

    def test_outside_a_suite_unsupported_counts_nowhere(self):
        got, _ = self.build()
        rows = [r for r in got["rows"] if r["has_runs"]]
        self.assertEqual(sorted(r["agent"] for r in rows), ["codex", "codex", "goose"])       # a backend is a row of its own
        goose = next(r for r in rows if r["agent"] == "goose")
        self.assertEqual((goose["every"]["overall"]["capabilities"]["n"], goose["suite"]), (3, None))
        self.assertNotIn("unsupported", str(got))


if __name__ == "__main__":
    unittest.main()
