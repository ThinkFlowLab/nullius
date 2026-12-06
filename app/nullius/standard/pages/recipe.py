"""The standard in the run builder: its choices, its recipe, its compile.

A recipe for it carries *choices* - a benchmark, one of its
datasets, an agent or a Module and any of its options (``options``, name ->
value; the rest keep the vendor's defaults), a provider and a model, a limit,
how many units at a time, and for an agent the explicit yes to running it
unsandboxed - and :func:`compile` turns them into one command, here, on the server:
the preview route and ``/run`` compile again from the definitions, never from a
script the page sent.

Every pair is shown, and the ones that do not fit are refused with
``match.fit``'s reasons.

The command is ``nullius.standard.cli run``, and
``--from-run`` makes it read the key and endpoint the run is handed
(``execution``'s launcher exports them as ``OPENAI_API_KEY`` and
``OPENAI_BASE_URL``) instead of saved settings. It runs from
the installed ``nullius standard`` command, or the source/payload tree
named by ``--app`` or ``$NULLIUS_STANDARD``. Relative job paths stay relative
to the directory the script was started in.

*Where* (``where``) is this machine (``local``), a host from Settings, or a
list of them: one machine is one run, several split it - one shard per
machine (``shard.py``), each its own run with its own job
(``<name>-shard-<I>of<N>``), all under one launch id, the recipe's name. A shard's
``limit`` is its own. ``backend``: ``local`` processes, or ``container`` - each
unit's agent or Module in a container, also accepted as ``docker`` - which a
host must have Docker or Podman for (``docker`` in the result: the run checks it
before anything is sent), or ``boat`` - each unit's agent or Module in a
boat.dev VM of its own (``boat.py``), started where the run runs, with this
machine's key.
Each machine's constraints in Settings (``nullius.constraints``) go on its
command.
"""
from __future__ import annotations

import math
import os
import re
import shlex
from typing import Callable, Dict, List, Optional, Tuple

from nullius import constraints as limits, hosts, providers
from nullius.providers import PROVIDERS, STEP
from nullius.standard.backends import boat
from nullius.standard.calls import exchanges, ledger, relay
from nullius.standard.contract import definitions, match, ports
from nullius.standard.proofs import prove
from nullius.standard.requirements import hostreq
from nullius.standard.runner import run, sets, suites
from nullius.standard.runner import units as listing
from nullius.standard.runner.retries import MAX_RETRIES

CHOOSE_PROVIDER = "Choose a provider: OpenRouter, OpenAI, Anthropic or a custom provider."
HARNESS = "standard"
# The builder's runner card (command-builder-core.js, runners()): not a definition file, so builtin like Harbor's.
RUNNER = {"key": HARNESS, "label": "Nullius", "builtin": True, "standard": True,
          "summary": "Any agent or Module that proved the ports a benchmark needs: ACP, MCP and the relay, on this machine."}
MAX_CONCURRENT = 32
BACKENDS = definitions.names.BACKENDS
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
# A pin's field, as the Review's Model row names it (served_by, --served-by)
SERVED_LABEL = {"model": "model", "simulator": "user simulator", "judge": "judge"}
_MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$")


def _script(command: str) -> str:
    """Run an installed standard or an explicit source/payload, without
    changing where relative job paths resolve or reading saved credentials."""
    args = command.removeprefix("nullius standard ")
    # A local snapshot can be launched by the interpreter that already has
    # Nullius installed. Keep exactly one backend provider: ignore cwd and
    # ambient Python paths (-I), omit site-packages (-S), then add this tree.
    # -I ignores PYTHONDONTWRITEBYTECODE, so -B keeps the snapshot immutable.
    # PYTHONPATH remains available to the standard's subprocess helpers.
    bootstrap = ('import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); '
                 'runpy.run_module("nullius.standard.cli", run_name="__main__", alter_sys=True)')
    return ("set +x\n"
            "set -euo pipefail\n"
            'nullius_app=${NULLIUS_STANDARD:-}\n'
            'nullius_die() { printf \'Nullius: %s\\n\' "$*" >&2; exit 1; }\n'
            'while (($#)); do\n'
            '  case "$1" in\n'
            '    --app) (($# >= 2)) && [[ -n "$2" ]] || nullius_die "--app requires a path"; nullius_app=$2; shift 2 ;;\n'
            '    --help|-h) printf \'%s\\n\' "Usage: bash recipe-run.sh [--app PATH]" '
            '"Uses installed nullius, or --app PATH for a source checkout." '
            '"Relative job paths resolve from the current directory."; exit 0 ;;\n'
            '    *) nullius_die "Unknown option; use --help" ;;\n'
            '  esac\n'
            'done\n'
            'if [[ -z "$nullius_app" && -f app/nullius/standard/cli.py ]]; then nullius_app=$PWD; fi\n'
            'if [[ -n "$nullius_app" ]]; then\n'
            '  nullius_app_asked=$nullius_app\n'
            '  nullius_app=$(cd -- "$nullius_app_asked" 2>/dev/null && pwd -P) '
            '|| nullius_die "Cannot open the application directory: $nullius_app_asked"\n'
            '  [[ -f "$nullius_app/app/nullius/standard/cli.py" ]] '
            '|| nullius_die "Required file is missing: $nullius_app/app/nullius/standard/cli.py"\n'
            '  export PYTHONPATH="$nullius_app/app"\n'
            f'  exec "${{NULLIUS_PYTHON:-python3}}" -I -S -B -c {shlex.quote(bootstrap)} "$nullius_app/app" {args}\n'
            'fi\n'
            'command -v nullius >/dev/null 2>&1 || nullius_die "Install nullius or pass --app PATH"\n'
            f'exec nullius standard {args}\n')


def _all() -> Dict[str, List[dict]]:
    return {k: definitions.load(k, every=True)[0] for k in ("benchmark", "agent", "module")}


def _shown(o: dict, v: str, values: dict) -> str:
    """An option's value as Review shows it: its name, or for ``default`` under ``by`` the value it stands for (an
    agent's or a Module's run, which takes no value of that other option, gets ``yours``)."""
    by = next(iter((o.get("by") or {}).items()), None)
    if v == "default" and by:
        v = by[1].get(values.get(by[0]), v) if by[0] in values else o.get("yours") or v
    return (o.get("names") or {}).get(v) or v


def _module_kind(b: dict) -> str:
    """The kind of Module a benchmark runs (``memory``), read from the ports it needs; empty for an agent benchmark."""
    kinds = sorted({p.split(".", 1)[1].split("/")[0] for p in b.get("needs") or []}) if b.get("family") == "module" else []
    return kinds[0] if kinds else ""


def benchmarks(cat) -> List[dict]:
    """The benchmarks the Benchmarks page and the builder's Benchmark step list: each of the catalogue's listed
    entries (``Catalog.listed_benchmarks``, whichever runner runs it) as ``b``, with its ``datasets``, its ``tasks``
    and their ``unit`` (``Catalog.tasks_of``), what it needs of a machine (``host``, each name's label, None for nothing: what its options need, and Docker when
    its tasks run in images or Harbor runs it),
    what it is run with: ``family`` agent or Module (a benchmark only Harbor runs runs agents) and, for a
    Module, its ``kind``; ``versions``, another version's tasks and unit by version; and ``origins``, its versions'
    origins, each once, the default version's first."""
    defs = {d["key"]: d for d in definitions.load("benchmark")[0]}
    out = []
    for b in cat.listed_benchmarks:
        d = defs.get(b.key) or {}
        tasks, unit = cat.tasks_of(b)
        out.append({"b": b, "datasets": cat.datasets_of(b), "tasks": tasks, "unit": unit,
                    "host": _machine_needs(b, d),
                    "family": d.get("family") or "agent", "kind": _module_kind(d),
                    "origins": origins(d) if d else [b.origin],
                    # another version's tasks, when its datasets count differently (``Catalog.in_version``)
                    "versions": {v: cat.tasks_of(b, cat.in_version(b, v)[1]) for v in b.versions}})
    return out


def origins(d: dict) -> List[str]:
    """The origins of a definition's versions, each once, its default version's first."""
    every = d.get("_origins") or {}
    return list(dict.fromkeys([every.get(d["_default"]) or definitions.origin_of(d), *every.values()]))


def _machine_needs(b, d: dict) -> Optional[dict]:
    """What a listed benchmark needs of a machine, each name's label: what its options need, and Docker when its
    tasks run in images or Harbor runs it (a Harbor run needs ``docker ps`` to answer)."""
    out = {n: hostreq.label(d, n) for n in sorted(d.get("host") or {})}
    if "docker" not in out and ("harbor" in b.harness or any(e.get("image") for e in (d.get("environments") or {}).values())):
        out["docker"] = "Docker"
    return out or None


def _short(label: str) -> str:
    """A version's label as the builder names it: without its commit."""
    return re.sub(r"\s*\([0-9a-f]{7,40}\)$", "", label)


def procedure_label(b: dict) -> str:
    """The selected benchmark version whose own procedure runs by default."""
    return " · ".join(filter(None, (b["label"], _short(definitions.version_label(b) or ""))))


def _bench_page(b: dict) -> dict:
    """A benchmark as a page shows it. ``controls``: the ones it declares,
    each with who wrote it and where it comes from - what the builder offers
    beside the agents or Modules. Each dataset carries the same controls,
    each with its ``proven`` record on that dataset (None: not proven), and
    ``proofs``, the units and leak checks the same way (``prove.status``)."""
    status = prove.status(b)
    controls = [{**{k: c[k] for k in ("key", "label", "source", "from", "expect")}, "must": prove.must_score(c["expect"])}
                for c in (definitions.control(b, w) for w in definitions.CONTROLS) if c]
    versioned = definitions.version_of(b) is not None
    task_sets = sets.rows(b["key"])
    return {"key": b["key"], "label": b["label"], "summary": b["summary"], "family": b["family"], "kind": _module_kind(b),
            "procedure": procedure_label(b),
            "origin": definitions.origin_of(b),
            "ref": definitions.ref_of(b) if "_version" in b else b["key"],
            "version": b["_version"] if versioned else "",
            # its versions, each by the ref a recipe names it with (the bare key: the default)
            "versions": [{"ref": b["key"] if v == b.get("_default") else f"{b['key']}@{v}", "version": v, "default": v == b.get("_default"),
                          "choice_label": _short((b.get("_labels") or {}).get(v) or v),
                          "label": (b.get("_labels") or {}).get(v) or v, "origin": (b.get("_origins") or {}).get(v) or "official"}
                         for v in b.get("_versions") or []] if versioned else [],
            "environments": {n: {"summary": e.get("summary", ""), "local_ok": bool(e.get("local_ok")), "network": e.get("network"),
                                 "needs_secrets": [{"name": s["name"], "to": s["to"], "kind": s.get("kind") or "value",
                                                    "summary": s.get("summary", ""), **{k: s[k] for k in ("path", "env", "provider") if k in s}}
                                                   for s in e.get("needs_secrets") or []]}
                             for n, e in (b.get("environments") or {}).items()},
            "needs": list(b.get("needs") or []), "units": b.get("units") or {"noun": "unit", "nouns": "units"},
            "score": (b.get("score") or {}).get("says", ""), "judged": bool((b.get("score") or {}).get("judge")),
            # the upstream it runs
            "upstream": {k: str((b.get("upstream") or {}).get(k) or "") for k in ("repository", "tag", "branch", "tested")},
            "controls": controls,
            # One Original procedure, with separate reference-participant and paper-model metadata.
            "setups": [{"key": k, "label": definitions.setup_label(b, k), "summary": x["summary"],
                        "reference_agent": x.get("reference_agent", ""), "turn_seconds": x.get("turn_seconds"), "apis": list(x.get("apis") or ["chat"]), "gone": x.get("comparable") == [],
                        "comparable": k == "original" and b["setups"]["original"].get("comparable", True) not in (False, []), "units": (b["setups"]["original"].get("units") or b.get("units") or {}),
                        **({"models": definitions.paper_models(x), "default": x["default"], "providers": list(x["providers"]),
                            "sent": {p: {m: definitions.setup_model(x, m, p) for m in definitions.paper_models(x)}
                                     for p in x["providers"]}}
                           if "models" in x else {"any": True, "providers": list(x["providers"])})}
                       for k, x in (b.get("setups") or {}).items() if k == "original"],
            # its own options (a search, a mode): each value with its line and what it needs; and the host requirements
            "simulator": (b.get("simulator") or {}).get("model", ""), "judge": (definitions.judge_of(b) or {}).get("model", ""),
            "judge_retired": bool(((b.get("score") or {}).get("judge") or {}).get("retired")),
            # a judge beside the score, run only when the recipe names its model
            "experiment_judge": {k: v for k, v in ((b.get("score") or {}).get("experiment_judge") or {}).items() if k in ("label", "model")} or None,
            # what the upstream's leaderboard fixes besides the ranked model (Like the leaderboard)
            "leaderboard": b.get("leaderboard") or None,
            # what every agent that has the option runs with on this benchmark, as its rules require
            "agent_options": b.get("agent_options") or {},
            "attempts": (b.get("limits") or {}).get("attempts", ""),
            "retries": (b.get("limits") or {}).get("retries", 0),
            # what a unit's time limits and a conversation's length are when the recipe forces none
            "timeouts": {"setup": (b.get("limits") or {}).get("setup_seconds") or run.DRIVER_SECONDS, "image": run.IMAGE_SECONDS, "score": (b.get("limits") or {}).get("score_seconds") or run.DRIVER_SECONDS,
                         "agent": (b.get("limits") or {}).get("turn_seconds") or run.TURN_SECONDS,
                         "turns": (b.get("limits") or {}).get("turns") or run.MAX_TURNS,
                         "catalogue": [k for k, f in (("agent", "turn_seconds"), ("turns", "turns"), ("setup", "setup_seconds"), ("score", "score_seconds"))
                                       if (b.get("limits") or {}).get(f)]},
            "options": {n: {"label": o.get("label") or n.replace("_", " ").capitalize(), "summary": o["summary"], "datasets": o.get("datasets") or [],
                            "setups": o.get("setups") or ["yours"],
                            **({"values": o["values"]} if "values" in o else {"pattern": o["pattern"], "example": o.get("example")}), "default": o.get("default"), "about": o.get("about") or {}, "names": o.get("names") or {}, "needs": o.get("needs") or {}, "when": o.get("when") or {},
                            "limit": bool(o.get("limit")), "step": o.get("step") or "", "by": o.get("by") or {}, "yours": o.get("yours") or "", "only": o.get("only") or {}}
                        for n, o in (b.get("options") or {}).items()},
            "host": {n: {"label": hostreq.label(b, n), "summary": r["summary"], "check": r["check"], "install": hostreq.install_lines(b, [n]), "needed_by": r["needed_by"]}
                     for n, r in hostreq.all_of(b).items()},
            "datasets": [{"id": d["id"], "label": d.get("label") or d["id"], "summary": d.get("summary", ""), "units": d.get("units"),
                          "judge": (definitions.judge_of(b, d) or {}).get("model", ""), "environment": d.get("environment") or "",
                          # the list it is cut from, when the benchmark declares one: drawn as that dataset's own task set
                          "subset_of": d.get("subset_of") or "",
                          "controls": [dict(c, **{k: status[d["id"]][c["key"]][k] for k in ("proven", "short", "failed")})
                                       for c in controls],
                          "selections": prove.selections_of(b, d["id"]),
                          "proofs": {k: status[d["id"]][k]["proven"] for k in ("units", "leak")},
                          "failed": {k: status[d["id"]][k]["failed"] for k in ("units", "leak") if status[d["id"]][k]["failed"]},
                          # the user's task sets cut from it (standard/runner/sets.py), each with the version it was made at;
                          # a set of several datasets under each, its ``units`` its ids of this one
                          "sets": [dict(s, units=s["parts"][d["id"]], whole=s["units"],
                                        version_label=sets.version_label(b, s["version"]) if s["version"] else "")
                                   for s in task_sets if d["id"] in s["parts"]]}
                         for d in b["datasets"]]}


def suite_page(s: dict, benches: List[dict]) -> dict:
    """A suite as the builder reads a benchmark (``_bench_page``'s fields): its members are its datasets, each named
    by its benchmark, with no task set, option or proof of its own to choose - those are each member's. It takes
    agents; the checks are the ones a member declares. ``members``: its rows by benchmark, as its page lists them
    (``setup``: the procedure a member that takes no agent runs)."""
    rows = suites.groups(s, benches)
    retired = [(g["bench"].get("score") or {}).get("judge") for g in rows if ((g["bench"].get("score") or {}).get("judge") or {}).get("retired")]
    blank = _bench_page({"key": s["key"], "label": s["label"], "summary": s["summary"], "family": "agent", "datasets": []})
    several = lambda g: len(g["bench"]["datasets"]) > 1
    label_of = lambda g, m: next(x.get("label") or x["id"] for x in g["bench"]["datasets"] if x["id"] == m["dataset"])
    return dict(blank, suite=True, ref=s["ref"], version=s["version"], procedure="", units={"noun": "task", "nouns": "tasks"},
                versions=[{"ref": s["key"] if v == s["default"] else f"{s['key']}@{v}", "version": v, "default": v == s["default"],
                           "choice_label": v, "label": v, "origin": "official"} for v in s["versions"]],
                controls=[{"key": c, "label": definitions.CONTROL_LABEL[c], "source": "nullius", "from": "Each member's own check.",
                           "expect": {}, "must": ""} for c in definitions.CONTROLS if any(definitions.control(g["bench"], c) for g in rows)],
                judged=any((g["bench"].get("score") or {}).get("judge") for g in rows), judge=", ".join(j["model"] for j in retired),
                judge_retired=bool(retired), simulator="each member's own" if any(g["bench"].get("simulator") for g in rows) else "",
                datasets=[{"id": m["id"], "label": g["bench"]["label"] + (f" · {label_of(g, m)}" if several(g) else ""), "summary": "",
                           "units": len(m["units"]), "judge": "", "environment": "", "subset_of": "", "controls": [], "selections": [],
                           "proofs": {}, "failed": {}, "sets": []} for g in rows for m in g["members"]],
                members=[{"key": g["bench"]["key"], "label": g["bench"]["label"], "setup": g["settings"].get("setup", ""),
                          "backend": g["settings"].get("backend", ""), "pin": g["members"][0]["version"], "version": g["bench"].get("_version") or "",
                          "datasets": [{"id": m["dataset"], "label": label_of(g, m), "tasks": len(m["units"])} for m in g["members"]],
                          "tasks": suites.tasks(s, g["members"])} for g in rows])


def suite_pages(d: Dict[str, List[dict]]) -> Tuple[List[dict], Dict[str, dict]]:
    """(pages, fits) of the suites the builder offers: each suite's default version, another version's own ``page``
    under it as a benchmark's; and by suite ref, each agent, none refused here (``suites.plan`` decides by the members chosen)."""
    found, _ = suites.load()
    pages, fits = [], {}
    for s in found:
        try:
            page = suite_page(s, d["benchmark"])
        except suites.Refused:
            continue                             # a pin the catalogue no longer has: its page says so
        # an agent runs the suite when it fits every member chosen that takes one: the Agent step's grid and Review say which do
        fits[s["ref"]] = {o["_ref"]: [] for o in d["agent"]}
        fits[s["ref"]].update({c["key"]: [] for c in page["controls"]})
        if s["version"] == s["default"]:
            pages.append(page)
    for s in found:
        base = next((x for x in pages if x["key"] == s["key"]), None)
        for v in base["versions"] if base and s["version"] != s["default"] else ():
            if v["version"] == s["version"] and s["ref"] in fits:
                v["page"] = dict(suite_page(s, d["benchmark"]), versions=[])
    return pages, fits


def protocol(o: dict) -> str:
    """How Nullius talks to it, in a word or two for a page, in sentence case as its filter names it."""
    if o["_kind"] == "control":
        return "No agent"
    if o["_kind"] == "module":
        return "JSON lines"
    st = o.get("start") or {}
    return "ACP" if "acp" in st else "Its own script" if "driver" in st else "A command"


def skills_of(port: str, record: Optional[dict]) -> List[dict]:
    """The skills of ``port``'s kit as a page shows them under a proof:
    {id, says, shown, passed} each, ``passed`` the count when the proof
    recorded one. Empty without a proof, for a kit without skills, and for a proof on an older kit that recorded none."""
    have = definitions.port_skills(port)
    if not record or not have or not (isinstance(record.get("skills"), dict) or definitions.on_current_kit(port, record)):
        return []
    shown, counts = definitions.skills_shown(port, record), record.get("skills") or {}
    return [{"id": s, "says": says, "shown": s in shown, "passed": (counts.get(s) or {}).get("passed", "")}
            for s, says in have.items()]


def _other_page(o: dict) -> dict:
    # a benchmark's own agent
    own = {"benchmark": o["benchmark"], "benchmark_label": o["benchmark_label"], "models": list(o.get("models") or []), "agent": o["start"]["driver"]["agent"]} \
        if "driver" in (o.get("start") or {}) else {}
    return {**own, "key": o["_ref"], "base": o["key"], "label": definitions.title(o), "summary": o["summary"], "kind": o["_kind"],
            "featureKind": o.get("kind", ""), "protocol": protocol(o), "apis": list((o.get("model") or {}).get("apis") or ["chat"]), "version": str((o.get("upstream") or {}).get("version") or ""),
            "default": o.get("_version") == o.get("_default"),
            "offers": list(o.get("offers") or []),
            # each proof with the kit version it passed and, on an older kit than the current one, a note saying so
            "proven": {p: {**{k: r.get(k) for k in ("passed", "model")}, "kit": definitions.proof_kit(r),
                           "older": definitions.older_kit(p, r), "label": ports.PORTS[p]["label"], "skills": skills_of(p, r)}
                       for p, r in (o.get("proven") or {}).items() if ports.known(p)},
            "options": {n: {"label": x.get("label") or n.replace("_", " ").capitalize(),
                            "summary": x.get("summary", ""), "default": x.get("default"),
                            **({"values": list(x["values"]), **({"names": dict(x["names"])} if x.get("names") else {})} if "values" in x
                               else {"pattern": x.get("pattern"), "example": x.get("example")})}
                        for n, x in (o.get("options") or {}).items()},
            **({"fidelity": {k: o["proven"]["fidelity"].get(k) for k in ("verdict", "model")}}
               if isinstance((o.get("proven") or {}).get("fidelity"), dict) else {})}


def _with_versions(b: dict) -> dict:
    """A benchmark's page for the builder: its default version's, each other version
    carrying its own whole ``page`` (upstream, datasets, proofs, setups, options)."""
    page = _bench_page(b)
    for v in page["versions"]:
        if not v["default"]:
            other = definitions.find(_all()["benchmark"], v["ref"])
            v["page"] = dict(_bench_page(dict(other, label=b.get("label") or other["label"])), versions=[]) if other else None
    return page


def _install_words(o: dict) -> list:
    """What a definition installs, in a few words each."""
    inst, up = o.get("install") or {}, o.get("upstream") or {}
    out = [f"npm {p}" for p in inst.get("npm") or []] + [f"pip {p}" for p in inst.get("pip") or []]
    if inst.get("project"):
        extras = "[" + ",".join(inst["extras"]) + "]" if inst.get("extras") else ""
        out.append(f"{inst['project']}{extras} from {up.get('repository', '').removeprefix('https://')} at {(up['tag'] + ' (' + str(up.get('tested', ''))[:12] + ')') if up.get('tag') else str(up.get('tested', ''))[:12]}")
    if inst.get("python"):
        out.append(f"on Python {inst['python']}")
    out += [f"{', '.join(x['packages'])} from {x['url'].removeprefix('https://')}" for x in inst.get("indexes") or []]
    out += [f"the model {m}" for m in inst.get("prefetch") or []]
    return out


@definitions.reading()
def entries(kind: str, benches: Optional[List[dict]] = None, every: bool = False, own: bool = False) -> dict:
    """The agents (or Modules) as the Agents page and the builder's Agent step list them, each with its ports
    and its fits (``match.fit``) on ``benches`` (default: every benchmark of its family, default versions), and
    the definitions with problems. ``own``: and the benchmarks' own agents (``definitions.benchmark_agents``)."""
    from nullius.standard.proofs import conform
    others, bad = definitions.load(kind, every=every)
    loaded = definitions.load("benchmark")[0]
    benches = [b for b in loaded if b["family"] == kind] if benches is None else benches
    if own and kind == "agent":
        others = others + definitions.benchmark_agents(loaded)
    out = []
    for o in others:
        driver = "driver" in (o.get("start") or {})        # a benchmark's own: its driver runs it, it speaks no port
        cand = set() if driver else set(conform.candidates(o))
        rows = []
        for p, spec in ports.PORTS.items() if not driver else ():
            if ports.family(p) != kind or (kind == "module" and p.split(".", 1)[1].split("/")[0] != o.get("kind")):
                continue
            rec = (o.get("proven") or {}).get(p) if p in (o.get("offers") or []) else None
            state = "proven" if rec else ("not offered" if p in cand else ("no kit yet" if not spec["kit"] else "not for it"))
            kit = definitions.kit(p) if spec["kit"] else None
            rows.append({"port": p, "label": spec.get("label") or p, "summary": spec["summary"], "state": state, "record": rec,
                         "proof_kit": definitions.proof_kit(rec) if rec else None,
                         "kit": {"says": kit["summary"], "checks": kit["datasets"][0]["units"], "key": kit["key"], "version": definitions.kit_version(kit)} if kit else None,
                         "older_kit": definitions.older_kit(p, rec),
                         "skills": skills_of(p, rec)})
        fits = [{"key": b["key"], "ref": definitions.ref_of(b) if "_version" in b else b["key"], "label": b["label"], "needs": b["needs"], "why": match.fit(b, o)} for b in benches]
        fid = (o.get("proven") or {}).get("fidelity")
        out.append({"d": o, "protocol": protocol(o), "ports": rows, "fits": fits,
                    "install": _install_words(o),
                    "options": [{"name": n, "summary": x.get("summary", ""), "default": x.get("default"),
                                 "values": list(x.get("values") or []), "names": dict(x.get("names") or {}),
                                 "pattern": x.get("pattern", ""), "example": x.get("example", "")}
                                for n, x in (o.get("options") or {}).items()],
                    "fidelity": fid if isinstance(fid, dict) else None})
    out.sort(key=lambda e: (not e["d"].get("example", False), definitions.title(e["d"]).casefold()))
    return {"entries": out, "problems": bad}


@definitions.reading()
def choices(*, benchmark_keys=None) -> dict:
    """What the page offers - choices and the reasons a pair does not fit,
    never a command."""
    d = _all() if benchmark_keys is None or benchmark_keys else {k: [] for k in ("benchmark", "agent", "module")}
    # one entry per benchmark, its default version, which lists the others (``versions``); the fits cover every version
    defaults = [b for b in d["benchmark"] if b.get("_version") == b.get("_default")]
    benches = d["benchmark"]
    if benchmark_keys is not None:
        # Recipes reads only saved benchmarks. Keep the usual default for incomplete
        # or removed recipes: the browser's fromJSON starts with createStandard.
        keys = set(benchmark_keys)
        if keys and defaults:
            keys.add(defaults[0]["key"])
        defaults = [b for b in defaults if b["key"] in keys]
        benches = [b for b in benches if b["key"] in keys]
    suite_list, suite_fits = suite_pages(_all()) if benchmark_keys is None else ([], {})
    return {"benchmarks": [_with_versions(b) for b in defaults] + suite_list,
            # Entries marked as examples are not offered for runs.
            "agents": [_other_page(o) for o in d["agent"] + definitions.benchmark_agents(d["benchmark"]) if not o.get("example")],
            "modules": [_other_page(o) for o in d["module"] if not o.get("example")],
            "fits": {**match.table(benches, d["agent"], d["module"]), **suite_fits},
            "ports": {p: s["summary"] for p, s in ports.PORTS.items()},
            "providers": list(PROVIDERS)}


def licences_of(key: str, version: Optional[str] = None) -> List[dict]:
    """The credentials a benchmark's environments need, every version's - or
    *version*'s alone, what one run of it may ask for - as its
    Settings lists them: [{environment, summary, needs: [{name, kind, to,
    summary, path?, env?, provider?, status}]}], ``status`` the store's
    (``secrets.status``: dates, never a value; a data provider's token, its
    provider's) or {"set": False}."""
    from nullius import secrets
    have = secrets.status(key)
    out: Dict[str, dict] = {}
    for b in _all()["benchmark"]:
        if b["key"] != key or (version is not None and (b.get("_version") or "") != version):
            continue
        for n, e in (b.get("environments") or {}).items():
            env = out.setdefault(n, {"environment": n, "summary": e.get("summary", ""), "needs": []})
            for s in definitions.secrets_of({"environments": {n: e}}):
                if all(x["name"] != s["name"] for x in env["needs"]):
                    held = secrets.state(key, s["name"], s["provider"]) if s.get("provider") else have.get(s["name"])
                    env["needs"].append(dict(s, status=held or {"set": False}))
    return [e for e in out.values() if e["needs"]]


def page_of(benchmark: str) -> Optional[dict]:
    """One benchmark of the standard as its page shows it (``_bench_page``), by
    key or key@version; None when the standard has no such benchmark."""
    b = definitions.find(_all()["benchmark"], benchmark or "")
    return _bench_page(dict(b, label=definitions.title(b))) if b else None


def chosen_of(recipe: dict) -> List[str]:
    """The agents, Modules and controls a recipe runs, each once, in its order:
    ``others``, or the one ``other``."""
    picked = recipe.get("others")
    if not isinstance(picked, list):
        picked = [recipe.get("other")] if recipe.get("other") else []
    return list(dict.fromkeys(str(x) for x in picked if isinstance(x, str) and x))


def with_own_agents(recipe: dict, bench: dict) -> dict:
    """A recipe from before a benchmark's own agents were agents (``definitions.own_agents``): its
    ``original`` with ``bench_options.agent`` is that agent, ``<benchmark>:<key>``, by the upstream's name for
    it; without the option, the first; a name none has is kept, ``<benchmark>:<name>``, for compile to say."""
    own, refs = definitions.own_agents(bench), chosen_of(recipe)
    if not own or "original" not in refs:
        return recipe
    opts = dict(recipe["bench_options"]) if isinstance(recipe.get("bench_options"), dict) else {}
    v = opts.pop("agent", None)
    a = next((x for x in own if x["start"]["driver"]["agent"] == v), None) if v else own[0]
    ref = a["_ref"] if a else f"{bench['key']}:{v}"
    return dict(recipe, others=[ref if r == "original" else r for r in refs], bench_options=opts)


def options_for(recipe: dict, ref: str, several: bool):
    """One choice's options: ``options`` is {ref: {name: word}}; a recipe with a single choice may give that choice's {name: word} directly."""
    given = recipe.get("options") or {}
    if isinstance(given, dict) and ref in given and isinstance(given[ref], dict):
        return given[ref]
    if not several and isinstance(given, dict) and all(isinstance(v, str) for v in given.values()):
        return given
    return {}


def _int(v, low: int, high: Optional[int] = None) -> Optional[int]:
    if isinstance(v, bool) or not isinstance(v, int) or v < low or (high is not None and v > high):
        return None
    return v


def compile(recipe: dict, defs: Optional[Dict[str, List[dict]]] = None, *,
            docker_unusable: Optional[Callable[[], Optional[str]]] = None,
            boat_unusable: Optional[Callable[[], Optional[str]]] = None,
            boat_size_problem: Optional[Callable[[str], Optional[str]]] = None,
            unpriced: Optional[Callable[[List[str]], List[str]]] = None,
            set_entries: Optional[Dict[str, dict]] = None, suite_mark: Optional[dict] = None) -> dict:
    """{errors, notes, review, jobs, confirm, script, parts, model}
    for one recipe; errors name the step
    that edits what is wrong. And ``shards``: one per machine of *Where*, each
    {where, index, of, name, script, parts, jobs} - what one run on that
    machine is given - and
    ``docker``, whether the runs need docker where they run.

    ``docker_unusable``: asked, when the container backend is chosen for this
    machine, why docker cannot run here (``container.unusable``) - a reason
    is the Where step's error. Not given, it is not asked: compiling stays a
    function of the definitions alone. ``boat_unusable``: the same for the boat backend
    (``boat.unusable``), asked with whether the run is on this machine: its
    key, and there the programs that reach a VM (a host's are its prerequisites);
    ``boat_size_problem``, why the account cannot start a VM of the size.

    ``max_usd``: the run's spending cap (``calls.ledger``), one amount for
    the whole run: its jobs that call a model - each dataset with each
    participant, on each machine - take equal shares (``--max-usd``), so
    none spends another's and the amount typed is the most the run spends.
    ``timeouts``: {phase: minutes}, each phase's time limit forced on every
    job (``--timeout``), empty for the default; ``turns``: the most agent
    turns in a conversation (``--max-turns``); ``max_calls``: the most model
    calls a unit's agent may make (``--max-calls``). ``exchanges`` and
    ``exchanges_max_mb``: what each unit's relay keeps of its agent's calls
    and its bound in MB (``--exchanges``, ``--exchanges-max-mb``), said on
    the command only when not the default.
    ``max_usd_per_unit``: each unit's own cap (``--max-usd-per-unit``), given
    whole to every job that calls a model.
    ``unpriced``: asked, for a recipe with a cap, which of the models it
    names have no price in the user's list (``nullius.prices``): a run
    with a cap is refused without one.

    ``judge_provider``, ``simulator_provider``: a provider of that role's own,
    as the Model step names one (``providers.choice``), compiled into
    ``--judge-provider``, ``--simulator-provider``; empty or the agent's,
    the agent's. ``roles`` says which a job calls, for the run's keys;
    ``provider`` the agent's choice, the judge's for controls alone whose
    judge has its own: the run's one provider then.
    ``served_by``: on OpenRouter, the serving providers each model field
    pins, ``{model|simulator|judge: [slug, ...]}``, checked as ``--served-by``
    is and compiled into it for each job that calls that model, by the name
    the run sends it as. ``reasoning``: each model field's level
    (``{model|simulator|judge: level}``), compiled into ``--reasoning`` the
    same way, for each job whose agent or benchmark sets none of its own;
    ``own_reasoning`` says, by field, what does when every job's does.

    A suite's recipe (``runner.suites``) is compiled into its runs (``_suite``).
    ``set_entries``: by name, a task set as it will be made (a suite's, at
    Run), read in place of its file. ``suite``, in a suite's run's recipe:
    {key, version, label, tasks, digest, set_hash}, compiled into ``--suite`` and, beside
    ``--set``, ``--set-hash``."""
    d = defs or _all()
    suite = suites.find(str(recipe.get("benchmark") or ""))
    if suite:
        return _suite(recipe, suite, d, docker_unusable=docker_unusable, boat_unusable=boat_unusable,
                      boat_size_problem=boat_size_problem, unpriced=unpriced)
    errors, notes = [], []
    # each problem once; shown: the step already says it elsewhere, so only Review lists it; field: the input it is about; unset: nothing is
    # chosen yet, which the Model step does not say before its field is used
    def add(step, message, shown=False, field=None, unset=False):
        if not any(e["step"] == STEP[step] and e["message"] == message for e in errors):
            errors.append({"step": STEP[step], "message": message, **({"shown": True} if shown else {}), **({"field": field} if field else {}), **({"unset": True} if unset else {})})
    out = {"errors": errors, "notes": notes, "review": [], "jobs": [], "confirm": "", "script": "", "parts": [], "model": "",
           "served_models": {}, "own_reasoning": {}, "roles": {}, "provider": ""}
    name = str(recipe.get("name") or "")
    if not _NAME.match(name):
        add("limits", "The recipe's name may hold letters, digits, dots, dashes and underscores.")
    # the benchmark by key (its default version) or key@version
    b = definitions.find(d["benchmark"], str(recipe.get("benchmark") or "")) if recipe.get("benchmark") else None
    if b is None:
        add("benchmark", "Choose a benchmark of the standard.")
        return out
    # its own agents are the benchmark's, whatever its version: they keep its plain name
    base, b = b, dict(b, label=definitions.title(b))
    recipe = with_own_agents(recipe, base)
    # one dataset or several (``datasets``; or one, ``dataset``): each its own jobs
    wanted = recipe.get("datasets") if isinstance(recipe.get("datasets"), list) else ([recipe["dataset"]] if recipe.get("dataset") else [])
    wanted = list(dict.fromkeys(str(x) for x in wanted if isinstance(x, str)))
    dss = [x for x in b["datasets"] if x["id"] in wanted]
    dss.sort(key=lambda x: wanted.index(x["id"]))
    unknown = [x for x in wanted if x not in {y["id"] for y in b["datasets"]}]
    # A run chooses one list from each dataset family, as the builder does.
    whole = {x["id"]: x.get("subset_of") or x["id"] for x in dss}
    twice = [x for x in dss if [whole[y["id"]] for y in dss].count(whole[x["id"]]) > 1]
    if twice:
        add("dataset", f"{' and '.join(x.get('label') or x['id'] for x in twice)} belong to the same dataset: choose one of them.")
    if not dss or unknown:
        add("dataset", f"Choose one or more of {b['label']}'s datasets" + (f" ({', '.join(unknown)} is not one)" if unknown else "") + ".")
    # a chosen dataset's task set (``task_sets``: {dataset: NAME}), run in place of all its tasks; a recipe from
    # before sets were frozen may name one NAME@N
    set_of = {}                        # {dataset: {name, label, units, ids}}
    asked = recipe.get("task_sets") or {}
    if not isinstance(asked, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in asked.items()):
        add("dataset", "Task sets are a dataset with a set's name each.")
        asked = {}
    for ds_id, ref in asked.items():
        if ds_id not in {x["id"] for x in dss}:
            add("dataset", f"The task set {ref} is for {ds_id}, a dataset not chosen.")
            continue
        try:
            set_name, rev = sets.split_ref(ref)
        except sets.Refused as e:
            add("dataset", f"Task set {ref}: {e}.")
            continue
        try:
            if set_name in (set_entries or {}):
                entry = set_entries[set_name]
            elif not os.path.isfile(sets.path_of(b["key"], set_name)):
                add("dataset", f"{b['label']} has no task set {set_name}: choose another, or all of {ds_id}'s tasks.")
                continue
            else:
                entry = sets.load(b["key"], set_name)
        except sets.Refused as e:
            add("dataset", sets.plain(e, b["key"], set_name))
            continue
        try:
            got = sets.latest(entry, rev)
        except sets.Refused as e:
            add("dataset", f"Task set {ref}: {e}.")
            continue
        part = sets.parts(entry, got).get(ds_id)
        if part is None:
            add("dataset", f"The task set {sets.label_of(entry)} is cut from the dataset{'s' if len(sets.datasets_of(entry)) > 1 else ''} "
                           f"{', '.join(sets.datasets_of(entry))}, not {ds_id}.")
            continue
        set_of[ds_id] = {"name": set_name, "label": sets.label_of(entry), "units": len(part), "ids": set(part)}
    # a chosen dataset's plan started on some of it (``start_with``: {dataset: [ID, ...], the tasks the page ticked, or
    # from a recipe before it, N or set:NAME}): the rest run later
    start_of = {}                      # {dataset: {"value": the --start-with word, "units": N, "label": what Review says}}
    asked = recipe.get("start_with") or {}
    if not isinstance(asked, dict) or not all(isinstance(k, str) and (isinstance(v, str) or isinstance(v, list) and all(isinstance(i, str) for i in v))
                                              for k, v in asked.items()):
        add("dataset", "Start with is a dataset with its tasks each.")
        asked = {}
    for ds_id, given in asked.items():
        if ds_id not in {x["id"] for x in dss}:
            add("dataset", f"Start with {'its tasks' if isinstance(given, list) else given} is for {ds_id}, a dataset not chosen.")
            continue
        if isinstance(given, list):
            # the tasks ticked, given inline: ids:A,B,... (an id with a comma or a space cannot be)
            ids = list(dict.fromkeys(given))
            if not ids:
                add("dataset", "Start with: tick at least one task, or start with all of it.")
            elif any(not i or "," in i or i != i.strip() for i in ids):
                add("dataset", "Start with: an id holding a comma or a space cannot be ticked here; give the tasks in a file.")
            elif ds_id in set_of and set(ids) - set_of[ds_id]["ids"]:
                add("dataset", f"Start with: {len(set(ids) - set_of[ds_id]['ids'])} of the tasks ticked are not in the task set "
                               f"{set_of[ds_id]['label']}.")
            else:
                start_of[ds_id] = {"value": "ids:" + ",".join(ids), "units": len(ids), "label": "the tasks ticked"}
            continue
        if given.isdigit():
            if int(given) < 1:
                add("dataset", "Start with a number of tasks of at least 1.")
                continue
            start_of[ds_id] = {"value": given, "units": int(given), "label": f"the first {int(given)}"}
            continue
        if not given.startswith("set:"):
            add("dataset", "Start with all of the tasks, a number of them, or a task set.")
            continue
        try:
            set_name, rev = sets.split_ref(given[4:])
        except sets.Refused as e:
            add("dataset", f"Start with {given[4:]}: {e}.")
            continue
        try:
            if not os.path.isfile(sets.path_of(b["key"], set_name)):
                add("dataset", f"{b['label']} has no task set {set_name} to start with: choose another, or start with all.")
                continue
            entry = sets.load(b["key"], set_name)
        except sets.Refused as e:
            add("dataset", sets.plain(e, b["key"], set_name))
            continue
        try:
            got = sets.latest(entry, rev)
        except sets.Refused as e:
            add("dataset", f"Start with {given[4:]}: {e}.")
            continue
        part = sets.parts(entry, got).get(ds_id)
        if part is None:
            add("dataset", f"Start with: the task set {sets.label_of(entry)} is cut from the dataset{'s' if len(sets.datasets_of(entry)) > 1 else ''} "
                           f"{', '.join(sets.datasets_of(entry))}, not {ds_id}.")
            continue
        outside = set(part) - set_of[ds_id]["ids"] if ds_id in set_of else set()
        if outside:
            add("dataset", f"Start with: the task set {sets.label_of(entry)} names {len(outside)} of {ds_id}'s tasks outside "
                           f"the task set {set_of[ds_id]['label']}.")
            continue
        start_of[ds_id] = {"value": f"set:{set_name}", "units": len(part),
                           "label": f"task set {sets.label_of(entry)}"}
    side = "agent" if b["family"] == "agent" else "module"
    # A control the benchmark declares (nop, oracle) is a choice beside the agents or Modules: it runs
    # nothing as you and calls no model - a judged benchmark's judge only - so it asks for neither.
    # Several may be chosen: each is its own job of the one run, one after the other.
    backend = definitions.names.backend(recipe.get("backend") or "local")
    if backend not in BACKENDS:
        add("where", "The backend is local processes, a container or Boat.")
        backend = "local"
    what = "an agent" if side == "agent" else f"a {_bench_page(b)['kind'] or 'Module'}"
    refs = chosen_of(recipe)
    if not refs:
        add("agent", f"Choose how {b['label']} runs: " + ("as published, " if b.get("setups") else "") + f"with {what}, or a check.")
    several = len(refs) > 1
    picks = []                         # [{o, control, given, opts}]
    listed = []                        # the picks as Review lists them, with a procedure whose model is not yet one it runs
    provider_ = recipe.get("provider") if recipe.get("provider") in PROVIDERS else ""
    for ref in refs:
        control = ref in definitions.CONTROLS
        given, opts = {}, {}
        if ref == "model":
            add("agent", "Use the selected benchmark version's procedure, then choose the model on the Model step.")
            continue
        own = definitions.own_agent(base, ref) if ":" in ref else None
        if ":" in ref and own is None:
            other = definitions.find(definitions.benchmark_agents(d["benchmark"]), ref)
            add("agent", f"{other['label']} cannot run {base['label']}: " + "; ".join(match.fit(b, other)) + "." if other
                else f"Choose an agent for {base['label']}: {ref} is not one of its own.")
            continue
        if ref == "original" or own:
            orig = (b.get("setups") or {}).get("original") or {}
            at = len(listed)                   # its Review row: only a procedure the benchmark has waits for its model
            if orig or own:
                listed.append({"control": False, "setup": True, "agent": own})
            picked = str(recipe.get("model") or "").strip()
            if not picked:
                add("model", "Choose a model.", unset=True)
                continue
            method = "model" if recipe.get("model_choice", "any") != "paper" and "model" in (b.get("setups") or {}) else "original"
            if method == "original":
                picked = definitions.upstream_name(orig, picked, provider_)
            if own and method == "original" and picked not in own["models"]:
                add("model", f"{own['label']} is published with {', '.join(own['models'])}: choose one of them"
                    + (", or Any of your choice for another." if "model" in (b.get("setups") or {}) else "."))
                continue
            o, why_not = definitions.setup(b, method, picked, provider_, own["start"]["driver"]["agent"] if own else "")
            if o is None:
                add("model" if orig else "agent", why_not[0].upper() + why_not[1:] + ".")
                continue
            picks.append({"o": o, "control": False, "setup": True, "given": {}, "opts": {}, "model": picked or o["asked"], "agent": own})
            listed[at:] = [picks[-1]]
            continue
        if control:
            o = definitions.control(b, ref)
            if o is None:
                add("agent", f"{b['label']} declares no {ref} control.")
                continue
        else:
            o = definitions.find(d[side], ref)
            if o is None:
                add("agent", f"Choose {what} for {b['label']}: {ref} is not one.")
                continue
            o = dict(o, label=definitions.title(o))
            why = match.fit(b, o)
            if why:
                add("agent", f"{o['label']} cannot run {b['label']}: " + "; ".join(why) + ".")
            given = options_for(recipe, ref, several)
            if not isinstance(given, dict) or not all(isinstance(v, str) for v in given.values()):
                add("agent", "Options are names with a word each.")
                given = {}
            given = {k: v for k, v in given.items() if k not in (b.get("agent_options") or {})}    # the benchmark's own, shown fixed
            opts, bad = definitions.agent_options_of(b, o, given)
            for why_not in bad:
                add("agent", f"{o['label']}: " + why_not)
        picks.append({"o": o, "control": control, "given": given, "opts": opts})
        listed.append(picks[-1])
    # the benchmark's own options (``bench_options``), each on the datasets it applies to; what the chosen
    # values need: embedding and reranker models through the run's relay, the machine's programs
    chosen_opts = recipe.get("bench_options") or {}
    if not isinstance(chosen_opts, dict) or not all(isinstance(v, str) for v in chosen_opts.values()):
        add("dataset", "The benchmark's options are names with a word each.")
        chosen_opts = {}
    lb = (b.get("leaderboard") or {}) if recipe.get("model_choice") == "leaderboard" else {}
    for k, v in (lb.get("bench_options") or {}).items():
        if chosen_opts.get(k, v) != v:
            add("dataset", f"Like the leaderboard sets {(b.get('options') or {})[k].get('label') or k.replace('_', ' ')} to {v}: choose Any of your choice for {chosen_opts[k]}.")
    chosen_opts = {**(lb.get("bench_options") or {}), **chosen_opts}
    if definitions.own_agents(b):                  # the agent is each pick's own, never the recipe's
        chosen_opts.pop("agent", None)
    agent_of = lambda p: {"agent": p["agent"]["start"]["driver"]["agent"]} if p.get("agent") else {}
    per_ds, per_scope, needs = {}, {}, {"embeddings": [], "reranker": [], "host": []}
    # each participant's scope and kind: an option an agent's run alone takes (setups: agent) is an agent's
    scopes = list(dict.fromkeys((p["o"]["key"], None, agent_of(p).get("agent")) if p.get("setup") else ("yours", p["o"].get("_kind"), None)
                                for p in picks)) or [("yours", None, None)]
    for x in dss:
        # Original's retrievers have machine requirements too; collect the
        # options of every participant that the compiled commands will run.
        # a participant's values may differ from another's (an option's own default for an agent or a Module):
        # what they need is each one's
        vals, bad, per_scope[x["id"]] = {}, [], []
        for scope, kind, agent in scopes:
            chosen, problems = definitions.bench_options_of(b, x["id"], dict(chosen_opts, **({"agent": agent} if agent else {})), scope, kind=kind)
            vals.update(chosen)
            per_scope[x["id"]].append(((scope, kind, agent), chosen))
            bad.extend(problems)
            n = definitions.option_needs(b, chosen)
            for k in needs:
                needs[k] += [m for m in n[k] if m not in needs[k]]
        for why_not in dict.fromkeys(bad):
            add("dataset", why_not[0].upper() + why_not[1:] + ".")
        if len({a for _, _, a in scopes if a}) > 1:
            vals["agent"] = None                   # several of its own agents: a default by agent is each one's
        per_ds[x["id"]] = vals
    for m in needs["embeddings"]:
        why = providers.embedding_problem(m, recipe.get("provider") or "openai")
        if why:
            add("model", why)
    for p in picks:
        if p["o"].get("backends") and backend not in p["o"]["backends"]:
            add("where", f"{p['o']['label']} runs on the {' or '.join(p['o']['backends'])} backend alone: choose it.")
    agents_local = [p["o"]["label"] for p in picks if side == "agent" and not p["control"] and not p.get("setup") and backend == "local"]
    if agents_local and recipe.get("unsandboxed") is not True:
        add("where", f"{', '.join(agents_local)} would run as you, not sandboxed: tick Run it as me"
            + ("; a container cannot start its VMs." if definitions.boots_vms(b) else ", or choose Docker."), field="unsandboxed")
    only_controls = bool(picks) and all(p["control"] for p in picks)
    needs_model = any(not p["control"] for p in picks)
    model_choice = recipe.get("model_choice", "any")
    if model_choice not in ("paper", "leaderboard", "any"):
        add("model", "Choose Like the paper, Like the leaderboard or Any of your choice.")
    if model_choice == "leaderboard" and not b.get("leaderboard"):
        add("model", f"{b['label']} declares no leaderboard; choose Like the paper or Any of your choice.")
    orig = (b.get("setups") or {}).get("original") or {}
    ds_judges = [j_ for x in dss or [{}] if (j_ := definitions.judge_of(b, x))]      # each dataset's official one
    official = {"judge": ", ".join(dict.fromkeys(j_["model"] for j_ in ds_judges)), "simulator": (b.get("simulator") or {}).get("model", "")}
    fixed = {**official, **{k: lb[k] for k in ("judge", "simulator") if lb.get(k)}}
    if model_choice == "paper" and needs_model and orig.get("comparable") == []:
        add("model", "Paper models unavailable; choose Any of your choice.")
    elif model_choice == "paper" and needs_model and not orig.get("models") and not any(official.values()):
        add("model", "No paper models are listed for this benchmark; choose Any of your choice.")
    elif model_choice == "paper" and needs_model and orig.get("models"):
        if recipe.get("model") not in definitions.paper_models(orig):
            add("model", "Choose one of the paper's listed models, or Any of your choice for another of the original's.")
        elif provider_ not in orig.get("providers", {}):
            add("model", "The paper's models are not listed for this provider.")
    provider = recipe.get("provider")
    if provider not in PROVIDERS:
        add("model", CHOOSE_PROVIDER)
    # the judge's and the user simulator's own providers, by role; one not named, or the agent's, is the agent's
    agent_choice = providers.choice(str(provider or ""), str(recipe.get("endpoint") or ""))
    role_choice: Dict[str, str] = {}
    for role_ in ("judge", "simulator"):
        c_ = str(recipe.get(role_ + "_provider") or "")
        if c_ and c_ != agent_choice:
            if providers.split(c_)[0] in PROVIDERS:
                role_choice[role_] = c_
            else:
                add("model", f"Choose the {SERVED_LABEL[role_]}'s provider: Same as agent, or one of the providers.")
    judge_model = str(recipe.get("judge_model") or "").strip()
    # the judge the run asks: the official one, or an experiment judge whose model the recipe names
    judges = bool((b.get("score") or {}).get("judge") or (judge_model and (b.get("score") or {}).get("experiment_judge")))
    # controls alone call no model of the agent's: a judge on a provider of its own is then the run's one provider,
    # and the agent's key is neither asked nor handed (execute.providers_problem, Plan)
    if only_controls and judges and "judge" in role_choice and not needs["embeddings"] and not needs["reranker"]:
        agent_choice = role_choice.pop("judge")
        provider = provider_ = providers.split(agent_choice)[0]
    out["provider"] = agent_choice
    prov = lambda role: providers.split(role_choice[role])[0] if role in role_choice else provider_
    # what each part asks of the provider, as the builder reads it (command-builder-core.js, consumersOf): an agent its
    # apis, a setup its own (chat by default); a judged benchmark's judge chat
    for pk in picks if provider in PROVIDERS else ():
        apis = None if pk["control"] else (pk["o"].get("model") or {}).get("apis") or ["chat"]
        if apis and provider not in providers.offered(apis):
            add("model", f"{providers.label(provider)} does not serve what {pk['o']['label']} speaks: choose another provider.")
    for role_, used_ in (("judge", judges), ("simulator", bool(b.get("simulator")) and any(not p["control"] for p in picks))):
        on_ = prov(role_)
        if on_ in PROVIDERS and used_ and on_ not in providers.offered(["chat"]):
            add("model", f"{providers.label(role_choice.get(role_, on_))} does not serve what {b['label']}'s {SERVED_LABEL[role_]} speaks: choose another provider.")
    model = str(recipe.get("model") or "").strip()
    if not _MODEL.match(model) and (needs_model or model):
        add("model", "Choose a model or enter its ID.", unset=not model)
    if model_choice == "paper" and model in orig.get("models", []) and provider_ in orig.get("providers", {}):
        model = definitions.setup_model(orig, model, provider_)
    # each unit tried K times (the upstream's --num-trials: pass^k); the user simulator's and the judge's models
    repeat = _int(recipe.get("repeat") or lb.get("repeat") or 1, 1, 32)
    if repeat is None:
        add("limits", "Attempts per unit: a whole number from 1 to 32.")
        repeat = 1
    if lb and repeat < lb.get("repeat", 1):
        add("limits", f"Like the leaderboard runs each {(b.get('units') or {}).get('noun', 'unit')} at least {lb['repeat']} times.")
    # each attempt run again up to N times when it ends in a failure a further try may mend (runner.retries)
    # empty: the upstream's own retries (limits.retries), as the run takes them without --retries
    own_retries = (b.get("limits") or {}).get("retries", 0)
    retries = own_retries if recipe.get("retries") in (None, "") else _int(recipe.get("retries"), 0, MAX_RETRIES)
    if retries is None:
        add("limits", f"Retries after an error: a whole number from 0 to {MAX_RETRIES}.")
        retries = own_retries
    sim_model = str(recipe.get("simulator_model") or "").strip()
    like = {"paper": "Like the paper", "leaderboard": "Like the leaderboard"}.get(model_choice)
    spec = {"judge": (b.get("score") or {}).get("judge"), "simulator": b.get("simulator")}
    for what, role, m in (("the user simulator's", "simulator", sim_model), ("the judge's", "judge", judge_model)):
        if m and not _MODEL.match(m):
            add("model", f"Enter {what} model as the provider lists it, or leave it empty for its official one.")
        elif m and like and any(m not in (x, providers.served_as(x, prov(role)), providers.official_as({"model": x, **({} if lb.get(role) else s_ or {})}, prov(role)))
                                for x, s_ in ([(j_["model"], j_) for j_ in ds_judges] if role == "judge" and not lb.get("judge") and ds_judges
                                              else [(fixed[role], spec[role])])):
            add("model", f"{like} uses {what} model {fixed[role]}: choose Any of your choice for {m}.")
    if ((b.get("score") or {}).get("judge") or {}).get("retired") and not judge_model and not like:
        add("model", f"{b['label']}'s official judge, {official['judge']}, is retired: enter a model for the judge.")
    # the leaderboard's own models, as the run's provider spells them; the official ones stay the run's default
    sim_model = providers.served_as(lb["simulator"], prov("simulator")) if lb.get("simulator") else sim_model
    judge_model = providers.served_as(lb["judge"], prov("judge")) if lb.get("judge") else judge_model
    # served_by is {model|simulator|judge: [slug, ...]}; an empty list pins nothing
    roles = {"model": "the model", "simulator": "the user simulator's model", "judge": "the judge's model"}
    pins = recipe.get("served_by")
    served: Dict[str, List[str]] = {}
    if pins not in (None, {}):
        if not isinstance(pins, dict) or any(k not in roles for k in pins):
            add("model", "Served by names the serving providers of the model, the user simulator's or the judge's.")
        else:
            served = {k: v for k, v in pins.items() if v not in (None, [], "")}
            for problem in relay.serving_problems({roles[k]: v for k, v in served.items()}):
                add("model", "Served by " + problem + ".")
            if any(prov(r) != "openrouter" for r in served):
                add("model", "Served by needs OpenRouter, the provider that routes a model to several: choose it, or leave Served by empty.")
    # reasoning is {model|simulator|judge: level}, one of the levels the builder asked the model for (relay.LEVELS)
    asked_levels = recipe.get("reasoning")
    levels: Dict[str, str] = {}
    if asked_levels not in (None, {}):
        if not isinstance(asked_levels, dict) or any(k not in roles or v not in (None, "", *relay.LEVELS) for k, v in asked_levels.items()):
            add("model", f"Reasoning is a level for the model, the user simulator's or the judge's: {', '.join(relay.LEVELS)}.")
        else:
            levels = {k: v for k, v in asked_levels.items() if v}
    cap = recipe.get("max_usd")
    if cap in ("", None):
        cap = None
    elif isinstance(cap, bool) or not isinstance(cap, (int, float)) or not 0 < cap < float("inf"):
        add("limits", "The spending cap is an amount in USD above zero, or empty for none.")
        cap = None
    noun = (b.get("units") or {}).get("noun", "unit")
    per_unit = recipe.get("max_usd_per_unit")
    if per_unit in ("", None):
        per_unit = None
    elif isinstance(per_unit, bool) or not isinstance(per_unit, (int, float)) or not 0 < per_unit < float("inf"):
        add("limits", f"The spending cap per {noun} is an amount in USD above zero, or empty for none.")
        per_unit = None
    elif per_unit < 1e-6:                                     # what the command line can say: a millionth of a dollar
        add("limits", f"The spending cap per {noun} is too small.")
        per_unit = None
    # minutes here, seconds on the command
    forced: Dict[str, float] = {}
    given_t = recipe.get("timeouts") if isinstance(recipe.get("timeouts"), dict) else {}
    for k, v in given_t.items():
        if v in ("", None):
            continue
        if k not in run.TIMEOUT_PHASES or isinstance(v, bool) or not isinstance(v, (int, float)) \
                or not 0 < round(v * 60, 1) <= run.MAX_TIMEOUT_SECONDS:
            add("limits", f"A time limit is a number of minutes above zero, at most {run.MAX_TIMEOUT_SECONDS // 60}, or empty for the default.")
            continue
        forced[k] = round(v * 60, 1)
    calls = recipe.get("max_calls")
    if calls in ("", None):
        calls = None
    elif _int(calls, 1, 1000000) is None:
        add("limits", "Model calls per unit: a whole number of at least 1, or empty for no cap.")
        calls = None
    keep = recipe.get("exchanges")              # what each unit's relay keeps of its agent's calls (run --exchanges)
    if keep in ("", None):
        keep = exchanges.DEFAULT
    elif keep not in exchanges.MODES:
        add("limits", "Model exchanges: whole, text or off, or empty for whole.")
        keep = exchanges.DEFAULT
    keep_mb = recipe.get("exchanges_max_mb")
    if keep_mb in ("", None):
        keep_mb = exchanges.MAX_MB
    elif _int(keep_mb, 1) is None:
        add("limits", f"Model exchanges per unit: a whole number of MB, at least 1, or empty for {exchanges.MAX_MB}.")
        keep_mb = exchanges.MAX_MB
    turns = recipe.get("turns")
    if turns in ("", None) or "agent.conversation/v1" not in (b.get("needs") or []):     # only a conversation has turns
        turns = None
    elif _int(turns, 1, 100000) is None:
        add("limits", "Turns per conversation: a whole number of at least 1, or empty for the default.")
        turns = None
    limit = recipe.get("limit")
    if limit not in ("", None) and _int(limit, 1) is None:
        # the noun of the field's own label (command-builder.js, unitsOf): Original's when it alone runs, an own agent counted as it
        alone = refs and {"original" if ref == "original" or (":" in ref and definitions.own_agent(base, ref)) else ref for ref in refs} == {"original"}
        units = (((b.get("setups") or {}).get("original") or {}).get("units") if alone else None) or b.get("units") or {}
        add("limits", f"Number of {units.get('nouns', 'units')}: a whole number of at least 1, or empty for all.", field="limit")
    # the tasks ticked, against the plan a lower number or another option left: read from the listing the task
    # picker made (its definition is ``base``, the label not yet the title), and only when it is in the cache, so
    # compiling starts nothing; ids pasted where no listing is cached are checked by the run at its start
    for ds_id, start in start_of.items():
        given = (recipe.get("start_with") or {}).get(ds_id)
        if not isinstance(given, list) or listing.state(base, ds_id, chosen_opts)["state"] != "cached":
            continue
        plan = listing.find(base, ds_id, chosen_opts, size=None, within=set_of.get(ds_id, {}).get("ids"),
                            limit=limit if isinstance(limit, int) else None)
        start["planned"] = plan["total"]
        dropped = [i for i in given if i not in {t["id"] for t in plan["tasks"]}]
        if dropped:
            errors.append({"step": STEP["dataset"], "dataset": ds_id, "dropped": dropped,
                           "message": "Start with: tasks outside the current plan: " + ", ".join(dropped) + "."})
    # empty: one at a time; on Boat, as many as the account runs at once (the run caps it to that, boat.slots)
    conc = _int(recipe.get("concurrency") or (MAX_CONCURRENT if backend == "boat" else 1), 1, MAX_CONCURRENT)
    if conc is None:
        add("limits", f"Units at a time: a whole number from 1 to {MAX_CONCURRENT}.")
    targets, why_not = where_of(recipe.get("where", "local"))
    if why_not:
        add("where", why_not)
    elif start_of and len(targets) > 1:
        add("where", "A run started on some of its plan runs on one machine: choose one, or start with all.")
    elif backend == "container" and "local" in targets and docker_unusable is not None:
        why = docker_unusable()
        if why:
            add("where", f"The container backend cannot run on this machine: {why}. Choose local processes, or a host with Docker or Podman.")
    elif backend == "boat" and targets != ["local"]:
        add("where", "Hosts and Boat sandboxes do not mix: choose Hosts, or Sandboxes alone.")
    elif backend == "boat" and boat_unusable is not None and (why := boat_unusable(True)):
        add("where", f"Boat cannot run: {why}.", shown=not boat.key())
    elif backend == "boat" and boat_size_problem is not None and str(recipe.get("boat_size") or boat.SIZE) in boat.SIZES:
        why = boat_size_problem(str(recipe.get("boat_size") or boat.SIZE))
        if why:
            add("where", f"Boat cannot start a {recipe.get('boat_size') or boat.SIZE} VM on this account: {why}. Choose another size.")
    boat_size = str(recipe.get("boat_size") or boat.SIZE)
    if backend == "boat" and boat_size not in boat.SIZES:
        add("where", f"Choose a Boat size: {', '.join(boat.SIZES)}.")
        boat_size = boat.SIZE
    # a benchmark whose units boot a VM of their own (OSWorld's guest): the VM starts on the machine the
    # driver runs on, which a container cannot do, and on Boat inside a VM big enough to hold it
    if b and definitions.boots_vms(b) and backend == "container":
        add("where", f"{b['label']} starts each unit's VM on the machine: choose local processes.")
    guest = max([definitions.vm_memory_gb(b, v) for v in per_ds.values()] or [0])
    if backend == "boat" and not boat.fits(boat_size, guest):
        add("where", f"A {boat.SIZES[boat_size]['label']} VM is too small for {b['label']}, whose units boot a {guest:g} GB VM: choose a larger size.")
    # on Boat each unit's agent or Module runs in its VM (run.Run refuses the rest): a setup or a check runs
    # on a machine, and the computer port's socket is on this one, out of a VM's reach
    # A benchmark booting VMs of its own runs each unit whole in a VM (boat_units), with a relay container in each VM
    computer = run.computer_port(b)
    whole = definitions.boots_vms(b)
    elsewhere = [definitions.setup_label(b, "original") if p.get("setup") else p["o"]["label"] for p in picks
                 if not whole and (p["control"] or p.get("setup") or (computer and side == "agent"))]
    if backend == "boat" and elsewhere:
        add("where", f"{', '.join(elsewhere)} cannot run in a Boat VM: choose Hosts.")
    # a job that calls no model (a control of a benchmark with no judge) spends nothing and takes no share
    spends = lambda p: not (p["control"] and not judges and not needs["embeddings"] and not needs["reranker"])
    paying = len(dss) * sum(1 for p in picks if spends(p)) * len(targets or [None])
    share = None
    if cap is not None and paying:
        share = math.floor(cap / paying * 1e6) / 1e6          # never more than the cap in all
        if not share:
            add("limits", "The spending cap is too small" + (f" to share over {paying} jobs." if paying > 1 else "."))
    if not paying:
        per_unit = None                                       # no job calls a model: nothing to cap
    if (share or per_unit) and unpriced is not None:
        # the models each job names as it sends them, read where its run reads them (ledger.models): each
        # dataset with each choice, the dataset's own embeddings
        sim = b.get("simulator")
        called = [m for x in dss for judge in [definitions.judge_of(b, x)] for p in picks for m in ledger.models(
            p["o"], None if p["control"] else (p["o"].get("sent") or p.get("model")) if p.get("setup") else model,
            (judge_model or providers.official_as(judge, prov("judge"))) if judge else judge_model if judges else None,
            (sim_model or providers.official_as(sim, prov("simulator"))) if sim else None,
            providers.served_as((definitions.option_needs(b, per_ds[x["id"]])["embeddings"] or [""])[0], provider), control=p["control"])]
        called += [providers.served_as(m, provider) for m in needs["reranker"]]
        missing = unpriced([m for m in dict.fromkeys(called) if isinstance(m, str) and m])
        if missing:
            add("limits", f"A spending cap needs a price for {', '.join(missing)}: update the price list in Settings, or set a price there.")
    try:
        for t in targets:
            limits.of(t)
    except ValueError as e:
        add("where", f"{e}: fix it in Settings.")
    sim_def = b.get("simulator")

    def sent_of(d: dict, p: dict) -> Dict[str, Optional[str]]:
        """Each model field's model as the job of ``p`` on dataset ``d`` sends it; None where it has none (a control has no model of its own)."""
        return {"model": None if p["control"] else (p["o"].get("sent") or p.get("model")) if p.get("setup") else model,
                "judge": (judge_model or providers.official_as(judge_def, prov("judge"))) if (judge_def := definitions.judge_of(b, d)) else judge_model if judges else None,
                "simulator": (sim_model or providers.official_as(sim_def, prov("simulator"))) if sim_def else None}

    def called_of(d: dict, p: dict) -> List[str]:
        s = sent_of(d, p)
        return ledger.models(p["o"], s["model"], s["judge"], s["simulator"], None, control=p["control"])

    # the pins by model, as the run sends each: a field's pin is its model's, on every job that calls that model
    # (a control's judge job too, when the judge's model is the one the model field pinned)
    by_model: Dict[str, List[str]] = {}
    for d, p in [(d, p) for d in dss for p in picks]:
        for role, slugs in served.items():
            m = sent_of(d, p).get(role)
            if not m:
                continue
            if m in by_model and by_model[m] != list(slugs):
                add("model", f"Served by pins {m} twice, with different providers: give its fields the same ones.")
            by_model[m] = list(slugs)
            # the pin goes with the name: a field on another provider calling the same model would take it there too
            if any(sent_of(d, p).get(r) == m and role_choice.get(r, agent_choice) != role_choice.get(role, agent_choice) for r in roles):
                add("model", f"Served by: {m} is called on two providers, so a pin would reach both: leave it empty, or give both fields one provider.")
    # each field's model as the run sends it, for the builder to ask its providers under that name
    out["served_models"] = {role: next((m for d in dss or [{}] for p in sorted(picks, key=lambda q: q["control"]) if _MODEL.match((m := sent_of(d, p)[role]) or "")), None)
                            for role in roles}

    def options_for_pick(d: dict, p: dict) -> dict:
        """The benchmark's options for this dataset and this pick: a setup's own, or those of the port."""
        return definitions.bench_options_of(b, d["id"], dict(chosen_opts, **agent_of(p)), p["o"]["key"] if p.get("setup") else "yours",
                                            kind=None if p.get("setup") else p["o"].get("_kind"))[0]

    def own_reasoning(d: dict, p: dict) -> Dict[str, str]:
        """The fields whose reasoning job (d, p) leaves to its agent or its benchmark, and what they set: an agent's
        ``reasoning_effort``, a setup's ``agent_reasoning_effort`` and the simulator's ``user_reasoning_effort``."""
        bench = options_for_pick(d, p)
        own = {"model": bench.get("agent_reasoning_effort") if p.get("setup") else p["opts"].get("reasoning_effort"),
               "simulator": bench.get("user_reasoning_effort")}
        return {r: v for r, v in own.items() if v and v != "default" and sent_of(d, p).get(r)}

    def reasoned(d: dict, p: dict) -> Dict[str, str]:
        """The --reasoning of one job: each field's level, by the model it sends, where no one sets its own."""
        own = own_reasoning(d, p)
        return {sent_of(d, p)[r]: v for r, v in levels.items() if sent_of(d, p).get(r) and r not in own}
    for ds_ in dss:
        for pick_ in picks:
            mine_, set_ = own_reasoning(ds_, pick_), {}
            for role_, level_ in levels.items():
                model_ = sent_of(ds_, pick_).get(role_)
                if not model_ or role_ in mine_:
                    continue
                if set_.get(model_, level_) != level_:
                    add("model", f"Reasoning sets {model_} twice, at different levels: give its fields the same one.")
                if any(sent_of(ds_, pick_)[o] == model_ for o in mine_):
                    add("model", f"{model_} reasons as {pick_['o']['label']} sets it: give the {SERVED_LABEL[role_]} another model, or leave its reasoning at the default.")
                set_[model_] = level_
    # by field, what sets its reasoning in place of the recipe when every job that calls it does: the builder greys its select
    for role_ in roles:
        owned_ = [own_reasoning(ds_, pick_).get(role_) for ds_ in dss for pick_ in picks if sent_of(ds_, pick_).get(role_)]
        if owned_ and all(owned_):
            out["own_reasoning"][role_] = sorted(set(owned_))

    def pinned(d: dict, p: dict) -> Dict[str, List[str]]:
        """The --served-by of one job: the pins of the models it calls."""
        called = called_of(d, p)
        return {m: s for m, s in by_model.items() if m in called}
    if served and not errors:
        everything = {m for d in dss for p in picks for m in called_of(d, p)}
        for role in served:
            if not {sent_of(d, p)[role] for d in dss for p in picks} & everything:
                add("model", f"Served by: no job of this recipe calls {roles[role]}; leave it empty.")
    # the roles whose own provider a job calls: their keys are the run's too (execution.Plan.roles)
    out["roles"] = {r: c for r, c in role_choice.items()
                    if (judges if r == "judge" else bool(b.get("simulator")) and any(not p["control"] for p in picks))}
    nouns = bench_nouns = (b.get("units") or {}).get("nouns", "units")   # a dataset's count is always the benchmark's
    if picks and all(p.get("setup") for p in picks):          # only setups: a unit is theirs (a conversation)
        nouns = picks[0]["o"]["units"]["nouns"]
    each = [None if picks and all(p.get("setup") for p in picks) else (set_of[x["id"]]["units"] if x["id"] in set_of else x.get("units"))
            for x in dss]   # a setup's count is not the dataset's; a task set's is its own
    total = sum(each) if all(each) else None
    n = sum(min(limit, t) for t in each) if isinstance(limit, int) and total else (limit or total)
    of = len(targets)
    # a plan started on some of it: what it plans and what it starts with, by dataset
    planned_of = {x["id"]: min(limit, e) if isinstance(limit, int) and e else (limit if isinstance(limit, int) else e)
                  for x, e in zip(dss, each)}
    planned_of.update({ds_id: s["planned"] for ds_id, s in start_of.items() if "planned" in s})
    planned = sum(planned_of.values()) if all(planned_of.values()) else None
    for ds_id, s in list(start_of.items()):
        if planned_of.get(ds_id) and s["units"] > planned_of[ds_id]:
            add("dataset", f"Start with {s['units']} {nouns}: {ds_id} plans {planned_of[ds_id]}.")
            del start_of[ds_id]                # Review lists the plan, not a start bigger than it
    starts = [start_of.get(x["id"], {}).get("units", planned_of[x["id"]]) for x in dss]
    begin = sum(starts) if all(starts) else None
    many = len(dss) > 1
    pairs = [(x, p) for x in dss for p in picks]

    def word_of(d: dict, p: dict) -> str:
        return "-".join(([d["id"]] if many else []) + ([definitions.job_word(p.get("agent") or p["o"])] if several else []))

    def launch_of(d: dict, p: dict) -> str:
        return "-".join(filter(None, [name, word_of(d, p)]))

    def job_of(d: dict, p: dict, index: int) -> str:
        return f"{launch_of(d, p)}-shard-{index}of{of}" if of > 1 else launch_of(d, p)

    in_suite = suite_mark or {}                  # a suite's own compile alone marks a run (``_suite``): a recipe's ``suite`` field is never read

    def command_for(d: dict, p: dict, index: int) -> str:
        o, control, given = p["o"], p["control"], p["given"]
        m = p["model"] if p.get("setup") else model
        words = ["nullius", "standard", "run", definitions.ref_of(b), o["_ref"], *(["--model", m] if m else []), "--provider", provider,
                 "--dataset", d["id"], *(["--set", set_of[d["id"]]["name"]] if d["id"] in set_of else []),
                 *(["--set-hash", str(in_suite["set_hash"])] if d["id"] in set_of and in_suite.get("set_hash") else []),
                 *(["--suite", in_suite["mark"]] if in_suite.get("mark") else []),
                 *(["--limit", str(limit)] if isinstance(limit, int) else []),
                 *(["--start-with", start_of[d["id"]]["value"]] if d["id"] in start_of else []), "-j", str(conc),
                 *[w for k, v in options_for_pick(d, p).items() for w in ("--bench-option", f"{k}={v}")],
                 *(["--attempts", str(repeat)] if repeat > 1 else []),
                 *(["--retries", str(retries)] if retries != own_retries else []),
                 *(["--max-usd", f"{share:.6f}".rstrip("0").rstrip(".")] if share and spends(p) else []),
                 *(["--max-usd-per-unit", f"{per_unit:.6f}".rstrip("0").rstrip(".")] if per_unit and spends(p) else []),
                 *[w for k, v in forced.items() for w in ("--timeout", f"{k}={v:g}")],
                 *(["--max-turns", str(turns)] if turns else []),
                 *(["--max-calls", str(calls)] if calls and spends(p) and o.get("_kind") != "module" else []),
                 *(["--exchanges", keep] if keep != exchanges.DEFAULT else []),
                 *(["--exchanges-max-mb", str(keep_mb)] if keep_mb != exchanges.MAX_MB else []),
                 *(["--simulator-model", sim_model] if sim_model and not p["control"] else []),
                 *(["--simulator-provider", out["roles"]["simulator"]] if "simulator" in out["roles"] and not p["control"] else []),
                 *(["--judge-model", judge_model] if judge_model else []),
                 *(["--judge-provider", out["roles"]["judge"]] if "judge" in out["roles"] else []),
                 "--name", job_of(d, p, index), *[w for k, v in given.items() for w in ("--option", f"{k}={v}")],
                 *(["--backend", backend] if backend != "local" else []),
                 *(["--boat-size", boat_size] if backend == "boat" and (whole or not control and not p.get("setup")) else []),
                 *(["--unsandboxed"] if side == "agent" and not control and not p.get("setup") and backend == "local" else []),
                 *(["--shard", f"{index}/{of}", "--launch", launch_of(d, p)] if of > 1 else []),
                 *limits.cli_words(limits.of(targets[index - 1])),
                 *[w for m_, slugs in pinned(d, p).items() for w in ("--served-by", f"{m_}={','.join(slugs)}")],
                 *[w for m_, v in reasoned(d, p).items() for w in ("--reasoning", f"{m_}={v}")], "--from-run"]
        if in_suite:                             # what the run is given, as Review showed it: its command is held to it (cli, --suite)
            out["bound"] = {"benchmark": definitions.ref_of(b), "other": o["_ref"], "model": m or "", "dataset": d["id"],
                            "limit": limit if isinstance(limit, int) else None, "backend": backend,
                            "max_usd": float(f"{share:.6f}") if share and spends(p) else None}
        return " ".join(shlex.quote(w) for w in words) + ' --jobs "${NULLIUS_JOBS:-jobs_standard}"'

    def script_for(d: dict, p: dict, command: str, index: int) -> str:
        return ("#!/usr/bin/env bash\n"
                f"# {b['label']} ({d.get('label') or d['id']}) with {p['o']['label']}, through the Nullius standard (docs/standard.md)"
                + (f": shard {index} of {of}.\n" if of > 1 else ".\n") +
                "# Uses installed nullius or --app PATH ($NULLIUS_STANDARD for an execution payload). The key and\n"
                "# endpoint come from the run's environment: OPENAI_API_KEY, and OPENAI_BASE_URL for an endpoint\n"
                "# other than the provider's own; a judge's or user simulator's own provider, NULLIUS_<ROLE>_API_KEY\n"
                "# and NULLIUS_<ROLE>_BASE_URL.\n"
                + _script(command))

    noun_one = (b.get("units") or {}).get("noun", "unit")
    if picks and all(p.get("setup") for p in picks):
        noun_one = picks[0]["o"]["units"]["noun"]

    def first_words(ds_id: str) -> str:
        """What a start runs first and what it leaves for later, in a sentence of Review."""
        m, whole = start_of[ds_id]["units"], planned_of.get(ds_id)
        rest = (whole - m) if whole else None
        ran = f"{m} {noun_one if m == 1 else nouns} {'runs' if m == 1 else 'run'} first ({start_of[ds_id]['label']})"
        if rest == 0:
            return ran + ", and nothing is left for later"
        left = "the rest stay" if rest is None else f"the other {rest} {'stays' if rest == 1 else 'stay'}"
        return f"{ran}; {left} planned, to run later from the job's page"

    def row(p: dict) -> list:
        o = p.get("o")
        if p["control"]:
            return [STEP["agent"], "Check", f"{o['label']} ({o['key']}) · {o['source']} · {o['from']}"]
        if p.get("agent"):
            return [STEP["agent"], "Participant", f"{p['agent']['label']} · {p['agent'].get('benchmark_label') or b['label']}'s own"]
        if p.get("setup"):                                                          # the version's own procedure
            return [STEP["agent"], "Participant", f"{b['label']} · its own procedure"]
        proven = ", ".join(f"{q} {r.get('passed', '')}".strip() for q, r in (o.get("proven") or {}).items() if q in b["needs"])
        return [STEP["agent"], "Agent" if side == "agent" else "Module", f"{o['label']} · {protocol(o)} · proven {proven}"]
    # an option's values by dataset and participant (per_scope), for a Review row per value
    scope_of = lambda p: (p["o"]["key"], None, agent_of(p).get("agent")) if p.get("setup") else ("yours", p["o"].get("_kind"), None)
    holds = lambda x, k, v: any(vals.get(k) == v for _, vals in per_scope[x["id"]])
    holders = lambda k, v: {sc for sv in per_scope.values() for sc, vals in sv if vals.get(k) == v}
    values_of = lambda k: {vals[k] for sv in per_scope.values() for _, vals in sv if k in vals}
    whose = lambda p: "its own procedure" if p.get("setup") else "checks" if p["control"] else p["o"]["label"]
    # Nothing in the run asks a model: no key is handed to it, and none need be set.
    keyless = only_controls and not judges and not needs["embeddings"] and not needs["reranker"]
    # a row for each step chosen, an error or not: Review lists them above the errors
    out["review"] = [[STEP["benchmark"], "Benchmark", b["label"] + (f" · needs {', '.join(b['needs'])}" if b["needs"] else "")],
                     [STEP["runner"], "Runner", "Nullius"],
                     *([[STEP["dataset"], "Datasets" if many else "Dataset",
                      ", ".join(f"{x.get('label') or x['id']}" + (f" · task set {set_of[x['id']]['label']}"
                                                                   + ("" if x["id"] in start_of else f" · {set_of[x['id']]['units']} {bench_nouns}")
                                                                   if x["id"] in set_of else f" · {x['units']} {bench_nouns}" if x.get("units") and x["id"] not in start_of else "")
                                # started on some of the plan: what runs first, and what stays for later
                                + (f" · {first_words(x['id'])}" if x["id"] in start_of else "") for x in dss)]] if dss else []),
                     *[[STEP["limits" if (b.get("options") or {})[k].get("limit") else "dataset" if (b.get("options") or {})[k].get("step") else "agent"], (b.get("options") or {})[k].get("label") or k.replace("_", " ").capitalize(),
                        _shown((b.get("options") or {})[k], v, next(vals for sv in per_scope.values() for _, vals in sv if vals.get(k) == v)) + ("" if k in chosen_opts else " (its default)")
                        + ("" if all(holds(x, k, v) for x in dss) else f" · {', '.join(x.get('label') or x['id'] for x in dss if holds(x, k, v))}")
                        + ("" if len(values_of(k)) == 1 else " · " + ", ".join(dict.fromkeys(whose(p) for p in picks if scope_of(p) in holders(k, v))))]
                       for k, v in dict.fromkeys((k, v) for sv in per_scope.values() for _, vals in sv for k, v in vals.items())     # a row per value: datasets and participants may differ
                       if (b.get("options") or {})[k].get("step") != "where" and not (k == "agent" and definitions.own_agents(b))
                       and not ((b.get("options") or {})[k].get("when") or {}).get("agent")
                       or "agent" in ((b.get("options") or {})[k].get("when") or {}) and any(      # one of its own agents' settings: that agent's
                           p.get("agent") and p["agent"]["start"]["driver"]["agent"] in b["options"][k]["when"]["agent"] for p in picks)],
                     *[row(p) for p in listed],
                     *[[STEP["agent"], "Options" + (f" of {p['o']['label']}" if several else ""),
                        ", ".join(f"{(p['o'].get('options') or {}).get(k, {}).get('label') or k.replace('_', ' ').capitalize()} {v}"
                                  + (f" ({b['label']}'s)" if k in (b.get("agent_options") or {}) else "" if k in p["given"] else " (its default)")
                                  for k, v in p["opts"].items())]
                       for p in picks if p["opts"]],
                     [STEP["model"], "Model", "none: a control calls no model" if keyless and all(p["control"] for p in listed)
                      else (f"{providers.label(agent_choice)} · " if provider in PROVIDERS else "")
                      + ((model or "not chosen") if not listed or any(not p["control"] for p in listed) else ", ".join(p["o"]["sent"] for p in picks if p.get("setup")) or "the judge only")
                      + (f" · user simulator {sim_model or (b.get('simulator') or {}).get('model')}" + (" (leaderboard)" if lb.get("simulator") else "" if sim_model else " (official)") if b.get("simulator") else "")
                      + (f" on {providers.label(out['roles']['simulator'])}" if "simulator" in out["roles"] else "")
                      + (f" · judge {judge_model or official['judge']}" + ("" if judge_model else " (official)") if (b.get("score") or {}).get("judge") else "")
                      + (f" · {b['score']['experiment_judge']['label']} {judge_model} (experiment)" if judges and not (b.get("score") or {}).get("judge") else "")
                      + (f" on {providers.label(out['roles']['judge'])}" if "judge" in out["roles"] else "")
                      + "".join(f" · {SERVED_LABEL[r_]} served by {', '.join(s)}" for r_, s in served.items())
                      + "".join(f" · {SERVED_LABEL[r_]} reasoning {', '.join(out['own_reasoning'][r_])} ({'the agent' if r_ == 'model' else 'the benchmark'}'s)"
                                if r_ in out["own_reasoning"] else f" · {SERVED_LABEL[r_]} reasoning {levels[r_]}"
                                for r_ in roles if r_ in levels or r_ in out["own_reasoning"])],
                     [STEP["limits"], "Scope", (f"{begin} first, {planned - begin if planned else 'the rest'} later" if start_of and begin
                      else f"{planned or 'all'} planned, {begin or 'all'} to begin" if set_of or start_of
                      else f"{'first ' + str(n) if isinstance(limit, int) else 'all ' + str(total or '')} {nouns}")
                      + (" of each shard" if of > 1 and isinstance(limit, int) else "")
                      + (" · as many at a time as Boat allows" if backend == "boat" and not recipe.get("concurrency") else f" · {conc} at a time" if conc else "")
                      + (" of each dataset" if many and isinstance(limit, int) and not (set_of or start_of) else "")
                      + (f" · {len(pairs)} jobs, one after the other" if len(pairs) > 1 else "")
                      + (f" · {repeat} attempts each (pass^1 to pass^{repeat})" if repeat > 1 else "")
                      + (f" · up to {retries} {'retry' if retries == 1 else 'retries'} an attempt" if retries else "")
                      + (" · a setup counts " + next(p["o"]["units"]["nouns"] for p in picks if p.get("setup"))
                         if any(p.get("setup") for p in picks) and not all(p.get("setup") for p in picks) else "")],
                     *([[STEP["limits"], "Spending cap", f"${ledger.usd(cap)}"
                         + (f" in all · ${ledger.usd(share)} for each of {paying} jobs" if paying > 1 else "")]] if share else []),
                     *([[STEP["limits"], f"Spending cap per {noun}", f"${ledger.usd(per_unit)}"]] if per_unit else []),
                     *([[STEP["limits"], "Time limits", " · ".join(f"{k} {v / 60:g} min" for k, v in forced.items())]] if forced else []),
                     *([[STEP["limits"], "Turns per conversation", str(turns)]] if turns else []),
                     *([[STEP["limits"], f"Model calls per {noun}", str(calls)]] if calls else []),
                     *([[STEP["limits"], "Model exchanges", keep + (f" · at most {keep_mb} MB per {noun}" if keep != "off" else "")]]
                       if (keep, keep_mb) != (exchanges.DEFAULT, exchanges.MAX_MB) else []),
                     *([[STEP["where"], "Where", (f"Boat sandboxes · one {boat.SIZES[boat_size]['label']} VM per {noun}" if backend == "boat"
                      else (f"{of} shards, one per machine: " if of > 1 else "")
                      + ", ".join(where_label(t) for t in targets) + f" · {backend} backend")
                      + "".join(f" · {w.get('label') or k.replace('_', ' ').capitalize()} {(w.get('names') or {}).get(v) or v}" for k, v in {k: v for vals in per_ds.values() for k, v in vals.items()}.items()
                                if (w := (b.get("options") or {})[k]).get("step") == "where")]]
                       if not any(e["step"] == STEP["where"] for e in errors) else [])]
    if errors:
        return out
    # docker where it runs: the container backend, a control run in each unit's own image, whatever the backend,
    # or an agent's code checked on Boat (it comes back from the VM to the check container)
    own = any(definitions.own_image(definitions.environment_of(b, None, x)[1]) for x in dss)
    checked = backend == "boat" and (b.get("score") or {}).get("runs_code") and any(not p["control"] and not p.get("setup") for p in picks)
    out["docker"] = backend == "container" or (own and any(p["control"] for p in picks)) or bool(checked)
    out["model"] = model
    out["keyless"] = keyless
    # what the machines must have for the chosen options (``host``)
    on_host = [] if backend == "boat" and whole else needs["host"]     # each VM installs them (boat_units.prepare)
    if backend == "container" and any(p.get("setup") for p in picks):
        # a container setup's image installs what has an install; nothing else reaches its container
        imaged = hostreq.in_image(b, on_host)
        cannot = [hostreq.label(b, n) for n in hostreq.requirements(b, on_host) if n not in imaged]
        if cannot:
            add("where", f"{', '.join(cannot)} cannot be provided in a container: choose local processes.")
        if all(p.get("setup") for p in picks):
            on_host = []                 # an agent's or a check's driver still runs on the machine
    reqs = hostreq.requirements(b, on_host)
    out["host"] = {"benchmark": b["key"], "needs": [{"name": n, "label": hostreq.label(b, n), "summary": r["summary"], "check": r["check"],
                                                  **({"gpu_memory_mb": r["gpu_memory_mb"]} if "gpu_memory_mb" in r else {})}
                                                 for n, r in reqs.items()],
                   "check": [p for r in reqs.values() for p in r["check"]], "install": hostreq.install_lines(b, list(reqs))}
    # The licences its environments may need, by name: what a run on a host is sent of the benchmark's store,
    # a data provider's token of that provider's.
    declared = definitions.secrets_of(b)
    out["licences"] = {"benchmark": b["key"], "names": sorted({s["name"] for s in declared}),
                       "providers": {s["name"]: s["provider"] for s in declared if s.get("provider")}}
    if agents_local:
        notes.append(f"{', '.join(agents_local)} {'run' if len(agents_local) > 1 else 'runs'} as you on {'each machine' if of > 1 else where_label(targets[0])}, with its permission requests granted: "
                     "the local backend is no sandbox.")
    if of > 1:
        notes.append(f"Each machine runs the units whose shard is its own, by their ids' hash: {of} jobs under one launch, "
                     f"{name}, put together by cli merge.")
    docker_only = [n for n, e in (b.get("environments") or {}).items() if not e.get("local_ok")]
    if docker_only and not only_controls and backend in ("local", "boat"):
        notes.append(f"Units in {b['label']}'s environment{'s' if len(docker_only) > 1 else ''} {', '.join(docker_only)} "
                     f"need the container backend: on {'local processes' if backend == 'local' else 'Boat'} they are recorded as not run.")
    web_only = [n for n, e in (b.get("environments") or {}).items() if e.get("network") and e.get("local_ok")]
    if web_only and side == "agent" and not only_controls and backend == "boat":
        notes.append(f"Units in {b['label']}'s environment{'s' if len(web_only) > 1 else ''} {', '.join(web_only)} "
                     "give the agent the public web, which a Boat VM does not yet: they are recorded as not run.")
    if any(p["control"] for p in picks) and any(definitions.own_image(e) for e in (b.get("environments") or {}).values()):
        notes.append(f"Each {(b.get('units') or {}).get('noun', 'unit')} of {b['label']} is its own image: the control "
                     "runs in it, so docker is needed where it runs, whatever the backend.")
    # Run asks first before every task of the datasets; a task set or a start on some tasks is a choice of tasks made already
    if not isinstance(limit, int) and not set_of and not start_of:
        out["confirm"] = f"Run all {total or ''} {nouns} of {b['label']}{' (' + ', '.join(x.get('label') or x['id'] for x in dss) + ')' if many else ''} with {', '.join(p['o']['label'] for p in picks)}?".replace("  ", " ")
    if errors:                           # a setup a container cannot hold (above): no script, no jobs either
        return out
    out["shards"] = []
    commands = []
    for i, where in enumerate(targets, 1):
        parts, jobs = [], []
        for d, p in pairs:
            command = command_for(d, p, i)
            commands.append(command)
            parts.append({"id": word_of(d, p) or definitions.job_word(p.get("agent") or p["o"]),
                          "label": " · ".join(([d.get("label") or d["id"]] if many else []) + [(p.get("agent") or p["o"])["label"]]) + (f" · shard {i}/{of}" if of > 1 else ""),
                          "script": script_for(d, p, command, i)})
            # a shard's launch id, so its run record joins the launch before its job is written (runs.launches)
            jobs.append({"name": job_of(d, p, i), "agent": p["agent"]["key"] if p.get("agent") else p["o"]["_ref"], "dataset": definitions.ref_of(b),
                         **({"launch": launch_of(d, p)} if of > 1 else {})})
        out["shards"].append({"where": where, "index": i, "of": of, "name": f"{name}-shard-{i}of{of}" if of > 1 else name,
                              "command": "\n".join(commands[-len(pairs):]), "script": parts[0]["script"], "parts": parts, "jobs": jobs})
    out["script"] = "\n".join(pt["script"] for pt in out["shards"][0]["parts"]) if len(pairs) > 1 else out["shards"][0]["script"]
    out["parts"] = [pt for sh in out["shards"] for pt in sh["parts"]]
    out["jobs"] = [j for sh in out["shards"] for j in sh["jobs"]]
    return out


# what a suite's recipe leaves to each member: its datasets and tasks are the suite's, its options its own
_MEMBERS_OWN = ("dataset", "datasets", "task_sets", "start_with", "bench_options", "limit", "other", "others", "model_choice",
                "judge_model", "simulator_model", "max_usd", "backend", "suite", "only", "rest_of")


def _suite(recipe: dict, s: dict, d: Dict[str, List[dict]], **asks) -> dict:
    """``compile`` for a suite (``runner.suites``): its members are its datasets (``datasets``: the member ids, all
    when none is named). Nothing is joined: ``runs`` lists an ordinary recipe per member and participant - each
    check a member declares, then each agent, or once the procedure of a member that takes none - compiled as any
    recipe of that benchmark at its pin, on the suite's task set, with its own keys, backend and job
    (``runs[i]["out"]``). They run on this machine one after the other, a failed one never stopping the next
    (``execution.Plan.after``). Nothing is written: the task sets are read as they will be made at Run
    (``suites.freeze``), each run bound to its list's hash.

    An agent runs the members chosen that it fits (``suites.plan``); each other one that takes an agent is
    unsupported for it: no run, and said in the suite block of each of its runs (``unsupported``: [{member, label,
    tasks, why}]) and of the launch (``who`` and ``name`` too). One that fits none is an error. ``max_usd`` is the
    suite's one ceiling, shared by task count between the runs that pay (``suites.shares``), 0 or empty for none; a
    model without a price is said once. ``suite``: its key, version, label, tasks chosen, workspace, the digest of
    what was compiled (``suites.digest``) and its runs as [member, participant] (``pairs``), errors or not, each with
    its name, pin and backend under ``planned``.
    ``hosts``: what each member needs of the machine."""
    errors, notes, review = [], [], []
    out = {"errors": errors, "notes": notes, "review": review, "jobs": [], "confirm": "", "script": "", "parts": [], "model": "",
           "served_models": {}, "own_reasoning": {}, "roles": {}, "provider": "", "runs": []}

    def add(step, message, **more):
        if not any(e["step"] == STEP[step] and e["message"] == message for e in errors):
            errors.append({"step": STEP[step], "message": message, **more})
    name, refs = str(recipe.get("name") or ""), [r for r in chosen_of(recipe)]
    ids = [m["id"] for m in s["members"]]
    wanted = recipe.get("datasets") if isinstance(recipe.get("datasets"), list) else []
    if not wanted or recipe.get("dataset"):      # never every member by default: a launch names what it takes
        add("dataset", f"Choose the members of {s['label']} to run.")
    if any(x not in ids for x in wanted):
        add("dataset", f"Choose members of {s['label']}" + f" ({', '.join(str(x) for x in wanted if x not in ids)} is not one).")
    if any(r in definitions.SETUPS for r in refs):
        add("agent", f"Choose an agent for {s['label']}: a member that takes none runs its own procedure.")
    if not refs:
        add("agent", f"Choose an agent for {s['label']}, or a check.")
    if recipe.get("simulator_model"):
        add("model", "Each member keeps its own user simulator: leave its model empty.")
    if where_of(recipe.get("where", "local"))[0] != ["local"]:
        add("where", "A suite runs on this machine.")
    cap = recipe.get("max_usd")
    if cap in ("", None, 0):                     # zero: no ceiling
        cap = None
    elif isinstance(cap, bool) or not isinstance(cap, (int, float)) or not 0 < cap < float("inf"):
        add("limits", "The spending cap is an amount in USD, or empty or 0 for none.")
        cap = None
    asked_backend = definitions.names.backend(recipe.get("backend") or "local")
    chosen = [x for x in wanted if x in ids]
    try:
        p = suites.plan(s, d, [r for r in refs if r not in definitions.SETUPS], chosen=chosen,
                        model=str(recipe.get("model") or "").strip(), provider=str(recipe.get("provider") or ""), backend=asked_backend)
    except suites.Refused as e:
        add("benchmark", f"{e}.")
        p = {"rows": [], "agents": [], "unfit": {}, "unsupported": {}, "mixed": ""}
    rows = p["rows"]
    labels = {x: definitions.title(o) for x in refs if (o := definitions.find(d["agent"] + d["module"], x))}
    if p["mixed"]:                               # no participant is both: said once, not as every agent's misfit
        add("dataset", f"{p['mixed']}.")
    for r, failed in p["unfit"].items():
        add("agent", f"{labels.get(r, r)} fits no member chosen: {'; '.join(f'{label} ({why})' for label, why in failed)}: "
                     "choose another agent, or other members on the Dataset step.")
    for r in rows:
        if r["why"]:
            add("dataset", f"{r['bench']['label']} cannot run its own procedure: {r['why']}: untick it.")
    base = {k: v for k, v in recipe.items() if k not in _MEMBERS_OWN}
    several = {b for b in {m["benchmark"] for m in s["members"]} if sum(1 for m in s["members"] if m["benchmark"] == b) > 1}
    runs = []
    # by agent, the members it does not fit: never run, the same list whichever of its runs are asked for (``only``)
    unsupported = {a: [{"member": m["id"], "label": " ".join([r["bench"]["label"]] + ([m["dataset"]] if r["bench"]["key"] in several else [])),
                        "tasks": len(m["units"]), "why": "; ".join(r["fit"][a])} for r in rows for m in r["members"] if r["fit"].get(a)]
                   for a in p["agents"]}
    for r in rows:
        b = r["bench"]
        fits = [a for a in p["agents"] if not r["fit"].get(a)]
        who = r["controls"] + ([r["setup"]] if r["setup"] and p["agents"] and not r["why"] else [] if r["setup"] else fits)
        # one backend for every agent of a member, so they work its tasks alike: the one an agent needs, when one does
        needed = list(dict.fromkeys(x for x in (r["backend"].get(a) for a in fits) if x and x != (r["settings"].get("backend") or asked_backend)))
        if len(needed) > 1 and not r["setup"]:
            add("agent", f"The agents chosen need different backends for {b['label']} ({', '.join(needed)}): choose agents of one.")
        for m in r["members"]:
            for x in who:
                o = definitions.find(d["agent"] + d["module"], x) if x not in definitions.CONTROLS + definitions.SETUPS else None
                backend = (needed[0] if needed and o else suites.backend_for(r["settings"], o, asked_backend)[0]) if x not in definitions.SETUPS \
                    else r["settings"].get("backend") or asked_backend
                if backend == "boat" and definitions.boots_vms(b):
                    add("where", f"{b['label']} on Boat runs each task whole in a VM, which takes no selection of tasks yet: untick it, or choose another backend.")
                sub = dict(base, benchmark=b["_ref"], datasets=[m["dataset"]], task_sets={m["dataset"]: suites.set_name(s)},
                           name="-".join([name, b["key"]] + ([m["dataset"]] if b["key"] in several else []) + [definitions.job_word(o) if o else x]),
                           others=["original" if x == r["setup"] else x], backend=backend,
                           model_choice="paper" if x == "original" == r["setup"] and "model" in (b.get("setups") or {}) else "any",
                           **({"bench_options": r["settings"]["bench_options"]} if r["settings"].get("bench_options") else {}),
                           # each member keeps its official judge; one whose judge is retired takes the recipe's
                           **({"judge_model": recipe.get("judge_model")} if ((b.get("score") or {}).get("judge") or {}).get("retired") else {}))
                runs.append({"member": m["id"], "benchmark": b["key"], "who": x, "tasks": len(m["units"]), "units": m["units"],
                             "control": x in definitions.CONTROLS, "recipe": sub, "backend": backend, "pin": suites.pin(b, o),
                             "pins": {"benchmark": f"{b['key']}@{b.get('_version') or ''}", **({"participant": o["_ref"]} if o else {})}})
    # "Run the rest" of a launch: these runs alone, the cap - what is left of the launch's - shared between them
    only = recipe.get("only")
    kept = (lambda run: True) if not isinstance(only, list) else (lambda run: [run["member"], run["who"]] in only)
    runs = [run for run in runs if kept(run)]
    try:                                         # the task sets of the benchmarks that run, as Run makes them
        entries = suites.freeze(s, d["benchmark"], [run["member"] for run in runs], save=False)
    except suites.Refused as e:
        add("benchmark", f"{e}.")
        runs, entries = [], {}
    apart = [dict(x, who=a, name=labels.get(a, a)) for a, own in unsupported.items() for x in own]
    mark = suites.digest(s, [dict(run, recipe=dict(run["recipe"], max_usd=cap)) for run in runs],
                         [{k: x[k] for k in ("member", "who", "why")} for x in apart])
    selected = suites.tasks(s, [m for r in rows for m in r["members"]])
    info = {"key": s["key"], "version": s["version"], "label": s["label"], "hash": s["hash"], "selected": selected,
            "tasks": suites.tasks(s, [m for r in rows for m in r["members"] if any(run["member"] == m["id"] and kept(run) for run in runs)]),
            "workspace": suites.workspace(s), "digest": mark, "unsupported": apart,
            "pairs": [[run["member"], run["who"]] for run in runs],
            "planned": [{k: run[k] for k in ("member", "who", "pin", "backend")} | {"name": run["recipe"]["name"]} for run in runs]}
    # a model without a price is one problem of the suite's, not one of each run's
    missing = []

    ask_prices = asks.get("unpriced")

    def unpriced_once(models):
        missing.extend(m for m in ask_prices(models) if m not in missing)
        return []
    asks = dict(asks, unpriced=unpriced_once if ask_prices else None)

    def one(run, share=None):
        b = run["benchmark"]
        said = dict({k: info[k] for k in ("key", "version", "label", "tasks", "digest", "hash")}, member=run["member"], who=run["who"],
                    set_hash=sets.latest(entries[b])["hash"], pins=run["pins"], mark=suites.mark(s, mark, run["pin"]),
                    **({"name": labels.get(run["who"], run["who"]), "unsupported": unsupported[run["who"]]} if unsupported.get(run["who"]) else {}))
        sub = dict(run["recipe"], suite=said, **({"max_usd": share} if share else {}))
        run.update(recipe=sub, out=compile(sub, d, set_entries={suites.set_name(s): entries[b]}, suite_mark=said, **asks), name=sub["name"], max_usd=share)
        said["bound"] = run["out"].get("bound")  # kept with the run's plan, in its recipe
    # a check pays when its member's judge does: known once compiled; an agent or a procedure always pays
    for run in runs:
        if run["control"] or cap is None:
            one(run)
    if cap is not None:
        pays = [not run["control"] or not run["out"].get("keyless", True) for run in runs]
        for run, share in zip(runs, suites.shares(cap, [(run["tasks"], pay) for run, pay in zip(runs, pays)])):
            if share == 0:
                add("limits", f"The spending cap is too small to share: {run['recipe']['name']} would get nothing of it.")
            elif share:
                one(run, share)
    for run in runs:
        for e in run.get("out", {}).get("errors", ()):
            add(next(k for k, v in STEP.items() if v == e["step"]), e["message"], **{k: v for k, v in e.items() if k not in ("step", "message")})
    if missing:
        add("limits", f"A spending cap needs a price for {', '.join(missing)}: update the price list in Settings, or set a price there.")
    # a licence a member's environments may need and the store does not hold: asked for as its tasks start, not before
    for key in dict.fromkeys(run["benchmark"] for run in runs):
        version = next(r["bench"].get("_version") or "" for r in rows if r["bench"]["key"] == key)
        lacking = sorted({n["name"] for e in licences_of(key, version) for n in e["needs"] if not (n.get("status") or {}).get("set")})
        if lacking:
            notes.append(f"{next(r['bench']['label'] for r in rows if r['bench']['key'] == key)} may need {', '.join(lacking)}, not set: "
                         "it is asked for as its tasks start, after the runs before it.")
    count = lambda n: f"{n} task{'' if n == 1 else 's'}"
    review += [[STEP["benchmark"], "Suite", f"{s['label']} {s['version']} · {len({r['bench']['key'] for r in rows})} benchmarks · {count(info['tasks'])}"],
               [STEP["runner"], "Runner", "Nullius"]]
    for r in rows:
        b = r["bench"]
        mine = [run for run in runs if run["benchmark"] == b["key"]]
        no = [labels.get(a, a) for a in unsupported if r["fit"].get(a)]
        # the member's own judge and user simulator, as its recipe's Model row says them
        roles = list(dict.fromkeys(x for run in mine for row in run.get("out", {}).get("review", ()) if row[1] == "Model"
                                   for x in row[2].split(" · ") if x.startswith(("judge ", "user simulator "))))
        said = lambda run: "its own procedure" if run["who"] == r["setup"] else definitions.CONTROL_LABEL[run["who"]] if run["control"] else labels.get(run["who"], run["who"])
        # a backend not every run of the member gets is said with whose it is (an agent's own, ``backends``)
        on = [x + " backend" + ("" if all(run["backend"] == x for run in mine) else " for " + ", ".join(dict.fromkeys(said(run) for run in mine if run["backend"] == x)))
              for x in dict.fromkeys(run["backend"] for run in mine if run["backend"] != "local")]
        share = sum(run.get("max_usd") or 0 for run in mine)
        review.append([STEP["dataset"], b["label"], " · ".join(filter(None, [
            sets.version_label(b, b.get("_version") or "") or r["members"][0]["version"][:7],
            ", ".join(m["dataset"] for m in r["members"]) if len(b["datasets"]) > 1 else "",
            count(r["tasks"]), ", ".join(dict.fromkeys(said(run) for run in mine)) or ("not run: it declares none of the checks chosen" if runs and not no else ""),
            f"{suites.UNSUPPORTED}: {', '.join(no)}" if no else "", *roles,
            *on, f"cap ${ledger.usd(share)}" if share else ""]))])
    model_row = next((row for run in runs for row in run.get("out", {}).get("review", ()) if row[1] == "Model" and not run["control"]), None)
    review += [[STEP["model"], "Model", " · ".join(model_row[2].split(" · ")[:2])]] if model_row else []
    if rows and not runs and not errors:
        add("agent", f"Nothing chosen runs a member of {s['label']}.")
    if runs:
        review.append([STEP["limits"], "Scope", (f"{info['tasks']} of {count(selected)}" if info["tasks"] != selected else count(selected))
                       + f" · {len(runs)} run{'' if len(runs) == 1 else 's'}, one after the other"
                       + (f" · {count(sum(x['tasks'] for x in apart))} {suites.UNSUPPORTED}" if apart else "")])
    if cap is not None:
        review.append([STEP["limits"], "Spending cap", f"${ledger.usd(cap)} in all, shared by task count"])
    review.append([STEP["where"], "Where", "this machine"])
    out["suite"] = info
    if errors or not runs:
        return out
    compiled = [run["out"] for run in runs]
    for run in runs:
        for j in run["out"]["jobs"]:
            j["launch"] = name                   # its runs' records join one launch on the Runs page (runs.launches)
        notes += [n for n in run["out"]["notes"] if n not in notes]
        out["roles"].update(run["out"]["roles"])
        for role, m in run["out"]["served_models"].items():
            out["served_models"].setdefault(role, m) if m else None
    out.update(runs=runs, jobs=[j for one_ in compiled for j in one_["jobs"]],
               script="\n".join(sh["command"] for one_ in compiled for sh in one_["shards"]),
               docker=any(one_["docker"] for one_ in compiled), keyless=all(one_["keyless"] for one_ in compiled),
               model=next((one_["model"] for one_ in compiled if one_["model"]), ""),
               provider=next((one_["provider"] for one_ in compiled if not one_["keyless"]), compiled[0]["provider"]),
               hosts=[one_["host"] for one_ in compiled if one_["host"]["needs"]], host={"benchmark": "", "needs": [], "check": [], "install": []},
               licences={}, shards=[{"where": "local", "index": 1, "of": 1, "name": name}])
    return out


def where_of(where) -> tuple:
    """*Where* as a list of machines - ``local`` or a host's entry - and why
    it cannot be, or "": a word or a list, each machine once. Whether a host
    is one of Settings' is the route's to check."""
    targets = where if isinstance(where, list) else [where if where not in (None, "") else "local"]
    if not targets:
        return ["local"], "Choose where it runs: this machine, a host, or several."
    out = []
    for t in targets:
        t = str(t).strip() if isinstance(t, str) else ""
        if t != "local":
            try:
                t = hosts.parse(t).entry
            except ValueError as e:
                return ["local"], f"Where: {e}."
        if t in out:
            return ["local"], f"Where names {where_label(t)} twice: each machine runs one shard."
        out.append(t)
    return out, ""


def where_label(target: str) -> str:
    return "this machine" if target == "local" else hosts.parse(target).label


def again(job: str, trials: List[str], *, reason: str = "", max_usd: Optional[float] = None, n: int = 1) -> dict:
    """The part that runs the trials ``trials`` of the ended job ``job`` again, in that job, where its run ran
    (``execution.Execution.again``): ``cli rerun`` on the job's folder under ``$NULLIUS_JOBS``, from the same
    tree a run's command is, with the key it is handed (``--from-run``). ``n``: its number among the run's re-runs."""
    words = [*(w for t in trials for w in ("--unit", t)), *(["--reason", reason] if reason else []),
             *(["--max-usd", f"{max_usd:.6f}".rstrip("0").rstrip(".")] if max_usd else []), "--from-run"]
    command = ('nullius standard rerun "${NULLIUS_JOBS:-jobs_standard}"/' + shlex.quote(job) + " "
               + " ".join(shlex.quote(w) for w in words))
    k = len(trials)
    return {"id": f"again-{n}", "label": f"{k} {'task' if k == 1 else 'tasks'} of {job} again", "again": job,
            "trials": list(trials), "script": "#!/usr/bin/env bash\n# Chosen tasks of an ended job, run again in that job.\n"
                                              + _script(command)}


def conformance(kind: str, key: str, *, model: str, provider: str, unsandboxed: bool, stamp: str, backend: str = "local") -> dict:
    """The check an Agents or Modules page starts: every kit the agent or
    Module can take, as one command (``cli conform``), the jobs it will
    write named ahead (``conform.job_name``). {errors, script, jobs, label}."""
    from nullius.standard.proofs import conform
    o = definitions.get(kind, key) if kind in ("agent", "module") else None
    errors = []
    if o is None:
        return {"errors": [f"no {definitions.said(kind)} {key!r}"], "script": "", "jobs": [], "label": key}
    o = dict(o, label=definitions.title(o))
    if provider not in PROVIDERS:
        errors.append(CHOOSE_PROVIDER)
    if not _MODEL.match(model or ""):
        errors.append("Choose a model or enter its ID.")
    backend = definitions.names.backend(backend)
    if backend not in BACKENDS:
        errors.append("Choose local processes, a container or Boat for the checks.")
    if kind == "agent" and backend == "local" and unsandboxed is not True:
        errors.append(f"{o['label']} runs on this machine as you while its kits run: the local backend is not a sandbox. Say yes to that to check it.")
    if not re.match(r"^\d{4}-\d{2}-\d{2}__\d{2}-\d{2}-\d{2}$", stamp or ""):
        errors.append("a time stamp: YYYY-MM-DD__HH-MM-SS")
    kits = [definitions.kit(p) for p in conform.candidates(o)]
    kits = [k for k in kits if k]
    if not kits:
        errors.append(f"{o['label']} has no port with a kit to check.")
    if errors:
        return {"errors": errors, "script": "", "jobs": [], "label": o["label"]}
    words = ["nullius", "standard", "conform", o["_ref"], "--model", model, "--provider", provider,
             "--stamp", stamp, *(["--backend", backend] if backend != "local" else []),
             *(["--unsandboxed"] if kind == "agent" and backend == "local" else []), "--from-run"]
    command = " ".join(shlex.quote(w) for w in words) + ' --jobs "${NULLIUS_JOBS:-jobs_standard}"'
    script = ("#!/usr/bin/env bash\n"
              f"# {o['label']}: the conformance kits of the ports it can offer (docs/standard.md, \"Ports\").\n"
              + _script(command))
    return {"errors": [], "script": script, "label": o["label"],
            "jobs": [{"name": conform.job_name(stamp, k["key"], definitions.job_word(o)), "agent": o["_ref"], "dataset": k["key"]}
                     for k in kits]}


def proving(benchmark: str, *, dataset: str = "", limit=None, provider: str = "openai", judge_model: str = "",
            stamp: str, concurrency: int = 4, units_file: str = "") -> dict:
    """The proof a benchmark's page starts: ``cli prove`` over one dataset or each - its
    units, the leak check and every control it declares - as one command,
    the control jobs it will write named ahead (``prove.job_name``).
    ``keyless``: the controls call no model, so the run is handed no key at
    all - unless the benchmark is judged, whose judge still grades.
    {errors, script, jobs, label, keyless}."""
    errors: List[str] = []
    b = definitions.find(_all()["benchmark"], benchmark or "")
    if b is None:
        return {"errors": [f"no benchmark {benchmark!r}"], "script": "", "jobs": [], "label": benchmark, "keyless": False}
    b = dict(b, label=definitions.title(b))
    judged = bool((b.get("score") or {}).get("judge"))
    sets = [d for d in b["datasets"] if dataset in ("", d["id"])]
    if not sets:
        errors.append(f"Choose one of {b['label']}'s datasets, or each of them.")
    if units_file and len(sets) > 1:
        errors.append("--units selects one dataset: name it (--dataset)")
    if limit not in ("", None) and _int(limit, 1) is None:
        errors.append(f"Number of {(b.get('units') or {}).get('nouns', 'units')}: a whole number of at least 1, or empty for all.")
    if _int(concurrency, 1, MAX_CONCURRENT) is None:
        errors.append(f"Units at a time: a whole number from 1 to {MAX_CONCURRENT}.")
    if judged and provider not in PROVIDERS:
        errors.append("Choose the judge's provider: OpenRouter, OpenAI or an OpenAI-compatible endpoint.")
    if judge_model and not _MODEL.match(judge_model):
        errors.append("The judge model, as the provider lists it - or empty for the benchmark's own.")
    if not re.match(r"^\d{4}-\d{2}-\d{2}__\d{2}-\d{2}-\d{2}$", stamp or ""):
        errors.append("a time stamp: YYYY-MM-DD__HH-MM-SS")
    if errors:
        return {"errors": errors, "script": "", "jobs": [], "label": b["label"], "keyless": False}
    words = ["nullius", "standard", "prove", definitions.ref_of(b), *(["--dataset", dataset] if dataset else []),
             *(["--limit", str(limit)] if isinstance(limit, int) else []),
             *(["--units", units_file] if units_file else []), *(["--provider", provider] if judged else []),
             *(["--judge-model", judge_model] if judged and judge_model else []), "-j", str(concurrency), "--stamp", stamp, "--from-run"]
    command = " ".join(shlex.quote(w) for w in words) + ' --jobs "${NULLIUS_JOBS:-jobs_standard}"'
    script = ("#!/usr/bin/env bash\n"
              f"# {b['label']}: its proofs - units, no leak, its controls (docs/standard.md, \"Controls and proofs\").\n"
              + _script(command))
    declared = [c for c in definitions.CONTROLS if c in (b.get("controls") or {})]
    return {"errors": [], "script": script, "label": b["label"], "keyless": not judged,
            "jobs": [{"name": prove.job_name(stamp, b["key"], d["id"], c), "agent": c, "dataset": definitions.ref_of(b)}
                     for d in sets for c in declared]}
