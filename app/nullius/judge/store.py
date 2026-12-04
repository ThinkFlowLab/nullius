"""Where a judgement lives: the user's own store, by the job it judges -
``<data>/judgements/<job uid>/<trial key>.json`` (each name spelled by
`key`; ``Job.uid``, ``Trial.trial_name``) for System One's,
``<data>/judgements-llm/...`` for the LLM judge's (a trial has both,
apart, ``lane``), ``<data>/judgements-tasks/<dataset>/...`` for task
instructions - keyed by question version inside. ``<data>`` is
``home()``, the user data directory. Never in a job folder: it is its
producer's, and can be rewritten, pruned or read-only. So one judgement
shows in every workspace that holds the job, and deleting a workspace
leaves it.

Every function takes the store's base first: ``home()``, or a workspace's
folder for the store judgements were kept in before (``<workspace>/
judgements{,-llm}/<job id>/``). Until `move` has copied a workspace's into
the user's store, a read merges a job's older records from it in memory
(`overlay`, passed as ``old``) and writes nothing; a save copies in those of
the file it writes (`adopt`). The older files are never deleted or rewritten.

A try of a retried trial is a trial of its own, by its folder's name
(``<trial>.try-N``). Every version is kept, and under each every run of
one trial name: the one judged last under the version, each earlier one
under ``<version>@<its start>``. A read without a version asks for the current one
and falls back to the earlier ones the vocabulary still names
(``questions.EARLIER``), newest first, so an earlier judgement is still shown, and a write always lands under the version the record names."""
from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import re
import shutil
from types import SimpleNamespace
from typing import Optional

from nullius import ondisk, paths, trash

from . import client, questions as Q

_SAFE = re.compile(r"[^A-Za-z0-9._@+-]")


ROOTS = {"decision": "judgements", "llm": "judgements-llm"}     # one directory per judge
TASKS = "task"                       # the lane of task-instruction judgements, by dataset (`task_dataset`)
ADOPTED = "~adopted"                 # in a file: the digests of the older records copied in, so none is copied twice
MOVED = ".moved"                     # in ``<home>/judgements/``: a file per workspace whose older records are all in the user's store
CURRENT = ".current"                 # in ``<home>/judgements/``: the folders this version wrote, ``<lane root>/<name>``, ``*`` after one holding files before
SETTLED = ".settled"                 # in ``<home>/judgements/``: the folders a scan found a current job's or all copied; the first-load prompt's alone


class Unreadable(client.JudgeError, ValueError):
    """A judgement file of the user's store that cannot be read: left as it is, never written over."""
    def __init__(self, path: str):
        super().__init__(0, f"{path} cannot be read; it is left as it is. Repair or remove it, then try again.")


def home() -> str:
    """The base of the user's own store: the user data directory."""
    return paths.data_dir()


def _root(base: str, lane: str) -> str:
    return os.path.join(base, "judgements-tasks" if lane == TASKS else ROOTS.get(lane, "judgements"))


def _locked(path: str):
    """One save at a time to a judgement file, across threads and processes: a save reads, merges and writes it whole.
    A delete of the folder takes it too (`remove`)."""
    return ondisk.locked(os.path.join(os.path.dirname(path), ".lock"))


class Gone(client.JudgeError, ValueError):
    """The job a judgement was being written for was deleted meanwhile: nothing is written."""
    def __init__(self, job_dir: str):
        super().__init__(0, f"{job_dir} was deleted; its judgement is not kept.")


def _open_for(path: str, job_dir: Optional[str]):
    """The folder of `path` made, unless the job `job_dir` is gone already (`Gone`)."""
    if job_dir and not os.path.isdir(job_dir):
        raise Gone(job_dir)
    os.makedirs(os.path.dirname(path), exist_ok=True)


def _still(path: str, job_dir: Optional[str]) -> None:
    """Under the lock: `Gone` when the job was deleted since `_open_for`, the folder it made removed again."""
    if job_dir and not os.path.isdir(job_dir):
        d = os.path.dirname(path)
        if not any(n.endswith(".json") for n in (os.listdir(d) if os.path.isdir(d) else ())):
            shutil.rmtree(d, ignore_errors=True)
        raise Gone(job_dir)


def remove(folder: str) -> None:
    """A job's judgement folder deleted, under the lock its saves take, so none writes into it meanwhile."""
    if os.path.isdir(folder):
        with ondisk.locked(os.path.join(folder, ".lock")):
            shutil.rmtree(folder, ignore_errors=True)


def remove_held(folder: str, deadline=None) -> None:
    """`remove` for a caller that holds the profile lock (`paths.profile_lock`), the folder's own
    taken under it: OSError when the folder, or anything of it, is still there."""
    if os.path.isdir(folder):
        with ondisk.locked(os.path.join(folder, ".lock"), deadline):
            shutil.rmtree(folder)
    if os.path.lexists(folder):
        raise OSError(errno.ENOTEMPTY, "still there", folder)


def key(name: str) -> str:
    """A job id's or trial name's file name: the name itself when every
    character is safe, else its safe spelling and a digest of the name, so
    two names never share a file (no safe spelling holds a ``~``)."""
    safe = _SAFE.sub("_", name)
    return safe if safe == name else f"{safe}~{hashlib.sha256(name.encode('utf-8')).hexdigest()[:10]}"


def _names(name: str) -> tuple:
    """`key`, then the safe spelling alone that a store written before `key` used, still read."""
    return tuple(dict.fromkeys((key(name), _SAFE.sub("_", name))))


def _paths(base: str, job_id: str, trial_name: str, lane: str = "decision") -> list:
    """Where a judgement is written, then where an older store may hold it."""
    root = _root(base, lane)
    return [os.path.join(root, j, t + ".json") for j in _names(job_id) for t in _names(trial_name)]


def _read(paths, strict: bool = False) -> dict:
    """The first judgement file of `paths` there is, read; {} when there is none. One that
    cannot be read, or holds no JSON object: {}, or `Unreadable` when `strict` (a write), as for
    one whose `ADOPTED` is no list of digests."""
    for path in paths:
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            data = False
        if data is None:
            return {}
        if not isinstance(data, dict):
            if strict:
                raise Unreadable(path)
            return {}
        adopted = data.get(ADOPTED, [])
        if strict and not (isinstance(adopted, list) and all(isinstance(d, str) for d in adopted)):
            raise Unreadable(path)                   # its digests are what keeps a copy from being made twice
        return data
    return {}


def _with(data: dict, old) -> dict:
    """`data` with the older records `old` (a list of files' contents) merged in, in memory (`_merged`)."""
    for d in old or ():
        data = _merged(data, d)
    return data


def _versions(version: Optional[str]) -> tuple:
    return (version,) if version else (Q.VERSION, *Q.EARLIER)


def _of(rec: Optional[dict], started: Optional[str], strict: bool = False) -> bool:
    """Whether a record judged the try that started at ``started``: a retry
    runs an attempt again under its trial's name, and what was asked of the
    try before is not this one's. A record from before tries were told
    apart, or a check that names no start, takes it as it is, unless
    `strict` (an attempt with several tries): both starts are then needed, and the same."""
    if not rec:
        return True
    if strict:
        return bool(started) and rec.get("trial_started_at") == started
    return not started or rec.get("trial_started_at") in (started, None)


def _try(version: str, started: str) -> str:
    """Where a version keeps an earlier try's record, beside the latest try's under `version`."""
    return f"{version}@{started}"


def _newest(data: dict, version: str, started: Optional[str], strict: bool = False) -> Optional[str]:
    """The key of the newest record (`asked_at`) of the try `started` under `version`: its own,
    or one kept beside it (`_try`, and a revision of it beside that, ``~<digest>``)."""
    at = started and _try(version, started)
    keys = [k for k in data if k == version or at and (k == at or k.startswith(at + "~"))]
    keys = [k for k in sorted(keys, key=lambda k: k != version) if isinstance(data[k], dict) and data[k]
            and _of(data[k], started, strict)]
    return max(keys, key=lambda k: str(data[k].get("asked_at") or ""), default=None)


def _pick(data: dict, version: Optional[str], started: Optional[str] = None, strict: bool = False) -> Optional[dict]:
    for v in _versions(version):
        k = _newest(data, v, started, strict)
        if k:
            return data[k]
    return None


def _aside(data: dict, key: str) -> None:
    """The record under `key` kept beside under its start (`_try`), or with none under
    ``<key>~<its digest>``, in a slot no other record holds."""
    rec = data.pop(key)
    at = rec.get("trial_started_at")
    slot = _try(key, at) if at else f"{key}~{_digest(rec)}"
    if data.get(slot, rec) != rec:
        slot = f"{slot}~{_digest(rec)}"
    data[slot] = rec


def load(base: str, job_id: str, trial_name: str, version: Optional[str] = None, lane: str = "decision",
         started: Optional[str] = None, old: Optional[dict] = None, strict: bool = False) -> Optional[dict]:
    """The record under `version`; with none named, the current version or
    the newest earlier one that has a record. `started`: the trial's own
    start, so a record of an earlier try under its name is none of its
    (`strict`: an attempt with several tries, `_of`).
    `old`: the job's older records (`overlay`), read with it."""
    if not job_id:                   # a job with no identity yet (Job.uid_source "pending") has no judgement
        return None
    found = _paths(base, job_id, trial_name, lane)
    return _pick(_with(_read(found), _olds(old, found)), version, started, strict)


def _olds(old: Optional[dict], found) -> list:
    """The older records `old` holds for any of the spellings `found` of one file."""
    return [d for p in found for d in (old or {}).get(p) or ()]


def is_current(record: Optional[dict]) -> bool:
    """Whether a record was asked under the current vocabulary."""
    return bool(record) and record.get("questions") == Q.VERSION


def save(base: str, job_id: str, trial_name: str, record: dict, lane: str = "decision",
         started: Optional[str] = None, old: Optional[dict] = None, job_dir: Optional[str] = None,
         strict: bool = False) -> dict:
    """The record under its question version, returned as stored; other versions kept. A
    record's answers and hygiene readings merge over the version's earlier
    ones, so judging one question later does not drop the others. Saves to
    one file take turns, across processes; each writes through a temporary file of its own.
    `old`: the job's older records (`overlay`), those of this file copied in first.
    `Unreadable` when the file is there and cannot be read, `Gone` when the
    job's folder `job_dir` is no longer there: nothing is written."""
    if not job_id:
        raise ValueError("a judgement needs the job's identity")
    found = _paths(base, job_id, trial_name, lane)
    path = found[0]
    _open_for(path, job_dir)
    with _locked(path):
        _still(path, job_dir)
        data = _with(_read(found, strict=True), _olds(old, found))
        version = record.get("questions", Q.VERSION)
        mine = _newest(data, version, started, strict)       # this try's newest record, wherever it is kept
        if data.get(version) and mine != version:    # another try's, or an older revision: kept beside, and none
            _aside(data, version)                    # of its answers are this one's
        earlier = data.pop(mine) if mine and mine != version else data.get(version) or {}
        merged = dict(record, **({"trial_started_at": started} if started else {}))
        merged["answers"] = {**(earlier.get("answers") or {}), **(record.get("answers") or {})}
        if "hygiene" in earlier or "hygiene" in record:
            merged["hygiene"] = {**(earlier.get("hygiene") or {}), **(record.get("hygiene") or {})}
        data[version] = merged
        _written(os.path.dirname(path))
        ondisk.write_whole(path, json.dumps(data, indent=1), mode=0o600)
    return merged


def for_job(base: str, job_id: str, started: dict, version: Optional[str] = None, lane: str = "decision",
            old: Optional[dict] = None, strict=()) -> dict:
    """The judged trials of a job: {trial_name: record} for each trial of
    `started` - {trial_name: its start}, every trial of the job - that has
    one, as `load` picks it; `strict`: the names of those with several tries."""
    out = {}
    for name, start in started.items():
        rec = load(base, job_id, name, version, lane, start, old, strict=name in strict)
        if rec:
            out[name] = rec
    return out


def job_dirs(base: str, job_ids) -> list:
    """The folders that hold these jobs' judgements, in every lane."""
    return [d for lane in ROOTS for j in job_ids if j for n in _names(j) if os.path.isdir(d := os.path.join(_root(base, lane), n))]


def count_in(dirs) -> int:
    """The judgements stored in these folders: one per trial and lane, its versions inside."""
    return sum(n.endswith(".json") for d in dirs for _, _, names in os.walk(d) for n in names)


def all_records(base: str, job_id: Optional[str] = None, lane: str = "decision", old: Optional[dict] = None):
    """Every stored record, every version: yields (job_id, trial_name,
    version, record). One job's when `job_id` is given, with its older
    records `old` (`overlay`)."""
    root = _root(base, lane)
    try:
        jobs = list(_names(job_id)) if job_id else sorted(os.listdir(root))
    except OSError:
        jobs = []
    files = {}
    for j in jobs:
        try:
            files.update((os.path.join(root, j, n), None) for n in os.listdir(os.path.join(root, j)) if n.endswith(".json"))
        except OSError:
            continue
    files.update((p, None) for p in old or {} if os.path.dirname(os.path.dirname(p)) == root)
    for path in sorted(files):
        for version, rec in _with(_read([path]), (old or {}).get(path)).items():
            if isinstance(rec, dict):
                yield os.path.basename(os.path.dirname(path)), os.path.basename(path)[:-5], version, rec


def calibration(base: Optional[str], job_ids=()) -> Optional[dict]:
    """The judge's observed characters per token over the stored calls of
    the jobs `job_ids` (`client.calibrate`); None with no store or no sample."""
    if not base:
        return None
    return client.calibrate(rec for j in dict.fromkeys(job_ids) if j for _, _, _, rec in all_records(base, j))


def truncation_report(base: str, job_id: str, limit: Optional[int] = None, old: Optional[dict] = None) -> dict:
    """Which state kinds were cut to the limit over a job's stored calls,
    and how often - counted here. `kinds[kind]` is {calls, truncated,
    max_chars}, most-truncated first; `untyped` counts records that say
    `truncated` but carry no per-state sizes (v1), which cannot be placed."""
    from . import state as judge_state
    limit = judge_state.LIMIT if limit is None else limit
    kinds: dict = {}
    records = truncated = untyped = 0
    for _, _, _, rec in all_records(base, job_id, old=old):
        records += 1
        if rec.get("truncated"):
            truncated += 1
        entries = rec.get("states") or {}
        if not entries and rec.get("truncated"):
            untyped += 1
        for kind, e in entries.items():
            k = kinds.setdefault(kind, {"calls": 0, "truncated": 0, "max_chars": 0})
            k["calls"] += 1
            k["truncated"] += 1 if e.get("truncated") else 0
            k["max_chars"] = max(k["max_chars"], e.get("chars") or 0)
    return {"limit": limit, "records": records, "truncated": truncated, "untyped": untyped,
            "kinds": dict(sorted(kinds.items(), key=lambda kv: (-kv[1]["truncated"], kv[0])))}


def pair_key(a_trial: str, b_trial: str) -> str:
    return "pair:" + _SAFE.sub("_", a_trial) + "__vs__" + _SAFE.sub("_", b_trial)


def task_dataset(job) -> str:
    """Where a dataset's task-instruction judgements are kept (lane `TASKS`),
    so an instruction is judged once for every run of that dataset: its
    recorded path, or its registry name, so two datasets of one folder name
    keep apart; a job that names none, its own identity, and "" while it has none (pending), so it
    has no key and is judged by no one's."""
    return job.dataset_path or job.dataset or ("job:" + job.uid if job.uid else "")


def _digest(rec) -> str:
    return hashlib.sha256(json.dumps(rec, sort_keys=True).encode("utf-8")).hexdigest()[:10]


def _merged(cur: dict, data: dict) -> dict:
    """`cur`, a file's records, with the records `data` of an older store
    added: each one not there yet. Where `cur` has another under its key, the
    one shown stays there and the other is kept beside: of two tries, the
    later try's shown; of one try, the newer by `asked_at`. The other is kept
    under its start (`_try`), so a try still finds it, or with none under
    ``<key>~<its digest>``. Nothing is dropped, and a record copied in once is never
    copied again (`ADOPTED`), even after a save has changed it."""
    cur = dict(cur)
    adopted = set(cur.get(ADOPTED) or ())
    have = {_digest(r) for r in cur.values() if isinstance(r, dict)}
    for k, rec in data.items():
        if not isinstance(rec, dict) or k == ADOPTED:
            continue
        d = _digest(rec)
        if d in adopted or d in have:
            adopted.add(d)
            continue
        adopted.add(d)
        now = cur.get(k)
        if not isinstance(now, dict):
            cur[k] = rec
        else:
            a, b = now.get("trial_started_at"), rec.get("trial_started_at")
            tries = bool(a and b and a != b)
            newer = str(b) > str(a) if tries else str(rec.get("asked_at") or "") > str(now.get("asked_at") or "")
            shown, other = (rec, now) if newer else (now, rec)
            cur[k] = other
            _aside(cur, k)
            cur[k] = shown
        have |= {_digest(r) for r in cur.values() if isinstance(r, dict)}
    if adopted:
        cur[ADOPTED] = sorted(adopted)
    return cur


def _merge_into(path: str, old, job_dir: Optional[str] = None) -> None:
    """The older records `old` (a list of files' contents) into the file at `path` (`_merged`),
    under its lock; nothing written when nothing is new. `Unreadable` when the file cannot be read,
    `Gone` when the job `job_dir` was deleted."""
    _open_for(path, job_dir)
    with _locked(path):
        _still(path, job_dir)
        cur = _read([path], strict=True)
        got = _with(cur, old)
        if got != cur:
            _written(os.path.dirname(path))
            ondisk.write_whole(path, json.dumps(got, indent=1), mode=0o600)


def merge_held(path: str, old, deadline=None) -> None:
    """`_merge_into` for a caller that holds the profile lock (`paths.profile_lock`), the file's
    own taken under it: the file read again, `old` merged in, never written over, then read back.
    `Unreadable` when it cannot be read, OSError when what is read back is not what was merged."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with ondisk.locked(os.path.join(os.path.dirname(path), ".lock"), deadline):
        cur = _read([path], strict=True)
        got = _with(cur, old)
        if got != cur:
            _written(os.path.dirname(path), deadline)
            ondisk.write_whole(path, json.dumps(got, indent=1), mode=0o600)
        if _read([path], strict=True) != got:
            raise OSError(errno.EIO, "not read back as merged", path)


def _raise(e: OSError):
    raise e


def _old_files(ws_dir: str) -> list:
    """The files of a workspace's store from before, by their path in it. OSError when a folder
    of it cannot be listed: what it holds is unknown."""
    return sorted(os.path.relpath(os.path.join(d, f), ws_dir) for r in ROOTS.values() if os.path.isdir(os.path.join(ws_dir, r))
                  for d, _, fs in os.walk(os.path.join(ws_dir, r), onerror=_raise) for f in fs if f.endswith(".json"))


def _marker(ws_dir: str, into: str) -> str:
    return os.path.join(_root(into, "decision"), MOVED, os.path.basename(ws_dir))


def _bytes(path: str) -> Optional[bytes]:
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except OSError:
        return None


def _signature(ws_dir: str, files, raw: Optional[dict] = None) -> str:
    """The digest of the files `files` of a workspace's store from before, by path and contents:
    those in `raw` ({path: bytes}) as they were read, the others as they are now."""
    h = hashlib.sha256()
    for f in files:
        data = (raw or {}).get(f)
        data = _bytes(os.path.join(ws_dir, f)) if data is None else data
        h.update(f"{f}\0{hashlib.sha256(data).hexdigest() if data is not None else '-'}\n".encode("utf-8"))
    return h.hexdigest()


def moved(ws_dir: Optional[str], into: Optional[str] = None) -> bool:
    """Whether `move` copied every record of the workspace's store from before into the user's
    store, and its files are as `move` read them: one added or rewritten since, by a restore or an
    older Nullius, is read again, and so is a store whose folders cannot all be listed."""
    if not ws_dir:
        return False
    try:
        with open(_marker(ws_dir, into or home()), encoding="utf-8") as fh:
            return fh.read() == _signature(ws_dir, _old_files(ws_dir))
    except OSError:
        return False


def _mark(ws_dir: str, into: str, files, raw: Optional[dict] = None) -> None:
    os.makedirs(os.path.dirname(_marker(ws_dir, into)), exist_ok=True)
    ondisk.write_whole(_marker(ws_dir, into), _signature(ws_dir, files, raw))


def unmark(ws_dir: str, to: Optional[str] = None) -> None:
    """The workspace no longer `moved`, or, renamed to the folder `to`, still: a marker names a
    workspace by its folder, and another made later under that name is not this one."""
    try:
        if to:
            os.replace(_marker(ws_dir, home()), _marker(to, home()))
        else:
            os.remove(_marker(ws_dir, home()))
    except FileNotFoundError:
        pass


def forget(ws_dir: str, folders) -> None:
    """A workspace's older folders of a deleted job removed, and the workspace read again until a
    later `move`: a file changed meanwhile is never taken as one `move` read."""
    for d in folders:
        shutil.rmtree(d, ignore_errors=True)
    if folders:
        unmark(ws_dir)


def _places(ws_dir: str, job, into: str):
    """(an older file, the file of the user's store it belongs in) for each the workspace's store
    from before holds for `job`: under its job id its trials' and tries' (each by its own name), and
    its dataset's task records. The file is None where it is named by the job's identity and the job
    has none yet (pending)."""
    names = {}
    for t in job.trials:
        for name in (t.trial_name, *(f"{t.trial_name}.try-{i}" for i in range(1, min(getattr(t, "n_retries", 0) or 0, 99) + 1))):
            names.update((n, key(name)) for n in _names(name))
    places = [(lane, j, job.uid, names) for lane in ROOTS for j in _names(job.job_id)]
    # before, a dataset's task records were a job of their own, named `task:<dataset>`, and a job naming none its id
    places += [(TASKS, j, task_dataset(job), {})
               for j in _names("task:" + (job.dataset_path or job.dataset or "job:" + job.job_id))]
    for lane, old, new, rename in places:
        src = os.path.join(_root(ws_dir, "decision" if lane == TASKS else lane), old)
        try:
            files = sorted(f for f in os.listdir(src) if f.endswith(".json"))
        except OSError:
            continue
        for f in files:
            yield os.path.join(src, f), (os.path.join(_root(into, lane), key(new), rename.get(f[:-5], f[:-5]) + ".json")
                                         if new else None)


def owners(ws, into: Optional[str] = None, names=None) -> Optional[dict]:
    """Who each older file of the workspace `ws`'s store may belong to: {the file: {the file of the
    user's store it belongs in: the job's folder}}, over every job its roots hold, read afresh. A
    job with no identity yet claims the files it would own under ``("pending", its folder)``, and one
    whose identity cannot be read (`uid.strict`) under ``("unread", its folder)``, so they have no
    single owner until it has one. `names`: the job folders whose names share a
    spelling (`_names`) with one of these only, all that can claim a job's own files. None while one
    of its roots, or a folder in one that may be a job, cannot be read: its jobs, and so the owners,
    are unknown."""
    from dataclasses import replace
    from nullius import workspace
    from nullius.runs import parse, uid as job_uid
    into = into or home()
    roots = workspace.walked(ws)
    spelt = None if names is None else {s for n in names for s in _names(n)}
    mine = lambda name: spelt is None or not spelt.isdisjoint(_names(name))
    if not all(os.path.isdir(r) for r in roots):
        return None
    try:
        dirs = [d for d in parse.find_job_dirs(roots, strict=mine) if mine(os.path.basename(d))]
    except OSError:
        return None
    out: dict = {}
    for d in dirs:
        try:
            uid = job_uid.strict(d)                      # never the display parse's: a job read in part is no owner
        except OSError:
            uid = None
        for job in parse.split_agents([parse.parse_job(d)]):
            for src, dest in _places(ws.dir, replace(job, uid=uid or ""), into):
                out.setdefault(src, {}).setdefault(dest or ("pending" if uid == "" else "unread", d), d)
    return out


def single(owned: Optional[dict]) -> dict:
    """{older file: (the file of the user's store it belongs in, its job's folder)} for each file
    of `owners` that one job with an identity owns: the only ones ever copied."""
    out = {}
    for src, dests in (owned or {}).items():
        [(dest, job_dir)] = dests.items() if len(dests) == 1 else [(None, None)]
        if isinstance(dest, str):
            out[src] = (dest, job_dir)
    return out


def _old(path: str, raw: Optional[bytes] = None) -> Optional[dict]:
    """An older file's records (from `raw`, its bytes, when given); None when it cannot be read or
    holds no JSON object, or a version in it holds no record."""
    raw = _bytes(path) if raw is None else raw
    try:
        data = json.loads(raw) if raw is not None else False
    except ValueError:
        return None
    if data is None:
        return {}
    ok = isinstance(data, dict) and all(isinstance(r, dict) for k, r in data.items() if k != ADOPTED)
    return data if ok else None


def overlay(ws_dir: Optional[str], job, into: Optional[str] = None, only=None) -> dict:
    """What the workspace's store from before (`ws_dir`) holds for `job` (`_places`), as {the file
    of the user's store (`into`, `home()` by default) it belongs in: [its contents]}. Read only; a
    file that cannot be read is left out. Two jobs of one id in that workspace each get the same
    records, as each showed them before. `only`: {older file: the file it belongs in} (a save's,
    `single`), those alone and only where they belong in `job`'s. {} once the workspace is `moved`."""
    into = into or home()
    if not ws_dir or not job.uid or moved(ws_dir, into):
        return {}
    out: dict = {}
    for src, dest in _places(ws_dir, job, into):
        data = _old(src) if dest and (only is None or only.get(src) == dest) else None
        if data:
            out.setdefault(dest, []).append(data)
    return out


def adopt(ws_dir: str, job, into: Optional[str] = None, only=None) -> None:
    """Copy `overlay` (`only` those older files) into the user's store, file by file under each
    file's lock. The workspace's files are left as they are."""
    for path, old in overlay(ws_dir, job, into, only).items():
        _merge_into(path, old, getattr(job, "dir", None))


def adopt_owned(ws, into: Optional[str] = None, dirs=None) -> Optional[set]:
    """Copy into the user's store each older file of the workspace `ws` that one job owns
    (`single`), of the job folders `dirs` only when given: the files copied (read, if empty), or
    None, nothing copied, while a root cannot be read. A file several jobs may own stays where it is."""
    owned = owners(ws, into)
    if owned is None:
        return None
    by_dest, done = {}, set()
    for src, (dest, job_dir) in single(owned).items():
        if dirs is None or job_dir in dirs:
            data = _old(src)
            if data is not None:
                done.add(src)
            if data:
                by_dest.setdefault(dest, (job_dir, []))[1].append(data)
    for dest, (job_dir, old) in by_dest.items():
        _merge_into(dest, old, job_dir)
    return done


def hand_over(base: str, jobs, folders, into: str, lock: str, still) -> None:
    """The older records the deleted `jobs` own in `folders`, relative to `base` (a workspace's
    store from before), merged into the user's store `into`, then removed where they were.
    Read with nothing held. Then, under the profile lock `lock`, whatever was read: `still()`
    holds, and per folder, its own lock under it, every file in it is one that was read, as it
    was read, of one place in the user's store; they are merged and read back (`merge_held`),
    those files alone removed, then the folder. `trash.Pending`, the folder left whole, when
    `still()` does not hold or the folder holds anything else: a file changed, added, nested,
    unreadable or of no single place. A folder gone already was handed over before."""
    read: dict = {}                      # older file: (its bytes, its records, the files they belong in)
    for job in jobs:
        for src, dest in _places(base, job, into):
            if os.path.relpath(os.path.dirname(src), base) in folders:
                raw = _bytes(src)
                read.setdefault(src, (raw, _old(src, raw), set()))[2].add(dest)
    with ondisk.locked(lock, until := ondisk.deadline()):
        if not still():
            raise trash.Pending(f"{base} changed during cleanup")
        for folder in (os.path.join(base, rel) for rel in folders):
            if not trash.there(folder):
                continue
            with ondisk.locked(os.path.join(folder, ".lock"), until):
                files, merged = [os.path.join(folder, n) for n in sorted(os.listdir(folder)) if n != ".lock"], {}
                for src in files:
                    raw, records, dests = read.get(src, (None, None, ()))
                    if raw is None or records is None or len(dests) != 1 or None in dests or os.path.islink(src) or _bytes(src) != raw:
                        raise trash.Pending(f"{src} is not a record of the deleted jobs alone, as it was read")
                    if records:
                        merged.setdefault(*dests, []).append(records)
                for dest, old in merged.items():
                    merge_held(dest, old, until)
                for src in (*files, os.path.join(folder, ".lock")):
                    os.unlink(src)
            os.rmdir(folder)
            with contextlib.suppress(FileNotFoundError):     # read again until a later `move`, as after `forget`
                os.remove(_marker(base, into))


def records_of(base: str, uids, olds=()) -> int:
    """How many trial records the jobs `uids` have in the user's store, their older records `olds`
    (`overlay`s) counted with them, nothing copied."""
    dirs = {os.path.join(_root(base, lane), key(u)) for lane in ROOTS for u in uids if u}
    found = {os.path.join(d, n) for d in dirs if os.path.isdir(d) for n in os.listdir(d) if n.endswith(".json")}
    return len(found | {p for o in olds for p in o if os.path.dirname(p) in dirs})


def old_stores(home_dir: str, into: Optional[str] = None, exact: bool = False, hint: bool = False) -> list:
    """[(workspace, its count of older records)] for each workspace whose store from before holds
    any, until it is `moved`; one whose folders cannot all be listed counts those it can. Then, when
    `exact` (the Move dialog), the records under an identity from before #793 (`earlier_entries`);
    else one entry counting none while the user's store may hold some (`earlier_maybe`, by its
    `hint` for the first-load prompt)."""
    from nullius import workspace
    out = []
    for ws in workspace.list_all(home_dir):
        try:
            n = len(_old_files(ws.dir))
        except OSError:
            n = -1
        if n and not moved(ws.dir, into):
            out.append((ws, max(n, 0)))
    into = into or home()
    if not earlier_maybe(into, hint and not exact):
        return out
    return out + (earlier_entries(home_dir, into) if exact else [_entry(EARLIER_LABEL, 0)])


# Judgements a job's identity derived before #793 is kept under, when the job was opened from a
# root spelt `pair/`, `pair/.` or `pair/..` (`uid.earlier`): copied to the job's identity of now by
# `move` alone, and only where one job of the readable registered workspaces derives it.
EARLIER_LANES = (("decision", ""), ("llm", ""), (TASKS, "job:"))     # a dataset-less job's task records: `task_dataset`
EARLIER_LABEL = "Earlier job identities"
UNLISTED = "a folder of judgements cannot be listed"
_UID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def _entry(label: str, n: int) -> tuple:
    return SimpleNamespace(label=label, dir=None), n


def _listed(path: str) -> list:
    """The names in the folder `path`: [] when there is none, OSError when it cannot be listed."""
    try:
        return sorted(os.listdir(path))
    except (FileNotFoundError, NotADirectoryError):
        return []


def _lane_list(into: str, which: str) -> Optional[set]:
    """The entries of the list `which` (`CURRENT`, `SETTLED`): none when there is none, None when it cannot be read."""
    try:
        with open(os.path.join(_root(into, "decision"), which), encoding="utf-8") as fh:
            return set(fh.read().split())
    except FileNotFoundError:
        return set()
    except (OSError, ValueError):
        return None


def _note(into: str, which: str, entries: set, deadline=None) -> None:
    """`entries` added to the list `which`, under its lock, not waited for past `deadline`. Best
    effort: a list that cannot be read, written or locked in time is left as it is, and the move
    stays offered."""
    if not entries or entries <= (_lane_list(into, which) or set()):
        return
    root = _root(into, "decision")
    try:
        os.makedirs(root, exist_ok=True)
        with ondisk.locked(os.path.join(root, which + ".lock"), deadline):
            have = _lane_list(into, which)
            if have is not None:
                ondisk.write_whole(os.path.join(root, which), "".join(n + "\n" for n in sorted(have | entries)), mode=0o600)
    except OSError:
        pass


def _written(folder: str, deadline=None) -> None:
    """Before a write into the lane folder `folder`: it noted in `CURRENT` as this version's, with
    a ``*`` when it held files already, records an earlier identity's may be among."""
    into, name = os.path.dirname(os.path.dirname(folder)), os.path.basename(folder)
    entry = os.path.relpath(folder, into)
    have = _lane_list(into, CURRENT) or set()
    if not _candidate(name) or entry in have or entry + "*" in have:
        return
    try:
        held = any(n.endswith(".json") for n in _listed(folder))
    except OSError:
        held = True
    _note(into, CURRENT, {entry + "*" if held else entry}, deadline)


def _lane_entry(into: str, lane: str, name: str) -> str:
    return os.path.relpath(os.path.join(_root(into, lane), name), into)


def _candidate(name: str) -> bool:
    """Whether a folder of a lane is named by a job identity (`key`), as an earlier one would be."""
    return any(_UID.fullmatch(name.partition("~")[0].removeprefix(_SAFE.sub("_", prefix))) for _, prefix in EARLIER_LANES)


def earlier_maybe(into: str, hint: bool = False) -> bool:
    """Whether the user's store may hold records under an earlier identity: a folder of it named by
    an identity, or one that cannot be listed. With `hint` (the first-load prompt), none this version
    wrote alone (`CURRENT`) or a scan settled (`SETTLED`). No workspace or job is read; which are
    earlier is told when the dialog opens (`earlier_entries`)."""
    known = (_lane_list(into, CURRENT) or set()) | (_lane_list(into, SETTLED) or set()) if hint else set()
    for lane, _ in EARLIER_LANES:
        try:
            names = _listed(_root(into, lane))
        except OSError:
            return True
        if any(_candidate(n) and _lane_entry(into, lane, n) not in known for n in names):
            return True
    return False


def _walked(ws) -> list:
    """`workspace.walked`, nothing of a manifest whose roots are no list of paths (`workspace.every` refuses it)."""
    from nullius import workspace
    try:
        return [r for r in workspace.walked(ws) if isinstance(r, str)]
    except TypeError:
        return []


def stray(home_dir: str, into: str) -> tuple:
    """({an earlier identity some folder of the user's store is named by: {the identity of now of each
    job of the registered workspaces that derived it: its folder}}, [why that may miss an owner or a
    folder], {(lane, folder name) of the store}, {the folders this version wrote into that held files
    already: never copied}, {(lane, folder name) whose owner may be unknown}). An identity a job holds
    now is none, and so is a folder only this version wrote (`CURRENT`). Every root and job is read
    afresh, strictly."""
    from nullius import workspace
    from nullius.runs import parse, uid as job_uid
    why, names = [], set()
    for lane, prefix in EARLIER_LANES:
        try:
            names |= {(lane, n) for n in _listed(_root(into, lane))}
        except OSError:
            why.append(UNLISTED)
    try:
        spaces = workspace.every(home_dir)
    except OSError as e:
        why.append(str(e))
        spaces = workspace.list_all(home_dir)
    cur = _lane_list(into, CURRENT)
    if cur is None:
        why.append("the list of judgements written cannot be read")
    names = {(lane, n) for lane, n in names if _lane_entry(into, lane, n) not in (cur or ())}
    written = {e[:-1] for e in cur or () if e.endswith("*")}
    jobs = {}
    for root in dict.fromkeys(r for ws in spaces for r in _walked(ws)):
        try:
            if not os.path.isdir(root):
                raise OSError(f"{root} is not there")
            for d in parse.find_job_dirs([root], strict=lambda _: True):
                jobs[d] = (job_uid.strict(d), job_uid.earlier(d))
        except OSError:
            why.append("a root or a job cannot be read")
    now = {u for u, _ in jobs.values() if u}
    uid_of = lambda lane, n: n.partition("~")[0][len("job_"):] if lane == TASKS else n    # `key("job:" + uid)`
    held = {uid_of(lane, n) for lane, n in names}
    _note(into, SETTLED, {_lane_entry(into, lane, n) for lane, n in names if uid_of(lane, n) in now})
    unknown = {(lane, n) for lane, n in names if _candidate(n) and uid_of(lane, n) not in now}
    out: dict = {}
    for d, (u, olds) in jobs.items():
        for o in (olds & held) - now:
            if any((lane, key(prefix + o)) in names for lane, prefix in EARLIER_LANES):
                out.setdefault(o, {}).setdefault(u, d)
    return out, list(dict.fromkeys(why)), names, written, unknown


WRITTEN = "written"     # `_earlier_left`: a folder this version wrote into while it held files, never copied


def _copied(dest: str, data: dict) -> bool:
    """Whether every record of `data` is in the file `dest` already, or was copied into it (`ADOPTED`).
    `Unreadable` when that file cannot be read."""
    cur = _read([dest], strict=True)
    have = set(cur.get(ADOPTED) or ()) | {_digest(r) for r in cur.values() if isinstance(r, dict)}
    return all(_digest(r) in have for k, r in data.items() if k != ADOPTED and isinstance(r, dict))


def _earlier_left(into: str, found: tuple) -> list:
    """[(an earlier identity, a file under it, the file it belongs in or None while it has no single
    owner, its job's folder, its records, None when it or the file it belongs in cannot be read,
    False for a folder that cannot be listed, `WRITTEN` for one this version wrote into)] for each
    not copied yet."""
    owned, why, names, written, _ = found
    out, done = [], set()
    for old, owners in owned.items():
        [(now, job_dir)] = owners.items() if len(owners) == 1 and not why else [(None, None)]
        for lane, prefix in EARLIER_LANES:
            if (lane, key(prefix + old)) not in names:
                continue
            src = os.path.join(_root(into, lane), key(prefix + old))
            dest = os.path.join(_root(into, lane), key(prefix + now)) if now else None
            if _lane_entry(into, lane, key(prefix + old)) in written:
                out.append((old, src, None, None, WRITTEN))
                continue
            try:
                files = [f for f in _listed(src) if f.endswith(".json")]
            except OSError:
                out.append((old, src, None, None, False))
                continue
            n = len(out)
            for f in files:
                data, to = _old(os.path.join(src, f)), dest and os.path.join(dest, f)
                try:
                    if to and data is not None and _copied(to, data):
                        continue
                except Unreadable:
                    data = None
                out.append((old, os.path.join(src, f), to, job_dir, data))
            if dest and len(out) == n:
                done.add(_lane_entry(into, lane, key(prefix + old)))     # every record of it copied
    _note(into, SETTLED, done)
    return out


def earlier_entries(home_dir: str, into: str) -> list:
    """`old_stores`' entries for the files under an earlier identity not copied yet: one for those
    one job owns, one per identity several jobs may own, naming them, and one while some cannot be told."""
    owned, why, _, _, unknown = found = stray(home_dir, into)
    left = _earlier_left(into, found)
    mixed, left = [i[1] for i in left if i[4] == WRITTEN], [i for i in left if i[4] != WRITTEN]
    out = [_entry(EARLIER_LABEL, n) for n in [sum(1 for i in left if i[2] and i[4])] if n]
    for old, owners in owned.items():
        n = sum(1 for i in left if i[0] == old and not i[2] and i[4])
        if n and not why and len(owners) > 1:
            out.append(_entry(_several(old, owners), n))
    n = sum(1 for i in left if why or not i[4])
    if n or UNLISTED in why or why and unknown:
        out.append(_entry(f"{EARLIER_LABEL} ({', '.join(why) or 'a file cannot be read'})", n))
    return out + [_entry(_mixed(mixed), len(mixed))] if mixed else out


def _mixed(folders: list) -> str:
    return f"{EARLIER_LABEL} saved to since, never copied: {', '.join(sorted(folders))}"


def _several(old: str, owners: dict) -> str:
    return f"Earlier job identity {old}, which several jobs may own: {', '.join(sorted(owners.values()))}"


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def move(home_dir: str, into: Optional[str] = None) -> list:
    """Copy every workspace's older records into the user's store, the older files left as they
    are, and mark each workspace whose every file went (`moved`), so reads stop consulting it.
    A workspace is left for a later move, as one line in the list returned, while one of its roots
    or folders cannot be read, or one of its files cannot be read, belongs to no job its roots
    hold, or may belong to several (`owners`: a job id two jobs share, one still starting, or one that cannot be read):
    such a file is copied nowhere, and still read as before. Then the records under an identity
    from before #793 (`_move_earlier`), whatever a page was shown. Safe to run again."""
    into = into or home()
    left = []
    for ws, _ in old_stores(home_dir, into):
        if ws.dir is None:                               # an earlier identity's: `_move_earlier`, afresh
            continue
        try:
            files = _old_files(ws.dir)                   # first: one added during the move leaves the workspace unmarked
        except OSError:
            left.append(f"{ws.label} (a folder cannot be read)")
            continue
        owned = owners(ws, into)
        if owned is None:
            left.append(f"{ws.label} (a root cannot be read)")
            continue
        raw = {f: _bytes(os.path.join(ws.dir, f)) for f in files}
        one = single(owned)
        unread, shared, pending, hidden, by_dest = 0, 0, 0, 0, {}
        for src, dests in owned.items():
            rel = os.path.relpath(src, ws.dir)
            data = _old(src, raw.get(rel))
            if data is None:
                unread += 1
            elif src not in one:                         # unresolved: whose it is cannot be told
                if all(isinstance(d, str) for d in dests):
                    shared += 1
                elif any(d[0] == "unread" for d in dests if not isinstance(d, str)):
                    hidden += 1
                else:
                    pending += 1
            elif data:
                dest, job_dir = one[src]
                by_dest.setdefault(dest, (job_dir, []))[1].append(data)
        for dest, (job_dir, old) in by_dest.items():
            _merge_into(dest, old, job_dir)
        orphans = len({os.path.join(ws.dir, f) for f in files} - set(owned))
        why = [_plural(n, *w) for n, w in ((unread, ("file cannot be read", "files cannot be read")),
                                           (orphans, ("record of no job found", "records of no job found")),
                                           (shared, ("record two jobs share", "records several jobs share")),
                                           (pending, ("record of a job still starting", "records of jobs still starting")),
                                           (hidden, ("record of a job that cannot be read", "records of jobs that cannot be read"))) if n]
        if why:
            left.append(f"{ws.label} ({', '.join(why)})")
        else:
            _mark(ws.dir, into, files, raw)
    return left + _move_earlier(home_dir, into)


def _move_earlier(home_dir: str, into: str) -> list:
    """`move`'s part for the files under an earlier identity, every job read afresh: each one job
    owns copied into that job's file, the old file left as it is. Nothing is copied while a
    workspace, a root, a job or a lane of the store cannot be read. The lines name what is left."""
    owned, why, _, _, unknown = found = stray(home_dir, into)
    left = _earlier_left(into, found)
    mixed, left = [i[1] for i in left if i[4] == WRITTEN], [i for i in left if i[4] != WRITTEN]
    if why:
        return [f"{EARLIER_LABEL} ({', '.join(why)})"] if left or mixed or UNLISTED in why or unknown else []
    lines, unwritten, unfinished = [], 0, set()
    for old, src, dest, job_dir, data in left:
        if dest and data:
            try:
                _merge_into(dest, [data], job_dir)
                continue
            except (OSError, client.JudgeError):     # `Unreadable`, `Gone`: this one left for later
                unwritten += 1
        if not (dest and data == {}):               # an empty file has nothing to copy
            unfinished.add(os.path.dirname(src))
    _note(into, SETTLED, {os.path.relpath(os.path.dirname(src), into) for _, src, dest, _, data in left
                          if dest and data is not False and os.path.dirname(src) not in unfinished})
    for old, owners in owned.items():
        n = sum(1 for i in left if i[0] == old and not i[2] and i[4])
        if n:
            lines.append(f"{_several(old, owners)} ({_plural(n, 'record', 'records')})")
    why = [_plural(n, *w) for n, w in ((sum(1 for i in left if i[4] is None), ("file cannot be read", "files cannot be read")),
                                       (sum(1 for i in left if i[4] is False), ("folder cannot be listed", "folders cannot be listed")),
                                       (unwritten, ("file cannot be written", "files cannot be written"))) if n]
    return lines + ([f"{EARLIER_LABEL} ({', '.join(why)})"] if why else []) + ([_mixed(mixed)] if mixed else [])
