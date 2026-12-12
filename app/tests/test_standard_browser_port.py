"""The browser port's layer (``nullius.standard.protocols.browser_port``) over a stand-in child MCP server: only the
allowed tools are listed and reach the child, every call is logged without its arguments, and a child that exits,
hangs or answers past the line bound makes a call fail. No Node, no Chromium."""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest

from nullius.standard.protocols import browser_port as bp

CHILD = r'''
import json, os, sys, time
SEEN = os.environ["CHILD_SEEN"]
TOOLS = [{"name": n, "description": "the " + n, "inputSchema": {"type": "object", "properties": {"url": {"type": "string"}}}}
         for n in ("browser_navigate", "browser_snapshot", "browser_evaluate", "browser_run_code_unsafe")]
def send(m):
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
        if url == "exit":
            sys.exit(3)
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


class Layer(unittest.TestCase):
    def start(self, call_seconds: float) -> None:
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        child = os.path.join(self.tmp, "child.py")
        with open(child, "w") as f:
            f.write(CHILD)
        self.seen, self.log, self.path = (os.path.join(self.tmp, n) for n in ("seen.jsonl", "calls.jsonl", "sock"))
        env = {"PATH": os.environ.get("PATH", ""), "CHILD_SEEN": self.seen, "CHILD_HUGE": str(bp.LINE_BYTES + 10)}
        self.browser = bp.Browser([sys.executable, child], env, self.tmp, self.path, self.log, call_seconds)
        self.addCleanup(self.browser.close)
        self.client = Client(self.path)
        self.addCleanup(self.client.close)
        init = self.client.ask("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
        self.assertEqual(init["result"]["serverInfo"]["name"], "browser")

    def calls_seen(self) -> list:
        with open(self.seen) as f:
            return [m["params"]["name"] for m in map(json.loads, f) if m.get("method") == "tools/call"]

    def logged(self) -> list:
        with open(self.log) as f:
            return [json.loads(line) for line in f]

    def test_only_the_allowed_tools_are_listed_with_the_childs_schemas(self):
        self.start(30)
        tools = self.client.ask("tools/list", {})["result"]["tools"]
        self.assertEqual([t["name"] for t in tools], ["browser_navigate", "browser_snapshot"])
        self.assertEqual(tools[0]["description"], "the browser_navigate")
        self.assertEqual(tools[0]["inputSchema"]["properties"], {"url": {"type": "string"}})

    def test_a_hidden_tool_is_refused_logged_and_never_reaches_the_child(self):
        self.start(30)
        for name in ("browser_evaluate", "browser_run_code_unsafe", "nothing"):
            r = self.client.ask("tools/call", {"name": name, "arguments": {"url": "x"}})
            self.assertIn("error", r, name)
            self.assertNotIn("result", r, name)
        self.assertEqual(self.calls_seen(), [])
        lines = self.logged()
        self.assertEqual([(c["tool"], c["isError"]) for c in lines],
                         [("browser_evaluate", True), ("browser_run_code_unsafe", True), ("nothing", True)])

    def test_an_allowed_call_is_forwarded_answered_and_logged_without_its_arguments(self):
        self.start(30)
        r = self.client.ask("tools/call", {"name": "browser_navigate", "arguments": {"url": "http://127.0.0.1:1/"}})
        self.assertEqual(r["result"]["content"][0]["text"], "went to http://127.0.0.1:1/")
        self.assertEqual(r["id"], self.client.n)
        self.assertEqual(self.calls_seen(), ["browser_navigate"])
        [line] = self.logged()
        self.assertEqual(sorted(line), ["end", "isError", "start", "tool"])
        self.assertEqual((line["tool"], line["isError"]), ("browser_navigate", False))
        self.assertLessEqual(line["start"], line["end"])

    def test_once_the_child_has_exited_every_call_fails_saying_so(self):
        self.start(30)
        first = self.client.ask("tools/call", {"name": "browser_navigate", "arguments": {"url": "exit"}})
        self.assertTrue(first["result"]["isError"])
        again = self.client.ask("tools/call", {"name": "browser_snapshot", "arguments": {}})
        self.assertTrue(again["result"]["isError"])
        self.assertIn("exited", again["result"]["content"][0]["text"])
        self.assertEqual([c["isError"] for c in self.logged()], [True, True])

    def test_a_call_the_child_does_not_answer_is_cut_at_the_bound(self):
        self.start(1)
        t = time.monotonic()
        r = self.client.ask("tools/call", {"name": "browser_navigate", "arguments": {"url": "hang"}})
        self.assertLess(time.monotonic() - t, 10)
        self.assertTrue(r["result"]["isError"])
        self.assertIn("did not answer", r["result"]["content"][0]["text"])
        after = self.client.ask("tools/call", {"name": "browser_navigate", "arguments": {"url": "http://a/"}})
        self.assertEqual(after["result"]["content"][0]["text"], "went to http://a/")       # a late answer is never taken for it
        self.assertEqual([c["isError"] for c in self.logged()], [True, False])

    def test_an_answer_over_the_line_bound_fails_the_call(self):
        self.start(30)
        r = self.client.ask("tools/call", {"name": "browser_navigate", "arguments": {"url": "huge"}})
        self.assertTrue(r["result"]["isError"])
        self.assertIn(str(bp.LINE_BYTES), r["result"]["content"][0]["text"])
        after = self.client.ask("tools/call", {"name": "browser_snapshot", "arguments": {"url": "b"}})
        self.assertEqual(after["result"]["content"][0]["text"], "went to b")

    def test_close_ends_the_child_and_removes_the_socket(self):
        self.start(30)
        pid = self.browser.child.p.pid
        self.browser.close()
        self.assertFalse(os.path.exists(self.path))
        self.assertIsNotNone(self.browser.child.p.poll())
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)


class Command(unittest.TestCase):
    def test_playwright_runs_headless_isolated_restricted_with_named_variables_alone(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        argv, env, cwd = bp.playwright("/opt/inst", folder)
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


if __name__ == "__main__":
    unittest.main()
