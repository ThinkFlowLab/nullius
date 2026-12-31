"""Nullius as an ACP client: start an agent, give it a session, prompt it.

ACP (the Agent Client Protocol) is JSON-RPC 2.0 over the agent's stdin and
stdout. Nullius asks ``initialize``, then ``session/new`` with the unit's
workspace as ``cwd`` and the benchmark's MCP servers, then ``session/prompt``
once per turn. While a turn runs the agent streams ``session/update``
notifications - its message in chunks, its tool calls and their results, its
plan - which are kept, timed, as the turn's events: the trajectory is built
from them.

The agent may ask the client things too. Permission is refused unless the
client was made with ``grant=True``; a run does that, answering each request
once (``allow_once``), because no one is there to answer - the agent works in
a directory of its own, and isolation is the backend's business, not a
dialog's. And ``fs/read_text_file`` and ``fs/write_text_file`` are served,
but only inside the session's ``cwd``, and only to an agent running on this
machine (a run offers them to none in a container). No terminal is offered: an agent runs
commands with its own tools.

The client says it takes **notices** (``session.notices``): an adapter that
knows them sends its warnings - a configuration it questions, a model it has
no metadata for - as a ``notice`` update rather than as text in the agent's
message, where a benchmark would read it as part of the answer. An adapter
that does not know them sends text, and :func:`last_message` keeps
what it can of the answer apart.

A turn that outlives its timeout, or that its caller cuts, is cancelled
(``session/cancel``) and, if the agent does not stop, its process group is
killed; :class:`Timeout` is raised either way, and the events so far are kept
on it.
"""
from __future__ import annotations

import io
import json
import os
import queue
from concurrent.futures import CancelledError
from nullius.standard.protocols.cancellation import reply, write
import signal
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Dict, List, Optional

PROTOCOL_VERSION = 1
# How long an agent has to answer each of the two requests that set it up: together, the limit of
# a unit's agent setup (``run``).
INITIALIZE_SECONDS = 120
SESSION_SECONDS = 180
RESTORE_SECONDS = 600                 # a session/new that restores memory: the agent may restart to do it


class AgentFailed(Exception):
    """The agent ended, or answered a request with an error."""


class Timeout(Exception):
    def __init__(self, msg, events):
        super().__init__(msg)
        self.events = events


@dataclass
class Turn:
    text: str
    stop: str
    events: List[dict] = field(default_factory=list)
    started: float = 0.0
    ended: float = 0.0


# What does not end a message: its own chunks, its thoughts, and the usage
# notes an agent sends while it streams.
_IN_MESSAGE = {"agent_message_chunk", "agent_thought_chunk", "usage_update"}
# Session metadata: a title, the commands on offer, the mode, configuration. Between two
# messages it parts them (Codex sends a notice as text, then its commands,
# then the answer); after the last message it ends nothing (Goose names the
# session once it has answered).
_METADATA = {"session_info_update", "available_commands_update", "current_mode_update", "config_option_update"}


def last_message(events: List[dict]) -> str:
    """A turn's answer: the agent's last message, separated by ACP messageId
    or another event (a tool call, a plan, a notice). Without IDs, session
    metadata parts two messages only when another message follows it."""
    parts: List[str] = []
    parted = False
    message_id = None
    for e in events:
        u = e.get("update") or {}
        kind = u.get("sessionUpdate")
        kind = kind if isinstance(kind, str) else None   # a list or an object would not hash below
        if kind == "agent_message_chunk":
            chunk_id = u.get("messageId")
            new_message = chunk_id != message_id if chunk_id and message_id else parted
            if new_message:
                parts, message_id = [], None
            message_id = chunk_id or message_id
            parted = False
            content = u.get("content")
            text = content.get("text") if isinstance(content, dict) else None
            parts.append(text if isinstance(text, str) else "")
        elif kind in _METADATA:
            parted = True
        elif kind not in _IN_MESSAGE:
            parts, parted = [], False
            message_id = None
    return "".join(parts)


def _inside(path: str, root: str) -> bool:
    path, root = os.path.realpath(path), os.path.realpath(root)
    return path == root or path.startswith(root + os.sep)


REAP_VAR = "NULLIUS_REAP"


def reap(tag: str) -> int:
    """Kill every process whose environment carries ``REAP_VAR=tag``. An agent
    may start servers in a session of their own (JiuwenSwarm does), which the
    group kill misses and init then adopts; the environment they inherited
    still names the unit. Linux only: without ``/proc`` nothing is found.
    Returns how many were killed."""
    needle = f"{REAP_VAR}={tag}".encode()
    killed = 0
    for _ in range(5):                       # one that forked mid-scan is caught by the next pass
        found = 0
        try:
            pids = [int(d) for d in os.listdir("/proc") if d.isdigit()]
        except OSError:
            return killed
        for pid in pids:
            if pid == os.getpid():
                continue
            try:
                with open(f"/proc/{pid}/environ", "rb") as f:
                    if needle not in f.read().split(b"\0"):
                        continue
                os.kill(pid, signal.SIGKILL)
                found += 1
            except OSError:
                pass
        killed += found
        if not found:
            break
    return killed


class Client:
    def __init__(self, cmd: List[str], env: dict, log: str, cwd: Optional[str] = None, grant: bool = False,
                 fs: bool = True, stopped=None):
        """``grant``: answer the agent's permission requests with yes (once
        each). ``fs``: offer the
        agent this machine's files inside the session's ``cwd``; off when that
        ``cwd`` is a container's own (an own image), which this machine does
        not see, so the agent reads and writes there with its own tools."""
        self.cmd, self.env, self.log, self.cwd, self.grant, self.fs = cmd, env, log, cwd, grant, fs
        self.n = 0
        self.waiting: Dict[int, "queue.Queue"] = {}
        self.events: List[dict] = []
        self.roots: Dict[str, str] = {}          # session id -> its cwd, for fs requests
        self.lock = threading.Lock()
        self.stopped = stopped
        self.p: Optional[subprocess.Popen] = None
        self.ended = threading.Event()
        self.info: dict = {}

    def start(self) -> "Client":
        if self.stopped is not None and self.stopped.is_set():
            raise CancelledError("the run was stopped")
        self.err = open(self.log, "a")
        self.tag = uuid.uuid4().hex
        env = dict(os.environ if self.env is None else self.env, **{REAP_VAR: self.tag})
        self.p = subprocess.Popen(self.cmd, cwd=self.cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=self.err, bufsize=0, start_new_session=True)
        threading.Thread(target=self._read, daemon=True).start()
        self.info = self.request("initialize", {"protocolVersion": PROTOCOL_VERSION,
                                                "clientCapabilities": {"fs": {"readTextFile": self.fs, "writeTextFile": self.fs},
                                                                       "terminal": False, "session": {"notices": {}}},
                                                "clientInfo": {"name": "nullius", "version": "1"}}, timeout=INITIALIZE_SECONDS)
        return self

    def _send(self, msg: dict, timeout: float = 600, cut=None):
        """Still unread past ``timeout``, once stopped or ``cut``: the agent's group is killed (``cancellation.write``)."""
        write(self.p.stdin, (json.dumps(msg) + "\n").encode(), timeout, self.stopped,
              lambda: os.killpg(self.p.pid, signal.SIGKILL), self.lock, cut)

    def _read(self):
        # buffered here only: a raw pipe reads a line a byte per call, and close() must not wait on a blocked read
        for raw in io.BufferedReader(self.p.stdout):
            try:
                m = json.loads(raw)
            except ValueError:
                continue                          # an agent's stray print is not protocol
            if not isinstance(m, dict):
                continue                          # nor one that is JSON but not an object
            if "method" in m and "id" in m:
                threading.Thread(target=self._answer, args=(m,), daemon=True).start()
            elif "method" in m:
                if m["method"] == "session/update":
                    params = m.get("params")
                    update = params.get("update") if isinstance(params, dict) else None
                    self.events.append({"t": time.time(), "update": update if isinstance(update, dict) else {}})
            else:
                i = m.get("id")                   # a list or an object does not hash; a request may drop its own meanwhile
                q = None if isinstance(i, (list, dict)) else self.waiting.get(i)
                if q is not None:
                    q.put(m)
        self.ended.set()
        for q in list(self.waiting.values()):
            q.put(None)

    def tail(self) -> str:
        try:
            self.err.flush()
            with open(self.log, errors="replace") as f:
                lines = [l.strip() for l in f.read().splitlines() if l.strip()]
            return " | ".join(lines[-3:])[-400:] if lines else "nothing on stderr"
        except OSError:
            return "no log"

    def request(self, method: str, params: dict, timeout: float = 600, cut=None):
        if self.stopped is not None and self.stopped.is_set():
            raise CancelledError("the run was stopped")
        self.n += 1
        i, q = self.n, queue.Queue()
        self.waiting[i] = q
        deadline = time.monotonic() + timeout
        try:
            self._send({"jsonrpc": "2.0", "id": i, "method": method, "params": params}, timeout, cut)
        except TimeoutError:
            raise TimeoutError(method)
        except (BrokenPipeError, OSError):
            raise AgentFailed(f"{method}: the agent had already ended ({self.tail()})")
        try:
            m = reply(q, deadline - time.monotonic(), self.stopped, cut, ended=lambda: self.p.poll() is not None)
        except queue.Empty:
            raise TimeoutError(method)
        finally:
            self.waiting.pop(i, None)
        if m is None:
            raise AgentFailed(f"{method}: the agent ended ({self.tail()})")
        if "error" in m:
            e = m["error"] if isinstance(m["error"], dict) else {"message": m["error"]}   # a string still says why
            raise AgentFailed(f"{method}: {e.get('message')} {json.dumps(e.get('data'))[:300] if e.get('data') else ''}".strip())
        result = m.get("result")
        return result if isinstance(result, dict) else {}                               # a list or a string is no result

    def _answer(self, m: dict):
        method, params = m["method"], m.get("params") or {}
        try:
            result = self._serve(method, params)
            reply = {"jsonrpc": "2.0", "id": m["id"], "result": result}
        except Exception as e:
            reply = {"jsonrpc": "2.0", "id": m["id"], "error": {"code": -32603 if not isinstance(e, KeyError) else -32601,
                                                              "message": str(e)[:300]}}
        try:
            self._send(reply)
        except (OSError, CancelledError):        # stopped: the agent's group was killed
            pass

    def _serve(self, method: str, params: dict):
        if method == "session/request_permission":
            opts = params.get("options") or []
            pick = None
            if self.grant:
                pick = next((o for o in opts if o.get("kind") == "allow_once"), None) or \
                    next((o for o in opts if str(o.get("kind", "")).startswith("allow")), None)
            self.events.append({"t": time.time(), "update": {"sessionUpdate": "permission", "granted": bool(pick),
                                                             "toolCall": params.get("toolCall")}})
            if not pick:
                return {"outcome": {"outcome": "cancelled"}}
            return {"outcome": {"outcome": "selected", "optionId": pick["optionId"]}}
        root = self.roots.get(params.get("sessionId"))
        if method in ("fs/read_text_file", "fs/write_text_file"):
            path = params.get("path") or ""
            if not self.fs:
                raise PermissionError("no files are served: the workspace is the container's own")
            if not root or not os.path.isabs(path) or not _inside(path, root):
                raise PermissionError(f"{path} is outside the session's workspace")
            if method == "fs/read_text_file":
                with open(path, errors="replace") as f:
                    lines = f.read().splitlines(keepends=True)
                start = max(0, (params.get("line") or 1) - 1)
                end = start + params["limit"] if params.get("limit") else None
                return {"content": "".join(lines[start:end])}
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write(params.get("content") or "")
            return None
        raise KeyError(f"{method} is not served")

    def keeps_memory(self) -> bool:
        """Whether the agent said, in ``initialize``, that it can open a session that keeps what an earlier one
        was told (``agentCapabilities._meta.nullius.keepMemory``): the restart ``agent.history/v1`` needs."""
        meta = (self.info.get("agentCapabilities") or {}).get("_meta") or {}
        return (meta.get("nullius") or {}).get("keepMemory") is True

    def restores_memory(self) -> bool:
        """Whether the agent said, in ``initialize``, that a session that keeps an earlier one's memory can begin
        from that memory as it stood when the first such session was opened, whatever the sessions opened since were
        told (``agentCapabilities._meta.nullius.restoreMemory``): each question of a history asked on its own."""
        meta = (self.info.get("agentCapabilities") or {}).get("_meta") or {}
        return (meta.get("nullius") or {}).get("restoreMemory") is True

    def new_session(self, cwd: str, mcp: Optional[List[dict]] = None, keep_memory_after: Optional[str] = None,
                    restore: bool = False) -> str:
        """A new session. ``keep_memory_after`` is a session whose memory the new one keeps (a new conversation,
        the same agent that remembers): sent as ``_meta.nullius.keepMemory`` with that session's id in ``after``.
        ``restore`` (with ``keep_memory_after``) adds ``restore: true``: the memory as it stood when the first
        session that kept ``after``'s was opened, nothing the sessions since were told."""
        servers = [{"name": s["name"], "command": s["command"], "args": s.get("args") or [],
                    "env": [{"name": k, "value": v} for k, v in (s.get("env") or {}).items()]} for s in mcp or []]
        params = {"cwd": os.path.abspath(cwd), "mcpServers": servers}
        if keep_memory_after is not None:
            params["_meta"] = {"nullius": {"keepMemory": True, "after": keep_memory_after,
                                           **({"restore": True} if restore else {})}}
        seconds = RESTORE_SECONDS if restore and keep_memory_after is not None else SESSION_SECONDS
        try:
            res = self.request("session/new", params, timeout=seconds)
        except AgentFailed as e:
            if "auth" not in str(e).lower() or not self.authenticate():
                raise
            res = self.request("session/new", params, timeout=seconds)
        sid = res.get("sessionId")
        if not sid or isinstance(sid, (list, dict)):                                     # a list or an object does not hash
            raise AgentFailed(f"session/new: no session id in its reply: {json.dumps(res)[:200]}")
        self.roots[sid] = os.path.abspath(cwd)
        return sid

    def authenticate(self) -> bool:
        """ACP's ``authenticate`` with the first method of type ``env_var``
        whose variables the agent's environment holds - the relay's address
        and placeholder key, never a real one. False when none is."""
        for m in self.info.get("authMethods") or []:
            names = [v.get("name") for v in m.get("vars") or []]
            if m.get("type") == "env_var" and names and all(self.env.get(n) for n in names):
                self.request("authenticate", {"methodId": m["id"]}, timeout=60)
                return True
        return False

    def prompt(self, sid: str, text: str, timeout: float = 600, cut=None, meta: Optional[dict] = None) -> Turn:
        """One turn. ``cut``, an event: once it is set the turn is ended as one past its ``timeout`` is. ``meta``
        goes to the agent as the prompt's ``_meta.nullius``: the same message as structured fields."""
        start = len(self.events)
        t0 = time.time()
        self.events.append({"t": t0, "update": {"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": text}}})
        try:
            res = self.request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": text}],
                                                  **({"_meta": {"nullius": meta}} if meta else {})}, timeout=timeout, cut=cut)
        except TimeoutError:
            try:
                self._send({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": sid}}, 3)
            except OSError:
                pass
            time.sleep(3)
            self.close()
            raise Timeout(f"the turn did not end in {int(timeout)} s", self.events[start:])
        evs = self.events[start:]
        return Turn(text=last_message(evs), stop=res.get("stopReason") or "", events=evs, started=t0, ended=time.time())

    def close(self):
        if self.p and self.p.poll() is None:
            try:
                self.p.stdin.close()
            except OSError:
                pass
            try:
                self.p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass
        if self.p:
            try:                                 # the agent, and whatever it left running in its group
                os.killpg(self.p.pid, signal.SIGKILL)
            except OSError:
                pass
            reap(self.tag)                       # and whatever it started in a session of its own
            try:
                self.p.wait(timeout=3)
                self.p.stdout.close()
            except Exception:
                pass
        try:
            self.err.close()
        except Exception:
            pass
