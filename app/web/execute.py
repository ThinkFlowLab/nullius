"""Running a recipe from the builder - here or on a host - and following it."""
from __future__ import annotations

import json
import os
import re
import threading
import time
from flask import abort, jsonify, request, url_for
from nullius import execution, hosts, ondisk, prerequisites, prices, providers, settings, workspace
from nullius.harbor import source as harbor_source
from nullius.standard.backends import boat
from nullius.standard.calls import ledger
from nullius.standard.pages import recipe as standard_recipe
from nullius.standard.requirements import network_requirements
from nullius.standard.runner import rerun

from .core import app
from . import shared


@app.route("/run", methods=["POST"])
def run_start():
    """Start a plan. The builder posts the recipe;
    the target is this machine or one of the Settings' hosts. ``workspace``:
    the workspace its jobs go into, made under that name when there is none,
    in place of the open one (the API sends it; the builder does not). Same guards
    as every mutation: form token, same origin, and a loopback client -
    running is writing to a machine. A recipe of the standard is checked here
    as the API checks it (``checked``, ``review_problem``), ``confirm`` being the
    yes to its question: a page is not trusted to have asked. A Harbor recipe's
    machine is asked again too; its question is the page's alone. A 409 says
    ``ready``, ``machines`` and, for the standard, the question (``confirm``)."""
    shared._require_csrf()
    if not shared._local_client():
        abort(403, description="Runs are started from a browser on the application host only.")
    return start(request.get_json(silent=True) or {}, review=True)


def start(body: dict, review: bool = False):
    """``run_start`` past its guards: what the page posts, and what the API
    posts once its token is checked (``web/api.py``). A recipe of the standard
    posted with no ``name`` is named here (``stamped``). ``review``: what Review
    asks of it is asked here, which the API has done by then."""
    recipe = body.get("recipe") if isinstance(body.get("recipe"), dict) else {}
    into = body.get("workspace")
    if into is not None and (not isinstance(into, str) or not into or workspace.slug(into) != into):
        return jsonify(ok=False, error="A workspace's name is lowercase letters, digits and dashes."), 400
    into = into or ""
    if recipe.get("harness") == standard_recipe.HARNESS:
        if not body.get("name"):
            recipe = {**recipe, "name": stamped(recipe)}
        return _start_standard(recipe, into, review, body.get("confirm"))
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
    # its machine asked again, as Review asked it; its question is the page's alone (command-builder-core.js, runnable)
    if review:
        from . import builder          # here: builder imports this module
        asked = builder.prerequisites_of({"recipe": {**recipe, "where": where}})
        if not asked["ready"]:
            return jsonify(ok=False, error=review_problem(False, "", None), machines=asked["machines"], ready=False), 409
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
    provider's record: a recipe on a preset run provider (OpenAI, OpenRouter, Anthropic, Google) is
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
                                    licences=(out.get("licences") or {}) if host else {}))
    return plans, ""


def stamped(recipe: dict) -> str:
    """A new run's name: its recipe's name and the second, so a second Run is a run of its own."""
    return f"{recipe.get('name') or ''}-{time.strftime('%m%d-%H%M%S')}"


def review_problem(ready: bool, question: str, confirm) -> str:
    """Why a recipe that compiles is not started, or "": a machine lacks a prerequisite, or the question
    Review asks is not answered, only ``confirm`` true being a yes. The API's start and the page's Run
    refuse it alike, with 409."""
    if not ready:
        return "A machine lacks what this recipe needs: see machines."
    if question and confirm is not True:
        return question + " Send \"confirm\": true to start it."
    return ""


def _start_standard(recipe: dict, into: str = "", review: bool = False, confirm=None):
    """The standard: compiled here from its definitions (``checked``); on
    this machine, a host, or split over several - one run per machine, every
    one checked before any starts. ``into``: the workspace its jobs go into (``begin``).
    ``review``: its machines are asked too, and its question answered by ``confirm`` (``review_problem``)."""
    if len(json.dumps(recipe)) > 200_000:
        return jsonify(ok=False, error="the recipe is too large to keep with the run"), 400
    doc, out = checked(recipe, machines=review)
    if doc["errors"]:
        return jsonify(ok=False, error=" ".join(doc["errors"])), 400
    plans, problem = standard_plans(recipe, out, {h.entry for h in _hosts()})
    if problem:
        return jsonify(ok=False, error=problem), 400
    problem = review and review_problem(doc["ready"], doc["confirm"], confirm)
    if problem:
        return jsonify(ok=False, error=problem, machines=doc["machines"], ready=doc["ready"], confirm=doc["confirm"]), 409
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


_OUTSIDE = {}


def endpoint_outside(choice: str):
    """Why an Offline run on this machine refuses a provider's endpoint (``network_requirements.outside``), or
    None: what its recipe is told at the Where step. The builder asks at every change: an answer is kept a
    minute, and a name not answered within two seconds is left to the run."""
    base = providers.record(choice, os.environ)["base"]
    at, why = _OUTSIDE.get(base, (None, None))
    if base and (at is None or time.monotonic() - at > 60):
        said = []
        asked = threading.Thread(target=lambda: said.append(network_requirements.outside(base)), daemon=True)
        asked.start()
        asked.join(2)
        why = said[0] if said else None
        _OUTSIDE[base] = (time.monotonic(), why)
    return why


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


def compiled(recipe: dict) -> dict:
    """A recipe of the standard compiled from its definitions (``recipe.compile``) with what this machine
    says: its docker, Boat and its sizes, the price list, an endpoint an Offline run refuses."""
    return standard_recipe.compile(recipe, docker_unusable=docker_problem, boat_unusable=boat.unusable,
                                   boat_size_problem=boat_size_problem, unpriced=unpriced, endpoint_outside=endpoint_outside)


def checked(recipe: dict, machines: bool = True) -> tuple:
    """(the check, the compile) of a recipe of the standard: what Review shows before Run, {errors, notes, review,
    jobs, confirm, machines, ready}. The compile, then its providers' keys, then, when it compiles and ``machines``,
    what each machine has (``builder.prerequisites_of``). For the API's check and start and the page's Run."""
    from . import builder          # here: builder imports this module
    out = compiled(recipe)
    doc = {"errors": [e["message"] for e in out["errors"]], "notes": list(out["notes"]), "review": out["review"],
           "jobs": out["jobs"], "confirm": out["confirm"] or ""}
    asked = {"machines": [], "ready": False, "errors": [], "notes": []}
    if not doc["errors"]:
        missing = providers_problem(recipe, out)      # controls alone call no model
        if missing:
            doc["errors"].append(missing)
    if not doc["errors"] and machines:
        choice = providers.choice(str(recipe.get("provider") or ""), str(recipe.get("endpoint") or ""))
        asked = builder.prerequisites_of({"recipe": recipe, "provider": choice}, out)
    doc["errors"] += asked.get("errors") or []
    doc["notes"] += asked.get("notes") or []
    doc.update(machines=asked["machines"], ready=bool(asked.get("ready")) and not doc["errors"])
    return doc, out


def begin(plans: list, into: str = "") -> tuple:
    """Start ``plans``, each checked before any starts: (the runs, "", 200), or
    ([], why not, its status) and nothing started. ``into``: the workspace
    their jobs go into, the open one when empty (``shared.adopt_runs``)."""
    if into:
        dest = os.path.join(shared.WS_HOME, into)
        manifest = os.path.join(dest, "workspace.json")
        home = os.path.realpath(shared.WS_HOME)
        if any(os.path.islink(path) or os.path.commonpath([home, os.path.realpath(path)]) != home for path in (dest, manifest)):
            return [], "A launch workspace must be inside the workspaces folder and cannot be a symbolic link.", 400
        if (os.path.exists(dest) and not os.path.isdir(dest)) or (os.path.exists(manifest) and not os.path.isfile(manifest)):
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
    if ex.state in execution.ALIVE or job.is_running:     # ended with no result.json: killed (rerun.killed)
        return {"why": "Still running: more tasks can be started once it has ended."}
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
    except (execution.Unreadable, ondisk.Busy) as e:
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
        got = rerun.budget(job.dir, _killed(job, ex), cap=set_here)
    except (OSError, ValueError, TypeError, KeyError):
        return None
    return got


def _killed(job, ex) -> dict | None:
    """Of a job whose run ended with no ``result.json``, the result its next run reads (``rerun.killed``); None
    otherwise, for its own."""
    return rerun.killed(job.dir) if job.is_preparing and ex is not None and ex.state not in execution.ALIVE else None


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
    now = rerun.budget(j.dir, _killed(j, ex), cap=cap)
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
    return jsonify(**ex.summary(job_id), log=ex.tail(since, job_id))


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


@app.route("/run/<run_id>/copy-back", methods=["POST"])
def run_copy_back(run_id):
    """The job an ended run left on its host copied here again (``Execution.copy_back``); the page polls its end."""
    shared._require_csrf()
    if not shared._local_client():
        abort(403)
    ex = execution.EXECUTIONS.get(run_id)
    if ex is None:
        abort(404)
    try:
        ex.copy_back()
    except ValueError as e:
        return jsonify(ok=False, error=str(e)), 409
    except ondisk.Busy as e:
        return jsonify(ok=False, error=str(e)), 503
    return jsonify(ok=True, **ex.summary())


def _hosts():
    try:
        return hosts.parse_list(os.environ.get("HOSTS", ""))
    except ValueError:
        return []
