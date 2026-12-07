"""A run's forecast (``nullius.forecast``): which history prices a task, and how a subset adds up."""
import shutil
import tempfile
import unittest
from types import SimpleNamespace

from nullius import forecast
from nullius.runs import parse

from tests.test_parse import AGENT, standard_job

ROW = {"input": 1.0, "cached": 0.5, "output": 10.0}            # USD per million tokens


def trial(unit, model="m-1", cost=None, tokens=(1_000_000, 0, 100_000), seconds=60.0):
    i, c, o = tokens
    return ("all", SimpleNamespace(unit=unit, model_name=model, cost_usd=cost, n_input_tokens=i, n_cache_tokens=c,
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
        self.assertEqual((f["usd"], f["repriced"]), (3.0, False))

    def test_another_models_tokens_are_priced_at_the_chosen_models_rates(self):
        f = forecast.forecast([trial("a", model="m-2", cost=99.0, tokens=(1_000_000, 400_000, 100_000))],
                              model="m-1", row=ROW, dataset="all", units=["a"])
        self.assertAlmostEqual(f["usd"], 0.6 + 0.2 + 1.0)          # fresh input, cached, output: never its 99
        self.assertTrue(f["repriced"])

    def test_no_price_and_no_recorded_cost_forecasts_time_alone(self):
        f = forecast.forecast([trial("a", model="m-2")], model="local", row=None, dataset="all", units=["a"])
        self.assertEqual((f["usd"], f["seconds"]), (None, 60.0))
        self.assertEqual(forecast.said(f)[0], "about 1 min for 1 task")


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


if __name__ == "__main__":
    unittest.main()
