"""A program spoken to in JSON lines: one request, one reply.

The benchmark's driver and a Module are both this: a process started from
its definition's command, a request written as one JSON line on its stdin
(``{"op": ..., ...}``), one JSON line back on its stdout. A reply carrying
``error`` is raised as :class:`Failed`; anything that is not one JSON object
line, or no reply within the timeout, is raised too, naming what it got, and
closes the program, which a later request finds ended.
A program that asks is sent with each request when that timeout ends
(``deadline``, in seconds since the epoch).
Its stderr goes to a log file, never into the reply.
"""
from __future__ import annotations

import json
import os
import queue
from concurrent.futures import CancelledError
from nullius.standard.protocols.cancellation import reply as wait_reply, write
import signal
import subprocess
import threading
import time
from typing import List, Optional


class Failed(Exception):
    """The program answered with an error, or did not answer as it should."""


class NoReply(Failed):
    """The program did not answer in its time: a run tries no unit again for it (``retries``)."""


class Proc:
    def __init__(self, cmd: List[str], cwd: str, env: dict, log: str, stopped=None, deadline: bool = False):
        self.cmd, self.cwd, self.env, self.log = cmd, cwd, env, log
        self.stopped, self.deadline = stopped, deadline
        self.p: Optional[subprocess.Popen] = None
        self.lines: "queue.Queue[Optional[str]]" = queue.Queue()
        self.unanswered = False          # a request the stop cut short: its late reply may still come

    def start(self) -> "Proc":
        if self.stopped is not None and self.stopped.is_set():
            raise CancelledError("the run was stopped")
        self.err = open(self.log, "a")
        self.p = subprocess.Popen(self.cmd, cwd=self.cwd, env=self.env, stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=self.err, text=True, errors="surrogateescape", bufsize=1,
                                  start_new_session=True)
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        return self

    def _read(self):
        for line in self.p.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def request(self, op: str, timeout: float = 600, force: bool = False, on_sent=None, **kw) -> dict:
        """``force``: sent and waited for (up to ``timeout``) also once the run is stopped - a unit's clean-up.
        ``on_sent``: called once the request is written, before its reply is waited for."""
        if self.stopped is not None and self.stopped.is_set() and not force:
            raise CancelledError("the run was stopped")
        if self.p is None:
            self.start()
        elif self.p.stdin.closed:                # closed: never started again, a reply it owed may still be queued
            raise Failed(f"{op}: the program had already ended")
        if self.deadline:                # when its reply stops being waited for: it can end its work first, saying why
            kw["deadline"] = time.time() + timeout
        deadline = time.monotonic() + timeout
        try:                             # still unread past its time, or once stopped: the program's group is killed
            write(self.p.stdin, json.dumps(dict(kw, op=op)) + "\n", timeout, None if force else self.stopped,
                  lambda: os.killpg(self.p.pid, signal.SIGKILL))
        except TimeoutError:
            self.close()
            raise NoReply(f"{op}: the request was not read in {int(timeout)} s")
        except CancelledError:
            self.unanswered = True
            raise
        except (BrokenPipeError, OSError):
            raise Failed(f"{op}: the program had already ended ({self._tail()})")
        if on_sent is not None:
            on_sent()
        try:
            line = wait_reply(self.lines, deadline - time.monotonic(), None if force else self.stopped, ended=lambda: self.p.poll() is not None)
        except queue.Empty:
            self.close()
            raise NoReply(f"{op}: no reply in {int(timeout)} s")
        except CancelledError:
            self.unanswered = True
            raise
        if line is None:
            raise Failed(f"{op}: the program ended without replying ({self._tail()})")
        # a line that is no reply (prints go to stderr) closes the program: its reply would answer the next request
        try:
            line.encode()                        # raises on a byte that was not UTF-8, read as a lone surrogate
        except UnicodeEncodeError:
            self.close()
            raise Failed(f"{op}: the reply is not UTF-8: {line[:200].encode(errors='surrogateescape')!r}")
        try:
            reply = json.loads(line)
        except ValueError:
            self.close()
            raise Failed(f"{op}: the reply is not JSON: {line[:200]!r}")
        if not isinstance(reply, dict):
            self.close()
            raise Failed(f"{op}: the reply is not an object")
        if reply.get("error"):
            raise Failed(f"{op}: {reply['error']}")
        return reply

    def _tail(self) -> str:
        try:
            self.err.flush()
            with open(self.log, errors="replace") as f:
                lines = [l.strip() for l in f.read().splitlines() if l.strip()]
            return lines[-1][:240] if lines else "nothing on stderr"
        except OSError:
            return "no log"

    def close(self):
        if self.p and self.p.poll() is None:
            try:
                self.p.stdin.close()
                self.p.wait(timeout=3)
            except Exception:
                try:
                    os.killpg(self.p.pid, signal.SIGKILL)
                except OSError:
                    pass
        if self.p:
            try:
                self.p.stdin.close()             # first: what still holds the program's pipes may end on its end
            except Exception:
                pass
            # the reader ends once nothing holds the program's stdout, and closing that stream waits for the reader:
            # what the program started in a session of its own outlives the group kill and may hold it while it runs
            if self.reader.is_alive():
                self.reader.join(3)
            if self.reader.is_alive():
                _kill_holders(self.p.stdout)
                self.reader.join(3)
            for f in (self.p.stdout, self.err):
                if f is self.p.stdout and self.reader.is_alive():
                    continue                     # still held (no /proc, or not ours to kill): closing it would wait
                try:
                    f.close()
                except Exception:
                    pass
            try:
                self.p.wait(timeout=3)
            except Exception:
                pass


def _kill_holders(stream) -> None:
    """Kill every other process that can write into the pipe ``stream`` reads, pass after pass until one finds
    none: a holder that forked mid-scan handed it on. Linux only: without ``/proc`` none is found."""
    try:
        pipe = f"pipe:[{os.fstat(stream.fileno()).st_ino}]"
    except (OSError, ValueError):
        return
    for _ in range(5):
        try:
            pids = [int(d) for d in os.listdir("/proc") if d.isdigit() and int(d) != os.getpid()]
        except OSError:
            return
        holders = [pid for pid in pids if _holds(pid, pipe)]
        for pid in holders:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        if not holders:
            return


def _holds(pid: int, pipe: str) -> bool:
    """Whether ``pid`` holds the write end of ``pipe``: a fork of this process, until its exec, holds the read end."""
    try:
        fds = os.listdir(f"/proc/{pid}/fd")
    except OSError:                              # ended, or not ours to read
        return False
    for fd in fds:
        try:
            if os.readlink(f"/proc/{pid}/fd/{fd}") != pipe:
                continue
            with open(f"/proc/{pid}/fdinfo/{fd}") as f:
                flags = next(int(line.split()[1], 8) for line in f if line.startswith("flags:"))
            if flags & os.O_ACCMODE != os.O_RDONLY:
                return True
        except (OSError, StopIteration, ValueError):
            pass
    return False


def serve(handlers: dict, out=None) -> None:
    """The other side, for a driver or a Module written in Python: read
    requests from stdin, answer each with ``handlers[op](**request)``.
    An exception becomes ``{"error": ...}`` and the loop goes on.

    ``out``: where the replies go, ``sys.stdout`` when not given - a program
    that sends ``sys.stdout`` elsewhere for good (threads printing while a
    request is answered) passes the protocol's own stream here."""
    import sys
    out = out or sys.stdout
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            req = json.loads(line)
            op = req.pop("op")
            if op not in handlers:
                raise ValueError(f"unknown op {op!r}")
            reply = handlers[op](**req)
        except Exception as e:
            reply = {"error": f"{type(e).__name__}: {e}"}
        out.write(json.dumps(reply) + "\n")
        out.flush()
