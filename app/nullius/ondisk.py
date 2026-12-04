"""A file written whole, a record read, a lock, a digest."""
from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import stat
import time
import uuid

WAIT = 1.0                                            # seconds one foreground sequence of locks waits, all of them together

# a handle that searches a folder without reading it: a folder its writer cannot list (0300) is written all the same
_SEARCH = getattr(os, "O_PATH", 0) or getattr(os, "O_SEARCH", 0) or os.O_RDONLY


def write_whole(path, data, mode=None) -> None:
    """``data`` as the whole of ``path``, or ``path`` left as it was: text, bytes, or a
    function that writes text into the file it is given.

    Written beside ``path`` under a name of this write's own, then renamed over it:
    of two writers at once, each writes a complete file and the last rename wins.
    ``mode`` holds from the first byte. The folder is the caller's to make."""
    path = os.fspath(path)
    here, name = os.path.dirname(path), f".{uuid.uuid4().hex}.part"
    flags, perm = os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666 if mode is None else mode
    try:                                              # the folder as the system resolves it, held: a failure removes the file there, moved or not
        folder = os.open(here or ".", _SEARCH | os.O_DIRECTORY)
    except OSError:
        folder = None                                 # no handle on it (no descriptor left, say): by its name
    try:
        if folder is not None:
            try:
                fd = os.open(name, flags, perm, dir_fd=folder)
            except OSError as e:
                if e.errno not in (errno.EMFILE, errno.ENFILE):
                    raise
                held, folder = folder, None           # the folder took the last descriptor: by its name
                os.close(held)
        if folder is None:
            fd = os.open(os.path.join(here, name), flags, perm)
        part = name if folder is not None else os.path.join(here, name)
        try:
            text = isinstance(data, str) or callable(data)
            with (os.fdopen(fd, "w", encoding="utf-8") if text else os.fdopen(fd, "wb")) as f:
                if mode is not None and stat.S_IMODE(os.fstat(fd).st_mode) != mode:
                    os.fchmod(fd, mode)                   # the umask took bits off
                if callable(data):
                    data(f)
                else:
                    f.write(data)
            os.replace(os.path.join(here, name), path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(part, dir_fd=folder)
            raise
    finally:
        if folder is not None:
            os.close(folder)


def _regular(path, dir_fd=None) -> int:
    """*path* open to read, when it is a regular file: no link followed, and nothing waited
    for, so a FIFO put there is refused instead of read."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError(errno.EINVAL, "not a regular file", os.fspath(path))
    return fd


def _once(pairs) -> dict:
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError("a key given twice")
    return found


def record(raw) -> dict:
    """The JSON object *raw* spells; ``ValueError`` when it is not one object, names a
    key twice or nests too deep to read."""
    try:
        data = json.loads(raw, object_pairs_hook=_once)
    except RecursionError as error:
        raise ValueError("nested too deep") from error
    if not isinstance(data, dict):
        raise ValueError("not an object")
    return data


def read_record(path, dir_fd=None) -> dict:
    """``record`` of the regular file *path*, under *dir_fd* when given; ``OSError`` when
    it cannot be opened or is not one."""
    with os.fdopen(_regular(path, dir_fd), "rb") as f:
        return record(f.read())


class Busy(TimeoutError):
    """A lock still held by another at the deadline."""


def deadline(seconds=WAIT) -> float:
    """The monotonic time by which a sequence of locks is had, shared by all of them."""
    return time.monotonic() + seconds


FIRST_WAIT = 1.0         # seconds an opener waits for a lock file made at this moment by another to get its mode


def _lock_file(path, deadline=None) -> int:
    """*path* open to write, as a lock wants it (NFS locks need a writable descriptor): a regular file, no link
    followed, never replaced nor removed. Made when missing, owner read and write whatever the umask; one of
    this user's left without owner write (its maker stopped before setting its mode) gets it back, in place,
    once; another refusal is tried again for a moment, no later than *deadline*."""
    until = time.monotonic() + FIRST_WAIT
    until, repaired, again = until if deadline is None else min(until, deadline), False, False
    while True:
        if again and deadline is not None and time.monotonic() >= deadline:   # before each retry: never had late
            raise Busy(path)
        again = True
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
            made = True
        except FileExistsError:
            try:
                fd = os.open(path, os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            except FileNotFoundError:
                continue                              # gone since: made again
            except PermissionError:
                st = os.lstat(path)
                if not repaired and stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid() and not st.st_mode & 0o200:
                    os.chmod(path, stat.S_IMODE(st.st_mode) | 0o200, follow_symlinks=False)
                    repaired, again = True, False     # no wait in it: a caller with one try has it too
                    continue
                if time.monotonic() >= until:
                    if deadline is not None and until == deadline:
                        raise Busy(path) from None
                    raise
                time.sleep(max(0, min(0.005, until - time.monotonic())))
                continue
            made = False
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise OSError(errno.EINVAL, "not a regular file", os.fspath(path))
            if made and stat.S_IMODE(st.st_mode) != 0o600:
                os.fchmod(fd, 0o600)                  # published already: on failure it stays, for the next to repair
        except BaseException:
            os.close(fd)
            raise
        return fd


@contextlib.contextmanager
def locked(path, deadline=None):
    """One holder of ``path`` at a time, across processes and threads. The file holds
    nothing and is never a link or a special file.

    Without ``deadline`` it waits. With one, a monotonic time, it raises ``Busy`` once
    that passes; one already past tries once. Locks nested under one deadline share
    its wait, and the one that fails releases those taken before it."""
    import fcntl                                      # POSIX only: imported where the lock is taken
    path = os.fspath(path)
    fd = _lock_file(path, deadline)
    try:
        if deadline is None:
            fcntl.flock(fd, fcntl.LOCK_EX)
        else:
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    pass
                time.sleep(max(0, min(deadline - time.monotonic(), 0.01)))
                if time.monotonic() >= deadline:      # checked before each retry: a late waiter never takes it
                    raise Busy(path)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def sha256_of(path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()
