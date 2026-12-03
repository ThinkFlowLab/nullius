"""The Leaderboard's scoring function and its weights, in the profile's ``leaderboard-weights.json``.

``{"schema": 1, "function": "counts", "weights": {benchmark: {axis: number}}, "vector": {axis: number}}``. One function is active (``FUNCTIONS``); the numbers of the other two stay saved.

- ``counts``: every labelled task once.
- ``vector``: one weight per axis, 1 unless saved. An axis's value is as ``counts`` gives it; Overall is its
  family's shown axes' values, each by its weight over their total.
- ``matrix``: one weight per benchmark and axis, relative within the axis: a benchmark's share of an axis is its
  weight over the total of the benchmarks there, whatever its count of tasks. A cell with none saved weighs 1.
  Overall is the plain mean of its family's shown axes' values.

A weight gives no task an axis: one for a benchmark with no labelled task on the axis is said, never applied. An
entry that does not read is left out alone and said; a file that does not read is ``counts``. Either way the file
is kept as it is until Reset or a correction. A file with ``on`` and no ``function`` reads as ``matrix`` or
``counts``. The page, the command and the API read this one file; a change is made under a lock beside it.
"""
from __future__ import annotations

import json
from math import isfinite
from pathlib import Path

from nullius import ondisk, paths
from . import labels as labelling

FILE = "leaderboard-weights.json"
SCHEMA = 1
# each function's name, and what the board says of Overall under it
FUNCTIONS = {"counts": "Counts", "vector": "Weight vector", "matrix": "Weight matrix"}
NOTES = {"counts": "", "vector": "Overall: the weighted average of the axes", "matrix": "Overall: the average of the weighted axes"}
RESET = "nullius leaderboard --reset-weights"
_NONE = {"function": "counts", "weights": {}, "vector": {}}
UNWRITABLE = "Normalize: a weight is too small or too large to rewrite. Nothing is changed."


def path() -> Path:
    return Path(paths.config_dir()) / FILE


def number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value) and value >= 0


def load() -> dict:
    """``{function, weights, vector, problems}``: no file is ``counts`` with nothing saved."""
    try:
        document = json.loads(path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return dict(_NONE, weights={}, vector={}, problems=[])
    except (OSError, ValueError, RecursionError) as error:
        return dict(_NONE, weights={}, vector={}, problems=[str(error)])
    if not isinstance(document, dict) or document.get("schema") != SCHEMA or not isinstance(document.get("on", False), bool) \
            or not isinstance(document.get("function", "counts"), str) or document.get("function", "counts") not in FUNCTIONS \
            or set(document) - {"schema", "on", "function", "weights", "vector"} \
            or not all(isinstance(document.get(part, {}), dict) for part in ("weights", "vector")):
        return dict(_NONE, weights={}, vector={}, problems=[
            f"{{schema: {SCHEMA}, function: {' or '.join(FUNCTIONS)}, weights: {{benchmark: {{axis: number}}}}, vector: {{axis: number}}}} and nothing else"])
    weights, problems = {}, []
    for benchmark, cells in document.get("weights", {}).items():
        for axis, value in cells.items() if isinstance(cells, dict) else [("", None)]:
            if axis in labelling.AXES and number(value):
                weights.setdefault(benchmark, {})[axis] = value
            else:
                problems.append(f"weights.{benchmark}{'.' + axis if axis else ''}: an axis and a number, 0 or more")
    vector = {axis: value for axis, value in document.get("vector", {}).items() if axis in labelling.AXES and number(value)}
    problems += [f"vector.{axis}: an axis and a number, 0 or more" for axis in document.get("vector", {}) if axis not in vector]
    return {"function": document.get("function") or ("matrix" if document.get("on") else "counts"),
            "weights": weights, "vector": vector, "problems": problems}


def _sum_to_1(column):
    """What rewrites a column to sum to 1, largest first so no total overflows; None for a column of zeros.
    A weight above 0 that would be written 0 is refused."""
    top = max(column, default=0)
    total = sum(value / top for value in column) if top else 0

    def by(value):
        if value and not value / top / total:
            raise ValueError(UNWRITABLE)
        return value / top / total
    return by if total else None


def change(*steps, **one) -> None:
    """Save what is asked and nothing else, one writer at a time: each of ``steps``, in order, else ``one``, written
    once, or nothing when one is refused. A step: ``function``, the one now active. ``cells``:
    (benchmark, axis, weight) of the matrix and ``axes``: (axis, weight) of the vector, None for 1 again. ``reset``
    and ``normalize`` are the active function's: every weight back to 1; the board's ``weights``
    (``board.build``), each of its matrix columns or each family of the vector rewritten to sum to 1 over what is
    saved by then, every share kept; a benchmark the board does not have and with no weight saved stays at 1.
    ``shown``: the function the asker saw, refused when another is active by then. ``counts`` has no weight to reset.
    A file with a problem is changed by Reset alone, which then clears both."""
    steps = steps or (one,)
    for step in steps:
        for benchmark, axis, value in (*step.get("cells", ()), *(("vector", axis, value) for axis, value in step.get("axes", ()))):
            if axis not in labelling.AXES:
                raise ValueError(f"unknown axis {axis}")
            if not benchmark or not isinstance(benchmark, str) or (value is not None and not number(value)):
                raise ValueError("a weight: a benchmark, an axis and a number, 0 or more")
        if step.get("function") is not None and step["function"] not in FUNCTIONS:
            raise ValueError(f"function: {' or '.join(FUNCTIONS)}")
    path().parent.mkdir(parents=True, exist_ok=True)
    with ondisk.locked(path().with_name(FILE + ".lock")):
        saved = load()
        function, weights, vector, problems = saved["function"], saved["weights"], saved["vector"], saved["problems"]
        for step in steps:
            reset, normalize, shown = step.get("reset", False), step.get("normalize"), step.get("shown")
            if problems and not reset:
                raise ValueError(f"{FILE} does not read. Correct it, or reset it: {RESET}")
            if shown is not None and not problems and shown != function:
                raise ValueError(f"The function is now {FUNCTIONS[function]}. Nothing is changed.")
            function = step.get("function") or function
            if reset and function == "counts" and not problems:
                raise ValueError(f"{FUNCTIONS[function]} has no weights to reset. Nothing is changed.")
            if reset and (problems or function != "vector"):
                weights = {}
            if reset and (problems or function != "matrix"):
                vector = {}
            problems = []
            for benchmark, axis, value in step.get("cells", ()):
                weights.setdefault(benchmark, {})[axis] = value
            weights = {b: kept for b, own in weights.items() if (kept := {a: w for a, w in own.items() if w is not None})}
            for axis, value in step.get("axes", ()):
                vector[axis] = value
            vector = {a: w for a, w in vector.items() if w is not None}
            if normalize and function == "matrix":
                for axis in normalize["axes"]:
                    # the whole axis by one divisor, the saved weights of benchmarks not on this board too, and the
                    # board's cells with none saved written: every share stays what it was. A column of zeros is left
                    held = [b["key"] for b in normalize["benchmarks"] if axis in b["cells"]]
                    by = _sum_to_1([weights.get(b, {}).get(axis, 1) for b in held])
                    if by:
                        for b in held:
                            weights.setdefault(b, {}).setdefault(axis, 1)
                        for own in weights.values():
                            if axis in own:
                                own[axis] = by(own[axis])
            if normalize and function == "vector":
                for names in labelling.FAMILIES.values():
                    by = _sum_to_1([vector.get(a, 1) for a in names if a in normalize["axes"]])
                    if by:               # every axis of the family is written, the hidden ones too: every share kept
                        vector.update({a: by(vector.get(a, 1)) for a in names})
            if not all(number(w) for own in weights.values() for w in own.values()) or not all(number(w) for w in vector.values()):
                raise ValueError(UNWRITABLE)
        document = {"schema": SCHEMA, "function": function, "weights": weights}
        if vector:
            document["vector"] = vector
        ondisk.write_whole(path(), json.dumps(document, indent=2, allow_nan=False) + "\n")
