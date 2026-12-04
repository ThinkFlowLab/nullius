"""The trash of the configured runs and workspaces roots, ``<root>/.trash/<kind>/<name>.<token>/``:
where an entry goes, what keeps it out of discovery, the intent it carries, one collector
per kind, and the loop that cleans its entries step by step (``collect``). Not called yet:
nothing is renamed into the trash.

An intent is acted on only under the profile and roots it was written under
(``identity``): a profile whose data directory changed path, device or inode, moved, copied
or restored elsewhere, does not inherit pending deletions, which stay, reported as written
under another profile.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from nullius import identity, ondisk, paths

KINDS = ("run", "workspace")
VERSION = 1
INTENT = "intent.json"
STAMP = "%Y-%m-%dT%H:%M:%SZ"                           # UTC
_ENTRY = re.compile(r"(?P<name>.+)\.(?P<token>[0-9a-f]{32})", re.S)   # the token follows the last dot: a dotted name parses
_FIELDS = {"version", "kind", "token", "name", "written", "origin", "subject", "steps", "pending", "payload"}

# what ``read`` finds; only ``VALID`` may be acted on, only ``EMPTY`` removed
VALID, EMPTY, UNRECOGNISED, UNREADABLE, MISSING, DAMAGED, FUTURE, FOREIGN = (
    "valid", "empty", "unrecognised", "unreadable", "no intent", "damaged", "written by a later Nullius", "written under another profile")


class Refused(ValueError):
    """A kind, name, trash folder or destination that is not safe to use. Nothing was touched."""


class Invalid(ValueError):
    """An intent that must not be acted on; its message is one of the states above."""


def token() -> str:
    return uuid.uuid4().hex


def _component(text) -> bool:
    return isinstance(text, str) and text not in ("", ".", "..") and not any(c in text for c in ("/", os.sep, "\0"))


def parse(entry):
    """``(name, token)`` of an entry's folder name, or None when it is not one: a single
    path component, as its name is. The one check of a name and token, whoever asks."""
    found = _ENTRY.fullmatch(entry) if _component(entry) else None
    return (found["name"], found["token"]) if found and _component(found["name"]) else None


def _named(name, token) -> bool:
    return isinstance(name, str) and isinstance(token, str) and parse(f"{name}.{token}") == (name, token)


def root(kind: str, env=None) -> str:
    """The configured root *kind* is trashed under, resolved: never a caller's own choice."""
    if kind not in KINDS:
        raise Refused(f"{kind!r} is not a kind of trash")
    return os.path.realpath(paths.runs_dir(env) if kind == "run" else paths.workspaces_dir(env))


def folder(kind: str, make: bool = False, env=None) -> str:
    """The folder of *kind*'s entries, once it and ``.trash`` are real directories (no
    link) on their root's device, ours, mode 0700. ``FileNotFoundError`` when there is
    none and *make* is not asked."""
    path = root(kind, env)
    device = os.stat(path).st_dev
    for part in (".trash", kind):
        path = os.path.join(path, part)
        if make:
            try:
                os.mkdir(path, 0o700)
                os.chmod(path, 0o700)                 # the umask may have taken bits off
            except FileExistsError:
                pass
        found = os.lstat(path)
        wrong = ("is not a real folder" if not stat.S_ISDIR(found.st_mode) else "is on another device" if found.st_dev != device
                 else "belongs to another user" if found.st_uid != os.geteuid() else "is not mode 0700" if stat.S_IMODE(found.st_mode) != 0o700 else "")
        if wrong:
            raise Refused(f"{path} {wrong}")
    return path


def destination(kind: str, name: str, token: str, env=None) -> str:
    """Where *name* goes when trashed under *token*, its folders made. One that exists refuses."""
    if not _named(name, token):
        raise Refused(f"{name!r} with {token!r} names no trash entry")
    path = os.path.join(folder(kind, make=True, env=env), f"{name}.{token}")
    if os.path.lexists(path):
        raise Refused(f"{path} exists")
    return path


def in_trash(path, env=None) -> bool:
    """*path* leads to, or into, the trash of a configured root, however it is spelt: what
    discovery leaves out. Links are resolved as they are met, never after ``..`` is
    folded away; a linked ``.trash`` is left out with what it leads to. A ``.trash``
    anywhere else is read."""
    reached, trashes = os.path.realpath(path), set()
    for kind in KINDS:
        trash = os.path.join(root(kind, env), ".trash")
        trashes |= {trash, os.path.realpath(trash)}
    return any(os.path.commonpath([reached, trash]) == trash for trash in trashes)


def collector(kind: str, env=None):
    """The one collector of *kind*, never waited for: ``ondisk.Busy`` when cleanup is
    running elsewhere."""
    return ondisk.locked(os.path.join(folder(kind, env=env), LOCK), deadline=time.monotonic())


def intent(kind: str, name: str, token: str, subject: dict, payload: dict | None = None, env=None) -> dict:
    """The envelope written as ``intent.json`` in the live folder before its rename;
    ``Invalid`` for one that would not be read back."""
    return validate({"version": VERSION, "kind": kind, "token": token, "name": name, "written": time.strftime(STAMP, time.gmtime()),
                     "origin": identity.origin(env), "subject": subject, "steps": {}, "pending": None,
                     "payload": {} if payload is None else payload}, kind, name, token, env)


def _stamp(value) -> bool:
    """*value* is a time exactly as it is written here."""
    try:
        return isinstance(value, str) and datetime.strptime(value, STAMP).strftime(STAMP) == value
    except ValueError:
        return False


def _written(data) -> bool:
    """*data* is what reading it back from its file gives: no key that becomes another's, nothing JSON does not hold."""
    try:
        return ondisk.record(json.dumps(data, allow_nan=False)) == data
    except (TypeError, ValueError, RecursionError):
        return False


def validate(data, kind: str, name: str, token: str, env=None) -> dict:
    """*data* when it is the intent of this entry, written under this profile and roots;
    else ``Invalid``. The subject is the kind handler's to check against the disk, as
    are its own steps and payload."""
    if not isinstance(data, dict) or type(data.get("version")) is not int:
        raise Invalid(DAMAGED)
    if data["version"] > VERSION:
        raise Invalid(FUTURE)
    subject = identity.valid_workspace if kind == "workspace" else identity.valid_run
    if not (data["version"] == VERSION and set(data) == _FIELDS and kind in KINDS and _named(name, token)
            and (data["kind"], data["name"], data["token"]) == (kind, name, token) and _stamp(data["written"])
            and identity.valid_origin(data["origin"]) and subject(data["subject"])
            and isinstance(data["steps"], dict) and all(isinstance(k, str) and _stamp(v) for k, v in data["steps"].items())
            and (data["pending"] is None or isinstance(data["pending"], dict) and set(data["pending"]) == {"step", "reason", "at"}
                 and isinstance(data["pending"]["step"], str) and isinstance(data["pending"]["reason"], str) and _stamp(data["pending"]["at"]))
            and isinstance(data["payload"], dict) and _written(data)):
        raise Invalid(DAMAGED)
    if not identity.same_origin(data["origin"], env):
        raise Invalid(FOREIGN)
    return data


def read(kind: str, entry: str, env=None) -> tuple:
    """``(state, intent)`` of one entry of the configured root, its contents untouched; the
    intent only when ``VALID``. ``EMPTY`` is a recognised entry seen to hold nothing;
    one that cannot be listed, or whose intent is no regular file, is ``UNREADABLE``."""
    parsed = parse(entry)
    if parsed is None:
        return UNRECOGNISED, None
    try:
        fd = os.open(os.path.join(folder(kind, env=env), entry), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return UNREADABLE, None
    try:
        names = os.listdir(fd)
        if INTENT not in names:
            return (MISSING if names else EMPTY), None
        data = ondisk.read_record(INTENT, dir_fd=fd)
    except OSError:
        return UNREADABLE, None
    except ValueError:
        return DAMAGED, None
    finally:
        os.close(fd)
    try:
        return VALID, validate(data, kind, *parsed, env=env)
    except Invalid as error:
        return str(error), None


# --- cleaning entries ----------------------------------------------------------

LOCK = ".collector.lock"
BUSY = "Workspace storage is busy"
UNPROVED = "cannot be proved to be what its intent names"
_PART = re.compile(r"\.[0-9a-f]{32}\.part")           # what a write of the intent leaves when it is killed (``ondisk.write_whole``)


class Pending(Exception):
    """A step that cannot be done, or read back as done, now: why. Its entry stays as it is."""


@dataclass(frozen=True)
class Handler:
    """How entries of one kind are cleaned. Each of ``steps``, ``(name, step)`` in order, is
    called with the entry's folder, its intent and the environment: it returns once what it
    did is read back as done, with the lines to report about what it kept, or raises
    ``Pending`` or ``OSError``. It may be run again after a kill, so does again only what is
    not done. Then the entry's bytes go, ``record`` last, unless ``guard`` raises ``Pending``
    for what they still hold; ``after`` are steps left to the user."""
    kind: str
    record: str                                       # the file that proves the subject
    subject: Callable                                 # the identity read from an entry's folder
    same: Callable
    payload: Callable                                 # whether an intent's payload is one its steps read, every path in it its subject's
    steps: tuple
    after: tuple = ()
    guard: Callable = lambda path, data, env: None


def _now() -> str:
    return time.strftime(STAMP, time.gmtime())


def there(path) -> bool:
    """*path* is there; False only when it is seen not to be. OSError when that cannot be
    told: one that cannot be reached is not one that is gone."""
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    return True


def _write(kind: str, entry: str, data: dict, env) -> dict:
    """*data* as the entry's intent, once it is read back as written."""
    ondisk.write_whole(os.path.join(folder(kind, env=env), entry, INTENT), json.dumps(data), mode=0o600)
    if read(kind, entry, env) != (VALID, data):
        raise Pending("its intent is not read back as written")
    return data


def _rest(path: str) -> list:
    return [n for n in os.listdir(path) if n != INTENT]


def _empty(path: str, last: str) -> None:
    """Everything in the entry but its intent removed, *last* last: a removal stopped part
    way leaves what proves whose bytes they are."""
    for name in sorted(_rest(path), key=lambda n: n == last):
        item = os.path.join(path, name)
        if os.path.isdir(item) and not os.path.islink(item):
            shutil.rmtree(item)
        else:
            os.unlink(item)
    if _rest(path):
        raise Pending("some of its files are still there")


def _ordered(handler: Handler, data: dict) -> bool:
    """The steps recorded are the handler's first ones, none skipped: a record of a later
    step alone would let the earlier ones never run."""
    names = [name for name, _ in handler.steps] + ["bytes"] + [name for name, _ in handler.after]
    return set(data["steps"]) == set(names[:len(data["steps"])])


def _parts(path: str) -> bool:
    """The entry holds nothing but its intent and the regular files a killed write of it left."""
    return all(_PART.fullmatch(n) and stat.S_ISREG(os.lstat(os.path.join(path, n)).st_mode) for n in _rest(path))


def _proved(handler: Handler, path: str, data: dict) -> bool:
    """The entry is the subject its intent names, its bytes not recorded as gone; or holds
    nothing but that intent and what a killed write of it left, every step before the
    bytes recorded: only a removal of its bytes, stopped or done, leaves that."""
    found = handler.subject(path)
    if not there(os.path.join(path, handler.record)):
        return found is None and all(name in data["steps"] for name, _ in handler.steps) and _parts(path)
    return found is not None and handler.same(found, data["subject"]) and "bytes" not in data["steps"]


def _clean(handler: Handler, entry: str, data: dict, env) -> dict:
    path, step, kept = os.path.join(folder(handler.kind, env=env), entry), "", list(data["payload"].get("kept") or ())
    try:
        def remove(path, data, env):
            handler.guard(path, data, env)
            _empty(path, handler.record)
        for step, act in (*handler.steps, ("bytes", remove), *handler.after):
            if step in data["steps"]:
                continue
            kept += act(path, data, env) or ()
            data = _write(handler.kind, entry, {**data, "steps": {**data["steps"], step: _now()}, "pending": None,
                                                "payload": {**data["payload"], **({"kept": kept} if kept else {})}}, env)
        step = "bytes"
        if not _parts(path):                          # its bytes recorded as gone: nothing else is this cleanup's to remove
            raise Pending("it holds files again")
        for name in _rest(path):                      # a killed write of the intent leaves a part
            os.unlink(os.path.join(path, name))
        os.unlink(os.path.join(path, INTENT))         # last
        os.rmdir(path)
        return {"done": True, "step": None, "reason": "", "kept": kept}
    except (Pending, OSError, ValueError) as error:
        reason = (BUSY if isinstance(error, ondisk.Busy) else f"{error.filename}: {error.strerror}"
                  if isinstance(error, OSError) and error.filename and error.strerror else str(error))
        try:
            _write(handler.kind, entry, {**data, "pending": {"step": step, "reason": reason, "at": _now()}}, env)
        except (Pending, OSError, ValueError):
            pass                                      # reported all the same
        return {"done": False, "step": step, "reason": reason, "kept": kept}


def collect(handler: Handler, only: str | None = None, env=None) -> list:
    """Every entry of the handler's kind cleaned as far as it goes, or the one of token
    *only*: per entry its ``entry`` folder name, ``done``, else the ``step`` that failed and
    its ``reason``, and what was ``kept``. An entry whose intent is not ``VALID``, whose
    payload or recorded steps its handler does not read or which is not proved to be its
    subject is left whole, its ``reason`` saying which; one failing, or refused by the
    filesystem, does not stop the next. ``Refused`` for an *only* that is no token;
    ``ondisk.Busy`` when cleanup is running elsewhere."""
    if only is not None and not _named("a", only):
        raise Refused(f"{only!r} is no token")
    try:
        held = collector(handler.kind, env)
    except FileNotFoundError:
        return []                                     # no trash yet
    out = []
    with held:
        kind_dir = folder(handler.kind, env=env)
        for entry in sorted(n for n in os.listdir(kind_dir) if n != LOCK):
            if only is not None and (parse(entry) or ("", ""))[1] != only:
                continue
            path, left = os.path.join(kind_dir, entry), {"done": False, "step": None, "kept": []}
            try:
                state, data = read(handler.kind, entry, env)
                if state == EMPTY:
                    os.rmdir(path)
                    found = {**left, "done": True, "reason": ""}
                elif state != VALID:
                    found = {**left, "reason": state}
                elif not (_ordered(handler, data) and handler.payload(data)):
                    found = {**left, "reason": DAMAGED}
                elif not _proved(handler, path, data):
                    found = {**left, "reason": UNPROVED}
                else:
                    found = _clean(handler, entry, data, env)
            except OSError as error:
                found = {**left, "reason": f"{error.filename}: {error.strerror}" if error.filename and error.strerror else str(error)}
            out.append({"entry": entry, **found})
    return out
