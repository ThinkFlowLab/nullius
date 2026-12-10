"""The Playground: a person writes the tasks they will run, a Custom benchmark of the user catalogue, and runs the
tasks ticked through the run builder's stages (static/recipe/stages.js, given the builder's data for that benchmark).
Every write goes through the tasks store (``standard/tasks/store.py``), as ``nullius standard task`` does, and only
from a browser on the application host with the form's token; from another, the page shows the tasks to read and
nothing that writes or runs."""
from __future__ import annotations

import re

from flask import abort, flash, jsonify, redirect, render_template, request, url_for
from nullius import prerequisites
from nullius.standard.contract import definitions
from nullius.standard.tasks import store

from .builder import _builder_data
from .core import app
from . import shared

DEFAULT = "my-tasks"                                      # the benchmark the first save makes when there is none
WRITE_HERE = "Tasks are saved from a browser on the application host only."
FORM = "pg-form"                                          # where the page lands after a save, a refusal or a card's click
# a refusal's field (store.Refused.lines) by the form's label; a field not here is said as the store says it
LABELS = {"name": "Name", "instruction": "Task instruction", "verifier": "Verifier", "data": "Data folders",
          "environment": "Environment", "image": "Image", "workdir": "Working directory", "key": "Key"}


def _blank() -> dict:
    return {"name": "", "title": "", "instruction": "", "verifier": None, "data": [], "environment": None, "workdir": None}


def _blocked(key: str, tasks: list) -> dict:
    """The tasks that cannot run at all, by id: they need a container and stay on this machine, where Docker does
    not answer."""
    bench = definitions.get("benchmark", key) if tasks else None
    stuck = [t["id"] for t in tasks if bench and store.refused(bench, "local", ids=[t["id"]])
             and store.refused(bench, "container", elsewhere=True, ids=[t["id"]])]
    if not stuck or not prerequisites.docker_here():
        return {}
    return dict.fromkeys(stuck, "Start Docker on this machine to run it.")


def _named(tasks: list) -> list:
    """A benchmark's tasks as the ticks run them: their names and ids, in order."""
    return [{"name": t["name"], "id": t["id"]} for t in tasks]


def _page(key: str, task: dict, was: str = "", new: bool = False, rows: list = None, unsaved: bool = False, status: int = 200):
    """The page with the benchmark ``key`` chosen and ``task`` in the form, ``was`` the name of the task it edits,
    ``rows`` the data folders' rows as typed ((name, path) each; by default the task's, no path), ``unsaved`` when
    the form holds a refused save's text. A benchmark there is gets the run stages: the builder's data for it, and
    its tasks' names and ids, which the ticks run."""
    mine = store.benchmarks()
    doc, stages = {"tasks": [], "data": {}}, None
    if key in {b["key"] for b in mine}:
        doc = store.read(key)
        stages = _builder_data(benchmarks={key})
        stages["playground"] = {"key": key, "tasks": _named(doc["tasks"])}
    local = shared._local_client()
    if not local:
        flash("Open this page on the application host to save tasks.", "ok")
    return render_template("playground/playground.html", benchmarks=mine, key=key, new=new, tasks=doc["tasks"], stages=stages,
                           sizes=doc["data"], blocked=_blocked(key, doc["tasks"]), task=task, was=was,
                           rows=rows if rows is not None else [(d, "") for d in task.get("data") or []],
                           own=store.own_image(task.get("environment")), verifiers=store.VERIFIERS, software=store.SOFTWARE,
                           environments=store.ENVIRONMENTS, local=local, form=FORM, unsaved=unsaved, size=store.size,
                           csrf=shared._csrf_token(), title=store.title), status


def _gone(said: str, key: str = "", status: int = 404):
    """The Playground at ``key``, else at the first benchmark there is, saying ``said``: what was asked is not there."""
    flash(said[:1].upper() + said[1:] + ("" if said.endswith(".") else "."), "error")
    mine = [b["key"] for b in store.benchmarks()]
    return _page(key if key in mine else mine[0] if mine else DEFAULT, _blank(), status=status)


@app.get("/playground")
def playground():
    """?benchmark=KEY, ?task=NAME to edit one of its tasks, ?new for a benchmark of a new key. A benchmark or a task
    that is not there opens the Playground at what is, and says so. Asked for JSON (the page's Run, before it lists
    the ticked tasks' ids): {tasks: [{name, id}]}, the benchmark's now, none for one there is not."""
    mine = [b["key"] for b in store.benchmarks()]
    new = "new" in request.args
    key = "" if new else request.args.get("benchmark") or (mine[0] if mine else DEFAULT)
    if request.accept_mimetypes.best == "application/json":
        return jsonify(tasks=_named(store.read(key)["tasks"]) if key in mine else [])
    name = request.args.get("task") or ""
    if not new and key not in mine and (key != DEFAULT or name or mine):
        return _gone(f"no tasks of yours named {key}")
    try:
        task = store.form(key, name) if name else _blank()
    except store.Refused as e:
        return _gone(str(e), key)
    return _page(key, task, was=name, new=new)


def _guard():
    shared._require_csrf()
    if not shared._local_client():
        abort(403, description=WRITE_HERE)


def _text(name: str) -> str:
    """A field as typed: a browser sends a text area's lines ended by CRLF, the command reads them ended by LF."""
    return (request.form.get(name) or "").replace("\r\n", "\n")


def _form() -> tuple:
    """(the task ``store.save`` takes, the data folders to take in by name, the rows as typed, what is wrong with a
    row's path), as ``nullius standard task`` builds them. A path is the application host's own, from its root or ~."""
    f = request.form
    verifier = f.get("verifier", "none")
    software = f.get("software", "base")
    data, take, rows, bad = [], {}, [], []
    for name, path in zip(f.getlist("data_name"), f.getlist("data_path")):
        name, path = name.strip(), path.strip()
        if name or path:
            data.append(name)
            rows.append((name, path))
            if path and not path.startswith(("/", "~")):
                bad.append(f"data {name}: give the folder's whole path on the application host, from / or ~")
            elif path:
                take[name] = path
    task = {"name": f.get("was") or f.get("name", "").strip(), "title": f.get("title", "").strip(), "instruction": _text("instruction"),
            "verifier": {verifier: _text(verifier)} if verifier in ("answer", "command") else None, "data": data,
            "environment": {"dockerfile": _text("dockerfile")} if software == "dockerfile"
            else {"image": f.get("image", "").strip()} if software == "image" else None,
            "workdir": f.get("workdir", "").strip() or None}
    return task, take, rows, bad


def _said(line: str) -> str:
    """A refusal's line as the page says it: its field by the form's label (``data NAME`` the data folder NAME's,
    an environment's Dockerfile the Dockerfile's)."""
    field, sep, why = line.partition(": ")
    named = re.fullmatch(r"data (\S+)", field)
    label = (f"Data folder {named.group(1)}" if named else "Dockerfile" if field.startswith("environments.")
             else LABELS.get(field))
    return f"{label}: {why}" if sep and label else line


@app.post("/playground")
def playground_save():
    """Add a task, or replace the task ``was`` names; the first makes the benchmark. Then the task in the form. A
    refusal answers here, the address the page's own, each problem a toast in the form's words. Asked for JSON (the
    page's Run saving first): {ok, task: {name, id}, changed: {name: id}}, or {ok: false, lines}."""
    _guard()
    key, was = request.form.get("benchmark", "").strip(), request.form.get("was", "")
    task, take, rows, bad = _form()
    as_json = request.accept_mimetypes.best == "application/json"
    try:
        if bad:
            raise store.Refused(*bad)
        got = store.save(key, task, take, was=was or None)
    except store.Refused as e:
        if as_json:
            return jsonify(ok=False, lines=[_said(line) for line in e.lines])
        for line in e.lines:
            flash(_said(line), "error")
        return _page(key, task, was=was, new="new" in request.form, rows=rows, unsaved=True,
                     status=404 if isinstance(e, store.NotFound) else 400)
    t = got["task"]
    if as_json:
        return jsonify(ok=True, task={"name": t["name"], "id": t["id"]}, changed=got["changed"])
    flash(f"Saved the task {t['name']} of {key}: {t['id']}.", "ok")
    for name, unit in got["changed"].items():
        flash(f"The task {name} shares a data folder it changed: now {unit}.", "ok")
    return redirect(url_for("playground", benchmark=key, task=t["name"], _anchor=FORM))


@app.post("/playground/delete")
def playground_delete():
    """Remove a task; the last removes the benchmark. Jobs that ran it keep their results."""
    _guard()
    key, name = request.form.get("benchmark", ""), request.form.get("was", "")
    try:
        got = store.delete(key, name)
    except store.Refused as e:
        return _gone(str(e), key, 404 if isinstance(e, store.NotFound) else 400)
    flash(f"Deleted the task {name} of {key}" + (", its last: the benchmark is removed" if got.get("removed") else "")
          + ". Jobs that ran it keep their results.", "ok")
    return redirect(url_for("playground") if got.get("removed") else url_for("playground", benchmark=key))
