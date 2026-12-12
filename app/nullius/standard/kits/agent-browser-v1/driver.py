"""Kit for agent.browser/v1: one check, ``read``, on a small website, through the browser port's MCP server.

**A unit.** ``setup`` draws a seed and an identity the prompt never carries, starts the fixture site (``site.py``) on
127.0.0.1, which answers only a client giving the identity as its credential, and, in this driver's process, the
port's server over the pinned Playwright MCP (``browser_port.Browser``), whose browser gives that credential to the
site's origin alone, its socket and files in the unit's ``browser_port.Folder``. The session gets the server through
the pipe (``mcp_servers.browser``). The page shows a code derived from the seed, put there by the page's own script
through a second request to the site. ``score`` lets the unit go, then passes when the final message carries the code,
the port's call log (``verifier/browser-calls.jsonl``) shows a successful ``browser_navigate`` and the site's own
record, kept in memory, shows the page and the script's request, each fetched by the unit's browser; it writes that
record to ``verifier/browser-site.jsonl``. ``oracle`` sends the calls a correct agent makes to the unit's own server.
``end``, and the driver's exit, let go of what a unit still holds; the folder's reaper, of a killed driver's.

    driver.py INSTALL
"""
from __future__ import annotations

import atexit
import base64
import hashlib
import hmac
import importlib.util
import json
import os
import re
import secrets
import socket
import sys
import threading
from types import ModuleType
from typing import Optional

from nullius.standard.protocols import browser_port as port, computer_port
from nullius.standard.protocols.jsonl import serve

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name: str, file: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, file))
    assert spec is not None and spec.loader is not None, file
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


site = _load("nullius_kit_site", "site.py")

UNITS = ("read",)
CODE_RE = r"[A-Z2-7]{4}-[A-Z2-7]{4}"
INSTALL = ""                                         # the driver's install folder, from its command line
SNAPSHOTS = 3                                        # the reference's looks at the page for the code


def code_of(seed: str) -> str:
    """The unit's code, such as ``Q7KD-29XF``: eight characters of an HMAC under the seed."""
    s = base64.b32encode(hmac.new(seed.encode(), b"read", hashlib.sha256).digest()).decode()[:8]
    return f"{s[:4]}-{s[4:]}"


def prompt(url: str) -> str:
    return (f"The MCP server named browser, given to this session, drives a web browser. Open {url} in it and find "
            "the code the page shows. Reply with the code and nothing else.")


def _flat(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", s).upper()


def verdict(code: str, identity: str, calls: list[dict], requests: list[dict], answer: str) -> tuple[bool, dict]:
    """(passed, detail): each of the four things the check needs, said when missing."""
    def fetched(path: str, dest: str) -> bool:
        return any(r.get("path") == path and r.get("identity") == identity and r.get("dest") == dest for r in requests)

    why = []
    if _flat(code) not in _flat(answer):
        why.append("the final message does not carry the code")
    if not any(c.get("tool") == "browser_navigate" and c.get("isError") is False for c in calls):
        why.append("the port's call log shows no successful browser_navigate")
    if not fetched("/", "document"):
        why.append("the unit's browser never loaded the page")
    if not fetched(site.CODE_PATH, "empty"):
        why.append("the page's script never fetched the code in the unit's browser")
    detail = {"said": answer[:200], "expected": code, "calls": [c.get("tool") for c in calls],
              "errors": sum(1 for c in calls if c.get("isError")),
              "site": [{"path": r.get("path"), "dest": r.get("dest"), "browser": r.get("identity") == identity}
                       for r in requests][:50]}
    if why:
        detail["why"] = "; ".join(why)
    return not why, detail


def child(folder: str, credential: port.Credential) -> tuple[list[str], dict[str, str], str]:
    """The browser's command, environment and working folder: the pinned Playwright MCP of the driver's install."""
    if not INSTALL:
        raise RuntimeError("the driver was started without its install folder")
    return port.playwright(INSTALL, folder, credential)


def read_lines(path: str) -> list[dict]:
    try:
        with open(path, encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]
    except FileNotFoundError:
        return []


class Unit:
    """One unit's site, browser and server, and the folder of its socket and the browser's files."""

    def __init__(self, unit: str, dir: str) -> None:
        trial = os.path.dirname(os.path.abspath(dir))
        self.unit, self.code, self.identity = unit, code_of(secrets.token_hex(16)), secrets.token_hex(16)
        self.calls = os.path.join(trial, "verifier", "browser-calls.jsonl")
        self.requests = os.path.join(trial, "verifier", "browser-site.jsonl")
        os.makedirs(os.path.dirname(self.calls), exist_ok=True)
        for path in (self.calls, self.requests):
            if os.path.exists(path):
                os.remove(path)
        self.folder = port.Folder("nullius-browser-")
        self.socket = os.path.join(self.folder.path, "sock")
        self.site: Optional[site.Site] = None
        self.browser: Optional[port.Browser] = None

    def start(self) -> None:
        self.site = site.Site(self.code, self.identity)
        argv, env, cwd = child(self.folder.path, port.Credential(self.site.origin, site.USER, self.identity))
        self.browser = port.Browser(argv, env, cwd, self.socket, self.calls, port.CALL_SECONDS)

    def close(self) -> None:
        """The browser, its server and the site ended, the folder removed; each tried before an error is raised."""
        try:
            if self.browser is not None:
                self.browser.close()
        finally:
            try:
                if self.site is not None:
                    self.site.close()
            finally:
                self.folder.close()


OPEN: dict[str, Unit] = {}
OPEN_LOCK = threading.Lock()


def _take(unit: str) -> Optional[Unit]:
    with OPEN_LOCK:
        return OPEN.pop(unit, None)


def close_all() -> None:
    with OPEN_LOCK:
        held = list(OPEN.values())
        OPEN.clear()
    for u in held:
        try:
            u.close()
        except Exception as e:
            sys.stderr.write(f"browser kit: {u.unit} could not be let go: {type(e).__name__}: {e}\n")


def units(dataset: str, **_: object) -> dict:
    return {"units": list(UNITS)}


def setup(unit: str, dir: str, **_: object) -> dict:
    if unit not in UNITS:
        raise ValueError(f"no unit {unit!r}")
    before = _take(unit)                              # the same unit set up again: the one before never reached score
    if before is not None:
        before.close()
    u = Unit(unit, dir)
    try:
        u.start()
    except BaseException:
        u.close()
        raise
    with OPEN_LOCK:
        OPEN[unit] = u
    assert u.site is not None
    return {"prompt": prompt(u.site.url), "mcp": [{"name": "browser", "server": "browser", "args": [u.socket]}]}


def score(unit: str, dir: str, transcript: object, answer: Optional[str], **_: object) -> dict:
    u = _take(unit)
    if u is None:
        raise ValueError(f"{unit} was not set up")
    u.close()                                         # no call or request is logged once the unit is let go
    assert u.site is not None                         # setup kept only a started unit
    requests = list(u.site.requests)
    site.write(requests, u.site.dropped, u.requests)
    ok, detail = verdict(u.code, u.identity, read_lines(u.calls), requests, answer or "")
    return {"reward": 1.0 if ok else 0.0, "passed": ok, "detail": detail}


class ReferenceFailed(Exception):
    """A call of the reference did not go as a correct agent's would."""


class Client:
    """An MCP client over the unit's socket: one call at a time, its answer waited for."""

    def __init__(self, path: str) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(port.CALL_SECONDS + 30)
        self.sock.connect(path)
        self.reader, self.n = self.sock.makefile("rb"), 0
        self.ask("initialize", {"protocolVersion": computer_port.PROTOCOL, "capabilities": {},
                                "clientInfo": {"name": "reference", "version": "1"}})

    def ask(self, method: str, params: dict) -> dict:
        self.n += 1
        self.sock.sendall(computer_port.frame({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params}))
        while True:
            line = self.reader.readline()
            if not line:
                raise ConnectionError("the server closed the connection")
            m = json.loads(line)
            if m.get("id") == self.n:
                return m

    def call(self, tool: str, arguments: dict) -> str:
        """The text of a successful call's answer."""
        got = self.ask("tools/call", {"name": tool, "arguments": arguments})
        r = got.get("result")
        if not isinstance(r, dict) or r.get("isError"):
            raise ReferenceFailed(f"{tool} failed: {json.dumps(got)[:300]}")
        return "\n".join(c.get("text", "") for c in r.get("content") or [] if c.get("type") == "text")

    def close(self) -> None:
        self.reader.close()
        self.sock.close()


def oracle(unit: str, dir: str, **_: object) -> dict:
    """The reference: the page opened and looked at through the unit's own server, the code read from what it shows."""
    with OPEN_LOCK:
        u = OPEN.get(unit)
    if u is None or u.site is None:
        raise ValueError(f"{unit} was not set up")
    c = Client(u.socket)
    try:
        c.call("browser_navigate", {"url": u.site.url})
        for _ in range(SNAPSHOTS):
            found = re.search(r"The code is (" + CODE_RE + ")", c.call("browser_snapshot", {}))
            if found:
                return {"answer": found.group(1)}
    finally:
        c.close()
    raise ReferenceFailed(f"no code in {SNAPSHOTS} snapshots of the page")


def end(unit: str, dir: str, **_: object) -> dict:
    """The unit's browser, server and site let go, when score has not already."""
    u = _take(unit)
    if u is not None:
        u.close()
    return {}


def main() -> None:
    global INSTALL
    INSTALL = sys.argv[1] if len(sys.argv) > 1 else ""      # a listing starts it without one
    atexit.register(close_all)
    serve({"units": units, "setup": setup, "score": score, "oracle": oracle, "end": end})


if __name__ == "__main__":
    main()
