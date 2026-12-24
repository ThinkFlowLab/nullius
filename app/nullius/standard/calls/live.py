from __future__ import annotations

import json
import os
import re
import selectors
import socket
import time
import urllib.parse
import uuid
from collections import deque
from typing import Dict, List, Optional

from nullius import prices as price_list
from nullius.standard.calls import exchanges as exchange_store, ledger as ledgers, websocket as ws

SERVICE = "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
PATH = "/ws/" + SERVICE
CALL = "/live"
SESSIONS = "live-sessions.txt"
PACED = "paced.json"
KEY_HEADER = "x-goog-api-key"
WINDOW = 131072
IMAGE_TOKENS = 300
UNNAMED_TOKENS = 6000
AUDIO_BYTES_PER_TOKEN = 1000
SPOKEN_BYTES_PER_TOKEN = 1920
TICK = 0.2
SETUP_WAIT = 30.0
DIAL_WAIT = 15.0
ROOM_WAIT = ledgers.WAIT
USAGE_WAIT = 5.0
REPORTS = 8
KEY_LENGTH = 8
EXTRA_WAIT = 30.0
DRAIN = 5.0
CLOSE_WAIT = 2.0
IN_FLIGHT = 0.25
BACKLOG = 8 << 20
WAITING = 32 << 20
KEPT = 32 << 20
DEEPEST = 100
PACE_WAIT = 900.0
BEAT = 2.0
STALE = 10.0
KINDS = ("text", "image", "audio")
_NAMED = {"setup": {"generationConfig": {"thinkingConfig": {"-": {}}}, "realtimeInputConfig": {"automaticActivityDetection": {"-": {}}},
                    "sessionResumption": {"-": {}}, "tools": {"-": {}}},
          "realtimeInput": {"-": {}}, "clientContent": {"-": {}}, "toolResponse": {"functionResponses": {"-": {}}}}
_QUIET = frozenset({"activityStart", "activityEnd", "text", "video", "audioStreamEnd"})
_ROUTE = re.compile(r"^/([A-Za-z0-9_-]{1,64})" + re.escape(PATH) + r"$")
_QUOTA = re.compile(r"quota|exhausted|rate limit", re.I)
_CREDENTIALS = re.compile(r"api[ _]?key|credential|unauthenticated|unauthorized|permission", re.I)
_MISSING = re.compile(r"\bmodels?\b.{0,120}(not found|not supported|does not exist)|(not found|not supported).{0,120}\bmodels?\b", re.I)
_CODES = {"unit": "unit_spending_cap", "price": "unpriced_model", "ledger": "ledger_unavailable", "calls": "unit_call_cap",
          "cap": "spending_cap", "wait": "spending_wait"}


def address(base_url: str) -> str:
    u = urllib.parse.urlsplit(base_url)
    return f"{'wss' if u.scheme == 'https' else 'ws'}://{u.netloc}{u.path.removesuffix('/v1')}{PATH}"


def asked(h) -> bool:
    return bool(_ROUTE.match(h.path.split("?")[0])) and ws.wanted(h.headers)


def paced(folder: str) -> float:
    try:
        with open(os.path.join(folder, PACED)) as f:
            doc = json.load(f)
        until = min(time.time(), doc["at"] + STALE)
        return float(doc["seconds"]) + (max(0.0, until - doc["since"]) if doc["since"] else 0.0)
    except (OSError, ValueError, KeyError, TypeError):
        return 0.0


def pick(d, name: str):
    if not isinstance(d, dict):
        return None
    if name in d:
        return d[name]
    return d.get(re.sub(r"[A-Z]", lambda m: "_" + m[0].lower(), name))


def _doubled(message: dict) -> Optional[str]:
    stack = [(message, _NAMED)]
    while stack:
        d, below = stack.pop()
        if isinstance(d, list):
            stack.extend((x, below) for x in d)
        elif isinstance(d, dict):
            for k in d:
                camel = re.sub(r"_([a-z])", lambda m: m[1].upper(), k)
                if camel != k and camel in d:
                    return camel
                if below.get(camel):
                    stack.append((d[k], below[camel]))
    return None


def _single(pairs: list) -> dict:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("a field is named twice")
    return out


def _dict(v) -> dict:
    return v if isinstance(v, dict) else {}


def _list(v) -> list:
    return v if isinstance(v, list) else []


def _count(v) -> int:
    return v if type(v) is int and 0 <= v <= 2 ** 53 else 0


def _kind(modality) -> str:
    return {"IMAGE": "image", "VIDEO": "image", "AUDIO": "audio"}.get(str(modality).upper(), "text")


def _by_kind(details) -> Dict[str, int]:
    out = dict.fromkeys(KINDS, 0)
    for d in _list(details):
        out[_kind(pick(d, "modality"))] += _count(pick(d, "tokenCount"))
    return out


def _response(u: dict) -> int:
    if type(pick(u, "responseTokenCount")) is int:
        return _count(pick(u, "responseTokenCount"))
    rest = sum(_count(pick(u, k)) for k in ("promptTokenCount", "toolUsePromptTokenCount", "thoughtsTokenCount"))
    return max(0, _count(pick(u, "totalTokenCount")) - rest)


def _tells(u: dict) -> bool:
    return _count(pick(u, "promptTokenCount")) > 0 and any(type(pick(u, k)) is int for k in ("responseTokenCount", "totalTokenCount"))


def usage_of(u: dict, sound: int = 0) -> dict:
    prompt = _count(pick(u, "promptTokenCount"))
    given = _by_kind(pick(u, "promptTokensDetails"))
    given["text"] += max(0, prompt - sum(given.values()))
    tools = _count(pick(u, "toolUsePromptTokenCount"))
    used = _by_kind(pick(u, "toolUsePromptTokensDetails"))
    used["text"] += max(0, tools - sum(used.values()))
    into = {k: given[k] + used[k] for k in KINDS}
    response, details = _response(u), pick(u, "responseTokensDetails")
    said = _by_kind(details)
    if not _list(details):
        said["audio"] = min(response, -(-sound // SPOKEN_BYTES_PER_TOKEN))
    said["text"] += max(0, response - sum(said.values()))
    thought = _count(pick(u, "thoughtsTokenCount"))
    return {"input": sum(into.values()), "output": sum(said.values()) + thought,
            "cached": _count(pick(u, "cachedContentTokenCount")), "reasoning": thought,
            "input_image": into["image"], "input_audio": into["audio"], "output_audio": said["audio"]}


def added(a: Optional[dict], b: dict) -> dict:
    return {k: (a or {}).get(k, 0) + v for k, v in b.items()}


def cost_of(row: Optional[dict], usage: dict) -> Optional[float]:
    if not row:
        return None
    row = price_list.rates(row, usage["input"])
    parts = ((usage["input"] - usage["input_image"] - usage["input_audio"], "input"), (usage["input_image"], "image_input"),
             (usage["input_audio"], "audio_input"), (usage["output"] - usage["output_audio"], "output"),
             (usage["output_audio"], "audio_output"))
    if any(n and not isinstance(row.get(rate), (int, float)) for n, rate in parts):
        return None
    return sum(n * row[rate] for n, rate in parts if n) / 1e6


class _Sound(str):
    pass


def quieted(message, below: int = DEEPEST):
    if not isinstance(message, (dict, list)):
        return message
    if not below:
        return "[nested too deep, not kept]"
    if isinstance(message, list):
        return [quieted(x, below - 1) for x in message]
    kind, data = message.get("mimeType") or message.get("mime_type"), message.get("data")
    if isinstance(kind, str) and kind.startswith("audio/") and isinstance(data, str) and not isinstance(data, _Sound):
        return {**{k: quieted(v, below - 1) for k, v in message.items()}, "data": _Sound(f"[audio, {len(data) * 3 // 4} bytes, not kept]")}
    return {k: quieted(v, below - 1) for k, v in message.items()}


def answered(call: dict) -> bool:
    said = call.get("live") if isinstance(call.get("live"), dict) else {}
    return not said.get("late") and not (said and _dict(call.get("reply")).get("end") == "not answered")


def _parsed(data: bytes, **how):
    try:
        return json.loads(data, **how)
    except (ValueError, RecursionError):
        return None


class _Waiting:
    __slots__ = ("kind", "data", "heard", "alone")

    def __init__(self, kind: int, data: bytes):
        self.kind, self.data, self.heard, self.alone = kind, data, None, False

    def part(self, name: str):
        if self.heard is None:
            message = _parsed(self.data)
            heard = _dict(pick(message, "realtimeInput"))
            self.alone = isinstance(message, dict) and len(message) == 1 and len(heard) == 1
            self.heard = {k: pick(heard, k) for k in ("text", "activityStart", "activityEnd")}
        return self.heard[name]


class Refused(Exception):
    def __init__(self, why: str, by: Optional[str] = None, code: int = 1008, status: int = 402, record: bool = True, permanent: bool = False):
        super().__init__(why)
        self.by, self.code, self.status, self.record, self.permanent = by, code, status, record, permanent


class Turn:
    def __init__(self, number: int, asked_by: str, sent: List[dict], before: Dict[str, int]):
        self.number, self.asked_by, self.sent, self.before = number, asked_by, sent, before
        self.t0 = time.time()
        self.first: Optional[float] = None
        self.n: Optional[int] = None
        self.booking: Optional[str] = None
        self.booked: Optional[float] = None
        self.replaced: Optional[float] = None
        self.minute: Optional[str] = None
        self.waited = 0.0
        self.left_out = 0
        self.merged = 0
        self.extra = False
        self.done: Optional[float] = None
        self.end: Optional[str] = None
        self.usage: Optional[dict] = None
        self.reports: List[dict] = []
        self.past: List[dict] = []
        self.told, self.largest, self.answered = 0, False, False
        self.text, self.thought, self.calls, self.got = [], [], [], []
        self.sound = 0

    def cost(self, row: Optional[dict]) -> Optional[float]:
        costs = [cost_of(row, usage_of(report, self.sound)) for report in self.priced()]
        return None if None in costs else sum(costs)

    def reported(self, report: dict) -> None:
        self.told += 1
        self.largest = self.largest or bool(self.reports)
        self.reports.append(report)
        if len(self.reports) > REPORTS:
            self.reports.remove(min(self.reports, key=self._size))

    def _size(self, report: dict) -> tuple:
        usage = usage_of(report, self.sound)
        return _tells(report), usage["input"] + usage["output"]

    def priced(self) -> List[dict]:
        return [*self.past, *([max(self.reports, key=self._size)] if self.reports else [])]

    def resumed(self) -> None:
        self.answered = self.answered or bool(self.calls)
        if any(_tells(u) for u in self.reports):
            self.past, self.reports = self.priced(), []

    def count(self) -> None:
        self.usage = None
        for report in self.priced():
            self.usage = added(self.usage, usage_of(report, self.sound))

    @property
    def paid(self) -> bool:
        return any(_tells(u) for u in [*self.past, *self.reports])


class Session:
    def __init__(self, relay, h, tag: str):
        self.relay, self.h, self.tag = relay, h, tag
        self.id = uuid.uuid4().hex[:12]
        self.unit = ledgers.unit_of(tag) if relay.unit_caps else None
        self.t0 = time.time()
        self.client: Optional[ws.Peer] = None
        self.up: Optional[ws.Peer] = None
        self.model = self.asked = None
        self.setup: dict = {}
        self.row: Optional[dict] = None
        self.speaks = True
        self.accepted = False
        self.turns: deque = deque()
        self.unpaid: deque = deque()
        self.latest: Optional[Turn] = None
        self.freed = 0
        self.lost: Optional[Turn] = None
        self.inbox: deque = deque()
        self.sent: deque = deque()
        self.sent_bytes = self.left_out = 0
        self.total = dict.fromkeys(KINDS, 0)
        self.base = 0
        self.held: Optional[Dict[str, int]] = None
        self.held_at = dict.fromkeys(KINDS, 0)
        self.count = self.unreported = 0
        self.spent = 0.0
        self.texted = self.spoken = False
        self.unasked = False
        self.dialed: Optional[float] = None
        self.short = 0.0
        self.short_at: Optional[float] = None
        self.short_from: Optional[float] = None
        self.lined = False
        self.pacing: Optional[float] = None
        self.first_at: Optional[float] = None
        self.merged = 0
        self.heard = time.time()
        self.leaving: Optional[float] = None
        self.tooling: set = set()
        self.cancelled: set = set()
        self.away = False
        self.over: Optional[dict] = None
        self.parting: Optional[tuple] = None
        self.ready: set = set()

    def barred(self) -> Optional[tuple]:
        return (self._full(), "calls") if self._used_up() else self._broke()

    def _used_up(self) -> bool:
        r = self.relay
        return bool(r.max_calls) and r.answered.get(self.tag, 0) >= r.max_calls

    def _broke(self) -> Optional[tuple]:
        r = self.relay
        if r.ledger is None:
            return None
        try:
            state = r.ledger.state()
            if state["closed"] or state["left_usd"] + state["held_usd"] <= 0:
                return "the run's spending cap was reached: no further call of this run is sent", "cap"
            left = r.ledger.unit_left(self.unit) if self.unit is not None else None
        except ledgers.Unavailable as e:
            return str(e), "ledger"
        if left is not None and left <= 0:
            return "this unit's spending cap was reached: no further call of this unit is sent", "unit"
        return None

    def _full(self) -> str:
        return f"the unit's cap of {self.relay.max_calls} model calls was reached: no further call of its agent is sent"

    def _bounded(self) -> bool:
        return self.relay.ledger is not None or bool(self.relay.max_calls)

    def _open(self, data: bytes) -> None:
        message = _parsed(data, object_pairs_hook=_single)
        setup = pick(message, "setup")
        if not isinstance(setup, dict):
            raise Refused("a live session begins with its setup", code=1007, status=400)
        self._once(message)
        name = pick(setup, "model")
        self.asked = name.removeprefix("models/") if isinstance(name, str) else None
        self.setup, self.model = setup, self.relay.model or self.asked
        if not self.asked or self.asked != self.model:
            raise Refused(f"the session asked for the model {self.asked!r} and the run's model is {self.model!r}: "
                          "no session is opened", status=400)
        config = _dict(pick(setup, "generationConfig"))
        modalities = [str(m).upper() for m in _list(pick(config, "responseModalities"))]
        self.speaks = not modalities or "AUDIO" in modalities
        self.row = self.relay.prices.get(self.model)
        if self._bounded():
            detection = pick(pick(setup, "realtimeInputConfig"), "automaticActivityDetection")
            if pick(detection, "disabled") is not True:
                raise Refused("a limit on calls or spending cannot hold a session that decides itself when to answer: "
                              "its automatic activity detection must be off", status=400)
        if self.relay.ledger is not None:
            self._priced()
        self._add(setup)
        self.total["text"] += UNNAMED_TOKENS
        handle = pick(pick(setup, "sessionResumption"), "handle")
        self.base = 0 if handle else sum(self.total.values())
        if handle:
            known = self.relay.contexts.get(handle) if isinstance(handle, str) else None
            self.total = {k: self.total[k] + known[k] for k in KINDS} if known else {**self.total, "text": WINDOW}
        self._keep(message)

    def _keep(self, message: dict) -> None:
        kept = quieted(message)
        self.sent.append((len(json.dumps(kept)), kept))
        self.sent_bytes += self.sent[-1][0]
        while self.sent_bytes > KEPT and len(self.sent) > 1:
            self.sent_bytes -= self.sent.popleft()[0]
            self.left_out += 1

    def _taken(self) -> List[dict]:
        given = [m for _, m in self.sent]
        self.sent.clear()
        self.sent_bytes = 0
        return given

    def _once(self, message: dict) -> None:
        twice = _doubled(message)
        if twice:
            raise Refused(f"a message of a live session names {twice} twice, in two spellings", code=1007, status=400)
        for holder, name in ((pick(message, "setup"), "tools"), (pick(message, "toolResponse"), "functionResponses")):
            if not isinstance(pick(holder, name) or [], list):
                raise Refused(f"{name} of a live session is a list", code=1007, status=400)
        if not isinstance(pick(pick(message, "realtimeInput"), "text") or "", str):
            raise Refused("the text of a live session's input is a string", code=1007, status=400)
        stack, depth = [message], 0
        while stack:
            depth += 1
            if depth > DEEPEST:
                raise Refused("a message of a live session is nested too deep", code=1007, status=400)
            stack = [x for v in stack for x in (v.values() if isinstance(v, dict) else v) if isinstance(x, (dict, list))]

    def _priced(self) -> None:
        lacks = [k for k in ("input", "output", "audio_input", "image_input", *(["audio_output"] if self.speaks else []))
                 if not isinstance((self.row or {}).get(k), (int, float))]
        if lacks:
            raise Refused(f"no price for the model {self.model!r}: {', '.join(lacks)}; a run with a limit on spending or on tokens a "
                          "minute opens no live session it cannot price", by="price")
        other = sorted({k for t in _list(pick(self.setup, "tools")) for k in _dict(t)
                        if k not in ("functionDeclarations", "function_declarations")})
        if other:
            raise Refused(f"a run with a limit on spending or on tokens a minute cannot bound what these tools of the session cost: {', '.join(other)}", by="price")

    def _dial(self) -> None:
        from nullius.standard.calls import relay as relays
        up = self.relay.upstream
        u = urllib.parse.urlsplit(up.base)
        headers = {k: v for k, v in relays.forwarded(self.h.headers).items() if not k.lower().startswith("sec-websocket-")}
        headers[KEY_HEADER] = up.key
        secure = u.scheme == "https"
        try:
            where = re.sub(r"/v1(alpha|beta)?(/openai)?$", "", u.path.rstrip("/")) + PATH
            self.up = ws.dial(u.hostname, u.port or (443 if secure else 80), secure, where, headers, DIAL_WAIT, stopped=self.relay.stopping.is_set)
            self.dialed = time.time()
        except ws.Rejected as e:
            said = relays._clean(relays._said(e.status, e.body, self.relay.secrets), self.relay.secrets)
            self._fail(e.status if e.status >= 400 else 502, said, relays._code(e.body), relays._retry_after(e.headers))
        except Exception as e:
            if self.relay.stopping.is_set():
                self._end("relay", 1001, "")
            else:
                self._fail(502, "the relay could not reach the endpoint: " + self.relay._said(e))

    def _fail(self, status: int, why: str, code: Optional[str] = None, wait: Optional[float] = None) -> None:
        self._write(dict(self._line(time.time(), status), error=why, **({"error_code": code} if code else {}),
                         **({"retry_after": wait} if wait is not None else {})))
        self._end("provider", 1011, why)

    def run(self) -> None:
        h = self.h
        h.wfile.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                       f"Sec-WebSocket-Accept: {ws.accept(ws.key_of(h.headers))}\r\n\r\n").encode())
        h.wfile.flush()
        h.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.client = ws.Peer(h.connection, False)
        try:
            while self.over is None:
                self._wait(TICK)
                self._step()
        finally:
            self._finish()

    def _peers(self) -> list:
        return [p for p in (self.client, self.up) if p is not None and not p.gone]

    def _full_behind(self, p) -> bool:
        other = self.up if p is self.client else self.client
        return other is not None and len(other.out) > BACKLOG

    def _wait(self, most: float) -> None:
        more = {p for p in self._peers() if p.more and not self._full_behind(p)}
        with selectors.DefaultSelector() as sel:
            for p in self._peers():
                events = (0 if self._full_behind(p) or p.closed else selectors.EVENT_READ) | (selectors.EVENT_WRITE if p.out else 0)
                if events:
                    sel.register(p.sock, events, p)
            ready = dict((k.data, e) for k, e in sel.select(0 if more else most)) if sel.get_map() else {}
            if not sel.get_map():
                time.sleep(min(most, 0.05))
        self.ready = {p for p, e in ready.items() if e & selectors.EVENT_READ} | more

    def _step(self) -> None:
        for p in self._peers():
            p.flush()
        if self.up is not None and self.up in self.ready:
            for kind, data in self._read(self.up):
                self.heard = time.time()
                for key in exchange_store.secret_keys(self.relay.secrets):
                    data = data.replace(key.encode(), b"[REDACTED]") if len(key) >= KEY_LENGTH else data
                self._from_provider(data)
                if self.client is not None:
                    self.client.send(kind, data)
            if self.unasked:
                self._unasked()
        if self.over is None and self.client in self.ready:
            came = self._read(self.client)
            if self.leaving is None:
                self.inbox.extend(_Waiting(*got) for got in came)
        while self.inbox and self.over is None and self.leaving is None and not (self.up and (self.up.ended or self.up.unsent)):
            if not self._from_client(self.inbox[0].kind, self.inbox[0].data):
                if not self._merge():
                    break
                continue
            if self.inbox:
                self.inbox.popleft()
        if self.over is None and self.leaving is None and sum(len(w.data) for w in self.inbox) > WAITING:
            self._refuse(Refused(f"more than {WAITING >> 20} MB came while a turn waited", code=1009, status=413))
        if self.over is None:
            self._look()
        for p in self._peers():
            p.flush()

    def _read(self, peer) -> list:
        try:
            return peer.receive()
        except ws.ProtocolError as e:
            peer.close(e.code, str(e))
            self._end("client" if peer is self.client else "provider", e.code, str(e))
            return []

    def _look(self) -> None:
        now = time.time()
        for p in self._peers():
            if p.unsent and now - p.unsent > CLOSE_WAIT and not (p is self.up and self._full_behind(p)):
                p.lost()
        if self.client is not None and self._full_behind(self.client) and self.client.hung_up():
            self.client.lost()
        if self.pacing is not None and now - self.relay.paced_at > BEAT:
            self._mark(0)
        while self.unpaid and now - self.unpaid[0].done > USAGE_WAIT:
            self._settle(self.unpaid.popleft())
        if self.up is None:
            if self.client.ended or self.relay.stopping.is_set():
                self._end("client" if self.client.ended else "relay", 1001, "")
            elif now - self.t0 > SETUP_WAIT:
                self._refuse(Refused("no setup came", code=1008, record=False))
            return
        if self.up.ended:
            code, reason = self.up.closed or (None, "")
            self._end("provider", code, reason)
            return
        if not self.accepted and now - self.dialed > SETUP_WAIT:
            self._end("provider", 1011, f"the endpoint did not accept the setup in {SETUP_WAIT:g} s")
            return
        while self.turns and self.turns[0].extra and self.turns[0].first is None and now - max(self.heard, self.turns[0].t0) > EXTRA_WAIT:
            self._done(self.turns.popleft(), "not answered")
        if self.turns and not self.tooling and now - max(self.heard, self.turns[0].t0) > self.relay.upstream.pool.timeout:
            self._end("relay", 1011, f"the endpoint sent nothing for {self.relay.upstream.pool.timeout:g} s")
            return
        if self.up.stuck and now - self.up.stuck > self.relay.upstream.pool.timeout:
            self._end("relay", 1011, f"the endpoint read nothing for {self.relay.upstream.pool.timeout:g} s")
            return
        if self.leaving is None and (self.client.ended or self.relay.stopping.is_set()):
            self._unline()
            self.leaving = now
            self.inbox.clear()
        if self.leaving is not None and (not (self.turns or self.unpaid) or now - self.leaving > DRAIN):
            if self.parting:
                self._end("relay", *self.parting)
            else:
                self._end("client" if self.client.ended else "relay", 1001, "")

    def _from_client(self, kind: int, data: bytes) -> bool:
        try:
            if self.up is None:
                self._open(data)
                self._dial()
                if self.over is None:
                    self.up.send(kind, data)
                return True
            message = _parsed(data, object_pairs_hook=_single)
            if not isinstance(message, dict) or pick(message, "setup") is not None:
                raise Refused("a message of a live session is a JSON object, its setup only the first", code=1007, record=False)
            self._once(message)
            heard = pick(message, "realtimeInput")
            if pick(heard, "activityStart") is not None:
                self.texted = self.spoken = False
            why = self._asks(message)
            size = self._size(message)
            if why and not self._begin(why, message, size):
                return False
            loud = isinstance(heard, dict) and any(re.sub(r"_([a-z])", lambda m: m[1].upper(), k) not in _QUIET for k in heard)
            if why == "text":
                self.texted, self.spoken = True, loud
            elif loud:
                self.spoken = True
            elif why == "activity":
                self.texted, self.spoken = True, False
            if not why:
                self._grow(size)
                self._keep(message)
            if pick(heard, "activityStart") is not None or pick(message, "clientContent") is not None:
                for t in list(self.turns)[:-1 if why else None]:
                    if t.first is None and t.replaced is None:
                        t.replaced = time.time()
            answer = pick(message, "toolResponse")
            if answer is not None:
                given = {str(pick(a, "id")) for a in _list(pick(answer, "functionResponses"))}
                if self.tooling & given:
                    self.tooling -= given
                elif not given & self.cancelled:
                    self.tooling.clear()
                self.heard = max(self.heard, time.time())
                if self.turns:
                    self.turns[0].resumed()
            elif why:
                self.tooling.clear()
                self.heard = max(self.heard, time.time())
            self.up.send(kind, data)
        except Refused as e:
            self._refuse(e)
        return True

    def _asks(self, message: dict) -> Optional[str]:
        heard = pick(message, "realtimeInput")
        if pick(heard, "text"):
            return "text"
        if (self.spoken or not self.texted) and pick(heard, "activityEnd") is not None:
            return "activity"
        if pick(pick(message, "clientContent"), "turnComplete") is True:
            return "content"
        answers = _list(pick(pick(message, "toolResponse"), "functionResponses"))
        if any(str(pick(a, "scheduling") or "").upper() != "SILENT" for a in answers):
            return "tool"
        return None

    def _begin(self, why: str, message: dict, size: Dict[str, int]) -> bool:
        r = self.relay
        if r._asked():
            raise Refused("the unit was asked to stop", record=False)
        if why == "tool" and self.turns and self.turns[0].calls and self.turns[0].paid:
            self._done(self.turns.popleft(), "tool call")
        turn = Turn(self.count + 1, why, [], {k: self.total[k] + size[k] for k in KINDS})
        last = self.turns[-1] if self.turns else None
        turn.extra = self.texted if why in ("text", "activity") else (
            why == "tool" and last is not None and last.asked_by == "tool" and last.first is None)
        if self._used_up():
            raise Refused(self._full(), by="calls")
        sent = False
        try:
            sent = (r.ledger is None or (self._pace(turn) and self._book(turn))) and self._counted()
        finally:
            if not sent:
                self._unsent(turn)
        if not sent:
            return False
        turn.merged, self.merged = self.merged, 0
        self._numbered(turn)
        self._grow(size)
        turn.sent, turn.left_out, self.left_out = [*self._taken(), quieted(message)], self.left_out, 0
        if why == "tool" and self.turns and self.turns[0].calls:
            self._done(self.turns.popleft(), "tool call")
        if not turn.extra:
            for t in self.turns:
                if t.extra and t.first is None and t.replaced is None:
                    t.replaced = time.time()
        self.turns.append(turn)
        return True

    def _unsent(self, turn: Turn) -> None:
        led = self.relay.ledger
        for back in ((lambda: led.release(turn.booking)) if turn.booking else None, (lambda: led.sent(turn.minute, 0)) if turn.minute else None):
            try:
                if back is not None:
                    back()
            except ledgers.Unavailable:
                pass

    def _counted(self) -> bool:
        r = self.relay
        if r.max_calls:
            with r.lock:
                if r.answered.get(self.tag, 0) >= r.max_calls:
                    raise Refused(self._full(), by="calls")
                r.answered[self.tag] = r.answered.get(self.tag, 0) + 1
        return True

    def _numbered(self, turn: Turn) -> None:
        self.count = turn.number
        if self.relay.exchanges is not None:
            with self.relay.lock:
                turn.n = self.relay.numbered[self.tag] = self.relay.numbered.get(self.tag, 0) + 1

    def _context(self, total: Dict[str, int]) -> Dict[str, int]:
        if self.held is None:
            return dict(total)
        return {k: self.held[k] + max(0, total[k] - self.held_at[k]) for k in KINDS}

    def _bound(self, turn: Turn, usual: Optional[int], output: bool = True) -> float:
        context = self._context(turn.before)
        tokens = sum(context.values())
        row = price_list.rates(self.row, min(tokens, WINDOW))
        into = context["text"] * row["input"] + context["image"] * row["image_input"] + context["audio"] * row["audio_input"]
        if tokens > WINDOW:
            into *= WINDOW / tokens
        if not output:
            return into / 1e6
        most = _count(pick(pick(self.setup, "generationConfig"), "maxOutputTokens"))
        out = min(n for n in (usual or ledgers.OUTPUT, most, _count(row.get("max_output"))) if n)
        return (into + out * (row["audio_output"] if self.speaks else row["output"])) / 1e6

    def _pace(self, turn: Turn) -> bool:
        led = self.relay.ledger
        now = time.time()
        try:
            limit = led.paced()
            if not limit:
                return True
            tokens = min(sum(self._context(turn.before).values()), WINDOW)
            if tokens > limit:
                raise Refused(f"this turn holds about {tokens} input tokens and the provider allows {limit} a minute: it can never be sent",
                              status=400, permanent=self.base > limit)
            self.lined = True
            turn.minute, first, full = led.queue(tokens, self.id)
        except ledgers.Unavailable as e:
            raise Refused(str(e), by="ledger")
        if turn.minute is None:
            if self.pacing is None:
                self.pacing = now
                self._mark(1)
            self.first_at = (self.first_at or now) if first else None
            if first and now - self.first_at > PACE_WAIT:
                raise Refused(f"this turn was the next to go and waited {PACE_WAIT / 60:g} minutes for the provider's {limit} input tokens a "
                              "minute", status=429)
            self._shorter(now)
            if full:
                self.short_at = None
            return False
        self.first_at = None
        if self.pacing is not None:
            turn.waited = now - self.pacing
            self._unmark()
        return True

    def _shorter(self, now: float) -> None:
        if self.short_at is not None:
            self.short += now - self.short_at
            self.short_at = now

    def _unline(self) -> None:
        if self.lined:
            self.lined = False
            try:
                self.relay.ledger.leave(self.id)
            except ledgers.Unavailable:
                pass

    def _mark(self, more: int) -> None:
        from nullius import ondisk
        r, now = self.relay, time.time()
        with r.lock:
            r.pacing += more
            if r.pacing and r.paced_since is None:
                r.paced_since = now
            elif not r.pacing and r.paced_since is not None:
                r.paced, r.paced_since = r.paced + now - r.paced_since, None
            r.paced_at = now
            ondisk.write_whole(os.path.join(r.dir, PACED), json.dumps({"seconds": r.paced, "since": r.paced_since, "at": now}))

    def _unmark(self) -> None:
        if self.pacing is not None:
            self._mark(-1)
            self.pacing = None

    def _merge(self) -> bool:
        def part(i, name):
            return self.inbox[i].part(name)

        def after(i, name):
            return next((k for k in range(i + 1, len(self.inbox)) if part(k, name) is not None), None)
        first = part(0, "text")
        end = after(0, "activityEnd") if first else 0 if part(0, "activityEnd") is not None else None
        start = after(end, "activityStart") if end is not None else None
        if start is None:
            return False
        if first:
            text = after(start, "text")
            if text is None or after(text, "activityEnd") is None or after(0, "text") < end:
                return False
            if not (self.inbox[0].alone and self.inbox[text].alone and isinstance(first, str) and isinstance(part(text, "text"), str)):
                return False
            both = {"realtimeInput": {"text": first + "\n\n" + part(text, "text")}}
            self.inbox[text] = _Waiting(self.inbox[text].kind, json.dumps(both).encode())
        del self.inbox[start]
        del self.inbox[end]
        if first:
            del self.inbox[0]
        else:
            self._unline()
            self._unmark()
            self._shorter(time.time())
            self.short_at = self.short_from = self.first_at = None
        self.merged += 1
        return True

    def _book(self, turn: Turn) -> bool:
        now = time.time()
        self._shorter(now)
        try:
            booking, seen = self.relay.ledger.reserve(lambda usual: self._bound(turn, usual), self.unit, self.model,
                                                      wait=self.short < ROOM_WAIT, least=self._bound(turn, None, False))
        except ledgers.Unavailable as e:
            raise Refused(str(e), by="ledger")
        if not booking and seen["by"] == "wait":
            self._unline()
            self.short_at, self.short_from = now, self.short_from or now
            if now - self.short_from > PACE_WAIT:
                raise Refused(f"this turn waited {PACE_WAIT / 60:g} minutes for the money that calls in flight hold", by="wait")
            return False
        self.short, self.short_at, self.short_from = 0.0, None, None
        self._unline()
        if not booking:
            raise Refused(ledgers.refusal(seen, seen["amount"]), by=seen["by"])
        turn.booking, turn.booked = booking, seen["amount"]
        return True

    def _size(self, value) -> Dict[str, int]:
        out = dict.fromkeys(KINDS, 0)
        stack, chars = [value], 0
        while stack:
            v = stack.pop()
            if isinstance(v, dict):
                kind, data = pick(v, "mimeType"), v.get("data")
                if isinstance(kind, str) and isinstance(data, str):
                    if kind.startswith("audio/"):
                        out["audio"] += len(data) * 3 // 4 // AUDIO_BYTES_PER_TOKEN + 1
                    else:
                        out["image"] += IMAGE_TOKENS
                    continue
                chars += sum(len(str(k)) + 4 for k in v)
                stack.extend(v.values())
            elif isinstance(v, list):
                stack.extend(v)
            else:
                chars += len(v) if isinstance(v, str) else 4
        out["text"] = chars // 3 + 1 + len(pick(pick(value, "realtimeInput"), "text") or "") * 2 // 3
        return out

    def _grow(self, size: Dict[str, int]) -> None:
        for k in KINDS:
            self.total[k] += size[k]

    def _add(self, value) -> None:
        self._grow(self._size(value))

    def _from_provider(self, data: bytes) -> None:
        message = _parsed(data)
        if not isinstance(message, dict):
            return
        if pick(message, "setupComplete") is not None:
            self.accepted = True
        handle = pick(pick(message, "sessionResumptionUpdate"), "newHandle")
        if isinstance(handle, str) and handle:
            self.relay.contexts[handle] = self._context(self.total)
        if pick(message, "goAway") is not None:
            self.away = True
        content, usage = _dict(pick(message, "serverContent")), pick(message, "usageMetadata")
        calls = _list(pick(pick(message, "toolCall"), "functionCalls"))
        parts = _list(pick(pick(content, "modelTurn"), "parts"))
        said = pick(pick(content, "outputTranscription"), "text")
        ends, cut = pick(content, "turnComplete") is True, pick(content, "interrupted") is True
        makes = bool(calls or parts)
        about = makes or bool(said) or ends or cut
        if about and not cut:
            self._skip_replaced()
        head = self.turns[0] if self.turns else None
        if makes and head is not None and head.first is not None and (head.answered or len(self.turns) > 1 and head.paid):
            self.turns.popleft()
            self._done(head, "tool call" if head.calls else "no end")
        turn = self.turns[0] if self.turns else None
        if turn is None and makes:
            turn = Turn(self.count + 1, "provider", self._taken(), dict(self.total))
            if self.relay.max_calls:
                with self.relay.lock:
                    self.relay.answered[self.tag] = self.relay.answered.get(self.tag, 0) + 1
                    self.unasked = self.unasked or self.relay.answered[self.tag] > self.relay.max_calls
            self._numbered(turn)
            self.turns.append(turn)
        if turn is not None and about:
            turn.first = turn.first or time.time()
            turn.got.append(quieted(message))
            turn.calls += [{"name": pick(c, "name"), "arguments": json.dumps(quieted(pick(c, "args")))} for c in calls if isinstance(c, dict)]
            if isinstance(said, str):
                turn.text.append(said)
            for p in parts:
                sound = pick(pick(p, "inlineData"), "data")
                if isinstance(sound, str):
                    turn.sound += len(sound) * 3 // 4
                if isinstance(p, dict) and isinstance(p.get("text"), str):
                    (turn.thought if p.get("thought") else turn.text).append(p["text"])
            if cut:
                turn.end = "interrupted"
        if isinstance(usage, dict):
            self._paid(turn if about else None, usage, ends)
        self.tooling.update(str(pick(c, "id")) for c in calls)
        undone = {str(x) for x in _list(pick(pick(message, "toolCallCancellation"), "ids"))}
        self.tooling -= undone
        self.cancelled |= undone
        if ends:
            self.tooling.clear()
            self.cancelled.clear()
        if ends and turn is not None:
            self.turns.popleft()
            self._done(turn, turn.end or "turn complete")

    def _skip_replaced(self) -> None:
        while len(self.turns) > 1:
            head = self.turns[0]
            if head.first is not None or head.replaced is None or time.time() - head.replaced < IN_FLIGHT:
                return
            self.turns.popleft()
            self._done(head, "not answered" if head.extra and head.asked_by != "text" else "replaced")

    def _paid(self, turn: Optional[Turn], report: dict, ends: bool = False) -> None:
        if turn is None:
            head = self.turns[0] if self.turns else None
            answered = [t for t in self.unpaid if t.end != "not answered"]
            begun = [head] if head is not None and head.first is not None else []
            turn = next(iter([*answered, *begun, *self.unpaid, *self.turns]), None)
            if self.lost and _tells(report) and (turn is None or turn in self.turns and turn.first is None):
                turn = None
        usage = usage_of(report, turn.sound if turn else 0)
        if turn is None or turn.paid and turn.done is not None:
            again = not ends and not self.freed and self.latest is not None and self.latest.paid
            self.freed = max(0, self.freed - 1)
            self._late(report, usage, again)
            return
        if turn.past and not ends and _tells(report):
            self._late(report, usage, False)
            return
        turn.reported(report)
        turn.count()
        if not _tells(report):
            return
        if turn.minute:
            try:
                self.relay.ledger.sent(turn.minute, turn.usage["input"])
            except ledgers.Unavailable:
                pass
        self.held = {"image": usage["input_image"], "audio": usage["input_audio"],
                     "text": usage["input"] - usage["input_image"] - usage["input_audio"] + usage["output"]}
        self.held_at = dict(turn.before)
        if turn.paid and turn in self.unpaid:
            self.unpaid.remove(turn)
            self._settle(turn)

    def _done(self, turn: Turn, end: str) -> None:
        turn.end, turn.done = end, time.time()
        self.latest, self.lost = turn, None
        if end == "not answered":
            self._give_back()
        if not turn.paid:
            self.unpaid.append(turn)
        else:
            self._settle(turn)

    def _settle(self, turn: Turn, status: int = 200, why: Optional[str] = None, billed: bool = True, stopped: bool = False) -> None:
        turn.count()
        cost = turn.cost(self.row) if turn.paid else None
        silent = turn.end == "not answered" and not turn.paid
        if turn.paid:
            self.spent += cost or 0.0
        elif silent:
            self.freed += 1
        elif billed:
            self.unreported += 1
            if turn is self.latest:
                self.lost = turn
        else:
            self._give_back()
        led = self.relay.ledger
        if led is not None:
            try:
                if silent and turn.minute:
                    led.sent(turn.minute, 0)
                if turn.booking is None:
                    if cost is None:
                        turn.booked = self._bound(turn, led.usual(self.model))
                    led.charge(cost if cost is not None else turn.booked, self.unit, cost is not None)
                elif cost is None and (silent or not billed):
                    led.release(turn.booking)
                else:
                    whole = why is None or cost is None or cost > (turn.booked or 0)
                    led.settle(turn.booking, cost if whole else None, self.model,
                               turn.usage["output"] if turn.paid and why is None else None)
            except ledgers.Unavailable:
                pass
        self._record(turn, status, why, cost, billed, stopped)
        if turn.asked_by == "provider":
            self.unasked = True
            try:
                if led is not None and led.paced() and turn.paid:
                    led.send(turn.usage["input"], went=True)
            except ledgers.Unavailable:
                pass

    def _give_back(self) -> None:
        if self.relay.max_calls:
            with self.relay.lock:
                self.relay.answered[self.tag] -= 1

    def _unasked(self) -> None:
        self.unasked = False
        if self.over is not None or self.parting is not None:
            return
        broke = self._broke()
        if broke:
            self._refuse(Refused(broke[0], by=broke[1]))
        elif self._used_up():
            self._refuse(Refused(self._full(), by="calls", record=False))

    def _late(self, report: dict, usage: dict, again: bool) -> None:
        turn, self.lost = (self.lost, None) if _tells(report) else (None, self.lost)
        cost, again = cost_of(self.row, usage), again and turn is None
        if again:
            before, had = self.latest.usage, self.latest.cost(self.row)
            self.latest.reported(report)
            self.latest.count()
            usage = {k: max(0, self.latest.usage[k] - before[k]) for k in before}
            cost = None if cost is None else max(0.0, (self.latest.cost(self.row) or 0.0) - (had or 0.0))
        self.spent += cost or 0.0
        self.unasked = True
        if turn is not None:
            self.unreported -= 1
        if turn is None and not again and self.relay.ledger is not None:
            try:
                if self.relay.ledger.paced():
                    self.relay.ledger.send(usage["input"], went=True)
            except ledgers.Unavailable:
                pass
        if self.relay.ledger is not None and cost:
            try:
                self.relay.ledger.charge(cost, self.unit, instead=turn.booked if turn is not None else None)
            except ledgers.Unavailable:
                pass
        rec = self._line(time.time(), 200)
        rec["reply"] = {"text": "", "tool_calls": [], "usage": usage, "end": "late usage"}
        rec["live"].update(late=True, usage_reports=quieted([report]), **({"turn": turn.number} if turn is not None else {}),
                           **({"turn": self.latest.number, "reported_again": True} if again else {}))
        self._write(dict(rec, **({"cost_usd": cost, "cost_from": "estimate"} if cost is not None else {})))

    def _line(self, t0: float, status: int) -> dict:
        from nullius.standard.calls import relay as relays
        return {"t0": t0, "t1": time.time(), "path": CALL, "model": self.model, "model_asked": self.asked, "status": status,
                "request": {}, "headers": sorted(k.lower() for k in relays.forwarded(self.h.headers)), "live": {"session": self.id}}

    def _record(self, turn: Turn, status: int, why: Optional[str], cost: Optional[float], billed: bool, stopped: bool) -> None:
        from nullius.standard.calls import relay as relays
        words = [w for m in turn.sent if "setup" not in m for w in _words(m)]
        thinks = pick(pick(pick(self.setup, "generationConfig"), "thinkingConfig"), "thinkingLevel")
        whole = {"session": self.id, "model": self.model, "live": quieted(turn.sent)}
        rec = self._line(turn.t0, status)
        rec["request"] = {"n_messages": len(turn.sent), "last": [{"role": "user", "content": relays._cut("\n".join(words), 2000)}],
                          "stream": True, "reasoning_effort": thinks if isinstance(thinks, str) else None, "sha256": relays._digest(whole)}
        rec["reply"] = {"text": "".join(turn.text), "tool_calls": [dict(c, arguments=relays._cut(c["arguments"], 2000)) for c in turn.calls],
                        "usage": turn.usage, "end": turn.end}
        rec["live"].update(turn=turn.number, asked_by=turn.asked_by, usage_reports=quieted([*turn.past, *turn.reports]),
                           **({"usage_unreported": True} if billed and not turn.paid else {}),
                           **({"reports": turn.told, "priced": "the largest"} if turn.largest else {}),
                           **({"waited": round(turn.waited, 3)} if turn.waited else {}), **({"merged": turn.merged} if turn.merged else {}),
                           **({"left_out": turn.left_out} if turn.left_out else {}))
        rec["ttft"] = round(turn.first - turn.t0, 6) if turn.first is not None else None
        if cost is not None:
            rec["cost_usd"], rec["cost_from"] = cost, "estimate"
        if turn.booked is not None:
            rec["booked_usd"] = turn.booked
        if why:
            rec["error"] = why
        if stopped:
            rec["stopped"] = True
        if turn.n is not None:
            rec = {"n": turn.n, **rec}
        self._write(rec)
        if turn.n is not None:
            body = "".join("data: " + json.dumps(quieted(m)) + "\n\n" for m in turn.got).encode()
            with self.relay.response_lock:
                self.relay._save_exchange(self.tag, turn.n, turn.t0, CALL, whole, json.dumps(whole).encode(), {}, status, True, body)

    def _write(self, rec: dict) -> None:
        from nullius import ondisk
        from nullius.standard.calls import relay as relays
        folder = self.relay.dir
        with self.relay.lock:
            with open(os.path.join(folder, self.tag + ".jsonl"), "a") as f:
                f.write(json.dumps(exchange_store._cut_key(rec, exchange_store.secret_keys(self.relay.secrets))) + "\n")
            if relays.permanent(rec) and not os.path.exists(os.path.join(folder, relays.FATAL)):
                kind = relays.failure([dict(rec, stopped=False)], words=False)[0]
                why = (f"{self.tag}: the model endpoint rejected a live session (HTTP {rec['status']}, {kind}); "
                       "check the model, credentials and API support")
                if rec.get("permanent"):
                    why = f"{self.tag}: {rec['error']}, nor can any unit's first turn: raise --tokens-per-minute"
                ondisk.write_whole(os.path.join(folder, relays.FATAL), json.dumps([kind, why]))

    def _refuse(self, e: Refused) -> None:
        if e.record:
            rec = dict(self._line(time.time(), e.status), error=str(e), **({"refused": e.by} if e.by else {}), **({"permanent": True} if e.permanent else {}))
            if self.relay.exchanges is not None:
                with self.relay.lock:
                    n = self.relay.numbered[self.tag] = self.relay.numbered.get(self.tag, 0) + 1
                rec = {"n": n, **rec}
            self._write(rec)
        self.parting = (e.code, f"nullius relay: {_CODES[e.by]}: {e}" if e.by else f"nullius relay: {e}")
        if self.up is None:
            self._end("relay", *self.parting)
            return
        self._unline()
        self.client.close(*self.parting)
        self.inbox.clear()
        self.leaving = time.time()

    def _end(self, by: str, code: Optional[int], reason: str) -> None:
        if self.over is not None:
            return
        from nullius.standard.calls import relay as relays
        reason = _uncut(relays._clean(reason, self.relay.secrets), exchange_store.secret_keys(self.relay.secrets))
        waited = self.pacing is not None or self.short_from is not None
        self._unline()
        self._unmark()
        self.over = {"by": by, "code": code, "reason": reason[:300]}
        status = _status(code, reason) if by == "provider" else 502
        pending = [*self.unpaid, *self.turns]
        quiet = by == "client" or self.parting is not None or self.relay.stopping.is_set()
        failed = None
        for turn in pending:
            begun = turn.first is not None or turn.usage is not None
            known = turn.done is not None and turn in self.unpaid
            turn.end = turn.end or "cut off"
            try:
                if known:
                    self._settle(turn)
                else:
                    why = "the live session closed before the reply ended" + (f": {reason}" if reason else "")
                    self._settle(turn, status, why, billed=begun or status == 502, stopped=quiet)
            except Exception as e:
                failed = failed or e
        self.turns.clear()
        self.unpaid.clear()
        if by == "provider" and self.up is not None and not pending and status != 502:
            self._write(dict(self._line(time.time(), status), error=reason))
        elif by == "provider" and self.up is not None and not self.accepted and not pending:
            self._write(dict(self._line(time.time(), 502), error="the endpoint closed the live session before accepting its setup"))
        elif by == "provider" and waited and not pending:
            self._write(dict(self._line(time.time(), 502), error="the endpoint closed the live session while a turn waited" + (f": {reason}" if reason else "")))
        if self.client is not None:
            told = code if by != "client" and code and (code in (1000, 1001, 1002, 1003, *range(1007, 1012)) or 3000 <= code < 5000) else 1011
            self.client.close(None if self.client.closed else told, "" if self.client.closed else reason)
        if self.up is not None:
            self.up.close(1000 if self.up.closed is None else None)
        if failed is not None:
            raise failed

    def _finish(self) -> None:
        if self.over is None:
            self._end("relay", 1011, "the relay failed")
        until = time.time() + CLOSE_WAIT
        while time.time() < until and (any(p.out for p in self._peers()) or not self.client.ended):
            self._wait(TICK)
            for p in self._peers():
                p.flush()
                if p in self.ready:
                    try:
                        p.receive()
                    except ws.ProtocolError:
                        until = 0.0
        if self.up is not None:
            self.up.sock.close()
        path = os.path.join(self.relay.dir, SESSIONS)
        line = {"session": self.id, "tag": self.tag, "t0": self.t0, "t1": time.time(), "model_asked": self.asked, "model": self.model,
                "accepted": self.accepted, "turns": self.count, "usage_unreported": self.unreported, "cost_usd": self.spent,
                "going_away": self.away, "closed": self.over}
        with self.relay.lock:
            with open(path, "a") as f:
                f.write(json.dumps(line) + "\n")


def _uncut(said: str, keys) -> str:
    for key in keys:
        for n in range(len(key) - 1, 3, -1):
            if said.endswith(key[:n]):
                return said[:-n] + "[redacted]"
    return said


def answer_of(body: str) -> Optional[dict]:
    out = {"text": [], "reasoning": [], "tool_calls": []}
    lines = [_parsed(x.removeprefix("data:").strip().encode()) for x in body.splitlines() if x.startswith("data:")]
    messages = [m for m in lines if isinstance(m, dict)]
    if not messages:
        return None
    for message in messages:
        content = _dict(pick(message, "serverContent"))
        said = pick(pick(content, "outputTranscription"), "text")
        out["text"] += [said] if isinstance(said, str) else []
        for p in _list(pick(pick(content, "modelTurn"), "parts")):
            if isinstance(p, dict) and isinstance(p.get("text"), str):
                out["reasoning" if p.get("thought") else "text"].append(p["text"])
        out["tool_calls"] += [{"name": str(pick(c, "name") or ""), "arguments": json.dumps(pick(c, "args"))}
                              for c in _list(pick(pick(message, "toolCall"), "functionCalls")) if isinstance(c, dict)]
    return {**out, "text": "".join(out["text"]), "reasoning": "".join(out["reasoning"]), "abridged": len(messages) < len(lines)}


def _words(message: dict) -> List[str]:
    out, stack = [], [message]
    while stack:
        v = stack.pop()
        if isinstance(v, dict):
            out += [v["text"]] if isinstance(v.get("text"), str) else []
            stack.extend(x for x in v.values() if isinstance(x, (dict, list)))
        elif isinstance(v, list):
            stack.extend(reversed(v))
    return out


def _status(code: Optional[int], reason: str) -> int:
    if _QUOTA.search(reason):
        return 429
    if _MISSING.search(reason):
        return 404
    if code in (1007, 1008) and _CREDENTIALS.search(reason):
        return 401
    return 400 if code == 1007 else 502


def serve(relay, h) -> None:
    tag = _ROUTE.match(h.path.split("?")[0])[1]
    h.close_connection = True
    if "-" in tag or relay.key_header != KEY_HEADER:
        h.send_error(404, "no live session on this route")
        return
    if ws.key_of(h.headers) is None:
        h.send_error(400, "not a WebSocket upgrade of version 13")
        return
    if relay._asked() or relay.stopping.is_set():
        h.send_error(400, "the unit was asked to stop")
        return
    session = Session(relay, h, tag)
    barred = session.barred()
    if barred:
        number = None
        if relay.exchanges is not None:
            with relay.lock:
                number = relay.numbered[tag] = relay.numbered.get(tag, 0) + 1
        relay._refuse(h, tag, CALL, {"model": relay.model}, None, *barred, number=number)
        return
    try:
        session.run()
    except OSError:
        pass
