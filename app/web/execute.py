"""Running a recipe from the builder - here or on a host - and following it."""
from __future__ import annotations

import json
import os
import re
import secrets
import threading
import time
from flask import abort, jsonify, request, url_for
from nullius import execution, hosts, prerequisites, prices, providers, settings, workspace
from nullius.harbor import source as harbor_source
from nullius.standard.backends import boat
from nullius.standard.calls import ledger
from nullius.standard.pages import recipe as standard_recipe
from nullius.standard.runner import rerun, sets, suites

from .core import app
from . import shared


@app.route("/run", methods=["POST"])
def run_start():
    """Start a plan. The builder posts the recipe;
    the target is this machine or one of the Settings' hosts. ``workspace``:
    the workspace its jobs go into, made under that name when there is none,
    in place of the open one (the API sends it; the builder does not). Same guards
    as every mutation: form token, same origin, and a loopback client -
    running is writing to a machine."""
    shared._require_csrf()
    if not shared._local_client():
        abort(403, description="Runs are started from a browser on the application host only.")
    return start(request.get_json(silent=True) or {})


def start(body: dict):
    """``run_start`` past its guards: what the page posts, and what the API
    posts once its token is checked (``web/api.py``)."""
    recipe = body.get("recipe") if isinstance(body.get("recipe"), dict) else {}
    into = body.get("workspace")
    if into is not None and (not isinstance(into, str) or not into or workspace.slug(into) != into):
        return jsonify(ok=False, error="A workspace's name is lowercase letters, digits and dashes."), 400
    into = into or ""
    if recipe.get("harness") == standard_recipe.HARNESS:
        reviewed = str(body.get("reviewed") or "")
        if suites.find(str(recipe.get("benchmark") or "")):
            return _start_suite({k: v for k, v in recipe.items() if k not in ("only", "rest_of")}, into, reviewed)
        if reviewed:                             # Review showed a suite, gone since
            return jsonify(ok=False, error=stale(recipe, reviewed, None)), 409
        if "suite" in recipe:                    # the mark of a suite's run: its launch alone writes it
            return jsonify(ok=False, error="This recipe is one run of a suite: run the suite, or remove its suite field."), 400
        return _start_standard(recipe, into)
    where = str(body.get("where") or "local")
    host = None
    if where != "local":
        try:
            host = hosts.parse(where)
        except ValueError as e:
            return jsonify(ok=False, error=str(e)), 400
        if host.entry not in {h.entry for h in _hosts()}:
            return jsonify(ok=False, error=f"{where} is not one of the hosts in Settings"), 400
    if len(json.dumps(recipe)) > 200_000:
        return jsonify(ok=False, error="the recipe is too large to keep with the run"), 400
    if recipe.get("harness", "harbor") != "harbor":
        return jsonify(ok=False, error=providers.GONE), 400
    # A Harbor recipe runs its pin (nullius/harbor/source.py), or harbor on the target's PATH when unpinned.
    # Its agents speak chat: a provider that serves none is refused, model or not (command-builder-core.js, providerBlocker).
    offered, provider = providers.offered(["chat"]), str(recipe.get("provider") or "openrouter")
    if provider not in offered:
        names = [providers.label(p) for p in offered]
        return jsonify(ok=False, error=f"{providers.label(provider)} does not serve what this recipe's agent speaks. Choose "
                                       + ", ".join(names[:-1]) + (" or " if len(names) > 1 else "") + names[-1] + " on the Model step."), 400
    # One with a model to call needs its provider's key here (controls alone call none).
    missing = provider_problem(recipe.get("provider") or "openrouter", recipe.get("endpoint")) if body.get("model") else ""
    if missing:
        return jsonify(ok=False, error=missing), 400
    pin, problem = harbor_source.pin_of(recipe.get("harbor"))
    if problem:
        return jsonify(ok=False, error=problem), 400
    # a local task folder as the server reads it, absolute: the check runs from here, the part from its run directory
    tasks = str(body.get("tasks") or "")
    tasks = os.path.abspath(os.path.expanduser(tasks)) if tasks else ""
    plan = execution.Plan(name=str(body.get("name") or ""), script=str(body.get("script") or ""), host=host, tasks=tasks, harbor_pin=pin or {},
                          **credentials_for(recipe.get("provider") or "openrouter", recipe.get("endpoint")),     # none named: OpenRouter, as the builder reads it
                          model=str(body.get("model") or ""), jobs=[j for j in (body.get("jobs") or []) if isinstance(j, dict)],
                          parts=[{"id": re.sub(r"[^A-Za-z0-9_.-]", "_", str(p.get("id") or "")), "label": str(p.get("label") or ""), "script": str(p.get("script") or "")}
                                 for p in (body.get("parts") or []) if isinstance(p, dict)],
                          recipe=recipe)
    return _start(plan, into)


def credentials_for(provider, endpoint=None) -> dict:
    """Where a run's key and endpoint come from, as ``Plan`` fields, from the
    provider's record: a recipe on a preset run provider (OpenAI, OpenRouter, Anthropic) is
    sent to its own base, fixed, with its own key; one on a custom provider -
    or a provider this does not know - with that provider's base and key
    (``endpoint``, its id: none, MODEL_API_URL and MODEL_API_KEY), which such a
    run cannot go without. Every run is given its endpoint: a Harbor part's
    script requires API_URL."""
    if provider in providers.PROVIDERS and provider in providers.PRESETS:      # a run provider: never TypeSafe's key
        rec = providers.record(provider)
        return {"key_var": rec["key"], "url_var": "", "base_url": rec["base"]}
    url_var, key_var = providers.endpoint_vars(str(endpoint or "") if provider == "custom" else "")
    return {"key_var": key_var, "url_var": url_var, "base_url": ""}


def provider_problem(provider, endpoint=None) -> str:
    """Why a run cannot start here on this provider - its key, or for an
    OpenAI-compatible endpoint its URL, is not set in Settings, or the
    endpoint is gone - or "" when it can. The builder says the same before
    Run (command-builder-core.js, providerBlocker)."""
    if provider == "custom" and endpoint and not settings.ENDPOINT_ID.match(str(endpoint)):
        return "The recipe's endpoint is not an endpoint id: choose an endpoint on the Model step."
    p = providers.choice(provider, str(endpoint or "")) if provider in providers.PROVIDERS else "custom"   # as credentials_for reads one it does not know
    have = providers.available(os.environ)
    if p in have:
        return ""
    why = (f"{providers.label(p)} cannot run here: its URL, {providers.needs(p)}, holds a credential or is not an http(s) URL; "
           "put the key in the Key field in Settings." if p in providers.broken(os.environ)
           else f"{providers.label(p)} cannot run here: {providers.needs(p)} is not set in Settings.")
    if not have:
        return why + " Set a model key there to run the recipe."
    return why + " Choose " + " or ".join(providers.label(x) for x in have) + " on the Model step, or set it in Settings."


def roles_for(out: dict) -> dict:
    """By role, where its own provider's key and endpoint come from (``Plan.roles``): each the compiled
    recipe calls on a provider that is not the agent's (``recipe.compile``'s ``roles``)."""
    return {r: credentials_for(*providers.split(c)) for r, c in (out.get("roles") or {}).items()}


def run_provider(recipe: dict, out: dict) -> tuple:
    """(provider, endpoint) the compiled recipe's run calls as its own: the agent's, or for controls alone the
    judge's when it has one of its own (``recipe.compile``)."""
    return providers.split(out["provider"]) if out.get("provider") else (recipe.get("provider"), recipe.get("endpoint"))


def providers_problem(recipe: dict, out: dict) -> str:
    """Why a run of the compiled recipe cannot start here on one of its providers (``provider_problem``):
    the run's own (``recipe.compile``'s ``provider``), unless nothing calls a model, then each role's own."""
    for p, e in ([] if out.get("keyless") else [run_provider(recipe, out)]) \
            + [providers.split(c) for c in (out.get("roles") or {}).values()]:
        why = provider_problem(p, e)
        if why:
            return why
    return ""


def standard_plans(recipe: dict, out: dict, known) -> tuple:
    """([Plan], error): one plan per machine the standard recipe's *Where*
    names - its shard there - each a run of its own, or the error that keeps
    every one of them from starting. ``known``: the entries of Settings'
    hosts; a machine not among them is refused."""
    plans = []
    for sh in out["shards"]:
        host = None
        if sh["where"] != "local":
            host = hosts.parse(sh["where"])
            if host.entry not in known:
                return [], f"{sh['where']} is not one of the hosts in Settings"
        plans.append(execution.Plan(name=sh["name"], script=sh["script"], host=host, runner=standard_recipe.HARNESS,
                                    **credentials_for(*run_provider(recipe, out)), roles=roles_for(out), model=out["model"], jobs=sh["jobs"],
                                    parts=sh["parts"], recipe=recipe, docker=bool(out.get("docker")), keyless=bool(out.get("keyless")),
                                    licences=dict(out.get("licences") or {}) if host else {}))
    return plans, ""


def _start_standard(recipe: dict, into: str = ""):
    """The standard: compiled here from its definitions; on
    this machine, a host, or split over several - one run per machine, every
    one checked before any starts. ``into``: the workspace its jobs go into (``begin``)."""
    if len(json.dumps(recipe)) > 200_000:
        return jsonify(ok=False, error="the recipe is too large to keep with the run"), 400
    out = standard_recipe.compile(recipe, docker_unusable=docker_problem, boat_unusable=boat.unusable,
                                  boat_size_problem=boat_size_problem, unpriced=unpriced)
    if out["errors"]:
        return jsonify(ok=False, error=" ".join(e["message"] for e in out["errors"])), 400
    # a run of controls calls no model: it is handed no key, so none need be set
    missing = providers_problem(recipe, out)
    if missing:
        return jsonify(ok=False, error=missing), 400
    plans, problem = standard_plans(recipe, out, {h.entry for h in _hosts()})
    if problem:
        return jsonify(ok=False, error=problem), 400
    if len(plans) == 1:
        return _start(plans[0], into)
    started, problem, status = begin(plans, into)
    if problem:
        return jsonify(ok=False, error=problem), status
    return jsonify(ok=True, open=url_for("index", view="launch"), runs=[ex.summary() for ex in started],
                   **started[0].summary())


def stale(recipe: dict, reviewed, digest) -> str:
    """Why what Review showed of a suite (its digest, ``reviewed``) no longer holds, asked before any error of the
    compile: the suite is gone, or it compiles to ``digest`` now; "" when it holds or no suite was reviewed."""
    if not reviewed:
        return ""
    if not suites.find(str(recipe.get("benchmark") or "")):
        return "The suite reviewed is no longer in the catalogue: review the recipe again."
    return "The suite's runs changed since Review: review them again." if digest != reviewed else ""


def _start_suite(recipe: dict, into: str = "", reviewed: str = ""):
    """A suite: each member with each participant an ordinary run of its own (``recipe.compile``'s ``runs``), every
    one checked - its own providers' keys, its plan - before any starts; then one launch of them all, a queue: each
    run waits for the one before it (``execution.Plan.after``). The members' task sets are made or reused here,
    under each benchmark's sets lock, and each run is bound to its list's hash. The runs go into the suite's own
    workspace, opened so the Runs page shows them; another ``into`` is refused. ``reviewed``: the digest
    Review showed (the page's, or the API's check), required, refused when the suite compiles to another now.
    The launch is one queue (``execution.Plan.queue``): an id of its own in every run, which the Runs page
    groups by; a name a suite's launch has had is refused."""
    if len(json.dumps(recipe)) > 200_000:
        return jsonify(ok=False, error="the recipe is too large to keep with the run"), 400
    out = standard_recipe.compile(recipe, docker_unusable=docker_problem, boat_unusable=boat.unusable,
                                  boat_size_problem=boat_size_problem, unpriced=unpriced)
    if out["errors"]:
        said = " ".join(e["message"] for e in out["errors"])
        # what Review showed, changed or gone since (a compile that lost its suite): not a new request's fault
        if reviewed and (out.get("suite") or {}).get("digest") != reviewed:
            return jsonify(ok=False, error=f"{stale(recipe, reviewed, (out.get('suite') or {}).get('digest'))} {said}"), 409
        return jsonify(ok=False, error=said), 400
    info = out["suite"]
    if into and into != info["workspace"]:
        return jsonify(ok=False, error=f"A suite's runs go into its own workspace, {info['workspace']}."), 400
    if not reviewed:
        return jsonify(ok=False, error="A suite starts from its Review: send the digest it showed as \"reviewed\"."), 400
    if reviewed != info["digest"]:
        return jsonify(ok=False, error="The suite's runs changed since Review: review them again."), 409
    for run in out["runs"]:
        missing = providers_problem(run["recipe"], run["out"])
        if missing:
            return jsonify(ok=False, error=missing), 400
    s = suites.find(recipe["benchmark"])         # read again: gone or another since the compile, nothing is frozen
    if not s or (s["key"], s["version"], s["hash"]) != (info["key"], info["version"], info["hash"]):
        return jsonify(ok=False, error=stale(recipe, reviewed, None)), 409
    try:
        entries = suites.freeze(s, standard_recipe._all()["benchmark"], [run["member"] for run in out["runs"]])
    except suites.Refused as e:
        return jsonify(ok=False, error=f"{e}."), 409
    except OSError as e:
        return jsonify(ok=False, error=f"The suite's task sets could not be saved ({e.strerror or e})."), 503
    plans = []
    for run in out["runs"]:
        if sets.latest(entries[run["benchmark"]])["hash"] != run["recipe"]["suite"]["set_hash"]:
            return jsonify(ok=False, error="The suite's task sets changed since Review: review them again."), 409
        made, problem = standard_plans(run["recipe"], run["out"], set())
        if problem:
            return jsonify(ok=False, error=problem), 400
        plans += made
    name = str(recipe.get("name") or "")
    queue = f"{name}-{secrets.token_hex(4)}"
    for before, plan in zip([None] + plans, plans):
        plan.queue, plan.queue_runs, plan.after, plan.queue_recipe = queue, [p.name for p in plans], before.name if before else "", recipe
        for j in plan.jobs:
            j["launch"] = queue
    with _SUITES:                                # one launch at a time takes a suite's name
        if any((e.plan.queue_recipe or {}).get("name") == name or e.plan.name == name for e in list(execution.EXECUTIONS.values())):
            return jsonify(ok=False, error=f"{name} is a launch already: give this one another name."), 409
        started, problem, status = begin(plans, info["workspace"])
    if problem:
        return jsonify(ok=False, error=problem), status
    ws = workspace.load(shared.WS_HOME, info["workspace"])
    if ws is not None and workspace.readable(ws):
        shared.open_workspace(ws)                # the Runs page shows the launch at once
    return jsonify(ok=True, open=url_for("index", view="launch"), runs=[ex.summary() for ex in started], **started[0].summary())


_SUITES = threading.Lock()


_RESTS = threading.Lock()
RESTS = ".suite-rests.json"                    # in the runs folder: by first launch, each rest's runs and what the suite had spent before it


def _rests(root: str) -> dict:
    """The rests started under the runs folder *root*: {first launch's queue: [{"before": USD, "runs": [names]}]}.
    {} when none was; OSError or ValueError when the file is there and cannot be read."""
    try:
        with open(os.path.join(root, RESTS), encoding="utf-8") as fh:
            got = json.load(fh)
    except FileNotFoundError:
        return {}
    if not isinstance(got, dict):
        raise ValueError("not a rests file")
    return got


def _spent(ex) -> float:
    """What the run *ex* spent of its cap, by its jobs' own account (``rerun.budget``); its whole share where a
    job cannot say."""
    share = (ex.plan.recipe or {}).get("max_usd")
    share = float(share) if isinstance(share, (int, float)) and not isinstance(share, bool) else 0.0
    spent = 0.0
    for j in ex.plan.jobs:
        folder = os.path.join(ex.dir, "jobs", str(j.get("name")))
        if not os.path.isdir(folder):
            continue                             # never started: nothing spent
        try:
            got = rerun.spent(folder)            # a run stopped before its result: its first ledger
        except (OSError, ValueError, TypeError, KeyError):
            got = None
        if got is None:
            return share
        spent += got
    return spent


def _unheld(root: str, queue: str, name: str) -> bool:
    """Whether the runs folder *root* holds a run this process does not - its record could not be read at the
    restart - that is of a rest of the launch *queue*, by its plan, or, that unreadable too, by its name."""
    held = {e.plan.name for e in execution.EXECUTIONS.values() if e.root == root}
    try:
        names = [n for n in os.listdir(root) if n not in held and os.path.isdir(os.path.join(root, n))]
    except OSError:
        return False
    for n in names:
        try:
            with open(os.path.join(root, n, execution.PLAN), encoding="utf-8") as fh:
                of = (json.load(fh).get("queue_recipe") or {}).get("rest_of") or {}
            if of.get("queue") == queue:
                return True
        except (OSError, ValueError, AttributeError):
            if name and n.startswith(f"{name}-rest"):
                return True
    return False


def rest(queue: str) -> dict:
    """What "Run the rest" of the suite's launch *queue* has to go on: {"root": the first launch's queue,
    "recipe": the suite's own as this launch kept it, or None, "marks": {(member, participant): what its run was
    marked with} for each whose last run - in that launch or a rest of it - did not finish, "open": whether one
    of those launches has a run that has not ended, "ceiling": the first launch's spending cap, or None,
    "family": the runs of those launches}. Its members are the records' (a run held
    without its plan included, ``execution._lost``); a rest whose record
    could not be read at the restart keeps it open (``_unheld``)."""
    of = lambda e: (e.plan.queue_recipe or {}).get("rest_of") if isinstance((e.plan.queue_recipe or {}).get("rest_of"), dict) else {}
    mine = [e for e in execution.EXECUTIONS.values() if e.plan.queue == queue]
    root = next((of(e)["queue"] for e in mine if of(e).get("queue")), queue)
    family = sorted((e for e in execution.EXECUTIONS.values() if e.plan.queue and root in (e.plan.queue, of(e).get("queue"))), key=lambda e: e.started or 0)
    recipe = next((e.plan.queue_recipe for e in mine if (e.plan.queue_recipe or {}).get("benchmark")), None)
    last = {}
    for e in family:
        m = (e.plan.recipe or {}).get("suite") or {}
        if m.get("member"):
            last[(m["member"], m.get("who"))] = (e.state, m)
    ceiling = next((of(e)["max_usd"] for e in mine if of(e).get("queue")), (recipe or {}).get("max_usd"))
    ceiling = float(ceiling) if isinstance(ceiling, (int, float)) and not isinstance(ceiling, bool) and ceiling > 0 else None
    return {"root": root, "recipe": recipe, "marks": {k: m for k, (state, m) in last.items() if state != "done"},
            "open": any(execution.queue_open(e) for e in {e.plan.queue: e for e in family}.values())
                    or bool(mine) and _unheld(mine[0].root, root, str((recipe or {}).get("name") or "").split("-rest")[0]),
            "ceiling": ceiling, "family": family}


def rest_of(queue: str):
    """"Run the rest" of a suite's launch that ended: a new launch of the runs whose last run did not finish -
    cancelled, stopped or failed - from the suite's own recipe as that launch kept it. Its cap is what is left
    of the first launch's ceiling, shared between its runs: the launch and its rests never spend more than
    that ceiling in all. What the suite had spent is kept with each rest (``RESTS``), so
    deleting an ended launch gives nothing back; a rest whose runs were deleted leaves it unknown, and the next is refused.
    One at a time: refused while the launch or a rest of it is open, when all finished,
    when nothing is left of the ceiling, and when a run's benchmark, participant, backend or the members unsupported
    for its agent are no longer what was reviewed, or it no longer runs."""
    with _RESTS:
        try:
            return _rest_of(queue)
        except (OSError, ValueError) as e:      # the rests file: what earlier rests spent cannot be told
            return jsonify(ok=False, error=f"What the suite has spent could not be read ({getattr(e, 'strerror', None) or e}): the rest was not started."), 503


def _rest_of(queue: str):
    runs = [e for e in execution.EXECUTIONS.values() if e.plan.queue == queue]
    r = rest(queue)
    if not runs or not r["recipe"]:
        abort(404)
    if r["open"]:
        return jsonify(ok=False, error="The launch has runs that have not ended: stop the suite first." if execution.queue_open(runs[0]) else
                       "The rest of this launch is running already.", ), 409
    marks = r["marks"]
    if not marks:
        return jsonify(ok=False, error="Every run of the launch finished."), 409
    left, book, spent = None, _rests(runs[0].root), 0.0
    chain = book.get(r["root"]) or []
    if r["ceiling"] is not None:
        spent = sum(_spent(e) for e in r["family"])
        if chain:                                # the launches before the last rest may be deleted: it kept what they had spent
            last, held = chain[-1], {e.plan.name: e for e in r["family"]}
            if not set(last["runs"]) <= set(held):
                return jsonify(ok=False, error="A run of this launch's last rest was deleted, so what the suite spent cannot be told: "
                                               "launch the suite again from the builder."), 409
            spent = max(spent, last["before"] + sum(_spent(held[n]) for n in last["runs"]))
        elif not set(runs[0].plan.queue_runs) <= {e.plan.name for e in r["family"]}:
            # before the first rest nothing kept what the launch's runs spent: one deleted alone took its spending with it
            return jsonify(ok=False, error="A run of this launch was deleted, so what the suite spent cannot be told: "
                                           "launch the suite again from the builder."), 409
        left = round(r["ceiling"] - spent, 6)
    if left is not None and left <= 0:
        return jsonify(ok=False, error="The suite's spending cap is spent: nothing is left for the rest."), 409
    base = str(r["recipe"].get("name") or "")
    taken = {(e.plan.queue_recipe or {}).get("name") for e in execution.EXECUTIONS.values()}
    name = next(n for n in (f"{base}-rest" + (f"-{i}" if i > 1 else "") for i in range(1, 1000)) if n not in taken)
    # the version the launch ran, never the suite's default now: gone, the rest is no longer what was reviewed
    versions = {(m.get("key"), m.get("version")) for m in marks.values()}
    ref = "@".join(next(iter(versions))) if len(versions) == 1 and all(isinstance(x, str) for x in next(iter(versions))) else ""
    if not ref or not suites.find(ref):
        return jsonify(ok=False, error="The suite version this launch ran is no longer here: review the suite again in the builder."), 409
    recipe = dict(r["recipe"], benchmark=ref, name=name, only=[list(k) for k in marks], rest_of={"queue": r["root"], "max_usd": r["ceiling"]},
                  **({"max_usd": left} if left is not None else {}))
    out = standard_recipe.compile(recipe, docker_unusable=docker_problem, boat_unusable=boat.unusable,
                                  boat_size_problem=boat_size_problem, unpriced=unpriced)
    # a run no longer what was reviewed is never dropped or refused unsaid, the last one neither: before any error
    # of the compile, which a change since (another backend, say) may have caused
    if {tuple(x) for x in (out.get("suite") or {}).get("pairs", ())} != set(marks):
        return jsonify(ok=False, error="A run of the launch is no longer what was reviewed: review the suite again in the builder."), 409
    members = lambda record: [x["member"] for x in record] if record is not None else None
    for run in out["suite"]["planned"]:
        mark = marks[(run["member"], run["who"])]
        was = suites.marked(mark.get("mark")) or {}
        now = [x for x in out["suite"]["unsupported"] if x["who"] == run["who"]]
        # the backend reviewed (another agent's need may have gone), and the members unsupported for its agent, by id
        if was.get("pin") != run["pin"] or was.get("hash") != out["suite"]["hash"] \
                or (mark.get("bound") or {}).get("backend") != run["backend"] \
                or members(suites.recorded(mark.get("unsupported"))) != members(suites.recorded(now)):
            return jsonify(ok=False, error=f"{run['name']} is no longer what was reviewed: review the suite again in the builder."), 409
    if out["errors"]:
        return jsonify(ok=False, error=" ".join(e["message"] for e in out["errors"])), 400
    # what the suite had spent before this rest, kept beside the runs: it outlives the launches it counted
    path = os.path.join(runs[0].root, RESTS)
    if left is None:                             # no ceiling: nothing to keep
        return _start_suite(recipe, "", out["suite"]["digest"])
    try:
        execution.ondisk.write_whole(path, json.dumps({**book, r["root"]: chain + [{"before": spent, "runs": [run["name"] for run in out["runs"]]}]}))
    except OSError as e:
        return jsonify(ok=False, error=f"What the suite has spent could not be saved ({e.strerror or e}): the rest was not started."), 503
    started = _start_suite(recipe, "", out["suite"]["digest"])
    if not (started[0] if isinstance(started, tuple) else started).get_json().get("ok"):
        try:
            execution.ondisk.write_whole(path, json.dumps(book))
        except OSError:
            pass                                 # an entry of runs that never were: the next rest is refused, not overspent
    return started


_PRICED = {"at": float("-inf"), "rows": {}}


def unpriced(models: list) -> list:
    """Which of ``models`` have no price in the user's list (``nullius.prices``): what a recipe with a spending
    cap is told at its Limits step, since a run with a cap is refused without a price for each model it calls."""
    if time.monotonic() - _PRICED["at"] > 5:     # the builder asks at every keystroke: the list is read at most every five seconds
        _PRICED.update(at=time.monotonic(), rows=prices.table())
    return [m for m in models if m not in _PRICED["rows"]]


_BOAT = {"at": 0.0, "key": None, "account": {}}


def boat_account() -> dict:
    """What Boat's limits say of this account, kept a minute for the same key and asked briefly:
    {types: {size: why it cannot start one, or None}, slots: VMs at once or None}. Empty without a key;
    a Boat that does not answer says nothing, so every size is offered and Run says the rest."""
    k = boat.key()
    if not k:
        return {}
    if time.time() - _BOAT["at"] > 60 or _BOAT["key"] != hash(k):
        client = boat.Client(k, timeout=5)
        limits = client.limits()
        _BOAT.update(at=time.time(), key=hash(k), account={"types": boat.machine_types(client, limits),
                                                          "slots": boat.slots(client, limits)})
    return _BOAT["account"]


def boat_sizes() -> dict:
    """{size: why this account cannot start it}, the sizes it can start left out."""
    return {t: why for t, why in (boat_account().get("types") or {}).items() if why}


def boat_size_problem(size: str):
    return boat_sizes().get(size)


def docker_problem():
    """Why docker cannot run containers on this machine, or None; kept for a
    minute (``prerequisites.docker_here``)."""
    return prerequisites.docker_here()


def begin(plans: list, into: str = "") -> tuple:
    """Start ``plans``, each checked before any starts: (the runs, "", 200), or
    ([], why not, its status) and nothing started. ``into``: the workspace
    their jobs go into, the open one when empty (``shared.adopt_runs``)."""
    if into:
        dest = os.path.join(shared.WS_HOME, into)
        manifest = os.path.join(dest, "workspace.json")
        lock = os.path.join(shared.WS_HOME, f".{into}.lock")
        home = os.path.realpath(shared.WS_HOME)
        if any(os.path.islink(path) or os.path.commonpath([home, os.path.realpath(path)]) != home for path in (dest, manifest)):
            return [], "A launch workspace must be inside the workspaces folder and cannot be a symbolic link.", 400
        if ((os.path.exists(dest) and not os.path.isdir(dest)) or (os.path.exists(manifest) and not os.path.isfile(manifest))
                or os.path.islink(lock) or (os.path.exists(lock) and not os.path.isfile(lock))):
            return [], "The launch workspace conflicts with an existing file or folder.", 400
    for plan in plans:
        problem = plan.check()
        if problem:
            return [], problem, 400
        if any(e.plan.name == plan.name for e in execution.active()):
            return [], f"{plan.name} is running already", 409
    prepared = [execution.Execution(plan) for plan in plans]
    saving = (lambda error: (f"The run's record could not be saved ({error.strerror or error}). "
                             f"Check the permissions and free space of {execution.runs_root()}, then retry."))
    # Each name held by this launch alone before anything is written under it
    try:
        execution.reserve(prepared)
    except execution.NameTaken as error:
        return [], str(error), 409
    except OSError as error:
        return [], saving(error), 503
    # Records, then the workspace, then the decision (``start_all``): a
    # refused record leaves the workspace untouched, and no run starts, now or
    # after a restart, before its root is saved and its record names where.
    # Until the decision a refusal takes back the roots it added while it
    # still holds the names, so a retry's are its own.
    added, unfinished, kept, step = [], [], [], "record"

    def adopt():
        nonlocal step
        step = "workspace"
        shared.adopt_runs(prepared, into, persist=False, added=added)
        step = "record"

    def undo():
        nonlocal step
        step = "refused" if step == "record" else "refused-workspace"
        unfinished.extend(_unadopt(added))

    try:
        execution.start_all(prepared, reserved=True, then=adopt, undo=undo, kept=kept)
    except execution.Undecided as error:
        return [], f"The launch could not be confirmed ({error.__cause__ or error}). A restart starts it if it was saved.", 503
    except BaseException as error:
        if not step.startswith("refused"):
            raise                                       # decided: it runs, whatever failed after
        unfinished += [f"{d} could not be removed: retry the launch." for d in kept]
        if isinstance(error, ValueError):
            return [], " ".join([str(error)] + unfinished), 400
        if not isinstance(error, OSError):
            raise
        why = saving(error) if step == "refused" else (f"The launch workspace could not be saved ({error.strerror or error}). "
                                                       "Check its permissions and free space, then retry.")
        return [], " ".join([why] + unfinished), 503
    return prepared, "", 200


def _unadopt(added) -> list:
    """The roots a refused launch added (``shared.adopt_roots``), out of each
    workspace again (``workspace.take_back``); the one open shows it without
    being opened again. One line per workspace that still lists some, or may."""
    left = []
    for ws, roots in added:
        try:
            where, done = workspace.take_back(shared.WS_HOME, ws, roots)
        except Exception:
            where, done = ws, "unknown"
        if done == "kept":
            left.append(f"Workspace {where.label} could not drop {', '.join(roots)}: retry the launch.")
        elif done == "unknown":
            left.append(f"Workspace {ws.label} may still list {', '.join(roots)}.")
        shown = shared.STATE["workspace"]
        if done == "taken" and shown is not None and (shown is ws or (shown.uid, shown.folder) == (where.uid, where.folder)):
            shown.roots = where.roots
            shared.set_source(shown.roots, shown.label)
            shared.STATE["job_roots"] = workspace.walked(shown)
    return left


def _start(plan: execution.Plan, into: str = ""):
    started, problem, status = begin([plan], into)
    if problem:
        return jsonify(ok=False, error=problem), status
    summary, jobs = started[0].summary(), plan.jobs
    destination = url_for("job", job_id=str(jobs[0].get("name"))) if len(jobs) == 1 else url_for("index", view="launch")
    return jsonify(ok=True, open=destination, **summary)


REASON_MAX = 200


def again_offer(job, ex) -> dict | None:
    """What the job's page offers to run its tasks again: {"where": the machine it ran on} when the server can,
    {"why": one line} when it cannot - no record of where it ran (``ex``: the run that writes this very folder,
    ``shared.run_on_page``, none when two do), still running, merged from its shards' jobs, its host gone from Settings - and None for a
    job that is not the standard's."""
    if not job.standard:
        return None
    if job.merged_from:
        return {"why": "Merged from its shards' jobs: run a task again in its shard's job."}
    if ex is None or ex.plan.runner != standard_recipe.HARNESS:
        return {"why": "Not started from here: no record of where it ran."}
    if ex.state in execution.ALIVE or job.is_running or job.is_preparing:
        return {"why": "Still running: more tasks can be started once it has ended."}
    if execution.queue_open(ex):
        return {"why": "One of a suite's runs: more tasks can be started once every run of its launch has ended."}
    if ex.plan.host is not None and ex.plan.host.entry not in {h.entry for h in _hosts()}:
        return {"why": f"Its host, {ex.plan.host.label}, is no longer in Settings."}
    return {"where": ex.plan.host.label if ex.plan.host else "this machine"}


@app.route("/job/<job_id>/rerun", methods=["POST"])
def job_rerun(job_id):
    """Run the trials the job page ticked again, in the job, where its run ran: this machine, or the host the
    run was sent to (``Execution.again``); a task it planned with no result runs there too. Same guards as Run.
    Refused, and nothing started, for a job the page offers no button for (``again_offer``), a trial the job
    does not hold, a host that no longer holds the job, or a provider whose key is not set here."""
    shared._require_csrf()
    if not shared._local_client():
        abort(403, description="Runs are started from a browser on the application host only.")
    j = shared._find_job(shared._jobs_for_request(), job_id)
    if j is None:
        abort(404)
    ex = shared.run_on_page(job_id, j)
    offer = again_offer(j, ex)
    if offer is None or offer.get("why"):
        return jsonify(ok=False, error=(offer or {}).get("why") or "Only a job of the Nullius standard is run again."), 409
    body = request.get_json(silent=True) or {}
    from . import runs as runs_web
    held = {t.trial_name for t in j.trials} | {t for w in runs_web.waiting_of(j) for t in w["trials"]}   # and the tasks with no result
    picked = list(dict.fromkeys(t for t in body.get("trials") or [] if isinstance(t, str))) if isinstance(body.get("trials"), list) else []
    if not picked:
        return jsonify(ok=False, error="Tick the tasks to run again."), 400
    unknown = [t for t in picked if t not in held]
    if unknown:
        return jsonify(ok=False, error=f"{job_id} holds no trial {', '.join(unknown[:3])}"), 400
    reason = " ".join(str(body.get("reason") or "").split())
    if len(reason) > REASON_MAX:
        return jsonify(ok=False, error=f"The reason is one line of at most {REASON_MAX} characters."), 400
    budget = job_cap(j, ex)                     # one cap for the job: this run has what the runs before it left
    set_here = (ex.caps or {}).get(job_id)
    settle = (job_id, set_here) if set_here is not None and budget is not None and not budget["changed"] else None
    if budget and budget["closed"]:
        said = rerun.spent_out(budget, "change it to run more.")
        return jsonify(ok=False, error=said[0].upper() + said[1:]), 409
    recipe = ex.plan.recipe or {}
    # the providers Run asked for, as the recipe compiles now: the run's own and each role's
    missing = "" if ex.plan.keyless else providers_problem(dict(recipe, provider=recipe.get("provider") or "openai"),
                                                           standard_recipe.compile(recipe))
    if missing:
        return jsonify(ok=False, error=missing), 400
    gone = ex.holds(job_id)
    if gone:
        return jsonify(ok=False, error=gone), 409
    n = 1 + sum(1 for p in ex.plan.parts if p.get("again"))
    try:
        ex.again(standard_recipe.again(job_id, picked, reason=reason, max_usd=budget["max_usd"] if budget and budget["changed"] else None, n=n),
                 settle=settle)              # with the record that starts it, as the run holds the cap then
    except ValueError as e:
        return jsonify(ok=False, error=str(e)), 409
    except execution.Unreadable as e:
        return jsonify(ok=False, error=f"{e}. Nothing was started."), 503
    except OSError as e:
        return jsonify(ok=False, error=f"The run's record could not be saved ({e.strerror or e}): nothing was started. "
                                       f"Check the permissions and free space of {ex.dir}, then retry."), 503
    return jsonify(ok=True, **ex.summary())


def job_cap(job, ex) -> dict | None:
    """The job's one spending cap as its page shows it and its next run has it (``rerun.budget``): the cap
    set on the page (``Execution.caps``) where it differs from the job's own, else the job's. None for a job
    with no cap. Nothing is written: a rerun drops the page's cap the job now holds (``Execution.again``)."""
    if not job.standard:
        return None
    set_here = (ex.caps or {}).get(job.job_id) if ex is not None else None
    try:
        got = rerun.budget(job.dir, cap=set_here)
    except (OSError, ValueError, TypeError, KeyError):
        return None
    return got


@app.route("/job/<job_id>/cap", methods=["POST"])
def job_cap_change(job_id):
    """A new spending cap for the whole job, from its next run on: kept in its run's record (``Execution.caps``) and
    handed to that run as ``rerun --max-usd``. Refused where the page offers no next run (``again_offer``: a run
    of the job under way), and for a cap at or under what the job has spent, when that is known."""
    shared._require_csrf()
    if not shared._local_client():
        abort(403, description="Runs are started from a browser on the application host only.")
    j = shared._find_job(shared._jobs_for_request(), job_id)
    if j is None:
        abort(404)
    ex = shared.run_on_page(job_id, j)
    offer = again_offer(j, ex)
    if offer is None or offer.get("why"):
        return jsonify(ok=False, error=(offer or {}).get("why") or "Only a job of the Nullius standard has a cap to change."), 409
    try:
        cap = float((request.get_json(silent=True) or {}).get("max_usd"))
    except (TypeError, ValueError):
        cap = -1.0
    if not 0 < cap < float("inf"):
        return jsonify(ok=False, error="The spending cap is an amount in USD above zero."), 400
    now = rerun.budget(j.dir, cap=cap)
    # nothing left (float noise included), or a cap that reads as the spend the page shows; a spend that is unknown
    # is not checked: the job's next run is refused until it is known
    if not now.get("unknown") and (now["left_usd"] <= 0 or ledger.usd(cap) == ledger.usd(now["spent_usd"])):
        return jsonify(ok=False, error=f"The cap must be above what this run has spent, {ledger.usd(now['spent_usd'])} USD."), 400
    with ex._turn:
        if ex.deleted:
            return jsonify(ok=False, error=f"{ex.plan.name} was deleted: the cap was not changed."), 409
        caps = {k: v for k, v in (ex.caps or {}).items() if k != job_id}
        ex.caps = caps if not now["changed"] else dict(caps, **{job_id: cap})
        ex._save()
    return jsonify(ok=True, max_usd=cap, left_usd=None if now.get("unknown") else now["left_usd"])


@app.route("/run/<run_id>")
def run_status(run_id):
    """State and log lines from ``since`` on; the page polls this."""
    ex = execution.EXECUTIONS.get(run_id)
    if ex is None:
        abort(404)
    since = request.args.get("since", type=int) or 0
    job_id = request.args.get("job")
    if job_id is not None and job_id not in {str(j.get("name")) for j in ex.plan.jobs}:
        abort(404)
    return jsonify(**ex.summary(job_id), log=ex.tail(since))


@app.route("/run/<run_id>/continue", methods=["POST"])
def run_continue(run_id):
    """The answer to a pause: go on with the next agent."""
    shared._require_csrf()
    if not shared._local_client():
        abort(403)
    ex = execution.EXECUTIONS.get(run_id)
    if ex is None:
        abort(404)
    ex.continue_()
    return jsonify(ok=True, **ex.summary())


@app.route("/run/<run_id>/stop", methods=["POST"])
def run_stop(run_id):
    shared._require_csrf()
    if not shared._local_client():
        abort(403)
    ex = execution.EXECUTIONS.get(run_id)
    if ex is None:
        abort(404)
    if not execution.stop(ex):                   # a suite's Stop is its whole queue's, saved before its runs are told
        return jsonify({**ex.summary(), "ok": False, "error": "The Stop could not be saved, so no run was told: stop it again."}), 503
    return jsonify(ok=True, **ex.summary())


def _hosts():
    try:
        return hosts.parse_list(os.environ.get("HOSTS", ""))
    except ValueError:
        return []
