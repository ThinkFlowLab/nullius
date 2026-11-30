"""Running a recipe from the builder - here or on a host - and following it."""
from __future__ import annotations

import json
import os
import re
import time
from flask import abort, jsonify, request, url_for
from nullius import execution, hosts, prerequisites, prices, providers, settings, workspace
from nullius.harbor import source as harbor_source
from nullius.standard.backends import boat
from nullius.standard.pages import recipe as standard_recipe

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
                                    **credentials_for(recipe.get("provider"), recipe.get("endpoint")), model=out["model"], jobs=sh["jobs"],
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
    missing = "" if out.get("keyless") else provider_problem(recipe.get("provider"), recipe.get("endpoint"))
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
        if os.path.exists(os.path.join(execution.runs_root(), plan.name)):
            return [], execution.name_taken(plan.name), 409
    prepared = [execution.Execution(plan) for plan in plans]
    # Save the destination before any worker can run. Its name goes into
    # the first run record, rather than a second write after launch.
    try:
        shared.adopt_runs(prepared, into, persist=False)
    except ValueError as error:
        return [], str(error), 400
    except OSError:
        return [], "The launch workspace could not be saved. Check its permissions and free space, then retry.", 503
    for ex in prepared:
        execution.EXECUTIONS[ex.id] = ex
        ex.start()
    return prepared, "", 200


def _start(plan: execution.Plan, into: str = ""):
    started, problem, status = begin([plan], into)
    if problem:
        return jsonify(ok=False, error=problem), status
    summary, jobs = started[0].summary(), plan.jobs
    destination = url_for("job", job_id=str(jobs[0].get("name"))) if len(jobs) == 1 else url_for("index", view="launch")
    return jsonify(ok=True, open=destination, **summary)


@app.route("/run/<run_id>")
def run_status(run_id):
    """State and log lines from ``since`` on; the page polls this."""
    ex = execution.EXECUTIONS.get(run_id)
    if ex is None:
        abort(404)
    since = request.args.get("since", type=int) or 0
    return jsonify(**ex.summary(), log=ex.tail(since))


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
    ex.stop()
    return jsonify(ok=True, **ex.summary())


def _hosts():
    try:
        return hosts.parse_list(os.environ.get("HOSTS", ""))
    except ValueError:
        return []
