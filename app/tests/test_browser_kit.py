"""The browser kit (``kits/agent-browser-v1``): the check ``read`` passes only on the code in the final message, a
successful call in the port's log and the page script's request in the site's log; the prompt carries neither the
code nor a tool name; the site puts the code on the page only through its script. The driver's wiring (setup, the
reference, score, end) runs over a stand-in child that fetches as a browser would. No Node, no Chromium."""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
import urllib.request
from unittest import mock

from nullius.standard.contract import definitions

KIT = os.path.join(definitions.KITS, "agent-browser-v1")


def _module(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, os.path.join(KIT, file))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


driver = _module("browser_kit_driver_under_test", "driver.py")
CODE = driver.code_of("0123456789abcdef0123456789abcdef")
GOOD = [{"tool": "browser_navigate", "start": 1.0, "end": 2.0, "isError": False}]
SCRIPT = [{"method": "GET", "path": "/"}, {"method": "GET", "path": driver.site.CODE_PATH}]

CHILD = r'''
import json, re, sys, urllib.request
page = ""
def send(m):
    sys.stdout.write(json.dumps(m) + "\n"); sys.stdout.flush()
for line in sys.stdin:
    m = json.loads(line)
    rid, method = m.get("id"), m.get("method")
    if rid is None:
        continue
    if method == "initialize":
        result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "s", "version": "0"}}
    elif method == "tools/list":
        result = {"tools": [{"name": n, "inputSchema": {"type": "object"}} for n in ("browser_navigate", "browser_snapshot")]}
    elif m["params"]["name"] == "browser_navigate":
        url = m["params"]["arguments"]["url"]
        html = urllib.request.urlopen(url).read().decode()
        page = re.sub("<[^>]+>", " ", html.split("<script")[0])
        for src in re.findall(r'fetch\("([^"]+)"\)', html):              # the page's script, run
            page += " The code is " + urllib.request.urlopen(url.rstrip("/") + src).read().decode()
        result = {"content": [{"type": "text", "text": "navigated"}]}
    else:
        result = {"content": [{"type": "text", "text": "- paragraph: " + page}]}
    send({"jsonrpc": "2.0", "id": rid, "result": result})
'''


class Verdict(unittest.TestCase):
    def test_passes_with_the_code_a_successful_call_and_the_scripts_request(self):
        ok, detail = driver.verdict(CODE, GOOD, SCRIPT, f"The code is {CODE}.")
        self.assertTrue(ok, detail)
        self.assertNotIn("why", detail)

    def test_the_answer_alone_fails(self):
        ok, detail = driver.verdict(CODE, [], [], CODE)
        self.assertFalse(ok)
        self.assertIn("no successful call", detail["why"])
        self.assertIn("script", detail["why"])

    def test_the_call_log_alone_fails(self):
        ok, detail = driver.verdict(CODE, GOOD, SCRIPT, "I could not find it.")
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the final message does not carry the code")

    def test_only_failed_calls_fail(self):
        ok, detail = driver.verdict(CODE, [dict(GOOD[0], isError=True)], SCRIPT, CODE)
        self.assertFalse(ok)
        self.assertIn("no successful call", detail["why"])

    def test_without_the_scripts_request_it_fails(self):
        ok, detail = driver.verdict(CODE, GOOD, SCRIPT[:1], CODE)
        self.assertFalse(ok)
        self.assertIn("script", detail["why"])


class Prompt(unittest.TestCase):
    def test_the_prompt_carries_neither_the_code_nor_a_tool_name(self):
        seed = "0123456789abcdef0123456789abcdef"
        text = driver.prompt("http://127.0.0.1:4321/")
        self.assertIn("http://127.0.0.1:4321/", text)
        for word in (driver.code_of(seed), seed, "browser_", "navigate", "snapshot"):
            self.assertNotIn(word, text)


class Site(unittest.TestCase):
    def test_the_code_comes_by_the_scripts_request_alone_and_both_are_logged(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        log = os.path.join(tmp, "site.jsonl")
        s = driver.site.Site(CODE, log)
        self.addCleanup(s.close)
        first = urllib.request.urlopen(s.url).read().decode()
        self.assertNotIn(CODE, first)
        self.assertIn(driver.site.CODE_PATH, first)
        self.assertEqual(urllib.request.urlopen(s.url.rstrip("/") + driver.site.CODE_PATH).read().decode(), CODE)
        self.assertEqual([r["path"] for r in driver.site.requests(log)], ["/", driver.site.CODE_PATH])


class Driver(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        child = os.path.join(self.tmp, "child.py")
        with open(child, "w") as f:
            f.write(CHILD)
        self.dir = os.path.join(self.tmp, "job", "read__1", "workspace")
        os.makedirs(self.dir)
        stand_in = lambda folder: ([sys.executable, child], {"PATH": os.environ.get("PATH", "")}, folder)
        patcher = mock.patch.object(driver, "child", stand_in)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(driver.close_all)

    def test_the_reference_passes_and_no_agent_fails(self):
        self.assertEqual(driver.units("kit"), {"units": ["read"]})
        got = driver.setup("read", self.dir)
        self.assertEqual(got["mcp"][0]["name"], "browser")
        self.assertEqual(got["mcp"][0]["server"], "browser")
        sock = got["mcp"][0]["args"][0]
        self.assertTrue(os.path.exists(sock))
        answer = driver.oracle("read", self.dir)["answer"]
        self.assertTrue(re.fullmatch(driver.CODE_RE, answer), answer)
        scored = driver.score("read", self.dir, [], answer)
        self.assertTrue(scored["passed"], scored)
        self.assertFalse(os.path.exists(sock))                               # score let the unit go

        driver.setup("read", self.dir)
        nop = driver.score("read", self.dir, [], "")
        self.assertFalse(nop["passed"])
        self.assertEqual(nop["detail"]["why"].count(";"), 2)                 # all three missing, each said

    def test_end_closes_the_units_browser_server_and_site(self):
        got = driver.setup("read", self.dir)
        u = driver.OPEN["read"]
        url = re.search(r"http://\S+/", got["prompt"]).group(0)
        self.assertEqual(driver.end("read", self.dir), {})
        self.assertNotIn("read", driver.OPEN)
        self.assertIsNotNone(u.browser.child.p.poll())
        self.assertFalse(os.path.exists(got["mcp"][0]["args"][0]))
        self.assertFalse(os.path.exists(u.folder))
        with self.assertRaises(OSError):
            urllib.request.urlopen(url, timeout=2)


if __name__ == "__main__":
    unittest.main()
