"""The browser port, ``agent.browser/v1``: one headless browser for one unit, served to the agent's session as the MCP
server ``browser`` on a Unix socket, which the session reaches through ``computer_pipe.py``.

The browser is the pinned Playwright MCP (``playwright``), a child over stdio. The layer is the only server the agent
sees, and it denies by default: ``tools/list`` shows the tools of ``ALLOWED`` alone (open an address, look at the page,
click, type, press a key, go back, choose an option, answer a dialog, wait, list, select and close tabs), with the
child's own names and schemas, and a call to any other name is refused without reaching the child; so is a
``browser_navigate`` to anything but an http or https address, such as a ``javascript:`` one, which would run script in
the page, and a ``browser_tabs`` call that opens a tab or names an address or another context: its shown description
and schema name no ``new`` action, and the schema no ``url`` or ``isolatedContext``, and a child whose ``browser_tabs``
cannot be shown so fails the handshake. One call reaches the child at a time, under the layer's own request ids. Each
tool call is one line of the call log: ``{tool, start, end, isError}``.

The caller names a step budget, a whole number of steps, or none. ``ALLOWED`` says whether each tool acts or reads, or
for ``browser_tabs`` each action (``ByAction``); an acting call the layer accepts is one step, whether the child then
answers, succeeds or fails, and a call the layer refuses takes none. With a budget, ``initialize``'s ``instructions``
say it, every acting answer gets one more content item, ``{"steps_left": n}``, after the child's own, and once the
steps are used up every acting call, whatever its arguments, is refused before the child and counted in
``Browser.past``, while a reading call is still answered. Given a path, the layer rewrites the progress file there
whole at each change: ``{steps, steps_limit, ended}``, ``ended`` being ``steps`` once the call that took the last step
has been answered. Without a budget no answer changes.

The caller names the credential the browser gives one origin when that origin asks for it (a kit's identity of its
unit's browser, or none); it reaches the child in a configuration file of the unit's folder, never on its command line,
and the browser gives it to no other origin. ``Folder`` is the unit's folder, removed by its reaper once the caller's
process is gone, however it went.

The caller names what the unit's browser may reach (``Network``): local destinations, an address and port each, such
as a site it serves on the loopback, and whether public addresses are open, as ``backends/egress.py`` defines them;
naming neither reaches nothing. Every request of the browser goes through that proxy (``Proxy``), on 127.0.0.1 and
narrowed to the network, which writes one JSON line per connection to a file the caller names. The browser and each of
its contexts are given the proxy with no bypass, the loopback included, no name lookup of their own, no UDP of WebRTC's
outside the proxy and no QUIC (``playwright``); a proxy that is gone leaves the browser no network, never a direct
one. The proxy ends with the browser, and on its own once its owner's process is gone, however it went.

Bounds: a line either way is at most ``computer_port.LINE_BYTES`` (an answer over it fails its call); a call the child
does not answer in ``call_seconds`` fails; once the child has exited, every call fails saying so; once the proxy has
ended while the browser is up, the child's process group is killed at once and every call fails saying so; ``close``
gives the child ``CLOSE_SECONDS`` to end its browser before its process group is killed.

Standard library only.
"""
from __future__ import annotations

import ipaddress
import itertools
import json
import os
import queue
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass
from typing import IO, Optional

from nullius.standard.protocols import computer_port as port
from nullius.standard.requirements.network_requirements import machine_addresses

NAME = "browser"
ACTS, READS = "acts", "reads"


@dataclass(frozen=True)
class ByAction:
    """A tool whose ``action`` argument says whether a call acts or reads (``kinds``), offered for the actions of
    ``offered`` alone and never with an argument of ``without``; ``tools/list`` shows it trimmed so, described as
    ``description``."""
    kinds: Mapping[str, str]
    offered: tuple[str, ...]
    without: tuple[str, ...]
    description: str


ALLOWED: dict[str, str | ByAction] = {
    "browser_navigate": ACTS, "browser_snapshot": READS, "browser_click": ACTS, "browser_type": ACTS,
    "browser_press_key": ACTS, "browser_navigate_back": ACTS, "browser_select_option": ACTS,
    "browser_handle_dialog": ACTS, "browser_wait_for": READS,
    "browser_tabs": ByAction({"list": READS, "select": ACTS, "close": ACTS, "new": ACTS}, ("list", "select", "close"),
                             ("url", "isolatedContext"), "List, close, or select a browser tab.")}
if any(k not in (ACTS, READS) if isinstance(k, str)
       else not set(k.kinds.values()) <= {ACTS, READS} or not set(k.offered) <= set(k.kinds) for k in ALLOWED.values()):
    raise ImportError("every allowed browser tool, and every action it is offered for, either acts or reads")
WEB = ("http://", "https://")
LINE_BYTES = port.LINE_BYTES
CALL_SECONDS = 90                                    # above Playwright's own 60 s navigation and 30 s wait caps
CLOSE_SECONDS = 10
GONE = object()                                      # the child's output ended
OVER = object()                                      # a line of the child's over LINE_BYTES
REAP = """import os, shutil, sys, time
sys.stdin.buffer.read()
end = time.monotonic() + float(sys.argv[2])
while os.path.lexists(sys.argv[1]) and time.monotonic() < end:
    shutil.rmtree(sys.argv[1], ignore_errors=True)
    time.sleep(0.2)
"""                                                  # a browser still ending may write into the folder as it goes
EGRESS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "backends", "egress.py")
PROXY = """import importlib.util, os, sys, threading
spec = importlib.util.spec_from_file_location("egress", sys.argv[1])
egress = importlib.util.module_from_spec(spec)
spec.loader.exec_module(egress)
def serve():
    try:
        egress.main(sys.argv[2:])
    finally:
        os._exit(1)
threading.Thread(target=serve, daemon=True).start()
sys.stdin.buffer.read()
os._exit(0)
"""                                                  # egress.py serving until its owner closes its input or is gone
PROXY_SECONDS = 10                                   # for the proxy to say the port it listens on
# Chromium's own ways around a proxy, closed: its implicit bypass of the loopback, its own name lookups (the proxy's
# address is no name), WebRTC's UDP, and QUIC; and its own autofill query, which a public unit would let out
AROUND = ("--proxy-bypass-list=<-loopback>", "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1",
          "--webrtc-ip-handling-policy=disable_non_proxied_udp", "--disable-quic",
          "--autofill-server-url=http://127.0.0.1:9/")
PROXY_GONE = "the browser's proxy is gone"


class ChildGone(Exception):
    """The child has exited."""


class ChildError(Exception):
    """The child did not answer a request as it should."""


class ProxyError(Exception):
    """The unit's proxy did not start."""


@dataclass(frozen=True)
class Credential:
    """HTTP Basic credentials the browser gives ``origin`` alone, such as ``http://127.0.0.1:4321``, when it asks."""
    origin: str
    username: str
    password: str


@dataclass(frozen=True)
class Network:
    """What a unit's browser may reach: ``local``, ``address:port`` each, as named, and any public address when
    ``public``."""
    local: tuple[str, ...]
    public: bool


class Proxy:
    """``egress.py`` on 127.0.0.1 narrowed to ``network``, writing its record to ``record``; it ends on ``close`` or
    once this process is gone. Public, it refuses this machine's own global networks too."""

    def __init__(self, network: Network, record: str) -> None:
        argv = [sys.executable, "-I", "-c", PROXY, EGRESS, "--listen", "127.0.0.1:0",
                "--local", ",".join(network.local)]
        if network.public:
            own = [a for a in machine_addresses() if ipaddress.ip_network(a).is_global]
            argv += ["--refuse", ",".join(own)] if own else []
        else:
            argv += ["--allow", ""]
        fd = os.open(record, os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o644)
        try:
            os.fchmod(fd, 0o644)
            self.p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=fd, start_new_session=True)
            try:
                self.port = self._listening(fd)
            except BaseException:
                self.close()
                raise
        finally:
            os.close(fd)
        self.address = f"http://127.0.0.1:{self.port}"

    def _listening(self, fd: int) -> int:
        """The port the proxy says it listens on, the first line of its record, read through ``fd``."""
        deadline = time.monotonic() + PROXY_SECONDS
        while time.monotonic() < deadline:
            head = os.pread(fd, 4096, 0)
            if b"\n" in head:
                line = head[:head.index(b"\n") + 1]
                said = json.loads(line)
                if said.get("event") == "listening" and isinstance(said.get("port"), int):
                    return said["port"]
                raise ProxyError(f"the browser's proxy did not start: it said {line[:200]!r}")
            if self.p.poll() is not None:                # what it said is on this process's stderr
                raise ProxyError(f"the browser's proxy did not start (code {self.p.returncode})")
            time.sleep(0.02)
        raise ProxyError(f"the browser's proxy did not start within {PROXY_SECONDS} s")

    def close(self) -> None:
        """Input closed, the proxy waited for, killed past CLOSE_SECONDS."""
        if not self.p.stdin.closed:
            self.p.stdin.close()
        try:
            self.p.wait(CLOSE_SECONDS)
        except subprocess.TimeoutExpired:
            self.p.kill()
            self.p.wait(CLOSE_SECONDS)


class Folder:
    """A folder of this user's alone, removed by ``close`` or, once this process is gone, by its reaper."""

    def __init__(self, prefix: str) -> None:
        self.path = tempfile.mkdtemp(prefix=prefix)
        try:
            self.reaper = subprocess.Popen([sys.executable, "-I", "-c", REAP, self.path, str(CLOSE_SECONDS)],
                                           stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                           stderr=subprocess.DEVNULL, start_new_session=True)
        except BaseException:
            shutil.rmtree(self.path)
            raise

    def close(self) -> None:
        """The folder removed, then the reaper let go; a failed removal ends the reaper and is raised at once."""
        try:
            shutil.rmtree(self.path)
        except FileNotFoundError:
            pass
        except BaseException:
            self.reaper.kill()
            self.reaper.stdin.close()
            self.reaper.wait()
            raise
        self.reaper.stdin.close()
        try:
            self.reaper.wait(CLOSE_SECONDS)
        except subprocess.TimeoutExpired:
            pass                                     # still removing what an exiting browser wrote: it ends on its own


def playwright(install: str, folder: str, credential: Optional[Credential],
               proxy: str) -> tuple[list[str], dict[str, str], str]:
    """The pinned Playwright MCP under ``install`` with ``credential``, its every request through ``proxy`` (a
    ``Proxy``'s address): its command, environment and working folder."""
    if urllib.parse.urlsplit(proxy).hostname != "127.0.0.1":
        raise ValueError(f"the browser's proxy is a Proxy on 127.0.0.1, not {proxy!r}")
    home, tmp, out = (os.path.join(folder, n) for n in ("home", "tmp", "out"))
    for d in (home, tmp, out):
        os.makedirs(d, mode=0o700, exist_ok=True)
    config = os.path.join(folder, "config.json")
    with open(os.open(config, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
        context: dict[str, object] = {"proxy": {"server": proxy}}
        if credential is not None:
            context["httpCredentials"] = {"username": credential.username, "password": credential.password,
                                          "origin": credential.origin}
        json.dump({"browser": {"launchOptions": {"proxy": {"server": proxy}, "args": list(AROUND)},
                               "contextOptions": context}}, f)
    argv = ["node", os.path.join(install, "node_modules", "@playwright", "mcp", "cli.js"),
            "--headless", "--isolated", "--browser", "chromium", "--output-dir", out, "--config", config]
    env = {"PATH": os.environ.get("PATH", os.defpath), "HOME": home, "TMPDIR": tmp,
           "PLAYWRIGHT_BROWSERS_PATH": os.path.join(install, "browsers")}
    return argv, env, out


def failed(text: str) -> dict:
    """A failed result of the layer's own."""
    return {"result": {"content": [{"type": "text", "text": text}], "isError": True}}


def kind_of(k: str | ByAction, arguments: object) -> Optional[str]:
    """Whether a call with ``arguments`` of a tool of kind ``k`` acts or reads; None for an action it does not know."""
    if isinstance(k, str):
        return k
    action = arguments.get("action") if isinstance(arguments, dict) else None
    return k.kinds.get(action) if isinstance(action, str) else None


def refusal(name: str, k: str | ByAction, arguments: object) -> Optional[str]:
    """Why a call of ``name`` with ``arguments`` is not offered, or None when it is."""
    if isinstance(k, str) or (isinstance(arguments, dict) and arguments.get("action") in k.offered
                              and not any(a in arguments for a in k.without)):
        return None
    return (f"{name} takes the action {', '.join(k.offered[:-1])} or {k.offered[-1]} and neither "
            f"{' nor '.join(k.without)}: {', '.join(a for a in k.kinds if a not in k.offered)} is not offered")


def trimmed(tool: dict, k: ByAction) -> dict:
    """``tool`` as ``tools/list`` shows it: described as ``k.description``, its ``action`` enum the offered actions
    alone, in its order, without the properties of ``k.without``; ChildError when its schema is not shaped so."""
    schema = tool.get("inputSchema")
    props = schema.get("properties") if isinstance(schema, dict) else None
    action = props.get("action") if isinstance(props, dict) else None
    enum = action.get("enum") if isinstance(action, dict) else None
    required = schema.get("required", []) if isinstance(schema, dict) else None
    if not isinstance(enum, list) or not set(k.offered) <= set(enum) or not isinstance(required, list) \
            or any(a in required for a in k.without):
        raise ChildError(f"the browser's server's {tool.get('name')} has no action enum of {', '.join(k.offered)} "
                         f"with {', '.join(k.without)} optional: {json.dumps(schema)[:300]}")
    assert isinstance(schema, dict) and isinstance(props, dict) and isinstance(action, dict)
    shown = {n: {**action, "enum": [a for a in enum if a in k.offered]} if n == "action" else p
             for n, p in props.items() if n not in k.without}
    return {**tool, "description": k.description, "inputSchema": {**schema, "properties": shown}}


def web_address(url: object) -> Optional[str]:
    """``url`` cleaned as a browser's URL parser cleans it, when it is an http or https address; else None."""
    if not isinstance(url, str):
        return None
    cleaned = url.translate({9: None, 10: None, 13: None}).strip("".join(map(chr, range(0x21))))
    return cleaned if cleaned.lower().startswith(WEB) else None


class Child:
    """An MCP server over stdio, in a process group of its own; one request at a time."""

    def __init__(self, argv: list[str], env: dict[str, str], cwd: str) -> None:
        self.p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env, cwd=cwd,
                                  start_new_session=True)
        self.answers: queue.Queue[object] = queue.Queue()
        self.ids = itertools.count(1)
        self.write_lock, self.gone = threading.Lock(), threading.Event()
        self.reader = threading.Thread(target=self._read, name="browser-child", daemon=True)
        self.reader.start()

    def _read(self) -> None:
        out: IO[bytes] = self.p.stdout
        while True:
            line = out.readline(LINE_BYTES + 1)
            if not line:
                break
            if len(line) > LINE_BYTES or not line.endswith(b"\n"):
                while line and not line.endswith(b"\n"):     # the rest of the line, dropped
                    line = out.readline(LINE_BYTES)
                self.answers.put(OVER)
                continue
            try:
                m = json.loads(line)
            except ValueError:
                m = None
            if not isinstance(m, dict):
                sys.stderr.write(f"browser: a line of the browser's server is not a JSON object: {line[:200]!r}\n")
                continue
            if "method" in m and "id" in m:              # the child asks: a ping is answered, nothing else is offered
                try:
                    self._send({"jsonrpc": "2.0", "id": m["id"], "result": {}} if m["method"] == "ping" else
                               {"jsonrpc": "2.0", "id": m["id"], "error": {"code": -32601, "message": "not offered"}})
                except ChildGone:
                    break
            elif "id" in m:
                self.answers.put(m)
        self.gone.set()
        self.answers.put(GONE)

    def _send(self, message: dict) -> None:
        data = port.frame(message)
        if len(data) > LINE_BYTES:
            raise ChildError(f"a message to the browser is over {LINE_BYTES} bytes")
        with self.write_lock:
            try:
                self.p.stdin.write(data)
                self.p.stdin.flush()
            except (BrokenPipeError, ValueError):
                raise ChildGone(self.exited())

    def exited(self) -> str:
        code = self.p.poll()
        return "the browser's server has exited" + ("" if code is None else f" (code {code})")

    def notify(self, method: str, params: dict) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def request(self, method: str, params: dict, seconds: float) -> dict:
        """The child's answer to one request: its ``result`` or ``error`` message."""
        while True:                                      # what a call already failed left behind
            try:
                stale = self.answers.get_nowait()
            except queue.Empty:
                break
            if stale is GONE:
                self.answers.put(GONE)
                break
        if self.gone.is_set():
            raise ChildGone(self.exited())
        rid = next(self.ids)
        self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        deadline = time.monotonic() + seconds
        while True:
            try:
                got = self.answers.get(timeout=max(0.0, deadline - time.monotonic()))
            except queue.Empty:
                raise TimeoutError(f"the browser did not answer within {seconds:g} s")
            if got is GONE:
                self.answers.put(GONE)
                try:
                    self.p.wait(1)                       # for its exit code, when it is exiting
                except subprocess.TimeoutExpired:
                    pass
                raise ChildGone(self.exited())
            if got is OVER:
                raise ChildError(f"the browser's answer is over {LINE_BYTES} bytes")
            if isinstance(got, dict) and got.get("id") == rid:
                return got                               # any other id is a late answer to a call already failed

    def close(self) -> None:
        """Input closed, group killed past CLOSE_SECONDS; Chromium, in a session of its own, ends with its pipe to it."""
        try:
            self.p.stdin.close()
        except BrokenPipeError:
            pass
        try:
            self.p.wait(CLOSE_SECONDS)
        except subprocess.TimeoutExpired:
            os.killpg(self.p.pid, signal.SIGKILL)
            self.p.wait(CLOSE_SECONDS)
        self.reader.join(CLOSE_SECONDS)                  # its output ends with it
        if not self.reader.is_alive():                   # else another process holds the pipe: the reader ends at EOF
            self.p.stdout.close()


class Server(port.Server):
    """The MCP server ``browser`` at ``path`` over a ``Browser``: the computer port's connections, its own methods."""

    def handle(self, m: object, wire: port.Wire) -> Optional[dict]:
        if isinstance(m, dict) and m.get("jsonrpc") == "2.0" and isinstance(m.get("params", {}), dict) \
                and "id" in m and port._good_id(m["id"]):
            params = m.get("params", {})
            match m.get("method"):
                case "initialize":
                    result = {"protocolVersion": params.get("protocolVersion") or port.PROTOCOL,
                              "capabilities": {"tools": {}}, "serverInfo": {"name": NAME, "version": "1"}}
                    if self.bridge.steps is not None:
                        result["instructions"] = self.bridge.instructions()
                    return {"jsonrpc": "2.0", "id": m["id"], "result": result}
                case "tools/list":
                    return {"jsonrpc": "2.0", "id": m["id"], "result": {"tools": self.bridge.tools}}
        return super().handle(m, wire)

    def call(self, rid: object, params: dict, wire: port.Wire) -> None:
        name, start = params.get("name"), time.time()
        wire.opened()
        if not isinstance(name, str) or name not in self.bridge.allowed:
            reply = {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": f"no tool {str(name)[:100]!r}"}}
            failed = True
        else:
            answer = self.bridge.call(name, params.get("arguments", {}))
            reply = {"jsonrpc": "2.0", "id": rid, **answer}
            failed = "error" in answer or answer["result"].get("isError") is True
        data, over = port.bounded(reply)
        self.record({"tool": name[:100] if isinstance(name, str) else None, "start": start, "end": time.time(),
                     "isError": failed or over})
        wire.send(data)
        wire.answered()


class Browser:
    """One unit's browser: the child started, its handshake done and its allowed tools read, the server up; ``steps``
    its budget or None, ``progress`` the path of its progress file or None; ``proxy`` the one ``playwright`` was given,
    ended with it, and watched: once it ends while the browser is up, the child's group is killed at once and every
    later call fails saying so."""

    def __init__(self, argv: list[str], env: dict[str, str], cwd: str, path: str, log: str, call_seconds: float,
                 steps: Optional[int], progress: Optional[str], proxy: Proxy) -> None:
        self.proxy = proxy
        try:
            self._start(argv, env, cwd, path, log, call_seconds, steps, progress)
        except BaseException:
            proxy.close()
            raise
        self.closing, self.proxy_gone = threading.Event(), threading.Event()
        self.watcher = threading.Thread(target=self._watch, name="browser-proxy", daemon=True)
        self.watcher.start()

    def _watch(self) -> None:
        """The child's group killed at once when the proxy ends before ``close``."""
        self.proxy.p.wait()
        if self.closing.is_set():
            return
        self.proxy_gone.set()
        try:
            os.killpg(self.child.p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass                                         # the child's group has already ended

    def _start(self, argv: list[str], env: dict[str, str], cwd: str, path: str, log: str, call_seconds: float,
               steps: Optional[int], progress: Optional[str]) -> None:
        if steps is not None and (isinstance(steps, bool) or not isinstance(steps, int) or steps < 1):
            raise ValueError(f"a step budget is a whole number of steps from 1, not {steps!r}")
        if progress is not None and steps is None:
            raise ValueError("a progress file needs a step budget")
        self.allowed: Mapping[str, str | ByAction] = ALLOWED
        self.call_seconds, self.lock = call_seconds, threading.Lock()
        self.steps, self.progress = steps, progress
        self.counted = threading.Lock()              # the counts and the progress file; never held across a call
        self.used = 0                                # acting calls the layer accepted, each given a step
        self.answered = 0                            # of those, the ones the child has answered
        self.past = 0                                # acting calls refused once the steps were used up
        self.written: Optional[dict] = None
        self._progress()
        self.child = Child(argv, env, cwd)
        try:
            self.tools = self._handshake()
            self.server = Server(self, path, log)
        except BaseException:
            self.child.close()
            raise

    def _handshake(self) -> list[dict]:
        init = self.child.request("initialize", {"protocolVersion": port.PROTOCOL, "capabilities": {},
                                                 "clientInfo": {"name": "nullius-browser", "version": "1"}},
                                  self.call_seconds)
        if "result" not in init:
            raise ChildError(f"the browser refused initialize: {json.dumps(init.get('error'))[:300]}")
        self.child.notify("notifications/initialized", {})
        tools, cursor = [], None
        while True:
            got = self.child.request("tools/list", {"cursor": cursor} if cursor else {}, self.call_seconds)
            if "result" not in got:
                raise ChildError(f"the browser refused tools/list: {json.dumps(got.get('error'))[:300]}")
            tools += got["result"].get("tools") or []
            cursor = got["result"].get("nextCursor")
            if not cursor:
                break
        shown = [t for t in tools if t.get("name") in self.allowed]
        names = [t["name"] for t in shown]
        twice = sorted({n for n in names if names.count(n) > 1})
        if twice:
            raise ChildError(f"the browser's server lists {', '.join(twice)} more than once")
        missing = sorted(set(self.allowed) - {t["name"] for t in shown})
        if missing:
            raise ChildError(f"the browser's server has no {', '.join(missing)}")
        return [t if isinstance(k := self.allowed[t["name"]], str) else trimmed(t, k) for t in shown]

    def _tools(self, kind: str) -> str:
        """The allowed tools, and a tool's offered actions, of ``kind``, for the layer's messages."""
        named = []
        for name, k in self.allowed.items():
            actions = [] if isinstance(k, str) else [a for a in k.offered if k.kinds[a] == kind]
            if k == kind or actions:
                named.append(name + (f" to {' or '.join(actions)}" if actions else ""))
        return ", ".join(named)

    def instructions(self) -> str:
        acting, reading = self._tools(ACTS), self._tools(READS)
        return (f"There are {self.steps} steps in all. Each call of {acting} is one step, whether it succeeds or "
                f"fails, and its answer ends with steps_left. {reading} take no step. Once the steps are used up, "
                f"every call that takes a step is refused, and {reading} are still answered.")

    def call(self, name: str, arguments: object) -> dict:
        """The child's ``result`` or ``error`` for one allowed call, or a failed result of the layer's own."""
        k = self.allowed[name]
        acting = self.steps is not None and kind_of(k, arguments) == ACTS
        refused = refusal(name, k, arguments)
        if refused is not None:
            if acting and self._count_past():
                return self._used_up()
            return failed(refused)
        if name == "browser_navigate":
            url = web_address(arguments.get("url") if isinstance(arguments, dict) else None)
            if url is None:
                if acting and self._count_past():
                    return self._used_up()
                return failed("only http and https addresses are opened")
            assert isinstance(arguments, dict)
            arguments = {**arguments, "url": url}
        left = self._book() if acting else None
        if left == -1:
            return self._used_up()
        with self.lock:
            try:
                if self.proxy_gone.is_set():
                    raise ChildGone(PROXY_GONE)
                got = self.child.request("tools/call", {"name": name, "arguments": arguments}, self.call_seconds)
            except (ChildGone, ChildError, TimeoutError) as e:
                got = failed(PROXY_GONE if self.proxy_gone.is_set() else str(e))
        if left is not None:
            with self.counted:
                self.answered += 1
                self._progress()
        if "error" in got:
            return {"error": got["error"]}
        result = got.get("result")
        if not isinstance(result, dict):
            result = failed("the browser's answer had no result")["result"]
        if left is not None:
            content = result.get("content") if isinstance(result.get("content"), list) else []
            result = {**result, "content": [*content, {"type": "text", "text": json.dumps({"steps_left": left})}]}
        return {"result": result}

    def _used_up(self) -> dict:
        return failed("the steps are used up: no call that takes a step is taken any more; "
                      + self._tools(READS) + " still answer")

    def _count_past(self) -> bool:
        """Whether the steps are used up, an acting call then counted past without a step."""
        with self.counted:
            assert self.steps is not None
            if self.used >= self.steps:
                self.past += 1
            return self.used >= self.steps

    def _book(self) -> int:
        """A step taken for an acting call: the steps left after it, or -1 when none is left, the call counted past."""
        with self.counted:
            assert self.steps is not None
            if self.used >= self.steps:
                self.past += 1
                return -1
            self.used += 1
            self._progress()
            return self.steps - self.used

    def _progress(self) -> None:
        """The progress file rewritten whole, through a part file replaced at once, when its state changed (with
        ``counted`` held). A write that fails leaves the last whole state there and is said on stderr."""
        if self.progress is None:
            return
        state = {"steps": self.used, "steps_limit": self.steps,
                 "ended": "steps" if self.answered == self.steps else ""}
        if state == self.written:
            return
        part = None
        try:
            fd, part = tempfile.mkstemp(prefix=".progress-", dir=os.path.dirname(self.progress))
            with open(fd, "w", encoding="utf-8") as f:
                json.dump(state, f)
            os.replace(part, self.progress)
            self.written = state
        except OSError as e:
            if part is not None and os.path.lexists(part):
                os.remove(part)
            sys.stderr.write(f"browser: the progress file was not written: {type(e).__name__}: {e}\n")

    def close(self) -> None:
        """The server, the child, the proxy and its watcher ended, each tried before an error is raised."""
        self.closing.set()
        try:
            self.server.close()
        finally:
            try:
                self.child.close()
            finally:
                try:
                    self.proxy.close()
                finally:
                    self.watcher.join(CLOSE_SECONDS)
