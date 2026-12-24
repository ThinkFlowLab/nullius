"""A run's spending cap: one small file every relay of the job books its calls in.

A capped run (``run --max-usd``) gives each of its relays - the units' own,
in this process or in their containers, and the benchmark's - the same
ledger. Before a call goes out, its relay books what the call is likely to
cost (:func:`bound`). The call is sent only while what was spent, what the
calls in flight have booked and this booking stay within the cap. The first
call that does not fit is refused and closes the ledger: every later call is
refused too, so a run stops at one point instead of letting its small calls
through.

A reply turns the booking into what the call cost (``settle``). A call the
provider answered with an error gives its booking back (``release``). One
whose cost was never known - a reply with no token count, a reply cut off -
keeps its whole booking, as ``unsettled``: it may have been billed.

What was spent is each reply's real cost. Only a call in flight is an
estimate, since its cost is known when its reply comes back: see :func:`bound`. The
model's limit alone would book a short answer at a hundred times its
cost, and a few calls at a time would fill a cap nothing had been spent
of; the largest reply so far would let one long answer do the same to
every call after it. A call that costs more than was booked for it takes
the spend past the cap by the difference, and the next call is refused.

A cap per unit (``run --max-usd-per-unit``) is kept in the same file: what
each unit spent and has in flight, beside the run's. A call that does not
fit its unit's cap is refused, and so is every later call of that unit; the
run goes on. A unit's cap covers agent and simulator calls, excluding its judge (:func:`unit_of`).

A call that lacks room only because of calls in flight is not refused: its
relay waits for them to settle (``WAIT``), since their bookings are
estimates and mostly come back. Only a call that would not fit with nothing
in flight, or that waited in vain, closes the ledger.

Before any reply from its model, a call's output is a guess (``OUTPUT``),
and no call is refused on a guess: one whose request alone fits is booked
the room there is. The calls beside it wait for its reply, and are booked
from it. A cap under one guessed call would else refuse every call with
nothing spent. Nor is a unit refused before it has spent anything: for its
first call the average is other units' replies, a guess of its own, and a
unit refused on it would count against its agent with no call sent.

The file is rewritten whole under a lock held for one read and one write
(``flock`` on a file beside it): a relay that dies
holding it lets it go.
"""
from __future__ import annotations

import contextlib
import json
import math
import os
import time
import uuid
from typing import Optional, Tuple

from nullius import ondisk, prices

OUTPUT = 4096                       # output tokens booked for a call before the run has had a reply from its model
ERROR = "SpendingCapError"          # what a unit the cap ended carries: its own outcome outside the rate, never a miss (runs.classify)
# what a unit that reached its own cap carries: an agent error, counted against the agent (runs.classify)
UNIT_ERROR = "UnitSpendingCapError"
WAIT_ERROR = "SpendingWaitError"
WAIT = 120.0                        # seconds a call waits for the calls in flight to settle before it is refused
# seconds before a read of ``state`` that failed is tried again: where a rename is not whole to a reader (a WSL
# mount of a Windows drive), a read without the lock can meet the file being replaced
AGAIN = (0.05, 0.1, 0.2, 0.4)
MINUTE = 61.0
AHEAD = 5.0
ABSENT = 10.0
_LIMITS = ("max_completion_tokens", "max_output_tokens", "max_tokens")


def _lately(now: float, then: float, most: float) -> bool:
    return -AHEAD < now - then < most


class Unavailable(Exception):
    """The ledger could not be read or written: a capped call is then not sent."""


def models(other: dict, model, judge, simulator, embed, control: bool = False) -> list:
    """Every model a run's relays may send a call to, as sent: the run's own, the judge's, the simulated
    user's (never a control's: it holds no conversation), an option's embeddings and the side models of
    ``other`` (the agent, Module or setup). What a capped run must have a price for."""
    side = [(to or name) for name, _, to in (str(m).partition("=") for m in (other.get("model") or {}).get("side_models") or ())]
    return [m for m in dict.fromkeys([model, judge, None if control else simulator, embed, *side]) if m]


def unit_of(tag: str) -> Optional[str]:
    """The unit a relay's route books for, by its tag (``run``): the unit's own calls and its simulated user's
    (``<tag>-simulator``) are the task; its judge's (``<tag>-judge``) score it and count toward no unit."""
    if tag.endswith("-judge"):
        return None
    return tag[:-len("-simulator")] if tag.endswith("-simulator") else tag


def bound(req: dict, raw: bytes, row: dict, path: str = "", seen: Optional[int] = None, output: bool = True) -> float:
    """What a call is likely to cost, in USD, at ``row`` (a price row, USD
    per million tokens), at its rates for a prompt that size (``prices.rates``). Input: the request's characters over three - its
    JSON whole, less what it carries as base64 - at the dearer of the input
    and the cache-write price. Output: ``seen``, the average reply the run
    has had from this model, or ``OUTPUT`` before any; never more than the
    limit the call names (Gemini's, in its ``generationConfig``) or the row's own. An embeddings call has none.
    ``output`` False: the request alone, which is no guess."""
    tokens = math.ceil(max(0, len(raw) - _blobs(req)) / 3)
    row = prices.rates(row, tokens)
    rate = max(row["input"], row.get("cache_write") or 0, row.get("cache_write_1h") or 0)
    out = 0
    if output and not path.split("?")[0].endswith("/embeddings"):
        config = req.get("generationConfig") or req.get("generation_config")
        said = [req.get(k) for k in _LIMITS] + ([config.get("maxOutputTokens"), config.get("max_output_tokens")] if isinstance(config, dict) else [])
        named = [x for x in said if isinstance(x, int) and not isinstance(x, bool) and x > 0]
        out = min(x for x in (named[0] if named else None, row.get("max_output"), seen or OUTPUT) if x)
    return (tokens * rate + out * row["output"]) / 1e6


def _blobs(v) -> int:
    """Characters of a request that are an encoded file, not a prompt: a
    ``data:`` address, a block's base64 ``data``, Gemini's inline ``data``."""
    if isinstance(v, str):
        return len(v) if v.startswith("data:") else 0
    if isinstance(v, list):
        return sum(_blobs(x) for x in v)
    if isinstance(v, dict):
        if (v.get("type") == "base64" or isinstance(v.get("mimeType") or v.get("mime_type"), str)) and isinstance(v.get("data"), str):
            return len(v["data"])
        return sum(_blobs(x) for x in v.values())
    return 0


class Ledger:
    def __init__(self, path: str):
        self.path = path

    @classmethod
    def create(cls, path: str, max_usd: Optional[float] = None, unit_max_usd: Optional[float] = None,
               seen: Optional[dict] = None, tokens_per_minute: Optional[int] = None) -> "Ledger":
        """``max_usd``: the run's cap, or None for a run with a cap per unit alone. ``unit_max_usd``: each unit's.
        ``seen``: the replies earlier runs of the job had from each model ([count, output tokens]), so that a later
        run's first calls are booked at their average, not guessed."""
        os.makedirs(os.path.dirname(path), exist_ok=True)
        led = cls(path)
        led._write({"max_usd": None if max_usd is None else float(max_usd),
                    "unit_max_usd": None if unit_max_usd is None else float(unit_max_usd),
                    "spent_usd": 0.0, "unsettled_usd": 0.0, "held": {}, "closed": False, "seen": dict(seen or {}), "units": {}, "of": {},
                    **({"tokens_per_minute": int(tokens_per_minute), "minute": []} if tokens_per_minute else {})})
        return led

    def replies(self) -> dict:
        """The replies this ledger has had from each model, {model: [count, output tokens]}; {} when it cannot be read."""
        try:
            return {m: list(v) for m, v in self._read()["seen"].items()}
        except (OSError, ValueError, KeyError, TypeError):
            return {}

    @contextlib.contextmanager
    def _locked(self):
        try:
            with ondisk.locked(self.path + ".lock"):
                yield self._read()
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise Unavailable(f"the spending cap's ledger could not be used: {type(e).__name__}: {e}")

    def _read(self) -> dict:
        with open(self.path, encoding="utf-8") as f:
            doc = json.load(f)
        float(doc["max_usd"] or 0), float(doc["spent_usd"]), float(doc["unsettled_usd"]), sum(doc["held"].values())
        doc["unit_max_usd"], dict(doc["seen"]), dict(doc["units"]), dict(doc["of"])     # all there, or it is no ledger
        return doc

    def _write(self, doc: dict) -> None:
        """Written whole beside the file, then renamed: a reader that takes no lock never finds half of it."""
        ondisk.write_whole(self.path, json.dumps(doc))

    def reserve(self, amount, unit: Optional[str] = None, model: Optional[str] = None, wait: bool = False,
                least: Optional[float] = None) -> Tuple[Optional[str], dict]:
        """(the booking's id, the state before it) when ``amount`` fits;
        (None, the state) when it does not, or the ledger is closed already -
        and it is closed from then on. ``unit``: the unit the call is part
        of (:func:`unit_of`): with a cap per unit, a call that does not fit
        its unit's is refused (the state says ``by: unit``) and closes that
        unit alone - the run's ledger stays open for the others. ``amount``
        may be a function of what ``model``'s replies have been on average
        (:func:`bound`): it is then read here, under the same lock, and
        the state says the ``amount`` booked. ``wait``: a call that would
        fit with nothing in flight is not refused but told to wait (``by:
        wait``), and nothing is closed. ``least``: the part of ``amount``
        that is no guess, the request's own (:func:`bound`): book available run room if the model has no replies and ``least`` fits. Apply the same rule within the unit cap if the unit has spent nothing."""
        with self._locked() as doc:
            usual = _usual(doc, model)
            if callable(amount):
                amount = amount(usual)
            guess = least is not None and usual is None       # no reply from its model yet: its output is a guess
            each = doc["unit_max_usd"] if unit is not None else None
            u = doc["units"].setdefault(unit, {"spent_usd": 0.0, "unsettled_usd": 0.0, "closed": False}) if each is not None else None
            # a unit that has spent nothing
            first = u is not None and least is not None and not u["spent_usd"] and not u["unsettled_usd"]
            for cap, count in ((each, u), (doc["max_usd"], doc)):
                room = None if cap is None else cap - count["spent_usd"] - count["unsettled_usd"]
                if (guess or (first and count is u)) and room is not None and least <= room < amount:
                    amount = room
            seen = dict(_state(doc), by="cap", amount=amount)
            if each is not None:
                flight = sum(doc["held"].get(b, 0.0) for b, w in doc["of"].items() if w == unit) + u["unsettled_usd"]
                seen["unit"] = {"max_usd": each, "spent_usd": u["spent_usd"], "held_usd": flight, "closed": u["closed"]}
                if u["closed"] or amount > each - u["spent_usd"] - flight:
                    if wait and not u["closed"] and flight > u["unsettled_usd"] and amount <= each - u["spent_usd"] - u["unsettled_usd"]:
                        return None, dict(seen, by="wait")     # only its own calls in flight are in the way
                    u["closed"] = True
                    self._write(doc)
                    return None, dict(seen, by="unit")
            if doc["closed"] or amount > seen["left_usd"]:
                if wait and not doc["closed"] and seen["held_usd"] > 0 and amount <= doc["max_usd"] - doc["spent_usd"] - doc["unsettled_usd"]:
                    return None, dict(seen, by="wait")         # only the calls in flight are in the way
                if not doc["closed"]:
                    doc["closed"] = True
                    self._write(doc)
                return None, seen
            booking = uuid.uuid4().hex[:12]
            doc["held"][booking] = amount
            if each is not None:
                doc["of"][booking] = unit
            self._write(doc)
            return booking, seen

    def settle(self, booking: str, cost: Optional[float], model: Optional[str] = None, output: Optional[int] = None) -> None:
        """The call's cost in place of its booking; None, its cost was never
        known: the whole booking is kept, as unsettled. ``output``: the
        reply's output tokens, added to what ``model`` has answered in this
        run - its next calls are booked at their average."""
        with self._locked() as doc:
            amount = doc["held"].pop(booking, None)
            if amount is None:
                return
            if model and isinstance(output, int) and not isinstance(output, bool) and output > 0:
                replies, tokens = doc["seen"].get(model) or (0, 0)
                doc["seen"][model] = [replies + 1, tokens + output]
            unit = doc["units"].get(doc["of"].pop(booking, None))
            if cost is None:
                doc["unsettled_usd"] += amount
            else:
                doc["spent_usd"] += max(0.0, float(cost))
            if unit is not None:                 # the same, on its unit's own count
                unit["unsettled_usd" if cost is None else "spent_usd"] += amount if cost is None else max(0.0, float(cost))
            self._write(doc)

    def paced(self) -> Optional[int]:
        try:
            return self._read().get("tokens_per_minute")
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise Unavailable(f"the spending cap's ledger could not be read: {type(e).__name__}: {e}")

    def send(self, tokens: int, went: bool = False) -> Optional[str]:
        with self._locked() as doc:
            now = time.time()
            kept = [m for m in doc["minute"] if _lately(now, m[0], MINUTE)]
            if not went and sum(m[2] for m in kept) + tokens > doc["tokens_per_minute"]:
                return None
            key = uuid.uuid4().hex[:12]
            doc["minute"] = [*kept, [now, key, tokens]]
            self._write(doc)
            return key

    def queue(self, tokens: int, who: str) -> Tuple[Optional[str], bool, bool]:
        with self._locked() as doc:
            now, before = time.time(), doc.get("line") or []
            line = [w for w in before if w[0] == who or _lately(now, w[1], ABSENT)]
            at = next((i for i, w in enumerate(line) if w[0] == who), len(line))
            kept = [m for m in doc["minute"] if _lately(now, m[0], MINUTE)]
            used = sum(m[2] for m in kept)
            full = used + max([tokens, *(w[2] for w in line[:at])]) > doc["tokens_per_minute"]
            if at == 0 and not full:
                key = uuid.uuid4().hex[:12]
                doc["minute"], doc["line"] = [*kept, [now, key, tokens]], [[who, now, tokens], *line[1:]]
                self._write(doc)
                return key, True, False
            if at == len(line):
                line.append([who, now, tokens])
            elif not _lately(now, line[at][1], ABSENT / 4):
                line[at] = [who, now, tokens]
            if line != before:
                doc["line"] = line
                self._write(doc)
            return None, at == 0, full

    def leave(self, who: str) -> None:
        with self._locked() as doc:
            doc["line"] = [w for w in doc.get("line") or [] if w[0] != who]
            self._write(doc)

    def sent(self, key: str, tokens: int) -> None:
        with self._locked() as doc:
            doc["minute"] = [[t, k, tokens if k == key else n] for t, k, n in doc["minute"] if tokens or k != key]
            self._write(doc)

    def charge(self, amount: float, unit: Optional[str] = None, known: bool = True, instead: Optional[float] = None) -> None:
        with self._locked() as doc:
            count = "spent_usd" if known else "unsettled_usd"
            doc[count] += max(0.0, float(amount))
            doc["unsettled_usd"] = max(0.0, doc["unsettled_usd"] - (instead or 0.0))
            if doc["unit_max_usd"] is not None and unit is not None:
                u = doc["units"].setdefault(unit, {"spent_usd": 0.0, "unsettled_usd": 0.0, "closed": False})
                u[count] += max(0.0, float(amount))
                u["unsettled_usd"] = max(0.0, u["unsettled_usd"] - (instead or 0.0))
            self._write(doc)

    def release(self, booking: str) -> None:
        """The booking given back: the provider answered with an error, or was never reached."""
        with self._locked() as doc:
            doc["of"].pop(booking, None)
            if doc["held"].pop(booking, None) is not None:
                self._write(doc)

    def reopen(self, max_usd: float) -> None:
        """A new start of what the ledger caps (a study that goes on), under
        ``max_usd``: open again, what was spent kept; a cap it replaces is
        kept in ``caps``, with what had been spent under it."""
        with self._locked() as doc:
            if doc["max_usd"] != float(max_usd):
                doc.setdefault("caps", []).append({"max_usd": doc["max_usd"], "spent_usd": doc["spent_usd"]})
            doc["max_usd"], doc["closed"] = float(max_usd), False
            self._write(doc)

    def unit_left(self, unit: str) -> Optional[float]:
        """What ``unit`` may still spend under its own cap, every try of it
        counted (``forget`` drops the count once no try follows); None
        without a cap per unit. Read without the lock."""
        try:
            doc = self._read()
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise Unavailable(f"the spending cap's ledger could not be read: {type(e).__name__}: {e}")
        each = doc.get("unit_max_usd")
        if each is None:
            return None
        u = (doc.get("units") or {}).get(unit) or {}
        return 0.0 if u.get("closed") else each - (u.get("spent_usd") or 0.0) - (u.get("unsettled_usd") or 0.0)

    def forget(self, unit: str) -> None:
        """A unit that ended, and no try of it follows: its own count goes, so the file stays the size of the units in flight."""
        with self._locked() as doc:
            if doc["units"].pop(unit, None) is not None:
                self._write(doc)

    def usual(self, model) -> Optional[int]:
        """The output tokens ``model`` has answered a call of this run with, on average; None before any. Read without the lock."""
        try:
            return _usual(self._read(), model)
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise Unavailable(f"the spending cap's ledger could not be read: {type(e).__name__}: {e}")

    def state(self) -> dict:
        """``max_usd``, ``spent_usd``, ``unsettled_usd``, ``held_usd`` (the
        calls in flight), ``left_usd`` and ``closed``, read without the lock,
        and read again after each of ``AGAIN``'s pauses while it fails."""
        for pause in (*AGAIN, None):
            try:
                return _state(self._read())
            except (OSError, ValueError, KeyError, TypeError) as e:
                if pause is None:
                    raise Unavailable(f"the spending cap's ledger could not be read: {type(e).__name__}: {e}")
                time.sleep(pause)

    def closed(self) -> bool:
        """Whether a call was refused: nothing more of the run is begun. A
        ledger that cannot be read is closed - no call it guards is sent."""
        try:
            return bool(self.state()["closed"])
        except Unavailable:
            return True


def unread(e: Exception, path: str) -> str:
    """Why the ledger at ``path`` could not be read, naming the file once: an error that names it says it already."""
    said = str(e)
    return said if path in said else f"{said} ({path})"


def _usual(doc: dict, model) -> Optional[int]:
    replies, tokens = doc["seen"].get(model) or (0, 0)
    return math.ceil(tokens / replies) if replies else None


def _state(doc: dict) -> dict:
    held = sum(doc["held"].values())
    left = float("inf") if doc["max_usd"] is None else doc["max_usd"] - doc["spent_usd"] - doc["unsettled_usd"] - held   # no cap on the run: a cap per unit alone
    return {"max_usd": doc["max_usd"], "spent_usd": doc["spent_usd"], "unsettled_usd": doc["unsettled_usd"], "held_usd": held,
            "left_usd": left, "closed": bool(doc["closed"])}


def _places(v: float) -> int:
    return min(12, max(4, 2 - math.floor(math.log10(abs(v))))) if v and math.isfinite(v) else 4


def usd(v: float, places: Optional[int] = None) -> str:
    """An amount as a person reads it: cents, and the digits past them it has, to four decimals or to its third
    figure where that is finer (0.395, 0.00202, 0.00005): a cap under a cent is not rounded to another.
    ``places``: to that many decimals instead."""
    whole, _, cents = f"{v:.{_places(v) if places is None else places}f}".rstrip("0").partition(".")
    return f"{whole}.{cents.ljust(2, '0')}"


def _together(cap: float, *amounts: float) -> list:
    """Amounts that pass ``cap`` together, printed so that they still do: all to the decimals the finest of
    them needs, and to more while their rounding hides it. 0.0118 spent and a call of 0.000157 would read as
    fitting a cap of 0.012 that 0.011849 and 0.000157 pass."""
    places = max(_places(a) for a in amounts)
    while places < 12 and sum(round(a, places) for a in amounts) <= cap < sum(amounts):
        places += 1
    return [usd(a, places) for a in amounts]


def refusal(state: dict, amount: float) -> str:
    """Why a call was not sent, as its caller and the record read it."""
    if state.get("by") == "unit":
        u = state["unit"]
        if u["closed"]:
            return (f"an earlier call of this unit did not fit its spending cap of {usd(u['max_usd'])} USD "
                    f"({usd(u['spent_usd'])} spent by the unit): no further call of this unit is sent")
        spent, held, call = _together(u["max_usd"], u["spent_usd"], u["held_usd"], amount)
        return (f"this unit's spending cap of {usd(u['max_usd'])} USD: {spent} spent by the unit"
                + (f", {held} booked by its calls in flight or never settled" if u["held_usd"] else "")
                + f", and this call is counted at {call}; it was not sent, and no further call of this unit is")
    if state["closed"]:
        return (f"an earlier call did not fit the run's spending cap of {usd(state['max_usd'])} USD "
                f"({usd(state['spent_usd'])} spent): no further call of this run is sent")
    spent, held, call = _together(state["max_usd"], state["spent_usd"], state["held_usd"] + state["unsettled_usd"], amount)
    return (f"the run's spending cap of {usd(state['max_usd'])} USD: {spent} spent"
            + (f", {held} booked by calls in flight or never settled" if state["held_usd"] + state["unsettled_usd"] else "")
            + f", and this call is counted at {call}; it was not sent, and no further call of this run is")
