"""The workspace Leaderboard: its page and the documents the page reads."""
from __future__ import annotations

from flask import abort, jsonify, render_template, request
from nullius.leaderboard import labels, service, weighting
from .core import app
from . import shared


def _document(deferred=False, context=None, check=False):
    workspace = shared.STATE["workspace"]
    # ``?workspace=`` reads another workspace without opening it, as the API's does: a suite's board is its own workspace's
    name = request.args.get("workspace") or (workspace.name if workspace else "")
    try:
        return service.document(service.qualified(shared._jobs_for_request()), workspace=name,
                                workspace_open=bool(name or shared.STATE["roots"]), deferred=deferred,
                                context=context, check=check, **service.selection(request.args))
    except ValueError as error:                                        # an unknown suite, row or axis, another view or mode
        abort(400, str(error))


@app.get("/leaderboard")
def leaderboard():
    return render_template("leaderboard/board.html", board=_document(), families=labels.FAMILIES, unless_asked=labels.HIDDEN, functions=weighting.FUNCTIONS)


def _change(body) -> dict:
    """The one change a body asks, as ``service.weigh`` takes it; anything else is refused before a weight is read."""
    if isinstance(body, dict) and len(body) == 1:
        (key, value), = body.items()
        if key == "function" and isinstance(value, str):
            return {"function": value}
        if key in ("normalize", "reset") and isinstance(value, str) and value in weighting.FUNCTIONS:
            return {key: True, "shown": value}
        if key == "cell" and isinstance(value, dict) and {"benchmark", "axis"} <= set(value) <= {"benchmark", "axis", "weight"}:
            return {"cells": [(value["benchmark"], value["axis"], value.get("weight"))]}
        if key == "axis" and isinstance(value, dict) and {"axis"} <= set(value) <= {"axis", "weight"}:
            return {"axes": [(value["axis"], value.get("weight"))]}
    abort(400, "One of {function}, {cell: {benchmark, axis, weight}}, {axis: {axis, weight}}, {normalize: FUNCTION}, {reset: FUNCTION}.")


@app.post("/leaderboard/weights")
def leaderboard_weights():
    """Changes of the saved weights, then the board the address names: one change, or a list of them saved in order
    or not at all. A change: ``{function}``, ``{cell: {benchmark, axis, weight}}`` of the matrix or ``{axis: {axis,
    weight}}`` of the vector (no weight: 1), ``{normalize: FUNCTION}`` or ``{reset: FUNCTION}``, the function the
    page showed: refused when another is active."""
    shared._require_csrf()
    if not shared._local_client():
        abort(403, description="Weights are saved from a browser on the application host only.")
    body = request.get_json(silent=True)
    changes = [_change(c) for c in (body if isinstance(body, list) and body else [body])]
    try:
        service.weigh(_document, *changes)
    except ValueError as error:
        return jsonify(error=str(error)), 400
    return jsonify(_document())


@app.get("/api/leaderboard")
def leaderboard_data():
    return jsonify(_document())


@app.get("/api/leaderboard/metrics")
def leaderboard_metrics():
    asked = request.args.get("context")
    completed = _document(deferred=True, context=asked or "")
    if completed["context"] != asked:
        return jsonify(error="The workspace or the selection changed. Reload the Leaderboard."), 409
    return jsonify(context=completed["context"], rows=[{"key": r["key"], **{view: r[view]["metrics"] for view in ("shared", "every") if r[view]}}
                                                       for r in completed["rows"]])
