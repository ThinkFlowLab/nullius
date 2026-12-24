from __future__ import annotations

import base64
import json
import os
import queue
import re
import shutil
import socket
import ssl
import struct
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

from nullius.runs import classify
from nullius.standard.calls import ledger, live, relay, websocket as ws
from nullius.standard.contract import definitions
from nullius.standard.protocols import cancellation
from nullius.standard.runner import job, pace, rerun, retries, run
from nullius.traces import calls as traced

KEY = "google-real-key"
MODEL = "gemini-4-live"
ROW = {"input": 0.75, "output": 4.5, "audio_input": 3.0, "image_input": 1.0, "audio_output": 12.0}
USAGE = {"promptTokenCount": 24000, "promptTokensDetails": [{"modality": "TEXT", "tokenCount": 20000}, {"modality": "IMAGE", "tokenCount": 4000}],
         "responseTokenCount": 150, "responseTokensDetails": [{"modality": "AUDIO", "tokenCount": 50}, {"modality": "TEXT", "tokenCount": 100}],
         "thoughtsTokenCount": 10}
COST = (20000 * 0.75 + 4000 * 1.0 + 110 * 4.5 + 50 * 12.0) / 1e6
START, END = {"realtimeInput": {"activityStart": {}}}, {"realtimeInput": {"activityEnd": {}}}
CALL = {"toolCall": {"functionCalls": [{"id": "c1", "name": "click", "args": {"app": 1}}]}}
DONE = {"serverContent": {"turnComplete": True}}


def setup(model=MODEL, **more):
    return {"setup": {"model": f"models/{model}", "generationConfig": {"responseModalities": ["AUDIO"]},
                      "realtimeInputConfig": {"automaticActivityDetection": {"disabled": True}}, **more}}


def say(text):
    return {"realtimeInput": {"text": text}}


class Google:
    def __init__(self, answer=None, refuse=None, greet=True, eager=True):
        self.answer = answer or (lambda peer, n: peer.tell(CALL, dict(DONE, usageMetadata=USAGE)))
        self.refuse, self.greet, self.eager = refuse, greet, eager
        self.heads, self.got, self.turns, self.peers = [], [], 0, []
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.base = f"http://127.0.0.1:{self.sock.getsockname()[1]}/v1beta"
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self.one, args=(conn,), daemon=True).start()

    def one(self, conn):
        head = b""
        while b"\r\n\r\n" not in head:
            head += conn.recv(4096)
        first, *lines = head.split(b"\r\n\r\n")[0].decode().split("\r\n")
        headers = {k.lower(): v.strip() for k, _, v in (x.partition(":") for x in lines)}
        self.heads.append((first, headers))
        if self.refuse:
            status, body = self.refuse
            body = json.dumps(body).encode()
            conn.sendall(f"HTTP/1.1 {status} No\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body)
            conn.close()
            return
        conn.sendall((f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                      f"Sec-WebSocket-Accept: {ws.accept(headers['sec-websocket-key'])}\r\n\r\n").encode())
        peer = Peer(ws.Peer(conn, False))
        self.peers.append(peer)
        texted = False
        while (message := peer.hear(60)) is not None:
            self.got.append(message)
            if "setup" in message and self.greet:
                peer.tell({"setupComplete": {}})
                continue
            if message == START:
                texted = False
            text = (message.get("realtimeInput") or {}).get("text")
            asked = message == END and not texted or (message.get("clientContent") or {}).get("turnComplete")
            if text and self.eager:
                texted = asked = True
            if asked:
                self.turns += 1
                self.answer(peer, self.turns)
        conn.close()

    def close(self):
        self.sock.close()


class Peer:
    def __init__(self, peer):
        self.peer, self.kept, self.lock = peer, [], threading.RLock()

    def tell(self, *messages, kind=ws.BINARY):
        for m in messages:
            with self.lock:
                self.peer.send(kind, json.dumps(m).encode())
        self.pump()

    def pump(self):
        until = time.time() + 10
        while self.peer.out and time.time() < until:
            with self.lock:
                self.peer.flush()

    def hear(self, wait=10):
        until = time.time() + wait
        while not self.kept:
            if self.peer.ended or time.time() > until:
                return None
            with self.lock:
                self.kept += [json.loads(d) for _, d in self.peer.receive()]
            self.pump()
            if not self.kept:
                time.sleep(0.005)
        return self.kept.pop(0)

    def hang_up(self, code=1000, reason=""):
        with self.lock:
            self.peer.close(code, reason)
        self.pump()

    def drop(self):
        self.peer.sock.shutdown(socket.SHUT_RDWR)
        self.peer.sock.close()


class LiveTest(unittest.TestCase):
    def google(self, *a, **kw):
        g = Google(*a, **kw)
        self.addCleanup(g.close)
        return g

    def relay(self, google, cap=None, unit=None, minute=None, **kw):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        kw.setdefault("prices", {MODEL: ROW})
        kw.setdefault("model", MODEL)
        if cap or unit or minute:
            self.ledger = ledger.Ledger.create(os.path.join(tmp, "ledger", "l.json"), cap, unit, tokens_per_minute=minute)
            kw["ledger"] = self.ledger.path
        r = relay.Relay(google.base, KEY, os.path.join(tmp, "relay"), key_header="x-goog-api-key", **kw).start()
        self.addCleanup(r.stop)
        return r

    def dial(self, r, tag="u1", **headers):
        url = live.address(r.url(tag))
        host, _, path = url.removeprefix("ws://").partition("/")
        name, _, port = host.partition(":")
        peer = Peer(ws.dial(name, int(port), False, "/" + path, {"x-goog-api-key": relay.PLACEHOLDER_KEY, **headers}, 10))
        self.addCleanup(peer.peer.sock.close)
        return peer

    def open(self, r, tag="u1", **more):
        peer = self.dial(r, tag)
        peer.tell(setup(**more), kind=ws.TEXT)
        self.assertEqual(peer.hear(), {"setupComplete": {}})
        return peer

    def ask(self, peer, text="go", ends=True):
        peer.tell(START, say(text), END, kind=ws.TEXT)
        got = []
        while ends and not any("turnComplete" in (m.get("serverContent") or {}) for m in got):
            m = peer.hear()
            self.assertIsNotNone(m, got)
            got.append(m)
        return got

    def calls(self, r, n, tag="u1"):
        until = time.time() + 10
        while len(r.calls(tag)) < n and time.time() < until:
            time.sleep(0.01)
        self.assertEqual(len(r.calls(tag)), n, r.calls(tag))
        return r.calls(tag)

    def until(self, true, most=10):
        end = time.time() + most
        while not true():
            self.assertLess(time.time(), end)
            time.sleep(0.01)

    def told(self, peer):
        while peer.hear() is not None:
            pass
        return peer.peer.closed

    def sessions(self, r):
        with open(os.path.join(r.dir, live.SESSIONS)) as f:
            return [json.loads(x) for x in f]

    def test_the_real_key_goes_only_to_google_and_each_turn_is_one_priced_call(self):
        g = self.google()
        r = self.relay(g)
        peer = self.open(r)
        self.assertEqual(self.ask(peer, "first")[0], CALL)
        self.ask(peer, "second")
        first, headers = g.heads[0]
        self.assertEqual(first, f"GET {live.PATH} HTTP/1.1")
        self.assertEqual(headers["x-goog-api-key"], KEY)
        self.assertNotIn(relay.PLACEHOLDER_KEY, json.dumps(headers))
        one, two = self.calls(r, 2)
        self.assertEqual((one["status"], one["model"], one["path"], one["reply"]["end"]), (200, MODEL, live.CALL, "turn complete"))
        self.assertEqual(one["reply"]["tool_calls"], [{"name": "click", "arguments": '{"app": 1}'}])
        self.assertEqual({k: one["reply"]["usage"][k] for k in ("input", "output", "input_image", "output_audio", "reasoning")},
                         {"input": 24000, "output": 160, "input_image": 4000, "output_audio": 50, "reasoning": 10})
        self.assertAlmostEqual(one["cost_usd"], COST)
        self.assertEqual((one["request"]["last"][0]["content"], two["request"]["last"][0]["content"]), ("first", "second"))
        self.assertEqual((one["live"]["turn"], two["live"]["turn"], one["live"]["session"]), (1, 2, two["live"]["session"]))
        peer.hang_up()
        r.stop()
        with open(os.path.join(r.dir, "u1.jsonl")) as f:
            self.assertNotIn(KEY, f.read())
        ended = self.sessions(r)[0]
        self.assertEqual((ended["accepted"], ended["turns"], ended["closed"]["by"]), (True, 2, "client"))
        self.assertAlmostEqual(ended["cost_usd"], 2 * COST)

    def test_another_model_is_refused_before_google_is_reached(self):
        g = self.google()
        r = self.relay(g)
        peer = self.dial(r)
        peer.tell(setup("gemini-live-1"), kind=ws.TEXT)
        code, reason = self.told(peer)
        self.assertEqual(code, 1008)
        self.assertIn("gemini-live-1", reason)
        self.assertEqual(g.heads, [])
        self.assertEqual(self.calls(r, 1)[0]["status"], 400)

    def test_googles_refusal_is_recorded_without_the_key(self):
        g = self.google(refuse=(403, {"error": {"code": 403, "message": f"API key {KEY} is not allowed", "status": "PERMISSION_DENIED"}}))
        r = self.relay(g)
        peer = self.dial(r)
        peer.tell(setup(), kind=ws.TEXT)
        code, reason = self.told(peer)
        self.assertEqual(code, 1011)
        self.assertNotIn(KEY, reason)
        rec = self.calls(r, 1)[0]
        self.assertEqual((rec["status"], rec["error_code"]), (403, "PERMISSION_DENIED"))
        self.assertNotIn(KEY, json.dumps(rec))
        self.assertEqual(relay.fatal(r.dir)[0], "AgentAuthenticationError")

    def test_a_setup_google_closes_on_is_the_callers_error(self):
        g = self.google(greet=False)
        r = self.relay(g, cap=5.0)
        peer = self.dial(r)
        peer.tell(setup(), kind=ws.TEXT)
        while not g.peers or not g.got:
            time.sleep(0.01)
        g.peers[0].hang_up(1007, "Request contains an invalid argument.")
        self.assertEqual(self.told(peer), (1007, "Request contains an invalid argument."))
        self.assertEqual(self.calls(r, 1)[0]["status"], 400)
        self.assertEqual(self.ledger.state()["spent_usd"], 0)

    def test_the_unit_cap_holds_through_a_reconnect(self):
        g = self.google()
        r = self.relay(g, unit=COST * 1.2)
        peer = self.open(r)
        self.ask(peer)
        self.calls(r, 1)
        peer.hang_up()
        again = self.open(r)
        self.ask(again, ends=False)
        code, reason = self.told(again)
        self.assertEqual(code, 1008)
        self.assertIn("unit_spending_cap", reason)
        self.assertEqual(g.turns, 1)
        self.assertEqual(self.calls(r, 2)[1]["refused"], "unit")
        with self.assertRaises(ws.Rejected) as shut:
            self.dial(r)
        self.assertEqual(shut.exception.status, 402)
        self.assertEqual(relay.failure(r.calls("u1"))[0], ledger.UNIT_ERROR)

    def test_the_runs_cap_closes_an_open_session(self):
        g = self.google()
        r = self.relay(g, cap=COST * 1.5)
        peer = self.open(r)
        self.ask(peer)
        self.calls(r, 1)
        self.ask(peer, ends=False)
        self.assertIn("spending_cap", self.told(peer)[1])
        self.assertEqual((g.turns, self.calls(r, 2)[1]["refused"]), (1, "cap"))
        self.assertTrue(self.ledger.closed())
        with self.assertRaises(ws.Rejected):
            self.dial(r, "u2")

    def test_the_call_cap_holds_through_a_reconnect(self):
        g = self.google()
        r = self.relay(g, max_calls=2)
        peer = self.open(r)
        self.ask(peer)
        peer.drop()
        peer = self.open(r)
        self.ask(peer)
        self.ask(peer, ends=False)
        self.assertIn("unit_call_cap", self.told(peer)[1])
        self.assertEqual(g.turns, 2)
        self.assertEqual(relay.failure(self.calls(r, 3))[0], relay.CALLS_ERROR)
        with self.assertRaises(ws.Rejected):
            self.dial(r)

    def test_a_cap_refuses_a_session_it_cannot_bound(self):
        g = self.google()
        automatic = {"realtimeInputConfig": {}}
        search = {"tools": [{"googleSearch": {}}]}
        for prices, more, by in (({MODEL: {"input": 1.0, "output": 2.0}}, {}, "price"), ({MODEL: ROW}, automatic, None), ({MODEL: ROW}, search, "price")):
            with self.subTest(more=more, by=by):
                r = self.relay(g, cap=5.0, prices=prices)
                peer = self.dial(r)
                peer.tell(setup(**more), kind=ws.TEXT)
                self.assertEqual(self.told(peer)[0], 1008)
                self.assertEqual(self.calls(r, 1)[0].get("refused"), by)
        self.assertEqual(g.heads, [])

    def test_a_reply_cut_by_the_connection_keeps_its_booking(self):
        g = self.google(lambda peer, n: (peer.tell(CALL), peer.drop()))
        r = self.relay(g, cap=5.0)
        peer = self.open(r)
        self.ask(peer, ends=False)
        self.told(peer)
        rec = self.calls(r, 1)[0]
        self.assertEqual((rec["status"], rec["reply"]["end"], rec["live"]["usage_unreported"]), (502, "cut off", True))
        state = self.ledger.state()
        self.assertEqual((state["spent_usd"], state["held_usd"]), (0, 0))
        self.assertAlmostEqual(state["unsettled_usd"], rec["booked_usd"])
        self.assertEqual(relay.failure(r.calls("u1"))[0], "NetworkConnectionError")
        self.ask(self.open(r), ends=False)

    def test_a_client_that_leaves_still_has_its_reply_counted(self):
        go = threading.Event()
        g = self.google(lambda peer, n: (peer.tell(CALL), go.wait(5), peer.tell(dict(DONE, usageMetadata=USAGE))))
        r = self.relay(g, cap=5.0)
        peer = self.open(r)
        self.ask(peer, ends=False)
        self.assertEqual(peer.hear(), CALL)
        peer.drop()
        time.sleep(0.3)
        go.set()
        self.assertEqual(self.calls(r, 1)[0]["status"], 200)
        self.assertAlmostEqual(self.ledger.state()["spent_usd"], COST)

    def test_an_interrupted_and_a_replaced_turn_are_both_accounted(self):
        def answer(peer, n):
            if n == 1:
                peer.tell(CALL)
            elif n == 2:
                peer.tell({"serverContent": {"interrupted": True}}, dict(DONE, usageMetadata=USAGE))
            else:
                time.sleep(0.4)
                peer.tell(CALL, dict(DONE, usageMetadata=USAGE))
        g = self.google(answer)
        r = self.relay(g, cap=5.0)
        peer = self.open(r)
        with mock.patch.object(live, "USAGE_WAIT", 0.1):
            self.ask(peer, "one", ends=False)
            self.assertEqual(peer.hear(), CALL)
            self.ask(peer, "two")
            self.ask(peer, "three")
            recs = self.calls(r, 3)
        self.assertEqual([c["reply"]["end"] for c in recs], ["interrupted", "turn complete", "replaced"])
        self.assertAlmostEqual(self.ledger.state()["spent_usd"], 2 * COST)
        self.assertAlmostEqual(self.ledger.state()["unsettled_usd"], recs[2]["booked_usd"])

    def test_usage_that_comes_after_the_end_belongs_to_that_turn(self):
        g = self.google(lambda peer, n: peer.tell(CALL, DONE, {"usageMetadata": USAGE}))
        r = self.relay(g, cap=5.0)
        self.ask(self.open(r))
        rec = self.calls(r, 1)[0]
        self.assertAlmostEqual(rec["cost_usd"], COST)
        self.assertAlmostEqual(self.ledger.state()["spent_usd"], COST)

    def test_usage_that_comes_before_the_reply_settles_that_turns_booking(self):
        g = self.google(lambda peer, n: peer.tell({"usageMetadata": USAGE}, CALL, DONE))
        r = self.relay(g, cap=5.0)
        self.ask(self.open(r))
        self.assertAlmostEqual(self.calls(r, 1)[0]["cost_usd"], COST)
        state = self.ledger.state()
        self.assertAlmostEqual(state["spent_usd"], COST)
        self.assertEqual((state["held_usd"], state["unsettled_usd"]), (0, 0))

    def test_usage_of_an_ended_turn_is_not_the_next_ones(self):
        more = dict(USAGE, promptTokenCount=30000)

        def answer(peer, n):
            if n == 1:
                peer.tell(CALL, DONE)
            else:
                peer.tell(CALL, {"usageMetadata": USAGE}, dict(DONE, usageMetadata=more))
        r = self.relay(self.google(answer), cap=5.0)
        peer = self.open(r)
        self.ask(peer)
        self.ask(peer)
        self.assertEqual([c["reply"]["usage"]["input"] for c in self.calls(r, 2)], [24000, 30000])

    def test_an_empty_usage_leaves_the_cost_unknown_and_the_booking_kept(self):
        for said in ({}, {"promptTokenCount": 24000}, {"responseTokenCount": 10}):
            with self.subTest(said=said), mock.patch.object(live, "USAGE_WAIT", 0.1):
                r = self.relay(self.google(lambda peer, n, said=said: peer.tell(CALL, dict(DONE, usageMetadata=said))), cap=5.0)
                self.ask(self.open(r))
                rec = self.calls(r, 1)[0]
                self.assertTrue(rec["live"]["usage_unreported"])
                self.assertNotIn("cost_usd", rec)
                self.assertAlmostEqual(self.ledger.state()["unsettled_usd"], rec["booked_usd"])

    def test_two_sessions_at_once_share_the_call_cap(self):
        g = self.google()
        r = self.relay(g, cap=5.0, max_calls=1)
        real = ledger.Ledger.reserve

        def slow(*a, **kw):
            time.sleep(0.3)
            return real(*a, **kw)
        one, two = self.open(r), self.open(r)
        with mock.patch.object(ledger.Ledger, "reserve", slow):
            self.ask(one, ends=False)
            self.ask(two, ends=False)
            self.calls(r, 2)
        self.assertEqual(g.turns, 1)
        self.assertEqual(sorted(c["status"] for c in r.calls("u1")), [200, 402])

    def test_a_turn_that_waits_for_money_holds_no_minute(self):
        r = self.relay(self.google(), cap=COST * 1.5, minute=40000)
        held, _ = self.ledger.reserve(COST * 1.4)
        peer = self.open(r)
        self.ask(peer, ends=False)
        time.sleep(0.5)
        self.until(lambda: json.load(open(self.ledger.path))["minute"] == [], 3)
        self.ledger.release(held)
        self.assertEqual(self.calls(r, 1)[0]["status"], 200)
        with open(self.ledger.path) as f:
            minute = json.load(f)["minute"]
        self.assertEqual([m[2] for m in minute], [24000])

    def test_waits_of_two_sessions_at_once_count_as_one_stretch(self):
        r = self.relay(self.google())
        a, b = (live.Session(r, None, "u1") for _ in range(2))
        now = [100.0]
        with mock.patch.object(live.time, "time", lambda: now[0]):
            for at, session, more in ((100, a, 1), (105, b, 1), (110, a, -1), (115, None, 0), (120, b, -1), (130, None, 0)):
                now[0] = float(at)
                if session is not None:
                    session._mark(more)
                self.assertEqual(live.paced(r.dir), min(at, 120) - 100)

    def test_the_booking_follows_the_context_google_counted(self):
        g = self.google()
        r = self.relay(g, cap=5.0)
        peer = self.open(r)
        self.ask(peer)
        self.calls(r, 1)
        self.ask(peer, "x" * 3000)
        booked = self.calls(r, 2)[1]["booked_usd"]
        low = (20160 * 0.75 + 4000) / 1e6
        self.assertGreater(booked, low)
        self.assertLess(booked, low + 0.012)

    def test_a_turn_over_the_minutes_tokens_waits_and_the_repeated_question_is_one_turn(self):
        g = self.google()
        with mock.patch.object(ledger, "MINUTE", 1.5):
            r = self.relay(g, minute=40000)
            peer = self.open(r)
            self.ask(peer, "one")
            peer.tell(START, say("two"), END, START, say("two again"), END, kind=ws.TEXT)
            began = time.time()
            while "turnComplete" not in (peer.hear().get("serverContent") or {}):
                pass
            self.assertGreater(time.time() - began, 0.8)
            one, two = self.calls(r, 2)
        self.assertEqual(g.turns, 2)
        self.assertEqual(two["request"]["last"][0]["content"], "two\n\ntwo again")
        self.assertEqual(two["live"]["merged"], 1)
        self.assertGreater(two["live"]["waited"], 0.8)
        self.assertAlmostEqual(live.paced(r.dir), two["live"]["waited"], delta=0.1)
        self.assertNotIn("waited", one["live"])

    def test_a_turn_no_minute_allows_is_refused(self):
        g = self.google()
        r = self.relay(g, minute=5000)
        peer = self.open(r)
        self.ask(peer, ends=False)
        self.assertIn("never be sent", self.told(peer)[1])
        self.assertEqual(g.turns, 0)
        with open(os.path.join(r.dir, relay.FATAL)) as f:
            kind, why = json.load(f)
        self.assertIn("raise --tokens-per-minute", why)

    def test_a_long_first_turn_ends_its_unit_and_not_the_run(self):
        g = self.google()
        r = self.relay(g, minute=30000)
        self.ask(self.open(r))
        self.calls(r, 1)
        for tag in ("u1", "u2"):
            with self.subTest(tag=tag):
                peer = self.open(r, tag)
                peer.tell(START, say("x" * 80000), END, kind=ws.TEXT)
                self.assertIn("never be sent", self.told(peer)[1])
                self.assertFalse(os.path.exists(os.path.join(r.dir, relay.FATAL)))
        self.assertNotIn("permanent", r.calls("u2")[0])

    def test_a_context_that_outgrows_the_minute_ends_its_unit_and_not_the_run(self):
        for handle in (False, True):
            with self.subTest(handle=handle):
                g = self.google(lambda peer, n: peer.tell(CALL, dict(DONE, usageMetadata=dict(USAGE, promptTokenCount=29000))))
                r = self.relay(g, minute=30000)
                if handle:
                    peer = self.open(r, sessionResumption={"handle": "of another run"})
                else:
                    peer = self.open(r)
                    self.ask(peer)
                    peer.tell(say("x" * 20000), kind=ws.TEXT)
                peer.tell(START, say("more"), END, kind=ws.TEXT)
                self.assertIn("never be sent", self.told(peer)[1])
                self.assertFalse(os.path.exists(os.path.join(r.dir, relay.FATAL)))

    def test_a_turn_that_waits_takes_no_call_of_the_units(self):
        r = self.relay(self.google(), minute=30000, max_calls=2)
        self.ask(self.open(r))
        self.calls(r, 1)
        waits = self.open(r)
        self.ask(waits, ends=False)
        self.until(lambda: json.load(open(self.ledger.path)).get("line"))
        until = time.time() + 1.5
        while time.time() < until:
            self.assertEqual(r.answered["u1"], 1)

    def test_a_call_too_many_after_the_wait_gives_its_money_and_minute_back(self):
        g = self.google()
        r = self.relay(g, cap=5.0, minute=500000, max_calls=1)
        real = live.Session._book

        def book(session, turn):
            got = real(session, turn)
            r.answered["u1"] = 1
            return got
        peer = self.open(r)
        with mock.patch.object(live.Session, "_book", book):
            self.ask(peer, ends=False)
            self.assertIn("unit_call_cap", self.told(peer)[1])
        self.assertEqual((g.turns, r.answered["u1"]), (0, 1))
        with open(self.ledger.path) as f:
            kept = json.load(f)
        self.assertEqual((kept["held"], kept["minute"], kept["line"], kept["unsettled_usd"]), ({}, [], [], 0))

    def test_waits_that_end_leave_nothing_behind_for_the_next(self):
        r = self.relay(self.google(), cap=1.0)
        peer = self.open(r)
        with mock.patch.object(live, "ROOM_WAIT", 1.5):
            for n in (1, 2):
                held, _ = self.ledger.reserve(self.ledger.state()["left_usd"] - 0.001)
                self.ask(peer, ends=False)
                time.sleep(1.0)
                self.ledger.release(held)
                self.calls(r, n)
                while peer.hear(0.2):
                    pass
        self.assertFalse(self.ledger.closed())
        self.assertEqual([c["status"] for c in r.calls("u1")], [200, 200])
        r = self.relay(self.google(), minute=30000)
        self.ledger.send(30000, went=True)
        peer = self.open(r)
        self.ask(peer, ends=False)
        self.until(lambda: r.pacing)
        peer.drop()
        self.until(lambda: os.path.exists(os.path.join(r.dir, live.SESSIONS)))
        self.assertEqual((r.pacing, r.paced_since), (0, None))

    def test_stopping_the_relay_closes_an_idle_session_at_once(self):
        g = self.google()
        r = self.relay(g)
        peer = self.open(r)
        self.ask(peer)
        began = time.time()
        threading.Thread(target=r.stop).start()
        self.assertEqual(self.told(peer)[0], 1001)
        self.assertLess(time.time() - began, 3)

    def test_a_guards_stop_sends_no_further_turn(self):
        g = self.google()
        r = self.relay(g)
        peer = self.open(r)
        with open(os.path.join(r.dir, relay.STOP), "w") as f:
            f.write("done\n")
        self.ask(peer, ends=False)
        self.assertIn("asked to stop", self.told(peer)[1])
        self.assertEqual((g.turns, r.calls("u1")), (0, []))

    def test_exchanges_keep_the_turn_and_not_its_audio(self):
        sound = base64.b64encode(b"\1\2" * 600).decode()
        spoken = {"serverContent": {"modelTurn": {"parts": [{"inlineData": {"mimeType": "audio/pcm", "data": sound}}]},
                                    "outputTranscription": {"text": "hello"}}}
        g = self.google(lambda peer, n: peer.tell(spoken, dict(DONE, usageMetadata=dict(USAGE, responseTokensDetails=[]))))
        r = self.relay(g, exchanges="whole")
        peer = self.open(r)
        self.assertEqual(self.ask(peer)[0], spoken)
        rec = self.calls(r, 1)[0]
        self.assertEqual((rec["n"], rec["reply"]["text"], rec["reply"]["usage"]["output_audio"]), (1, "hello", 1))
        r.flush_exchanges()
        with open(os.path.join(r.dir, "exchanges", "u1.jsonl")) as f:
            kept = f.read()
        self.assertIn("hello", kept)
        self.assertNotIn(sound, kept)

    def test_a_server_that_answers_at_the_activitys_end_is_metered_the_same(self):
        g = self.google(eager=False)
        r = self.relay(g, cap=5.0)
        peer = self.open(r)
        self.ask(peer)
        self.ask(peer)
        self.assertEqual([c["live"]["asked_by"] for c in self.calls(r, 2)], ["text", "text"])
        self.assertAlmostEqual(self.ledger.state()["spent_usd"], 2 * COST)

    def test_nothing_of_a_turn_that_waits_reaches_google(self):
        g = self.google()
        r = self.relay(g, minute=40000)
        peer = self.open(r)
        self.ask(peer, "one")
        before = len(g.got)
        self.ask(peer, "two", ends=False)
        time.sleep(1)
        self.assertEqual((g.got[before:], g.turns), ([START], 1))

    def test_every_text_of_an_activity_is_booked_and_waits(self):
        g = self.google()
        r = self.relay(g, unit=COST * 2.2)
        peer = self.open(r)
        self.ask(peer, "a")
        peer.tell(say("b"), say("c"), say("d"), kind=ws.TEXT)
        self.assertIn("unit_spending_cap", self.told(peer)[1])
        self.assertLessEqual(g.turns, 2)
        self.assertNotIn("provider", [(c.get("live") or {}).get("asked_by") for c in r.calls("u1")])
        g = self.google()
        r = self.relay(g, minute=40000)
        peer = self.open(r)
        self.ask(peer, "a")
        peer.tell(say("b"), say("c"), kind=ws.TEXT)
        time.sleep(0.6)
        self.assertEqual(g.turns, 1)
        g = self.google()
        r = self.relay(g, max_calls=2)
        peer = self.open(r)
        self.ask(peer, "a")
        peer.tell(say("b"), say("c"), kind=ws.TEXT)
        self.assertIn("unit_call_cap", self.told(peer)[1])
        self.assertEqual(g.turns, 2)

    def test_speech_after_a_text_is_a_question_of_its_own(self):
        g = self.google()
        r = self.relay(g)
        peer = self.open(r)
        sound = {"realtimeInput": {"audio": {"data": base64.b64encode(b"\0" * 3200).decode(), "mimeType": "audio/pcm"}}}
        peer.tell(START, say("a"), sound, END, kind=ws.TEXT)
        self.assertEqual(self.calls(r, 1)[0]["live"]["asked_by"], "text")
        with mock.patch.object(live, "EXTRA_WAIT", 0.2), mock.patch.object(live, "USAGE_WAIT", 0.1):
            two = self.calls(r, 2)[1]
        self.assertEqual((two["live"]["asked_by"], two["reply"]["end"]), ("activity", "not answered"))
        self.ask(peer, "still open")

    def test_a_field_named_in_two_spellings_is_refused(self):
        g = self.google()
        r = self.relay(g, cap=5.0)
        peer = self.open(r)
        peer.tell(START, {"realtimeInput": None, "realtime_input": {"text": "go"}}, kind=ws.TEXT)
        self.assertEqual(self.told(peer)[0], 1007)
        self.assertEqual(g.turns, 0)
        peer = self.open(r)
        peer.tell({"toolResponse": {"functionResponses": [{"id": "c1", "name": "x", "scheduling": "SILENT",
                                                           "response": {"app_name": 1, "appName": 2}}]}}, kind=ws.TEXT)
        self.ask(peer)

    def test_replies_no_one_asked_for_meet_the_runs_cap(self):
        g = self.google(lambda peer, n: peer.tell(*[CALL, dict(DONE, usageMetadata=USAGE)] * 5))
        r = self.relay(g, cap=COST * 2.5)
        peer = self.open(r)
        self.ask(peer, ends=False)
        self.assertIn("spending_cap", self.told(peer)[1])
        with self.assertRaises(ws.Rejected):
            self.dial(r, "u2")

    def test_a_reply_no_one_asked_for_is_not_the_agents_call_too_many(self):
        g = self.google(lambda peer, n: peer.tell(*[CALL, dict(DONE, usageMetadata=USAGE)] * 2))
        r = self.relay(g, max_calls=2)
        peer = self.open(r)
        self.assertEqual(len(self.ask(peer)), 2)
        self.assertEqual([peer.hear() is not None for _ in range(2)], [True, True])
        self.assertIn("unit_call_cap", self.told(peer)[1])
        self.assertNotIn("calls", [c.get("refused") for c in self.calls(r, 2)])

    def test_unasked_replies_past_the_call_cap_still_stop(self):
        for cap in ({"cap": 0.05}, {"unit": 0.05}, {}):
            with self.subTest(cap=cap):
                go = threading.Event()

                def answer(peer, n):
                    for _ in range(20):
                        peer.tell(CALL, dict(DONE, usageMetadata=USAGE))
                        go.wait(0.05)
                r = self.relay(self.google(answer), max_calls=1, **cap)
                peer = self.open(r)
                self.ask(peer, ends=False)
                self.told(peer)
                self.assertLess(sum(c.get("cost_usd") or 0 for c in r.calls("u1")), 4 * COST)

    def test_a_field_the_relay_does_not_know_books_the_end_of_the_activity(self):
        g = self.google()
        r = self.relay(g, max_calls=1)
        peer = self.open(r)
        chunk = {"realtimeInput": {"mediaChunks": [{"data": "AAAA", "mimeType": "audio/pcm"}]}}
        peer.tell(START, say("a"), chunk, END, kind=ws.TEXT)
        self.assertIn("unit_call_cap", self.told(peer)[1])
        self.assertNotIn(END, g.got)

    def test_a_turn_without_an_answer_is_no_call_and_takes_no_other_turns_reply(self):
        g = self.google()
        r = self.relay(g, max_calls=4)
        peer = self.open(r)
        sound = {"realtimeInput": {"audio": {"data": "AAAA", "mimeType": "audio/pcm"}}}
        back = {"toolResponse": {"functionResponses": [{"id": "c1", "name": "click", "response": {"result": "ok"}}]}}
        g.answer = lambda peer, n: peer.tell(CALL, dict(DONE, usageMetadata=USAGE))
        peer.tell(START, say("a"), sound, END, kind=ws.TEXT)
        self.calls(r, 1)
        time.sleep(0.1)
        with mock.patch.object(live, "USAGE_WAIT", 0.1):
            peer.tell(back, kind=ws.TEXT)
            time.sleep(0.4)
            g.peers[0].tell(CALL, dict(DONE, usageMetadata=USAGE))
            recs = self.calls(r, 3)
        self.assertEqual(sorted((c["live"]["asked_by"], c["reply"]["end"]) for c in recs),
                         [("activity", "not answered"), ("text", "turn complete"), ("tool", "turn complete")])
        peer = self.open(r, tag="u2")
        with mock.patch.object(live, "EXTRA_WAIT", 0.2), mock.patch.object(live, "USAGE_WAIT", 0.1):
            peer.tell(START, say("a"), sound, END, kind=ws.TEXT)
            self.calls(r, 2, tag="u2")
        self.assertEqual(r.answered["u2"], 1)

    def test_replies_inside_a_turn_that_never_ends_meet_every_cap(self):
        silent = {"toolResponse": {"functionResponses": [{"id": "c1", "name": "click", "scheduling": "SILENT", "response": {"result": "ok"}}]}}
        paid = dict(CALL, usageMetadata=USAGE)
        for more, caps, why in ((paid, {"cap": 3.2 * COST}, "spending_cap"), (paid, {"unit": 3.2 * COST}, "unit_spending_cap"),
                                (paid, {"max_calls": 4}, "unit_call_cap"), ({"usageMetadata": USAGE}, {"cap": 3.2 * COST}, "spending_cap")):
            with self.subTest(caps=caps, more=list(more)):
                g = self.google(lambda peer, n: peer.tell(paid))
                r = self.relay(g, **caps)
                peer = self.open(r)
                self.ask(peer, ends=False)
                for _ in range(20):
                    if peer.hear() is None or r.calls("u1") and peer.peer.closed:
                        break
                    peer.tell(silent, kind=ws.TEXT)
                    try:
                        g.peers[0].tell(more)
                    except OSError:
                        break
                began = time.time()
                self.assertIn(why, self.told(peer)[1])
                self.assertLess(time.time() - began, 8)
                spent = sum(c.get("cost_usd") or 0 for c in r.calls("u1"))
                self.assertGreater(spent, 2.9 * COST)
                self.assertLessEqual(spent, 5.1 * COST)

    def test_an_answer_after_a_turn_with_no_end_goes_to_the_next_question(self):
        g = self.google(lambda peer, n: peer.tell(dict(CALL, usageMetadata=USAGE)))
        r = self.relay(g, cap=5.0)
        peer = self.open(r)
        for _ in range(3):
            self.ask(peer, ends=False)
            self.assertIn("toolCall", peer.hear())
        peer.hang_up()
        recs = self.calls(r, 3)
        self.assertEqual([c["live"]["asked_by"] for c in recs], ["text"] * 3)
        self.assertEqual([c["reply"]["end"] for c in recs], ["tool call", "tool call", "cut off"])
        self.assertAlmostEqual(self.ledger.state()["spent_usd"], 2 * COST)
        self.assertAlmostEqual(self.ledger.state()["unsettled_usd"], recs[2]["booked_usd"])

    def test_texts_google_answers_slowly_give_no_call_back(self):
        go = threading.Event()
        g = self.google(lambda peer, n: go.wait(0.4) or peer.tell(CALL, dict(DONE, usageMetadata=USAGE)))
        r = self.relay(g, max_calls=4)
        peer = self.open(r)
        peer.tell(START, say("a"), say("b"), say("c"), END, START, say("d"), END, kind=ws.TEXT)
        for _ in range(4):
            time.sleep(0.4)
            peer.tell(START, say("more"), END, kind=ws.TEXT)
        self.told(peer)
        self.assertLessEqual(g.turns, 4)

    def test_sound_in_the_message_of_a_text_books_the_end(self):
        g = self.google()
        r = self.relay(g, max_calls=1)
        peer = self.open(r)
        peer.tell(START, {"realtimeInput": {"text": "a", "audio": {"data": "AAAA", "mimeType": "audio/pcm"}}}, END, kind=ws.TEXT)
        self.assertIn("unit_call_cap", self.told(peer)[1])

    def test_a_list_given_as_an_object_is_refused(self):
        g = self.google()
        r = self.relay(g, cap=5.0)
        peer = self.dial(r)
        peer.tell(setup(tools={"googleSearch": {}}), kind=ws.TEXT)
        self.assertEqual(self.told(peer)[0], 1007)
        peer = self.open(r)
        peer.tell({"toolResponse": {"functionResponses": {"id": "c1", "name": "x", "response": {}}}}, kind=ws.TEXT)
        self.assertEqual(self.told(peer)[0], 1007)

    def test_a_field_named_twice_is_refused(self):
        g = self.google()
        r = self.relay(g)
        peer = self.open(r)
        peer.peer.send(ws.TEXT, b'{"realtimeInput": {"text": "go"}, "realtimeInput": {}}')
        peer.pump()
        self.assertEqual(self.told(peer)[0], 1007)
        self.assertEqual(g.turns, 0)

    def test_a_reply_without_a_report_has_no_price_and_its_booking_counts_toward_the_cap(self):
        sound = {"serverContent": {"modelTurn": {"parts": [{"inlineData": {"mimeType": "audio/pcm", "data": "A" * 40_000}}]}}}
        words = {"serverContent": {"outputTranscription": {"text": "hello"}}}
        for said in ([sound, DONE], [words, DONE], [CALL, DONE]):
            with self.subTest(said=list(said[0])), mock.patch.object(live, "USAGE_WAIT", 0.1), mock.patch.object(live, "ROOM_WAIT", 0.3):
                r = self.relay(self.google(lambda peer, n: peer.tell(*said)), cap=0.1)
                peer = self.open(r)
                self.ask(peer)
                rec = self.calls(r, 1)[0]
                self.assertNotIn("cost_usd", rec)
                self.assertTrue(rec["live"]["usage_unreported"])
                self.assertIsNone(rec["reply"]["usage"])
                self.assertGreater(rec["booked_usd"], 0.05)
                state = self.ledger.state()
                self.assertEqual((state["spent_usd"], state["held_usd"]), (0, 0))
                self.assertAlmostEqual(state["unsettled_usd"], rec["booked_usd"])
                self.assertIsNone(job._usage_total([rec])["cost"])
                self.ask(peer, "again")
                self.assertAlmostEqual(self.calls(r, 2)[1]["booked_usd"], 0.1 - rec["booked_usd"])
                self.ask(peer, "and again", ends=False)
                self.assertIn("spending_cap", self.told(peer)[1])

    def test_a_second_report_of_a_paid_turn_takes_no_other_turns_booking(self):
        def answer(peer, n):
            peer.tell(CALL, DONE) if n == 1 else peer.tell(CALL, dict(DONE, usageMetadata=USAGE), {"usageMetadata": USAGE})
        r = self.relay(self.google(answer), cap=5.0)
        peer = self.open(r)
        with mock.patch.object(live, "USAGE_WAIT", 0.1):
            self.ask(peer)
            booked = self.calls(r, 1)[0]["booked_usd"]
            self.ask(peer)
            again = self.calls(r, 3)[2]
        self.assertEqual((again["live"]["turn"], again["live"]["reported_again"], again["cost_usd"]), (2, True, 0))
        self.assertEqual(sum(again["reply"]["usage"].values()), 0)
        self.assertAlmostEqual(self.ledger.state()["unsettled_usd"], booked)
        self.assertAlmostEqual(self.ledger.state()["spent_usd"], COST)

    def test_two_questions_in_one_keep_the_picture_before_the_words(self):
        g = self.google()
        with mock.patch.object(ledger, "MINUTE", 1.5):
            r = self.relay(g, minute=40000)
            peer = self.open(r)
            self.ask(peer, "one")
            before = len(g.got)
            video = {"realtimeInput": {"video": {"data": "AAAA", "mimeType": "image/jpeg"}}}
            peer.tell(START, say("two"), END, START, video, say("new"), END, kind=ws.TEXT)
            self.calls(r, 2)
        sent = [m for m in g.got[before:] if m != END]
        self.assertEqual(sent, [START, video, say("two\n\nnew")])

    def test_waiting_for_the_minute_is_not_waiting_for_money(self):
        r = self.relay(self.google(), cap=COST * 1.5, minute=40000)
        held, _ = self.ledger.reserve(COST * 1.4)
        peer = self.open(r)
        with mock.patch.object(live, "ROOM_WAIT", 1.0), mock.patch.object(ledger, "MINUTE", 1.8):
            self.ask(peer, ends=False)
            time.sleep(0.4)
            self.ledger.send(39000)
            time.sleep(2.0)
            self.assertFalse(self.ledger.closed())
            self.ledger.release(held)
            self.assertEqual(self.calls(r, 1)[0]["status"], 200)

    def test_an_answer_to_a_tool_does_not_wait_for_the_money_of_its_own_call(self):
        def answer(peer, n):
            peer.tell(dict(CALL, usageMetadata=USAGE))
        r = self.relay(self.google(answer), cap=COST * 2.6)
        peer = self.open(r)
        self.ask(peer, ends=False)
        self.assertIn("toolCall", peer.hear())
        began = time.time()
        peer.tell({"toolResponse": {"functionResponses": [{"id": "c1", "name": "click", "response": {"result": "ok"}}]}}, kind=ws.TEXT)
        self.assertEqual(self.calls(r, 1)[0]["reply"]["end"], "tool call")
        self.assertLess(time.time() - began, 3)
        self.assertFalse(self.ledger.closed())

    def test_usage_that_comes_very_late_takes_the_place_of_the_booking(self):
        go = threading.Event()
        g = self.google(lambda peer, n: (peer.tell(CALL, DONE), go.wait(5), peer.tell({"usageMetadata": USAGE})))
        r = self.relay(g, cap=5.0, unit=4.0)
        with mock.patch.object(live, "USAGE_WAIT", 0.1):
            self.ask(self.open(r))
            self.calls(r, 1)
            self.assertGreater(self.ledger.state()["unsettled_usd"], 0)
            go.set()
            late = self.calls(r, 2)[1]
        self.assertEqual((late["live"]["late"], late["live"]["turn"]), (True, 1))
        state = self.ledger.state()
        self.assertAlmostEqual(state["spent_usd"], COST)
        self.assertAlmostEqual(state["unsettled_usd"], 0)
        self.assertAlmostEqual(self.ledger.unit_left("u1"), 4.0 - COST)

    def test_an_empty_usage_leaves_the_minutes_estimate(self):
        g = self.google(lambda peer, n: peer.tell(CALL, {"usageMetadata": {}}, dict(DONE, usageMetadata=USAGE)))
        r = self.relay(g, minute=40000)
        self.ask(self.open(r))
        self.calls(r, 1)
        with open(self.ledger.path) as f:
            self.assertEqual([m[2] for m in json.load(f)["minute"]], [24000])

    def test_a_resumed_session_starts_from_the_context_of_its_handle(self):
        def answer(peer, n):
            peer.tell(CALL, dict(DONE, usageMetadata=USAGE), {"sessionResumptionUpdate": {"newHandle": f"h{n}", "resumable": True}})
        g = self.google(answer)
        r = self.relay(g, cap=5.0, minute=100000)
        peer = self.open(r)
        self.ask(peer)
        self.assertIn("sessionResumptionUpdate", peer.hear())
        peer.hang_up()
        self.ask(self.open(r, sessionResumption={"handle": "h1"}))
        booked = self.calls(r, 2)[1]["booked_usd"]
        self.assertGreater(booked, (20160 * 0.75 + 4000) / 1e6)
        self.assertLess(booked, 0.05)
        peer = self.open(r, sessionResumption={"handle": "of another run"})
        self.ask(peer, ends=False)
        self.assertIn("never be sent", self.told(peer)[1])

    def test_a_turn_google_refuses_is_no_call_of_the_agents(self):
        g = self.google(lambda peer, n: peer.hang_up(1011, "quota exceeded") if n < 3 else peer.tell(CALL, dict(DONE, usageMetadata=USAGE)))
        r = self.relay(g, max_calls=1)
        for _ in range(2):
            peer = self.open(r)
            self.ask(peer, ends=False)
            self.told(peer)
        self.ask(self.open(r))
        self.assertEqual([c["status"] for c in self.calls(r, 3)], [429, 429, 200])

    def test_a_setup_that_is_never_accepted_ends_the_session(self):
        g = self.google(greet=False)
        with mock.patch.object(live, "SETUP_WAIT", 0.3):
            r = self.relay(g)
            peer = self.dial(r)
            peer.tell(setup(), kind=ws.TEXT)
            self.assertIn("did not accept the setup", self.told(peer)[1])

    def test_replies_no_one_asked_for_still_meet_the_cap(self):
        g = self.google(lambda peer, n: peer.tell(*[CALL, dict(DONE, usageMetadata=USAGE)] * 5))
        r = self.relay(g, unit=COST * 2.5)
        peer = self.open(r)
        self.ask(peer, ends=False)
        self.assertIn("unit_spending_cap", self.told(peer)[1])
        self.assertIn("unit", [c.get("refused") for c in r.calls("u1")])

    def test_large_messages_and_pings_pass(self):
        g = self.google()
        r = self.relay(g)
        peer = self.open(r)
        picture = base64.b64encode(os.urandom(400_000)).decode()
        peer.peer.send(ws.PING, b"here")
        peer.tell(START, {"realtimeInput": {"video": {"data": picture, "mimeType": "image/jpeg"}}}, kind=ws.TEXT)
        self.ask(peer)
        self.assertIn(picture, [((m.get("realtimeInput") or {}).get("video") or {}).get("data") for m in g.got])

    def test_a_route_with_no_google_key_opens_no_session(self):
        g = self.google()
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        r = relay.Relay(g.base, KEY, tmp, model=MODEL).start()
        self.addCleanup(r.stop)
        with self.assertRaises(ws.Rejected) as shut:
            self.dial(r)
        self.assertEqual(shut.exception.status, 404)

    def test_a_paced_wait_moves_the_agents_deadline(self):
        said, began = queue.Queue(), time.monotonic()
        with self.assertRaises(queue.Empty):
            cancellation.reply(said, 0.2, extra=lambda: 0.5)
        self.assertGreater(time.monotonic() - began, 0.65)
        with self.assertRaises(queue.Empty):
            cancellation.reply(said, 0.1)

    def test_a_relay_that_died_waiting_holds_the_deadline_no_longer(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        now = time.time()
        for beat, more in ((now - 1, 101), (now - 500, 0)):
            since = now - 100 if more else now - 505
            with open(os.path.join(tmp, live.PACED), "w") as f:
                json.dump({"seconds": 1.0, "since": since, "at": beat}, f)
            self.assertAlmostEqual(live.paced(tmp), more or 1 + 5 + live.STALE, delta=1)

    def test_a_wait_is_marked_anew_while_it_lasts(self):
        g = self.google()
        with mock.patch.object(ledger, "MINUTE", 1.5), mock.patch.object(live, "BEAT", 0.1), mock.patch.object(live, "STALE", 0.3):
            r = self.relay(g, minute=40000)
            peer = self.open(r)
            self.ask(peer, "one")
            peer.tell(START, say("two"), END, kind=ws.TEXT)
            time.sleep(0.9)
            self.assertGreater(live.paced(r.dir), 0.6)
            self.calls(r, 2)

    def test_a_turn_waits_for_the_minute_only_so_long(self):
        g = self.google()
        with mock.patch.object(live, "PACE_WAIT", 0.5), mock.patch.object(ledger, "ABSENT", 60):
            r = self.relay(g, minute=40000)
            peer = self.open(r)
            self.ask(peer, "one")
            peer.tell(START, say("two"), END, kind=ws.TEXT)
            self.assertIn("waited", self.told(peer)[1])
        self.assertEqual(g.turns, 1)
        self.assertEqual(r.calls("u1")[-1]["status"], 429)

    def test_a_large_turn_is_not_passed_by_small_ones(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        led = ledger.Ledger.create(os.path.join(tmp, "l.json"), tokens_per_minute=65000)
        with mock.patch.object(ledger, "MINUTE", 0.3), mock.patch.object(ledger, "ABSENT", 0.5):
            self.assertTrue(led.queue(20000, "a")[0])
            self.assertEqual(led.queue(20000, "b"), (None, False, False))
            led.leave("a")
            self.assertTrue(led.queue(20000, "b")[0])
            led.leave("b")
            self.assertEqual(led.queue(50000, "large"), (None, True, True))
            self.assertEqual(led.queue(20000, "a"), (None, False, True))
            time.sleep(0.35)
            self.assertEqual(led.queue(20000, "a"), (None, False, False))
            self.assertTrue(led.queue(50000, "large")[0])
            led.leave("large")
            self.assertEqual(led.queue(20000, "a"), (None, True, True))
            self.assertEqual(led.queue(1000, "b"), (None, False, True))
            led.leave("a")
            self.assertTrue(led.queue(1000, "b")[0])
            led.leave("b")
            self.assertEqual(led.queue(60000, "gone"), (None, True, True))
            time.sleep(0.55)
            self.assertTrue(led.queue(20000, "b")[0])

    def test_a_large_session_among_small_ones_is_served(self):
        g = self.google(lambda peer, n: peer.tell(CALL, dict(DONE, usageMetadata=USAGE)))
        with mock.patch.object(ledger, "MINUTE", 0.4), mock.patch.object(live, "PACE_WAIT", 3):
            r = self.relay(g, minute=65000)
            small, large = [self.open(r, f"u{i}") for i in (1, 2, 3)], self.open(r, "u9")
            stop = threading.Event()

            def ask(peer):
                while not stop.is_set() and not peer.peer.ended:
                    self.ask(peer)
            threads = [threading.Thread(target=ask, args=(p,), daemon=True) for p in small]
            for t in threads:
                t.start()
            large.tell({"realtimeInput": {"video": {"data": "AAAA", "mimeType": "image/jpeg"}}}, say("x" * 40000), kind=ws.TEXT)
            got = large.hear(12)
            stop.set()
            for t in threads:
                t.join(10)
        self.assertEqual(got, CALL, large.peer.closed)

    def test_what_comes_while_a_turn_waits_is_bounded(self):
        g = self.google()
        with mock.patch.object(live, "WAITING", 200_000):
            r = self.relay(g, minute=40000)
            peer = self.open(r)
            self.ask(peer, "one")
            picture = {"realtimeInput": {"video": {"data": "A" * 60_000, "mimeType": "image/jpeg"}}}
            peer.tell(START, say("two"), END, *[picture] * 5, kind=ws.TEXT)
            self.assertEqual(self.told(peer)[0], 1009)
        self.assertEqual(g.turns, 1)

    def test_what_is_kept_of_an_unasked_stretch_is_bounded_and_said(self):
        g = self.google()
        with mock.patch.object(live, "KEPT", 200_000):
            r = self.relay(g, exchanges="whole")
            peer = self.open(r)
            picture = {"realtimeInput": {"video": {"data": "A" * 60_000, "mimeType": "image/jpeg"}}}
            sound = {"realtimeInput": {"audio": {"data": "A" * 60_000, "mimeType": "audio/pcm"}}}
            peer.tell(START, *[picture] * 6, *[sound] * 6, say("go"), END, kind=ws.TEXT)
            while "turnComplete" not in (peer.hear().get("serverContent") or {}):
                pass
            rec = self.calls(r, 1)[0]
        self.assertEqual(rec["live"]["left_out"], 5)
        self.assertEqual(sum("video" in (m.get("realtimeInput") or {}) for m in g.got), 6)

    def test_pongs_of_a_peer_that_does_not_read_are_bounded(self):
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        peer = ws.Peer(a, True)
        peer.out += b"x" * ws.UNREAD_PONGS
        b.sendall(ws.frame(ws.PING, b"here", False) * 50)
        time.sleep(0.05)
        peer.receive()
        self.assertEqual(len(peer.out), ws.UNREAD_PONGS)
        got = bytearray()
        b.setblocking(False)
        until = time.time() + 5
        while time.time() < until and not got.endswith(b"x" * 9) and (peer.out or not got):
            peer.flush()
            try:
                got += b.recv(1 << 20)
            except BlockingIOError:
                pass
        while time.time() < until and len(got) <= ws.UNREAD_PONGS:
            peer.flush()
            try:
                got += b.recv(1 << 20)
            except BlockingIOError:
                pass
        self.assertEqual(len(got) - ws.UNREAD_PONGS, len(ws.frame(ws.PONG, b"here", True)))

    def test_a_side_whose_other_side_is_full_is_not_read(self):
        a, b, c, d = *socket.socketpair(), *socket.socketpair()
        for s in (a, b, c, d):
            self.addCleanup(s.close)
        session = live.Session.__new__(live.Session)
        session.client, session.up, session.ready = ws.Peer(a, False), ws.Peer(c, True), set()
        session.client.more = True
        session._wait(0)
        self.assertIn(session.client, session.ready)
        session.up.out += b"x" * (live.BACKLOG + 1)
        session._wait(0)
        self.assertNotIn(session.client, session.ready)

    def test_a_waiting_queue_is_read_once(self):
        session = live.Session.__new__(live.Session)
        session.merged = 0
        session.inbox = live.deque(live._Waiting(ws.TEXT, json.dumps(m).encode()) for m in [say("one"), END, *[say("")] * 50])
        with mock.patch.object(live, "_parsed", wraps=live._parsed) as parsed:
            for _ in range(5):
                self.assertFalse(session._merge())
        self.assertLessEqual(parsed.call_count, 52)

    def test_two_questions_are_not_joined_when_that_would_lose_a_field(self):
        def joined(*messages):
            session = live.Session.__new__(live.Session)
            session.merged = 0
            session.inbox = live.deque(live._Waiting(ws.TEXT, json.dumps(m).encode()) for m in messages)
            return session._merge()
        more = {"realtimeInput": {"text": "two", "mediaChunks": []}}
        self.assertTrue(joined(say("one"), END, START, say("two"), END))
        self.assertFalse(joined(say("one"), END, START, more, END))
        self.assertFalse(joined(more, END, START, say("two"), END))

    def test_a_text_that_is_no_text_and_a_message_too_deep_are_refused(self):
        deep = {"realtimeInput": {"text": "go", "more": json.loads("[" * 150 + "]" * 150)}}
        for message, why in ((say(5), "is a string"), (deep, "too deep")):
            with self.subTest(why):
                g = self.google()
                peer = self.open(self.relay(g))
                peer.tell(START, message, kind=ws.TEXT)
                code, said = self.told(peer)
                self.assertEqual(code, 1007)
                self.assertIn(why, said)

    def test_a_reply_nested_too_deep_is_still_recorded(self):
        args = json.loads('{"a":' * 400 + "1" + "}" * 400)
        call = {"toolCall": {"functionCalls": [{"id": "c1", "name": "click", "args": args}]}}
        g = self.google(lambda peer, n: peer.tell(call, dict(DONE, usageMetadata=dict(USAGE, more=args))))
        r = self.relay(g, cap=5.0, exchanges="whole")
        self.ask(self.open(r))
        rec = self.calls(r, 1)[0]
        self.assertIn("nested too deep", rec["reply"]["tool_calls"][0]["arguments"])
        self.assertIn("nested too deep", json.dumps(rec["live"]["usage_reports"]))
        self.assertAlmostEqual(rec["cost_usd"], COST)

    def test_a_reply_that_reports_as_it_grows_is_one_call_at_its_largest_report(self):
        text = {"serverContent": {"modelTurn": {"parts": [{"text": "word "}]}}}

        def growing(n):
            return {"promptTokenCount": 24000, "promptTokensDetails": USAGE["promptTokensDetails"], "responseTokenCount": 50 * n,
                    "responseTokensDetails": [{"modality": "TEXT", "tokenCount": 50 * n}]}
        g = self.google(lambda peer, n: peer.tell(*[dict(text, usageMetadata=growing(k)) for k in (1, 2, 4, 5, 3)], DONE))
        r = self.relay(g, cap=5.0, max_calls=3)
        peer = self.open(r)
        for _ in range(3):
            self.ask(peer)
        calls = self.calls(r, 3)
        self.assertEqual([(c["reply"]["usage"]["input"], c["reply"]["usage"]["output"]) for c in calls], [(24000, 250)] * 3)
        self.assertEqual([(c["live"]["asked_by"], c["live"]["reports"], c["live"]["priced"]) for c in calls], [("text", 5, "the largest")] * 3)
        self.assertEqual(calls[0]["reply"]["text"], "word " * 5)
        self.assertAlmostEqual(calls[0]["cost_usd"], live.cost_of(ROW, live.usage_of(growing(5))))
        self.assertAlmostEqual(self.ledger.state()["spent_usd"], sum(c["cost_usd"] for c in calls))

    def test_a_reply_to_a_tools_answer_adds_its_own_report_to_the_turn(self):
        silent = {"toolResponse": {"functionResponses": [{"id": "c1", "name": "click", "scheduling": "SILENT", "response": {}}]}}
        half = dict(USAGE, promptTokenCount=20000, promptTokensDetails=[{"modality": "TEXT", "tokenCount": 20000}])
        g = self.google(lambda peer, n: peer.tell(dict(CALL, usageMetadata=half)))
        r = self.relay(g, cap=5.0, prices={MODEL: dict(ROW, above=[{"tokens": 30000, "input": 7.5}])})
        peer = self.open(r)
        self.ask(peer, ends=False)
        self.assertIn("toolCall", peer.hear())
        peer.tell(silent, kind=ws.TEXT)
        until = time.time() + 5
        while silent not in g.got and time.time() < until:
            time.sleep(0.01)
        g.peers[0].tell(dict(DONE, usageMetadata=half))
        rec = self.calls(r, 1)[0]
        self.assertEqual(rec["reply"]["usage"]["input"], 40000)
        self.assertNotIn("priced", rec["live"])
        self.assertAlmostEqual(rec["cost_usd"], 2 * (20000 * 0.75 + 110 * 4.5 + 50 * 12.0) / 1e6)

    def test_many_reports_of_one_reply_keep_the_largest_and_no_more_than_a_few(self):
        turn = live.Turn(1, "text", [], {})
        for n in (900, *range(1, 60)):
            turn.reported(dict(USAGE, responseTokenCount=n, responseTokensDetails=[]))
        turn.count()
        self.assertEqual((turn.usage["output"], len(turn.reports), turn.told), (900 + 10, live.REPORTS, 60))

    def test_a_provider_that_answers_and_closes_at_once_is_read_to_the_end(self):
        sound = {"realtimeInput": {"audio": {"data": "A" * 60_000, "mimeType": "audio/pcm;rate=16000"}}}
        paid = [CALL, dict(DONE, usageMetadata=USAGE)]
        for frames, code, reason, status in ((paid, 1000, "", 200), ([], 1011, "You exceeded your current quota", 429)):
            for n in range(6):
                with self.subTest(status=status, n=n):
                    def answer(peer, n, frames=frames, code=code, reason=reason):
                        peer.tell(*frames)
                        peer.hang_up(code, reason)
                        peer.peer.sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                        peer.peer.sock.close()
                    r = self.relay(self.google(answer), cap=5.0)
                    real = ws.Peer.receive

                    def late(peer):
                        if peer.masks and peer.unsent is None and asked.is_set():
                            return []
                        return real(peer)
                    asked = threading.Event()
                    peer = self.open(r)
                    with mock.patch.object(ws.Peer, "receive", late):
                        asked.set()
                        peer.tell(START, say("go"), END, kind=ws.TEXT)
                        until = time.time() + 5
                        while not r.calls("u1") and time.time() < until:
                            try:
                                peer.tell(sound, kind=ws.TEXT)
                            except OSError:
                                break
                            time.sleep(0.01)
                        rec = self.calls(r, 1)[0]
                    self.assertEqual(rec["status"], status)
                    state = self.ledger.state()
                    self.assertAlmostEqual(state["spent_usd"], COST if status == 200 else 0)
                    self.assertEqual((state["held_usd"], state["unsettled_usd"]), (0, 0))

    def test_a_limit_on_tokens_alone_is_not_called_a_spending_cap(self):
        for row, tools in (({"input": 1, "output": 1}, {}), (ROW, {"tools": [{"googleSearch": {}}]})):
            r = self.relay(self.google(), minute=40000, prices={MODEL: row})
            peer = self.dial(r)
            peer.tell(setup(**tools), kind=ws.TEXT)
            self.assertIn("unpriced_model", self.told(peer)[1])
            self.assertIn("tokens a minute", r.calls("u1")[0]["error"])

    def test_what_no_reply_answered_is_no_model_call(self):
        def call(end, **more):
            return {"status": 200, "path": live.CALL, "model": MODEL, "reply": {"usage": {"input": 5, "output": 1}, "end": end},
                    "live": {"session": "s", **more}, "cost_usd": 0.1}
        calls = [call("turn complete", turn=1), call("not answered", turn=2), call("late usage", late=True), call("replaced", turn=3)]
        self.assertEqual(job._usage_total(calls)["n_calls"], 2)
        self.assertAlmostEqual(job._usage_total(calls)["cost"], 0.4)
        self.assertEqual(job.by_role(calls)["agent"]["calls"], 2)
        self.assertEqual(job.served(calls)["unnamed"], 2)
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl") as f:
            f.write("".join(json.dumps(c) + "\n" for c in calls))
            f.flush()
            unit = {"record": f.name, "at": 0, "counts": None}
            run.Ticker._calls(unit)
        self.assertEqual((unit["counts"]["calls"], unit["counts"]["input"]), (2, 20))
        plain = {"status": 200, "path": "/chat/completions", "model": MODEL, "reply": {"end": "not answered"}}
        self.assertEqual(job._usage_total([plain])["n_calls"], 1)

    def test_a_live_call_opens_whole_on_the_trials_page(self):
        picture = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\0" * 40).decode()
        said = {"serverContent": {"outputTranscription": {"text": "hello there"}}}
        for mode in ("whole", "text"):
            with self.subTest(mode=mode):
                g = self.google(lambda peer, n: peer.tell(said, CALL, dict(DONE, usageMetadata=USAGE)))
                r = self.relay(g, exchanges=mode)
                peer = self.open(r, systemInstruction={"parts": [{"text": "be brief"}]},
                                 tools=[{"functionDeclarations": [{"name": "click"}]}])
                self.ask(peer, "first question")
                peer.tell({"toolResponse": {"functionResponses": [{"id": "c1", "name": "click", "response": {"result": "clicked", "count": 3, "status": "ok"},
                                                                   "scheduling": "SILENT"}]}},
                          START, {"realtimeInput": {"video": {"mimeType": "image/png", "data": picture}}}, say("what now"), END, kind=ws.TEXT)
                self.calls(r, 2)
                peer.hang_up()
                r.stop()
                trial = tempfile.mkdtemp()
                self.addCleanup(shutil.rmtree, trial, True)
                os.makedirs(os.path.join(trial, ".work"))
                shutil.copytree(r.dir, os.path.join(trial, ".work", "relay"))
                one, two = traced.view(trial)["calls"]
                self.assertEqual((one["answer"]["text"], one["answer"]["end"], one["answer"]["abridged"]), ("hello there", "turn complete", False))
                self.assertEqual(one["answer"]["tool_calls"], [{"name": "click", "arguments": '{"app": 1}'}])
                self.assertEqual([(x["kind"], x["text"]) for x in one["sent"]["items"] if x["kind"] != "tools"],
                                 [("system", "be brief"), ("user", "first question")])
                self.assertEqual([x["names"] for x in one["sent"]["items"] if x["kind"] == "tools"], [["click"]])
                kinds = [(x["kind"], x.get("tool_call_id")) for x in two["sent"]["items"]]
                self.assertEqual(kinds, [("tool result", "c1"), ("user", None), ("user", None)])
                self.assertEqual(json.loads(two["sent"]["items"][0]["text"]), {"result": "clicked", "count": 3, "status": "ok"})
                self.assertEqual(len(two["sent"]["items"][1]["pictures"]), 1)
                path = os.path.join(trial, ".work", "relay", "u1.jsonl")
                with open(path) as f:
                    records = [json.loads(x) for x in f]
                with open(path, "w") as f:
                    f.write("".join(json.dumps(dict(x, reply="torn")) + "\n" for x in records))
                one = traced.view(trial)["calls"][0]
                self.assertEqual((one["answer"]["text"], one["answer"]["end"]), ("hello there", None))

    def test_what_nobody_answered_has_no_number_on_the_trials_page(self):
        trial = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, trial, True)
        os.makedirs(os.path.join(trial, "agent"))
        lines = [{"t0": n, "t1": n + 1, "path": live.CALL, "model": MODEL, "status": 200, "live": {"session": "s", **more},
                  "reply": {"text": "", "end": end}}
                 for n, (more, end) in enumerate((({}, "turn complete"), ({}, "not answered"), ({"late": True}, "late usage"), ({}, "turn complete")))]
        with open(os.path.join(trial, "agent", "calls.jsonl"), "w") as f:
            f.write("".join(json.dumps(x) + "\n" for x in lines))
        self.assertEqual([c["label"] for c in traced.view(trial)["calls"]], ["Call 1", "Not counted", "Not counted", "Call 2"])
        lines = [dict(x, reply=dict(x["reply"], usage={"input": 5, "output": 1})) for x in lines]
        with open(os.path.join(trial, "agent", "calls.jsonl"), "w") as f:
            f.write("".join(json.dumps(x) + "\n" for x in [*lines, dict(lines[0], reply="torn"), dict(lines[0], reply=["torn"])]))
        self.assertEqual(len(traced.prompt_series(trial)), 2)
        self.assertEqual(len(traced.view(trial)["calls"]), 6)

    def test_a_kept_reply_is_read_with_or_without_a_space_and_a_torn_one_is_not_taken_for_silence(self):
        said = json.dumps({"serverContent": {"outputTranscription": {"text": "hello"}}})
        for body in ("data: " + said + "\n\n", "data:" + said + "\n\n"):
            self.assertEqual(live.answer_of(body)["text"], "hello")
            self.assertFalse(live.answer_of(body)["abridged"])
        self.assertIsNone(live.answer_of("data: {torn"))
        self.assertTrue(live.answer_of("data: " + said + "\n\ndata: {torn")["abridged"])

    def test_a_client_told_to_leave_fills_no_memory(self):
        g = self.google(lambda peer, n: peer.tell(CALL))
        r = self.relay(g, max_calls=1)
        with mock.patch.object(live, "DRAIN", 1.0):
            peer = self.open(r)
            self.ask(peer, "one", ends=False)
            sessions = []
            step = live.Session._step
            with mock.patch.object(live.Session, "_step", lambda s: (step(s), sessions.append((s.leaving, len(s.inbox))))[0]):
                peer.tell(START, say("two"), END, kind=ws.TEXT)
                for _ in range(50):
                    peer.tell(say("x" * 10000), kind=ws.TEXT)
                self.told(peer)
        self.assertTrue([n for leaving, n in sessions if leaving])
        self.assertEqual({n for leaving, n in sessions if leaving}, {0})

    def test_a_tool_that_takes_longer_than_a_calls_limit_is_waited_for(self):
        def answer(peer, n):
            peer.tell(CALL)
        g = self.google(answer)
        r = self.relay(g)
        r.upstream.pool.timeout = 0.6
        peer = self.open(r)
        self.ask(peer, ends=False)
        self.assertEqual(peer.hear(), CALL)
        time.sleep(1.5)
        self.assertIsNone(peer.hear(0.1))
        self.assertFalse(peer.peer.ended)
        peer.tell({"toolResponse": {"functionResponses": [{"id": "c1", "name": "click", "response": {"result": "ok"}}]}}, kind=ws.TEXT)
        code, reason = self.told(peer)
        self.assertEqual(code, 1011)
        self.assertIn("sent nothing for 0.6 s", reason)

    def test_two_tools_answered_apart_are_both_waited_for_and_a_cancelled_one_is_not(self):
        def two(peer, n):
            peer.tell({"toolCall": {"functionCalls": [{"id": "a", "name": "x", "args": {}}, {"id": "b", "name": "y", "args": {}}]}})
        g = self.google(two)
        r = self.relay(g)
        r.upstream.pool.timeout = 0.6
        peer = self.open(r)
        self.ask(peer, ends=False)
        peer.hear()
        peer.tell({"toolResponse": {"functionResponses": [{"id": "a", "name": "x", "response": {}, "scheduling": "SILENT"}]}}, kind=ws.TEXT)
        time.sleep(1.5)
        self.assertIsNone(peer.hear(0.1))
        self.assertFalse(peer.peer.ended)
        g.peers[0].tell({"toolCallCancellation": {"ids": ["b"]}})
        self.assertIn("sent nothing for 0.6 s", self.told(peer)[1])

    def test_money_that_never_comes_back_ends_the_wait_behind_the_queue_too(self):
        g = self.google()
        r = self.relay(g, cap=1.0, minute=30000)
        self.ledger.reserve(0.99)
        with mock.patch.object(live, "ROOM_WAIT", 1.5):
            peers = [self.open(r, f"u{n}") for n in range(4)]
            began = time.time()
            for peer in peers:
                peer.tell(START, say("x" * 9000), END, kind=ws.TEXT)
            for peer in peers:
                self.assertIn("spending_cap", self.told(peer)[1])
        self.assertLess(time.time() - began, 5)
        self.assertEqual(g.turns, 0)
        with open(self.ledger.path) as f:
            kept = json.load(f)
        self.assertEqual((kept["minute"], kept["line"]), ([], []))

    def test_the_wait_for_money_ends_however_many_turns_the_minute_holds(self):
        g = self.google()
        r = self.relay(g, cap=1.0, minute=30000)
        self.ledger.reserve(0.99)
        sound = {"realtimeInput": {"audio": {"data": "AAAA", "mimeType": "audio/pcm;rate=16000"}}}
        stop = threading.Event()

        def noise(peer):
            while not stop.is_set() and not peer.peer.ended:
                try:
                    peer.tell(sound, kind=ws.TEXT)
                except OSError:
                    return
                time.sleep(0.02)
        with mock.patch.object(live, "ROOM_WAIT", 1.5):
            peers = [self.open(r, f"u{n}") for n in range(6)]
            began = time.time()
            for peer in peers:
                peer.tell(START, say("x" * 3000), END, kind=ws.TEXT)
            threads = [threading.Thread(target=noise, args=(p,), daemon=True) for p in peers]
            for t in threads:
                t.start()
            told = [self.told(peer)[1] for peer in peers]
            took = time.time() - began
            stop.set()
            for t in threads:
                t.join(5)
        self.assertTrue(all("spending_cap" in reason for reason in told), told)
        self.assertLess(took, 4)

    def test_a_minute_that_fills_again_and_again_does_not_start_the_wait_for_money_anew(self):
        r = self.relay(self.google(), cap=1.0, minute=30000)
        self.ledger.reserve(0.99)
        stop = threading.Event()

        def fill():
            while not stop.is_set():
                self.ledger.send(30000, went=True)
                time.sleep(0.8)
        with mock.patch.object(live, "ROOM_WAIT", 1.0), mock.patch.object(ledger, "MINUTE", 0.4):
            peer = self.open(r)
            began = time.time()
            filling = threading.Thread(target=fill, daemon=True)
            filling.start()
            peer.tell(START, say("x" * 3000), END, kind=ws.TEXT)
            self.assertIn("spending_cap", self.told(peer)[1])
            stop.set()
            filling.join(5)
        self.assertLess(time.time() - began, 6)

    def test_a_session_short_of_its_units_money_holds_nobody_back(self):
        r = self.relay(self.google(), unit=COST * 1.5, minute=60000)
        self.ledger.reserve(COST * 1.4, "u1")
        short, other = self.open(r, "u1"), self.open(r, "u2")
        with mock.patch.object(live, "ROOM_WAIT", 4):
            began = time.time()
            self.ask(short, ends=False)
            time.sleep(0.3)
            self.ask(other)
            self.assertLess(time.time() - began, 2)
            self.assertIn("unit_spending_cap", self.told(short)[1])
        self.assertLess(time.time() - began, 8)

    def test_a_question_asked_during_a_long_tool_is_waited_for(self):
        g = self.google(lambda peer, n: peer.tell(CALL))
        r = self.relay(g)
        r.upstream.pool.timeout = 0.8
        peer = self.open(r)
        self.ask(peer, ends=False)
        self.assertEqual(peer.hear(), CALL)
        time.sleep(1.5)
        self.ask(peer, "and now", ends=False)
        time.sleep(0.3)
        self.assertFalse(peer.peer.ended)
        self.assertEqual(peer.hear(), CALL)

    def test_several_questions_in_a_row_during_a_long_tool_keep_the_session(self):
        g = self.google(lambda peer, n: peer.tell(CALL) if n == 1 else None)
        r = self.relay(g)
        r.upstream.pool.timeout = 0.8
        peer = self.open(r)
        self.ask(peer, ends=False)
        self.assertEqual(peer.hear(), CALL)
        time.sleep(1.2)
        for n in range(4):
            self.ask(peer, f"question {n}", ends=False)
            time.sleep(0.4)
            self.assertFalse(peer.peer.ended)
        self.assertIn("sent nothing for 0.8 s", self.told(peer)[1])
        self.assertEqual(g.turns, 5)

    def test_a_late_answer_to_a_cancelled_tool_leaves_the_other_one_waited_for(self):
        def two(peer, n):
            peer.tell({"toolCall": {"functionCalls": [{"id": "a", "name": "x", "args": {}}, {"id": "b", "name": "y", "args": {}}]}},
                      {"toolCallCancellation": {"ids": ["a"]}})
        r = self.relay(self.google(two))
        r.upstream.pool.timeout = 0.6
        peer = self.open(r)
        self.ask(peer, ends=False)
        self.assertEqual([len(peer.hear()) for _ in range(2)], [1, 1])
        peer.tell({"toolResponse": {"functionResponses": [{"id": "a", "name": "x", "response": {}, "scheduling": "SILENT"}]}}, kind=ws.TEXT)
        time.sleep(1.5)
        self.assertIsNone(peer.hear(0.1))
        self.assertFalse(peer.peer.ended)

    def test_a_question_that_comes_as_the_provider_closes_is_not_booked(self):
        g = self.google()
        r = self.relay(g, cap=5.0)
        peer = self.open(r)
        real, closed, asked = ws.Peer.receive, threading.Event(), threading.Event()

        def receive(this):
            if this.masks and this is not g.peers[0].peer:
                got = real(this)
                if this.closed:
                    closed.set()
                return got
            return [] if not this.masks and asked.is_set() and not closed.is_set() and this is not peer.peer else real(this)
        with mock.patch.object(ws.Peer, "receive", receive):
            asked.set()
            peer.tell(START, say("go"), END, kind=ws.TEXT)
            time.sleep(0.3)
            g.peers[0].hang_up(1011, "going down")
            self.assertEqual(self.told(peer)[0], 1011)
        self.assertEqual((g.turns, r.calls("u1")), (0, []))
        state = self.ledger.state()
        self.assertEqual((state["held_usd"], state["unsettled_usd"], state["spent_usd"]), (0, 0, 0))

    def test_a_key_in_what_the_provider_says_does_not_reach_the_agent(self):
        g = self.google(lambda peer, n: peer.tell({"error": {"message": f"API key {KEY} is not valid"}}, CALL, dict(DONE, usageMetadata=USAGE)))
        r = self.relay(g)
        got = self.ask(self.open(r))
        self.assertEqual(got[0], {"error": {"message": "API key [REDACTED] is not valid"}})
        self.assertEqual(self.calls(r, 1)[0]["status"], 200)

    def test_without_a_price_a_turns_usage_is_still_that_turns(self):
        g = self.google(lambda peer, n: peer.tell({"usageMetadata": dict(USAGE, promptTokenCount=20000 + n)}, CALL, DONE))
        r = self.relay(g, prices={})
        peer = self.open(r)
        self.ask(peer)
        self.ask(peer)
        calls = self.calls(r, 2)
        self.assertEqual([(c["live"].get("late"), c["live"].get("usage_unreported")) for c in calls], [(None, None)] * 2)
        self.assertEqual([c["live"]["usage_reports"][0]["promptTokenCount"] for c in calls], [20001, 20002])
        peer.hang_up()
        until = time.time() + 5
        while not os.path.exists(os.path.join(r.dir, live.SESSIONS)) and time.time() < until:
            time.sleep(0.02)
        self.assertEqual(self.sessions(r)[0]["usage_unreported"], 0)

    def test_tool_answers_sent_apart_hold_no_money_once_nothing_replied_to_them(self):
        g = self.google(lambda peer, n: peer.tell({"toolCall": {"functionCalls": [{"id": i, "name": "x", "args": {}} for i in "abc"]},
                                                   "usageMetadata": USAGE}))
        r = self.relay(g, cap=5.0, minute=500000)
        peer = self.open(r)
        self.ask(peer, ends=False)
        peer.hear()
        with mock.patch.object(live, "EXTRA_WAIT", 0.4), mock.patch.object(live, "USAGE_WAIT", 0.2):
            for i in "abc":
                peer.tell({"toolResponse": {"functionResponses": [{"id": i, "name": "x", "response": {}}]}}, kind=ws.TEXT)
                time.sleep(0.05)
            g.peers[0].tell(CALL, dict(DONE, usageMetadata=USAGE))
            self.calls(r, 4)
        with open(self.ledger.path) as f:
            self.assertEqual([m[2] for m in json.load(f)["minute"]], [24000, 24000])
        state = self.ledger.state()
        self.assertAlmostEqual(state["spent_usd"], 2 * COST)
        self.assertEqual((state["held_usd"], state["unsettled_usd"]), (0, 0))

    def test_a_turn_cut_before_any_reply_keeps_its_booking(self):
        g = self.google(lambda peer, n: peer.drop())
        r = self.relay(g, cap=5.0)
        self.ask(self.open(r), ends=False)
        rec = self.calls(r, 1)[0]
        self.assertEqual(rec["status"], 502)
        self.assertAlmostEqual(self.ledger.state()["unsettled_usd"], rec["booked_usd"])

    def test_a_reply_nobody_asked_for_counts_in_the_minute(self):
        g = self.google(lambda peer, n: peer.tell(*[CALL, dict(DONE, usageMetadata=USAGE)] * 2))
        r = self.relay(g, minute=100000)
        self.ask(self.open(r))
        self.calls(r, 2)
        until = time.time() + 5
        while sum(m[2] for m in json.load(open(self.ledger.path))["minute"]) < 48000 and time.time() < until:
            time.sleep(0.02)
        self.assertEqual([m[2] for m in json.load(open(self.ledger.path))["minute"]], [24000, 24000])

    def test_a_session_that_waits_long_keeps_its_place(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        led = ledger.Ledger.create(os.path.join(tmp, "l.json"), tokens_per_minute=65000)
        led.send(60000)
        with mock.patch.object(ledger, "ABSENT", 0.4):
            led.queue(50000, "first")
            for _ in range(8):
                time.sleep(0.1)
                self.assertEqual(led.queue(50000, "first"), (None, True, True))
                self.assertEqual(led.queue(1000, "second"), (None, False, True))

    def test_speech_during_the_wait_gives_the_place_up(self):
        g = self.google()
        r = self.relay(g, minute=60000)
        full = self.ledger.send(60000, went=True)
        sound = {"realtimeInput": {"audio": {"data": "AAAA", "mimeType": "audio/pcm;rate=16000"}}}
        line = lambda: json.load(open(self.ledger.path)).get("line") or []
        peer = self.open(r)
        peer.tell(START, sound, END, kind=ws.TEXT)
        self.until(line)
        peer.tell(START, sound, kind=ws.TEXT)
        self.until(lambda: not line())
        time.sleep(0.5)
        self.assertEqual((line(), live.paced(r.dir) > 0), ([], True))
        self.ledger.sent(full, 0)
        peer.tell(sound, END, kind=ws.TEXT)
        self.assertEqual(self.calls(r, 1)[0]["status"], 200)

    def test_speech_is_no_wait_for_money(self):
        r = self.relay(self.google(), cap=1.0, minute=60000)
        held, _ = self.ledger.reserve(0.99)
        sound = {"realtimeInput": {"audio": {"data": "AAAA", "mimeType": "audio/pcm;rate=16000"}}}
        booked, real = [], ledger.Ledger.reserve

        def reserve(*a, **kw):
            booked.append(kw.get("wait"))
            return real(*a, **kw)
        peer = self.open(r)
        with mock.patch.object(live, "ROOM_WAIT", 3.0), mock.patch.object(ledger.Ledger, "reserve", reserve):
            peer.tell(START, sound, END, kind=ws.TEXT)
            self.until(lambda: booked)
            peer.tell(START, sound, kind=ws.TEXT)
            time.sleep(0.5)
            seen = len(booked)
            time.sleep(3.5)
            self.assertEqual(len(booked), seen)
            peer.tell(sound, END, kind=ws.TEXT)
            self.until(lambda: len(booked) > seen)
            self.assertFalse(self.ledger.closed())
            self.assertTrue(all(booked))
            self.ledger.release(held)
            self.assertEqual(self.calls(r, 1)[0]["status"], 200)

    def test_sessions_short_of_their_own_units_money_are_all_refused_in_time(self):
        r = self.relay(self.google(), unit=COST * 1.5, minute=65000)
        for n in range(6):
            self.ledger.reserve(COST * 1.4, f"u{n}")
        peers = [self.open(r, f"u{n}") for n in range(6)]
        with mock.patch.object(live, "ROOM_WAIT", 1.5):
            began = time.time()
            for peer in peers:
                self.ask(peer, ends=False)
            for peer in peers:
                self.assertIn("unit_spending_cap", self.told(peer)[1])
        self.assertLess(time.time() - began, 3.5)

    def test_waiting_behind_a_turn_that_waits_for_the_minute_is_not_waiting_for_money(self):
        r = self.relay(self.google(), cap=1.0, minute=65000)
        with mock.patch.object(ledger, "MINUTE", 3.0), mock.patch.object(live, "ROOM_WAIT", 1.5):
            self.ledger.send(50000)
            large, small = self.open(r, "u1"), self.open(r, "u2")
            large.tell(START, {"realtimeInput": {"video": {"data": "AAAA", "mimeType": "image/jpeg"}}}, say("x" * 40000), END, kind=ws.TEXT)
            time.sleep(0.3)
            held, _ = self.ledger.reserve(0.99)
            self.ask(small, "y" * 60, ends=False)
            time.sleep(3.2)
            self.assertFalse(self.ledger.closed())
            self.ledger.release(held)
            self.assertEqual([self.calls(r, 1, tag)[0]["status"] for tag in ("u1", "u2")], [200, 200])

    def test_a_turn_short_of_the_runs_money_lets_a_cheaper_one_pass(self):
        r = self.relay(self.google(), cap=1.0, minute=65000)
        dear, cheap = self.open(r, "u1"), self.open(r, "u2", generationConfig={"maxOutputTokens": 10})
        self.ledger.settle(self.ledger.reserve(0.001, model=MODEL)[0], 0.0, MODEL, 4000)
        held, _ = self.ledger.reserve(0.93)
        with mock.patch.object(live, "ROOM_WAIT", 6):
            dear.tell(START, {"realtimeInput": {"video": {"data": "AAAA", "mimeType": "image/jpeg"}}}, say("x" * 30000), END, kind=ws.TEXT)
            time.sleep(0.4)
            began = time.time()
            self.ask(cheap, "go")
            self.assertLess(time.time() - began, 2)
            self.assertEqual(r.calls("u1"), [])
            self.ledger.release(held)
            self.assertEqual(self.calls(r, 1, "u1")[0]["status"], 200)

    def test_replies_to_silent_answers_are_counted_even_without_a_report(self):
        silent = {"toolResponse": {"functionResponses": [{"id": "c1", "name": "click", "scheduling": "SILENT", "response": {}}]}}
        g = self.google(lambda peer, n: peer.tell(CALL))
        r = self.relay(g, max_calls=3)
        peer = self.open(r)
        self.ask(peer, ends=False)
        for _ in range(8):
            if peer.hear() is None:
                break
            peer.tell(silent, kind=ws.TEXT)
            time.sleep(0.05)
            try:
                g.peers[0].tell(CALL)
            except OSError:
                break
        self.assertIn("unit_call_cap", self.told(peer)[1])
        self.assertLessEqual(sum(c["status"] == 200 for c in r.calls("u1")), 5)

    def test_a_report_on_its_own_goes_to_the_reply_and_not_to_a_turn_nobody_answered(self):
        two = {"toolCall": {"functionCalls": [{"id": i, "name": "click", "args": {}} for i in ("a", "b")]}}
        for last in ((CALL, {"usageMetadata": USAGE}), (CALL, DONE, {"usageMetadata": USAGE})):
            with self.subTest(messages=len(last)):
                g = self.google(lambda peer, n: peer.tell(dict(two, usageMetadata=USAGE)) if n == 1 else (time.sleep(live.IN_FLIGHT + 0.15), peer.tell(*last)))
                r = self.relay(g, cap=5.0, minute=500000)
                peer = self.open(r)
                self.ask(peer, ends=False)
                peer.hear()
                for i in "ab":
                    peer.tell({"toolResponse": {"functionResponses": [{"id": i, "name": "click", "response": {}}]}}, kind=ws.TEXT)
                self.until(lambda: sum("toolResponse" in m for m in g.got) == 2)
                g.peers[0].tell(dict(DONE, usageMetadata=USAGE))
                while "serverContent" not in peer.hear():
                    pass
                with mock.patch.object(live, "USAGE_WAIT", 0.5):
                    self.ask(peer, "next", ends=False)
                    while "toolCall" not in peer.hear():
                        pass
                    time.sleep(0.2)
                    peer.tell({"toolResponse": {"functionResponses": [{"id": "c1", "name": "click", "response": {}}]}}, kind=ws.TEXT)
                    self.until(lambda: len(r.calls("u1")) >= 4)
                calls = {c["live"]["turn"]: c for c in r.calls("u1")}
                self.assertEqual((calls[3]["reply"]["end"], calls[3]["reply"]["usage"], calls[3].get("cost_usd")), ("not answered", None, None))
                self.assertNotIn("usage_unreported", calls[4]["live"])
                self.assertAlmostEqual(calls[4]["cost_usd"], COST)
                state = self.ledger.state()
                self.assertAlmostEqual(state["spent_usd"], 3 * COST)
                self.assertEqual(state["unsettled_usd"], 0)

    def test_a_report_that_comes_before_the_next_reply_is_the_unanswered_turns_own(self):
        two = {"toolCall": {"functionCalls": [{"id": i, "name": "click", "args": {}} for i in ("a", "b")]}}
        g = self.google(lambda peer, n: peer.tell(dict(two, usageMetadata=USAGE)))
        r = self.relay(g, cap=5.0)
        peer = self.open(r)
        self.ask(peer, ends=False)
        peer.hear()
        with mock.patch.object(live, "EXTRA_WAIT", 0.3), mock.patch.object(live, "USAGE_WAIT", 3.0):
            for i in "ab":
                peer.tell({"toolResponse": {"functionResponses": [{"id": i, "name": "click", "response": {}}]}}, kind=ws.TEXT)
            self.until(lambda: sum("toolResponse" in m for m in g.got) == 2)
            g.peers[0].tell(dict(DONE, usageMetadata=USAGE))
            self.calls(r, 2)
            time.sleep(1.0)
            g.peers[0].tell({"usageMetadata": USAGE})
            rec = self.calls(r, 3)[2]
        self.assertEqual((rec["live"]["turn"], rec["reply"]["end"], rec["live"].get("late")), (3, "not answered", None))
        self.assertAlmostEqual(rec["cost_usd"], COST)
        self.assertEqual(self.ledger.state()["unsettled_usd"], 0)

    def test_a_report_of_a_turn_that_gave_its_booking_back_is_paid(self):
        g = self.google(lambda peer, n: peer.tell({"toolCall": {"functionCalls": [{"id": i, "name": "x", "args": {}} for i in "ab"]},
                                                   "usageMetadata": USAGE}) if n == 1 else peer.tell(CALL, dict(DONE, usageMetadata=USAGE)))
        r = self.relay(g, cap=5.0)
        peer = self.open(r)
        self.ask(peer, ends=False)
        peer.hear()
        with mock.patch.object(live, "EXTRA_WAIT", 0.3), mock.patch.object(live, "USAGE_WAIT", 0.2):
            for i in "ab":
                peer.tell({"toolResponse": {"functionResponses": [{"id": i, "name": "x", "response": {}}]}}, kind=ws.TEXT)
                time.sleep(0.05)
            g.peers[0].tell(CALL, dict(DONE, usageMetadata=USAGE))
            self.calls(r, 3)
            self.ask(peer, "next")
            self.calls(r, 4)
            g.peers[0].tell({"usageMetadata": USAGE})
            late = self.calls(r, 5)[4]
        self.assertNotIn("reported_again", late["live"])
        self.assertAlmostEqual(late["cost_usd"], COST)
        self.assertAlmostEqual(self.ledger.state()["spent_usd"], 4 * COST)

    def test_a_bare_end_with_a_report_after_a_paid_turn_is_a_reply_of_its_own(self):
        g = self.google()
        r = self.relay(g, cap=5.0)
        peer = self.open(r)
        self.ask(peer)
        g.peers[0].tell(dict(DONE, usageMetadata=USAGE))
        self.assertAlmostEqual(self.calls(r, 2)[1]["cost_usd"], COST)

    def test_a_key_of_a_letter_or_two_does_not_spoil_what_the_provider_says(self):
        with mock.patch(f"{__name__}.KEY", "e"):
            r = self.relay(self.google())
        self.assertIn(CALL, self.ask(self.open(r)))

    def test_what_a_tool_adds_to_the_prompt_and_the_replys_own_limit_are_in_the_money(self):
        more = dict(USAGE, toolUsePromptTokenCount=700)
        self.assertEqual(live.usage_of(more)["input"], live.usage_of(USAGE)["input"] + 700)
        booked = []
        for config in ({}, {"generationConfig": {"maxOutputTokens": 10}}):
            r = self.relay(self.google(), cap=5.0)
            self.ask(self.open(r, **config))
            booked.append(self.calls(r, 1)[0]["booked_usd"])
        self.assertLess(booked[1], booked[0] / 2)

    def test_a_judges_route_opens_no_live_session(self):
        r = self.relay(self.google())
        with self.assertRaises(ws.Rejected):
            self.dial(r, "u1-judge")

    def test_a_wait_for_money_that_a_full_minute_keeps_pausing_ends_its_session_and_not_the_run(self):
        r = self.relay(self.google(), cap=1.0, minute=30000)
        self.ledger.reserve(0.99)
        stop = threading.Event()

        def fill():
            while not stop.is_set():
                self.ledger.send(30000, went=True)
                time.sleep(0.35)
        with mock.patch.object(live, "ROOM_WAIT", 60), mock.patch.object(live, "PACE_WAIT", 2.0), mock.patch.object(ledger, "MINUTE", 0.2):
            peer = self.open(r)
            began = time.time()
            filling = threading.Thread(target=fill, daemon=True)
            filling.start()
            peer.tell(START, say("x" * 3000), END, kind=ws.TEXT)
            self.assertIn("for the money that calls in flight hold", self.told(peer)[1])
            stop.set()
            filling.join(5)
        self.assertGreater(time.time() - began, 1.8)
        self.assertFalse(self.ledger.closed())
        rec = r.calls("u1")[0]
        self.assertEqual((rec["status"], rec["refused"]), (402, "wait"))
        name, why = relay.failure([{"status": 200, "t0": 1}, rec])
        self.assertEqual((name, why), (ledger.WAIT_ERROR, rec["error"]))
        self.assertEqual(classify.from_verdict(name, None), classify.SPENDING_CAP)
        self.assertNotEqual(name, pace.RATE_LIMITED)
        self.assertFalse(os.path.exists(os.path.join(r.dir, relay.FATAL)))
        self.assertIsNone(relay.failure([rec, {"status": 200, "t0": time.time() + 9}]))

    def test_a_long_line_for_the_minute_leaves_the_whole_wait_for_money(self):
        for full in (True, False):
            with self.subTest(full=full):
                r = self.relay(self.google(), cap=1.0, minute=30000)
                real, state = ledger.Ledger.queue, {"behind": True}

                def queue(led, tokens, who):
                    return (None, False, full) if state["behind"] else real(led, tokens, who)
                with mock.patch.object(live, "ROOM_WAIT", 1.5), mock.patch.object(live, "PACE_WAIT", 1.0), \
                        mock.patch.object(ledger.Ledger, "queue", queue):
                    peer = self.open(r)
                    self.ask(peer, ends=False)
                    time.sleep(2.5)
                    held, _ = self.ledger.reserve(0.99)
                    state["behind"] = False
                    time.sleep(0.6)
                    self.assertFalse(self.ledger.closed())
                    self.assertFalse(r.calls("u1"))
                    self.ledger.release(held)
                    self.assertEqual(self.calls(r, 1)[0]["status"], 200)

    def test_a_client_that_breaks_off_while_the_provider_reads_nothing_ends_the_session(self):
        stop = threading.Event()
        self.addCleanup(stop.set)
        g = self.google(lambda peer, n: (peer.tell(CALL, dict(DONE, usageMetadata=USAGE)), stop.wait(40)))
        r = self.relay(g)
        peer = self.open(r)
        self.ask(peer)
        picture = json.dumps({"realtimeInput": {"video": {"data": "A" * 1_000_000, "mimeType": "image/jpeg"}}}).encode()
        with mock.patch.object(live, "BACKLOG", 1 << 20), mock.patch.object(live, "CLOSE_WAIT", 0.5), mock.patch.object(live, "DRAIN", 0.5):
            for _ in range(40):
                peer.peer.send(ws.TEXT, picture)
            until = time.time() + 3
            while peer.peer.out and time.time() < until:
                peer.peer.flush()
            self.assertTrue(peer.peer.out)
            peer.peer.sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            peer.peer.sock.close()
            g.peers[0].tell(CALL)
            self.until(lambda: os.path.exists(os.path.join(r.dir, live.SESSIONS)), 8)

    def test_a_key_refused_while_the_session_already_ends_settles_every_turn_and_stops_the_run(self):
        for reason, status in (("API key expired. Please renew the API key.", 401), ("models/x is not found", 404)):
            with self.subTest(reason=reason):
                g = self.google(lambda peer, n: None)
                r = self.relay(g, cap=5.0, max_calls=2)
                peer = self.open(r)
                self.ask(peer, "one", ends=False)
                self.ask(peer, "two", ends=False)
                self.until(lambda: g.turns == 2)
                self.ask(peer, "three", ends=False)
                self.until(lambda: any(c.get("refused") for c in r.calls("u1")))
                g.peers[0].hang_up(1008, reason)
                self.assertEqual([c["status"] for c in self.calls(r, 3)], [402, status, status])
                state = self.ledger.state()
                self.assertEqual((state["held_usd"], state["unsettled_usd"], state["spent_usd"]), (0, 0, 0))
                self.assertTrue(os.path.exists(os.path.join(r.dir, relay.FATAL)))

    def test_a_turn_that_cannot_be_put_down_leaves_the_others_settled(self):
        g = self.google(lambda peer, n: None)
        r = self.relay(g, cap=5.0)
        peer = self.open(r)
        for n in range(3):
            self.ask(peer, f"question {n}", ends=False)
        self.until(lambda: g.turns == 3)
        real, broken = live.Session._write, []

        def write(session, rec):
            if not broken:
                broken.append(rec)
                raise OSError("no space left")
            real(session, rec)
        with mock.patch.object(live.Session, "_write", write):
            g.peers[0].hang_up(1008, "API key expired")
            self.until(lambda: os.path.exists(os.path.join(r.dir, live.SESSIONS)))
        self.assertEqual(len(broken), 1)
        self.assertEqual(self.ledger.state()["held_usd"], 0)
        self.assertEqual(len(r.calls("u1")), 2)

    def unread(self):
        stop = threading.Event()
        self.addCleanup(stop.set)
        g = self.google(lambda peer, n: (peer.tell(CALL, dict(DONE, usageMetadata=USAGE)), stop.wait(40)))
        r = self.relay(g)
        sessions, look = [], live.Session._look
        watched = mock.patch.object(live.Session, "_look", lambda s: (sessions.append(s) if s not in sessions else None, look(s))[1])
        watched.start()
        self.addCleanup(watched.stop)
        peer = self.open(r)
        self.ask(peer)
        return r, peer, sessions[0]

    def test_a_client_that_hangs_up_while_the_provider_reads_nothing_ends_the_session(self):
        r, peer, session = self.unread()
        picture = {"realtimeInput": {"video": {"data": "A" * 200_000, "mimeType": "image/jpeg"}}}
        with mock.patch.object(live, "BACKLOG", 100_000), mock.patch.object(live, "DRAIN", 0.5):
            for _ in range(200):
                peer.tell(picture, kind=ws.TEXT)
                time.sleep(0.01)
                if len(session.up.out) > 100_000:
                    break
            self.assertGreater(len(session.up.out), 100_000)
            peer.drop()
            self.until(lambda: os.path.exists(os.path.join(r.dir, live.SESSIONS)), 6)

    def test_a_provider_that_reads_nothing_for_a_calls_limit_ends_the_session(self):
        r, peer, session = self.unread()
        r.upstream.pool.timeout = 1.0
        picture = json.dumps({"realtimeInput": {"video": {"data": "A" * 1_000_000, "mimeType": "image/jpeg"}}}).encode()
        with mock.patch.object(live, "BACKLOG", 1 << 20):
            for _ in range(30):
                peer.peer.send(ws.TEXT, picture)
            until = time.time() + 6
            while not session.over and time.time() < until:
                peer.peer.flush()
                time.sleep(0.01)
        self.assertIn("read nothing for 1 s", session.over["reason"])

    def test_an_upgrade_that_trickles_in_has_one_limit_in_all(self):
        server = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(server.close)

        def trickle():
            conn, _ = server.accept()
            try:
                for b in b"HTTP/1.1 101 Switching Protocols\r\n" * 9:
                    conn.sendall(bytes([b]))
                    time.sleep(0.1)
            except OSError:
                pass
            conn.close()
        threading.Thread(target=trickle, daemon=True).start()
        began = time.time()
        with self.assertRaises(TimeoutError):
            ws.dial("127.0.0.1", server.getsockname()[1], False, "/", {}, 0.6)
        self.assertLess(time.time() - began, 2)

    def test_a_provider_that_closes_while_a_turn_waits_is_in_the_units_calls(self):
        g = self.google()
        r = self.relay(g, minute=30000)
        self.ledger.send(30000, went=True)
        peer = self.open(r)
        self.ask(peer, ends=False)
        self.until(lambda: json.load(open(self.ledger.path)).get("line"))
        g.peers[0].hang_up(1011, "currently unavailable")
        rec = self.calls(r, 1)[0]
        self.assertEqual(rec["status"], 502)
        self.assertIn("while a turn waited: currently unavailable", rec["error"])
        self.assertEqual(relay.failure([rec])[0], "NetworkConnectionError")

    def test_the_key_goes_to_an_https_address_over_tls_alone(self):
        r = self.relay(self.google())
        for base, port, secure in (("https://live.example/v1beta", 443, True), ("https://live.example:8443/v1beta", 8443, True), ("http://127.0.0.1:9/v1beta", 9, False)):
            peer = self.dial(r)
            with self.subTest(base=base), mock.patch.object(r.upstream, "base", base), mock.patch.object(ws, "dial", side_effect=OSError("not here")) as dial:
                peer.tell(setup(), kind=ws.TEXT)
                self.assertIn("could not reach", self.told(peer)[1])
                self.assertEqual(dial.call_args.args[1:3], (port, secure))
        plain = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(plain.close)
        seen = []

        def take():
            conn, _ = plain.accept()
            conn.settimeout(3)
            seen.append(conn.recv(65536))
            conn.close()
        reader = threading.Thread(target=take, daemon=True)
        reader.start()
        with self.assertRaises(OSError):
            ws.dial("127.0.0.1", plain.getsockname()[1], True, "/", {"x-goog-api-key": KEY}, 3)
        reader.join(5)
        self.assertNotIn(KEY.encode(), seen[0])
        self.assertEqual(seen[0][:1], b"\x16")

    def test_sound_in_the_prompt_is_priced_as_sound(self):
        heard = {"promptTokenCount": 1000, "promptTokensDetails": [{"modality": "AUDIO", "tokenCount": 400}, {"modality": "IMAGE", "tokenCount": 100}],
                 "responseTokenCount": 0, "cachedContentTokenCount": 7}
        usage = live.usage_of(heard)
        self.assertEqual((usage["input_audio"], usage["input_image"], usage["cached"]), (400, 100, 7))
        self.assertAlmostEqual(live.cost_of(ROW, usage), (500 * ROW["input"] + 400 * ROW["audio_input"] + 100 * ROW["image_input"]) / 1e6)

    def test_what_a_websocket_may_not_say_is_refused(self):
        for raw in (b"\xc1\x00", b"\x09\x00", b"\x89\x7e\x00\x80" + b"x" * 128, b"\x80\x01x", b"\x01\x01x\x01\x01x"):
            with self.subTest(raw=raw[:4]):
                a, b = socket.socketpair()
                self.addCleanup(a.close)
                self.addCleanup(b.close)
                b.sendall(raw)
                with self.assertRaises(ws.ProtocolError):
                    ws.Peer(a, True).receive()
        with self.assertRaises(ValueError):
            server = socket.create_server(("127.0.0.1", 0))
            self.addCleanup(server.close)
            ws.dial("127.0.0.1", server.getsockname()[1], False, "/", {"x": "a\r\nb: c"}, 2)

    def test_an_upgrade_with_another_accept_key_is_no_session(self):
        server = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(server.close)

        def answer():
            conn, _ = server.accept()
            conn.recv(65536)
            conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nSec-WebSocket-Accept: another\r\n\r\n")
            conn.settimeout(3)
            try:
                closed.append(conn.recv(10))
            except OSError as e:
                closed.append(e)
            conn.close()
        closed, real, kept = [], socket.create_connection, []
        reader = threading.Thread(target=answer, daemon=True)
        reader.start()
        with mock.patch.object(ws.socket, "create_connection", lambda *a, **kw: kept.append(real(*a, **kw)) or kept[0]), \
                self.assertRaisesRegex(ConnectionError, "not valid"):
            ws.dial("127.0.0.1", server.getsockname()[1], False, "/", {}, 3)
        reader.join(5)
        self.assertEqual((closed, kept[0].fileno()), ([b""], -1))

    def test_a_late_report_of_a_turn_that_gave_its_minute_back_is_counted_in_it(self):
        g = self.google(lambda peer, n: peer.tell({"toolCall": {"functionCalls": [{"id": i, "name": "x", "args": {}} for i in "ab"]},
                                                   "usageMetadata": USAGE}) if n == 1 else peer.tell(CALL, dict(DONE, usageMetadata=USAGE)))
        r = self.relay(g, minute=500000)
        peer = self.open(r)
        self.ask(peer, ends=False)
        peer.hear()
        with mock.patch.object(live, "EXTRA_WAIT", 0.3), mock.patch.object(live, "USAGE_WAIT", 0.2):
            for i in "ab":
                peer.tell({"toolResponse": {"functionResponses": [{"id": i, "name": "x", "response": {}}]}}, kind=ws.TEXT)
                time.sleep(0.05)
            g.peers[0].tell(CALL, dict(DONE, usageMetadata=USAGE))
            self.calls(r, 3)
            g.peers[0].tell({"usageMetadata": USAGE})
            self.calls(r, 4)
        self.assertEqual([m[2] for m in json.load(open(self.ledger.path))["minute"]], [24000] * 3)

    def test_a_minute_that_cannot_be_given_back_keeps_no_money(self):
        r = self.relay(self.google(), cap=5.0, minute=500000)
        session = live.Session(r, None, "u1")
        turn = live.Turn(1, "text", [], {})
        turn.minute, turn.booking = self.ledger.send(10), self.ledger.reserve(1.0)[0]
        with mock.patch.object(ledger.Ledger, "sent", side_effect=ledger.Unavailable("gone")):
            session._unsent(turn)
        self.assertEqual(self.ledger.state()["held_usd"], 0)

    def test_the_minute_is_never_shorter_than_the_providers(self):
        self.assertGreaterEqual(ledger.MINUTE, 60)

    def test_a_refused_session_leaves_the_line_before_its_last_reply_ends(self):
        g = self.google(lambda peer, n: peer.tell(CALL))
        with mock.patch.object(live, "WAITING", 100_000), mock.patch.object(live, "DRAIN", 20.0):
            r = self.relay(g, minute=60000)
            line = lambda: json.load(open(self.ledger.path)).get("line") or []
            peer = self.open(r)
            self.ask(peer, ends=False)
            self.assertEqual(peer.hear(), CALL)
            self.ledger.send(60000, went=True)
            self.ask(peer, "next", ends=False)
            self.until(line)
            for _ in range(20):
                peer.tell(say("x" * 10000), kind=ws.TEXT)
            began = time.time()
            self.until(lambda: not line(), 5)
        self.assertLess(time.time() - began, 3)

    def test_the_quarter_of_an_hour_starts_anew_when_another_was_first(self):
        r = self.relay(self.google(), minute=30000)
        real, first = ledger.Ledger.queue, [True]
        with mock.patch.object(ledger.Ledger, "queue", lambda led, tokens, who: (None, first[0], True)), mock.patch.object(live, "PACE_WAIT", 1.5):
            peer = self.open(r)
            self.ask(peer, ends=False)
            time.sleep(1.0)
            first[0] = False
            time.sleep(0.7)
            first[0] = True
            time.sleep(0.8)
            self.assertEqual(r.calls("u1"), [])
            self.assertIn("was the next to go", self.told(peer)[1])

    def test_a_stop_ends_a_waiting_turn_and_leaves_no_socket(self):
        g = self.google()
        r = self.relay(g, minute=30000)
        self.ledger.send(30000, went=True)
        peer = self.open(r)
        self.ask(peer, ends=False)
        self.until(lambda: json.load(open(self.ledger.path)).get("line"))
        began = time.time()
        r.stop()
        self.assertLess(time.time() - began, 6)
        self.until(lambda: g.peers[0].peer.ended, 5)
        self.assertEqual(json.load(open(self.ledger.path)).get("line"), [])

    def test_a_unit_asked_to_stop_ends_its_waiting_turn(self):
        g = self.google()
        r = self.relay(g, minute=30000)
        self.ledger.send(30000, went=True)
        peer = self.open(r)
        self.ask(peer, ends=False)
        self.until(lambda: json.load(open(self.ledger.path)).get("line"))
        with mock.patch.object(r, "_asked", lambda: True):
            self.assertIn("asked to stop", self.told(peer)[1])
        self.assertEqual((g.turns, json.load(open(self.ledger.path)).get("line")), (0, []))

    def test_both_sockets_are_closed_with_the_session(self):
        r, peer, session = self.unread()
        peer.hang_up()
        self.until(lambda: os.path.exists(os.path.join(r.dir, live.SESSIONS)))
        self.until(lambda: session.up.sock.fileno() == -1, 5)

    def test_a_late_report_is_no_longer_missing_from_the_sessions_count(self):
        go = threading.Event()
        g = self.google(lambda peer, n: (peer.tell(CALL, DONE), go.wait(5), peer.tell({"usageMetadata": USAGE})))
        r = self.relay(g)
        peer = self.open(r)
        with mock.patch.object(live, "USAGE_WAIT", 0.1):
            self.ask(peer)
            self.calls(r, 1)
            go.set()
            self.calls(r, 2)
        peer.hang_up()
        self.until(lambda: os.path.exists(os.path.join(r.dir, live.SESSIONS)))
        self.assertEqual(self.sessions(r)[0]["usage_unreported"], 0)

    def test_a_wait_for_money_given_up_is_the_runs_interruption_everywhere(self):
        self.assertEqual(job.feed_outcome("pass", None, (ledger.WAIT_ERROR, "waited"))["outcome"], "budget")
        self.assertTrue(rerun.interrupted({"exception_info": {"exception_type": ledger.WAIT_ERROR}}))

    def test_an_address_under_a_path_keeps_it(self):
        g = self.google()
        for base, path in (("/v1beta", live.PATH), ("", live.PATH), ("/gateway/gemini/v1beta/", "/gateway/gemini" + live.PATH), ("/gateway/v1", "/gateway" + live.PATH),
                           ("/v1alpha", live.PATH), ("/v1beta/openai/", live.PATH)):
            with self.subTest(base=base):
                r = self.relay(g)
                with mock.patch.object(r.upstream, "base", g.base.removesuffix("/v1beta") + base):
                    self.open(r)
                self.assertEqual(g.heads[-1][0], f"GET {path} HTTP/1.1")

    def test_a_stop_ends_the_dial_of_a_silent_endpoint(self):
        silent = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(silent.close)
        r = self.relay(self.google())
        peer = self.dial(r)
        with mock.patch.object(r.upstream, "base", f"http://127.0.0.1:{silent.getsockname()[1]}/v1beta"):
            peer.tell(setup(), kind=ws.TEXT)
            conn, _ = silent.accept()
            self.addCleanup(conn.close)
            conn.recv(65536)
            began = time.time()
            r.stop()
            self.assertIsNone(peer.hear(6))
        self.assertLess(time.time() - began, 5)
        self.assertEqual(r.calls("u1"), [])

    def test_a_slow_upgrade_within_its_time_is_waited_for(self):
        port = self.upgrades("HTTP/1.1 101 Switching ", "Protocols\r\n", "Sec-WebSocket-Accept: ACCEPT\r\n\r\n", pause=0.3)
        with mock.patch.object(ws, "LOOK", 0.05):
            peer = ws.dial("127.0.0.1", port, False, "/", {}, 5)
        self.addCleanup(peer.sock.close)
        self.assertFalse(peer.ended)

    def test_a_clock_set_back_does_not_hold_the_minute_or_the_line(self):
        self.relay(self.google(), minute=30000)
        led, now = self.ledger, time.time()
        with mock.patch.object(ledger.time, "time", lambda: now + 3600):
            led.send(30000, went=True)
            self.assertEqual(led.queue(1000, "gone"), (None, True, True))
        self.assertTrue(led.queue(30000, "u1")[0])
        led.leave("u1")
        with mock.patch.object(ledger.time, "time", lambda: now - 2):
            self.assertEqual(led.queue(30000, "u2"), (None, True, True))

    def test_a_context_past_the_window_is_booked_as_the_window(self):
        r = self.relay(self.google(), cap=50.0)
        self.ask(self.open(r), "x" * 700_000)
        booked = self.calls(r, 1)[0]["booked_usd"]
        self.assertLess(booked, live.WINDOW * ROW["input"] / 1e6 + 0.06)
        self.assertGreater(booked, live.WINDOW * ROW["input"] / 1e6)

    def test_a_limit_on_calls_alone_needs_the_clients_own_activity(self):
        for more in ({"max_calls": 5}, {"cap": 5.0}):
            with self.subTest(more=more):
                r = self.relay(self.google(), **more)
                peer = self.dial(r)
                peer.tell(setup(realtimeInputConfig={}), kind=ws.TEXT)
                self.assertIn("a session that decides itself when to answer", self.told(peer)[1])

    def test_a_live_prompt_past_a_size_is_priced_at_its_rates(self):
        row = dict(ROW, above=[{"tokens": 20000, "input": 7.5}])
        r = self.relay(self.google(), prices={MODEL: row})
        self.ask(self.open(r))
        self.assertGreater(self.calls(r, 1)[0]["cost_usd"], 20000 * 7.5 / 1e6)

    def upgrades(self, *parts, pause=0.0):
        server, kept = socket.create_server(("127.0.0.1", 0)), []
        self.addCleanup(server.close)

        def answer():
            conn, _ = server.accept()
            kept.append(conn)
            key = re.search(rb"Sec-WebSocket-Key: (\S+)", conn.recv(65536))[1].decode()
            for part in parts:
                time.sleep(pause)
                conn.sendall(part.replace("ACCEPT", ws.accept(key)).encode())
        threading.Thread(target=answer, daemon=True).start()
        self.addCleanup(lambda: [c.close() for c in kept])
        return server.getsockname()[1]

    def test_an_upgrade_with_an_extension_is_no_session(self):
        head = "HTTP/1.1 101 Switching Protocols\r\nSec-WebSocket-Accept: ACCEPT\r\n"
        port = self.upgrades(head + "Sec-WebSocket-Extensions: permessage-deflate\r\n\r\n")
        with self.assertRaisesRegex(ConnectionError, "not valid"):
            ws.dial("127.0.0.1", port, False, "/", {}, 3)

    def test_a_wait_for_money_given_up_is_not_tried_again(self):
        self.assertFalse(retries.retryable({"exception_info": {"exception_type": ledger.WAIT_ERROR}}))

    def test_a_live_turn_waits_for_money_as_long_as_any_call(self):
        self.assertEqual(live.ROOM_WAIT, ledger.WAIT)

    def test_an_answer_that_names_no_known_tool_ends_the_wait_for_it(self):
        for answer in ([{"id": "zz", "name": "click", "response": {}}], [{"name": "click", "response": {}}], []):
            with self.subTest(answer=answer):
                r = self.relay(self.google(lambda peer, n: peer.tell(CALL)))
                r.upstream.pool.timeout = 0.6
                peer = self.open(r)
                self.ask(peer, ends=False)
                self.assertEqual(peer.hear(), CALL)
                peer.tell({"toolResponse": {"functionResponses": [dict(a, scheduling="SILENT") for a in answer]}}, kind=ws.TEXT)
                self.assertIn("sent nothing for 0.6 s", self.told(peer)[1])

    def test_the_first_in_line_gives_its_place_up_at_once_however_it_ends(self):
        for how in ("client", "provider", "relay"):
            with self.subTest(how=how):
                g = self.google()
                r = self.relay(g, cap=1.0, minute=30000)
                held = self.ledger.send(30000, went=True)
                broken, look = threading.Event(), live.Session._look

                def breaks(session):
                    if broken.is_set() and session.tag == "u1":
                        raise RuntimeError("broken")
                    look(session)
                with mock.patch.object(live.Session, "_look", breaks):
                    line = lambda: [w[0] for w in json.load(open(self.ledger.path)).get("line") or []]
                    peers = [self.open(r, "u1"), self.open(r, "u2")]
                    for n, peer in enumerate(peers, 1):
                        peer.tell(START, say("x" * 3000), END, kind=ws.TEXT)
                        until = time.time() + 5
                        while len(line()) < n and time.time() < until:
                            time.sleep(0.01)
                    first, second = line()
                    self.assertEqual(g.turns, 0)
                    {"client": peers[0].drop, "provider": g.peers[0].drop, "relay": broken.set}[how]()
                    began = time.time()
                    while first in line() and time.time() - began < 5:
                        time.sleep(0.01)
                    self.assertLess(time.time() - began, 1)
                    self.assertEqual(line(), [second])
                    self.ledger.sent(held, 0)
                    self.calls(r, 1, "u2")
                    self.assertLess(time.time() - began, 3)
                self.assertEqual([c["status"] for c in r.calls("u2")], [200])

    def test_a_client_that_leaves_with_a_reply_on_its_way_gives_up_its_place_at_once(self):
        g = self.google(lambda peer, n: peer.tell(CALL))
        r = self.relay(g, minute=60000)
        line = lambda: json.load(open(self.ledger.path)).get("line") or []
        peer = self.open(r)
        self.ask(peer, ends=False)
        self.assertEqual(peer.hear(), CALL)
        self.ledger.send(60000, went=True)
        peer.tell(START, say("next"), END, kind=ws.TEXT)
        until = time.time() + 5
        while not line() and time.time() < until:
            time.sleep(0.01)
        peer.drop()
        began = time.time()
        while line() and time.time() - began < 5:
            time.sleep(0.01)
        self.assertLess(time.time() - began, 1)

    def test_a_client_that_leaves_the_line_gives_up_its_place(self):
        g = self.google()
        r = self.relay(g, minute=30000)
        self.ledger.send(30000, went=True)
        first, second = self.open(r, "u1"), self.open(r, "u2")
        line = lambda: json.load(open(self.ledger.path)).get("line") or []
        for n, peer in enumerate((first, second), 1):
            peer.tell(START, say("go"), END, kind=ws.TEXT)
            until = time.time() + 5
            while len(line()) < n and time.time() < until:
                time.sleep(0.02)
        self.assertEqual(len(line()), 2)
        first.drop()
        until = time.time() + 5
        while len(line()) > 1 and time.time() < until:
            time.sleep(0.02)
        self.assertEqual(len(line()), 1)

    def test_a_provider_that_goes_silent_ends_the_session(self):
        r = self.relay(self.google(lambda peer, n: None))
        r.upstream.pool.timeout = 0.5
        peer = self.open(r)
        self.ask(peer, ends=False)
        self.assertIn("sent nothing for 0.5 s", self.told(peer)[1])
        self.assertEqual(self.calls(r, 1)[0]["status"], 502)

    def test_a_key_in_the_providers_reason_reaches_no_one_whole_or_cut(self):
        for quoted in (KEY, KEY[:9]):
            with self.subTest(quoted=quoted):
                g = self.google(lambda peer, n: peer.hang_up(1008, "refused for " + quoted))
                r = self.relay(g)
                peer = self.open(r)
                self.ask(peer, ends=False)
                self.assertNotIn(KEY[:9], self.told(peer)[1])
                r.stop()
                for name in ("u1.jsonl", live.SESSIONS):
                    with open(os.path.join(r.dir, name)) as f:
                        self.assertNotIn(KEY[:9], f.read())

    def test_the_callers_own_credentials_stay_here(self):
        g = self.google()
        r = self.relay(g)
        peer = self.dial(r, Authorization="Bearer mine", Cookie="mine=1")
        peer.tell(setup(), kind=ws.TEXT)
        self.assertEqual(peer.hear(), {"setupComplete": {}})
        self.assertNotIn("mine", json.dumps(g.heads))

    def test_a_frame_masked_the_wrong_way_or_too_long_is_refused(self):
        for masks, sent, code in ((True, ws.frame(ws.TEXT, b"x", False), 1002), (False, ws.frame(ws.TEXT, b"x", True), 1002),
                                  (False, bytes([0x80 | ws.TEXT, 11]), 1009),
                                  (False, bytes([ws.TEXT, 6]) + b"x" * 6 + bytes([0x80, 6]) + b"x" * 6, 1009)):
            with self.subTest(code=code, sent=sent[:2]), mock.patch.object(ws, "MAX_MESSAGE", 10):
                a, b = socket.socketpair()
                self.addCleanup(a.close)
                self.addCleanup(b.close)
                b.sendall(sent)
                time.sleep(0.02)
                with self.assertRaises(ws.ProtocolError) as refused:
                    ws.Peer(a, not masks if code == 1002 else True).receive()
                self.assertEqual(refused.exception.code, code)

    @unittest.skipUnless(shutil.which("openssl"), "openssl makes the certificate")
    def test_an_endpoint_with_a_certificate_nobody_vouches_for_is_not_told_the_key(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        key, cert = os.path.join(tmp, "k"), os.path.join(tmp, "c")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=localhost",
                        "-addext", "subjectAltName=DNS:localhost", "-keyout", key, "-out", cert], check=True, capture_output=True)
        served = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        served.load_cert_chain(cert, key)
        listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)
        heard = []

        def serve():
            while True:
                try:
                    conn, _ = listener.accept()
                except OSError:
                    return
                try:
                    with served.wrap_socket(conn, server_side=True) as tls:
                        heard.append(tls.recv(4096))
                except OSError:
                    pass

        threading.Thread(target=serve, daemon=True).start()
        port = listener.getsockname()[1]
        with self.assertRaises(ssl.SSLCertVerificationError):
            ws.dial("localhost", port, True, live.PATH, {live.KEY_HEADER: KEY}, 5)
        self.assertEqual(heard, [])
        with self.assertRaises(ConnectionError):
            ws.dial("localhost", port, True, live.PATH, {}, 5, ssl.create_default_context(cafile=cert))
        self.assertEqual(len(heard), 1)

    def test_the_address_an_agent_is_given(self):
        self.assertEqual(live.address("http://127.0.0.1:81/u1/v1"), "ws://127.0.0.1:81/u1" + live.PATH)
        self.assertIn("live_url", definitions.MODEL_SLOTS)


if __name__ == "__main__":
    unittest.main()
