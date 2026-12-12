"""The browser kit (``kits/agent-browser-v1``): the check ``read`` passes only on the code in the final message, a
successful ``browser_navigate`` in the port's log and, in the site's log, the page and its script's request fetched by
the unit's browser; the prompt carries neither the code nor a tool name; the site puts the code on the page only
through its script. The driver's wiring (setup, the reference, score, end) runs over a stand-in child that fetches as
a browser would, and a client outside the browser fails. No Node, no Chromium."""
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
from types import ModuleType
from unittest import mock

from nullius.standard.contract import definitions
from nullius.standard.protocols import browser_port

KIT = os.path.join(definitions.KITS, "agent-browser-v1")


def _module(name: str, file: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, os.path.join(KIT, file))
    assert spec is not None and spec.loader is not None, file
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


driver = _module("browser_kit_driver_under_test", "driver.py")
CODE = driver.code_of("0123456789abcdef0123456789abcdef")
ME = "fedcba9876543210fedcba9876543210"
GOOD = [{"tool": "browser_navigate", "start": 1.0, "end": 2.0, "isError": False}]
SCRIPT = [{"method": "GET", "path": "/", "identity": ME, "dest": "document"},
          {"method": "GET", "path": driver.site.CODE_PATH, "identity": ME, "dest": "empty"}]

CHILD = r'''
import json, re, sys, urllib.request
with open(sys.argv[sys.argv.index("--config") + 1]) as f:
    HEADERS = json.load(f)["browser"]["contextOptions"]["extraHTTPHeaders"]
def get(url: str, dest: str) -> str:
    asked = urllib.request.Request(url, headers={**HEADERS, "Sec-Fetch-Dest": dest})
    return urllib.request.urlopen(asked).read().decode()
page = ""
def send(m: dict) -> None:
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
        html = get(url, "document")
        page = re.sub("<[^>]+>", " ", html.split("<script")[0])
        for src in re.findall(r'fetch\("([^"]+)"\)', html):              # the page's script, run
            page += " The code is " + get(url.rstrip("/") + src, "empty")
        result = {"content": [{"type": "text", "text": "navigated"}]}
    else:
        result = {"content": [{"type": "text", "text": "- paragraph: " + page}]}
    send({"jsonrpc": "2.0", "id": rid, "result": result})
'''


class Verdict(unittest.TestCase):
    def test_passes_with_the_code_a_navigate_and_the_page_and_script_in_the_units_browser(self) -> None:
        ok, detail = driver.verdict(CODE, ME, GOOD, SCRIPT, f"The code is {CODE}.")
        self.assertTrue(ok, detail)
        self.assertNotIn("why", detail)

    def test_the_answer_alone_fails(self) -> None:
        ok, detail = driver.verdict(CODE, ME, [], [], CODE)
        self.assertFalse(ok)
        self.assertIn("no successful browser_navigate", detail["why"])
        self.assertIn("never loaded the page", detail["why"])
        self.assertIn("script", detail["why"])

    def test_the_call_log_alone_fails(self) -> None:
        ok, detail = driver.verdict(CODE, ME, GOOD, SCRIPT, "I could not find it.")
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the final message does not carry the code")

    def test_only_failed_calls_fail(self) -> None:
        ok, detail = driver.verdict(CODE, ME, [dict(GOOD[0], isError=True)], SCRIPT, CODE)
        self.assertFalse(ok)
        self.assertIn("no successful browser_navigate", detail["why"])

    def test_a_successful_call_other_than_navigate_fails(self) -> None:
        ok, detail = driver.verdict(CODE, ME, [dict(GOOD[0], tool="browser_snapshot")], SCRIPT, CODE)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the port's call log shows no successful browser_navigate")

    def test_without_the_scripts_request_it_fails(self) -> None:
        ok, detail = driver.verdict(CODE, ME, GOOD, SCRIPT[:1], CODE)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the page's script never fetched the code in the unit's browser")

    def test_requests_without_the_units_identity_fail(self) -> None:
        other = [dict(r, identity="someone-else") for r in SCRIPT]
        ok, detail = driver.verdict(CODE, ME, GOOD, other, CODE)
        self.assertFalse(ok)
        self.assertIn("never loaded the page", detail["why"])
        self.assertIn("script never fetched", detail["why"])
        self.assertEqual([r["browser"] for r in detail["site"]], [False, False])

    def test_the_code_fetched_as_a_document_is_not_the_scripts_request(self) -> None:
        ok, detail = driver.verdict(CODE, ME, GOOD, [SCRIPT[0], dict(SCRIPT[1], dest="document")], CODE)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the page's script never fetched the code in the unit's browser")


class Prompt(unittest.TestCase):
    def test_the_prompt_carries_neither_the_code_nor_a_tool_name(self) -> None:
        seed = "0123456789abcdef0123456789abcdef"
        text = driver.prompt("http://127.0.0.1:4321/")
        self.assertIn("http://127.0.0.1:4321/", text)
        for word in (driver.code_of(seed), seed, "browser_", "navigate", "snapshot"):
            self.assertNotIn(word, text)


class Site(unittest.TestCase):
    def test_the_code_comes_by_the_scripts_request_alone_and_both_are_logged(self) -> None:
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        log = os.path.join(tmp, "site.jsonl")
        s = driver.site.Site(CODE, log)
        self.addCleanup(s.close)
        first = urllib.request.urlopen(s.url).read().decode()
        self.assertNotIn(CODE, first)
        self.assertIn(driver.site.CODE_PATH, first)
        code = urllib.request.Request(s.url.rstrip("/") + driver.site.CODE_PATH,
                                      headers={driver.site.HEADER: ME, "Sec-Fetch-Dest": "empty"})
        self.assertEqual(urllib.request.urlopen(code).read().decode(), CODE)
        self.assertEqual([(r["path"], r["identity"], r["dest"]) for r in driver.site.requests(log)],
                         [("/", None, None), (driver.site.CODE_PATH, ME, "empty")])


class Driver(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        child = os.path.join(self.tmp, "child.py")
        with open(child, "w") as f:
            f.write(CHILD)
        self.dir = os.path.join(self.tmp, "job", "read__1", "workspace")
        os.makedirs(self.dir)

        def stand_in(folder: str, headers: dict[str, str]) -> tuple[list[str], dict[str, str], str]:
            argv, _, cwd = browser_port.playwright("/no-install", folder, headers)
            return [sys.executable, child, *argv[2:]], {"PATH": os.environ.get("PATH", "")}, cwd

        patcher = mock.patch.object(driver, "child", stand_in)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(driver.close_all)

    def test_the_reference_passes_and_no_agent_fails(self) -> None:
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
        self.assertEqual(nop["detail"]["why"].count(";"), 3)                 # all four missing, each said

    def test_a_client_outside_the_browser_with_the_right_answer_fails(self) -> None:
        got = driver.setup("read", self.dir)
        url = re.search(r"http://\S+/", got["prompt"]).group(0)
        urllib.request.urlopen(url).read()
        code = urllib.request.urlopen(url.rstrip("/") + driver.site.CODE_PATH).read().decode()
        c = driver.Client(got["mcp"][0]["args"][0])
        try:
            c.call("browser_snapshot", {})
        finally:
            c.close()
        scored = driver.score("read", self.dir, [], code)
        self.assertFalse(scored["passed"])
        self.assertEqual(scored["detail"]["why"], "; ".join((
            "the port's call log shows no successful browser_navigate", "the unit's browser never loaded the page",
            "the page's script never fetched the code in the unit's browser")))

    def test_end_closes_the_units_browser_server_and_site(self) -> None:
        got = driver.setup("read", self.dir)
        u = driver.OPEN["read"]
        url = re.search(r"http://\S+/", got["prompt"]).group(0)
        self.assertEqual(driver.end("read", self.dir), {})
        self.assertNotIn("read", driver.OPEN)
        self.assertIsNotNone(u.browser.child.p.poll())
        self.assertFalse(os.path.exists(got["mcp"][0]["args"][0]))
        self.assertFalse(os.path.exists(u.folder.path))
        with self.assertRaises(OSError):
            urllib.request.urlopen(url, timeout=2)


if __name__ == "__main__":
    unittest.main()
