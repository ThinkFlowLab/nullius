"""The two state fields every task of a dataset gets from the catalogue alone: `benchmark` and `setup`.

    PY SKILL/scripts/catalogue_fields.py REF DATASET

Reads the benchmark at `REF` as a run reads it (`definitions.get`, a user's entry included). No wording per benchmark.

`benchmark`: what a task is, never how it is answered or scored: the first clause of the definition's `summary`, up to
its first `;` or `:`. Each task's own `checks` say how it is scored.

`setup`: declared facts only.
- `version`: the version labelled, when the entry holds versions.
- `required`: every port the benchmark declares, search included: what any agent must offer to be given the task,
  each with the standard's summary. Left out when the benchmark needs none.
- `available`: what the agent may consult. Availability is not need: nothing here says a checked fact depends on it.
  - `web`: always present. `off` under `agent_options.web_tools: off`; `on` when the dataset's environment declares
    `network.access: public`; else `unknown`. The search port alone says nothing of the web: it may serve a bounded
    collection.
  - `search`: the search port's summary, when the benchmark needs it (under `required` too).
  - `tools`: the MCP servers the benchmark serves, each with its summary.
  - `environment`: the summary of the dataset's environment.
"""
import json
import re
import sys
from pathlib import Path

app = Path(__file__).resolve().parents[5] / "app"
if (app / "nullius").is_dir():
    sys.path.insert(0, str(app))                  # a checkout: its own source

SEARCH = "agent.search/v1"


def task_summary(summary):
    """The summary's first clause: what a task is. The rest says how it is answered and scored."""
    return re.split(r"[;:]", summary.strip(), maxsplit=1)[0].strip().rstrip(".") + "."


def fields(definition, dataset, ports):
    """{"benchmark": ..., "setup": {...}} for `dataset` of a resolved benchmark `definition`; `ports` the standard's."""
    needs = definition.get("needs") or []
    row = next((d for d in definition.get("datasets") or [] if d.get("id") == dataset), {})
    env = (definition.get("environments") or {}).get(row.get("environment") or "", {})
    if (definition.get("agent_options") or {}).get("web_tools") == "off":
        web = "off"
    elif (env.get("network") or {}).get("access") == "public":
        web = "on"
    else:
        web = "unknown"
    available = {"web": web}
    if SEARCH in needs and SEARCH in ports:
        available["search"] = ports[SEARCH]["summary"]
    tools = {k: v["summary"] for k, v in (definition.get("mcp_servers") or {}).items()
             if isinstance(v, dict) and v.get("summary")}
    if tools:
        available["tools"] = tools
    if env.get("summary"):
        available["environment"] = env["summary"]
    setup = {}
    if "@" in str(definition.get("_ref") or ""):
        setup["version"] = definition["_version"]
    required = {p: ports[p]["summary"] for p in needs if p in ports}
    if required:
        setup["required"] = required
    setup["available"] = available
    return {"benchmark": task_summary(definition["summary"]), "setup": setup}


def main(argv):
    from nullius.standard.contract import definitions, ports
    if len(argv) != 2:
        sys.exit("usage: catalogue_fields.py REF DATASET")
    ref, dataset = argv
    definition = definitions.get("benchmark", ref)
    if definition is None:
        sys.exit(f"no benchmark {ref}")
    if dataset not in [d.get("id") for d in definition.get("datasets") or []]:
        sys.exit(f"no dataset {dataset} in {ref}")
    print(json.dumps(fields(definition, dataset, ports.PORTS), ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1:])
