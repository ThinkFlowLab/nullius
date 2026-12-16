"""A job's keys read as the catalogue names them, and stay keys where it has none."""
import json
from pathlib import Path
import tempfile
import unittest

from nullius.catalogue import catalog
from nullius.runs import parse
from nullius.runs.names import Names


def names() -> Names:
    n = Names()
    # what the catalogue would hold: an agent, a benchmark of the standard and its datasets, a Harbor dataset
    n.__dict__.update(
        _agents={"kilo-code": "Kilo Code"},
        _benchmarks={"vita": ("VitaBench", {"delivery": "Delivery (Chinese)"})},
        _catalog=catalog.Catalog(
            benchmarks=[catalog.Benchmark(key="swe", title="SWE-bench Verified", datasets=["swe-v"]),
                        catalog.Benchmark(key="maths", title="GSM8K", datasets=["gsm-test"])],
            datasets=[catalog.Dataset(key="swe-v", benchmark="swe", title="SWE-bench Verified", registry="swebench-verified@1.0"),
                      catalog.Dataset(key="gsm-test", benchmark="maths", title="GSM8K test")]))
    return n


class JobNames(unittest.TestCase):
    def test_an_agent_by_its_name_else_its_key(self):
        n = names()
        self.assertEqual(n.agent("kilo-code"), "Kilo Code")
        self.assertEqual(n.agent("my-agent"), "my-agent")
        self.assertEqual(n.agent(""), "")

    def test_a_dataset_with_its_benchmark(self):
        n = names()
        cases = (
            (("delivery", "vita"), ("VitaBench", "Delivery (Chinese)"), "VitaBench / Delivery (Chinese)"),
            (("mixed", "vita"), ("VitaBench", ""), "VitaBench"),                         # a launch of several datasets
            (("other", "vita"), ("VitaBench", "other"), "VitaBench / other"),
            (("swebench-verified@1.0", ""), ("SWE-bench Verified", "SWE-bench Verified"), "SWE-bench Verified"),
            (("gsm-test", ""), ("GSM8K", "GSM8K test"), "GSM8K / GSM8K test"),
            (("full", ""), ("", "full"), "full"),                                       # nothing to name it by
            (("mixed", ""), ("", "mixed"), "mixed"),
        )
        for given, parts, name in cases:
            with self.subTest(given):
                self.assertEqual(n.parts(*given), parts)
                self.assertEqual(n.dataset(*given), name)
        self.assertEqual((n.benchmark("vita"), n.benchmark("gone")), ("VitaBench", "gone"))


class HistoricalOptions(unittest.TestCase):
    def test_cli_uses_the_pages_catalogue_name_and_preserves_the_agent_key(self):
        from nullius.compare import cli

        labels = names()
        labels._definitions = {"search": {"options": {"revision": {"compare": True, "names": {"v1": "Release v1"}}}}}
        job = parse.Job("run", "/unused", "model", "archive", 0, None, None, agent_name="kilo-code")
        job.identity = {"benchmark": "search", "benchmark_options": {"revision": "v1"}}
        column = cli.column(job, "whole", labels)
        self.assertEqual(column["agent"], "kilo-code")
        self.assertEqual(column["setup"], "Kilo Code · Release v1")
        self.assertEqual(column["setup"], labels.setup(job, readable=True))

    def label(self, options, **standard):
        config = {"runner": "standard", "standard": {"benchmark": "search", **standard},
                  "datasets": [{"name": "search/archive"}]}
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "config.json").write_text(json.dumps(config))
            job = parse.parse_job(folder)
        labels = Names()
        labels._definitions = {"search": {"family": "agent", "options": options}}
        return labels.setup_options(job)

    def test_a_merge_with_differing_options_is_not_an_earlier_run(self):
        options = {"index": {"compare": True, "compare_missing": "legacy"}}
        shards = [{"job": v, "benchmark_options": {"index": v}} for v in ("text", "vector")]
        self.assertEqual(self.label(options, merged_from=shards), "")
        self.assertEqual(self.label(options, merged_from=[{"job": "nested", "merged_from": shards}]), "")
        self.assertEqual(self.label(options, merged_from=[{"job": "a"}, {"job": "b"}]), "legacy")

    def test_a_merge_keeps_only_options_recorded_identically_by_every_shard(self):
        options = {"revision": {"compare": True, "names": {"v1": "Release v1"}, "compare_missing": "legacy"},
                   "gitlab": {"compare": True}, "absent": {"compare": True, "compare_missing": "old"}}
        shards = [{"job": v, "benchmark_options": {"revision": "v1", "gitlab": v}} for v in ("none", "host")]
        self.assertEqual(self.label(options, merged_from=shards), "Release v1")
        nested = [{"job": "merged", "benchmark_options": {}, "merged_from": shards}, shards[0]]
        self.assertEqual(self.label(options, merged_from=nested), "Release v1")
        del shards[1]["benchmark_options"]["revision"]
        self.assertEqual(self.label(options, merged_from=shards), "")
        self.assertEqual(self.label(options, merged_from=nested), "")

    def test_only_the_recorded_participant_and_setup_can_use_a_historical_value(self):
        options = {"strategy": {"compare": True, "compare_missing": "fast", "setups": ["agent"]},
                   "index": {"compare": True, "compare_missing": "vector", "setups": ["yours", "model"],
                             "default": "text", "only": {"vector": ["model"]}}}
        self.assertEqual(self.label(options, kind="agent"), "fast")
        for kind in ("capability", "control"):
            self.assertEqual(self.label(options, kind=kind), "")
        self.assertEqual(self.label(options, kind="upstream", setup={"name": "model"}), "vector")

    def test_conditions_see_historical_values_in_either_order_but_never_current_defaults(self):
        index = {"compare": True, "default": "text", "compare_missing": "vector"}
        depth = {"compare": True, "compare_missing": "5", "when": {"index": ["vector"]}}
        self.assertEqual(self.label({"index": index, "depth": depth}), "vector · 5")
        self.assertEqual(self.label({"depth": depth, "index": index}), "5 · vector")
        self.assertEqual(self.label({"index": index, "depth": depth}, benchmark_options={"index": "text"}), "text")
        self.assertEqual(self.label({"index": {"default": "vector"}, "depth": depth}), "")


if __name__ == "__main__":
    unittest.main()
