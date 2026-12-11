"""A benchmark's list cut from another of its lists (``subset_of`` on a dataset of its definition): the field is
optional and names another list, one cut from none, that holds at least as many units; OSWorld1 declares its three
cuts of All tasks at each of its versions, and GAIA its three levels of All levels; a run still names the list it
runs, so a recipe of a cut compiles as before. No key, no network."""
from __future__ import annotations

import copy
import unittest

from nullius.standard.contract import definitions
from nullius.standard.pages import recipe
from nullius.standard.proofs import prove


def clean(d: dict) -> dict:
    return copy.deepcopy({k: v for k, v in d.items() if not k.startswith("_")})


class TheField(unittest.TestCase):
    def setUp(self):
        self.osw = clean(definitions.get("benchmark", "osworld1"))

    def said(self, d):
        return [p for p in definitions.problems(d, "benchmark") if "subset_of" in p]

    def test_it_is_optional_and_the_declared_lists_pass(self):
        self.assertEqual(self.said(self.osw), [])
        plain = copy.deepcopy(self.osw)
        for x in plain["datasets"]:
            x.pop("subset_of", None)
        self.assertEqual(self.said(plain), [])

    def test_it_names_another_list_cut_from_none_holding_as_many_units(self):
        ids = [x["id"] for x in self.osw["datasets"]]
        nogdrive, whole, small = ids.index("test_nogdrive"), ids.index("test_all"), ids.index("test_small")
        for change, said in (((nogdrive, "subset_of", "nowhere"), f"datasets[{nogdrive}].subset_of: the id of another of its datasets"),
                             ((whole, "subset_of", "test_all"), f"datasets[{whole}].subset_of: the id of another of its datasets"),
                             ((small, "subset_of", "test_nogdrive"), f"datasets[{small}].subset_of: test_nogdrive is cut from another list"),
                             ((nogdrive, "subset_of", 3), f"datasets[{nogdrive}].subset_of: the id of another of its datasets"),
                             ((whole, "units", 10), f"datasets[{nogdrive}].subset_of: it holds more units than test_all")):
            with self.subTest(change=change):
                d = copy.deepcopy(self.osw)
                i, k, v = change
                d["datasets"][i][k] = v
                self.assertTrue(any(p.startswith(said) for p in self.said(d)), self.said(d))


class Declared(unittest.TestCase):
    def test_osworld1_declares_its_three_cuts_of_all_tasks_at_each_version(self):
        for v in ("desktop-env-v1.0.3", "044bc33"):
            with self.subTest(version=v):
                b = definitions.get("benchmark", f"osworld1@{v}")
                self.assertEqual({x["id"]: x.get("subset_of") for x in b["datasets"]},
                                 {"test_all": None, "test_nogdrive": "test_all", "test_small": "test_all", "test_infeasible": "test_all"})
                whole = next(x for x in b["datasets"] if x["id"] == "test_all")
                self.assertTrue(all(x["units"] <= whole["units"] for x in b["datasets"]))
                self.assertEqual([x["subset_of"] for x in recipe._bench_page(b)["datasets"]],
                                 ["test_all" if x.get("subset_of") else "" for x in b["datasets"]])

    def test_gaias_three_levels_are_cut_from_all_levels(self):
        b = definitions.get("benchmark", "gaia")
        self.assertEqual({x["id"]: x.get("subset_of") for x in b["datasets"]},
                         {"gaia-validation": None, "gaia-validation-level1": "gaia-validation",
                          "gaia-validation-level2": "gaia-validation", "gaia-validation-level3": "gaia-validation"})
        self.assertEqual(sum(x["units"] for x in b["datasets"] if x.get("subset_of")),
                         next(x["units"] for x in b["datasets"] if x["id"] == "gaia-validation"))
        self.assertEqual([p for p in definitions.problems(clean(b), "benchmark") if "subset_of" in p], [])

    def test_a_cuts_failed_check_carries_up_to_the_list_it_is_cut_from(self):
        b = definitions.get("benchmark", "osworld1")
        every = prove.status(b)
        self.assertIsNone(every["test_all"]["nop"]["proven"])            # All tasks never ran the nop
        self.assertIsNone(every["test_all"]["nop"]["failed"])
        got = prove.carried(b, every)
        self.assertEqual(got["test_all"]["nop"]["cut"], "Small")         # Small's 39 tasks are its own
        self.assertIn("5 unit(s) ended in an error", got["test_all"]["nop"]["says"])
        self.assertEqual(list(got["test_all"]), ["nop"])                 # the cuts that passed carry nothing
        self.assertEqual(got["test_small"], {})                          # and a cut carries nothing at all
        older = definitions.get("benchmark", "osworld1@044bc33")         # there every cut passed its nop
        self.assertEqual(prove.carried(older, prove.status(older))["test_all"], {})

    def test_a_carried_check_says_how_much_of_the_cut_ran_and_leaves_a_whole_its_own_record(self):
        # no shipped record covers part of a cut, or fails on a whole and a cut at once: both lists are made here
        made = {"datasets": [{"id": "all", "label": "All", "units": 10},
                             {"id": "small", "label": "Small", "subset_of": "all", "units": 4}],
                "proven": {"small": {"failed": {"leak": {"passed": "2/4", "limit": 4, "problems": ["the reference showed"]}}}}}
        self.assertEqual(prove.carried(made, prove.status(made))["all"]["leak"],
                         {"cut": "Small", "says": "2/4 · the reference showed · over the first 4"})
        own = copy.deepcopy(made)                                        # the whole failed it too, over its own units
        own["proven"]["all"] = {"failed": {"leak": {"passed": "9/10"}}}
        self.assertEqual(prove.carried(own, prove.status(own))["all"], {})

    def test_a_run_still_names_the_list_it_runs(self):
        b = definitions.get("benchmark", "osworld1@044bc33")
        out = recipe.compile({"version": 1, "harness": "standard", "name": "osw", "title": "t", "benchmark": "osworld1@044bc33",
                              "datasets": ["test_nogdrive"], "others": ["nop"], "provider": "openai", "model": "", "where": "local",
                              "concurrency": 1}, {"benchmark": [b], "agent": [], "module": []})
        self.assertEqual(out["errors"], [], out["errors"])
        self.assertIn("--dataset test_nogdrive ", out["shards"][0]["command"])
        self.assertEqual(next(r for r in out["review"] if r[1] == "Dataset")[2], "Without Google Drive · 361 tasks")
        # One list per family, even when sibling lists have no tasks in common.
        gaia = definitions.get("benchmark", "gaia")
        out = recipe.compile({"version": 1, "harness": "standard", "name": "g", "title": "t", "benchmark": "gaia",
                              "datasets": ["gaia-validation-level1", "gaia-validation-level2"], "others": ["nop"],
                              "provider": "openai", "model": "", "where": "local", "concurrency": 1},
                             {"benchmark": [gaia], "agent": [], "module": []})
        self.assertIn("Validation · Level 1 and Validation · Level 2 belong to the same dataset: choose one of them.",
                      [e["message"] for e in out["errors"]])


if __name__ == "__main__":
    unittest.main()
