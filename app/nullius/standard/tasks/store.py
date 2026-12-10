"""The one writer of a person's tasks: a Custom benchmark of the user catalogue, ``benchmarks/KEY/``.

``tasks.json`` holds the tasks (the driver reads it, :mod:`nullius.standard.tasks.driver`); ``standard.json`` and
``benchmark.json`` are derived from it at every save; ``env/NAME.Dockerfile`` is a task's layer on the base image,
``files/image/NAME/Dockerfile`` a task's own image, ``files/data/NAME/`` a data folder as it was taken in. Nothing
else writes them, and the store edits no entry whose driver is not :data:`COMMAND`.

A save is checked whole before anything is written: the task's fields, :func:`definitions.problems`, the host
snapshot's reader (``payload``) and the catalogue with the card added (:func:`catalog.addable`). It is built in a
hidden folder beside the entry, then written into the entry under its lock: what changed of its files first, then
``tasks.json``, ``standard.json``, ``benchmark.json``. A crash between them is found by the next run: a task whose
files changed under its saved id is not run (the driver), and a ``tasks.json`` that is not the one
``standard.json`` names stops the run (its sha256). The first task makes the entry; the last one removed removes
it, a dataset holding one unit at least.

The page and ``nullius standard task`` call :func:`save`, :func:`delete`, :func:`read` and :func:`form`, the page
:func:`benchmarks` too; the run
builder's compile and ``nullius standard run`` ask :func:`refused` what a choice of machine cannot run."""
from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import stat
import tempfile
from http.client import HTTPException
from pathlib import Path
from typing import Dict, List, Optional

from nullius import ondisk
from nullius.catalogue import catalog, storage
from nullius.standard.backends import container
from nullius.standard.contract import definitions
from nullius.standard.proofs import pins
from nullius.standard.runner import payload, sets, shard as shards
from nullius.standard.tasks import driver

COMMAND = ["python3", "-m", "nullius.standard.tasks.driver"]
TASKS = "tasks.json"
_NAME = re.compile(r"^[a-z][a-z0-9-]{0,29}$")              # an environment's name too (definitions._ENV_KEY)
_FOLDER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_WORKDIR = re.compile(r"^(?:/[A-Za-z0-9_@+-][A-Za-z0-9_.@+-]*)+$")
TAKEN_NAMES = (definitions.BASE_ENV, driver.OWN)          # the base image's and the own images' environments
VERIFIERS = {"none": "None", "answer": "An expected answer", "command": "A command"}
ENVIRONMENTS = {"base": "The base image", "dockerfile": "A layer on the base image", "build": "Its own Dockerfile",
                "pull": "Its own image"}
SOFTWARE = {"base": ENVIRONMENTS["base"], "dockerfile": "A Dockerfile", "image": ENVIRONMENTS["pull"]}   # as a task is given


class Refused(ValueError):
    """The tasks cannot be written or read as asked. ``lines``: one a problem, ``FIELD: what to do``, the field by
    its name in the command (``name``, ``instruction``, ``data NAME``...); the message, the lines joined."""

    def __init__(self, *lines: str):
        super().__init__("; ".join(lines))
        self.lines = list(lines)


class NotFound(Refused):
    """No such benchmark of a person's tasks, or no such task."""


def owns(bench: dict) -> bool:
    """Whether a loaded benchmark is one this store writes."""
    return (bench.get("driver") or {}).get("command") == COMMAND


def _root() -> str:
    return os.path.join(storage.writable_root(catalog.ROOT), catalog.BENCHMARKS)


def title(key: str) -> str:
    """A benchmark's title, from its key: my-tasks is My tasks."""
    return key.replace("-", " ").capitalize()


def benchmarks() -> List[dict]:
    """The benchmarks this store writes, by key: ``[{key, title, tasks: the count}]``."""
    out = []
    for key in sorted(os.listdir(_root()) if os.path.isdir(_root()) else []):
        try:
            out.append({"key": key, "title": title(key), "tasks": len(read(key)["tasks"])})
        except (Refused, OSError, ValueError, KeyError):
            continue                                  # another entry, a staged one (its dot), or not readable
    return out


def _own(key: str, reading: bool = False) -> Optional[str]:
    """The entry's folder when it is this store's, None when there is none; refused when another has the key, not
    found when ``reading``: none of the person's tasks."""
    if not definitions._KEY.fullmatch(key or ""):
        raise Refused("key: lower case letters, digits and dashes, starting with a letter, at most 40")
    folder = definitions.entry_dir("benchmark", key)
    if folder is None:
        return None
    try:
        storage.ensure_writable(folder, catalog.ROOT)
        with open(os.path.join(folder, "standard.json"), encoding="utf-8") as f:
            mine = owns(json.load(f))
    except (OSError, ValueError, AttributeError):
        mine = False
    if not mine and reading:
        raise NotFound(f"no tasks of yours named {key}")
    if not mine:
        raise Refused(catalog.taken(key) or f"key: benchmarks/{key}/ is another entry, never written over: choose another key")
    return folder


def read(key: str) -> dict:
    """The entry's ``tasks.json``: ``{format, tasks: [TASK...], data: {NAME: {files, bytes}}}``."""
    folder = _own(key, reading=True)
    if folder is None:
        raise NotFound(f"no tasks of yours named {key}")
    with open(os.path.join(folder, TASKS), encoding="utf-8") as f:
        return json.load(f)


def form(key: str, name: str) -> dict:
    """A saved task as :func:`save` takes it: its Dockerfile's text, its own image's reference."""
    task = next((t for t in read(key)["tasks"] if t["name"] == name), None)
    if task is None:
        raise NotFound(f"{key} has no task {name}")
    env = task.get("environment") or {}
    folder = _own(key, reading=True)
    if "dockerfile" in env or "build" in env:
        path = env["dockerfile"] if "dockerfile" in env else env["build"] + "/Dockerfile"
        try:
            with open(container.within(folder, path), encoding="utf-8") as f:     # as the driver reads it: inside the entry
                env = {"dockerfile": f.read()}
        except ValueError as e:
            raise Refused(f"{TASKS}: {e}")
    elif "pull" in env:
        env = {"image": env["pull"]}
    return {k: task.get(k) for k in ("name", "title", "instruction", "verifier", "data", "workdir")} | {"environment": env or None}


def save(key: str, task: dict, data: Optional[Dict[str, str]] = None, was: Optional[str] = None) -> dict:
    """Add a task (``was`` None), or replace the task named ``was``, in the benchmark ``key``, made with its first
    task. ``task``: ``{name, title, instruction, verifier, data, environment, workdir}``, its ``verifier`` None,
    ``{"answer": TEXT}`` or ``{"command": TEXT}``, its ``data`` the names of its folders, its ``environment`` None,
    ``{"dockerfile": TEXT}`` (no ``FROM``: a layer on the base image; its own ``FROM``: its own image) or
    ``{"image": REF}`` (by digest, or a tag read as its digest now). ``data``: the folders to take in now, by name;
    a name not in it is one the benchmark has. ``{task, changed: {name: id}}``: the record saved, and the other
    tasks whose id changed with a data folder they share."""
    data = dict(data or {})
    with definitions._lock(f"{catalog.BENCHMARKS}/{key}"), _said():
        folder = _own(key)
        _sweep(key)
        doc = _doc(folder)
        names = [t["name"] for t in doc["tasks"]]
        if was is None and task.get("name") in names:
            raise Refused(f"name: {key} has a task {task['name']} already; edit it")
        if was is not None and was not in names:
            raise NotFound(f"{key} has no task {was}")
        if was is not None and task.get("name") != was:
            raise Refused("name: a task keeps its name")
        record, bad = _record(task, data)
        if bad:
            raise Refused(*bad)
        before = {t["name"]: t["id"] for t in doc["tasks"]}
        tasks = [record if t["name"] == record["name"] else t for t in doc["tasks"]] + ([] if was else [record])
        written = _write(key, folder, tasks, data, task.get("environment"), record["name"])
    saved = next(t for t in written if t["name"] == record["name"])
    return {"task": saved, "changed": {t["name"]: t["id"] for t in written
                                       if t["name"] != saved["name"] and before.get(t["name"]) != t["id"]}}


def delete(key: str, name: str) -> dict:
    """Remove a task; the last one removes the benchmark. ``{removed: the folder, when it went}``."""
    with definitions._lock(f"{catalog.BENCHMARKS}/{key}"), _said():
        folder = _own(key, reading=True)
        if folder is None:
            raise NotFound(f"no tasks of yours named {key}")
        _sweep(key)
        every = _doc(folder)["tasks"]
        tasks = [t for t in every if t["name"] != name]
        if len(tasks) == len(every):
            raise NotFound(f"{key} has no task {name}")
        if tasks:
            _write(key, folder, tasks, {}, None, None)
            return {}
        gone = tempfile.mkdtemp(prefix=f".removed-{key}-", dir=os.path.dirname(folder))
        os.rename(folder, os.path.join(gone, key))                # out of the catalogue at once, then away
        held = os.path.join(sets.root_dir(), sets.FOLDER, key)    # its task sets: of tasks no benchmark holds now
        if os.path.isdir(held):
            os.rename(held, os.path.join(gone, "sets"))
        shutil.rmtree(gone, ignore_errors=True)
        return {"removed": folder}


@contextlib.contextmanager
def _said():
    """A file that could not be read or written, refused with its name: what the page and the command show."""
    try:
        yield
    except OSError as e:
        raise Refused(f"{e.filename}: {e.strerror}" if e.filename and e.strerror else str(e)) from e


def _sweep(key: str) -> None:
    """What a save or a delete of ``key`` stopped by a kill left: its staged and removed folders (the entry's lock
    held, none of them is in use)."""
    for n in os.listdir(_root()) if os.path.isdir(_root()) else []:
        if re.fullmatch(rf"\.(tasks|removed)-{re.escape(key)}-[a-z0-9_]{{8}}", n):
            shutil.rmtree(os.path.join(_root(), n), ignore_errors=True)


def _doc(folder: Optional[str]) -> dict:
    if folder is None:
        return {"format": driver.FORMAT, "tasks": [], "data": {}}
    with open(os.path.join(folder, TASKS), encoding="utf-8") as f:
        doc = json.load(f)
    if doc.get("format") != driver.FORMAT:
        raise Refused(f"{TASKS}: format {doc.get('format')!r}, this Nullius writes {driver.FORMAT}")
    return doc


def own_image(env: Optional[dict]) -> bool:
    """Whether a task's environment as :func:`save` takes it is its own image: an image, or a Dockerfile with its
    own ``FROM``. Only then does it take a working directory."""
    return env is not None and ("image" in env or any(line.split(None, 1)[0].upper() == "FROM"
                                                      for line in definitions.dockerfile_lines(env.get("dockerfile") or "")))


def size(s: Optional[dict]) -> str:
    """A data folder's size as ``tasks.json`` records it (``{files, bytes}``), as the page and ``task show`` say it."""
    files, n = (s or {}).get("files", 0), (s or {}).get("bytes", 0)
    return f"{files} file{'' if files == 1 else 's'}, {n} byte{'' if n == 1 else 's'}"


def _record(task: dict, data: dict) -> tuple:
    """(the record of ``task``, what is wrong with it). An image by tag is asked of its registry for its digest."""
    bad = []
    name = task.get("name") or ""
    if not _NAME.fullmatch(name):
        bad.append("name: lower case letters, digits and dashes, starting with a letter, at most 30")
    elif name in TAKEN_NAMES:
        bad.append(f"name: {name} is the standard's word for an environment; choose another")
    title = str(task.get("title") or "").strip()
    instruction = task.get("instruction")
    if not isinstance(instruction, str) or not instruction.strip():
        bad.append("instruction: write what the agent is asked")
    verifier = task.get("verifier") or None
    if verifier is not None and not (isinstance(verifier, dict) and len(verifier) == 1 and next(iter(verifier)) in ("answer", "command")
                                     and isinstance(next(iter(verifier.values())), str) and next(iter(verifier.values())).strip()):
        bad.append("verifier: an expected answer or a command, not empty")
    folders = list(task.get("data") or [])
    for n in dict.fromkeys(folders):
        if not _FOLDER.fullmatch(str(n)):
            bad.append(f"data: {n} is not a folder's name (letters, digits, dots, dashes, underscores)")
    if len(set(folders)) != len(folders):
        bad.append("data: each folder once")
    bad += [f"data: {n} is given a folder but the task does not name it" for n in data if n not in folders]
    env = task.get("environment") or None
    if env is not None and not (isinstance(env, dict) and len(env) == 1 and next(iter(env)) in ("dockerfile", "image")
                                and isinstance(next(iter(env.values())), str) and next(iter(env.values())).strip()):
        bad.append("environment: a Dockerfile's text or an image's reference")
        env = None
    own = own_image(env)
    workdir = task.get("workdir") or None
    if own and not (isinstance(workdir, str) and _WORKDIR.fullmatch(workdir)):
        bad.append("workdir: with its own image, the absolute folder the agent starts in, where its data lands")
    elif not own and workdir is not None:
        bad.append("workdir: only with its own image; the base image's is the unit's workspace")
    record = {"name": name, "id": "", "title": title, "instruction": instruction, "verifier": verifier,
              "data": folders, "environment": None, "workdir": workdir if own else None}
    if bad or env is None:
        return record, bad
    if "image" in env:
        ref = env["image"].strip()
        if "@" not in ref:
            try:
                ref = pins.pinned(ref)
            except (ValueError, OSError, HTTPException):
                return record, [f"image: no digest found for {ref}; give name@sha256:..."]
        if not container._PULL.fullmatch(ref):
            return record, [f"image: {ref} is not pinned by digest; give name@sha256:<64 hex>"]
        record["environment"] = {"pull": ref}
    else:
        record["environment"] = {"build": f"files/image/{name}"} if own else {"dockerfile": f"env/{name}.Dockerfile"}
    return record, bad


def _write(key: str, folder: Optional[str], tasks: List[dict], data: dict, env: Optional[dict], name: Optional[str]) -> List[dict]:
    """Build the entry beside ``folder`` with ``tasks``, take ``data`` in and write the task ``name``'s Dockerfile
    (``env``), check it whole, then write it: a new entry by one rename, an entry that exists file by file in the
    order that makes a crash found. The records written, their ids set."""
    os.makedirs(_root(), exist_ok=True)
    stage = tempfile.mkdtemp(prefix=f".tasks-{key}-", dir=_root())     # hidden from the catalogue by its dot
    try:
        if folder is not None:
            for rel in ("env", "files"):
                if os.path.isdir(os.path.join(folder, rel)):
                    shutil.copytree(os.path.join(folder, rel), os.path.join(stage, rel), copy_function=_link)
        sizes = dict(_doc(folder).get("data") or {})
        for n, path in data.items():
            shutil.rmtree(os.path.join(stage, "files", "data", n), ignore_errors=True)
            sizes[n] = _take(n, path, os.path.join(stage, "files", "data", n), stage)
        changed = [f"files/data/{n}" for n in data]
        task = next((t for t in tasks if t["name"] == name), None)
        if task is not None:                                       # the saved task's Dockerfile, as given
            for rel in (f"env/{name}.Dockerfile", f"files/image/{name}"):
                _remove(os.path.join(stage, rel))
            e = task["environment"] or {}
            path = e.get("dockerfile") or (e["build"] + "/Dockerfile" if "build" in e else None)
            if path:
                os.makedirs(os.path.dirname(os.path.join(stage, path)), exist_ok=True)
                ondisk.write_whole(os.path.join(stage, path), env["dockerfile"])
                changed.append(path)
        missing = sorted({n for t in tasks for n in t["data"] if not os.path.isdir(os.path.join(stage, "files", "data", n))})
        if missing:
            raise Refused(*(f"data {n}: not a folder of {key} yet; give its path" for n in missing))
        for t in tasks:
            t["id"] = driver.unit_id(t, stage)
        used = {n for t in tasks for n in t["data"]}
        doc = {"format": driver.FORMAT, "tasks": tasks, "data": {n: s for n, s in sorted(sizes.items()) if n in used}}
        documents = {TASKS: json.dumps(doc, indent=2, ensure_ascii=False) + "\n"}
        ondisk.write_whole(os.path.join(stage, TASKS), documents[TASKS])
        documents["standard.json"] = json.dumps(_definition(key, tasks, ondisk.sha256_of(os.path.join(stage, TASKS))), indent=2) + "\n"
        documents[catalog.ENTRY] = json.dumps(_card(key, len(tasks)), indent=2) + "\n"
        for rel in ("standard.json", catalog.ENTRY):
            ondisk.write_whole(os.path.join(stage, rel), documents[rel])
        _check(key, folder, stage)
        if folder is None:
            os.rename(stage, os.path.join(_root(), key))         # catalog.addable said the name is free
            return tasks
        for rel in changed:
            here, new = os.path.join(folder, rel), os.path.join(stage, rel)
            os.makedirs(os.path.dirname(here), exist_ok=True)
            if os.path.isdir(new):
                if os.path.lexists(here):
                    os.rename(here, os.path.join(stage, ".old-" + rel.replace("/", "-")))
                os.rename(new, here)
            else:
                ondisk.write_whole(here, Path(new).read_bytes())
        for rel in (TASKS, "standard.json", catalog.ENTRY):      # in this order: see the module's docstring
            ondisk.write_whole(os.path.join(folder, rel), documents[rel])
        _prune(folder, tasks)
        return tasks
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def _link(src: str, dst: str) -> None:
    """An unchanged file of the entry in its staged copy: the same file, not a second copy of its bytes."""
    try:
        os.link(src, dst, follow_symlinks=False)
    except OSError:
        shutil.copy2(src, dst, follow_symlinks=False)


def _take(name: str, path: str, dest: str, stage: str) -> dict:
    """Copy the folder ``path`` to ``dest``, following no link: a link or a special file in it is refused.
    ``{files, bytes}``."""
    if not path.strip():
        raise Refused(f"data {name}: give its path")
    src = os.path.abspath(os.path.expanduser(path))
    if os.path.islink(src) or not os.path.isdir(src):
        raise Refused(f"data {name}: {path} is not a folder")
    if os.path.commonpath((os.path.realpath(src), os.path.realpath(stage))) == os.path.realpath(src):
        raise Refused(f"data {name}: {path} holds the catalogue itself; give a folder outside it")
    files = size = 0
    os.makedirs(dest)
    def unread(e: OSError):
        raise Refused(f"data {name}: {os.path.relpath(e.filename, src)} cannot be read; give a folder you can read")
    for d, dirs, names in os.walk(src, onerror=unread):
        rel = os.path.relpath(d, src)
        for n in sorted(dirs + names):
            p = os.path.join(d, n)
            st = os.lstat(p)
            where = os.path.normpath(os.path.join(rel, n))
            if stat.S_ISLNK(st.st_mode):
                raise Refused(f"data {name}: {where} is a link; give a folder of plain files")
            if stat.S_ISDIR(st.st_mode):
                os.makedirs(os.path.join(dest, rel, n))
            elif stat.S_ISREG(st.st_mode):
                shutil.copy2(p, os.path.join(dest, rel, n), follow_symlinks=False)
                files, size = files + 1, size + st.st_size
            else:
                raise Refused(f"data {name}: {where} is not a plain file; give a folder of plain files")
    return {"files": files, "bytes": size}


def _definition(key: str, tasks: List[dict], sha: str) -> dict:
    """``standard.json``, from the tasks: what an agent needs, the dataset, the environments, the driver."""
    workspace = [t["name"] for t in tasks if t["data"] or t["environment"] or "command" in (t["verifier"] or {})]
    envs = {t["name"]: {"summary": f"The base image with the task {t['name']}'s Dockerfile.", "dockerfile": t["environment"]["dockerfile"]}
            for t in tasks if "dockerfile" in (t["environment"] or {})}
    if any(set(t["environment"] or {}) & {"build", "pull"} for t in tasks):
        envs[driver.OWN] = {"summary": "The task's own image.", "image": definitions.OWN_IMAGE}
    label = title(key)
    return {"schema": "nullius.benchmark/v1", "key": key, "label": label, "summary": "Your own tasks.",
            "family": "agent", "needs": ["agent.task/v1"] + (["agent.workspace/v1"] if workspace else []),
            **({"needs_for": {"agent.workspace/v1": _named(workspace)}} if workspace else {}),
            "upstream": {"version": "1", "license": "unknown"},
            "driver": {"command": COMMAND, "describe": True},
            "datasets": [{"id": key, "label": label, "path": TASKS, "sha256": sha, "units": len(tasks)}],
            "units": {"noun": "task", "nouns": "tasks",
                      "categories": {"verifier": {"label": "Verifier", "names": VERIFIERS},
                                     "environment": {"label": "Environment", "names": ENVIRONMENTS}}},
            "score": {"kind": "pass", "says": "each task's verifier",
                      "runs_code": any("command" in (t["verifier"] or {}) for t in tasks)},
            **({"environments": envs} if envs else {})}


def _card(key: str, n: int) -> dict:
    """``benchmark.json``: the catalogue's card, which says nothing it does not know."""
    return {"key": key, "title": title(key), "category": "Custom", "domain": "Your own tasks.",
            "scoring": "Each task's verifier", "harness": ["standard"], "origin": "custom",
            "datasets": [{"key": key, "title": title(key), "tasks": n, "source": "your own tasks"}], "task_count": n}


def _check(key: str, folder: Optional[str], stage: str) -> None:
    """What the definition, a host run's snapshot and the catalogue say of the staged entry: refused, said."""
    with open(os.path.join(stage, "standard.json"), encoding="utf-8") as f:
        bad = definitions.problems(dict(json.load(f), _here=stage), "benchmark")
    try:
        payload._entry(Path(stage))
    except (OSError, ValueError) as e:
        bad.append(f"a host run could not carry it: {e}")
    if any(k["key"] == key for k in definitions.kits()):               # `standard run KEY` would find one of the two
        bad.append(f"key: {key} is a conformance kit's: choose another key")
    elif any(x.key == key and x.benchmark != key for x in catalog.load().datasets):
        bad.append(f"key: {key} is another benchmark's dataset: choose another key")
    else:
        with open(os.path.join(stage, catalog.ENTRY), encoding="utf-8") as f:
            bad += catalog.addable(json.load(f), replacing=key if folder else "")
    if bad:
        raise Refused(*bad)


def _prune(folder: str, tasks: List[dict]) -> None:
    """Remove what no task names any more: data folders, layers, own images."""
    named = {f"files/data/{n}" for t in tasks for n in t["data"]}
    named |= {(t["environment"] or {}).get("dockerfile") or (t["environment"] or {}).get("build") for t in tasks}
    for parent in ("files/data", "files/image", "env"):
        try:
            children = os.listdir(os.path.join(folder, parent))
        except FileNotFoundError:
            continue
        for n in children:
            if f"{parent}/{n}" not in named:
                _remove(os.path.join(folder, parent, n))


def _remove(path: str) -> None:
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    elif os.path.lexists(path):
        os.remove(path)


def _first(line: str) -> str:
    return line[:1].upper() + line[1:]


def _named(names: List[str]) -> str:
    """"the task a", "the tasks a and b"."""
    if len(names) == 1:
        return f"the task {names[0]}"
    return f"the tasks {', '.join(names[:-1])} and {names[-1]}"


def refused(bench: dict, backend: str, elsewhere: bool = False, ids=None, limit: Optional[int] = None,
            shard: Optional[tuple] = None, by: str = "id") -> List[str]:
    """Why the tasks a run takes of a benchmark this store writes cannot run on ``backend`` (``local``,
    ``container``, ``boat``), on another machine when ``elsewhere``: one line each, saying what to do. The tasks
    taken: those of ``ids`` (None: every task), of the shard, then the first ``limit``, as the run plans them
    (``shard.plan``). A layer, an own image and, on local processes, a command verifier need a container; data
    folders and an own image stay on this machine. [] for any other benchmark, or tasks the run itself will refuse."""
    if not owns(bench):
        return []
    try:
        _, tasks = driver.read(os.path.join(bench["_here"], TASKS))
    except (OSError, ValueError, KeyError, TypeError):
        return []
    chosen = [tasks[u] for _, u in shards.plan(list(tasks), shard, by, None if ids is None else list(ids), limit)]
    kind = lambda t: next(iter(t.get("environment") or {}), "base")
    boxed = [t["name"] for t in chosen if backend != "container" and
             (kind(t) != "base" or backend == "local" and "command" in (t.get("verifier") or {}))]
    here = [t["name"] for t in chosen if (elsewhere or backend == "boat") and (t.get("data") or kind(t) in ("build", "pull"))]
    out = []
    if boxed:
        one = len(boxed) == 1
        out.append(_first(f"{_named(boxed)} run{'s' if one else ''} in a container only: choose the Container backend, "
                          f"or leave {'it' if one else 'them'} out."))
    if here:
        one = len(here) == 1
        out.append(_first(f"{_named(here)} keep{'s' if one else ''} {'its' if one else 'their'} data folders or own image on "
                          f"this machine: run {'it' if one else 'them'} here, or leave {'it' if one else 'them'} out."))
    return out
