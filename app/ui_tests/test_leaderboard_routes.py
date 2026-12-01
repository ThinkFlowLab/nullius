"""Leaderboard pages, the command beside them, what is left of saved Scoring weights and deferred response isolation."""
from contextlib import ExitStack, redirect_stdout
import io
import json
import os
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from .test_routes import web
from tests.test_comparison import job, trial
from nullius import cli
from nullius import paths
from nullius.runs import parse
from nullius.leaderboard import labels, service
from nullius.standard.contract import definitions


class LeaderboardRoutes(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.folder = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.stack.enter_context(patch.dict(os.environ, NULLIUS_HOME=self.folder))
        self.stack.enter_context(patch.dict(web.shared.STATE, workspace=None, roots=[], job_roots=[], label=""))
        self.stack.enter_context(patch.dict(web.app.config, TESTING=True))
        self.jobs = []
        self.stack.enter_context(patch.object(web.shared, "_load_jobs", side_effect=lambda: self.jobs))
        # GAIA's tasks labelled Retrieval, tau3-bench's banking ones Retrieval and Money: no entry ships labels
        rules = {"gaia": [{"axes": ["Retrieval"]}], "tau3-bench": [{"dataset": "banking_knowledge", "axes": ["Retrieval", "Money"]},
                                                                    {"dataset": "retail", "axes": ["Shopping"]}, {"dataset": "airline", "axes": ["Travel"]}]}
        by_key = lambda benchmarks, key: [b for b in benchmarks if b["key"] == key]
        self.stack.enter_context(patch.object(labels, "load", lambda benchmarks: {
            key: labels.check({"schema": 1, "labels": rules.get(key, [])}, by_key(benchmarks, key)) for key in {b["key"] for b in benchmarks}}))
        self.client = web.app.test_client()

    def run_of(self, agent, name, outcomes, benchmark="gaia", dataset="gaia-validation", folder="/unused", **fields):
        """A finished standard run: a trial per unit, each recording its benchmark and version."""
        own = {"benchmark": benchmark, "benchmark_version": definitions.version_identity(definitions.get("benchmark", benchmark))}
        got = replace(job([trial(f"{benchmark}/{unit}", outcome, unit=unit, trial_name=f"{name}-{unit}", **own, **fields) for unit, outcome in outcomes.items()],
                          dataset=dataset, agent=agent, job_id=name), dir=f"{folder}/{name}")
        got.identity = dict(own, agent=agent, agent_version=definitions.get("agent", agent)["_version"], model="model")
        self.jobs.append(got)
        return got

    def text(self, *words):
        """What the command prints for these runs."""
        output = io.StringIO()
        with patch.object(parse, "load_all", return_value=self.jobs), redirect_stdout(output):
            self.assertEqual(cli.main(["leaderboard", self.folder, *words]), 0)
        return output.getvalue()

    def test_empty_pages_keep_catalogue_axes_and_four_blocks(self):
        # no mode in the address is the setting's, rendered at once: the page's script writes it into the address
        with patch.dict(os.environ, LEADERBOARD_UNCHECKED_LABELS="include"):
            asked = self.client.get("/leaderboard?tasks=every")
        self.assertEqual(asked.status_code, 200)
        self.assertIn('value="include" aria-pressed="true"', asked.get_data(as_text=True))
        response = self.client.get("/leaderboard")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn('value="omit" aria-pressed="true"', html)
        self.assertIn("No workspace open", html)
        for name in labels.AXES:
            self.assertIn(name, html)
        positions = [html.index(f'id="{key}"') for key in ("leaderboard-table", "leaderboard-efficiency", "leaderboard-strips", "leaderboard-radars")]
        self.assertEqual(positions, sorted(positions))
        # the Leaderboard offers its own page sizes; every other table keeps the shared ones
        import re
        sizes = lambda markup: re.findall(r"<option[^>]*>(\w+)</option>", re.search(r"<select data-per>(.*?)</select>", markup, re.S).group(1))
        self.assertEqual(sizes(html), ["5", "10", "25", "50", "All"])
        with web.app.test_request_context():
            self.assertEqual(sizes(str(web.app.jinja_env.get_template("_tables.html").module.pager("any"))), ["10", "25", "100", "All"])
        self.assertIn("OpenAI", html)
        self.assertIn("2.2.2", html)
        for gone in ("/scoring", "/api/scoring", "/api/leaderboard/comparison"):
            self.assertEqual(self.client.get(gone).status_code, 404, gone)

    def test_page_and_command_agree_whatever_is_asked_without_eager_trace_loads(self):
        self.run_of("codex", "one", {"a": "resolved", "b": "agent_error", "c": "resolved"})
        self.run_of("goose", "two", {"a": "resolved", "b": "resolved"})
        self.run_of("codex", "bank", {"x": "resolved"}, "tau3-bench", "banking_knowledge")
        with patch("nullius.traces.trajectory.load") as load:
            response = self.client.get("/api/leaderboard")
            self.assertEqual(response.status_code, 200)
            document = response.get_json()
            load.assert_not_called()
        rows = {r["agent"]: r for r in document["rows"] if r["has_runs"]}
        cell = rows["codex"]["shared"]["axes"]["Retrieval"]
        self.assertEqual((document["n"]["Retrieval"], cell["n"], cell["resolved"], rows["codex"]["every"]["axes"]["Retrieval"]["n"]), (2, 2, .5, 4))
        self.assertEqual((rows["goose"]["rank"]["capabilities"], rows["codex"]["rank"]["capabilities"]), (1, 2))
        # Money is shared by nobody: no task, no rate, and no rank in its family
        self.assertEqual((document["n"]["Money"], rows["codex"]["shared"]["axes"]["Money"]["resolved"], rows["codex"]["rank"]["domains"]), (0, None, None))
        gaia, = cell["benchmarks"]
        self.assertEqual(len(gaia["version"]), 40)
        key = rows["codex"]["key"]
        for query, words in (({}, []), ({"row": key}, ["--row", key]), ({"tasks": "every"}, ["--every-task"]),
                             ({"hide_axis": "Retrieval", "show_axis": "Coding"}, ["--hide-axis", "Retrieval", "--show-axis", "Coding"]),
                             ({"hide_run": "one", "hide_version": "tau3-bench@" + rows["codex"]["every"]["axes"]["Money"]["benchmarks"][0]["version"]},
                              ["--hide-run", "one", "--hide-version", "tau3-bench@" + rows["codex"]["every"]["axes"]["Money"]["benchmarks"][0]["version"]]),
                             ({"unchecked": "include"}, ["--unchecked-labels", "include"])):
            page = self.client.get("/api/leaderboard", query_string=query).get_json()
            output = io.StringIO()
            with patch.object(parse, "load_all", return_value=self.jobs), redirect_stdout(output):
                self.assertEqual(cli.main(["leaderboard", self.folder, "--json", *words]), 0)
            command = json.loads(output.getvalue())
            for part in ("rows", "tasks", "unchecked", "cohort", "axes", "n", "n_overall", "warnings", "versions", "selected"):
                self.assertEqual(command[part], page[part], (query, part))
        # the cohort is applied before scoring, and the address carries everything asked
        alone = self.client.get("/api/leaderboard", query_string={"row": key}).get_json()
        self.assertEqual((alone["n"]["Retrieval"], alone["n"]["Money"], alone["cohort"]), (4, 1, [key]))
        # an empty ``row=`` is a cohort of none, not the default: nothing shared, nobody ranked
        empty = self.client.get("/api/leaderboard?row=").get_json()
        self.assertEqual((empty["cohort"], empty["n"]["Retrieval"], [r["rank"]["capabilities"] for r in empty["rows"] if r["rank"]["capabilities"]]), ([], 0, []))
        less = self.client.get("/api/leaderboard", query_string={"hide_axis": "Retrieval", "row": key}).get_json()
        overall = lambda doc: next(r for r in doc["rows"] if r["key"] == key)["shared"]["overall"]["capabilities"]
        self.assertEqual((overall(alone)["n"], overall(less)["n"]), (4, 0))
        for query in ({"row": "nobody"}, {"tasks": "all"}, {"hide_axis": "Speed"}, {"unchecked": "sometimes"}):
            self.assertEqual(self.client.get("/api/leaderboard", query_string=query).status_code, 400, query)
            self.assertEqual(self.client.get("/leaderboard", query_string=query).status_code, 400, query)
        response = self.client.get("/api/leaderboard/metrics", query_string={"context": "old-workspace"})
        self.assertEqual(response.status_code, 409)
        asked = self.client.get("/api/leaderboard/metrics", query_string={"context": alone["context"], "row": key})
        self.assertEqual((asked.status_code, sorted(asked.get_json()["rows"][0])), (200, ["every", "key", "shared"]))

    def test_runs_of_one_name_in_two_folders_stay_apart_on_the_page_as_in_the_command(self):
        self.run_of("codex", "same", {"0": "resolved"}, folder="/one", cost_usd=1.0)
        self.run_of("codex", "same", {"0": "resolved"}, "tau3-bench", "banking_knowledge", folder="/two", cost_usd=3.0)
        document = self.client.get("/api/leaderboard").get_json()
        row = next(r for r in document["rows"] if r["has_runs"])
        self.assertEqual(row["shared"]["metrics"]["capabilities"]["cost"], {"value": 2.0, "count": 2})          # both trials, each once
        # a name two folders hold opens the first of them: each is named by its folder, without a link
        self.assertEqual([(r["id"], r["url"]) for r in document["runs"]], [("/one/same", ""), ("/two/same", "")])
        self.jobs[:] = [self.run_of("codex", "first", {"0": "resolved"}), self.run_of("goose", "second", {"0": "agent_error"})]
        with patch.object(web.shared, "_jobs_for_request", side_effect=lambda: self.jobs), patch.object(web.runs, "render_template", return_value="") as opened:
            for run in self.client.get("/api/leaderboard").get_json()["runs"]:
                self.assertEqual(self.client.get(run["url"]).status_code, 200)
                self.assertEqual(opened.call_args.kwargs["job"].job_id, run["id"])

    def test_an_axis_names_the_runs_its_own_tasks_come_from_on_the_page_as_in_the_command(self):
        self.run_of("codex", "bank", {"x": "resolved"}, "tau3-bench", "banking_knowledge")
        self.run_of("codex", "shop", {"y": "resolved"}, "tau3-bench", "retail")
        row = next(r for r in self.client.get("/api/leaderboard").get_json()["rows"] if r["has_runs"])
        self.assertEqual({axis: row["shared"]["axes"][axis]["benchmarks"][0]["runs"] for axis in ("Money", "Retrieval", "Shopping")},
                         {"Money": ["bank"], "Retrieval": ["bank"], "Shopping": ["shop"]})
        text = self.text()
        self.assertEqual((text.count("1 tasks · runs bank\n"), text.count("1 tasks · runs shop\n"), text.count("runs bank, shop")), (2, 1, 0))

    def test_the_command_says_why_a_run_scores_nothing(self):
        self.run_of("codex", "one", {"a": "resolved"}).identity.pop("benchmark_version")
        self.assertIn("  Warning: one: benchmark version not recorded\n", self.text())

    def test_the_command_gives_each_axis_its_pass3_and_each_family_its_means_per_attempt(self):
        for name, dataset, outcome in (("bank", "banking_knowledge", "resolved"), ("air", "airline", "agent_error")):
            run = self.run_of("codex", name, {"x": outcome}, "tau3-bench", dataset, cost_usd=1.0 if outcome == "resolved" else 10.0)
            run.trials += [replace(run.trials[0], trial_name=f"{name}-x-{i}") for i in (2, 3)]
        lines = self.text().splitlines()
        said = lambda start: next(line for line in lines if line.startswith(start))
        self.assertTrue(said("  Money: ").endswith("· pass^3 100% of 1 tasks"), said("  Money: "))
        self.assertTrue(said("  Travel: ").endswith("· pass^3 0% of 1 tasks"), said("  Travel: "))
        # a task attempted three times at $1 costs $1 per attempt, and each family counts its own attempts
        self.assertEqual((said("  Capabilities cost"), said("  Domains cost")),
                         ("  Capabilities cost per attempt: 1.0 (3 observed)", "  Domains cost per attempt: 5.5 (6 observed)"))
        self.assertIn("time or cost per attempt", self.client.get("/leaderboard").get_data(as_text=True))

    def test_saved_scoring_weights_are_said_and_the_file_is_never_touched(self):
        self.run_of("codex", "one", {"a": "resolved"})
        self.assertEqual(self.client.get("/api/leaderboard").get_json()["notice"], "")
        saved = Path(paths.config_dir()) / "scoring.json"
        saved.parent.mkdir(parents=True, exist_ok=True)
        saved.write_text("{")                                          # whatever it holds: nothing reads it
        before = saved.stat().st_mtime_ns
        html = self.client.get("/leaderboard").get_data(as_text=True)
        self.assertEqual(html.count(service.NOTICE), 1)
        document = self.client.get("/api/leaderboard").get_json()
        self.assertEqual((document["notice"], next(r for r in document["rows"] if r["has_runs"])["shared"]["axes"]["Retrieval"]["resolved"]), (service.NOTICE, 1))
        self.assertEqual((saved.read_text(), saved.stat().st_mtime_ns), ("{", before))


if __name__ == "__main__":
    unittest.main()
