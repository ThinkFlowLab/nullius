"""Canonical names, with read compatibility for earlier catalogues, jobs and recipes."""
from __future__ import annotations

BACKENDS = ("local", "container", "boat")


def backend(value):
    """``docker``, the container backend's earlier name, reads as ``container``."""
    return "container" if value == "docker" else value


def kind(value: str) -> str:
    """``feature`` and ``capability``, a Module's earlier names, read as ``module``."""
    return "module" if value in ("feature", "capability") else value


def wire(value):
    """``module`` as files, job records and drivers are given it: ``capability``, the word version 1 fixed."""
    return "capability" if value == "module" else value


def port(value: str) -> str:
    return "cap." + value[len("feature."):] if isinstance(value, str) and value.startswith("feature.") else value


def definition(value):
    """Normalize only schema vocabulary; preserve commands, paths and user options."""
    if not isinstance(value, dict):
        return value
    result = dict(value)
    if result.get("schema") == "nullius.feature/v1":
        result["schema"] = "nullius.capability/v1"
    if "family" in result:
        result["family"] = kind(result["family"])
    for field in ("needs", "offers"):
        if isinstance(result.get(field), list):
            result[field] = [port(p) for p in result[field]]
    for field in ("proven", "needs_skills"):
        if isinstance(result.get(field), dict):
            result[field] = {port(p): record for p, record in result[field].items()}
    if isinstance(result.get("versions"), dict):
        result["versions"] = {v: definition(block) for v, block in result["versions"].items()}
    return result
