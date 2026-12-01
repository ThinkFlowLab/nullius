"""Read a workspace's Leaderboard without launching evaluations: each axis over its labelled tasks."""
from __future__ import annotations

import argparse
import json
import os
import sys

from nullius.runs import parse
from . import labels as labelling, service, weights


def options(parser):
    """The Leaderboard's input contract as options, the page's query string by other names."""
    parser.add_argument("--row", dest="rows", action="append", metavar="KEY", help="compare only these rows on shared tasks; default: every row with an evaluated task")
    parser.add_argument("--every-task", dest="tasks", action="store_const", const="every", default="shared", help="each row over every task it evaluated: not comparable, never ranked")
    parser.add_argument("--hide-axis", dest="hide_axes", action="append", default=[], metavar="AXIS", help="leave an axis out, of Overall too")
    parser.add_argument("--show-axis", dest="show_axes", action="append", default=[], metavar="AXIS", help=f"show an axis hidden by default: {', '.join(labelling.HIDDEN)}")
    parser.add_argument("--hide-version", dest="hide_versions", action="append", default=[], metavar="BENCHMARK@VERSION", help="leave a benchmark version's runs out")
    parser.add_argument("--hide-run", dest="hide_runs", action="append", default=[], metavar="ID", help="leave a run out, so another may count")
    parser.add_argument("--unchecked-labels", dest="unchecked", choices=labelling.UNCHECKED, help=f"task labels not checked at a run's benchmark version; default: LEADERBOARD_UNCHECKED_LABELS, else omit")


def chosen(args) -> dict:
    return {name: getattr(args, name) for name in (*service.QUERY.values(), "tasks", "unchecked")}


def _rates(cell):
    return f"{weights.percent(cell['resolved'])} · mean score {weights.percent(cell['mean_score'])}"


def _pass3(parts):
    return " · ".join(f"{p['name'] + ' ' if p['name'] else ''}{weights.percent(p['value'])} of {p['n']} tasks" for p in parts) or "too few attempts"


def _lines(result, row):
    view, shared = row[result["tasks"]], result["tasks"] == "shared"
    yield f"  key {row['key']}"
    setup = " · ".join(str(row["identity"][key]) for key in ("model", "effort") if row["identity"].get(key))
    if setup:
        yield f"  {setup}"
    # a row outside the view still says why: a run that cannot score has its warning
    for warning in row["warnings"]:
        yield f"  Warning: {warning}"
    if not view:
        return
    counted = lambda cell: f"{cell['n']} shared" if shared else f"{cell['n']} tasks, not comparable"
    for family in labelling.FAMILIES:
        cell, rank = view["overall"][family], row["rank"][family]
        yield f"  {family.capitalize()} overall: {_rates(cell) + ' · ' if cell['n'] else ''}{counted(cell)}" + (f" · rank {rank}" if rank else "")
    yield f"  pass^3: {_pass3(view['pass3'])}"
    for axis in result["axes"]:
        cell, coverage = view["axes"][axis], row["coverage"][axis]
        labelled = "?" if coverage["labelled"] is None else coverage["labelled"]
        yield (f"  {axis}: {_rates(cell) + ' · ' if cell['n'] else ''}{counted(cell)} · coverage {coverage['evaluated']} of {labelled}"
               f" · pass^3 {_pass3(view['evidence']['pass3'][axis])}")
        for part in cell["benchmarks"]:
            name = next(v["name"] for v in result["versions"] if v["id"] == f"{part['benchmark']}@{part['version']}")
            yield f"    {name}: {_rates(part)} · {part['n']} tasks · runs {', '.join(part['runs'])}"
    for family in labelling.FAMILIES:
        for metric, data in view["metrics"][family].items():
            yield f"  {family.capitalize()} {metric} per attempt: {data['value'] if data['value'] is not None else 'unavailable'} ({data['count']} observed)"


def main(argv=None):
    parser = argparse.ArgumentParser(prog="nullius leaderboard", description=__doc__,
        epilog="Exit 0: read; 2: usage, an unknown row or axis; 3: missing root. Rows are compared on the tasks they all evaluated; --json holds both views.")
    parser.add_argument("roots", nargs="*", help="result roots in one workspace; omit for catalogue rows without recorded-run measurements")
    options(parser)
    parser.add_argument("--json", action="store_true", help="full precision: rows and their keys, both views, N, ranks, coverage, pass^k, runs, warnings and observed metric counts")
    args = parser.parse_args(argv)
    if any(not os.path.isdir(root) for root in args.roots):
        print("A result root does not exist or is not a directory.", file=sys.stderr)
        return 3
    try:
        result = service.document(service.qualified(parse.load_all(args.roots)), workspace_open=bool(args.roots), deferred=True, **chosen(args))
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        return 0
    for line in filter(None, (result["notice"], *result["warnings"], result["empty"])):
        print(line)
    shared = result["tasks"] == "shared"
    print(("Shared tasks" if shared else "Every task (not comparable)") + f" · unchecked labels: {result['unchecked']}")
    for row in result["rows"]:
        overall = row[result["tasks"]]["overall"]["capabilities"]["resolved"] if row[result["tasks"]] else None
        print(f"{row['rank']['capabilities'] or ''}\t{row['name']}\t{row['company']}\t{row['version_label']}\t{weights.percent(overall)}")
        for line in _lines(result, row):
            print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
