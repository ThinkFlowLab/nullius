"""Where a run or a workspace waits while it is deleted, ``<root>/.deleting/<kind>/<name>.<token>/``
under the configured runs or workspaces root: where an entry goes, what keeps it out of
discovery, the intent it carries. Nothing here removes anything but an entry whose cleanup is
done (``remove``).
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import stat
import uuid

from nullius import identity, ondisk, paths

KINDS = ("run", "workspace")
FOLDER = ".deleting"
INTENT = "intent.json"
_ENTRY = re.compile(r"(?P<name>.+)\.(?P<token>[0-9a-f]{32})", re.S)   # the token follows the last dot: a dotted name parses


class Refused(ValueError):
    """A kind, name, folder or destination that is not safe to use. Nothing was touched."""


def token() -> str:
    return uuid.uuid4().hex


def _component(text) -> bool:
    return isinstance(text, str) and text not in ("", ".", "..") and not any(c in text for c in ("/", os.sep, "\0"))


def parse(entry):
    """``(name, token)`` of an entry's folder name, or None when it is not one: a single
    path component, as its name is."""
    found = _ENTRY.fullmatch(entry) if _component(entry) else None
    return (found["name"], found["token"]) if found and _component(found["name"]) else None


def root(kind: str, env=None) -> str:
    """The configured root *kind* is deleted under, resolved: never a caller's own choice."""
    if kind not in KINDS:
        raise Refused(f"{kind!r} is not a kind deleted here")
    return os.path.realpath(paths.runs_dir(env) if kind == "run" else paths.workspaces_dir(env))


def folder(kind: str, make: bool = False, env=None) -> str:
    """The folder of *kind*'s entries, once it and ``.deleting`` are real directories (no
    link) on their root's device, ours, mode 0700: a rename into it stays on one
    filesystem. ``FileNotFoundError`` when there is none and *make* is not asked."""
    path = root(kind, env)
    device = os.stat(path).st_dev
    for part in (FOLDER, kind):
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
    """Where *name* goes when deleted under *token*, its folders made. One that exists refuses."""
    if not (isinstance(name, str) and isinstance(token, str) and parse(f"{name}.{token}") == (name, token)):
        raise Refused(f"{name!r} with {token!r} names no entry")
    path = os.path.join(folder(kind, make=True, env=env), f"{name}.{token}")
    if os.path.lexists(path):
        raise Refused(f"{path} exists")
    return path


def in_trash(path, env=None) -> bool:
    """*path* leads to, or into, the ``.deleting`` folder of a configured root, however it
    is spelt: what discovery leaves out. Links are resolved as they are met, never after
    ``..`` is folded away; a linked ``.deleting`` is left out with what it leads to. One
    anywhere else is read."""
    reached, hidden = os.path.realpath(path), set()
    for kind in KINDS:
        top = os.path.join(root(kind, env), FOLDER)
        hidden |= {top, os.path.realpath(top)}
    return any(os.path.commonpath([reached, top]) == top for top in hidden)


def intent(kind: str, path: str, env=None) -> dict:
    """What ``intent.json`` holds: the kind, the entry's original path, this profile."""
    if kind not in KINDS:
        raise Refused(f"{kind!r} is not a kind deleted here")
    return {"kind": kind, "path": os.fspath(path), "profile": identity.profile(env)}


def read(kind: str, entry: str, env=None) -> dict | None:
    """The intent of one entry of the configured root, its contents untouched; None when
    the entry or its intent cannot be read, or it is not one of *kind*."""
    if parse(entry) is None:
        return None
    try:
        path = os.path.join(folder(kind, env=env), entry)
        if os.path.islink(path):
            return None
        data = identity.read(os.path.join(path, INTENT))
    except (OSError, ValueError):
        return None
    fields = ("kind", "path", "profile")
    if not (isinstance(data, dict) and set(data) == set(fields) and all(isinstance(data[k], str) for k in fields) and data["kind"] == kind):
        return None
    return data


def move(kind: str, path: str, env=None) -> str:
    """The folder *path*, directly in *kind*'s root, moved whole into an entry of its own by one
    rename, its intent in it: where it is now. The caller holds the profile lock. OSError or
    ``Refused`` (a rename across filesystems, a mount point, a sticky root) leaves it where it
    was, its intent taken out again: never copied."""
    path = os.path.realpath(path)
    if os.path.dirname(path) != root(kind, env):
        raise Refused(f"{path} is not in the {kind}s folder")
    to = destination(kind, os.path.basename(path), token(), env)
    said = os.path.join(path, INTENT)
    ondisk.write_whole(said, json.dumps(intent(kind, path, env)))
    try:
        os.rename(path, to)
    except OSError:
        try:
            os.unlink(said)
        except FileNotFoundError:
            pass
        raise
    return to


def entries(kind: str, env=None) -> list:
    """The paths of *kind*'s entries, an empty list when there is no folder of them."""
    try:
        where = folder(kind, env=env)
        return [os.path.join(where, n) for n in sorted(os.listdir(where))]
    except FileNotFoundError:
        return []


def hold(entry: str):
    """The entry's folder locked by this process until the descriptor is closed, so a start-up
    sweep leaves one being cleaned alone; None when another holds it. The lock goes with the process."""
    fd = os.open(entry, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    return fd


def remove(entry: str) -> None:
    """The files of an entry whose cleanup is done removed, as many as can go, its intent
    last: OSError, the first refusal, when some stay, the intent with them to say what
    they were."""
    refused = []
    for name in sorted(os.listdir(entry)):
        if name == INTENT:
            continue
        path = os.path.join(entry, name)
        try:
            if os.path.isdir(path) and not os.path.islink(path):
                shutil.rmtree(path, onexc=lambda f, p, e: refused.append(e))
            else:
                os.unlink(path)
        except OSError as e:
            refused.append(e)
    if refused:
        raise refused[0]
    try:
        os.unlink(os.path.join(entry, INTENT))
    except FileNotFoundError:
        pass
    os.rmdir(entry)
