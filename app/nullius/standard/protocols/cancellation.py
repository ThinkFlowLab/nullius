"""Interrupt protocol waits when their run stops."""
import contextlib
import queue
import threading
import time
from concurrent.futures import CancelledError


class Either:
    """A protocol wait ends on user cancellation or a permanent provider refusal."""

    def __init__(self, *events):
        self.events = events

    def is_set(self):
        return any(e.is_set() for e in self.events)


def reply(messages, timeout, stopped=None, cut=None, ended=None, extra=None):
    """The next message within ``timeout`` seconds; ``queue.Empty`` past them, and as soon as ``cut`` is set: the
    wait then ends as if its time had run out. ``ended``, a check that the program has exited: then None, once what
    it wrote is read - a process it started may hold its stdout open, so the reader never sees the end."""
    began = time.monotonic()
    while True:
        if stopped is not None and stopped.is_set():
            raise CancelledError("the run was stopped")
        deadline = began + timeout + (extra() if extra is not None else 0)
        remaining = deadline - time.monotonic()
        if remaining <= 0 or (cut is not None and cut.is_set()):
            raise queue.Empty
        polled = stopped is not None or cut is not None or ended is not None or extra is not None
        try:
            return messages.get(timeout=min(remaining, 0.1) if polled else remaining)
        except queue.Empty:
            if time.monotonic() >= deadline and extra is None:
                raise
            if ended is not None and ended():
                try:
                    return messages.get(timeout=1)
                except queue.Empty:
                    return None


def write(stream, data, timeout, stopped=None, end=None, lock=None, cut=None):
    """Write ``data`` to ``stream`` (under ``lock``) and flush it within ``timeout`` seconds: a program that no
    longer reads cannot hold its caller past them, nor past its run's stop or ``cut``. Then ``end()`` (the program
    killed, which breaks the write) and ``TimeoutError``, or ``CancelledError``, is raised; an error of the write as is."""
    done = queue.Queue()

    def go():
        try:
            with lock or contextlib.nullcontext():
                stream.write(data)
                stream.flush()
            done.put(None)
        except BaseException as e:
            done.put(e)

    threading.Thread(target=go, daemon=True).start()
    try:
        e = reply(done, timeout, stopped, cut)
    except (queue.Empty, CancelledError) as why:
        try:
            end()
        except OSError:
            pass
        if isinstance(why, CancelledError):
            raise
        raise TimeoutError(f"not read in {int(timeout)} s")
    if e is not None:
        raise e
