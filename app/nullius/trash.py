"""The trash of the configured runs and workspaces roots, ``<root>/.trash/<kind>/<name>.<token>/``:
where an entry goes, what keeps it out of discovery, the intent it carries, one collector
per kind. Nothing here removes anything.

An intent is acted on only under the profile and roots it was written under
(``identity``): a profile whose data directory changed path, device or inode, moved, copied
or restored elsewhere, does not inherit pending deletions, which stay, reported as written
under another profile.
"""
from __future__ import annotations

import json
import os
import re
import stat
import time
import uuid
from datetime import datetime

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
    return ondisk.locked(os.path.join(folder(kind, env=env), ".collector.lock"), deadline=time.monotonic())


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
