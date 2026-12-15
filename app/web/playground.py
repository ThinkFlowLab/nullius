"""The Playground: a person writes the tasks they will run, a Custom benchmark of the user catalogue, a folder each in a
file tree beside an editor, and runs the tasks ticked through the run builder's stages (static/recipe/stages.js,
given the builder's data for that benchmark). Every write goes through the tasks store (``standard/tasks/store.py``),
as ``nullius standard task`` does, and only from a browser on the application host with the form's token; from
another, the page shows the tasks to read and nothing that writes or runs. A Playground with no benchmark yet opens
on the example tasks, unsaved."""
from __future__ import annotations

import json
import os
from pathlib import Path

from flask import abort, flash, jsonify, redirect, render_template, request, url_for
from nullius import prerequisites
from nullius.standard.contract import definitions
from nullius.standard.tasks import driver, store

from .builder import _builder_data
from .core import app
from . import shared

DEFAULT = "my-tasks"                                      # the benchmark the first save makes when there is none
WRITE_HERE = "Tasks are saved from a browser on the application host only."
SHOWN_BYTES = 512 * 1024                                  # a file larger is shown by its size, never edited


def _blocked(key: str, tasks: list) -> dict:
    """The tasks that cannot run at all, by name: they need a container and stay on this machine, where Docker does
    not answer."""
    bench = definitions.get("benchmark", key) if tasks else None
    stuck = [t["name"] for t in tasks if bench and store.refused(bench, "local", ids=[t["id"]])
             and store.refused(bench, "container", elsewhere=True, ids=[t["id"]])]
    if not stuck or not prerequisites.docker_here():
        return {}
    return dict.fromkeys(stuck, "Start Docker on this machine to run it.")


def _named(tasks: list) -> list:
    """A benchmark's tasks as the ticks run them: their names and ids, in order."""
    return [{"name": t["name"], "id": t["id"]} for t in tasks]


def _example() -> dict:
    """The example tasks, as the page starts a draft with them: {name: {path: text}}."""
    out = {}
    for name in sorted(os.listdir(store.EXAMPLE)):
        root = os.path.join(store.EXAMPLE, name)
        out[name] = {os.path.relpath(os.path.join(d, f), root): Path(d, f).read_text(encoding="utf-8")
                     for d, _dirs, files in sorted(os.walk(root)) for f in sorted(files)}
    return out


def _setup(key: str, tasks: list) -> dict:
    """Run choices for the saved files. A save can change which agents fit."""
    data = _builder_data(benchmarks={key})
    data["playground"] = {"key": key, "tasks": _named(tasks)}
    return data


def _page(key: str, new: bool = False, status: int = 200):
    """The page with the benchmark ``key`` chosen: its tasks' files in the tree, and when there is one, the run
    stages with the builder's data for it and its tasks' names and ids, which the ticks run."""
    mine = store.benchmarks()
    tasks, stages = [], None
    if key in {b["key"] for b in mine} and not new:
        tasks = store.read(key)["tasks"]
        files = store.listing(key)
        tasks = [dict(t, files=files[t["name"]]) for t in tasks]
        stages = _setup(key, tasks)
    local = shared._local_client()
    if not local:
        flash("Open this page on the application host to save tasks.", "ok")
    page = {"key": "" if new else key, "new": new, "local": local, "tasks": tasks, "blocked": _blocked(key, tasks),
            "example": _example() if not tasks and local else {}, "verifiers": store.VERIFIERS, "software": store.SOFTWARE,
            "files": driver.VERIFIER, "layout": store.LAYOUT, "shown_bytes": SHOWN_BYTES, "save_bytes": store.SAVE_BYTES}
    return render_template("playground/playground.html", benchmarks=mine, key=key, new=new, tasks=tasks, stages=stages,
                           page=page, local=local, csrf=shared._csrf_token(), title=store.title), status


@app.get("/playground")
def playground():
    """?benchmark=KEY, ?new for a benchmark of a new key (on the application host only: away from it nothing is
    made). A benchmark that is not there opens the Playground at what is, and says so. Asked for JSON (the page's Run, before it lists the ticked tasks' ids): {tasks: [{name, id}]},
    the benchmark's now, none for one there is not. With ?setup, include the builder choices for the saved tasks."""
    mine = [b["key"] for b in store.benchmarks()]
    new = "new" in request.args and shared._local_client()
    key = request.args.get("benchmark") or (mine[0] if mine else DEFAULT)
    if request.accept_mimetypes.best == "application/json":
        tasks = store.read(key)["tasks"] if key in mine else []
        if "setup" in request.args and tasks and shared._local_client():
            return jsonify(_setup(key, tasks))
        return jsonify(tasks=_named(tasks))
    if not new and key not in mine and (key != DEFAULT or mine):
        flash(f"No tasks of yours named {key}.", "error")
        return _page(mine[0] if mine else DEFAULT, status=404)
    return _page(key, new=new)


@app.get("/playground/file")
def playground_file():
    """A saved task's file, read inside its folder: {text}, or {bytes} for one that is not UTF-8 text or is larger
    than the page edits."""
    try:
        data = store.file(request.args.get("benchmark", ""), request.args.get("task", ""), request.args.get("path", ""))
    except store.Refused as e:
        return jsonify(ok=False, lines=e.lines), 404
    try:
        if len(data) <= SHOWN_BYTES:
            return jsonify(ok=True, text=data.decode("utf-8"))
    except UnicodeDecodeError:
        pass
    return jsonify(ok=True, bytes=len(data))


def _guard():
    if not shared._local_client():
        abort(403, description=WRITE_HERE)
    shared._require_csrf()


@app.post("/playground")
def playground_save():
    """Save what the page's tree holds of the tasks it changed, in one request: ``tree``, {name: {new, files: {path:
    {text} | {upload: the part's name} | {keep: true}}}}, a task whole each; the first makes the benchmark. {ok, title,
    tasks: {name: id}}, or {ok: false, lines}: each line the store's, said by the task or the file it is about."""
    if not shared._local_client():
        abort(403, description=WRITE_HERE)
    if (request.content_length or 0) > store.SAVE_BYTES:
        return jsonify(ok=False, lines=[f"Save: at most {store.SAVE_BYTES // 2 ** 20} MB at once; add a larger task with "
                                        "nullius standard task add."])
    shared._require_csrf()
    key = request.form.get("benchmark", "").strip()
    try:
        tree = json.loads(request.form.get("tree") or "{}")
        tasks = {name: {path: (f["text"].encode() if "text" in f else request.files[f["upload"]].read() if "upload" in f else None)
                        for path, f in t["files"].items()} for name, t in tree.items()}
        new = {name for name, t in tree.items() if t.get("new")}
    except (ValueError, KeyError, TypeError, AttributeError):
        return jsonify(ok=False, lines=["Save: the page sent what it could not read; reload it and try again."]), 400
    try:
        got = store.put(key, tasks, new)
    except store.Refused as e:
        return jsonify(ok=False, lines=e.lines)
    return jsonify(ok=True, tasks=got["tasks"], title=store.title(key))


@app.post("/playground/delete")
def playground_delete():
    """Remove a task; the last removes the benchmark. Jobs that ran it keep their results."""
    _guard()
    key, name = request.form.get("benchmark", ""), request.form.get("was", "")
    try:
        got = store.delete(key, name)
    except store.Refused as e:
        flash(str(e)[:1].upper() + str(e)[1:] + ".", "error")
        return redirect(url_for("playground", benchmark=key) if key in {b["key"] for b in store.benchmarks()} else url_for("playground"))
    flash(f"Deleted the task {name} of {key}" + (", its last: the benchmark is removed" if got.get("removed") else "")
          + ". Jobs that ran it keep their results.", "ok")
    return redirect(url_for("playground") if got.get("removed") else url_for("playground", benchmark=key))
