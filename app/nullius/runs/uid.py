"""A job's identity: one UUID that stays the same wherever its folder is.

A job folder is copied, moved, mirrored from a host and opened in several
workspaces; its name is not unique either, since two roots can each hold a
job of one name. What Nullius records about a job (a judgement) is kept
under this identity, so it follows the job and not the folder.

- **declared**: the producer wrote one. A Nullius standard job carries
  ``standard.uuid`` in its ``config.json``, made at creation, kept by a run
  resumed into the same folder and new for a merge; an import carries its
  source's ``nullius.source``, derived from its format and real path at its
  first conversion, so every workspace importing it agrees, and kept by every
  reconversion and copy.
- **derived**: none was written (Harbor, imports and standard jobs from before
  their ids). A ``uuid5`` over fixed facts read from the files: the
  format, the folder name, what ran and when it started. No path of the job is a
  fact (an import's recorded source path is), so a copy or a move keeps it; a
  renamed folder is a new job.
- **pending**: nothing fixed to derive from yet: a job with no trial and no
  start (a Harbor job preparing), or a standard job from before
  ``standard.uuid`` without its ``result.json`` (still running, or killed).
  Its start is the one ``result.json`` will record; the feed's start is
  never read, since it differs from the result's and would change the uid.

Old files are never rewritten to gain an id: a derived id is a pure function
of the files. The facts carry ``"v": 1``; a change of their canonical form
bumps it and keeps this function as the reader of ``v`` 1.
"""
from __future__ import annotations

import json
import os
import uuid

import shlex

#: fixed for good: changing one changes every derived identity
NS_JOB = uuid.UUID("6f0f3a52-5c1e-4d39-9a2b-6a4c1f0e7d21")

def _recorded_source(cfg):
    """Keep identities of previously converted jobs stable without a converter."""
    if cfg.get("harness") == "atif":
        try:
            words = shlex.split(str(cfg.get("command") or ""))
            return words[words.index("nullius.importers.cli") + 1]
        except (ValueError, IndexError):
            return None
    if cfg.get("harness") == "otel":
        datasets = cfg.get("datasets")
        first = datasets[0] if isinstance(datasets, list) and datasets and isinstance(datasets[0], dict) else {}
        return first.get("path") if isinstance(first.get("path"), str) else None
    return None


def _declared(cfg: dict):
    std = cfg.get("standard") if isinstance(cfg.get("standard"), dict) else {}
    own = cfg.get("nullius") if isinstance(cfg.get("nullius"), dict) else {}
    for got in (std.get("uuid"), own.get("source")):
        try:
            return str(uuid.UUID(str(got)))
        except (ValueError, TypeError, AttributeError):
            continue
    return None


def _has_trial(job_dir: str) -> bool:
    try:
        with os.scandir(job_dir) as entries:
            return any(e.is_dir() and os.path.isfile(os.path.join(e.path, "result.json")) for e in entries)
    except OSError:
        return False


def facts(job_dir: str, cfg: dict, res: dict):
    """The fixed facts a derived identity is made of, as strings, or None while
    pending. The start is ``result.json``'s only, which nothing later rewrites."""
    std = cfg.get("standard") if isinstance(cfg.get("standard"), dict) else {}
    agents = [a for a in cfg.get("agents") or [] if isinstance(a, dict)]
    folder = os.path.basename(os.path.abspath(job_dir))
    if isinstance(cfg.get("harness"), str):          # an import from before nullius.source: its folder and recorded source
        return {"v": 1, "format": cfg["harness"], "folder": folder,
                "source": str(_recorded_source(cfg) or "")}
    start = str(res["started_at"]) if res.get("started_at") else None
    if std and not res:
        return None
    if start is None and not _has_trial(job_dir):
        return None
    if std:
        return {"v": 1, "format": "standard", "folder": folder,
                "benchmark": str(std.get("benchmark") or ""), "plugged": str(std.get("plugged") or ""),
                "model": str((agents[0] if agents else {}).get("model_name") or ""),
                "launch": str(std.get("launch") or ""),
                "shard": json.dumps(std.get("shard"), sort_keys=True) if std.get("shard") else "",
                "start": start or ""}
    return {"v": 1, "format": "harbor", "folder": folder, "job_name": str(cfg.get("job_name") or ""),
            "agents": json.dumps([[str(a.get("name") or a.get("import_path") or ""), str(a.get("model_name") or "")]
                                  for a in agents]),
            "datasets": json.dumps([str(d.get("name") or d.get("path") or "") for d in cfg.get("datasets") or []
                                    if isinstance(d, dict)]),
            "start": start or ""}


def _strict_json(path: str) -> dict:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return {}
    except ValueError as e:
        raise OSError(f"{path}: {e}") from e
    if data is not None and not isinstance(data, dict):
        raise OSError(f"{path}: not a JSON object")
    return data or {}


def strict(job_dir: str) -> str:
    """The job's uid (`of`) from its files read strictly: OSError when one that is there cannot be
    read, so a caller that must know who owns a judgement (a delete) is told the owner is unknown,
    never another uid. The trials are listed strictly too."""
    return strict_of(job_dir)[0]


def strict_of(job_dir: str) -> tuple:
    """``(uid, source)`` (`of`), both from the one strict read `strict` describes."""
    cfg, res = _strict_json(os.path.join(job_dir, "config.json")), _strict_json(os.path.join(job_dir, "result.json"))
    if not _declared(cfg) and not res.get("started_at") and not isinstance(cfg.get("harness"), str):
        searched(job_dir)                                # the trials `_has_trial` looks for, each one strictly
    return of(job_dir, cfg, res)


def searched(folder: str) -> None:
    """OSError when the folder *folder* cannot be searched for a job's or its trials'
    ``result.json``, or listed: whether it is a job, and whose, is then unknown. A file is no job."""
    try:
        os.stat(os.path.join(folder, "result.json"))
    except NotADirectoryError:
        return
    except FileNotFoundError:
        if not os.path.isdir(folder):
            return
    with os.scandir(folder) as entries:
        for e in entries:
            if e.is_dir():
                try:
                    os.stat(os.path.join(e.path, "result.json"))
                except (FileNotFoundError, NotADirectoryError):
                    pass


def of(job_dir: str, cfg: dict, res: dict) -> tuple:
    """``(uid, source)``: the job's identity and where it came from,
    ``declared``, ``derived`` or ``pending`` (uid "")."""
    got = _declared(cfg)
    if got:
        return got, "declared"
    f = facts(job_dir, cfg, res)
    if f is None:
        return "", "pending"
    return _derived(f), "derived"


def _derived(f: dict) -> str:
    return str(uuid.uuid5(NS_JOB, json.dumps(f, sort_keys=True, separators=(",", ":"))))


#: the folder a derived identity took, before #793, from a job folder spelt ``pair/``, ``pair/.`` or ``pair/..``
EARLIER_FOLDERS = ("", ".", "..")


def earlier(job_dir: str) -> set:
    """The identities the job's files derived before #793 under each spelling of `EARLIER_FOLDERS`,
    read strictly (`strict`): none for a declared or pending one. Several jobs can share one."""
    cfg, res = _strict_json(os.path.join(job_dir, "config.json")), _strict_json(os.path.join(job_dir, "result.json"))
    f = None if _declared(cfg) else facts(job_dir, cfg, res)
    return set() if f is None else {_derived(dict(f, folder=n)) for n in EARLIER_FOLDERS}
