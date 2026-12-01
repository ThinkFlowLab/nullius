"""The workspace Leaderboard: its page and the documents the page reads."""
from __future__ import annotations

from flask import abort, jsonify, render_template, request
from nullius.leaderboard import labels, service
from .core import app
from . import shared


def _document(deferred=False):
    workspace = shared.STATE["workspace"]
    try:
        return service.document(service.qualified(shared._load_jobs()), workspace=workspace.name if workspace else "",
                                workspace_open=workspace is not None or bool(shared.STATE["roots"]), deferred=deferred,
                                **service.selection(request.args))
    except ValueError as error:                                        # an unknown row or axis, another view or mode
        abort(400, str(error))


@app.get("/leaderboard")
def leaderboard():
    return render_template("leaderboard/board.html", board=_document(), families=labels.FAMILIES, unless_asked=labels.HIDDEN)


@app.get("/api/leaderboard")
def leaderboard_data():
    return jsonify(_document())


@app.get("/api/leaderboard/metrics")
def leaderboard_metrics():
    initial = _document()
    if request.args.get("context") != initial["context"]:
        return jsonify(error="The workspace or the selection changed. Reload the Leaderboard."), 409
    completed = _document(deferred=True)
    if completed["context"] != initial["context"]:
        return jsonify(error="The workspace or the selection changed. Reload the Leaderboard."), 409
    return jsonify(context=completed["context"], rows=[{"key": r["key"], **{view: r[view]["metrics"] for view in ("shared", "every") if r[view]}}
                                                       for r in completed["rows"]])
