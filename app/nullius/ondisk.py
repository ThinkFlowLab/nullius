"""A file written whole, a lock, a digest, and the numbers a JSON file read back may hold."""
from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import stat
import time
import uuid

# a handle that searches a folder without reading it: a folder its writer cannot list (0300) is written all the same
_SEARCH = getattr(os, "O_PATH", 0) or getattr(os, "O_SEARCH", 0) or os.O_RDONLY


def _float(text: str):
    x = float(text)
    return x if x - x == 0 else None             # 1e999 reads as infinity


# ``json.load``'s hooks for a file a run, a provider or a hand wrote: what is no number (NaN, Infinity), and a
# number no page can print (a whole one past 19 digits, one past what a float holds), read as absent
NUMBERS = {"parse_constant": lambda _: None, "parse_int": lambda text: int(text) if len(text) < 20 else None,
           "parse_float": _float}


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


FIRST_WAIT = 1.0         # seconds an opener waits for a lock file made at this moment by another to get its mode


def _lock_file(path) -> int:
    """*path* open to write, as a lock wants it (NFS locks need a writable descriptor): a regular file, no link
    followed, never replaced nor removed. Made when missing, owner read and write whatever the umask; one of
    this user's left without owner write (its maker stopped before setting its mode) gets it back, in place;
    another refusal is tried again for a moment."""
    until = time.monotonic() + FIRST_WAIT
    while True:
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
                if stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid() and not st.st_mode & 0o200:
                    os.chmod(path, stat.S_IMODE(st.st_mode) | 0o200, follow_symlinks=False)
                    continue
                if time.monotonic() >= until:
                    raise
                time.sleep(0.005)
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
def locked(path):
    """One holder of ``path`` at a time, across processes and threads. The file holds
    nothing and is never a link or a special file."""
    import fcntl                                      # POSIX only: imported where the lock is taken
    fd = _lock_file(os.fspath(path))
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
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
