"""The catalogue's names for what a job records by key: its agent, its benchmark and dataset.

A key the catalogue does not have is kept. One ``Names`` serves one page or one command: each part is read
from the catalogue the first time it is asked for, and again by the next ``Names``."""
from __future__ import annotations

from functools import cached_property

from nullius.catalogue import catalog
from nullius.standard.contract import definitions


class Names:
    @cached_property
    def _agents(self) -> dict:
        return {d["key"]: d["label"] for kind in ("agent", "module") for d in definitions.load(kind)[0]}

    @cached_property
    def _definitions(self) -> dict:
        return {d["key"]: d for d in definitions.load("benchmark")[0]}

    @cached_property
    def _benchmarks(self) -> dict:
        # a benchmark of the standard: its name and each dataset's
        return {d["key"]: (d["label"], {str(x.get("id")): x.get("label") for x in d.get("datasets") or []})
                for d in self._definitions.values()}

    def setup_options(self, job) -> str:
        """Only options the benchmark marks for comparison, in catalogue order."""
        identity = getattr(job, "identity", {})
        if not identity.get("benchmark"):
            return ""
        bench = self._definitions.get(identity["benchmark"], {})
        options = bench.get("options") or {}
        values = dict(identity.get("benchmark_options", {}))
        setup = identity.get("setup", {})
        if setup.get("agent"):
            values["agent"] = setup["agent"]

        def applies(option):
            return all(values.get(k) in vs for k, vs in (option.get("when") or {}).items())

        if not identity.get("mixed_benchmark_options") and any("compare_missing" in o for o in options.values()):
            # Use only the keys in scope. Today's defaults say nothing about an earlier run.
            name = setup.get("name", "yours")
            scope, _ = definitions.bench_options_of(bench, job.dataset, setup=name, kind=getattr(job, "participant_kind", None))
            pending = {k: o["compare_missing"] for k, o in options.items()
                       if k in scope and k not in values and "compare_missing" in o
                       and name in (o.get("only") or {}).get(o["compare_missing"], [name])}
            # Conditions can refer to later entries. A cycle with no recorded value stays unknown.
            while pending:
                ready = [k for k in pending if applies(options[k])]
                if not ready:
                    break
                for k in ready:
                    values[k] = pending.pop(k)
        labels = []
        for key, option in options.items():
            if not option.get("compare") or key not in values or not applies(option):
                continue
            value = values[key]
            labels.append(option.get("names", {}).get(value, value) if isinstance(value, str) and value else "Unknown")
        return " · ".join(labels)

    def setup(self, job, *, readable=False) -> str:
        agent = self.agent(job.agent_label) if readable else job.agent_label
        return " · ".join(filter(None, (agent, self.setup_options(job))))

    @cached_property
    def _catalog(self):
        return catalog.load()

    def agent(self, key: str) -> str:
        """An agent's or a Module's name, for the key a job records (``Job.agent_label``)."""
        return self._agents.get(key, key) if key else key

    def benchmark(self, key: str) -> str:
        """A benchmark's name, for the key a job of the standard records (``Job.identity``)."""
        return self._benchmarks[key][0] if key in self._benchmarks else key

    def parts(self, dataset: str, benchmark: str = "") -> tuple:
        """A recorded dataset's benchmark and its own name, as the catalogue says them: ("", ``dataset``) when it
        has neither, the benchmark's alone with "" when a launch mixes its datasets (``mixed``).
        ``benchmark``: the key a job of the standard records; a Harbor job's dataset is found among the
        catalogue's datasets."""
        if benchmark in self._benchmarks:
            title, own = self._benchmarks[benchmark]
            return title, own.get(dataset) or ("" if dataset == "mixed" else dataset)
        d = next((d for d in self._catalog.datasets if dataset and dataset in (d.key, d.registry, d.hub)), None)
        b = d and self._catalog.benchmark(d.benchmark)
        return (b.title, d.title) if b else ("", dataset)

    def dataset(self, dataset: str, benchmark: str = "") -> str:
        """``parts`` as one name, "Benchmark / Dataset", the one alone when the other is missing or the same."""
        title, name = self.parts(dataset, benchmark)
        return name if not title else title if not name or name == title else f"{title} / {name}"
