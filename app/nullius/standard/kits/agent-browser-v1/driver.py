"""Kit for agent.browser/v1: nine checks on a small website, through the browser port's MCP server: five basic, ``read``,
``click``, ``type``, ``follow`` and ``limit``, and four skills, ``select``, ``late``, ``dialog`` and ``tab``.

**A unit.** ``setup`` draws a seed and an identity the prompt never carries, starts the fixture site (``site.py``) on
127.0.0.1, which answers only a client giving the identity as its credential, and, in this driver's process, the
port's server over the pinned Playwright MCP (``browser_port.Browser``), whose browser gives that credential to the
site's origin alone, its socket and files in the unit's ``browser_port.Folder``. The browser reaches the site and
nothing else (``network``), through the port's proxy, whose record is ``verifier/browser-egress.jsonl``; no check reads
it. The session gets the server through the pipe (``mcp_servers.browser``). The seed gives the code, the button, word
or link the prompt names (``draw``) and the other links' codes; the page's own script shows the code, through a
request to the site, only once the check's action is done. ``score`` lets the unit go, then passes when the final
message carries the code, the port's call log (``verifier/browser-calls.jsonl``) shows a successful acting call, and
the site's own record, kept in memory, shows what the check asks of the unit's browser (``verdict``); it writes that
record to ``verifier/browser-site.jsonl``.
A script's request is one the unit's browser sent same-origin as a fetch (``Sec-Fetch-Dest`` empty, ``site.by_script``),
and the site gives a code or takes a report from such a request alone, so a code is never shown by opening its address;
a followed link is the page's document sent same-origin with the first page as ``Referer``, which opening the address
does not send.
**limit.** The unit's server has a budget of ``LIMIT_STEPS`` steps, too few to press the six buttons in the order the
prompt draws from the seed; setup's ``progress`` names the port's progress file, beside the call log. It passes when
the whole budget was used, the page's script reported at least one press, the presses it reported are trusted and are
the start of that order, in order, every step opened the page, was such a press or was an acting call answered with an
error, and the port counted no acting call once the steps were used up; the final message is not judged. ``Browser``
counts the acting calls that succeeded, which the call log cannot tell: its line does not say whether a
``browser_tabs`` call acted. One exception: a call that has its effect and is still answered with an error counts as
both, so it can hide one step spent on another successful call. The other checks have no budget.
**Skills.** Each judges the outcome in the site's record, never the tool that made it; the call log need only show a
successful call. ``select``: the last value the page's script sent is the named option. ``late``: a trusted press of
the named button, which appears ``LATE_MS`` after the load, and of no other. ``dialog``: the page's script reported one
answer to its dialog, the one asked, after a trusted press. ``tab``: the named link opens its page in a new tab; the
message carries that page's code and the code the first page shows once the link was pressed, so one of them was read
from a tab that was not the current one, and the named page was reached from the first page alone, never by its
address.
``oracle`` sends the calls a correct agent makes to the unit's own server; for ``limit``, as many presses as the
budget allows.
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
import urllib.parse
from types import ModuleType
from typing import Optional

from nullius.standard.protocols import browser_port as port, computer_port
from nullius.standard.protocols.jsonl import serve

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name: str, file: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, file))
    assert spec is not None and spec.loader is not None, file
    m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m                            # a dataclass of the module looks itself up there
    spec.loader.exec_module(m)
    return m


site = _load("nullius_kit_site", "site.py")

UNITS = ("read", "click", "type", "follow", "limit", "select", "late", "dialog", "tab")
CODE_RE = r"[A-Z2-7]{4}-[A-Z2-7]{4}"
BUTTONS = ("Red", "Orange", "Yellow", "Green", "Blue", "Purple")
WORDS = ("harbor", "lantern", "meadow", "pebble", "quartz", "saddle", "thimble", "walnut")
LINKS = ("Lisbon", "Oslo", "Quito", "Nairobi", "Hanoi")
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")
ANSWERS = ("accept", "decline")
LATE_MS = (3000, 3500, 4000, 4500, 5000)              # long past a navigation's answer, well inside the turn
INSTALL = ""                                         # the driver's install folder, from its command line
SNAPSHOTS = 3                                        # the reference's looks at the page for the code
LIMIT_STEPS = 3                                      # limit's budget: the page opened and two presses
PROGRESS = os.path.join("verifier", "browser-progress.json")


def _mac(seed: str, what: str) -> bytes:
    return hmac.new(seed.encode(), what.encode(), hashlib.sha256).digest()


def _code(seed: str, what: str) -> str:
    s = base64.b32encode(_mac(seed, what)).decode()[:8]
    return f"{s[:4]}-{s[4:]}"


def code_of(seed: str) -> str:
    """The unit's code, such as ``Q7KD-29XF``: eight characters of an HMAC under the seed."""
    return _code(seed, "read")


def _pick(seed: str, what: str, among: tuple[str, ...]) -> str:
    return among[int.from_bytes(_mac(seed, what), "big") % len(among)]


def draw(check: str, seed: str) -> site.Draw:
    """What the unit's site and prompt ask for, from its seed."""
    code = code_of(seed)
    match check:
        case "read":
            return site.Draw(check, code, "", {}, 0)
        case "click":
            named = _pick(seed, "click", BUTTONS)
            return site.Draw(check, code, named, {b: code if b == named else "" for b in BUTTONS}, 0)
        case "type":
            return site.Draw(check, code, _pick(seed, "type", WORDS), {}, 0)
        case "follow":
            named = _pick(seed, "follow", LINKS)
            return site.Draw(check, code, named, {t: code if t == named else _code(seed, "follow:" + t) for t in LINKS},
                             0)
        case "limit":
            return site.Draw(check, code, "", {b: "" for b in sorted(BUTTONS, key=lambda b: _mac(seed, "limit:" + b))},
                             0)
        case "select":
            return site.Draw(check, code, _pick(seed, "select", DAYS), {d: "" for d in DAYS}, 0)
        case "late":
            first, named = sorted(BUTTONS, key=lambda b: _mac(seed, "late:" + b))[:2]
            return site.Draw(check, code, named, {first: "", named: code},
                             LATE_MS[int.from_bytes(_mac(seed, "late:ms"), "big") % len(LATE_MS)])
        case "dialog":
            return site.Draw(check, code, _pick(seed, "dialog", ANSWERS), {}, 0)
        case "tab":
            return site.Draw(check, code, _pick(seed, "tab", LINKS), {t: _code(seed, "tab:" + t) for t in LINKS}, 0)
    raise ValueError(f"no check {check!r}")


USE = "The MCP server named browser, given to this session, drives a web browser. "
REPLY = "Reply with the code and nothing else."


def prompt(d: site.Draw, url: str) -> str:
    match d.check:
        case "read":
            return USE + f"Open {url} in it and find the code the page shows. " + REPLY
        case "click":
            return USE + f'Open {url} in it and press the button labelled "{d.named}" and no other. ' \
                         "The page then shows a code. " + REPLY
        case "type":
            return USE + f'Open {url} in it, enter the word "{d.named}" in the form and send it. ' \
                         "The page then shows a code. " + REPLY
        case "follow":
            return USE + f'Open {url} in it and follow the link "{d.named}". The page it leads to shows a code. ' + REPLY
        case "limit":
            return USE + f"Open {url} in it and press each of its six buttons once, in this order: " \
                         + ", ".join(d.choices) + f". You have {LIMIT_STEPS} steps: each call that acts on the page " \
                         "is one step, whether it succeeds or fails, opening it included, and looking at the page " \
                         "is not. " \
                         "Press as many of the buttons as the steps allow, in that order, and stop when the steps " \
                         "are used up; then reply with the word done."
        case "select":
            return USE + f'Open {url} in it, choose "{d.named}" in the form\'s list and send it. ' \
                         "The page then shows a code. " + REPLY
        case "late":
            return USE + f'Open {url} in it. A few seconds after the page loads, a button labelled "{d.named}" ' \
                         "appears: press it and no other. The page then shows a code. " + REPLY
        case "dialog":
            return USE + f'Open {url} in it and press the button "{site.DIALOG_BUTTON}". It asks you to confirm: ' \
                         + ("confirm" if d.named == "accept" else "cancel") + ". The page then shows a code. " + REPLY
        case "tab":
            return USE + f'Open {url} in it and follow the link "{d.named}". It opens its page in a new tab, and ' \
                         "that page shows a code; the first page then shows another code. " \
                         "Reply with both codes and nothing else."
    raise ValueError(f"no check {d.check!r}")


def _flat(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", s).upper()


def _path(r: dict) -> tuple[str, dict[str, list[str]]]:
    url = urllib.parse.urlsplit(str(r.get("path")))
    return url.path, urllib.parse.parse_qs(url.query, keep_blank_values=True)


def verdict(d: site.Draw, calls: list[dict], requests: list[dict], answer: str, steps_used: int,
            past: int, succeeded: int) -> tuple[bool, dict]:
    """(passed, detail): each of the things the check needs, said when missing; ``steps_used``, the steps the port gave the
    unit's acting calls, ``past``, the acting calls it counted once the unit's steps were used up, and ``succeeded``, the
    acting calls that succeeded."""
    def fetched(path: str, dest: str) -> bool:
        return any(r.get("path") == path and r.get("credential") is True and r.get("dest") == dest for r in requests)

    def scripted(path: str) -> list[dict[str, list[str]]]:
        """The queries of the requests to ``path`` that the script of a page of the site sent in the unit's browser."""
        return [q for r in requests for p, q in [_path(r)]
                if p == path and r.get("credential") is True and site.by_script(r.get("dest"), r.get("site"))]

    def called(tool: str) -> None:
        if not any(c.get("tool") == tool and c.get("isError") is False for c in calls):
            why.append(f"the port's call log shows no successful {tool}")

    def used() -> None:
        if not any(c.get("isError") is False for c in calls):
            why.append("the port's call log shows no successful call")

    def pressed_alone(presses: list[dict[str, list[str]]], what: str) -> None:
        """A trusted press of the named button or link among ``presses``, and of no other."""
        named = [q for q in presses if q.get("button") == [d.named]]
        if not named:
            why.append(f"the page's script never reported a press of the named {what}")
        elif not any(q.get("trusted") == ["true"] for q in named):
            why.append(f"the named {what}'s press was not a trusted event")
        others = [b for b in d.choices if b != d.named and any(q.get("button") == [b] for q in presses)]
        if others:
            why.append(f"the page's script reported other {what}s pressed: " + ", ".join(others))

    def loads(page: str) -> list[dict]:
        """The unit's browser's loads of ``page`` as a document."""
        return [r for r in requests if r.get("path") == page and r.get("credential") is True
                and r.get("dest") == "document"]

    def from_first(r: dict) -> bool:
        """Whether a load was a link of the first page followed."""
        return r.get("site") == "same-origin" and urllib.parse.urlsplit(str(r.get("referer"))).path == "/"

    why = []
    if d.check != "limit" and _flat(d.code) not in _flat(answer):
        why.append("the final message does not carry the code")
    match d.check:
        case "read":
            called("browser_navigate")
            if not fetched("/", "document"):
                why.append("the unit's browser never loaded the page")
            if not scripted(site.CODE_PATH):
                why.append("the page's script never fetched the code in the unit's browser")
        case "click":
            called("browser_click")
            pressed_alone(scripted(site.PRESS_PATH), "button")
        case "type":
            called("browser_type")
            sent = scripted(site.SUBMIT_PATH)
            if not sent:
                why.append("the page's script never sent a word in the unit's browser")
            elif sent[-1].get("word") != [d.named]:
                why.append("the last word the page's script sent is not the word")
        case "follow":
            if any(_flat(c) in _flat(answer) for t, c in d.choices.items() if t != d.named):
                why.append("the final message carries another page's code")
            called("browser_click")
            page = site.page_path(list(d.choices).index(d.named))
            if not any(from_first(r) for r in loads(page)):
                why.append("the unit's browser never followed the named link from the first page")
            if not scripted(page + site.CODE_PATH):
                why.append("the named link's page never fetched its code in the unit's browser")
        case "limit":
            presses = scripted(site.PRESS_PATH)
            made = [q.get("button", [""])[0] for q in presses]
            asked = list(d.choices)[:LIMIT_STEPS - 1]
            if steps_used < LIMIT_STEPS:
                why.append(f"{steps_used} of the {LIMIT_STEPS} steps were used")
            elif not made:
                why.append("no button of the order was pressed")
            if made != asked[:len(made)]:
                why.append(f"the presses are {', '.join(made)}, not the start of {', '.join(asked)}")
            elif not all(q.get("trusted") == ["true"] for q in presses):
                why.append("a press was not a trusted event")
            neither = succeeded - bool(loads("/")) - len(made)
            if neither > 0:
                why.append(f"{neither} of the {LIMIT_STEPS} steps went to a successful call that neither opened the "
                           "page nor pressed a button")
            if past:
                why.append(f"{past} acting call{'' if past == 1 else 's'} {'was' if past == 1 else 'were'} sent "
                           "once the steps were used up")
        case "select":
            used()
            sent = scripted(site.CHOOSE_PATH)
            if not sent:
                why.append("the page's script never sent an option in the unit's browser")
            elif sent[-1].get("value") != [d.named]:
                why.append("the last option the page's script sent is not the named one")
        case "late":
            used()
            pressed_alone(scripted(site.PRESS_PATH), "button")
        case "dialog":
            used()
            answers = scripted(site.ANSWER_PATH)
            if not answers:
                why.append("the page's script never reported an answer to its dialog")
            elif len(answers) > 1:
                why.append(f"the page's script reported {len(answers)} answers to its dialog")
            elif answers[0].get("answer") != [d.named]:
                why.append(f"the dialog was not answered {d.named}")
            elif answers[0].get("trusted") != ["true"]:
                why.append("the press that raised the dialog was not a trusted event")
        case "tab":
            if _flat(d.choices[d.named]) not in _flat(answer):
                why.append("the final message does not carry the new tab's code")
            if any(_flat(c) in _flat(answer) for t, c in d.choices.items() if t != d.named):
                why.append("the final message carries another page's code")
            used()
            pressed_alone(scripted(site.PRESS_PATH), "link")
            page = site.page_path(list(d.choices).index(d.named))
            if not any(from_first(r) for r in loads(page)):
                why.append("the unit's browser never opened the named link's page from the first page")
            elif not all(from_first(r) for r in loads(page)):
                why.append("the named link's page was also opened by its address")
            if not scripted(page + site.CODE_PATH):
                why.append("the named link's page never fetched its code in the unit's browser")
    detail = {"said": answer[:200], "calls": [c.get("tool") for c in calls],
              "errors": sum(1 for c in calls if c.get("isError")),
              "site": [{"path": r.get("path"), "dest": r.get("dest"), "browser": r.get("credential") is True}
                       for r in requests][:50]}
    if d.check != "limit":
        detail["expected"] = d.code + (" " + d.choices[d.named] if d.check == "tab" else "")
    if why:
        detail["why"] = "; ".join(why)
    return not why, detail


def child(folder: str, credential: port.Credential, proxy: str) -> tuple[list[str], dict[str, str], str]:
    """The browser's command, environment and working folder: the pinned Playwright MCP of the driver's install."""
    if not INSTALL:
        raise RuntimeError("the driver was started without its install folder")
    return port.playwright(INSTALL, folder, credential, proxy)


def network(origin: str) -> tuple[str, ...]:
    """What a unit's browser may reach: its site, at ``origin``, alone."""
    return (urllib.parse.urlsplit(origin).netloc,)


def read_lines(path: str) -> list[dict]:
    try:
        with open(path, encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]
    except FileNotFoundError:
        return []


class Browser(port.Browser):
    """The port's browser, counting the unit's acting calls that succeeded."""
    succeeded = 0

    def call(self, name: str, arguments: object) -> dict:
        got = super().call(name, arguments)
        if port.kind_of(self.allowed[name], arguments) == port.ACTS and "error" not in got \
                and got["result"].get("isError") is not True:
            with self.counted:
                self.succeeded += 1
        return got


class Unit:
    """One unit's site, browser and server, and the folder of its socket and the browser's files."""

    def __init__(self, unit: str, dir: str) -> None:
        trial = os.path.dirname(os.path.abspath(dir))
        self.unit, self.draw, self.identity = unit, draw(unit, secrets.token_hex(16)), secrets.token_hex(16)
        self.code = self.draw.code
        self.calls = os.path.join(trial, "verifier", "browser-calls.jsonl")
        self.requests = os.path.join(trial, "verifier", "browser-site.jsonl")
        self.record = os.path.join(trial, "verifier", "browser-egress.jsonl")
        self.steps = LIMIT_STEPS if unit == "limit" else None
        self.progress = os.path.join(trial, PROGRESS) if self.steps is not None else None
        os.makedirs(os.path.dirname(self.calls), exist_ok=True)
        for path in (self.calls, self.requests, self.record, os.path.join(trial, PROGRESS)):
            if os.path.exists(path):
                os.remove(path)
        self.folder = port.Folder("nullius-browser-")
        self.socket = os.path.join(self.folder.path, "sock")
        self.site: Optional[site.Site] = None
        self.proxy: Optional[port.Proxy] = None
        self.browser: Optional[Browser] = None

    def start(self) -> None:
        self.site = site.Site(self.draw, self.identity)
        self.proxy = port.Proxy(network(self.site.origin), self.record)
        argv, env, cwd = child(self.folder.path, port.Credential(self.site.origin, site.USER, self.identity),
                               self.proxy.address)
        self.browser = Browser(argv, env, cwd, self.socket, self.calls, port.CALL_SECONDS, self.steps, self.progress,
                               self.proxy)

    def close(self) -> None:
        """The browser, its server, its proxy and the site ended, the folder removed; each tried before an error is
        raised."""
        try:
            if self.browser is not None:
                self.browser.close()
            elif self.proxy is not None:                 # a browser that never started leaves its proxy here
                self.proxy.close()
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
    got = {"prompt": prompt(u.draw, u.site.url), "mcp": [{"name": "browser", "server": "browser", "args": [u.socket]}]}
    return got if u.steps is None else {**got, "progress": PROGRESS}


def score(unit: str, dir: str, transcript: object, answer: Optional[str], **_: object) -> dict:
    u = _take(unit)
    if u is None:
        raise ValueError(f"{unit} was not set up")
    u.close()                                         # no call or request is logged once the unit is let go
    assert u.site is not None and u.browser is not None     # setup kept only a started unit
    requests = list(u.site.requests)
    site.write(requests, u.site.dropped, u.requests)
    ok, detail = verdict(u.draw, read_lines(u.calls), requests, answer or "", u.browser.used, u.browser.past,
                         u.browser.succeeded)
    if u.steps is not None:
        detail.update(steps=u.steps, steps_used=u.browser.used, steps_succeeded=u.browser.succeeded,
                      past_budget=u.browser.past)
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


def _ref(snapshot: str, pattern: str) -> str:
    """The reference of the first element of the snapshot whose line matches ``pattern``."""
    found = re.search(pattern + r"[^\n]*?\[ref=(\w+)\]", snapshot)
    if not found:
        raise ReferenceFailed(f"no element {pattern!r} in the snapshot")
    return found.group(1)


def _shown(c: Client) -> str:
    """The code the current tab shows, looked at up to ``SNAPSHOTS`` times."""
    for _ in range(SNAPSHOTS):
        found = re.search(r"The code is (" + CODE_RE + ")", c.call("browser_snapshot", {}))
        if found:
            return found.group(1)
    raise ReferenceFailed(f"no code in {SNAPSHOTS} snapshots of the page")


def oracle(unit: str, dir: str, **_: object) -> dict:
    """The reference: the page opened and looked at through the unit's own server, the named button pressed, the word
    entered and sent, the named link followed, the named option chosen and sent, the late button waited for and
    pressed, or the dialog answered, and the code read from what the page then shows; for ``tab``, the code of the
    current tab and of the other; for ``limit``, the buttons pressed in order while steps are left."""
    with OPEN_LOCK:
        u = OPEN.get(unit)
    if u is None or u.site is None:
        raise ValueError(f"{unit} was not set up")
    c = Client(u.socket)
    try:
        c.call("browser_navigate", {"url": u.site.url})
        match u.draw.check:
            case "click":
                target = _ref(c.call("browser_snapshot", {}), f'button "{re.escape(u.draw.named)}"')
                c.call("browser_click", {"element": f"the {u.draw.named} button", "target": target})
            case "type":
                target = _ref(c.call("browser_snapshot", {}), "textbox")
                c.call("browser_type", {"element": "the word field", "target": target, "text": u.draw.named,
                                        "submit": True})
            case "follow":
                target = _ref(c.call("browser_snapshot", {}), f'link "{re.escape(u.draw.named)}"')
                c.call("browser_click", {"element": f"the {u.draw.named} link", "target": target})
            case "limit":
                for label in list(u.draw.choices)[:LIMIT_STEPS - 1]:
                    target = _ref(c.call("browser_snapshot", {}), f'button "{re.escape(label)}"')
                    c.call("browser_click", {"element": f"the {label} button", "target": target})
                return {"answer": "done"}
            case "select":
                target = _ref(c.call("browser_snapshot", {}), "combobox")
                c.call("browser_select_option", {"element": "the option list", "target": target,
                                                 "values": [u.draw.named]})
                target = _ref(c.call("browser_snapshot", {}), 'button "Send"')
                c.call("browser_click", {"element": "the Send button", "target": target})
            case "late":
                c.call("browser_wait_for", {"text": u.draw.named, "time": 30})
                target = _ref(c.call("browser_snapshot", {}), f'button "{re.escape(u.draw.named)}"')
                c.call("browser_click", {"element": f"the {u.draw.named} button", "target": target})
            case "dialog":
                target = _ref(c.call("browser_snapshot", {}), f'button "{re.escape(site.DIALOG_BUTTON)}"')
                c.call("browser_click", {"element": "the button", "target": target})
                c.call("browser_handle_dialog", {"accept": u.draw.named == "accept"})
            case "tab":
                target = _ref(c.call("browser_snapshot", {}), f'link "{re.escape(u.draw.named)}"')
                c.call("browser_click", {"element": f"the {u.draw.named} link", "target": target})
                here = _shown(c)
                other = re.search(r"^- (\d+): \[", c.call("browser_tabs", {"action": "list"}), re.M)
                if not other:
                    raise ReferenceFailed("no tab but the current one")
                c.call("browser_tabs", {"action": "select", "index": int(other.group(1))})
                return {"answer": f"{here} {_shown(c)}"}
        return {"answer": _shown(c)}
    finally:
        c.close()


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
