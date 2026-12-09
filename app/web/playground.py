"""The Playground: a person writes the tasks they will run, a Custom benchmark of the user catalogue. Every write
goes through the tasks store (``standard/tasks/store.py``), as ``nullius standard task`` does, and only from a browser
on the application host with the form's token."""
from __future__ import annotations

from flask import abort, flash, redirect, render_template, request, url_for
from nullius import prerequisites
from nullius.standard.contract import definitions
from nullius.standard.tasks import store

from .core import app
from . import shared

DEFAULT = "my-tasks"                                      # the benchmark the first save makes when there is none
WRITE_HERE = "Tasks are saved from a browser on the application host only."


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


def _page(key: str, task: dict, was: str = "", new: bool = False, taken: dict = None, status: int = 200):
    """The page with the benchmark ``key`` chosen and ``task`` in the form, ``was`` the name of the task it edits."""
    mine = store.benchmarks()
    doc = {"tasks": [], "data": {}}
    if key in {b["key"] for b in mine}:
        doc = store.read(key)
    return render_template("playground/playground.html", benchmarks=mine, key=key, new=new, tasks=doc["tasks"],
                           sizes=doc["data"], blocked=_blocked(key, doc["tasks"]), task=task, was=was, taken=taken or {},
                           own=store.own_image(task.get("environment")), verifiers=store.VERIFIERS, software=store.SOFTWARE,
                           environments=store.ENVIRONMENTS, local=shared._local_client(), why=WRITE_HERE,
                           csrf=shared._csrf_token(), title=store.title), status


@app.get("/playground")
def playground():
    """?benchmark=KEY, ?task=NAME to edit one of its tasks, ?new for a benchmark of a new key."""
    mine = [b["key"] for b in store.benchmarks()]
    new = "new" in request.args
    key = "" if new else request.args.get("benchmark") or (mine[0] if mine else DEFAULT)
    name = request.args.get("task") or ""
    if not new and key not in mine and (key != DEFAULT or name):
        abort(404, description=f"No tasks of yours named {key}.")
    try:
        task = store.form(key, name) if name else _blank()
    except store.NotFound as e:
        abort(404, description=str(e))
    return _page(key, task, was=name, new=new)


def _guard():
    shared._require_csrf()
    if not shared._local_client():
        abort(403, description=WRITE_HERE)


def _text(name: str) -> str:
    """A field as typed: a browser sends a text area's lines ended by CRLF, the command reads them ended by LF."""
    return (request.form.get(name) or "").replace("\r\n", "\n")


def _form() -> tuple:
    """(the task ``store.save`` takes, the data folders to take in by name), as ``nullius standard task`` builds them."""
    f = request.form
    verifier = f.get("verifier", "none")
    software = f.get("software", "base")
    data, take = [], {}
    for name, path in zip(f.getlist("data_name"), f.getlist("data_path")):
        name, path = name.strip(), path.strip()
        if name or path:
            data.append(name)
            if path:
                take[name] = path
    task = {"name": f.get("was") or f.get("name", "").strip(), "title": f.get("title", "").strip(), "instruction": _text("instruction"),
            "verifier": {verifier: _text(verifier)} if verifier in ("answer", "command") else None, "data": data,
            "environment": {"dockerfile": _text("dockerfile")} if software == "dockerfile"
            else {"image": f.get("image", "").strip()} if software == "image" else None,
            "workdir": f.get("workdir", "").strip() or None}
    return task, take


@app.post("/playground/save")
def playground_save():
    """Add a task, or replace the task ``was`` names; the first makes the benchmark. Then the task in the form."""
    _guard()
    key, was = request.form.get("benchmark", "").strip(), request.form.get("was", "")
    task, take = _form()
    try:
        got = store.save(key, task, take, was=was or None)
    except OSError as e:
        flash(f"{e.filename}: {e.strerror}", "error")
        return _page(key, task, was=was, new="new" in request.form, taken=take, status=400)
    except store.Refused as e:
        flash(str(e), "error")
        return _page(key, task, was=was, new="new" in request.form, taken=take, status=404 if isinstance(e, store.NotFound) else 400)
    t = got["task"]
    flash(f"Saved the task {t['name']} of {key}: {t['id']}.", "ok")
    for name, unit in got["changed"].items():
        flash(f"The task {name} shares a data folder it changed: now {unit}.", "ok")
    return redirect(url_for("playground", benchmark=key, task=t["name"]))


@app.post("/playground/delete")
def playground_delete():
    """Remove a task; the last removes the benchmark. Jobs that ran it keep their results."""
    _guard()
    key, name = request.form.get("benchmark", ""), request.form.get("was", "")
    try:
        got = store.delete(key, name)
    except store.Refused as e:
        abort(404 if isinstance(e, store.NotFound) else 400, description=str(e))
    flash(f"Deleted the task {name} of {key}" + (", its last: the benchmark is removed" if got.get("removed") else "")
          + ". Jobs that ran it keep their results.", "ok")
    return redirect(url_for("playground") if got.get("removed") else url_for("playground", benchmark=key))
