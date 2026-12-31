"""The user's price list: nothing shipped, a public list fetched on request,
the user's own rows over it, a model priced by exactly its name."""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from nullius import prices
from nullius.standard.runner import run

# LiteLLM's shape: costs per token, a sample entry and an image model without an input price.
LISTING = {
    "sample_spec": {"input_cost_per_token": "a number", "max_output_tokens": "a number"},
    "model-a": {"input_cost_per_token": 2.5e-06, "output_cost_per_token": 1e-05, "cache_read_input_token_cost": 1.25e-06,
                "max_output_tokens": 16384, "litellm_provider": "one", "output_cost_per_token_above_100k_tokens": 2e-05},
    "model-b": {"input_cost_per_token": 3e-06, "output_cost_per_token": 1.5e-05, "cache_read_input_token_cost": 3e-07,
                "cache_creation_input_token_cost": 3.75e-06, "cache_creation_input_token_cost_above_1hr": 6e-06, "max_output_tokens": 128000,
                "input_cost_per_token_above_200k_tokens": 6e-06, "output_cost_per_token_above_200k_tokens": 2.25e-05,
                "cache_read_input_token_cost_above_200k_tokens": 6e-07, "cache_creation_input_token_cost_above_200k_tokens": 7.5e-06,
                "cache_creation_input_token_cost_above_1hr_above_200k_tokens": 1.2e-05, "input_cost_per_token_above_200k_tokens_priority": 1e-05},
    "embedder": {"input_cost_per_token": 2e-08, "output_cost_per_token": 0.0, "input_cost_per_token_above_0k_tokens": 4e-08},
    "picture-model": {"output_cost_per_image": 0.04},
}


class Profile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="nullius-prices-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        env = mock.patch.dict(os.environ, {"NULLIUS_HOME": self.tmp})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("NULLIUS_PRICES", None)

    def read(self):
        with open(prices.path()) as f:
            return f.read()

    def fetch(self, listing=LISTING):
        return lambda source: json.dumps(listing).encode()


class Nothing(Profile):
    def test_an_unreadable_file_is_no_prices_rather_than_a_run_that_cannot_start(self):
        os.makedirs(os.path.dirname(prices.path()))
        with open(prices.path(), "w") as f:
            f.write("{not json")
        self.assertEqual(prices.table(), {})

    def test_reading_the_list_never_fetches(self):
        prices.update(fetch=self.fetch())
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("the network was asked")):
            self.assertEqual(len(prices.table()), 3)
            prices.state()
            prices.given(["model-a"], prices.table())


class Update(Profile):
    def test_the_list_is_kept_per_million_tokens_with_its_source_and_day(self):
        got = prices.update(fetch=self.fetch(), today="2026-11-10")
        self.assertEqual(got, {"n": 3, "from": prices.SOURCE, "on": "2026-11-10"})
        self.assertEqual(prices.table(), {
            "model-a": {"input": 2.5, "output": 10.0, "cached": 1.25, "max_output": 16384, "above": [{"tokens": 100000, "output": 20.0}]},
            "model-b": {"input": 3.0, "output": 15.0, "cached": 0.3, "cache_write": 3.75, "cache_write_1h": 6.0, "max_output": 128000,
                        "above": [{"tokens": 200000, "input": 6.0, "output": 22.5, "cached": 0.6, "cache_write": 7.5, "cache_write_1h": 12.0}]},
            "embedder": {"input": 0.02, "output": 0.0}})
        self.assertEqual(prices.path(), os.path.join(self.tmp, "config", "prices.json"))

    def test_a_list_that_is_not_one_changes_nothing(self):
        prices.update(fetch=self.fetch(), today="2026-11-10")
        before = self.read()
        for bad in (b"<html>", b"[]", json.dumps({"x": {"mode": "chat"}}).encode()):
            with self.assertRaises(ValueError):
                prices.update(fetch=lambda source, bad=bad: bad)
        with self.assertRaises(ValueError):
            prices.update(fetch=mock.Mock(side_effect=OSError("no route")))
        self.assertEqual(self.read(), before)

    def test_a_file_is_a_source_and_only_https_is_fetched(self):
        listing = os.path.join(self.tmp, "listing.json")
        with open(listing, "w") as f:
            json.dump(LISTING, f)
        self.assertEqual(prices.update(listing)["n"], 3)
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("fetched")):
            for source in ("http://example.invalid/prices.json", "ftp://example.invalid/prices.json"):
                with self.assertRaises(ValueError) as e:
                    prices.update(source)
                self.assertEqual(str(e.exception).count(source), 1)          # the address once, not twice
        with self.assertRaises(ValueError) as e:
            prices.update(os.path.join(self.tmp, "none.json"))
        self.assertEqual(str(e.exception).count("none.json"), 1)

    def test_the_fetch_says_nothing_of_the_user(self):
        seen = []

        class Reply(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def urlopen(req, timeout=None):
            seen.append(req)
            return Reply(json.dumps(LISTING).encode())
        with mock.patch("urllib.request.urlopen", urlopen):
            prices.update()
        self.assertEqual(seen[0].full_url, prices.SOURCE)
        self.assertEqual(dict(seen[0].header_items()), {"User-agent": "nullius"})
        self.assertIsNone(seen[0].data)


class Own(Profile):
    def test_the_users_own_price_wins_and_survives_an_update(self):
        prices.update(fetch=self.fetch())
        prices.set_own("model-a", prices.row(1, 2))
        prices.set_own("my-gateway/model", prices.row("0.5", "1.5", cached="0.05", max_output="4096"))
        prices.set_own("long", prices.row(0.1, 0.5, above=["100000=0.5,2.5"]))
        prices.update(fetch=self.fetch())
        t = prices.table()
        self.assertEqual(t["model-a"], {"input": 1.0, "output": 2.0})
        self.assertEqual(t["my-gateway/model"], {"input": 0.5, "output": 1.5, "cached": 0.05, "max_output": 4096})
        self.assertEqual(t["long"], {"input": 0.1, "output": 0.5, "above": [{"tokens": 100000, "input": 0.5, "output": 2.5}]})
        self.assertTrue(prices.remove_own("model-a"))
        self.assertFalse(prices.remove_own("model-a"))
        self.assertEqual(prices.table()["model-a"]["input"], 2.5)             # the list's again

    def test_a_row_is_checked(self):
        for bad in ((-1, 2), ("x", 2), (1, None), (float("inf"), 1), (float("nan"), 1)):
            with self.assertRaises((ValueError, TypeError), msg=bad):
                prices.set_own("m", prices.row(*bad))
        with self.assertRaises(ValueError):
            prices.row(1, 2, max_output=0)
        with self.assertRaises(ValueError):
            prices.set_own(" ", prices.row(1, 2))

    def test_a_runs_price_is_model_input_output_and_optionally_cached(self):
        self.assertEqual(prices.parse("m=1,2"), ("m", {"input": 1.0, "output": 2.0}))
        self.assertEqual(prices.parse("org/m:free = 0.5, 1.5, 0.05"), ("org/m:free", {"input": 0.5, "output": 1.5, "cached": 0.05}))
        self.assertEqual(prices.parse("m=1,2,0.1,1.25,2"),
                         ("m", {"input": 1.0, "output": 2.0, "cached": 0.1, "cache_write": 1.25, "cache_write_1h": 2.0}))
        self.assertEqual(prices.parse("m=1,2,,1.25")[1], {"input": 1.0, "output": 2.0, "cache_write": 1.25})
        self.assertEqual(prices.parse("m=0.1,0.5,0.01,0.125,0.2/100000=0.5,2.5,0.05,0.625,1")[1],
                         {"input": 0.1, "output": 0.5, "cached": 0.01, "cache_write": 0.125, "cache_write_1h": 0.2,
                          "above": [{"tokens": 100000, "input": 0.5, "output": 2.5, "cached": 0.05, "cache_write": 0.625, "cache_write_1h": 1.0}]})
        self.assertEqual(prices.parse("org/m=1,2/300=4,8/100=2,4")[1]["above"],
                         [{"tokens": 100, "input": 2.0, "output": 4.0}, {"tokens": 300, "input": 4.0, "output": 8.0}])
        spoken = {"input": 0.75, "output": 4.5, "audio_input": 3.0, "image_input": 1.0, "audio_output": 12.0}
        self.assertEqual(prices.parse("m=0.75,4.5,,,,3,1,12")[1], spoken)
        self.assertEqual(prices.parse("m=" + prices.text(spoken))[1], spoken)
        for bad in ("m", "m=1", "=1,2", "m=1,2,3,4,5,6,7,8,9", "m=1,x", "m=1,", "m=-1,2", "m=1,2,,1,-2",
                    "m=1,2/", "m=1,2/100", "m=1,2/100=1", "m=1,2/0=1,2", "m=1,2/x=1,2", "m=1,2/100=-1,2", "m=1,2/100=1,2/100=3,4"):
            with self.assertRaises(ValueError, msg=bad):
                prices.parse(bad)

    def test_over_a_rows_size_a_call_is_priced_at_its_rates_and_a_rate_it_leaves_out_is_the_one_below(self):
        r = prices.row(1, 2, cached=0.1, above=["300=9,18,,20", "100=5,10"])
        self.assertIs(prices.rates(r, 100), r)                                 # at the size, not over it: the row's own
        rated = lambda n, row=r: {k: prices.rates(row, n).get(k) for k in prices.RATES[:5]}
        self.assertEqual(rated(101), {"input": 5.0, "output": 10.0, "cached": 0.1, "cache_write": None, "cache_write_1h": None})
        self.assertEqual(rated(301), {"input": 9.0, "output": 18.0, "cached": 0.1, "cache_write": 20.0, "cache_write_1h": None})
        between = prices.row(1, 2, cached=0.1, above=["100=5,10,0.5", "300=9,18"])
        self.assertEqual(prices.rates(between, 301)["cached"], 0.5)           # left out past 300: the rate past 100, not the row's
        again = prices.parse("m=" + prices.text(r))[1]                         # a row as --price takes it reads back the same
        self.assertEqual([rated(n, again) for n in (100, 101, 301)], [rated(n) for n in (100, 101, 301)])
        self.assertEqual(prices.text({"input": 1.0, "output": 2.0, "cache_write": 1.25}), "1.0,2.0,,1.25")    # without a size, as before

    def test_another_file_is_named_by_the_environment(self):
        other = os.path.join(self.tmp, "sent", "prices.json")
        with mock.patch.dict(os.environ, {"NULLIUS_PRICES": other}):
            prices.set_own("m", prices.row(1, 2))
            self.assertEqual(prices.table(), {"m": {"input": 1.0, "output": 2.0}})
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, "sent", "prices-own.json")))     # the user's rows, beside the list it names
        self.assertEqual(prices.table(), {})


class Apart(Profile):
    """The user's rows in a file of their own, the fetched list in another."""

    def test_nullius_paths_names_the_users_rows_file(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            prices.paths.main(["--json"])
        listed = json.loads(out.getvalue())
        self.assertEqual((listed["prices"], listed["own prices"]), (prices.path(), prices.own_path()))

    def touched(self, change):
        """The files ``change`` opens and writes."""
        opened, wrote = [], []
        real_open, real_write = open, prices.ondisk.write_whole
        def watch_open(file, *a, **k):
            opened.append(os.path.abspath(file)); return real_open(file, *a, **k)
        def watch_write(file, data, mode=None):
            wrote.append(os.path.abspath(file)); return real_write(file, data, mode)
        with mock.patch("builtins.open", watch_open), mock.patch.object(prices.ondisk, "write_whole", watch_write):
            change()
        return opened, wrote

    def test_a_refetch_neither_opens_nor_writes_the_users_rows(self):
        prices.set_own("mine", prices.row(1, 2))
        with open(prices.own_path(), "rb") as f:
            kept = f.read()
        opened, wrote = self.touched(lambda: prices.update(fetch=self.fetch()))
        self.assertEqual(wrote, [prices.path()])
        self.assertNotIn(prices.own_path(), opened)
        with open(prices.path(), "w") as f:                                       # the list unreadable: a refetch replaces it
            f.write("{not json")
        opened, wrote = self.touched(lambda: prices.update(fetch=self.fetch()))
        self.assertNotIn(prices.own_path(), opened + wrote)
        with open(prices.own_path(), "rb") as f:
            self.assertEqual(f.read(), kept)
        self.assertEqual(prices.table()["mine"], {"input": 1.0, "output": 2.0})

    def test_setting_or_removing_a_row_does_not_write_the_list(self):
        prices.update(fetch=self.fetch())
        listed = self.read()
        for change in (lambda: prices.set_own("mine", prices.row(1, 2)), lambda: prices.remove_own("mine")):
            self.assertEqual(self.touched(change)[1], [prices.own_path()])
        self.assertEqual(self.read(), listed)
        self.assertNotIn("own", json.loads(self.read()))

    def test_a_users_row_wins_over_the_list_for_the_same_model(self):
        prices.update(fetch=self.fetch())
        prices.set_own("model-a", prices.row(1, 2))
        self.assertEqual(prices.table()["model-a"], {"input": 1.0, "output": 2.0})
        self.assertEqual(prices.table()["model-b"]["input"], 3.0)

    def test_a_list_of_before_is_read_for_both_and_its_rows_move_at_their_first_change(self):
        os.makedirs(os.path.dirname(prices.path()))
        with open(prices.path(), "w") as f:
            json.dump({"from": "here", "on": "2026-11-01", "models": {"model-a": {"input": 2.5, "output": 10.0}, "model-b": {"input": 3, "output": 15}},
                       "own": {"model-a": {"input": 1.0, "output": 2.0}, "old": {"input": 0.5, "output": 1.0}}}, f)
        self.assertEqual(prices.table(), {"model-a": {"input": 1.0, "output": 2.0}, "model-b": {"input": 3, "output": 15},
                                          "old": {"input": 0.5, "output": 1.0}})
        self.assertEqual(prices.state()["own"], {"model-a": {"input": 1.0, "output": 2.0}, "old": {"input": 0.5, "output": 1.0}})
        prices.update(fetch=self.fetch())                                          # a refetch keeps them where they are
        self.assertFalse(os.path.exists(prices.own_path()))
        self.assertEqual(prices.table()["old"], {"input": 0.5, "output": 1.0})
        prices.set_own("new", prices.row(4, 5))                                    # the first change moves them
        with open(prices.own_path()) as f:
            self.assertEqual(sorted(json.load(f)["own"]), ["model-a", "new", "old"])
        prices.remove_own("old")
        self.assertNotIn("old", prices.table())                                    # the list's file no longer speaks for them

    def test_a_row_that_cannot_price_is_kept_and_said(self):
        os.makedirs(os.path.dirname(prices.own_path()))
        sized = lambda above, **more: {"input": 1, "output": 2, **more, "above": above}
        priced = {"output": sized([{"tokens": 100, "output": 10}]), "cache": sized([{"tokens": 100, "cached": 0.5}], cached=0.1)}
        unread = {"sized": [{"tokens": "100", "input": 5}], "bare": [{"tokens": 100}], "word": [{"tokens": 100, "output": "bad"}],
                  "twice": [{"tokens": 100, "input": 5}, {"tokens": 100, "input": 9}], "zero": [{"tokens": 0, "output": 10}],
                  "negative": [{"tokens": -1, "output": 10}], "boolean": [{"tokens": True, "output": 10}],
                  "null": None, "object": {"tokens": 100, "output": 10}}
        with open(prices.own_path(), "w") as f:
            json.dump({"own": {"typo": {"input": "1", "output": 2}, "fine": {"input": 1, "output": 2}, **priced,
                               **{n: sized(above) for n, above in unread.items()}}}, f)
        self.assertEqual(prices.table(), {"fine": {"input": 1, "output": 2}, **priced})
        self.assertEqual(prices.state()["problems"], sorted([f"{n} prices nothing: its rates past a prompt size do not read" for n in unread]
                                                            + ["typo prices nothing: set its input and output prices again"]))
        alone = prices.table()["output"]                                               # a size may leave out the input rate too
        self.assertEqual({k: prices.rates(alone, 101)[k] for k in ("input", "output")}, {"input": 1, "output": 10})
        self.assertEqual([prices.rates(prices.table()["cache"], n)["cached"] for n in (100, 101)], [0.1, 0.5])     # or give a cache rate alone
        self.assertEqual(prices.parse("m=" + prices.text(alone))[1]["above"], [{"tokens": 100, "input": 1.0, "output": 10.0}])
        for n in unread:                                                                 # each kept as written
            self.assertTrue(prices.remove_own(n))
        prices.set_own("more", prices.row(3, 4))
        with open(prices.own_path()) as f:
            self.assertEqual(json.load(f)["own"]["typo"], {"input": "1", "output": 2})     # still there
        self.assertTrue(prices.remove_own("typo"))
        self.assertEqual(prices.state()["problems"], [])
        with open(prices.own_path(), "w") as f:                                        # a file that does not read: never written over
            f.write("{not json")
        self.assertEqual(prices.state()["problems"], [f"{prices.own_path()} does not read as your prices: fix it or remove it"])
        with self.assertRaises(ValueError):
            prices.set_own("m", prices.row(1, 2))
        self.assertEqual(self.read_own(), "{not json")

    def read_own(self):
        with open(prices.own_path()) as f:
            return f.read()


class Exactly(Profile):
    def test_only_the_models_named_are_given_and_only_by_their_exact_name(self):
        t = {"model-a": {"input": 1.0, "output": 2.0}, "model-a-mini": {"input": 0.1, "output": 0.2}}
        self.assertEqual(prices.given(["model-a", None, "", "model-a", "model-a-2026"], t), {"model-a": t["model-a"]})
        self.assertEqual(prices.given(["model-a"], None), {})

    def test_a_run_is_priced_for_every_model_its_relays_send(self):
        r = run.Run.__new__(run.Run)
        r.model, r.judge_model, r.simulator_model, r.embed_model = "m", "judge", None, "embedder"
        r.other = {"model": {"side_models": ["side", "asked=sent", "m"]}}
        self.assertEqual(r.models_called(), ["m", "judge", "embedder", "side", "sent"])


class Cli(Profile):
    def say(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = prices.main(list(argv))
        return code, out.getvalue()

    def test_set_list_and_remove(self):
        self.assertEqual(self.say("set", "m", "1", "2", "--cached", "0.1")[0], 0)
        code, out = self.say("list", "m", "unknown")
        self.assertEqual(code, 0)
        self.assertIn("list: none yet - nullius prices update", out)
        self.assertIn("own  m: input 1, output 2, cached 0.1", out)
        self.assertIn("unknown: no price", out)
        got = json.loads(self.say("list", "m", "--json")[1])
        self.assertEqual((got["n"], got["models"]), (0, {"m": {"input": 1.0, "output": 2.0, "cached": 0.1}}))
        self.assertEqual(self.say("remove", "m")[0], 0)
        self.assertEqual(prices.table(), {})
        prices.set_own("old", prices.row(1, 2))
        self.say("set", "m", "1", "2", "--cache-write", "1.25", "--cache-write-1h", "2")
        self.assertEqual(prices.table()["m"], {"input": 1.0, "output": 2.0, "cache_write": 1.25, "cache_write_1h": 2.0})
        self.assertEqual(prices.table()["old"], {"input": 1.0, "output": 2.0})
        self.assertIn("cache write 1h 2", self.say("list", "m")[1])
        self.assertEqual(self.say("set", "h", "0.1", "0.5", "--above", "100000=0.5,2.5")[0], 0)
        self.assertEqual(prices.table()["h"]["above"], [{"tokens": 100000, "input": 0.5, "output": 2.5}])
        self.assertIn("own  h: input 0.1, output 0.5; over 100000 tokens, input 0.5, output 2.5", self.say("list")[1])
        with open(prices.own_path()) as f:
            doc = json.load(f)
        doc["own"]["typo"] = {"input": 1}
        with open(prices.own_path(), "w") as f:
            json.dump(doc, f)
        self.assertIn("bad  typo prices nothing: set its input and output prices again", self.say("list")[1])

    def test_a_bad_price_is_refused_with_its_reason(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as e:
            prices.main(["set", "m", "free", "2"])
        self.assertEqual(e.exception.code, 1)
        self.assertIn("input: a price in USD per million tokens", err.getvalue())


if __name__ == "__main__":
    unittest.main()
