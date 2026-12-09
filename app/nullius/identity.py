"""Who is who on disk: the profile a workspaces folder belongs to, and the workspace a
folder holds. An unprovable match is no match.

A profile is its data directory, resolved. The data directory and the workspaces folder
are made before the first claim; nothing here makes them.
"""
from __future__ import annotations

import contextlib
import json
import os
import threading
import uuid

from nullius import ondisk, paths

OWNER = "._owner.json"


_HOLDS = threading.local()                            # per thread: how deep it holds each profile's lock


@contextlib.contextmanager
def held(deadline=None, env=None):
    """The profile's one lock (``paths.profile_lock``), held briefly by every change to runs,
    workspaces and judgements. Taken again in a thread that holds it, it is had at once.
    ``deadline``: as ``ondisk.locked``'s; ``ondisk.Busy`` says to try again."""
    path = paths.profile_lock(env)
    depth = getattr(_HOLDS, "depth", None)
    if depth is None:
        depth = _HOLDS.depth = {}
    if depth.get(path):
        depth[path] += 1
        try:
            yield
        finally:
            depth[path] -= 1
        return
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    try:
        lock = ondisk.locked(path, deadline)
        lock.__enter__()
    except ondisk.Busy:
        raise ondisk.Busy("Nullius is busy with another change on this profile: try again in a moment") from None
    depth[path] = 1
    try:
        yield
    finally:
        depth[path] = 0
        lock.__exit__(None, None, None)


class NotOwner(ValueError):
    """A workspaces folder that another profile owns, or whose owner cannot be read."""


def profile(env=None) -> str:
    """This process's profile, as an intent and an owner record name it."""
    return os.path.realpath(paths.data_dir(env))


def read(path):
    """The JSON in the regular file *path*: no link followed, no pipe waited for."""
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        return json.load(f)


def own(root, env=None) -> None:
    """*root* is this profile's workspaces folder: from now on when no profile had it, since
    of two taking it at once the link makes one the owner. ``NotOwner`` names another's."""
    mine, record = profile(env), os.path.join(root, OWNER)
    if not os.path.lexists(record):
        part = os.path.join(root, f".{uuid.uuid4().hex}.part")
        try:
            with open(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
                os.fchmod(f.fileno(), 0o600)          # its owner reads it back whatever the umask
                json.dump({"profile": mine}, f)
            os.link(part, record)                     # made whole or not at all; never over another's
        except FileExistsError:
            pass
        finally:
            if os.path.lexists(part):
                os.unlink(part)
    try:
        data = read(record)
        if not (isinstance(data, dict) and set(data) == {"profile"} and isinstance(data["profile"], str)):
            raise ValueError("not an owner record this Nullius reads")
    except (OSError, ValueError) as error:
        raise NotOwner(f"The owner of this workspaces folder cannot be read: {record}") from error
    if data["profile"] != mine:
        raise NotOwner(f"This workspaces folder belongs to the profile at {data['profile']}.")


def workspace(folder) -> str | None:
    """The identity of the workspace in *folder*: its UID, or its ``created`` time for one
    saved before it had a UID. None when it cannot be read or has neither."""
    from nullius import workspace as records          # where it is imported from, in time
    home, name = os.path.split(os.path.normpath(folder))
    try:
        ws = records.load(home, name)
    except (TypeError, ValueError):                   # a damaged record
        return None
    return (ws.uid or ws.created or None) if ws is not None else None
