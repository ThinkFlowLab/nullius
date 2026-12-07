"""A run's forecast (``nullius.forecast``): which history prices a task, how a subset adds up, and what
Review and the command count of a recipe."""
import json
import os
import shutil
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from nullius import forecast
from nullius.runs import parse
from nullius.standard.contract import definitions
from nullius.standard.pages import recipe
from nullius.standard.runner import run, units as listing

from tests.test_parse import AGENT, standard_job

ROW = {"input": 1.0, "cached": 0.5, "output": 10.0}            # USD per million tokens


def trial(unit, model="m-1", cost=None, tokens=(1_000_000, 0, 100_000), seconds=60.0, dataset="all"):
    i, c, o = tokens
    return (dataset, SimpleNamespace(unit=unit, model_name=model, cost_usd=cost, n_input_tokens=i, n_cache_tokens=c,
                                     n_output_tokens=o, dur_total=seconds))


class History(unittest.TestCase):
    def test_this_agents_trials_alone_are_its_history(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        standard_job(tmp, "mine", [1.0, 0.0], cost=0.01)
        standard_job(tmp, "other", [1.0], cost=0.01, other=dict(AGENT, key="other", _ref="other@1"))
        jobs = parse.load_all([tmp])
        self.assertEqual(sorted(t.unit for _, t in forecast.past(jobs, "fakebench", "fake")), ["t-0", "t-1"])
        self.assertEqual(forecast.past(jobs, "fakebench", "nobody"), [])
        self.assertIsNone(forecast.forecast([], model="m-1", row=ROW, dataset="all", count=10, whole=True))

    def test_the_same_models_recorded_cost_comes_before_another_models_tokens(self):
        f = forecast.forecast([trial("a", cost=3.0), trial("a", model="m-2")], model="m-1", row=ROW, dataset="all", units=["a"])
        self.assertEqual((f["usd"], f["other"]), (3.0, False))

    def test_another_models_tokens_are_priced_at_the_chosen_models_rates(self):
        f = forecast.forecast([trial("a", model="m-2", cost=99.0, tokens=(1_000_000, 400_000, 100_000))],
                              model="m-1", row=ROW, dataset="all", units=["a"])
        self.assertAlmostEqual(f["usd"], 0.6 + 0.2 + 1.0)          # fresh input, cached, output: never its 99
        self.assertTrue(f["other"])

    def test_the_same_models_tokens_priced_for_want_of_a_cost_are_not_another_models(self):
        f = forecast.forecast([trial("a")], model="m-1", row=ROW, dataset="all", units=["a"])
        self.assertEqual((f["usd"], f["other"]), (2.0, False))
        self.assertEqual(forecast.said(f)[1], "1 from their own history")

    def test_no_price_and_no_recorded_cost_forecasts_time_alone(self):
        f = forecast.forecast([trial("a", model="m-2")], model="local", row=None, dataset="all", units=["a"])
        self.assertEqual((f["usd"], f["seconds"]), (None, 60.0))
        self.assertEqual(forecast.said(f), ("about 1 min for 1 task", "1 from their own history · other models' runs"))

    def test_a_trial_with_no_cost_leaves_the_others_to_price_its_task(self):
        f = forecast.forecast([trial("a", cost=1.0), trial("b", cost=None)], model="m-1", row=None, dataset="all", units=["a", "b"])
        self.assertEqual(f["usd"], 2.0)                             # b at the mean of those that have one

    def test_another_datasets_trial_of_the_same_id_is_not_the_tasks_own(self):
        f = forecast.forecast([trial("a", cost=1.0, dataset="oracle"), trial("b", cost=9.0, dataset="m")],
                              model="m-1", row=ROW, dataset="m", units=["a"])
        self.assertEqual((f["own"], f["guessed"], f["usd"]), (0, 1, 9.0))   # at m's mean, not oracle's 1.0

    def test_a_recorded_value_that_is_no_amount_is_left_out(self):
        f = forecast.forecast([trial("a", cost=float("nan"), seconds=-5), trial("a", cost=-3.0, tokens=(10 ** 400, 0, 1)),
                               trial("b", cost=2.0)], model="m-1", row=ROW, dataset="all", units=["a"])
        self.assertEqual((f["usd"], f["seconds"]), (2.0, 60.0))


class Words(unittest.TestCase):
    def test_amounts_and_times_under_their_unit_say_so(self):
        f = {"tasks": 1, "own": 1, "guessed": 0, "attempts": 1, "usd": 0.00001, "seconds": 3.0, "other": False}
        self.assertEqual(forecast.said(f)[0], "about under $0.01 and under 1 min for 1 task")
        self.assertEqual(forecast.said(f, agent_only=True)[1], "1 from their own history · the agent's calls only")


class Subset(unittest.TestCase):
    TRIALS = [trial("a", cost=1.0, seconds=600), trial("a", cost=3.0, seconds=600), trial("b", cost=4.0, seconds=1200)]

    def test_each_task_from_its_own_history_the_rest_at_the_agents_mean(self):
        f = forecast.forecast(self.TRIALS, model="m-1", row=ROW, dataset="all", units=["a", "b", "c", "d"], attempts=2, concurrency=2)
        # a 2.0, b 4.0, c and d at the mean of a and b, 3.0: 12 a pass, two passes
        self.assertEqual((f["tasks"], f["own"], f["guessed"], f["usd"]), (4, 2, 2, 24.0))
        # 600 + 1200 + 900 + 900 seconds, twice, two at a time
        self.assertEqual(f["seconds"], 3600.0)
        self.assertEqual(forecast.said(f), ("about $24.00 and 1 h for 4 tasks × 2 attempts",
                                            "2 from their own history, 2 at this agent's average"))

    def test_time_is_never_under_the_longest_task(self):
        f = forecast.forecast(self.TRIALS, model="m-1", row=ROW, dataset="all", units=["a", "b"], concurrency=32, machines=4)
        self.assertEqual(f["seconds"], 1200.0)

    def test_a_whole_dataset_counts_its_tasks_with_history_as_their_own(self):
        f = forecast.forecast(self.TRIALS, model="m-1", row=ROW, dataset="all", count=10, whole=True)
        self.assertEqual((f["own"], f["guessed"], f["usd"]), (2, 8, 2.0 + 4.0 + 8 * 3.0))

    def test_jobs_one_after_the_other_add_and_one_without_history_hides_the_run(self):
        one = forecast.forecast(self.TRIALS, model="m-1", row=ROW, dataset="all", units=["a"])
        both = forecast.add([one, one])
        self.assertEqual((both["tasks"], both["usd"], both["seconds"]), (2, 4.0, 1200.0))
        self.assertIsNone(forecast.add([one, None]))


class Review(unittest.TestCase):
    """What a recipe's Review row counts: the tasks run.py begins, at what the machines run at once."""
    RECIPE = {"harness": "standard", "name": "t", "benchmark": "gsm8k", "datasets": ["test"], "other": "codex",
              "model": "m-1", "provider": "openrouter", "concurrency": 4, "unsandboxed": True}

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        patcher = mock.patch("nullius.paths.cache_dir", return_value=self.tmp)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.bench = definitions.find(definitions.load("benchmark", every=True)[0], "gsm8k")
        self.history = [trial(str(i), cost=1.0, seconds=60, dataset="test") for i in range(5)]

    def row(self, env=None, **change):
        with mock.patch.dict(os.environ, env or {}):
            out = recipe.compile({**self.RECIPE, **change}, history=lambda b, a: self.history, prices=lambda: {},
                                 boat_slots=lambda: 3)
        self.assertEqual(out["errors"], [])
        return next((r for r in out["review"] if r[1] == "Forecast"), None)

    def test_the_first_tasks_are_priced_from_their_own_history_when_their_ids_are_known(self):
        self.assertEqual(self.row(limit=5)[3], "5 at this agent's average")          # no listing: which ones is not known
        ds = listing.dataset_of(self.bench, "test")
        path = listing.cache_path(self.bench, ds, listing.option_values(self.bench, "test", {}))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            json.dump({"described": False, "tasks": [{"id": str(i)} for i in range(1319)]}, f)
        self.assertEqual(self.row(limit=5)[2:], ["about $5.00 and 1 min for 5 problems", "5 from their own history"])

    def test_time_runs_at_what_the_machine_and_boat_allow(self):
        self.assertIn("and 5 min for", self.row(limit=5, concurrency=8, env={"HOST_CONSTRAINTS": '{"local": {"concurrency": 1}}'})[2])
        self.assertIn("and 2 min for", self.row(limit=5, concurrency="", backend="boat")[2])     # 5 tasks, 3 VMs at a time

    def test_an_original_setup_alone_is_forecast_on_the_whole_dataset(self):
        self.assertEqual(self.row(others=["original"])[2], "about $1,319.00 and 5 h 30 min for 1319 problems")


class Command(unittest.TestCase):
    def test_a_folder_beside_the_job_that_does_not_read_never_stops_the_run(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        bad = os.path.join(tmp, "bad")
        os.makedirs(os.path.join(bad, "t1"))
        for name, text in (("config.json", json.dumps({"agents": ["codex"], "standard": {"benchmark": "fakebench"}})),
                           ("result.json", ""), ("t1/result.json", "{}")):
            with open(os.path.join(bad, name), "w") as f:
                f.write(text)
        said = []
        me = SimpleNamespace(forecast=True, other=AGENT, job_dir=os.path.join(tmp, "new"), bench={"key": "fakebench",
                             "units": {"noun": "task", "nouns": "tasks"}}, model="m-1", prices={}, ds={"id": "all"}, repeat=1,
                             concurrency=1, judge_model=None, simulator_model=None, say=said.append)
        run.Run.say_forecast(me, ["t-0"])
        self.assertEqual(said, [])


if __name__ == "__main__":
    unittest.main()
