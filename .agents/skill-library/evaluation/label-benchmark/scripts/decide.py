"""Ask decision models whether a benchmark task carries each axis, for /label-benchmark's second step.

    PY SKILL/scripts/decide.py TASKS.jsonl [--model A --model B [--model C]] [--axis AXIS ...] [--max-calls N] [--decided FILE] [--dry-run] >> decisions.jsonl
    PY SKILL/scripts/decide.py TASKS.jsonl [--model A --model B [--model C]] [--axis AXIS ...] --decided FILE --results
    PY SKILL/scripts/decide.py --list-models

A line of TASKS is ``{"dataset", "task", "state": {"request": ..., "checks": ..., ...}}``, the state's fields any
JSON (STATE names them). Every axis of ``definitions.json`` is asked, but those the line lists in ``skip``, which
may be empty or left out; ``axes`` is refused. ``--axis``, repeated, asks only these axes, still minus each line's
``skip``: a line it leaves nothing to ask is passed over. One request per task and model: the state as given, and every
question of every axis asked (a ``noul`` each), from ``definitions.json`` so every model gets the same ones. A model
says ``yes`` to an
axis when any of its questions is above YES_ABOVE, ``no`` when all are below NO_BELOW, else ``unsure``. A line out
per (task, axis): each model's answer and the probability of each question, then ``agreed`` (every model yes, or
every model no) or ``disagreement``. Without ``--model``, the MODELS are asked. A refused question is flagged by
its id, its text never kept. A reply that completed and does not read makes its model ``unsure`` on the task's axes
(``unreadable``); the other models are still asked. A task with a failed call gets no decision and its other models
are not asked. A call that answers gets a line of its own as it ends, ``{"dataset", "task", "model"}`` with its
``cost_usd`` when known and what the model said to each axis (``answers``, ``unsure`` and ``unreadable`` for a reply
that does not read), whether or not its task then gets a decision: summed over the lines kept, each once, ``cost_usd`` is the cost so far, also after a run
that was cut short. ``--decided`` names the file the run's output is appended to: a pair with a decision there, for
the same definitions, questions (``questions``, a digest of the axis's as sent and of the thresholds), set of models
and state, is not asked again (``reused``), and a model whose answers to a task are there, for the same definitions,
questions and state, is not called again for it (``kept``): after a failed call, only the models missing are asked.
Before a run appends, that file is ended at a whole line: a last line cut short is removed, and a dry run reads past
it. A whole line that is not JSON is refused by its number. A decision whose models' answers are missing or do not
give its result is not reused. ``--results`` sends nothing and needs no key: per pair of TASKS, the last decision
of the file for the current definitions, questions, state and set of models, or ``pending``. ``--max-calls`` is a
total over that file: the calls it already holds a line for (``calls_before``) count, and the whole tasks that fit in
the rest are picked in order, among those with a pair left to ask, before anything is printed or sent: with the same
``--decided``, models and cap, the dry run and the run cover the same ones. HTTP 429 is waited out: the call is sent
again after each of BACKOFF's seconds (``retries``), then fails. A run writes a line to stderr per task as it ends.
The last line of stderr counts tasks, pairs, calls, the characters of the requests as sent and their cost (a run's
alone: nothing prices a dry run), and lists the skipped tasks by status. ``--list-models`` prints OpenRouter's public decision models; no
key is sent.

Standard library only, and nothing of Nullius: its settings and keys are never read.
The key is read from NULLIUS_LABEL_OPENROUTER_KEY alone, and sent to OpenRouter's two decision endpoints alone.
Every request asks providers not to keep data (``provider.data_collection``). Both endpoints were seen to accept
this request live: the object state and that field. What providers then keep cannot be checked from here. A task
they refuse is skipped and listed, and never sent again without the field. Only 401, 402, 403 and 404 (the key, its
credit, a refusal, an unknown model) stop the run. A message here never repeats an argument, a path or a reply.
Exit: 0 done, 2 usage, 3 no call answered, 4 partial (a call failed or did not read, or --max-calls stopped the run
or the dry run).
"""
import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.request

HERE = Path(__file__).resolve()
# a checkout keeps the definitions under app/, an installed package beside the skills
DEFS = next((p for p in (HERE.parents[5] / "app" / "nullius", HERE.parents[4]) if (p / "leaderboard" / "definitions.json").is_file()),
            HERE.parents[4])
# Fixed: no option, argument or variable changes them. TypeSafe's models, and the others SYSTEMONE names, are asked
# on `systemone`; another maker's on `decisions`. Both take the same request and give the same reply.
URLS = {"systemone": "https://openrouter.ai/api/v1/systemone", "decisions": "https://openrouter.ai/api/alpha/decisions"}
MODELS_URL = "https://openrouter.ai/api/v1/models?output_modalities=decisions"
SYSTEMONE = ("jaredpalmer/kev-4b",)
KEY_VAR = "NULLIUS_LABEL_OPENROUTER_KEY"
DENY = {"data_collection": "deny"}
YES_ABOVE, NO_BELOW = 0.7, 0.3                            # TypeSafe's starting thresholds for a noul
STATE = ("request", "benchmark", "setup", "purpose", "notes", "ticket", "given", "checks", "policy")   # the state's fields; `request` is required
MODELS = ("typesafe/jev-1.14", "perplexity/pplx-decider-v1.2", "liquid/d1.3-ultra")   # three makers, when none is named
MODEL = re.compile(r"~?[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._:-]*")
TIMEOUT = 120
BACKOFF = (2, 4, 8)                                       # seconds before each new try of a call that got HTTP 429
OK, USAGE, NETWORK, PARTIAL = 0, 2, 3, 4
ANSWERS = ("yes", "no", "unsure")
NO_ANSWER, UNREADABLE = 0, 200                            # a failed call's status when it is not an HTTP error
MAX_COST = 1e6                                            # a cost outside 0..this is no cost


class Failed(Exception):
    """A call that gave no answers, by its status alone: a reply's body is never kept, it may hold task text."""

    def __init__(self, status):
        super().__init__(status)
        self.status = status

    def __str__(self):
        return {NO_ANSWER: "no answer", UNREADABLE: "an error or an unreadable reply in an HTTP 200"}.get(
            self.status, f"HTTP {self.status}")

    @property
    def stops(self):                                      # the key, its credit, a refusal or the model:
        return self.status in (401, 402, 403, 404)        # no later call would pass; any other failure skips the task


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):          # a redirect would carry the key to another address
        return None


def definitions():
    with open(DEFS / "leaderboard" / "definitions.json", encoding="utf-8") as fh:
        return json.load(fh)


def url_of(model):
    typesafe = "typesafe/" in model or model.startswith("jev") or model in SYSTEMONE
    return URLS["systemone" if typesafe else "decisions"]


def questions(defs, axes):
    """Every question of these axes, by its id: ids are unique in definitions.json, so each maps back to its axis."""
    return {q["id"]: {"type": "noul", "instructions": q["instructions"], "criteria": {"true": q["true"], "false": q["false"]}}
            for name in axes for q in defs["axes"][name]["questions"]}


def combine(said):
    """One model on one axis, from what it said to each of the axis's questions: yes if any is, no if all are."""
    answers = [s["answer"] for s in said.values()]
    return "yes" if "yes" in answers else "no" if answers and set(answers) == {"no"} else "unsure"


def request(defs, task, model):
    """One request, as the bytes sent: what is counted is what leaves."""
    return json.dumps({"model": model, "state": task["state"], "questions": questions(defs, task["axes"]),
                       "provider": DENY}).encode()


def call(url, raw, key):
    """One request: (answers by question, or None for a reply that completed and does not read; cost or None).
    A reply that did not complete, an HTTP error or an error envelope raises Failed."""
    req = urllib.request.Request(url, raw, method="POST", headers={
        "Authorization": "Bearer " + key, "Content-Type": "application/json", "Accept": "application/json"})
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=TIMEOUT) as resp:
            text = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        exc.close()
        raise Failed(exc.code) from None
    except (OSError, http.client.HTTPException):
        raise Failed(NO_ANSWER) from None
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return None, None
    if not isinstance(data, dict):
        return None, None
    if data.get("error"):                                 # an error envelope in a 200 is no answer
        code = data["error"].get("code") if isinstance(data["error"], dict) else None
        raise Failed(code if isinstance(code, int) and not isinstance(code, bool) and 400 <= code < 600 else UNREADABLE)
    usage = data.get("usage")
    cost = usage.get("cost") if isinstance(usage, dict) else None     # read apart from the answers: it is optional
    usable = isinstance(cost, (int, float)) and not isinstance(cost, bool) and 0 <= cost <= MAX_COST   # never NaN
    return data["answers"] if isinstance(data.get("answers"), dict) else None, cost if usable else None


def ask(url, raw, key, count):
    """A call, sent again after each of BACKOFF's waits while the endpoint says 429: a rate limit, not a refusal."""
    for wait in (*BACKOFF, None):
        try:
            return call(url, raw, key)
        except Failed as exc:
            if exc.status != 429 or wait is None:
                raise
            count["retries"] += 1
            time.sleep(wait)


def read(answer):
    """One model on one question: its probability and what it reads as. A refusal (flagged, its text never kept), an
    answer of another type, or anything but a probability, is unsure."""
    if isinstance(answer, dict) and (answer.get("type") == "refusal" or answer.get("refusal")):
        return {"answer": "unsure", "refused": True}
    p = answer.get("noul") if isinstance(answer, dict) and answer.get("type", "noul") == "noul" else None
    if isinstance(p, bool) or not isinstance(p, (int, float)) or not 0 <= p <= 1:
        return {"answer": "unsure"}
    return {"answer": "yes" if p > YES_ABOVE else "no" if p < NO_BELOW else "unsure", "p": p}


def digest(state):
    """What tells one state from another in a decision, with nothing of the state in it."""
    return hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()[:16]


def fingerprint(defs, axis):
    """What an axis's answer is read from, beside the state: its questions as sent, and the thresholds."""
    return hashlib.sha256(json.dumps([questions(defs, [axis]), YES_ABOVE, NO_BELOW], sort_keys=True).encode()).hexdigest()[:16]


def result_of(models):
    """A pair's result from what each model said: agreed when every model says yes, or every model no."""
    return "agreed" if {m["answer"] for m in models.values()} in ({"yes"}, {"no"}) else "disagreement"


def end_at_a_line(path):
    """Before a run appends to the file: a last line cut short is removed, a whole one gets its newline."""
    with open(path, "r+b") as fh:
        data = fh.read()
        if not data or data.endswith(b"\n"):
            return
        start = data.rfind(b"\n") + 1
        try:
            json.loads(data[start:])
            fh.write(b"\n")
        except (ValueError, RecursionError):
            fh.truncate(start)


def read_decided(path, defs, models):
    """The last decision of each (dataset, task, axis, state digest) an earlier run made with these definitions,
    questions and models, in any order; what each model said to a (dataset, task, state digest), by axis, for these
    definitions and questions; and how many calls the file holds a line for. Read as bytes, a line at a time: a last
    line cut short, even inside a character, is nothing; a whole line that is not JSON is a ValueError by its number."""
    decided, kept, calls, prints = {}, {}, 0, {axis: fingerprint(defs, axis) for axis in defs["axes"]}
    with open(path, "rb") as fh:
        for n, raw in enumerate(fh, 1):
            if not raw.strip():
                continue
            try:
                d = json.loads(raw)
            except (ValueError, RecursionError):
                if raw.endswith(b"\n"):
                    raise ValueError(f"the decided file, line {n}: not JSON. Repair or remove that line") from None
                continue                                  # an append cut short: the run removes it before it appends
            if isinstance(d, dict) and isinstance(d.get("model"), str):          # a call's own line
                calls += 1
                said, asked = d.get("answers"), d.get("questions")
                if d.get("definitions") == defs["version"] and isinstance(said, dict) and isinstance(asked, dict) \
                        and all(isinstance(d.get(k), str) for k in ("dataset", "task", "state")):
                    kept.setdefault((d["dataset"], d["task"], d["state"], d["model"]), {}).update(
                        {a: s for a, s in said.items() if a in prints and asked.get(a) == prints[a]
                         and isinstance(s, dict) and s.get("answer") in ANSWERS})
                continue
            said = d.get("models") if isinstance(d, dict) else None
            if isinstance(said, dict) and d.get("definitions") == defs["version"] and set(said) == set(models) \
                    and all(isinstance(s, dict) and s.get("answer") in ANSWERS for s in said.values()) \
                    and d.get("result") == result_of(said) \
                    and all(isinstance(d.get(k), str) for k in ("dataset", "task", "axis", "state", "questions")) \
                    and d["questions"] == prints.get(d["axis"]):
                decided[d["dataset"], d["task"], d["axis"], d["state"]] = d
    return decided, kept, calls


def read_tasks(path, defs, only=None):
    """The tasks, each with the axes to ask (of `only`, when given), or a ValueError that names a line and never repeats what it holds."""
    tasks, seen = [], {}
    with open(path, encoding="utf-8") as fh:
        for n, line in enumerate(fh, 1):
            if not line.strip():
                continue
            try:
                task = json.loads(line)
            except (ValueError, RecursionError):
                task = None
            where = f"tasks file, line {n}"
            if not isinstance(task, dict) or not all(isinstance(task.get(k), str) and task[k] for k in ("dataset", "task")):
                raise ValueError(f"{where}: needs dataset and task, each a string, and state")
            if seen.setdefault((task["dataset"], task["task"]), n) != n:
                raise ValueError(f"{where}: the dataset and task of line {seen[task['dataset'], task['task']]} again")
            state = task.get("state")
            if "axes" in task:
                raise ValueError(f"{where}: axes is not read: every axis is asked. Remove it, and list in skip the axes "
                                 "step 1 gave this task")
            named = task.get("skip", [])
            if not isinstance(named, list) or not all(isinstance(a, str) for a in named) or len(set(named)) != len(named):
                raise ValueError(f"{where}: skip is a list of different axes")
            for i, axis in enumerate(named):
                if axis not in defs["axes"]:
                    raise ValueError(f"{where}: skip[{i}] is no axis of definitions.json: report it as a proposal, never label it")
            task["axes"] = [a for a in defs["axes"] if a not in named and (only is None or a in only)]
            if not task["axes"] and only is None:
                raise ValueError(f"{where}: skip leaves no axis to ask: leave the task out")
            if not isinstance(state, dict) or state.get("request") in (None, "", [], {}) or set(state) - set(STATE) \
                    or any(v is None for v in state.values()):
                raise ValueError(f"{where}: state holds request, never empty, and {', '.join(STATE[1:])} when there are any, none null")
            if task["axes"]:
                tasks.append(task)
    return tasks


def list_models(out, err):
    """OpenRouter's decision models by id, from its public list: no key sent, no redirect followed."""
    req = urllib.request.Request(MODELS_URL, headers={"Accept": "application/json"})
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=TIMEOUT) as resp:
            rows = json.loads(resp.read().decode("utf-8", "replace"))["data"]
        models = sorted(r["id"] for r in rows if "decisions" in r["architecture"]["output_modalities"])
    except urllib.error.HTTPError as exc:
        exc.close()
        print(f"HTTP {exc.code}", file=err)               # its status alone
        return NETWORK
    except (OSError, http.client.HTTPException):
        print("no answer", file=err)
        return NETWORK
    except (ValueError, KeyError, TypeError, RecursionError):
        models = []
    for model in models:
        print(model, file=out)
    if not models:
        print("no decision model in the list", file=err)
    return OK if models else NETWORK


class _Parser(argparse.ArgumentParser):
    def error(self, message):                             # argparse's own message repeats the argument: never shown
        raise argparse.ArgumentError(None, "")


def main(argv=None, out=None, err=None):
    out, err = out or sys.stdout, err or sys.stderr

    def usage(message):                                   # ours alone: no argument, path or file content in it
        print(f"decide.py: {message}", file=err)
        raise SystemExit(USAGE)

    ap = _Parser(description=__doc__.split("\n")[0], allow_abbrev=False, exit_on_error=False)
    ap.add_argument("tasks", nargs="?", help="JSON lines: dataset, task, state, and skip")
    ap.add_argument("--model", action="append", default=[], help="an OpenRouter decision model id; give 2 or 3, "
                    "else " + ", ".join(MODELS))
    ap.add_argument("--axis", action="append", default=[], help="ask only this axis of definitions.json; repeat "
                    "for more. A new or changed axis, without asking the others again")
    ap.add_argument("--max-calls", help="send only the whole tasks that fit in this many calls, those the "
                    "--decided file already holds counted")
    ap.add_argument("--decided", help="the file the output is appended to: a pair it holds is not asked again")
    ap.add_argument("--dry-run", action="store_true", help="print the requests, without the key; send nothing")
    ap.add_argument("--results", action="store_true", help="print each pair's current decision in --decided, or pending; send nothing")
    ap.add_argument("--list-models", action="store_true", help="print OpenRouter's decision models; no key is sent")
    try:
        args, unknown = ap.parse_known_args(argv)
    except argparse.ArgumentError as exc:                 # the option's name at most, never what came with it
        name = exc.argument_name if exc.argument_name in ("--model", "--axis", "--max-calls", "--decided", "--dry-run", "--results", "--list-models") else None
        usage(f"{name or 'the arguments'}: not usable as given; see --help")
    if unknown:                                           # never repeated: one may be a key given by mistake
        usage(f"{len(unknown)} unknown argument(s); the key is read from {KEY_VAR} alone")
    if args.list_models:
        if args.dry_run or args.results or args.tasks or args.model or args.axis or args.max_calls is not None or args.decided is not None:
            usage("--list-models goes alone: it asks OpenRouter for its list")
        return list_models(out, err)
    args.model = args.model or list(MODELS)
    if not 2 <= len(args.model) <= 3 or len(set(args.model)) != len(args.model) \
            or not all(MODEL.fullmatch(m) for m in args.model):
        usage("give two or three different --model, each MAKER/NAME")
    if args.max_calls is not None and not (args.max_calls.isascii() and args.max_calls.isdigit()):
        usage("--max-calls takes a whole number")
    cap = None if args.max_calls is None else int(args.max_calls)
    if not args.tasks:
        usage("give the tasks file")
    if args.results and (args.decided is None or args.dry_run or cap is not None):
        usage("--results takes the tasks file, --decided and the run's --model and --axis, nothing else")
    defs = definitions()
    if len(set(args.axis)) != len(args.axis) or not all(a in defs["axes"] for a in args.axis):
        usage("--axis takes different axes of definitions.json")
    try:
        tasks = read_tasks(args.tasks, defs, args.axis or None)
    except (OSError, UnicodeError) as exc:                # the kind of error alone: the path may be a key by mistake
        usage(f"the tasks file cannot be read ({type(exc).__name__})")
    except ValueError as exc:
        usage(str(exc))
    version, costs, prints = defs["version"], [], {axis: fingerprint(defs, axis) for axis in defs["axes"]}
    try:
        if args.decided is not None and not (args.dry_run or args.results):
            end_at_a_line(args.decided)
        decided, kept, before = read_decided(args.decided, defs, args.model) if args.decided is not None else ({}, {}, 0)
    except (OSError, UnicodeEncodeError) as exc:
        usage(f"the decided file cannot be read ({type(exc).__name__})")
    except ValueError as exc:
        usage(str(exc))
    if args.results:                                      # what the journal now says of each pair, for these models
        for task in tasks:
            pair = {"dataset": task["dataset"], "task": task["task"]}
            for axis in task["axes"]:
                line = decided.get((*pair.values(), axis, digest(task["state"]))) or {**pair, "axis": axis, "result": "pending"}
                print(json.dumps(line, ensure_ascii=False), file=out)
        return OK
    key = "" if args.dry_run else os.environ.get(KEY_VAR, "")
    if not args.dry_run and not key:
        usage(f"set {KEY_VAR} in the environment before starting; it is read from nowhere else")

    count = {"definitions": version, "models": args.model, "tasks": 0, "pairs": 0, "reused": 0, "agreed": 0,
             "disagreement": 0, "calls": 0, "calls_before": before, "kept": 0, "retries": 0, "chars": 0, "failed": 0, "unreadable": 0, "cost_usd": 0, "calls_with_cost": 0, "stopped": None,
             "skipped": []}
    # The whole tasks that fit the cap, picked once: what the dry run shows is what the run may send, whatever fails.
    for task in tasks:                                    # a pair decided before is not asked again
        task["digest"] = digest(task["state"])
        left = [a for a in task["axes"] if (task["dataset"], task["task"], a, task["digest"]) not in decided]
        count["reused"] += len(task["axes"]) - len(left)
        task["axes"] = left
        said = {m: kept.get((task["dataset"], task["task"], task["digest"], m), {}) for m in args.model}
        task["kept"] = {m: s for m, s in said.items() if all(a in s for a in left)}   # a model that answered them all
    tasks = [task for task in tasks if task["axes"]]
    fit, room = 0, None if cap is None else max(0, cap - before)                 # the cap is a total over the file
    for task in tasks:
        need = len(args.model) - len(task["kept"])
        if room is not None and need > room:
            count["stopped"] = "max-calls"
            break
        fit, room = fit + 1, room if room is None else room - need
    for n, task in enumerate(tasks[:fit], 1):
        said, failed = {axis: {} for axis in task["axes"]}, None
        for model in args.model:
            if model in task["kept"]:                     # it answered before its task failed: not called again
                count["kept"] += 1
                for axis in task["axes"]:
                    said[axis][model] = task["kept"][model][axis]
                continue
            url, raw = url_of(model), request(defs, task, model)
            count["calls"] += 1                           # the calls attempted, or shown
            count["chars"] += len(raw.decode())
            if args.dry_run:
                print(json.dumps({"definitions": version, "url": url, "headers": {"Authorization": "Bearer [REDACTED]"},
                                  "body": json.loads(raw)}, ensure_ascii=False), file=out)
                continue
            try:
                answers, cost = ask(url, raw, key, count)
            except Failed as exc:                         # the task stays unsure: its other models are not asked
                failed = exc
                count["failed"] += 1
                break
            if cost is not None:
                costs.append(cost)
            if answers is None:                           # it answered, and nothing reads: unsure, the others are asked
                count["unreadable"] += 1
            for axis in task["axes"]:
                asked = {q["id"]: read((answers or {}).get(q["id"])) for q in defs["axes"][axis]["questions"]}
                said[axis][model] = {"answer": combine(asked), "p": {qid: s.get("p") for qid, s in asked.items()}}
                refused = [qid for qid, s in asked.items() if s.get("refused")]
                if refused:                               # which questions, never the refusal's text: it may quote the task
                    said[axis][model]["refused"] = refused
                if answers is None:
                    said[axis][model]["unreadable"] = True
            line = {"dataset": task["dataset"], "task": task["task"], "model": model}
            if cost is not None:
                line["cost_usd"] = cost
            line.update(definitions=version, state=task["digest"], questions={a: prints[a] for a in task["axes"]},
                        answers={a: said[a][model] for a in task["axes"]})   # for a later run: its task may get no decision
            print(json.dumps(line, ensure_ascii=False), file=out, flush=True)   # journalled now, a line per answered call
        if failed and failed.stops:
            count["stopped"] = f"{failed} from {model}, dataset {task['dataset']}, task {task['task']}"
            break
        if not args.dry_run:                              # progress: a line per task, never its text
            print(f"{n}/{fit} {task['dataset']} {task['task']}: " + (f"skipped, {failed}" if failed else
                  f"{len(task['axes'])} pairs"), file=err, flush=True)
        if failed:                                        # its status alone: a body may hold task text
            count["skipped"].append({"dataset": task["dataset"], "task": task["task"], "model": model,
                                     "status": failed.status})
            continue
        count["tasks"] += 1
        count["pairs"] += len(task["axes"])
        if args.dry_run:
            continue
        for axis, models in said.items():
            result = result_of(models)
            count[result] += 1
            line = {"definitions": version, "dataset": task["dataset"], "task": task["task"], "axis": axis,
                    "state": task["digest"], "questions": prints[axis], "models": models, "result": result}
            if result == "agreed":
                line["answer"] = next(iter(models.values()))["answer"]
            print(json.dumps(line, ensure_ascii=False), file=out, flush=True)
    count["cost_usd"], count["calls_with_cost"] = round(sum(costs), 6), len(costs)
    if any(s["status"] in (400, 422) for s in count["skipped"]):
        print("HTTP 400 or 422: the endpoint may have refused the field that asks providers not to keep data "
              "(provider.data_collection: deny). It is never sent without that.", file=err)
    if args.dry_run:                                      # nothing was priced: the characters are its size
        del count["cost_usd"], count["calls_with_cost"]
    print(json.dumps(count, allow_nan=False), file=err)
    if args.dry_run:
        return PARTIAL if count["stopped"] else OK
    if count["calls"] and count["failed"] == count["calls"]:
        return NETWORK
    return PARTIAL if count["failed"] or count["unreadable"] or count["stopped"] else OK


if __name__ == "__main__":
    sys.exit(main())
