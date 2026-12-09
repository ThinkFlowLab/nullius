"""Recorded runs through the command, the profile's labels and what is left of its saved Scoring weights, and deferred metrics."""
import json
from pathlib import Path
import shutil
import tempfile
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

from tests.test_comparison import job, trial
from nullius.runs import parse
from nullius.standard.contract import definitions
from nullius.standard.runner import job as recorded_job
from nullius import paths
from nullius.leaderboard import service


class RecordedIdentity(unittest.TestCase):
    def test_a_judge_on_its_own_provider_is_part_of_what_tells_runs_apart(self):
        from types import SimpleNamespace
        from nullius.leaderboard import board
        cfg = lambda **own: {"standard": {"benchmark": "b", "provider": "openai", "kind": "agent", **own}, "agents": [{"model_name": "m"}]}
        own, plain = parse.identity_of(cfg(judge_provider="openrouter"), {}), parse.identity_of(cfg(), {})
        self.assertEqual((own["role_providers"], "role_providers" in plain), ({"judge": "openrouter"}, False))
        row = lambda identity: board.row_identity(SimpleNamespace(identity=identity, agent_name="a", agent_version="", model_name="m",
                                                                  reasoning_effort=None, launch={}))
        self.assertNotEqual(board.key_for(row(own)), board.key_for(row(plain)))
        self.assertNotIn("role_providers", row(plain))          # a run from before keeps its row

    def test_new_standard_runs_record_the_resolved_source_pin(self):
        for key in ("gaia", "osworld1"):
            bench = definitions.get("benchmark", key)
            expected = bench.get("_version") or bench["upstream"]["tested"]
            recorded = recorded_job._version(bench)
            self.assertEqual(recorded["benchmark_version"], expected)
            identity = parse.identity_of({"standard": {"benchmark": key, **recorded}}, {}, "")
            self.assertEqual(identity["benchmark_version"], expected)


def _write_run(root, name, benchmark, dataset, agent="codex", backend="local", outcomes=("pass",), cost=None):
    """A finished run whose config is the standard runner's own."""
    path = Path(root) / name
    path.mkdir(parents=True)
    recorded_job.write_config(str(path), job=name, bench=definitions.get("benchmark", benchmark), other=definitions.get("agent", agent),
                              model="model", provider="openrouter", dataset=dataset, units=[str(i) for i in range(len(outcomes))],
                              concurrency=1, granted=True, backend=backend)
    (path / "result.json").write_text(json.dumps({"started_at": "2026-11-01T10:00:00Z", "finished_at": "2026-11-01T11:00:00Z"}))
    for i, outcome in enumerate(outcomes):
        folder = path / str(i)
        folder.mkdir()
        value = {"task_name": str(i), "trial_name": str(i), "source": benchmark, "agent_info": {"name": agent, "version": "adapter 9.9"},
                 "standard": {"unit": str(i), "benchmark": benchmark, **recorded_job._version(definitions.get("benchmark", benchmark))}}
        if cost is not None:
            value["agent_result"] = {"cost_usd": cost}
        if outcome == "pass":
            value["verifier_result"] = {"rewards": {"reward": 1}}
            (folder / "verifier").mkdir()
            (folder / "verifier" / "reward.txt").write_text("1")
        else:
            value["exception_info"] = {"exception_type": "AgentTimeoutError", "exception_message": "fixture"}
        (folder / "result.json").write_text(json.dumps(value))


def _label(profile, benchmark, rules):
    """The profile's own copy of a bundled benchmark, with these labels."""
    here = Path(paths.catalogue_dir({"NULLIUS_HOME": str(profile)})) / "benchmarks" / benchmark
    shutil.copytree(definitions.get("benchmark", benchmark)["_here"], here)
    (here / "labels.json").write_text(json.dumps({"schema": 1, "labels": rules}))


class RecordedRuns(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        _label(self.folder / "profile", "gaia", [{"axes": ["Retrieval"]}])
        _label(self.folder / "profile", "tau3-bench", [{"dataset": "banking_knowledge", "axes": ["Retrieval", "Finance"]}])

    def command(self, *words):
        env = dict(os.environ, NULLIUS_HOME=str(self.folder / "profile"), PYTHONPATH=str(Path(__file__).resolve().parents[1]))
        env.pop("LEADERBOARD_UNCHECKED_LABELS", None)
        return subprocess.run([sys.executable, "-m", "nullius", "leaderboard", *map(str, words)], env=env, text=True, capture_output=True)

    def document(self, *words):
        result = self.command("--json", *words)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def rows(self, *words):
        return [r for r in self.document(*words)["rows"] if r["has_runs"]]

    def test_a_run_naming_its_agent_s_version_counts_for_that_agent_and_version(self):
        codex = definitions.get("agent", "codex")
        self.assertIn("@", codex["_ref"])
        _write_run(self.folder / "jobs", "run", "gaia", "gaia-validation", outcomes=("pass", "crash"))
        _write_run(self.folder / "jobs", "bank", "tau3-bench", "banking_knowledge")
        row, = self.rows(self.folder / "jobs")
        self.assertEqual((row["agent"], row["version"], row["version_label"], row["company"]),
                         ("codex", codex["_version"], definitions.version_label(codex), "OpenAI"))
        self.assertEqual({a: (row["shared"]["axes"][a]["n"], row["shared"]["axes"][a]["resolved"]) for a in ("Retrieval", "Finance")},
                         {"Retrieval": (3, 2 / 3), "Finance": (1, 1)})

    def test_runs_on_two_backends_are_two_rows_that_share_what_both_ran(self):
        _write_run(self.folder / "jobs", "a", "gaia", "gaia-validation", "goose", "local", ("pass", "pass"))
        _write_run(self.folder / "jobs", "b", "gaia", "gaia-validation", "goose", "docker", ("crash",))
        rows = self.rows(self.folder / "jobs")
        self.assertEqual({r["identity"]["backend"]: (r["shared"]["axes"]["Retrieval"]["n"], r["shared"]["axes"]["Retrieval"]["resolved"],
                                                     r["every"]["axes"]["Retrieval"]["n"]) for r in rows},
                         {"local": (1, 1, 2), "docker": (1, 0, 1)})
        # the command's cohort is applied before scoring: alone, a row shares every task it ran
        local = next(r for r in rows if r["identity"]["backend"] == "local")
        alone = self.document(self.folder / "jobs", "--row", local["key"])
        self.assertEqual((alone["n"]["Retrieval"], alone["cohort"]), (2, [local["key"]]))
        refused = self.command(self.folder / "jobs", "--row", "nobody")
        self.assertEqual((refused.returncode, refused.stderr.strip()), (2, "unknown row nobody"))

    def test_runs_of_one_name_under_two_roots_stay_apart(self):
        _write_run(self.folder / "one", "same", "gaia", "gaia-validation", cost=1)
        _write_run(self.folder / "two", "same", "tau3-bench", "banking_knowledge", cost=3)
        row, = self.rows(self.folder / "one", self.folder / "two")
        self.assertEqual(len(row["runs"]), 2)
        self.assertEqual(sorted(os.path.basename(r) for r in row["runs"]), ["same", "same"])
        self.assertEqual(row["shared"]["metrics"]["capabilities"]["cost"], {"value": 2, "count": 2})

    def test_saved_scoring_weights_are_said_once_and_the_file_is_left_as_it_was(self):
        _write_run(self.folder / "jobs", "run", "gaia", "gaia-validation")
        self.assertEqual(self.document(self.folder / "jobs")["notice"], "")
        saved = Path(paths.config_dir({"NULLIUS_HOME": str(self.folder / "profile")})) / "scoring.json"
        saved.parent.mkdir(parents=True, exist_ok=True)
        saved.write_text('{"version": 1, "axes": {"Retrieval": {"entries": []}}}')
        before = (saved.read_bytes(), saved.stat().st_mtime_ns)
        self.assertEqual(self.document(self.folder / "jobs")["notice"], service.NOTICE)
        text = self.command(self.folder / "jobs").stdout
        self.assertEqual((text.count(service.NOTICE), text.splitlines()[0]), (1, service.NOTICE))
        # the weights change no number, and nothing converts or removes the file
        self.assertEqual(self.rows(self.folder / "jobs")[0]["shared"]["axes"]["Retrieval"]["resolved"], 1)
        self.assertEqual((saved.read_bytes(), saved.stat().st_mtime_ns, sorted(p.name for p in saved.parent.iterdir())), (*before, ["scoring.json"]))

    def test_unchecked_labels_follow_the_setting_until_the_command_says(self):
        _write_run(self.folder / "jobs", "run", "gaia", "gaia-validation")
        self.assertEqual(self.document(self.folder / "jobs")["unchecked"], "omit")
        self.assertEqual(self.document(self.folder / "jobs", "--unchecked-labels", "include")["unchecked"], "include")
        with patch.dict(os.environ, LEADERBOARD_UNCHECKED_LABELS="include"):
            self.assertEqual(service.unchecked_default(), "include")
        with patch.dict(os.environ, LEADERBOARD_UNCHECKED_LABELS="sometimes"):
            self.assertEqual(service.unchecked_default(), "omit")

    def test_agents_never_run_are_rows_only_when_the_command_says(self):
        _write_run(self.folder / "jobs", "run", "gaia", "gaia-validation")
        hidden, shown = self.document(self.folder / "jobs"), self.document(self.folder / "jobs", "--never-run", "show")
        self.assertEqual((hidden["never_run"], [r["has_runs"] for r in hidden["rows"]]), ("hide", [True]))
        self.assertEqual((shown["never_run"], any(not r["has_runs"] for r in shown["rows"])), ("show", True))
        self.assertEqual(self.command(self.folder / "jobs", "--never-run", "all").returncode, 2)

    def test_a_merged_run_still_replaces_its_own_shards_when_names_repeat(self):
        from dataclasses import replace
        here, there = (replace(job([trial("a")], job_id=n), dir=f"/{root}/{n}", merged_from=m)
                       for root, n, m in (("one", "shard", []), ("two", "shard", [])))
        whole = replace(job([trial("a")], job_id="whole"), dir="/one/whole", merged_from=["shard"])
        got = service.qualified([here, there, whole])
        self.assertEqual([j.job_id for j in got], ["/one/shard", "/two/shard", "whole"])
        self.assertEqual(got[2].merged_from, ["/one/shard"])


class DeferredMetrics(unittest.TestCase):
    def test_one_completion_reads_a_trajectory_once_whatever_views_and_families_hold_it(self):
        from nullius.leaderboard import metrics
        cache, names = metrics.Cache(), [(view, family) for view in ("shared", "every") for family in ("capabilities", "domains")]
        row = {"key": "row", "shared": {"metrics": {"capabilities": {}, "domains": {}}}, "every": {"metrics": {"capabilities": {}, "domains": {}}}}
        sources = {"row": {view: {family: ("/a.json", "/b.json")[:1 + (family == "domains")] for family in ("capabilities", "domains")} for view in ("shared", "every")}}
        with patch.object(cache, "read", return_value={"steps": 4, "calls": 2}) as read:
            cache.complete({"rows": [row]}, sources)
        self.assertEqual(sorted(call.args[0] for call in read.call_args_list), ["/a.json", "/b.json"])
        self.assertEqual([row[view]["metrics"][family]["steps"]["count"] for view, family in names], [1, 2, 1, 2])

    def test_content_cache_reparses_only_changed_files_and_isolates_failures(self):
        from nullius.leaderboard import metrics
        from nullius.traces import trajectory
        with tempfile.TemporaryDirectory() as folder:
            first = Path(folder) / "first.json"
            second = Path(folder) / "second.json"
            doc = {"steps": [{"step_id": i, "source": "agent", "message": "hello",
                               "tool_calls": [{"tool_call_id": str(i), "function_name": "test", "arguments": {}}] if i < 2 else []}
                              for i in range(3)]}
            first.write_text(json.dumps(doc))
            second.write_text("{")
            cache = metrics.Cache()
            for shape in ("[]", json.dumps({"steps": [{"step_id": 1, "source": "agent", "timestamp": 1764100000}]})):
                odd = Path(folder) / "odd.json"                        # valid JSON, not a trajectory
                odd.write_text(shape)
                self.assertEqual(cache.read(str(odd)), {"steps": None, "calls": None})
            with patch.object(trajectory, "load", wraps=trajectory.load) as load:
                self.assertEqual(cache.read(str(first)), {"steps": 3, "calls": 2})
                self.assertEqual(cache.read(str(first)), {"steps": 3, "calls": 2})
                self.assertEqual(load.call_count, 1)
                self.assertEqual(cache.read(str(second)), {"steps": None, "calls": None})
                first.write_text(json.dumps({"steps": doc["steps"][:2]}))
                self.assertEqual(cache.read(str(first)), {"steps": 2, "calls": 2})
                self.assertEqual(load.call_count, 3)
                self.assertEqual(cache.read(str(second)), {"steps": None, "calls": None})
                self.assertEqual(load.call_count, 3)


if __name__ == "__main__":
    unittest.main()
