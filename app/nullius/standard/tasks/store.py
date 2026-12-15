"""The one writer of a person's tasks: a Custom benchmark of the user catalogue, ``benchmarks/KEY/``.

A task is a folder, stored as ``tasks/NAME/`` exactly as it is given and exported (:data:`LAYOUT`):
``instruction.md``, the agent's prompt; ``task.json``, ``{title, image, workdir}``, each optional; at most one
verifier, ``answer.txt``, ``verify.sh`` or ``rubric.md``; a ``Dockerfile`` (no ``FROM``: a layer on the base image;
its own ``FROM``: its own image); ``data/``, the trial's starting files. :func:`checked` says what is wrong with
one, for the page and ``nullius standard task`` alike. ``tasks.json`` is the index the driver reads
(:mod:`nullius.standard.tasks.driver`); ``standard.json`` and ``benchmark.json`` are derived from it at every save.
Nothing else writes them, and the store edits no entry whose driver is not :data:`COMMAND`.

A save is checked whole before anything is written: each folder, :func:`definitions.problems`, the host
snapshot's reader (``payload``) and the catalogue with the card added (:func:`catalog.addable`). It is built in a
hidden folder beside the entry, then written into the entry under its lock: the task folders first, then
``tasks.json``, ``standard.json``, ``benchmark.json``. A crash between them is found by the next run: a task whose
folder changed under its saved id is not run (the driver), and a ``tasks.json`` that is not the one
``standard.json`` names stops the run (its sha256). The first task makes the entry; the last one removed removes
it, a dataset holding one unit at least.

The page and ``nullius standard task`` call :func:`save` (the page through :func:`put`), :func:`delete`,
:func:`read`, :func:`export` and :func:`example`, the page :func:`benchmarks`, :func:`listing` and :func:`file` too; the run builder's compile and
``nullius standard run`` ask :func:`refused` what a choice of machine cannot run, and :func:`judged` which tasks
need a judge."""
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
from typing import Dict, Iterable, List, Optional

from nullius import ondisk
from nullius.catalogue import catalog, storage
from nullius.standard.backends import container
from nullius.standard.contract import definitions
from nullius.standard.proofs import pins
from nullius.standard.runner import payload, sets, shard as shards
from nullius.standard.tasks import driver

COMMAND = ["python3", "-m", "nullius.standard.tasks.driver"]
TASKS = "tasks.json"
EXAMPLE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "example")
_NAME = re.compile(r"^[a-z][a-z0-9-]{0,29}$")              # an environment's name too (definitions._ENV_KEY)
_WORKDIR = re.compile(r"^(?:/[A-Za-z0-9_@+-][A-Za-z0-9_.@+-]*)+$")
_PATH = re.compile(r"^[^/\x00\\]+(?:/[^/\x00\\]+)*$")
TAKEN_NAMES = (definitions.BASE_ENV, driver.OWN)          # the base image's and the own images' environments
VERIFIERS = {"none": "None", "answer": "An expected answer", "command": "A command", "rubric": "A model as judge"}
ENVIRONMENTS = {"base": "The base image", "dockerfile": "A layer on the base image", "build": "Its own Dockerfile",
                "pull": "Its own image"}
SOFTWARE = {"base": ENVIRONMENTS["base"], "dockerfile": "A Dockerfile", "image": ENVIRONMENTS["pull"]}   # as a task is given
LAYOUT = ("instruction.md", "task.json", *driver.VERIFIER.values(), "Dockerfile")      # and data/
SAVE_BYTES = 64 * 1024 * 1024                             # what one save from the page may send


class Refused(ValueError):
    """The tasks cannot be written or read as asked. ``lines``: one a problem, ``WHAT: what to do``, ``WHAT`` the
    task's name or a path in its folder (``notes/task.json``), the key, or the benchmark; the message, the lines
    joined."""

    def __init__(self, *lines: str):
        super().__init__("; ".join(lines))
        self.lines = list(lines)


class NotFound(Refused):
    """No such benchmark of a person's tasks, or no such task."""


def owns(bench: dict) -> bool:
    """Whether a loaded benchmark is one this store writes."""
    return ((bench.get("driver") or {}).get("command") or [])[:len(COMMAND)] == COMMAND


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
    """The entry's ``tasks.json``: ``{format, tasks: [{name, id, title, verifier, environment, image?, workdir?,
    data}]}``."""
    folder = _own(key, reading=True)
    if folder is None:
        raise NotFound(f"no tasks of yours named {key}")
    return _doc(folder)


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
        return {"format": driver.FORMAT, "tasks": []}
    with open(os.path.join(folder, TASKS), encoding="utf-8") as f:
        doc = json.load(f)
    if doc.get("format") != driver.FORMAT:
        raise Refused(f"{os.path.basename(folder)}: tasks of an older format; delete benchmarks/{os.path.basename(folder)}/ "
                      "and add its tasks again")
    return doc


def own_image(task_json: dict, dockerfile: Optional[str]) -> bool:
    """Whether a task is its own image: ``task.json`` names an image, or its Dockerfile has its own ``FROM``. Only
    then does it take a working directory."""
    return bool(task_json.get("image")) or any(line.split(None, 1)[0].upper() == "FROM"
                                               for line in definitions.dockerfile_lines(dockerfile or ""))


def size(files: int, n: int) -> str:
    """A count of files and bytes, as the page and ``task show`` say it."""
    return f"{files} file{'' if files == 1 else 's'}, {n} byte{'' if n == 1 else 's'}"


def _copy(name: str, src: str, dest: str) -> None:
    """Copy the folder ``src`` to ``dest``, following no link: a link or a special file in it is refused, said by
    its path in the task (``NAME/data/x``)."""
    if os.path.islink(src.rstrip(os.sep) or src) or not os.path.isdir(src):      # "link/" a link too
        raise Refused(f"{name}: {src} is not a folder")
    os.makedirs(dest)
    def unread(e: OSError):
        raise Refused(f"{name}/{os.path.relpath(e.filename, src)}: cannot be read; give a folder you can read")
    bad = []
    for d, dirs, names in os.walk(src, onerror=unread):
        rel = os.path.relpath(d, src)
        for n in sorted(dirs + names):
            p, where = os.path.join(d, n), os.path.normpath(os.path.join(name, rel, n))
            st = os.lstat(p)
            if stat.S_ISLNK(st.st_mode):
                bad.append(f"{where}: a link; give plain files")
            elif stat.S_ISDIR(st.st_mode):
                os.makedirs(os.path.join(dest, rel, n))
            elif stat.S_ISREG(st.st_mode):
                shutil.copy2(p, os.path.join(dest, rel, n), follow_symlinks=False)      # its mode kept: a script runs
            else:
                bad.append(f"{where}: not a plain file; give plain files")
        dirs[:] = [n for n in dirs if not os.path.islink(os.path.join(d, n))]
    if bad:
        raise Refused(*bad)


def _misnamed(name: str) -> List[str]:
    """What is wrong with a task's name, which is a folder of the entry: nothing is copied under a name refused."""
    if not _NAME.fullmatch(name):
        return [f"{name}: a task's name is lower case letters, digits and dashes, starting with a letter, at most 30"]
    if name in TAKEN_NAMES:
        return [f"{name}: the standard's word for an environment; choose another name"]
    return []


def checked(name: str, folder: str) -> tuple:
    """(the task's index record, what is wrong with its folder, one line each as :class:`Refused` says them) of the
    folder ``folder``, a copy that holds plain files only (:func:`_copy`). The record's ``image`` is as given: a tag
    is read as its digest by :func:`save`."""
    bad = _misnamed(name)
    here = set(os.listdir(folder))
    for n in sorted(here - set(LAYOUT) - {"data"}):
        bad.append(f"{name}/{n}: not a file of a task; move it into data/, or remove it")
    if "data" in here and not os.path.isdir(os.path.join(folder, "data")):
        bad.append(f"{name}/data: a folder of the trial's starting files, not a file")
    for n in set(LAYOUT) & here:
        if os.path.isdir(os.path.join(folder, n)):
            bad.append(f"{name}/{n}: a file, not a folder")
    def text(n):
        try:
            return Path(folder, n).read_text(encoding="utf-8") if n in here and os.path.isfile(os.path.join(folder, n)) else None
        except UnicodeDecodeError:
            bad.append(f"{name}/{n}: not UTF-8 text")
            return None
    instruction = text("instruction.md")
    if instruction is None and "instruction.md" not in here:
        bad.append(f"{name}/instruction.md: missing; write the agent's prompt in it")
    elif instruction is not None and not instruction.strip():
        bad.append(f"{name}/instruction.md: empty; write the agent's prompt in it")
    verifiers = [k for k, f in driver.VERIFIER.items() if f in here]
    if len(verifiers) > 1:
        bad.append(f"{name}: {' and '.join(driver.VERIFIER[k] for k in verifiers)}: one verifier at most; keep one")
    for k in verifiers:
        said = text(driver.VERIFIER[k])
        if said is not None and not said.strip():
            bad.append(f"{name}/{driver.VERIFIER[k]}: empty; write {('the expected answer', 'the command', 'what passes')[list(driver.VERIFIER).index(k)]}, or remove it")
    raw, said = text("task.json"), {}
    if raw is not None:
        try:
            said = json.loads(raw)
        except ValueError as e:
            bad.append(f"{name}/task.json: not JSON ({e})")
            said = {}
        if not isinstance(said, dict):
            bad.append(f"{name}/task.json: an object of title, image and workdir")
            said = {}
        for k in sorted(set(said) - {"title", "image", "workdir"}):
            bad.append(f"{name}/task.json: {k} is not a field; it takes title, image and workdir")
        for k in ("title", "image", "workdir"):
            if k in said and not isinstance(said[k], str):
                bad.append(f"{name}/task.json: {k} is text")
                said.pop(k)
    dockerfile = text("Dockerfile")
    if said.get("image") and dockerfile is not None:
        bad.append(f"{name}/task.json: an image and a Dockerfile together; keep one")
    own = own_image(said, dockerfile)
    if own and not _WORKDIR.fullmatch(said.get("workdir") or ""):
        bad.append(f"{name}/task.json: with its own image, workdir is the absolute folder the agent starts in")
    elif not own and "workdir" in said:
        bad.append(f"{name}/task.json: workdir only with its own image; the base image's is the trial's workspace")
    files = count = 0
    for d, _dirs, names in os.walk(os.path.join(folder, "data")):
        for n in names:
            files, count = files + 1, count + os.path.getsize(os.path.join(d, n))
    env = ("pull" if said.get("image") else "build" if own else "dockerfile" if dockerfile is not None else "base")
    record = {"name": name, "id": "", "title": str(said.get("title") or "").strip(), "verifier": (verifiers or ["none"])[0],
              "environment": env, **({"image": said["image"].strip()} if env == "pull" else {}),
              **({"workdir": said["workdir"]} if own and said.get("workdir") else {}), "data": {"files": files, "bytes": count}}
    return record, bad


def _pinned(stage: str, record: dict) -> List[str]:
    """An own image by tag read as its digest, and written so into the staged ``task.json``; what is wrong."""
    ref = record.get("image")
    if ref is None:
        return []
    where = f"{record['name']}/task.json"
    if "@" not in ref:
        try:
            ref = pins.pinned(ref)
        except (ValueError, OSError, HTTPException):
            return [f"{where}: no digest found for the image {ref}; give name@sha256:..."]
        path = os.path.join(stage, "task.json")
        said = json.loads(Path(path).read_text(encoding="utf-8"))
        ondisk.write_whole(path, json.dumps(dict(said, image=ref), indent=2, ensure_ascii=False) + "\n")
    if not container._PULL.fullmatch(ref):
        return [f"{where}: the image {ref} is not pinned by digest; give name@sha256:<64 hex>"]
    record["image"] = ref
    return []


def save(key: str, folders: Dict[str, str], new: Iterable[str] = ()) -> dict:
    """Write each task folder of ``folders`` (its name: a folder on this machine) whole into the benchmark ``key``,
    made with its first task: a name of ``new`` is added, the others replace the task of that name. Every folder is
    copied without following a link and checked (:func:`checked`) before anything is written; the other tasks stay.
    ``{tasks: {name: id}}``, the ids of those written."""
    new = set(new)
    with definitions._lock(f"{catalog.BENCHMARKS}/{key}"), _said():
        folder = _own(key)
        _sweep(key)
        doc = _doc(folder)
        names = [t["name"] for t in doc["tasks"]]
        bad = [line for n in folders for line in _misnamed(n)]
        bad += [f"{n}: {key} has a task {n} already; edit it" for n in folders if n in new and n in names]
        if bad:
            raise Refused(*bad)
        gone = [n for n in folders if n not in new and n not in names]
        if gone:
            raise NotFound(*(f"{n}: {key} has no task {n}" for n in gone))
        if not folders:
            raise Refused(f"{key}: no task to save")
        os.makedirs(_root(), exist_ok=True)
        stage = tempfile.mkdtemp(prefix=f".tasks-{key}-", dir=_root())     # hidden from the catalogue by its dot
        try:
            records, bad = {}, []
            for n, src in folders.items():
                dest = os.path.join(stage, "tasks", n)
                try:
                    _copy(n, src, dest)
                except Refused as e:
                    bad += e.lines
                    continue
                records[n], wrong = checked(n, dest)
                bad += wrong or _pinned(dest, records[n])
            if bad:
                raise Refused(*bad)
            tasks = [records.get(t["name"], t) for t in doc["tasks"]] + [records[n] for n in folders if n not in names]
            written = _write(key, folder, stage, tasks, set(folders))
        finally:
            shutil.rmtree(stage, ignore_errors=True)
    return {"tasks": {t["name"]: t["id"] for t in written if t["name"] in folders}}


def put(key: str, tasks: Dict[str, Dict[str, Optional[bytes]]], new: Iterable[str] = ()) -> dict:
    """:func:`save`, of tasks given by their files, as the page sends them: ``{name: {path in its folder: its bytes,
    or None for the saved task's own}}``."""
    with tempfile.TemporaryDirectory(prefix="nullius-tasks-") as given:
        folders, bad = {}, []
        for i, (name, files) in enumerate(tasks.items()):
            folders[name] = root = os.path.join(given, str(i))
            os.makedirs(root)
            for rel, data in files.items():
                if not _PATH.fullmatch(rel) or any(s in (".", "..") for s in rel.split("/")):
                    bad.append(f"{name}/{rel}: not a path in a task's folder")
                    continue
                dest = os.path.join(root, rel)
                try:
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    if data is not None:
                        Path(dest).write_bytes(data)
                        continue
                except OSError as e:                     # a file and a folder of one name, a name too long
                    bad.append(f"{name}/{rel}: cannot be written ({e.strerror or e}); rename it")
                    continue
                try:
                    _link(container.within(_task(key, name), rel), dest)
                except (Refused, ValueError, OSError):
                    bad.append(f"{name}/{rel}: not saved yet; give its content")
        if bad:
            raise Refused(*bad)
        return save(key, folders, new)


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
            raise NotFound(f"{name}: {key} has no task {name}")
        if tasks:
            stage = tempfile.mkdtemp(prefix=f".tasks-{key}-", dir=_root())
            try:
                _write(key, folder, stage, tasks, set())
            finally:
                shutil.rmtree(stage, ignore_errors=True)
            return {}
        gone = tempfile.mkdtemp(prefix=f".removed-{key}-", dir=os.path.dirname(folder))
        os.rename(folder, os.path.join(gone, key))                # out of the catalogue at once, then away
        held = os.path.join(sets.root_dir(), sets.FOLDER, key)    # its task sets: of tasks no benchmark holds now
        if os.path.isdir(held):
            os.rename(held, os.path.join(gone, "sets"))
        shutil.rmtree(gone, ignore_errors=True)
        return {"removed": folder}


def _write(key: str, folder: Optional[str], stage: str, tasks: List[dict], given: set) -> List[dict]:
    """Build the entry in ``stage`` (the folders ``given`` already in ``stage/tasks/``) with ``tasks``, check it
    whole, then write it: a new entry by one rename, an entry that exists folder by folder in the order that makes a
    crash found. The records written, their ids set."""
    for t in tasks:
        if t["name"] not in given:                                 # an unchanged task: the same files, not a copy
            shutil.copytree(os.path.join(folder, "tasks", t["name"]), os.path.join(stage, "tasks", t["name"]), copy_function=_link)
        t["id"] = driver.unit_id(t["name"], os.path.join(stage, "tasks", t["name"]))
    doc = {"format": driver.FORMAT, "tasks": tasks}
    documents = {TASKS: json.dumps(doc, indent=2, ensure_ascii=False) + "\n"}
    ondisk.write_whole(os.path.join(stage, TASKS), documents[TASKS])
    documents["standard.json"] = json.dumps(_definition(key, tasks, ondisk.sha256_of(os.path.join(stage, TASKS)), stage), indent=2) + "\n"
    documents[catalog.ENTRY] = json.dumps(_card(key, len(tasks)), indent=2) + "\n"
    for rel in ("standard.json", catalog.ENTRY):
        ondisk.write_whole(os.path.join(stage, rel), documents[rel])
    _check(key, folder, stage)
    if folder is None:
        os.rename(stage, os.path.join(_root(), key))         # catalog.addable said the name is free
        return tasks
    os.makedirs(os.path.join(folder, "tasks"), exist_ok=True)
    for n in sorted(given):
        here = os.path.join(folder, "tasks", n)
        if os.path.lexists(here):
            os.rename(here, os.path.join(stage, ".old-" + n))
        os.rename(os.path.join(stage, "tasks", n), here)
    for rel in (TASKS, "standard.json", catalog.ENTRY):      # in this order: see the module's docstring
        ondisk.write_whole(os.path.join(folder, rel), documents[rel])
    _prune(folder, tasks)
    return tasks


def _link(src: str, dst: str) -> None:
    """An unchanged file of the entry in its staged copy: the same file, not a second copy of its bytes."""
    try:
        os.link(src, dst, follow_symlinks=False)
    except OSError:
        shutil.copy2(src, dst, follow_symlinks=False)


def _definition(key: str, tasks: List[dict], sha: str, stage: str) -> dict:
    """``standard.json``, from the tasks: what an agent needs, the dataset, the environments, the judge, the driver.
    The driver's command names the files a task with no data and no own image reads, so that a host run carries them
    (``payload``)."""
    workspace = [t["name"] for t in tasks if t["data"]["files"] or t["environment"] != "base" or t["verifier"] == "command"]
    envs = {t["name"]: {"summary": f"The base image with the task {t['name']}'s Dockerfile.", "dockerfile": f"tasks/{t['name']}/Dockerfile"}
            for t in tasks if t["environment"] == "dockerfile"}
    if any(t["environment"] in ("build", "pull") for t in tasks):
        envs[driver.OWN] = {"summary": "The task's own image.", "image": definitions.OWN_IMAGE}
    travel = [f"{{here}}/tasks/{t['name']}/{n}" for t in tasks if not t["data"]["files"] and t["environment"] in ("base", "dockerfile")
              for n in ("instruction.md", "task.json", driver.VERIFIER.get(t["verifier"]))
              if n and os.path.isfile(os.path.join(stage, "tasks", t["name"], n))]
    label = title(key)
    return {"schema": "nullius.benchmark/v1", "key": key, "label": label, "summary": "Your own tasks.",
            "family": "agent", "needs": ["agent.task/v1"] + (["agent.workspace/v1"] if workspace else []),
            **({"needs_for": {"agent.workspace/v1": _named(workspace)}} if workspace else {}),
            "upstream": {"version": "1", "license": "unknown"},
            "driver": {"command": COMMAND + travel, "describe": True},
            "datasets": [{"id": key, "label": label, "path": TASKS, "sha256": sha, "units": len(tasks)}],
            "units": {"noun": "task", "nouns": "tasks",
                      "categories": {"verifier": {"label": "Verifier", "names": VERIFIERS},
                                     "environment": {"label": "Environment", "names": ENVIRONMENTS}}},
            "score": {"kind": "pass", "says": "each task's verifier",
                      "runs_code": any(t["verifier"] == "command" for t in tasks),
                      **({"judge": {"says": "each task's rubric.md, against the agent's final answer"}}
                         if any(t["verifier"] == "rubric" for t in tasks) else {})},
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
        bad.append(f"{key}: a host run could not carry it: {e}")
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
    """Remove the task folders no task of the index names any more."""
    named = {t["name"] for t in tasks}
    for n in os.listdir(os.path.join(folder, "tasks")):
        if n not in named:
            _remove(os.path.join(folder, "tasks", n))


def _remove(path: str) -> None:
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    elif os.path.lexists(path):
        os.remove(path)


def _task(key: str, name: str) -> str:
    """A saved task's folder, inside the entry."""
    folder = _own(key, reading=True)
    if folder is None or not any(t["name"] == name for t in _doc(folder)["tasks"]):
        raise NotFound(f"{name}: {key} has no task {name}")
    try:
        return container.within(folder, f"tasks/{name}")
    except ValueError:
        raise NotFound(f"{name}: its folder is not in {key}; save it again")


def listing(key: str) -> Dict[str, List[dict]]:
    """Each task's files by name: ``[{path, bytes}]``, its path in the folder, folders before files."""
    out = {}
    for t in read(key)["tasks"]:
        root, files = _task(key, t["name"]), []
        for d, dirs, names in os.walk(root):
            dirs.sort()
            files += [{"path": os.path.relpath(os.path.join(d, n), root), "bytes": os.lstat(os.path.join(d, n)).st_size}
                      for n in sorted(names)]
        out[t["name"]] = files
    return out


def file(key: str, name: str, path: str) -> bytes:
    """A saved task's file, read inside its folder and nowhere else: a link or another kind of file is refused."""
    root = _task(key, name)
    try:
        p = container.within(root, path)                       # resolved, and inside the task's folder
    except ValueError:
        p = ""
    if not os.path.isfile(p):
        raise NotFound(f"{name}/{path}: not a file of the task")
    with open(p, "rb") as f:
        return f.read()


def export(key: str, name: str, dest: str) -> str:
    """Write the task ``name``'s folder as ``DEST/NAME``, exactly what :func:`save` takes back; never over a file."""
    out = os.path.join(dest, name)
    if os.path.lexists(out):
        raise Refused(f"{out}: there already; choose another folder")
    with _said():
        _copy(name, _task(key, name), out)
    return out


def example(dest: str) -> List[str]:
    """Write the example tasks, a folder each, into ``dest``: the folders written."""
    names = sorted(os.listdir(EXAMPLE))
    there = [os.path.join(dest, n) for n in names if os.path.lexists(os.path.join(dest, n))]
    if there:
        raise Refused(*(f"{p}: there already; choose another folder" for p in there))
    with _said():
        for n in names:
            _copy(n, os.path.join(EXAMPLE, n), os.path.join(dest, n))
    return [os.path.join(dest, n) for n in names]


def _first(line: str) -> str:
    return line[:1].upper() + line[1:]


def _named(names: List[str]) -> str:
    """"the task a", "the tasks a and b"."""
    if len(names) == 1:
        return f"the task {names[0]}"
    return f"the tasks {', '.join(names[:-1])} and {names[-1]}"


def _chosen(bench: dict, ids=None, limit: Optional[int] = None, shard: Optional[tuple] = None, by: str = "id") -> List[dict]:
    """The tasks a run takes of a benchmark this store writes, as the run plans them (``shard.plan``): those of
    ``ids`` (None: every task), of the shard, then the first ``limit``. [] for any other benchmark, or tasks the run
    itself will refuse."""
    if not owns(bench):
        return []
    try:
        _, tasks = driver.read(os.path.join(bench["_here"], TASKS))
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return [tasks[u] for _, u in shards.plan(list(tasks), shard, by, None if ids is None else list(ids), limit)]


def judged(bench: dict, ids=None, limit: Optional[int] = None, shard: Optional[tuple] = None, by: str = "id") -> str:
    """The tasks a run takes (:func:`_chosen`) that a model judges, said so ("the task notes is judged by a model");
    "" for none."""
    names = [t["name"] for t in _chosen(bench, ids, limit, shard, by) if t["verifier"] == "rubric"]
    return f"{_named(names)} {'is' if len(names) == 1 else 'are'} judged by a model" if names else ""


def refused(bench: dict, backend: str, elsewhere: bool = False, ids=None, limit: Optional[int] = None,
            shard: Optional[tuple] = None, by: str = "id") -> List[str]:
    """Why the tasks a run takes (:func:`_chosen`) cannot run on ``backend`` (``local``, ``container``, ``boat``),
    on another machine when ``elsewhere``: one line each, saying what to do. A Dockerfile, an own image and, on local
    processes, a command verifier need a container; data and an own image stay on this machine."""
    chosen = _chosen(bench, ids, limit, shard, by)
    boxed = [t["name"] for t in chosen if backend != "container" and
             (t["environment"] != "base" or backend == "local" and t["verifier"] == "command")]
    here = [t["name"] for t in chosen if (elsewhere or backend == "boat") and (t["data"]["files"] or t["environment"] in ("build", "pull"))]
    out = []
    if boxed:
        one = len(boxed) == 1
        out.append(_first(f"{_named(boxed)} run{'s' if one else ''} in a container only: choose the Container backend, "
                          f"or leave {'it' if one else 'them'} out."))
    if here:
        one = len(here) == 1
        out.append(_first(f"{_named(here)} keep{'s' if one else ''} {'its' if one else 'their'} data or own image on "
                          f"this machine: run {'it' if one else 'them'} here, or leave {'it' if one else 'them'} out."))
    return out
