"""The Settings popup and its save endpoints."""
from __future__ import annotations

import json
import os
import shutil
import socket
from flask import abort, flash, jsonify, redirect, render_template, request, url_for
from nullius import access, constraints, execution, hosts, paths, prerequisites, prices, providers, sandbox, secrets, settings
from nullius.standard.backends import boat, container
from nullius.standard.contract import definitions
from nullius.standard.pages import recipe as standard_recipe
from nullius.judge import client, store as judge_store

from .core import app
from . import shared


@app.route("/settings")
@definitions.reading()
def settings_page():
    if request.args.get("embedded") != "1":
        return redirect(url_for("index", settings="1"))
    return _settings_content()


def _settings_content():
    """Every variable the application reads, its state and where it comes
    from; a secret by presence only."""
    rows = settings.states(shared.ENV_FILE)
    withheld = set(execution.withheld())             # what a run never inherits, read or not
    groups = [(g, [r for r in rows if r["group"] == g]) for g in settings.GROUPS]
    access = []
    filed = settings.in_file(shared.ENV_FILE)
    benches = definitions.load("benchmark", every=True)[0]      # once for the page, not once per benchmark
    for benchmark in shared._catalog_cached().benchmarks:
        if "standard" not in benchmark.harness:
            continue
        needs = {}
        for environment in standard_recipe.licences_of(benchmark.key, benches):
            for secret in environment["needs"]:
                if secret.get("provider"):                   # a data provider's token: Data providers alone
                    continue
                needs.setdefault(secret["name"], dict(secret, movable=secret["name"] in filed))
        if needs:
            access.append({"key": benchmark.key, "title": benchmark.title, "needs": list(needs.values())})
    # A written value that goes unseen is said rather than left silent: a key no setting reads.
    return render_template("settings/settings.html", embedded=True, groups=groups, benchmark_access=access, csrf=shared._csrf_token(), writable=shared._local_client(),
                           env_file=shared.ENV_FILE,
                           storage_paths=[("Settings", shared.ENV_FILE), ("User catalogue", paths.catalogue_dir()),
                                          ("Workspaces", paths.workspaces_dir()), ("Runs", paths.runs_dir()),
                                          ("Benchmark licences", paths.secrets_dir()), ("Model prices", paths.prices_file()),
                                          ("Cache", paths.cache_dir())],
                           unread=[dict(u, inherited=u["name"] not in withheld, startup=u["instead"] in settings.STARTUP)
                                   for u in settings.unread(shared.ENV_FILE)],
                           prices=prices.state(), api_tokens=_api_tokens(),
                           machines=_machines(), constraint_table=constraints.TABLE,
                           provider_cards=provider_cards({r["name"]: r for r in rows}),
                           ssh_hosts=hosts.scan_ssh_config(), judges=(client.decision_judge(os.environ), client.llm_judge(os.environ)), llm_providers=client.llm_providers(os.environ), decision_providers=client.decision_judge_providers(os.environ),
                           judge_protocols={"DECISION": client.DECISION_PROTOCOLS, "LLM_JUDGE": client.LLM_PROTOCOLS}, protocols=providers.PROTOCOLS, agent_keys=settings.agent_key_names(), reserved_agent_keys=settings.reserved_agent_keys(),
                           tested={k: _shown(v) for k, v in providers.tests().items() if isinstance(v, dict)},
                           old_judgements=judge_store.old_stores(shared.WS_HOME))


def _shown(result: dict) -> dict:
    """A provider's test as its card shows it: the result, its line and its mark."""
    return dict(result, said=providers.said(result), mark=providers.mark(result))


@app.route("/settings/providers/test", methods=["POST"])
def settings_provider_test():
    """One provider asked with the saved settings, at no cost (``providers.test``), and its result kept
    for the card and Review; only when Test is pressed. Same guards as Save."""
    _sandbox_guard("Providers are tested")
    choice = request.form.get("provider", "")
    try:
        got = providers.test(choice)
    except ValueError as e:
        return jsonify(ok=False, error=str(e)), 400
    providers.remember({choice: got})
    return jsonify(_shown(got))


@app.route("/settings/decision/models", methods=["POST"])
def settings_decision_judge_models():
    """Decision's models on OpenRouter for its card, asked after the page has loaded: OpenRouter's
    public list of decision models, kept in the cache (``client.decision_judge_models``)."""
    shared._require_csrf()
    if not shared._local_client():
        abort(403)
    return jsonify(ok=True, models=[{"id": m, "name": m} for m in client.decision_judge_models("openrouter", fetch=True)])


def _size(mb: int) -> str:
    """Memory as the constraint fields read it: whole gigabytes in GB, else MB."""
    return f"{mb // 1024} GB" if mb and mb % 1024 == 0 else f"{mb} MB"


def _engine(found: dict, whole: bool = False) -> str:
    """The engine a machine's last test found: its name, as the list says it,
    or ``whole`` with its version and how it runs, as its Info says it."""
    e, t = found.get("engine") or {}, found.get("test") or {}
    if e:
        name = "Podman" if e["kind"] == "podman" else "Docker"
        return name + (f" {e['version']}" + (", rootless" if e.get("rootless") else "")
                       + (", userns-remap" if e.get("userns_remap") else "") if whole else "")
    if not found:
        return "Not tested"
    if not t.get("ok"):
        return "Unknown"                     # not reached
    return f"{t['engine'].capitalize()} does not answer" if t.get("engine") else "None"


def _capacity(cap: dict) -> str:
    """A machine's capacity in a few words: CPUs, memory, its GPUs and their
    memory, rounded to whole GB (MB below one)."""
    if not cap:
        return "Not tested"
    gb = lambda mb: f"{round(mb / 1024)} GB" if mb >= 1024 else f"{mb} MB"
    gpus = cap.get("gpus") or []
    return " · ".join([*([f"{cap['cpus']} CPUs"] if cap.get("cpus") else []), *([gb(cap["memory_mb"])] if cap.get("memory_mb") else []),
                       *([f"{len(gpus)} GPU{'s' if len(gpus) > 1 else ''}, {gb(sum(g['memory_mb'] for g in gpus))}"] if gpus else [])])


def _machine(entry: str, label: str, host=None, found=None) -> dict:
    """One machine as the Hosts list shows it: its constraints, what its
    last test found (``found``, ``constraints.load``) and what Settings warns of."""
    values, cap = constraints.of(entry, strict=False), (found or {}).get("capacity") or {}   # an invalid setting: said above the list
    label_of = lambda k: constraints.BY_KEY[k].label if k in constraints.BY_KEY else k
    sd = (found or {}).get("systemd")
    return {"entry": entry, "label": label, "host": host, "found": found or {}, "engine_less": constraints.engine_less(found),
            "scope_ok": constraints.scope_ok(found), "tested": constraints.tested_at((found or {}).get("at")),
            # a scope's: what it held, or why there is none
            "scope": sd and {"why": sd.get("why", ""), "enforced": [label_of(k) for k in sd.get("enforced") or []],
                             "refused": [(label_of(k), constraints.explain(k, constraints.samples(cap.get("local") or cap).get(k, ""), why, scope=True)
                                          + ("; applied instead: the process can widen it" if getattr(constraints.BY_KEY.get(k), "machine", "") else ""))
                                         for k, why in (sd.get("refused") or {}).items()]},
            "not_enforced": len(constraints.not_enforced(values, found)), "undelegated": constraints.undelegated(found),
            "engine_name": _engine(found or {}), "engine_text": _engine(found or {}, whole=True), "capacity_text": _capacity(cap), "memory_text": _size(cap["memory_mb"]) if cap.get("memory_mb") else "",
            "local_text": ", ".join([*([f"{cap['local']['cpus']:g} CPUs"] if "cpus" in cap.get("local", {}) else []),
                                     *([_size(cap["local"]["memory_mb"])] if "memory_mb" in cap.get("local", {}) else [])]),
            "enforced": [label_of(k) for k in (found or {}).get("enforced") or []],
            "refused": [(label_of(k), constraints.explain(k, constraints.samples(cap).get(k, ""), why))   # the test probes with samples
                        for k, why in ((found or {}).get("refused") or {}).items()],
            "warnings": constraints.warnings(values, found),
            "shown": {k: "none" if v == [] else constraints.spell(v) for k, v in values.items()},
            "capacity": {c.key: ("GPU " + ", ".join(str(g["index"]) for g in cap[c.capacity]) if cap[c.capacity] else "no GPU") if c.key == "gpu_ids"
                         else constraints.spell(cap[c.capacity]) for c in constraints.TABLE if c.capacity in cap}}


def _machines():
    """This machine, then each host."""
    try:
        listed = hosts.parse_list(os.environ.get("HOSTS", ""))
    except ValueError:
        listed = []
    found = constraints.load()
    return [_machine(constraints.LOCAL, "This machine", None, found.get(constraints.LOCAL))] + \
        [_machine(h.entry, h.label, h, found.get(h.entry)) for h in listed]


@app.route("/settings/hosts/test", methods=["POST"])
def settings_host_test():
    """One machine: for a host, one ssh - does it answer without a prompt,
    and are uv, docker and harbor there. Then, where docker answers, its
    capacity and the constraints its engine enforces (``hosts.measure``).
    What it found is kept for the machine's Info and warnings, and its Info
    comes back rendered (``info``). Same guards as Save. The entry need not be
    saved yet; ``local`` is this machine."""
    shared._require_csrf()
    if not shared._local_client():
        abort(403, description="Hosts are tested from a browser on the application host only.")
    entry = request.form.get("entry", "")
    if entry == constraints.LOCAL:
        # here: always reached, and asked as the Review step asks (prerequisites.check_here) - one probe, many rows
        host, rows = None, {r["name"]: r for r in prerequisites.check_here(
            ["engine", "uv", "harbor"], docker=lambda: prerequisites.docker_here(fresh=True))}
        why = None if rows["engine"]["state"] == "ok" else rows["engine"]["detail"]
        there = bool(shutil.which(container.DOCKER))
        result = {"entry": entry, "ok": True, "error": why, "hostname": socket.gethostname(),
                  "uv": rows["uv"]["state"] == "ok", "harbor": rows["harbor"]["state"] == "ok",
                  "engine": container.DOCKER if there else None, "docker": there and not container.podman(),
                  "podman": there and container.podman(), "docker_ok": why is None}
    else:
        try:
            host = hosts.parse(entry)
        except ValueError as e:
            return jsonify(ok=False, error=str(e)), 400
        result = hosts.test(host)
    found = {"test": {k: result.get(k) for k in ("ok", "latency_ms", "hostname", "uv", "docker", "docker_ok", "docker_userns",
                                                 "podman", "podman_ok", "engine", "harbor",
                                                 "harbor_version", "error") if k in result}}
    if result["ok"]:                     # the capacity on every machine; the engine's part where one answers
        found.update(hosts.measure(host, engine=result.get("engine")))
        result["constraints"] = dict(found, warnings=constraints.warnings(constraints.of(entry, strict=False), found))
    constraints.save(entry, found)
    m = _machine(entry, "This machine" if host is None else host.label, host, constraints.load().get(entry))
    result["info"] = render_template("settings/machine_info.html", m=m, writable=True)
    result["cells"] = {"engine": m["engine_name"], "capacity": m["capacity_text"]}
    result["not_enforced"] = m["not_enforced"]
    return jsonify(result)


def _host_form():
    """user, host, port from the Add host form, checked as an entry would be."""
    user, host, port = request.form.get("user", "").strip(), request.form.get("host", "").strip(), request.form.get("port", "").strip()
    parsed = hosts.parse(f"{user}@{host}" + (f":{port}" if port else ""))
    return parsed.user, parsed.host, parsed.port


@app.route("/settings/hosts/key", methods=["POST"])
def settings_host_key():
    """A key file for a manual host, kept under <config>/ssh with mode
    0600 until Save removes its host; the entry that names it comes back.
    Same guards as Save."""
    shared._require_csrf()
    if not shared._local_client():
        abort(403, description="Hosts are added from a browser on the application host only.")
    upload = request.files.get("key")
    try:
        user, host, port = _host_form()
        if upload is None or not upload.filename:
            raise ValueError("no key file")
        path = hosts.save_key(user, host, upload.read(20001), port=port)
    except ValueError as e:
        return jsonify(ok=False, error=str(e)), 400
    except OSError as e:
        return jsonify(ok=False, error=f"not written: {e.strerror or e}"), 500
    return jsonify(ok=True, entry=f"{user}@{host}" + (f":{port}" if port else "") + f":{path}")


@app.route("/settings/hosts/enrol", methods=["POST"])
def settings_host_enrol():
    """A password, used once: Nullius's own public key goes into the host's
    authorized_keys over ssh, and the entry that comes back names that key.
    The password is neither stored nor logged. Same guards as Save."""
    shared._require_csrf()
    if not shared._local_client():
        abort(403, description="Hosts are added from a browser on the application host only.")
    try:
        user, host, port = _host_form()
        password = request.form.get("password", "")
        if not password:
            raise ValueError("no password")
        entry = hosts.enrol(user, host, port, password)
    except ValueError as e:
        return jsonify(ok=False, error=str(e)), 400
    except RuntimeError as e:
        return jsonify(ok=False, error=str(e)), 502
    return jsonify(ok=True, entry=entry.entry)


@app.route("/settings/sandbox")
def settings_sandbox():
    """The Sandbox section's state, asked when the section opens: whether a boat key is set (never the key)."""
    return jsonify(boat={"set": bool(secrets.status(boat.STORE).get(boat.NAME, {}).get("set")),
                                                        "env": bool(os.environ.get(boat.NAME))})


@app.route("/settings/sandbox/boat", methods=["POST"])
def settings_sandbox_boat():
    """The boat.dev API key, saved to the owner-only store or removed. Same guards as Save."""
    _sandbox_guard("Sandbox providers are changed")
    action = request.form.get("action", "save")
    try:
        if action == "remove":
            secrets.delete(boat.STORE, boat.NAME)
        elif action == "save":
            value = request.form.get("key", "").strip()
            if not value:
                raise ValueError("Enter the API key.")
            secrets.set(boat.STORE, boat.NAME, value)
        else:
            return jsonify(ok=False, error="Unknown action."), 400
    except ValueError as e:
        return jsonify(ok=False, error=str(e)), 400
    except OSError:
        return jsonify(ok=False, error="Could not update the credential store."), 500
    return jsonify(ok=True)


@app.route("/settings/data-providers")
def settings_data_providers():
    """Connection metadata only; no credential is returned. The Hugging Face
    endpoint is not one: it is shown, and marked when the environment holds it."""
    endpoint = settings.state(settings.BY_NAME["HF_ENDPOINT"], settings.in_file(shared.ENV_FILE))
    return jsonify(huggingface=bool(secrets.status(secrets.HUGGINGFACE).get("HF_TOKEN", {}).get("set")),
                   huggingface_endpoint=settings.endpoint_url_shown(os.environ.get("HF_ENDPOINT", "")) if endpoint["source"] != "unset" else "",
                   huggingface_endpoint_env=endpoint["source"] == "environment",
                   huggingface_endpoint_default=settings.HF_ENDPOINT_DEFAULT,
                   dockerhub=sandbox.login_user())


@app.route("/settings/data-providers/huggingface", methods=["POST"])
def settings_huggingface():
    """The token, kept in the owner-only secret store, and the endpoint, a
    setting of its own (``HF_ENDPOINT``): either may be saved alone. An empty
    token keeps the saved one; an empty endpoint, or the default, removes it."""
    _sandbox_guard("Data providers are changed")
    action = request.form.get("action", "save")
    held = settings.state(settings.BY_NAME["HF_ENDPOINT"], settings.in_file(shared.ENV_FILE))
    try:
        if action == "remove":
            secrets.delete(secrets.HUGGINGFACE, "HF_TOKEN")
            if held["source"] == "file":
                settings.save(shared.ENV_FILE, "HF_ENDPOINT", None)
        elif action == "save":
            token = request.form.get("token", "").strip()
            endpoint = request.form.get("endpoint", "").strip().rstrip("/")
            has_token = bool(secrets.status(secrets.HUGGINGFACE).get("HF_TOKEN", {}).get("set"))
            if not token and not has_token and not endpoint:
                return jsonify(ok=False, error="Enter an access token or an endpoint URL."), 400
            if endpoint and endpoint != settings.HF_ENDPOINT_DEFAULT:
                why = settings.BY_NAME["HF_ENDPOINT"].validate(endpoint)
                if why:
                    return jsonify(ok=False, error=f"The endpoint URL must be {why}."), 400
            if token:
                secrets.set(secrets.HUGGINGFACE, "HF_TOKEN", token)
            if held["source"] != "environment":
                value = endpoint if endpoint and endpoint != settings.HF_ENDPOINT_DEFAULT else None
                if value is not None or held["source"] == "file":
                    settings.save(shared.ENV_FILE, "HF_ENDPOINT", value)
        else:
            return jsonify(ok=False, error="Unknown action."), 400
    except ValueError as e:
        return jsonify(ok=False, error=str(e)), 400
    except OSError:
        return jsonify(ok=False, error="Could not update the credential store."), 500
    return jsonify(ok=True)


def _sandbox_guard(what):
    shared._require_csrf()
    if not shared._local_client():
        abort(403, description=f"{what} from a browser on the application host only.")


@app.route("/settings/sandbox/login", methods=["POST"])
def settings_sandbox_login():
    """A Docker Hub username and access token, handed to docker login once;
    neither is stored or logged by Nullius. Same guards as Save."""
    _sandbox_guard("Docker logs in")
    got = sandbox.login(request.form.get("username", ""), request.form.get("token", ""))
    return jsonify(got), (200 if got["ok"] else 400)


@app.route("/settings/sandbox/logout", methods=["POST"])
def settings_sandbox_logout():
    _sandbox_guard("Docker logs out")
    got = sandbox.logout()
    return jsonify(got), (200 if got["ok"] else 502)


def _api_tokens() -> list:
    return [access.shown(r) for r in access.listing()]


@app.route("/settings/api/create", methods=["POST"])
def settings_api_create():
    """A new token of the HTTP API (``nullius.access``): its value is in this answer and nowhere after it. Same guards as Save."""
    _sandbox_guard("Tokens are created")
    f = request.form
    try:
        days = f.get("days", "")
        if days and not days.isdigit():
            raise ValueError(f"a token expires after 1 to {access.MAX_DAYS} days, or never")
        value, record = access.create(f.get("name", "").strip(), f.get("scope", "read"), int(days) if days else None)
    except ValueError as e:
        return jsonify(ok=False, error=str(e)[:1].upper() + str(e)[1:] + "."), 400
    response = jsonify(ok=True, value=value, token=access.shown(record), tokens=_api_tokens())
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/settings/api/revoke", methods=["POST"])
def settings_api_revoke():
    _sandbox_guard("Tokens are revoked")
    try:
        gone = access.revoke(request.form.get("id", ""))
    except ValueError as e:
        return jsonify(ok=False, error=str(e)[:1].upper() + str(e)[1:] + "."), 400
    if not gone:
        return jsonify(ok=False, error="That token is gone already."), 404
    return jsonify(ok=True, tokens=_api_tokens())


@app.route("/settings/prices/update", methods=["POST"])
def settings_prices_update():
    """The public price list fetched and kept (``nullius.prices``): the one
    fetch, asked for here (a capped run's ``cli run`` asks too). Same guards as Save."""
    _sandbox_guard("Prices are updated")
    try:
        prices.update()
    except ValueError as e:
        return jsonify(ok=False, error=str(e)), 502
    return jsonify(ok=True, **prices.state())


@app.route("/settings/prices/set", methods=["POST"])
def settings_prices_set():
    """A price of the user's own, including its rates over prompt sizes. The output limit, which the
    form does not show, stays as the row in effect had it; one that is no whole number above 0 is dropped."""
    _sandbox_guard("Prices are set")
    f = request.form
    try:
        held = prices.table().get(str(f.get("model", "")).strip(), {})
        limit = held.get("max_output")
        limit = limit if isinstance(limit, int) and not isinstance(limit, bool) and limit > 0 else None
        r = prices.row(f.get("input") or None, f.get("output") or None, f.get("cached") or None,
                       f.get("cache_write") or None, limit, cache_write_1h=f.get("cache_write_1h") or None,
                       above=f.getlist("above"))
        unseen = ("audio_input", "image_input", "audio_output")
        r = {**{k: held[k] for k in unseen if k in held}, **r}
        before = {a["tokens"]: a for a in held.get("above") or ()}
        sizes = (held.get("above")
                 if "above_present" not in f and "above" not in f else
                 [{**{k: before.get(a["tokens"], {})[k] for k in unseen if k in before.get(a["tokens"], {})}, **a} for a in r.get("above") or ()])
        prices.set_own(f.get("model", ""), {**r, "above": sizes} if sizes else r)
    except (ValueError, TypeError) as e:
        return jsonify(ok=False, error=str(e)), 400
    return jsonify(ok=True, **prices.state())


@app.route("/settings/prices/remove", methods=["POST"])
def settings_prices_remove():
    _sandbox_guard("Prices are removed")
    if not prices.remove_own(request.form.get("model", "")):
        return jsonify(ok=False, error="not one of your own prices"), 404
    return jsonify(ok=True, **prices.state())


def _provider_settings(card: str, ids) -> list:
    """The settings a provider card holds (``custom:<id>``, a custom provider), or [] for none."""
    kind, i = providers.split(card)
    if kind == "custom" and i:
        return settings.endpoint_settings(i) if i in ids else []
    if kind == "custom":
        return ["MODEL_API_URL", "MODEL_API_KEY"]
    return [providers.setting_of(kind), providers.key_setting(kind)] if kind in providers.PRESETS else []


def _record_row(setting: str, field: str, value: str, held: list, problem: str = "") -> dict:
    """A field of a provider's record as the field macro reads a setting's state: ``<SETTING>.<field>``,
    read-only (``locked``) when the process environment sets it. A URL that holds a credential is shown
    without it."""
    held = field in held or field.partition(".")[0] in held          # the environment's endpoints hold each of them
    return {"name": f"{setting}.{field}", "shown": settings.endpoint_url_shown(value) if value and field != "name" else value or "", "secret": False, "kind": "text", "locked": held,
            "source": "environment" if held else "file" if value else "unset",
            "problem": problem, "advice": "", "shadowed": False}


def provider_cards(by: dict, env=None) -> list:
    """Each provider's card, from the registry: its name, fixed base (a preset's), its fields as rows
    (``field``) with how each is edited, its Endpoints rows, what it holds and whether it is ready."""
    env = os.environ if env is None else env
    recs = providers.records(env)
    if not any(r["id"] == "custom" for r in recs):
        recs.insert(len(providers.PRESETS), providers.record("custom", env))
    out = []
    for rec in recs:
        setting, key = providers.setting_of(rec["id"]), rec["key"]
        held = settings.locked(setting) if setting else []
        if rec["preset"]:
            fields = [(by[key], "Key", "key")]
        elif not setting:
            fields = [(dict(by["MODEL_API_URL"]), "Base", "plain"), (by[key], "Key", "optional-key")]
        else:
            problem = settings.endpoint_url_problem(rec["base"]) if rec["base"] else None
            fields = [(_record_row(setting, "name", rec["name"], held), "Name", "plain"),
                      (_record_row(setting, "base", rec["base"], held, f"This URL must be {problem}." if problem else ""), "Base", "plain"),
                      (by[key], "Key", "optional-key")]
        hint = providers.suggestions(rec["base"])
        rows = [] if not setting else [
            {"protocol": p, "format": d["label"], "fixed": providers.url(rec, p) if rec["preset"] and p in providers.PRESETS[rec["id"]]["endpoints"] else "",
             "row": _record_row(setting, f"endpoints.{p}", rec["endpoints"].get(p, ""), held),
             "placeholder": settings.endpoint_url_shown(providers.join(rec["base"], d["path"])) or d["path"], "suggestion": hint.get(p, "")}
            for p, d in providers.PROTOCOLS.items() if not rec["preset"] or p in rec["endpoints"]]
        names = _provider_settings(rec["id"], settings.endpoint_ids(env))
        configured = any(by.get(n, {}).get("source", "unset") != "unset" for n in names)
        ready = providers.ready(rec, env)
        refused = not rec["preset"] and bool(rec["base"]) and not ready
        out.append({"key": rec["id"], "title": rec["name"], "preset": rec["preset"], "base": rec["base"] if rec["preset"] else "",
                    "run": providers.split(rec["id"])[0] in providers.PROVIDERS,         # a provider a run is sent to
                    "fields": fields, "endpoints": rows, "record": by.get(setting) if setting else None, "ignored": rec["ignored"],
                    "configured": configured, "ready": ready, "held_by_process": any(by.get(n, {}).get("source") == "environment" for n in names),
                    "state": ("Endpoint saved" if not rec["preset"] else "Key saved") if ready else "Fix the endpoint URL" if refused
                             else ("Endpoint required" if configured else "Not configured"),
                    "testable": True})
    return out


def _record_changes(form, filed: dict) -> dict:
    """The record settings a form's ``value:<SETTING>.<field>`` entries change, written whole into the
    file's layer: a name or a base replaces (empty keeps it), an endpoint is set or, empty, removed. A
    custom provider's old name and URL lines move into its record, and leave the file."""
    posted: dict = {}
    for k, v in form.items():
        setting, dot, field = k[6:].partition(".") if k.startswith("value:") else ("", "", "")
        if dot and settings.is_record(setting) and (field in ("name", "base") or field.partition(".")[0] == "endpoints"):
            posted.setdefault(setting, {})[field] = v.strip()
    changes: dict = {}
    for setting, fields in posted.items():
        layer = dict(settings.json_object(filed.get(setting)) or {})
        before = dict(layer)
        if setting not in settings.BY_NAME:
            for f, old in (("name", setting + "_NAME"), ("base", setting + "_API_URL")):
                if old not in filed:
                    continue
                if filed[old] and f not in layer:
                    if providers.record_problem(setting, json.dumps({f: filed[old]})):
                        continue          # a value the record cannot take stays, read as before: it never blocks this edit
                    layer[f] = filed[old]
                changes[old] = None
        for field, v in fields.items():
            kind, _, proto = field.partition(".")
            if kind != "endpoints":
                if v:
                    layer[kind] = v
            elif v:
                layer["endpoints"] = {**(layer.get("endpoints") or {}), proto: v}
            elif proto in (layer.get("endpoints") or {}):
                layer["endpoints"] = {p: e for p, e in layer["endpoints"].items() if p != proto}
        if not layer.get("endpoints", True):
            layer.pop("endpoints")
        if layer != before:
            changes[setting] = json.dumps(layer, ensure_ascii=False) if layer else None
    return {n: v for n, v in changes.items() if v is not None or n in filed}


def _host_changed(current):
    """A host edited (``host_from`` to ``host_to``) or deleted (``host_from``
    alone): HOSTS and HOST_CONSTRAINTS saved together, the constraints under
    the host's new entry or gone, and its last test with them: kept, marked
    stale when the entry now reaches another machine, or forgotten."""
    if current["HOSTS"]["source"] == "environment":
        return _saved_response("HOSTS is set in the environment: hosts are changed there.", False, "#hosts")
    old, new, before = request.form.get("host_from", ""), request.form.get("host_to"), os.environ.get("HOSTS", "")
    try:
        listed, host = hosts.replace(before, old, new.strip() if new is not None else None)
    except ValueError as e:
        return _saved_response(str(e), False, "#hosts")
    if host and host.entry == old:
        return _saved_response("Nothing changed.")
    try:
        settings.save_many(shared.ENV_FILE, {"HOSTS": listed or None,
                                             constraints.SETTING: constraints.rekey(os.environ.get(constraints.SETTING, ""), old, host and host.entry)})
    except ValueError as e:
        return _saved_response(str(e), False, "#hosts")
    except OSError as e:
        return _saved_response(f"Not written: {e.strerror or e}", False, retryable=True)
    constraints.move(old, host and host.entry, stale=bool(host) and not hosts.same_machine(hosts.parse(old), host))
    said, notes = "Host saved" if host else "Host deleted", _forget_keys(before, listed or "")
    return _saved_response(" ".join([said + ".", *notes]) if notes else said)


def _forget_keys(before: str, after: str) -> list:
    """Each key file uploaded for a host of ``before`` that ``after`` no longer names, deleted; what could not be, said."""
    return [f"The key file for {os.path.basename(p)} could not be removed: {why}." for p, why in hosts.forget_keys(before, after)]


def _settings_return():
    return url_for("settings_page", embedded="1") if request.form.get("embedded") == "1" else url_for("settings_page")


def _saved_response(message, ok=True, anchor="", retryable=False, reload=False):
    if request.accept_mimetypes.best == "application/json":
        # Re-render only masked state, never echo a submitted credential. reload: the page's cards changed.
        return jsonify(ok=ok, message=message, retryable=retryable, reload=reload, html=_settings_content() if ok else ""), (200 if ok else 500 if retryable else 400)
    flash(message, "ok" if ok else "error")
    return redirect(_settings_return() + anchor)


@app.route("/settings/save", methods=["POST"])
def settings_save():
    """One form, one Save: every variable the page shows, in user settings. Same
    guards as the environment mutations, plus: loopback clients only; every
    value validated for its kind before any is written; values never echoed
    back or logged. A field left empty keeps what is set; the row's × removes
    the variable from the file. A variable the process environment also holds
    is written to the file for the next start, and the message says so."""
    shared._require_csrf()
    if not shared._local_client():
        abort(403, description="Settings are written from a browser on the application host only.")
    current = {s["name"]: s for s in settings.states(shared.ENV_FILE)}
    if "host_from" in request.form:
        return _host_changed(current)
    changes = {}
    names = settings.agent_key_names()
    ids = settings.endpoint_ids()
    for var in (settings.VARIABLES + [settings.agent_variable(n) for n in names]
                + [settings.endpoint_variable(n) for i in ids for n in settings.endpoint_settings(i)]):
        posted = request.form.get("value:" + var.name)
        if posted is None:
            continue
        posted = posted.strip()
        if request.form.get("clear:" + var.name) == "1":
            if current[var.name]["source"] != "unset":
                changes[var.name] = None
        elif posted and (var.secret or posted != current[var.name]["shown"]):
            changes[var.name] = posted
    # Agent keys: one added by name and value, one removed with its name; the list of names follows them
    keep = [n for n in names if changes.get(n, "") is not None]
    new_name = (request.form.get("agent_key_name") or "").strip().upper()
    new_value = (request.form.get("agent_key_value") or "").strip()
    if new_name or new_value:
        if not (new_name and new_value):
            return _saved_response("A custom key needs its name and its value.", False, "#custom-keys")
        if new_name not in keep:
            keep.append(new_name)
        changes[new_name] = new_value
    if keep != names:
        changes["AGENT_KEYS"] = ",".join(keep) if keep else None
    # A provider removed from its card: every setting of it, refused while the process environment holds one
    gone = (request.form.get("remove_provider") or "").strip()
    if gone:
        held = _provider_settings(gone, ids)
        if not held:
            return _saved_response("Not a provider on this page.", False, "#providers")
        env = [n for n in held if current[n]["source"] == "environment"]
        if env:
            return _saved_response(f"{', '.join(env)} is set in the process environment; remove it there.", False, "#providers")
        changes.update({n: None for n in held if current[n]["source"] != "unset"})
    # A record's fields, edited on its card: each record written whole into the file's layer
    changes.update(_record_changes(request.form, settings.in_file(shared.ENV_FILE)))
    # A custom provider added by name and base, its key optional
    new = {part: (request.form.get("endpoint_" + part) or "").strip() for part in ("name", "url", "key")}
    endpoints = {protocol: request.form.get("endpoint_protocol:" + protocol, "").strip()
                 for protocol in providers.PROTOCOLS if request.form.get("endpoint_protocol:" + protocol, "").strip()}
    if any(new.values()) or endpoints:
        if not (new["name"] and new["url"]):
            return _saved_response("A provider needs its name and its base URL.", False, "#providers")
        i = settings.new_endpoint_id(new["name"], set(ids) | set(settings.endpoint_ids(settings.in_file(shared.ENV_FILE))))
        changes.update({f"MODEL_{i}": json.dumps({"name": new["name"], "base": new["url"], **({"endpoints": endpoints} if endpoints else {})}, ensure_ascii=False),
                        **({f"MODEL_{i}_API_KEY": new["key"]} if new["key"] else {})})
    cards = bool(gone) or any(settings.endpoint_variable(n) and (settings.is_record(n) or n not in current or changes[n] is None) for n in changes)
    if not changes:
        return _saved_response("Nothing changed.")
    try:
        settings.save_many(shared.ENV_FILE, changes)
    except ValueError as e:
        return _saved_response(str(e), False)
    except OSError as e:
        return _saved_response(f"Not written: {e.strerror or e}", False, retryable=True)
    # a provider whose settings changed is no longer what its last test asked
    stale = {card: None for card in [*providers.PRESETS, "custom", *(f"custom:{i}" for i in ids)]
             if set(_provider_settings(card, ids)) & set(changes)}
    if stale.keys() & providers.tests().keys():
        providers.remember(stale)
    later = any(current.get(n, {}).get("source") == "environment" for n in changes)
    notes = ["Environment overrides still apply."] if later else []
    if "HOSTS" in changes and current["HOSTS"]["source"] == "file":   # a list from the environment is not this page's
        notes += _forget_keys(current["HOSTS"]["shown"], changes["HOSTS"] or "")
    return _saved_response(" ".join(["Saved."] + notes) if notes else "Saved", reload=cards)
