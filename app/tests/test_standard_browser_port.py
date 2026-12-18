"""The browser port's layer (``nullius.standard.protocols.browser_port``) over a stand-in child MCP server: only the
allowed tools are listed and reach the child, every call is logged without its arguments, a child that exits, hangs
or answers past the line bound makes a call fail and a late or doubled answer never answers another call; a navigation
to anything but an http or https address, and a ``browser_tabs`` call that would open a tab or name an address or a
context, are refused before the child, and ``browser_tabs`` is listed without them; with a step budget, each acting call the
layer accepts takes one step, its answer says the steps left, any acting call past the budget is refused before the child
while a reading call is still answered, and the progress file is rewritten whole at each change; the unit's
folder goes with its owner, however it ends; the browser reaches only through its proxy, which lets through the
local destinations its caller names, and public addresses when it says so, records each request where it names, and
ends with the unit. No Node, no Chromium."""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import IO
from unittest import mock

from nullius.standard.protocols import browser_port as bp

CHILD = r'''
import json, os, sys, time
SEEN = os.environ["CHILD_SEEN"]
NAMES = ("browser_navigate", "browser_snapshot", "browser_click", "browser_type", "browser_press_key",
         "browser_navigate_back", "browser_select_option", "browser_handle_dialog", "browser_wait_for",
         "browser_evaluate", "browser_run_code_unsafe", "browser_drag") + (
    ("browser_navigate",) if os.environ.get("CHILD_TWICE") else ())
TOOLS = [{"name": n, "description": "the " + n, "inputSchema": {"type": "object", "properties": {"url": {"type": "string"}}}}
         for n in NAMES]
TABS = {"type": "object", "properties": {
    "action": {"type": "string", "enum": ["list", "new", "close", "select"], "description": "Operation to perform"},
    "index": {"type": "number", "description": "Tab index"},
    "url": {"type": "string", "description": "URL to navigate to in the new tab, used for new."},
    "isolatedContext": {"type": "string", "description": "Name of an isolated browser context"}},
    "required": ["action"], "additionalProperties": False, "$schema": "http://json-schema.org/draft-07/schema#"}
match os.environ.get("CHILD_TABS"):                     # a pin whose browser_tabs is shaped otherwise
    case "no-enum":
        TABS["properties"]["action"] = {"type": "string"}
    case "no-select":
        TABS["properties"]["action"]["enum"] = ["list", "new", "close"]
    case "url-required":
        TABS["required"] = ["action", "url"]
    case "no-properties":
        TABS = {"type": "object"}
TOOLS.append({"name": "browser_tabs", "description": "the browser_tabs", "inputSchema": TABS})
LATE = float(os.environ["CHILD_LATE"])
def send(m: dict) -> None:
    sys.stdout.write(json.dumps(m) + "\n"); sys.stdout.flush()
for line in sys.stdin:
    m = json.loads(line)
    method, rid = m.get("method"), m.get("id")
    with open(SEEN, "a") as f:
        f.write(json.dumps(m) + "\n")
    if rid is None:
        continue
    if method == "initialize":
        send({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})
        send({"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                                                      "serverInfo": {"name": "stand-in", "version": "0"}}})
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}})
    elif method == "tools/call":
        url = (m["params"].get("arguments") or {}).get("url")
        if url == "hang":
            continue
        if url == "hold":
            end = time.monotonic() + 30
            while not os.path.exists(os.environ["CHILD_RELEASE"]) and time.monotonic() < end:
                time.sleep(0.01)
        if url == "late":
            time.sleep(LATE)
            send({"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": "late answer"}]}})
            continue
        if url == "late-huge":
            time.sleep(LATE)
            send({"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": "x" * int(os.environ["CHILD_HUGE"])}]}})
            continue
        if url == "twice":
            for text in ("first", "second copy"):
                send({"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": text}]}})
            continue
        if url == "exit":
            sys.exit(3)
        if url == "fail":
            send({"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": "failed here"}],
                                                          "isError": True}})
            continue
        if url == "rich":
            send({"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": "one"},
                                                                      {"type": "text", "text": "two"}],
                                                          "structuredContent": {"page": "rich"}}})
            continue
        if url == "huge":
            send({"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": "x" * int(os.environ["CHILD_HUGE"])}]}})
            continue
        send({"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": "went to " + str(url)}]}})
'''


class Client:
    """A scripted MCP client over the layer's socket."""

    def __init__(self, path: str) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(30)
        self.sock.connect(path)
        self.reader, self.n = self.sock.makefile("rb"), 0

    def ask(self, method: str, params: dict) -> dict:
        self.n += 1
        self.sock.sendall((json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params}) + "\n").encode())
        return json.loads(self.reader.readline())

    def close(self) -> None:
        self.reader.close()
        self.sock.close()


APP = pathlib.Path(bp.__file__).resolve().parents[3]


class Layer(unittest.TestCase):
    def child(self, extra: dict[str, str]) -> tuple[list[str], dict[str, str]]:
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        child = os.path.join(self.tmp, "child.py")
        with open(child, "w") as f:
            f.write(CHILD)
        self.seen, self.log, self.path = (os.path.join(self.tmp, n) for n in ("seen.jsonl", "calls.jsonl", "sock"))
        return [sys.executable, child], {"PATH": os.environ.get("PATH", ""), "CHILD_SEEN": self.seen,
                                         "CHILD_HUGE": str(bp.LINE_BYTES + 10), "CHILD_LATE": "1.5",
                                         "CHILD_RELEASE": os.path.join(self.tmp, "release"), **extra}

    def start(self, call_seconds: float) -> None:
        self.start_with(call_seconds, None, False)

    def start_with(self, call_seconds: float, steps: int | None, progress: bool) -> None:
        argv, env = self.child({})
        self.browser = bp.Browser(argv, env, self.tmp, self.path, self.log, call_seconds, steps,
                                  os.path.join(self.tmp, "progress.json") if progress else None, self.proxy())
        self.addCleanup(self.browser.close)
        self.client = Client(self.path)
        self.addCleanup(self.client.close)
        init = self.client.ask("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
        self.assertEqual(init["result"]["serverInfo"]["name"], "browser")

    def proxy(self) -> bp.Proxy:
        """A proxy that lets nothing through, its record in the test's folder."""
        return bp.Proxy(bp.Network((), False), os.path.join(self.tmp, "egress.jsonl"))

    def seen_messages(self) -> list[dict]:
        with open(self.seen) as f:
            return [json.loads(line) for line in f]

    def calls_seen(self) -> list[str]:
        return [m["params"]["name"] for m in self.seen_messages() if m.get("method") == "tools/call"]

    def logged(self) -> list[dict]:
        with open(self.log) as f:
            return [json.loads(line) for line in f]

    def test_only_the_allowed_tools_are_listed_with_the_childs_schemas(self) -> None:
        self.start(30)
        tools = self.client.ask("tools/list", {})["result"]["tools"]
        self.assertEqual([t["name"] for t in tools], ["browser_navigate", "browser_snapshot", "browser_click",
                                                      "browser_type", "browser_press_key", "browser_navigate_back",
                                                      "browser_select_option", "browser_handle_dialog",
                                                      "browser_wait_for", "browser_tabs"])
        for tool in tools[:-1]:
            self.assertEqual(tool, {"name": tool["name"], "description": "the " + tool["name"],
                                    "inputSchema": {"type": "object", "properties": {"url": {"type": "string"}}}})

    def test_browser_tabs_is_listed_without_a_new_tab_and_otherwise_as_the_child_lists_it(self) -> None:
        self.start(30)
        [tabs] = [t for t in self.client.ask("tools/list", {})["result"]["tools"] if t["name"] == "browser_tabs"]
        self.assertEqual(tabs, {"name": "browser_tabs", "description": "List, close, or select a browser tab.",
                                "inputSchema": {
            "type": "object", "properties": {
                "action": {"type": "string", "enum": ["list", "close", "select"], "description": "Operation to perform"},
                "index": {"type": "number", "description": "Tab index"}},
            "required": ["action"], "additionalProperties": False,
            "$schema": "http://json-schema.org/draft-07/schema#"}})

    def test_a_child_whose_browser_tabs_is_not_shaped_as_the_trim_expects_fails_the_handshake(self) -> None:
        for shape in ("no-enum", "no-select", "url-required", "no-properties"):
            with self.subTest(shape=shape):
                argv, env = self.child({"CHILD_TABS": shape})
                proxy = self.proxy()
                with self.assertRaisesRegex(bp.ChildError, "browser_tabs"):
                    bp.Browser(argv, env, self.tmp, self.path, self.log, 30, None, None, proxy)
                self.assertFalse(os.path.exists(self.path))
                self.assertIsNotNone(proxy.p.poll())

    def test_browser_tabs_lists_selects_and_closes_and_nothing_else_reaches_the_child(self) -> None:
        self.start(30)
        offered = [{"action": "list"}, {"action": "select", "index": 1}, {"action": "close", "index": 1},
                   {"action": "close"}]
        for arguments in offered:
            r = self.client.ask("tools/call", {"name": "browser_tabs", "arguments": arguments})
            self.assertFalse(r["result"].get("isError"), arguments)
        refused: list[object] = [{"action": "new"}, {"action": "new", "url": "http://a/"}, {"action": "list", "url": "http://a/"},
                                 {"action": "select", "index": 0, "isolatedContext": "other"},
                                 {"action": "close", "url": None}, {"action": "duplicate"}, {"action": ["list"]}, {},
                                 {"index": 0}, "list", None]
        for arguments in refused:
            r = self.client.ask("tools/call", {"name": "browser_tabs", "arguments": arguments})
            self.assertTrue(r["result"]["isError"], arguments)
            self.assertEqual(r["result"]["content"][0]["text"],
                             "browser_tabs takes the action list, select or close and neither url nor isolatedContext: "
                             "new is not offered", arguments)
        sent = [m["params"]["arguments"] for m in self.seen_messages() if m.get("method") == "tools/call"]
        self.assertEqual(sent, offered)
        self.assertEqual([(c["tool"], c["isError"]) for c in self.logged()],
                         [("browser_tabs", False)] * len(offered) + [("browser_tabs", True)] * len(refused))

    def test_a_hidden_tool_is_refused_logged_and_never_reaches_the_child(self) -> None:
        self.start(30)
        for name in ("browser_evaluate", "browser_run_code_unsafe", "browser_drag", "nothing"):
            r = self.client.ask("tools/call", {"name": name, "arguments": {"url": "x"}})
            self.assertIn("error", r, name)
            self.assertNotIn("result", r, name)
        self.assertEqual(self.calls_seen(), [])
        lines = self.logged()
        self.assertEqual([(c["tool"], c["isError"]) for c in lines],
                         [("browser_evaluate", True), ("browser_run_code_unsafe", True), ("browser_drag", True),
                          ("nothing", True)])

    def test_each_other_allowed_tool_is_forwarded_answered_and_logged(self) -> None:
        self.start(30)
        names = ("browser_click", "browser_type", "browser_press_key", "browser_navigate_back", "browser_select_option",
                 "browser_handle_dialog", "browser_wait_for")
        for name in names:
            r = self.client.ask("tools/call", {"name": name, "arguments": {"url": name}})
            self.assertEqual(r["result"]["content"][0]["text"], "went to " + name)
        self.assertEqual(self.calls_seen(), list(names))
        self.assertEqual([(c["tool"], c["isError"]) for c in self.logged()], [(n, False) for n in names])

    def test_a_navigation_to_anything_but_an_http_or_https_address_is_refused_logged_and_never_reaches_the_child(self) -> None:
        self.start(30)
        refused: list[object] = ["javascript:fetch('/press')", "JaVaScRiPt:fetch('/press')", " javascript:alert(1)",
                                 "java\tscript:alert(1)", "java\nscript:alert(1)", "\x01javascript:alert(1)",
                                 "data:text/html,<p>x</p>", "file:///etc/passwd", "about:blank", "blob:http://a/b",
                                 "view-source:http://a/", "chrome://version", "/relative", "127.0.0.1:4321/",
                                 "http:/one-slash", "", 7, None, ["http://a/"]]
        for url in refused:
            r = self.client.ask("tools/call", {"name": "browser_navigate", "arguments": {"url": url}})
            self.assertTrue(r["result"]["isError"], url)
            self.assertIn("only http and https addresses", r["result"]["content"][0]["text"], url)
        r = self.client.ask("tools/call", {"name": "browser_navigate", "arguments": {}})
        self.assertTrue(r["result"]["isError"])
        r = self.client.ask("tools/call", {"name": "browser_navigate", "arguments": "http://a/"})
        self.assertTrue(r["result"]["isError"])
        self.assertEqual(self.calls_seen(), [])
        self.assertEqual([(c["tool"], c["isError"]) for c in self.logged()], [("browser_navigate", True)] * (len(refused) + 2))

    def test_an_http_or_https_address_in_any_case_is_forwarded_cleaned(self) -> None:
        self.start(30)
        for url, cleaned in (("http://127.0.0.1:1/", "http://127.0.0.1:1/"), ("HTTPS://a.test/x", "HTTPS://a.test/x"),
                             ("  hTtP://a.test/\n ", "hTtP://a.test/"), ("ht\ttp://a.te\nst/p\r", "http://a.test/p"),
                             ("\x00\x1fhttp://a.test/ \x7f", "http://a.test/ \x7f")):
            r = self.client.ask("tools/call", {"name": "browser_navigate", "arguments": {"url": url}})
            self.assertEqual(r["result"]["content"][0]["text"], "went to " + cleaned, repr(url))
        sent = [m["params"]["arguments"]["url"] for m in self.seen_messages() if m.get("method") == "tools/call"]
        self.assertEqual(sent, ["http://127.0.0.1:1/", "HTTPS://a.test/x", "hTtP://a.test/", "http://a.test/p",
                                "http://a.test/ \x7f"])

    def test_an_allowed_call_is_forwarded_answered_and_logged_without_its_arguments(self) -> None:
        self.start(30)
        r = self.client.ask("tools/call", {"name": "browser_navigate", "arguments": {"url": "http://127.0.0.1:1/"}})
        self.assertEqual(r["result"]["content"][0]["text"], "went to http://127.0.0.1:1/")
        self.assertEqual(r["id"], self.client.n)
        self.assertEqual(self.calls_seen(), ["browser_navigate"])
        [line] = self.logged()
        self.assertEqual(sorted(line), ["end", "isError", "start", "tool"])
        self.assertEqual((line["tool"], line["isError"]), ("browser_navigate", False))
        self.assertLessEqual(line["start"], line["end"])

    def test_once_the_child_has_exited_every_call_fails_saying_so(self) -> None:
        self.start(30)
        first = self.client.ask("tools/call", {"name": "browser_click", "arguments": {"url": "exit"}})
        self.assertTrue(first["result"]["isError"])
        again = self.client.ask("tools/call", {"name": "browser_snapshot", "arguments": {}})
        self.assertTrue(again["result"]["isError"])
        self.assertIn("exited", again["result"]["content"][0]["text"])
        self.assertEqual([c["isError"] for c in self.logged()], [True, True])

    def test_a_call_the_child_does_not_answer_is_cut_at_the_bound(self) -> None:
        self.start(1)
        t = time.monotonic()
        r = self.client.ask("tools/call", {"name": "browser_click", "arguments": {"url": "hang"}})
        self.assertLess(time.monotonic() - t, 10)
        self.assertTrue(r["result"]["isError"])
        self.assertIn("did not answer", r["result"]["content"][0]["text"])
        self.assertEqual([c["isError"] for c in self.logged()], [True])

    def test_an_answer_after_the_bound_is_dropped_and_the_next_call_gets_its_own(self) -> None:
        self.start(1)
        r = self.client.ask("tools/call", {"name": "browser_click", "arguments": {"url": "late"}})
        self.assertIn("did not answer", r["result"]["content"][0]["text"])
        after = self.client.ask("tools/call", {"name": "browser_navigate", "arguments": {"url": "http://a/"}})
        self.assertEqual(after["result"]["content"][0]["text"], "went to http://a/")
        self.assertEqual([c["isError"] for c in self.logged()], [True, False])

    def test_a_late_answer_over_the_line_bound_does_not_fail_the_next_call(self) -> None:
        self.start(1)
        r = self.client.ask("tools/call", {"name": "browser_click", "arguments": {"url": "late-huge"}})
        self.assertIn("did not answer", r["result"]["content"][0]["text"])
        deadline = time.monotonic() + 30
        while self.browser.child.answers.empty():             # the late line read and dropped before the next call
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.05)
        after = self.client.ask("tools/call", {"name": "browser_navigate", "arguments": {"url": "http://b/"}})
        self.assertEqual(after["result"]["content"][0]["text"], "went to http://b/")

    def test_a_doubled_answer_is_dropped(self) -> None:
        self.start(30)
        r = self.client.ask("tools/call", {"name": "browser_click", "arguments": {"url": "twice"}})
        self.assertEqual(r["result"]["content"][0]["text"], "first")
        for url in ("http://c/", "http://d/"):
            after = self.client.ask("tools/call", {"name": "browser_navigate", "arguments": {"url": url}})
            self.assertEqual(after["result"]["content"][0]["text"], "went to " + url)

    def test_the_methods_it_answers_and_those_it_refuses_without_the_child(self) -> None:
        self.start(30)
        for method in ("resources/read", "prompts/get", "completion/complete"):
            r = self.client.ask(method, {})
            self.assertEqual(r["error"]["code"], -32601, method)
        self.assertEqual(self.client.ask("ping", {})["result"], {})
        self.assertEqual(self.client.ask("resources/list", {})["result"], {"resources": []})
        self.assertEqual(self.client.ask("prompts/list", {})["result"], {"prompts": []})
        init = self.client.ask("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})["result"]
        self.assertEqual(init, {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                                "serverInfo": {"name": "browser", "version": "1"}})
        self.assertEqual([t["name"] for t in self.client.ask("tools/list", {})["result"]["tools"]],
                         list(bp.ALLOWED))
        self.assertEqual([m["method"] for m in self.seen_messages()],
                         ["initialize", "notifications/initialized", "tools/list"])

    def test_a_child_that_lists_an_allowed_tool_twice_fails_the_handshake(self) -> None:
        argv, env = self.child({"CHILD_TWICE": "1"})
        proxy = self.proxy()
        with self.assertRaisesRegex(bp.ChildError, "browser_navigate more than once"):
            bp.Browser(argv, env, self.tmp, self.path, self.log, 30, None, None, proxy)
        self.assertFalse(os.path.exists(self.path))
        self.assertIsNotNone(proxy.p.poll())

    def test_an_answer_over_the_line_bound_fails_the_call(self) -> None:
        self.start(30)
        r = self.client.ask("tools/call", {"name": "browser_click", "arguments": {"url": "huge"}})
        self.assertTrue(r["result"]["isError"])
        self.assertIn(str(bp.LINE_BYTES), r["result"]["content"][0]["text"])
        after = self.client.ask("tools/call", {"name": "browser_snapshot", "arguments": {"url": "b"}})
        self.assertEqual(after["result"]["content"][0]["text"], "went to b")

    def act(self, client: Client, name: str, url: str) -> dict:
        return client.ask("tools/call", {"name": name, "arguments": {"url": url}})["result"]

    def steps_left(self, result: dict) -> int:
        """The steps left an acting answer carries in its last content item."""
        return json.loads(result["content"][-1]["text"])["steps_left"]

    def progress(self) -> dict:
        with open(os.path.join(self.tmp, "progress.json")) as f:
            return json.load(f)

    def test_with_a_budget_a_reading_call_takes_no_step_and_an_acting_call_takes_one_failed_or_not(self) -> None:
        self.start_with(30, 3, True)
        snap = self.act(self.client, "browser_snapshot", "page")
        self.assertEqual(snap, {"content": [{"type": "text", "text": "went to page"}]})
        self.assertEqual(self.progress()["steps"], 0)
        ok = self.act(self.client, "browser_click", "a")
        self.assertEqual(self.steps_left(ok), 2)
        failed = self.act(self.client, "browser_click", "fail")
        self.assertTrue(failed["isError"])
        self.assertEqual(failed["content"][0]["text"], "failed here")
        self.assertEqual(self.steps_left(failed), 1)
        self.assertEqual(self.progress()["steps"], 2)
        self.assertEqual(self.calls_seen(), ["browser_snapshot", "browser_click", "browser_click"])

    def test_with_a_budget_choosing_and_answering_a_dialog_take_a_step_and_waiting_and_listing_tabs_none(self) -> None:
        self.start_with(30, 9, True)
        for name, arguments, left in (("browser_wait_for", {"time": 1}, None), ("browser_tabs", {"action": "list"}, None),
                                      ("browser_select_option", {"values": ["a"]}, 8),
                                      ("browser_handle_dialog", {"accept": True}, 7),
                                      ("browser_tabs", {"action": "select", "index": 0}, 6),
                                      ("browser_tabs", {"action": "close"}, 5)):
            r = self.client.ask("tools/call", {"name": name, "arguments": arguments})["result"]
            if left is None:
                self.assertEqual(r, {"content": [{"type": "text", "text": "went to None"}]}, name)
            else:
                self.assertEqual(self.steps_left(r), left, name)
        self.assertEqual(self.progress()["steps"], 4)

    def test_with_a_budget_a_refused_tab_call_takes_no_step(self) -> None:
        self.start_with(30, 2, True)
        for arguments in ({"action": "new"}, {"action": "select", "index": 0, "url": "http://a/"}):
            r = self.client.ask("tools/call", {"name": "browser_tabs", "arguments": arguments})["result"]
            self.assertTrue(r["isError"])
            self.assertEqual(len(r["content"]), 1)
        self.assertEqual(self.progress()["steps"], 0)
        self.assertEqual(self.calls_seen(), [])

    def test_past_the_budget_a_tab_call_that_would_act_is_counted_past_and_a_listing_still_answers(self) -> None:
        self.start_with(30, 1, False)
        self.act(self.client, "browser_navigate", "http://a/")
        for arguments in ({"action": "select", "index": 0}, {"action": "close"}, {"action": "new"},
                          {"action": "new", "url": "http://a/"}):
            r = self.client.ask("tools/call", {"name": "browser_tabs", "arguments": arguments})["result"]
            self.assertIn("the steps are used up", r["content"][0]["text"], arguments)
        for name, arguments in (("browser_select_option", {"values": ["a"]}), ("browser_handle_dialog", {"accept": False})):
            r = self.client.ask("tools/call", {"name": name, "arguments": arguments})["result"]
            self.assertIn("the steps are used up", r["content"][0]["text"], name)
        self.assertEqual(self.browser.past, 6)
        listed = self.client.ask("tools/call", {"name": "browser_tabs", "arguments": {"action": "list"}})["result"]
        self.assertEqual(listed, {"content": [{"type": "text", "text": "went to None"}]})
        waited = self.client.ask("tools/call", {"name": "browser_wait_for", "arguments": {"time": 1}})["result"]
        self.assertEqual(waited, {"content": [{"type": "text", "text": "went to None"}]})
        refused = self.client.ask("tools/call", {"name": "browser_tabs", "arguments": {"action": "list", "url": "x"}})
        self.assertIn("new is not offered", refused["result"]["content"][0]["text"])
        self.assertEqual(self.browser.past, 6)
        self.assertEqual(self.calls_seen(), ["browser_navigate", "browser_tabs", "browser_wait_for"])

    def test_with_a_budget_a_call_refused_before_the_child_takes_no_step(self) -> None:
        self.start_with(30, 2, True)
        hidden = self.client.ask("tools/call", {"name": "browser_evaluate", "arguments": {"url": "x"}})
        self.assertIn("error", hidden)
        self.assertTrue(self.act(self.client, "browser_navigate", "javascript:alert(1)")["isError"])
        self.assertEqual(self.progress()["steps"], 0)
        self.assertEqual(self.steps_left(self.act(self.client, "browser_navigate", "http://a/")), 1)
        self.assertEqual(self.browser.past, 0)

    def test_with_a_budget_the_answer_carries_the_steps_left_after_the_browsers_content_unchanged(self) -> None:
        self.start_with(30, 5, False)
        r = self.act(self.client, "browser_click", "rich")
        self.assertEqual(r, {"content": [{"type": "text", "text": "one"}, {"type": "text", "text": "two"},
                                         {"type": "text", "text": json.dumps({"steps_left": 4})}],
                             "structuredContent": {"page": "rich"}})

    def test_past_the_budget_acting_is_refused_logged_and_never_reaches_the_child_and_reading_still_works(self) -> None:
        self.start_with(30, 2, False)
        self.act(self.client, "browser_navigate", "http://a/")
        self.assertEqual(self.steps_left(self.act(self.client, "browser_click", "b")), 0)
        for name in ("browser_click", "browser_navigate", "browser_type"):
            past = self.act(self.client, name, "http://c/")
            self.assertTrue(past["isError"], name)
            self.assertIn("the steps are used up", past["content"][0]["text"], name)
        nonweb = self.act(self.client, "browser_navigate", "javascript:document.body.click()")
        self.assertTrue(nonweb["isError"])
        self.assertIn("the steps are used up", nonweb["content"][0]["text"])
        hidden = self.client.ask("tools/call", {"name": "browser_evaluate", "arguments": {"url": "x"}})
        self.assertIn("error", hidden)
        snap = self.act(self.client, "browser_snapshot", "after")
        self.assertEqual(snap, {"content": [{"type": "text", "text": "went to after"}]})
        self.assertEqual(self.calls_seen(), ["browser_navigate", "browser_click", "browser_snapshot"])
        self.assertEqual([(c["tool"], c["isError"]) for c in self.logged()],
                         [("browser_navigate", False), ("browser_click", False), ("browser_click", True),
                          ("browser_navigate", True), ("browser_type", True), ("browser_navigate", True),
                          ("browser_evaluate", True), ("browser_snapshot", False)])
        self.assertTrue(all(sorted(c) == ["end", "isError", "start", "tool"] for c in self.logged()))
        self.assertEqual(self.browser.past, 4)
        self.assertEqual(self.browser.used, 2)

    def test_with_a_budget_initialize_says_it_and_the_rule(self) -> None:
        self.start_with(30, 4, False)
        init = self.client.ask("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})["result"]
        text = init["instructions"]
        self.assertIn("4 steps", text)
        self.assertIn("Each call of browser_navigate, browser_click, browser_type, browser_press_key, "
                      "browser_navigate_back, browser_select_option, browser_handle_dialog, browser_tabs to select or "
                      "close is one step", text)
        self.assertIn("browser_snapshot, browser_wait_for, browser_tabs to list take no step", text)
        self.assertIn("steps_left", text)

    def test_without_a_budget_nothing_of_steps_shows(self) -> None:
        self.start(30)
        init = self.client.ask("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})["result"]
        self.assertNotIn("instructions", init)
        for i in range(5):
            self.assertEqual(self.act(self.client, "browser_click", f"c{i}"),
                             {"content": [{"type": "text", "text": f"went to c{i}"}]})
        self.assertEqual(self.browser.past, 0)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "progress.json")))

    def test_the_progress_file_says_each_change_and_ends_once_the_last_step_is_answered(self) -> None:
        self.start_with(30, 2, True)
        self.assertEqual(self.progress(), {"steps": 0, "steps_limit": 2, "ended": ""})
        self.act(self.client, "browser_navigate", "http://a/")
        self.assertEqual(self.progress(), {"steps": 1, "steps_limit": 2, "ended": ""})
        self.act(self.client, "browser_snapshot", "x")
        self.assertEqual(self.progress(), {"steps": 1, "steps_limit": 2, "ended": ""})
        self.act(self.client, "browser_click", "b")
        self.assertEqual(self.progress(), {"steps": 2, "steps_limit": 2, "ended": "steps"})
        self.act(self.client, "browser_click", "c")
        self.assertEqual(self.progress(), {"steps": 2, "steps_limit": 2, "ended": "steps"})
        self.assertEqual([n for n in os.listdir(self.tmp) if n.startswith(".progress-")], [])

    def test_a_progress_write_that_fails_midway_leaves_the_last_whole_state_and_the_call_answered(self) -> None:
        self.start_with(30, 3, True)
        self.act(self.client, "browser_navigate", "http://a/")

        def half(state: object, f: IO[str]) -> None:
            f.write('{"steps": ')
            raise OSError("no space left on device")
        with mock.patch.object(bp.json, "dump", half):
            r = self.act(self.client, "browser_click", "b")
        self.assertEqual(r["content"][0]["text"], "went to b")
        self.assertEqual(self.progress(), {"steps": 1, "steps_limit": 3, "ended": ""})
        self.assertEqual([n for n in os.listdir(self.tmp) if n.startswith(".progress-")], [])
        self.act(self.client, "browser_click", "c")
        self.assertEqual(self.progress(), {"steps": 3, "steps_limit": 3, "ended": "steps"})

    def test_acting_calls_waiting_on_a_held_call_never_take_more_steps_than_the_budget(self) -> None:
        steps, waiting = 3, 4
        self.start_with(30, steps, True)
        others = [Client(self.path) for _ in range(waiting)]
        for other in others:
            self.addCleanup(other.close)
            other.ask("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
        answers: list[dict] = []
        lock = threading.Lock()

        def send(client: Client, url: str) -> None:
            r = self.act(client, "browser_click", url)
            with lock:
                answers.append(r)
        held = threading.Thread(target=send, args=(self.client, "hold"))
        held.start()
        end = time.monotonic() + 10
        while self.calls_seen() == [] and time.monotonic() < end:
            time.sleep(0.01)
        self.assertEqual(self.calls_seen(), ["browser_click"])
        threads = [threading.Thread(target=send, args=(c, f"w{i}")) for i, c in enumerate(others)]
        for t in threads:
            t.start()
        end = time.monotonic() + 5
        while self.browser.past < waiting - (steps - 1) and time.monotonic() < end:
            time.sleep(0.01)
        pathlib.Path(self.tmp, "release").touch()
        for t in [held, *threads]:
            t.join(30)
        self.assertEqual(len(answers), 1 + waiting)
        self.assertEqual(len(self.calls_seen()), steps)
        self.assertEqual(sum(1 for r in answers if not r.get("isError")), steps)
        self.assertEqual(sum(1 for r in answers if "the steps are used up" in r["content"][0]["text"]),
                         1 + waiting - steps)
        self.assertEqual(self.browser.past, 1 + waiting - steps)
        self.assertEqual(self.progress(), {"steps": steps, "steps_limit": steps, "ended": "steps"})

    def test_once_the_proxy_ends_the_childs_group_is_killed_at_once_and_every_later_call_fails_saying_so(self) -> None:
        self.start(30)
        self.browser.proxy.p.kill()
        deadline = time.monotonic() + 1
        while self.browser.child.p.poll() is None and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.browser.child.p.returncode, -signal.SIGKILL)
        r = self.client.ask("tools/call", {"name": "browser_snapshot", "arguments": {}})
        self.assertTrue(r["result"]["isError"])
        self.assertIn("the browser's proxy is gone", r["result"]["content"][0]["text"])
        self.assertEqual([(c["tool"], c["isError"]) for c in self.logged()], [("browser_snapshot", True)])
        self.browser.close()
        self.assertFalse(os.path.exists(self.path))
        self.assertFalse(self.browser.watcher.is_alive())

    def test_a_call_held_when_the_proxy_ends_fails_saying_the_proxy_is_gone(self) -> None:
        self.start(30)
        answers: list[dict] = []
        held = threading.Thread(target=lambda: answers.append(self.act(self.client, "browser_click", "hold")))
        held.start()
        deadline = time.monotonic() + 10
        while self.calls_seen() == [] and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.calls_seen(), ["browser_click"])
        self.browser.proxy.p.kill()
        held.join(30)
        [r] = answers
        self.assertTrue(r["isError"])
        self.assertEqual(r["content"][0]["text"], "the browser's proxy is gone")
        self.assertEqual([(c["tool"], c["isError"]) for c in self.logged()], [("browser_click", True)])

    def test_a_normal_close_is_no_lost_proxy(self) -> None:
        self.start(30)
        self.browser.close()
        self.assertFalse(self.browser.watcher.is_alive())
        self.assertFalse(self.browser.proxy_gone.is_set())
        self.assertEqual(self.browser.child.p.returncode, 0)

    def test_close_ends_the_child_and_removes_the_socket(self) -> None:
        self.start(30)
        pid = self.browser.child.p.pid
        self.browser.close()
        self.assertFalse(os.path.exists(self.path))
        self.assertIsNotNone(self.browser.proxy.p.poll())
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", self.browser.proxy.port), timeout=5).close()
        self.assertIsNotNone(self.browser.child.p.poll())
        self.assertTrue(self.browser.child.p.stdout.closed)
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)


HOLDER = r'''
import subprocess, sys
holder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
with open(sys.argv[1], "w") as f:
    f.write(str(holder.pid))
sys.stdin.read()
'''


class Close(unittest.TestCase):
    def test_close_returns_within_its_bound_while_another_process_holds_the_childs_stdout(self) -> None:
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        pidfile = os.path.join(tmp, "holder.pid")
        child = bp.Child([sys.executable, "-c", HOLDER, pidfile], {"PATH": os.environ.get("PATH", "")}, tmp)
        deadline = time.monotonic() + 30
        while not (os.path.exists(pidfile) and os.path.getsize(pidfile)) and time.monotonic() < deadline:
            time.sleep(0.05)
        with open(pidfile) as f:
            holder = int(f.read())

        def release() -> None:
            os.kill(holder, signal.SIGKILL)
            child.reader.join(30)
            child.p.stdout.close()
        self.addCleanup(release)
        start = time.monotonic()
        with mock.patch.object(bp, "CLOSE_SECONDS", 1):
            child.close()
        self.assertLess(time.monotonic() - start, 5)
        self.assertIsNotNone(child.p.poll())


class Folder(unittest.TestCase):
    def test_close_removes_the_folder_and_ends_its_reaper(self) -> None:
        f = bp.Folder("nullius-test-")
        with open(os.path.join(f.path, "x"), "w") as out:
            out.write("x")
        f.close()
        self.assertFalse(os.path.exists(f.path))
        self.assertIsNotNone(f.reaper.poll())

    def test_a_failed_removal_raises_at_once_without_waiting_for_the_reaper(self) -> None:
        f = bp.Folder("nullius-test-")
        other = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, other, True)
        os.rmdir(f.path)
        os.symlink(other, f.path)                            # rmtree refuses a link
        self.addCleanup(os.remove, f.path)
        t = time.monotonic()
        with self.assertRaises(OSError):
            f.close()
        self.assertLess(time.monotonic() - t, bp.CLOSE_SECONDS / 4)
        self.assertIsNotNone(f.reaper.poll())
        self.assertTrue(os.path.isdir(other))

    def test_the_folder_is_removed_once_its_owner_is_killed(self) -> None:
        owner = subprocess.Popen(
            [sys.executable, "-c", "import sys, time\nfrom nullius.standard.protocols import browser_port as bp\n"
                                   "print(bp.Folder('nullius-test-').path, flush=True)\ntime.sleep(120)"],
            stdout=subprocess.PIPE, text=True, env={**os.environ, "PYTHONPATH": str(APP)})
        self.addCleanup(owner.wait)
        self.addCleanup(owner.kill)
        path = owner.stdout.readline().strip()
        owner.stdout.close()
        self.assertTrue(os.path.isdir(path), path)
        os.kill(owner.pid, signal.SIGKILL)
        deadline = time.monotonic() + 10
        while os.path.exists(path):
            self.assertLess(time.monotonic(), deadline, path)
            time.sleep(0.1)


class Command(unittest.TestCase):
    def test_playwright_runs_headless_isolated_restricted_with_named_variables_alone(self) -> None:
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        argv, env, cwd = bp.playwright("/opt/inst", folder, None, "http://127.0.0.1:5555")
        self.assertEqual(argv[:2], ["node", "/opt/inst/node_modules/@playwright/mcp/cli.js"])
        for flag in ("--headless", "--isolated"):
            self.assertIn(flag, argv)
        self.assertEqual(argv[argv.index("--browser") + 1], "chromium")
        self.assertTrue(argv[argv.index("--output-dir") + 1].startswith(folder))
        self.assertNotIn("--caps", argv)
        self.assertNotIn("--allow-unrestricted-file-access", argv)
        self.assertEqual(sorted(env), ["HOME", "PATH", "PLAYWRIGHT_BROWSERS_PATH", "TMPDIR"])
        self.assertEqual(env["PLAYWRIGHT_BROWSERS_PATH"], "/opt/inst/browsers")
        for k in ("HOME", "TMPDIR"):
            self.assertTrue(os.path.isdir(env[k]) and env[k].startswith(folder), k)
        self.assertTrue(cwd.startswith(folder) and os.path.isdir(cwd))

    def test_the_credential_reaches_the_browser_in_a_file_of_the_owner_alone_scoped_to_its_origin(self) -> None:
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        credential = bp.Credential("http://127.0.0.1:4321", "unit", "secret-identity")
        argv, _, _ = bp.playwright("/opt/inst", folder, credential, "http://127.0.0.1:5555")
        self.assertFalse(any("secret-identity" in a for a in argv))
        config = argv[argv.index("--config") + 1]
        self.assertTrue(config.startswith(folder))
        self.assertEqual(os.stat(config).st_mode & 0o777, 0o600)
        with open(config) as f:
            self.assertEqual(json.load(f)["browser"]["contextOptions"]["httpCredentials"], {
                "username": "unit", "password": "secret-identity", "origin": "http://127.0.0.1:4321"})

    def test_a_browser_without_a_credential_is_configured_with_none(self) -> None:
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        argv, _, _ = bp.playwright("/opt/inst", folder, None, "http://127.0.0.1:5555")
        with open(argv[argv.index("--config") + 1]) as f:
            self.assertNotIn("httpCredentials", json.load(f)["browser"]["contextOptions"])

    def test_the_browser_and_each_context_go_through_the_proxy_with_the_flags_that_keep_it_from_going_around(self) -> None:
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        argv, env, _ = bp.playwright("/opt/inst", folder, None, "http://127.0.0.1:5555")
        with open(argv[argv.index("--config") + 1]) as f:
            browser = json.load(f)["browser"]
        self.assertEqual(browser["launchOptions"]["proxy"], {"server": "http://127.0.0.1:5555"})
        self.assertEqual(browser["contextOptions"]["proxy"], {"server": "http://127.0.0.1:5555"})
        args = browser["launchOptions"]["args"]
        for flag in ("--proxy-bypass-list=<-loopback>",                       # no implicit bypass for the loopback
                     "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1",   # no lookup of its own
                     "--webrtc-ip-handling-policy=disable_non_proxied_udp", "--disable-quic",
                     "--autofill-server-url=http://127.0.0.1:9/"):                # no autofill query of its own
            self.assertIn(flag, args)
        self.assertFalse(any(a.startswith(("--proxy-server", "--no-proxy-server", "--proxy-pac-url",
                                           "--proxy-auto-detect", "--disable-features")) for a in args), args)
        self.assertNotIn("--proxy-server", argv)
        self.assertFalse(any(k.startswith("PLAYWRIGHT_MCP_") or "PROXY" in k.upper() for k in env), env)
        with self.assertRaises(ValueError):
            bp.playwright("/opt/inst", folder, None, "http://10.0.0.1:5555")


class Origins:
    """Two HTTP servers on 127.0.0.1 that answer each GET with its path and keep what they got."""

    def __init__(self, case: unittest.TestCase) -> None:
        self.got: dict[str, list[str]] = {"named": [], "other": []}
        self.ports: dict[str, int] = {}
        for which in self.got:
            class Handler(BaseHTTPRequestHandler):
                got = self.got[which]

                def do_GET(self) -> None:
                    self.got.append(self.path)
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(self.path.encode())

                def log_message(self, *args: object) -> None:
                    pass
            server = HTTPServer(("127.0.0.1", 0), Handler)
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            case.addCleanup(worker.join, 5)
            case.addCleanup(server.server_close)
            case.addCleanup(server.shutdown)
            self.ports[which] = server.server_port


def through(proxy: bp.Proxy, raw: bytes) -> bytes:
    """The proxy's first answer to ``raw``."""
    with socket.create_connection(("127.0.0.1", proxy.port), timeout=10) as s:
        s.sendall(raw)
        return s.recv(4096)


class Proxy(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.origins = Origins(self)
        self.record = os.path.join(self.tmp, "verifier", "egress.jsonl")
        os.makedirs(os.path.dirname(self.record))

    def start(self, network: bp.Network) -> bp.Proxy:
        proxy = bp.Proxy(network, self.record)
        self.addCleanup(proxy.close)
        return proxy

    def recorded(self) -> list[dict]:
        with open(self.record) as f:
            return [json.loads(line) for line in f]

    def test_a_unit_with_nothing_named_reaches_nothing(self) -> None:
        proxy = self.start(bp.Network((), False))
        for raw in (b"GET http://127.0.0.1:%d/ HTTP/1.1\r\n\r\n" % self.origins.ports["named"],
                    b"CONNECT 127.0.0.1:%d HTTP/1.1\r\n\r\n" % self.origins.ports["named"],
                    b"CONNECT localhost:%d HTTP/1.1\r\n\r\n" % self.origins.ports["named"],
                    b"CONNECT 1.1.1.1:443 HTTP/1.1\r\n\r\n", b"GET http://example.com/ HTTP/1.1\r\n\r\n",
                    b"GET http://169.254.169.254/ HTTP/1.1\r\n\r\n"):
            self.assertTrue(through(proxy, raw).startswith(b"HTTP/1.1 403"), raw)
        self.assertEqual(self.origins.got, {"named": [], "other": []})
        said = self.recorded()
        self.assertEqual(said[0], {"event": "listening", "port": proxy.port})
        self.assertEqual([(s["event"], s.get("why")) for s in said[1:]], [("refused", "not listed")] * 6)

    def test_the_named_local_destination_alone_is_reached_and_each_request_recorded_where_the_caller_names(self) -> None:
        named, other = self.origins.ports["named"], self.origins.ports["other"]
        proxy = self.start(bp.Network((f"127.0.0.1:{named}",), False))
        self.assertTrue(through(proxy, b"GET http://127.0.0.1:%d/a HTTP/1.1\r\n\r\n" % named).startswith(b"HTTP/1.0 200"))
        for raw in (b"GET http://127.0.0.1:%d/b HTTP/1.1\r\n\r\n" % other, b"CONNECT localhost:%d HTTP/1.1\r\n\r\n" % named,
                    b"CONNECT [::1]:%d HTTP/1.1\r\n\r\n" % named, b"CONNECT 10.0.0.1:%d HTTP/1.1\r\n\r\n" % named):
            self.assertTrue(through(proxy, raw).startswith(b"HTTP/1.1 403"), raw)
        self.assertEqual(self.origins.got, {"named": ["/a"], "other": []})
        self.assertEqual(os.stat(self.record).st_mode & 0o777, 0o644)
        said = self.recorded()
        self.assertEqual(said[1], {"event": "allowed", "host": "127.0.0.1", "port": named, "method": "GET"})
        self.assertEqual([s["event"] for s in said[2:]], ["refused"] * 4)

    def test_public_access_opens_the_public_rule_alone(self) -> None:
        for public, why in ((False, "not listed"), (True, None)):
            with self.subTest(public=public):
                proxy = self.start(bp.Network((), public))
                for raw in (b"CONNECT 10.0.0.1:443 HTTP/1.1\r\n\r\n",
                            b"GET http://127.0.0.1:%d/ HTTP/1.1\r\n\r\n" % self.origins.ports["named"]):
                    self.assertTrue(through(proxy, raw).startswith(b"HTTP/1.1 403"), raw)
                said = self.recorded()[1:]
                # closed, a destination is refused before any lookup; open, it is looked up and found not public
                self.assertEqual([s.get("why") for s in said], [why, why])
                self.assertEqual(["addresses" in s for s in said], [public, public])
                proxy.close()
        self.assertEqual(self.origins.got, {"named": [], "other": []})

    def test_public_access_refuses_this_machines_own_global_networks(self) -> None:
        with mock.patch.object(bp, "machine_addresses", return_value=["8.8.4.200/32", "10.9.0.0/16"]):
            proxy = self.start(bp.Network((), True))
        self.assertTrue(through(proxy, b"CONNECT 8.8.4.200:443 HTTP/1.1\r\n\r\n").startswith(b"HTTP/1.1 403"))
        self.assertEqual(self.recorded()[1:], [{"event": "refused", "host": "8.8.4.200", "port": 443,
                                                "addresses": ["8.8.4.200"]}])

    def test_a_local_destination_that_is_no_address_and_port_starts_no_proxy(self) -> None:
        for local in ("localhost:80", "127.0.0.1", "127.0.0.1:0"):
            with self.subTest(local=local), self.assertRaisesRegex(bp.ProxyError, "did not start"):
                bp.Proxy(bp.Network((local,), False), self.record)

    def test_close_ends_the_proxy(self) -> None:
        proxy = self.start(bp.Network((), False))
        proxy.close()
        self.assertIsNotNone(proxy.p.poll())
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", proxy.port), timeout=5).close()
        proxy.close()                                        # once more: nothing left to end

    def test_the_proxy_ends_once_its_owner_is_killed(self) -> None:
        owner = subprocess.Popen(
            [sys.executable, "-c", "import sys, time\nfrom nullius.standard.protocols import browser_port as bp\n"
                                   "p = bp.Proxy(bp.Network((), False), sys.argv[1])\n"
                                   "print(p.p.pid, p.port, flush=True)\ntime.sleep(120)", self.record],
            stdout=subprocess.PIPE, text=True, env={**os.environ, "PYTHONPATH": str(APP)})
        self.addCleanup(owner.wait)
        self.addCleanup(owner.kill)
        pid, port = map(int, owner.stdout.readline().split())
        owner.stdout.close()
        os.kill(owner.pid, signal.SIGKILL)
        deadline = time.monotonic() + 10
        while True:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            self.assertLess(time.monotonic(), deadline, pid)
            time.sleep(0.1)
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", port), timeout=5).close()

if __name__ == "__main__":
    unittest.main()
