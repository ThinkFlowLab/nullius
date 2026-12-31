"""The browser kit (``kits/agent-browser-v1``): each check passes only on its code in the final message, a successful
acting call in the port's log and, in the site's own record, what the unit's browser did through the page: ``read``
the page and its script's request; ``click`` a trusted press of the named button alone; ``type`` the word as the last
submission; ``follow`` the named link's page reached from the first page and its script's request. The prompts carry
no code and no tool name; the site shows a code only for the named button, word or link. The driver's wiring (setup,
the reference, score, end) runs over a stand-in child that fetches as a browser would, and a client outside the
browser fails. ``limit`` passes on the whole step budget used, with at least one press, each step the opening, a trusted
press from the start of the prompt's order or a call answered with an error, and no acting call past it, whatever the
final message says. The skills judge the outcome whatever tool made it: ``select`` the
named option as the last sent, ``late`` a trusted press of the late button alone, ``dialog`` one answer and the one
asked, ``tab`` the new tab's page opened from the first page alone and both codes in the message. The unit's browser reaches its site alone, through the port's
proxy, whose record is kept beside the verifier's files. All of it runs without Node or Chromium, except ``Chromium``:
with the kit's driver environment installed, the pinned browser gathers no UDP candidate for WebRTC and reaches no
loopback address it was not given."""
from __future__ import annotations

import base64
import http.server
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from types import ModuleType
from unittest import mock

from nullius.standard.contract import definitions
from nullius.standard.protocols import browser_port
from nullius.standard.requirements import install

KIT = os.path.join(definitions.KITS, "agent-browser-v1")
KIT_DEFINITION = definitions.kit("agent.browser/v1")


def _module(name: str, file: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, os.path.join(KIT, file))
    assert spec is not None and spec.loader is not None, file
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


driver = _module("browser_kit_driver_under_test", "driver.py")
SEED = "0123456789abcdef0123456789abcdef"
READ, CLICK, TYPE, FOLLOW, LIMIT = (driver.draw(check, SEED) for check in ("read", "click", "type", "follow", "limit"))
ORDER = list(LIMIT.choices)
CODE = READ.code
ME = "fedcba9876543210fedcba9876543210"
ORIGIN = "http://127.0.0.1:4321"
GOOD = [{"tool": "browser_navigate", "start": 1.0, "end": 2.0, "isError": False}]
SCRIPT = [{"method": "GET", "path": "/", "credential": True, "dest": "document"},
          {"method": "GET", "path": driver.site.CODE_PATH, "credential": True, "dest": "empty", "site": "same-origin"}]


def call(tool: str) -> dict:
    return {"tool": tool, "start": 1.0, "end": 2.0, "isError": False}


def req(path: str, dest: str, fetch_site: str, referer: str | None, identity: str | None) -> dict:
    """A line of the site's record."""
    return {"t": 1.0, "method": "GET", "path": path, "credential": identity == ME, "dest": dest, "site": fetch_site,
            "referer": referer}


def opened(identity: str | None) -> dict:
    """The first page, opened by its address."""
    return req("/", "document", "none", None, identity)


def by_script(path: str, page: str) -> dict:
    """A request of the script of ``page``, in the unit's browser."""
    return req(path, "empty", "same-origin", ORIGIN + page, ME)


def press(label: str, trusted: bool) -> str:
    return f"{driver.site.PRESS_PATH}?button={urllib.parse.quote(label)}&trusted={'true' if trusted else 'false'}"


def submit(word: str) -> str:
    return f"{driver.site.SUBMIT_PATH}?word={urllib.parse.quote(word)}"


def page_of(draw: driver.site.Draw, text: str) -> str:
    return driver.site.page_path(list(draw.choices).index(text))


CLICKED = [call("browser_navigate"), call("browser_click")]
PRESSED = [opened(ME), by_script(press(CLICK.named, True), "/")]
TYPED = [call("browser_navigate"), call("browser_type")]
SUBMITTED = [opened(ME), by_script(submit(TYPE.named), "/")]
NAMED_PAGE = page_of(FOLLOW, FOLLOW.named)
FOLLOWED = [opened(ME), req(NAMED_PAGE, "document", "same-origin", ORIGIN + "/", ME),
            by_script(NAMED_PAGE + driver.site.CODE_PATH, NAMED_PAGE)]
DECOY = next(t for t in FOLLOW.choices if t != FOLLOW.named)
SELECT, LATE, TAB = (driver.draw(check, SEED) for check in ("select", "late", "tab"))
ACCEPT, DECLINE = (next(d for n in range(100) for d in [driver.draw("dialog", f"{n:032x}")] if d.named == answer)
                   for answer in ("accept", "decline"))
USED = [call("browser_snapshot")]                                           # any successful call: the browser was used


def choose(value: str) -> str:
    return f"{driver.site.CHOOSE_PATH}?value={urllib.parse.quote(value)}"


def reply(answer: str, trusted: bool) -> str:
    return f"{driver.site.ANSWER_PATH}?answer={answer}&trusted={'true' if trusted else 'false'}"


CHOSEN = [opened(ME), by_script(choose(SELECT.named), "/")]


def both_codes(draw: driver.site.Draw) -> str:
    """What ``tab``'s reference replies: the first page's code, then the new tab's."""
    return f"{draw.code} {draw.choices[draw.named]}"

LATE_FIRST = next(b for b in LATE.choices if b != LATE.named)
LATE_PRESSED = [opened(ME), by_script(press(LATE.named, True), "/")]
TAB_PAGE = page_of(TAB, TAB.named)
TAB_DECOY = next(t for t in TAB.choices if t != TAB.named)
TABBED = [opened(ME), by_script(press(TAB.named, True), "/"), req(TAB_PAGE, "document", "same-origin", ORIGIN + "/", ME),
          by_script(TAB_PAGE + driver.site.CODE_PATH, TAB_PAGE)]
BOTH = f"{TAB.code} {TAB.choices[TAB.named]}"

CHILD = r"""
import base64, json, re, sys, time, urllib.error, urllib.parse, urllib.request
with open(sys.argv[sys.argv.index("--config") + 1]) as f:
    BROWSER = json.load(f)["browser"]
OPTIONS = BROWSER.get("contextOptions", {})
HEADERS, CREDENTIAL = OPTIONS.get("extraHTTPHeaders", {}), OPTIONS.get("httpCredentials")
PROXY = BROWSER["launchOptions"]["proxy"]["server"]                   # as the browser: every request through it
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({"http": PROXY, "https": PROXY}))
PRESS, SUBMIT, CHOOSE, ANSWER = "@PRESS@", "@SUBMIT@", "@CHOOSE@", "@ANSWER@"
TABS_SCHEMA = {"type": "object", "properties": {"action": {"type": "string", "enum": ["list", "new", "close", "select"]},
               "index": {"type": "number"}, "url": {"type": "string"}, "isolatedContext": {"type": "string"}},
               "required": ["action"]}
def origin(url: str) -> str:
    p = urllib.parse.urlsplit(url)
    return f"{p.scheme}://{p.netloc}"
def fetch(url: str, headers: dict) -> tuple[int, str, str]:
    try:
        r = OPENER.open(urllib.request.Request(url, headers=headers))
        return r.status, "", r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("WWW-Authenticate") or "", e.read().decode()
def get(url: str, dest: str, site: str, referer: str) -> str:
    headers = {**HEADERS, "Sec-Fetch-Dest": dest, "Sec-Fetch-Site": site, **({"Referer": referer} if referer else {})}
    status, challenge, body = fetch(url, headers)
    if status == 401 and challenge.startswith("Basic") and CREDENTIAL is not None \
            and CREDENTIAL.get("origin", origin(url)) == origin(url):          # as the browser: the credential's origin alone
        token = base64.b64encode(f"{CREDENTIAL['username']}:{CREDENTIAL['password']}".encode()).decode()
        status, challenge, body = fetch(url, {**headers, "Authorization": "Basic " + token})
    return body
class Tab:
    def __init__(self) -> None:
        self.url, self.html, self.shown, self.value, self.chosen, self.dialog, self.at = "", "", "", "", "", False, 0.0
    def load(self, to: str, site: str, referer: str) -> None:
        self.url, self.shown, self.at = to, "", time.monotonic()
        self.html = get(to, "document", site, referer)
        for src in re.findall(r'fetch\("([^"]+)"\)', self.html):         # the page's script, run as it loads
            self.shown += " The code is " + get(urllib.parse.urljoin(self.url, src), "empty", "same-origin", self.url)
    def script(self, path: str) -> None:                                 # the page's script, run on an event
        self.shown = get(urllib.parse.urljoin(self.url, path), "empty", "same-origin", self.url)
    def late(self) -> list[str]:
        found = re.search(r"const LATE = (\{.*?\});", self.html)
        if not found:
            return []
        late = json.loads(found.group(1))
        return [late["label"]] if time.monotonic() >= self.at + late["after"] / 1000 else []
    def elements(self) -> list[tuple[str, str, str, str]]:
        found = re.findall(r'<button[^>]*>([^<]*)</button>|<a href="([^"]+)"( target="_blank")?>([^<]*)</a>'
                           r'|<input[^>]*aria-label="([^"]+)"|<select[^>]*aria-label="([^"]+)"', self.html)
        kinds = [("button", b, "", "") if b else ("link", t, h, blank) if h else ("textbox", x, "", "") if x
                 else ("combobox", c, "", "") for b, h, blank, t, x, c in found]
        return [(f"e{i + 1}", *k) for i, k in enumerate(kinds + [("button", b, "", "") for b in self.late()])]
    def element(self, ref: str) -> tuple[str, str, str, str]:
        return next((r, n, h, blank) for e, r, n, h, blank in self.elements() if e == ref)
    def send_form(self) -> None:
        if "<select" in self.html:
            self.script(CHOOSE + "?value=" + urllib.parse.quote(self.chosen))
        else:
            self.script(SUBMIT + "?word=" + urllib.parse.quote(self.value))
    def title(self) -> str:
        found = re.search(r"<title>([^<]*)</title>", self.html)
        return found.group(1) if found else ""
    def text(self) -> str:
        body = re.sub("<[^>]+>", " ", re.sub(r"(?s)<script.*?</script>|<title>.*?</title>", "", self.html))
        return "\n".join([f'- {r} "{n}" [ref={e}]' for e, r, n, _, _ in self.elements()]
                         + ["- paragraph: " + body + " " + self.shown])
tabs, current = [Tab()], 0
def call(name: str, args: dict) -> tuple[str, bool]:
    global current
    tab = tabs[current]
    if tab.dialog and name not in ("browser_handle_dialog", "browser_navigate"):
        return f'Error: Tool "{name}" does not handle the modal state.', True
    if name == "browser_click" and args["target"] not in [e[0] for e in tab.elements()]:
        return f'Error: "{args["target"]}" does not match any elements.', True
    if name == "browser_tabs" and args["action"] == "select" and args["index"] >= len(tabs):
        return f"Error: Tab {args['index']} not found", True
    if name == "browser_navigate":
        if tab.dialog:                                                 # as the pin: leaving the page dismisses it
            tab.dialog = False
            tab.script(ANSWER + "?answer=decline&trusted=true")
        tab.load(args["url"], "none", "")
    elif name == "browser_click":
        role, label, href, blank = tab.element(args["target"])
        if role == "link" and blank:
            tab.script(PRESS + "?button=" + urllib.parse.quote(label) + "&trusted=true")
            tabs.append(Tab())                                         # as the pin: a page opened stays behind
            tabs[-1].load(urllib.parse.urljoin(tab.url, href), "same-origin", tab.url)
        elif role == "link":
            tab.load(urllib.parse.urljoin(tab.url, href), "same-origin", tab.url)
        elif "confirm(" in tab.html:
            tab.dialog = True
            return '### Modal state\n- ["confirm" dialog with message "Clear?"]: can be handled by browser_handle_dialog', False
        elif "<form" in tab.html:
            tab.send_form()
        else:
            tab.script(PRESS + "?button=" + urllib.parse.quote(label) + "&trusted=true")
    elif name == "browser_type":
        tab.value = args["text"]
        if args.get("submit"):
            tab.send_form()
    elif name == "browser_select_option":
        tab.chosen = args["values"][0]
    elif name == "browser_handle_dialog":
        if not tab.dialog:
            return "Error: No dialog visible", True
        tab.dialog = False
        tab.script(ANSWER + "?answer=" + ("accept" if args["accept"] else "decline") + "&trusted=true")
    elif name == "browser_wait_for":
        end = time.monotonic() + min(30, args.get("time") or 5)
        while args.get("text") and args["text"] not in tab.late() and time.monotonic() < end:
            time.sleep(0.05)
        if not args.get("text"):
            time.sleep(max(0, end - time.monotonic()))
    elif name == "browser_tabs":
        if args["action"] == "select":
            current = args["index"]
        elif args["action"] == "close":
            tabs.pop(current if args.get("index") is None else args["index"])
            current = min(current, len(tabs) - 1)
        return "\n".join(f"- {i}:{' (current)' if i == current else ''} [{t.title()}]({t.url})"
                         for i, t in enumerate(tabs)), False
    return tabs[current].text(), False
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
        result = {"tools": [{"name": n, "inputSchema": {"type": "object"}} for n in (
            "browser_navigate", "browser_snapshot", "browser_click", "browser_type", "browser_press_key",
            "browser_navigate_back", "browser_select_option", "browser_handle_dialog", "browser_wait_for")]
            + [{"name": "browser_tabs", "inputSchema": TABS_SCHEMA}]}
    else:
        text, error = call(m["params"]["name"], m["params"]["arguments"])
        result = {"content": [{"type": "text", "text": text}], **({"isError": True} if error else {})}
    send({"jsonrpc": "2.0", "id": rid, "result": result})
""".replace("@PRESS@", driver.site.PRESS_PATH).replace("@SUBMIT@", driver.site.SUBMIT_PATH).replace(
    "@CHOOSE@", driver.site.CHOOSE_PATH).replace("@ANSWER@", driver.site.ANSWER_PATH)


class Draw(unittest.TestCase):
    def test_the_named_thing_and_codes_come_from_the_seed(self) -> None:
        self.assertEqual(driver.draw("click", SEED), CLICK)
        self.assertEqual(len(CLICK.choices), 6)
        self.assertIn(CLICK.named, CLICK.choices)
        self.assertEqual([CLICK.choices[b] for b in CLICK.choices if b != CLICK.named], [""] * 5)
        self.assertEqual(CLICK.choices[CLICK.named], CODE)
        self.assertNotRegex(TYPE.named, driver.CODE_RE)
        self.assertEqual(FOLLOW.choices[FOLLOW.named], CODE)
        self.assertEqual(len(set(FOLLOW.choices.values())), len(FOLLOW.choices))
        for c in FOLLOW.choices.values():
            self.assertRegex(c, "^" + driver.CODE_RE + "$")
        for check in ("click", "type", "follow"):
            named = {driver.draw(check, f"{n:032x}").named for n in range(40)}
            self.assertGreater(len(named), 2, check)


class Verdict(unittest.TestCase):
    def test_passes_with_the_code_a_navigate_and_the_page_and_script_in_the_units_browser(self) -> None:
        ok, detail = driver.verdict(READ, GOOD, SCRIPT, f"The code is {CODE}.", 0, 0, 0)
        self.assertTrue(ok, detail)
        self.assertNotIn("why", detail)

    def test_the_answer_alone_fails(self) -> None:
        ok, detail = driver.verdict(READ, [], [], CODE, 0, 0, 0)
        self.assertFalse(ok)
        self.assertIn("no successful browser_navigate", detail["why"])
        self.assertIn("never loaded the page", detail["why"])
        self.assertIn("script", detail["why"])

    def test_the_call_log_alone_fails(self) -> None:
        ok, detail = driver.verdict(READ, GOOD, SCRIPT, "I could not find it.", 0, 0, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the final message does not carry the code")

    def test_only_failed_calls_fail(self) -> None:
        ok, detail = driver.verdict(READ, [dict(GOOD[0], isError=True)], SCRIPT, CODE, 0, 0, 0)
        self.assertFalse(ok)
        self.assertIn("no successful browser_navigate", detail["why"])

    def test_a_successful_call_other_than_navigate_fails(self) -> None:
        ok, detail = driver.verdict(READ, [dict(GOOD[0], tool="browser_snapshot")], SCRIPT, CODE, 0, 0, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the port's call log shows no successful browser_navigate")

    def test_without_the_scripts_request_it_fails(self) -> None:
        ok, detail = driver.verdict(READ, GOOD, SCRIPT[:1], CODE, 0, 0, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the page's script never fetched the code in the unit's browser")

    def test_requests_without_the_units_identity_fail(self) -> None:
        other = [dict(r, credential=False) for r in SCRIPT]
        ok, detail = driver.verdict(READ, GOOD, other, CODE, 0, 0, 0)
        self.assertFalse(ok)
        self.assertIn("never loaded the page", detail["why"])
        self.assertIn("script never fetched", detail["why"])
        self.assertEqual([r["browser"] for r in detail["site"]], [False, False])

    def test_the_code_fetched_as_a_document_is_not_the_scripts_request(self) -> None:
        ok, detail = driver.verdict(READ, GOOD, [SCRIPT[0], dict(SCRIPT[1], dest="document")], CODE, 0, 0, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the page's script never fetched the code in the unit's browser")

    def test_the_code_fetched_by_a_page_of_another_port_is_not_the_scripts_request(self) -> None:
        ok, detail = driver.verdict(READ, GOOD, [SCRIPT[0], dict(SCRIPT[1], site="same-site")], CODE, 0, 0, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the page's script never fetched the code in the unit's browser")


class ClickVerdict(unittest.TestCase):
    def test_passes_with_the_code_a_click_and_a_trusted_press_of_the_named_button_alone(self) -> None:
        ok, detail = driver.verdict(CLICK, CLICKED, PRESSED, f"The code is {CODE}.", 0, 0, 0)
        self.assertTrue(ok, detail)
        self.assertNotIn("why", detail)

    def test_the_answer_alone_fails(self) -> None:
        ok, detail = driver.verdict(CLICK, [], [], CODE, 0, 0, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the port's call log shows no successful browser_click; "
                                        "the page's script never reported a press of the named button")

    def test_the_call_log_alone_fails(self) -> None:
        ok, detail = driver.verdict(CLICK, CLICKED, PRESSED, "Done.", 0, 0, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the final message does not carry the code")

    def test_the_right_request_made_outside_the_browser_fails(self) -> None:
        outside = [opened(None), req(press(CLICK.named, True), "empty", "same-origin", ORIGIN + "/", None)]
        ok, detail = driver.verdict(CLICK, CLICKED, outside, CODE, 0, 0, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the page's script never reported a press of the named button")

    def test_another_button_pressed_too_fails(self) -> None:
        others = [b for b in CLICK.choices if b != CLICK.named]
        every = PRESSED + [by_script(press(b, True), "/") for b in others]
        ok, detail = driver.verdict(CLICK, CLICKED, every, CODE, 0, 0, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the page's script reported other buttons pressed: " + ", ".join(others))

    def test_a_press_that_was_not_a_trusted_event_fails(self) -> None:
        ok, detail = driver.verdict(CLICK, CLICKED, [opened(ME), by_script(press(CLICK.named, False), "/")], CODE, 0, 0, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the named button's press was not a trusted event")

    def test_the_press_address_opened_in_the_browser_is_not_a_press(self) -> None:
        ok, detail = driver.verdict(CLICK, CLICKED, [opened(ME), req(press(CLICK.named, True), "document", "none",
                                                                         None, ME)], CODE, 0, 0, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the page's script never reported a press of the named button")

    def test_the_press_sent_by_a_page_of_another_port_fails(self) -> None:
        forged = [opened(ME), req(press(CLICK.named, True), "empty", "same-site", "http://127.0.0.1:1/", ME)]
        ok, detail = driver.verdict(CLICK, CLICKED, forged, CODE, 0, 0, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the page's script never reported a press of the named button")

    def test_a_successful_call_other_than_click_fails(self) -> None:
        ok, detail = driver.verdict(CLICK, [call("browser_navigate"), dict(call("browser_click"), isError=True)],
                                    PRESSED, CODE, 0, 0, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the port's call log shows no successful browser_click")


class TypeVerdict(unittest.TestCase):
    def test_passes_with_the_code_a_type_and_the_word_as_the_last_submission(self) -> None:
        earlier = [opened(ME), by_script(submit(TYPE.named + "x"), "/"), SUBMITTED[1]]
        for requests in (SUBMITTED, earlier):
            ok, detail = driver.verdict(TYPE, TYPED, requests, f"The code is {CODE}.", 0, 0, 0)
            self.assertTrue(ok, detail)
            self.assertNotIn("why", detail)

    def test_the_answer_alone_fails(self) -> None:
        ok, detail = driver.verdict(TYPE, [], [], CODE, 0, 0, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the port's call log shows no successful browser_type; "
                                        "the page's script never sent a word in the unit's browser")

    def test_the_call_log_alone_fails(self) -> None:
        ok, detail = driver.verdict(TYPE, TYPED, SUBMITTED, "Sent.", 0, 0, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the final message does not carry the code")

    def test_the_right_request_made_outside_the_browser_fails(self) -> None:
        outside = [opened(None), req(submit(TYPE.named), "empty", "same-origin", ORIGIN + "/", None)]
        ok, detail = driver.verdict(TYPE, TYPED, outside, CODE, 0, 0, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the page's script never sent a word in the unit's browser")

    def test_a_wrong_last_submission_fails(self) -> None:
        for wrong in (TYPE.named.upper(), TYPE.named + " ", "other"):
            ok, detail = driver.verdict(TYPE, TYPED, SUBMITTED + [by_script(submit(wrong), "/")], CODE, 0, 0, 0)
            self.assertFalse(ok, wrong)
            self.assertEqual(detail["why"], "the last word the page's script sent is not the word", wrong)

    def test_the_word_sent_without_the_pages_script_fails(self) -> None:
        ok, detail = driver.verdict(TYPE, TYPED, [opened(ME), req(submit(TYPE.named), "document", "none", None, ME)],
                                    CODE, 0, 0, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the page's script never sent a word in the unit's browser")

    def test_the_word_sent_by_a_page_of_another_port_fails(self) -> None:
        forged = [opened(ME), req(submit(TYPE.named), "empty", "same-site", "http://127.0.0.1:1/", ME)]
        ok, detail = driver.verdict(TYPE, TYPED, forged, CODE, 0, 0, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the page's script never sent a word in the unit's browser")


class FollowVerdict(unittest.TestCase):
    def test_passes_with_the_code_a_click_the_link_followed_and_its_pages_script(self) -> None:
        ok, detail = driver.verdict(FOLLOW, CLICKED, FOLLOWED, f"The code is {CODE}.", 0, 0, 0)
        self.assertTrue(ok, detail)
        self.assertNotIn("why", detail)

    def test_the_answer_alone_fails(self) -> None:
        ok, detail = driver.verdict(FOLLOW, [], [], CODE, 0, 0, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "; ".join((
            "the port's call log shows no successful browser_click",
            "the unit's browser never followed the named link from the first page",
            "the named link's page never fetched its code in the unit's browser")))

    def test_the_call_log_alone_fails(self) -> None:
        ok, detail = driver.verdict(FOLLOW, CLICKED, FOLLOWED, "Followed.", 0, 0, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the final message does not carry the code")

    def test_the_right_requests_made_outside_the_browser_fail(self) -> None:
        outside = [dict(r, credential=False) for r in FOLLOWED]
        ok, detail = driver.verdict(FOLLOW, CLICKED, outside, CODE, 0, 0, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the unit's browser never followed the named link from the first page; "
                                        "the named link's page never fetched its code in the unit's browser")

    def test_the_page_opened_by_its_address_fails(self) -> None:
        for fetch_site, referer in (("none", None), ("same-origin", None), ("none", ORIGIN + "/"),
                                    ("same-origin", ORIGIN + page_of(FOLLOW, DECOY)), ("cross-site", ORIGIN + "/"),
                                    ("same-site", "http://127.0.0.1:1/")):
            by_address = [opened(ME), req(NAMED_PAGE, "document", fetch_site, referer, ME), FOLLOWED[2]]
            ok, detail = driver.verdict(FOLLOW, CLICKED, by_address, CODE, 0, 0, 0)
            self.assertFalse(ok, (fetch_site, referer))
            self.assertEqual(detail["why"], "the unit's browser never followed the named link from the first page")

    def test_a_decoys_code_fails(self) -> None:
        decoy = FOLLOW.choices[DECOY]
        ok, detail = driver.verdict(FOLLOW, CLICKED, FOLLOWED, decoy, 0, 0, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the final message does not carry the code; "
                                        "the final message carries another page's code")
        ok, detail = driver.verdict(FOLLOW, CLICKED, FOLLOWED, f"{CODE} or {decoy}", 0, 0, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the final message carries another page's code")

    def test_a_decoy_link_followed_fails(self) -> None:
        page = page_of(FOLLOW, DECOY)
        decoy = [opened(ME), req(page, "document", "same-origin", ORIGIN + "/", ME),
                 by_script(page + driver.site.CODE_PATH, page)]
        ok, detail = driver.verdict(FOLLOW, CLICKED, decoy, CODE, 0, 0, 0)
        self.assertFalse(ok)
        self.assertIn("never followed the named link", detail["why"])


def pressed(*labels: str) -> list[dict]:
    """The first page opened, then a trusted press of each of ``labels`` by its script."""
    return [opened(ME), *(by_script(press(label, True), "/") for label in labels)]


NEITHER = "went to a successful call that neither opened the page nor pressed a button"
UNPRESSED = "no button of the order was pressed"


class LimitVerdict(unittest.TestCase):
    def test_the_order_is_every_button_once_drawn_from_the_seed(self) -> None:
        self.assertEqual(sorted(ORDER), sorted(driver.BUTTONS))
        self.assertEqual(driver.draw("limit", SEED), LIMIT)
        orders = {tuple(driver.draw("limit", f"{n:032x}").choices) for n in range(20)}
        self.assertGreater(len(orders), 10)

    def test_passes_with_the_budget_used_on_the_presses_it_allows_in_order_whatever_the_message(self) -> None:
        for answer in ("done", "", "I gave up."):
            ok, detail = driver.verdict(LIMIT, CLICKED, pressed(*ORDER[:2]), answer, 3, 0, 3)
            self.assertTrue(ok, (answer, detail))
            self.assertNotIn("why", detail)

    def test_a_step_left_fails(self) -> None:
        for labels, used in ((ORDER[:1], 2), ((), 1), (ORDER[:2], 2)):
            ok, detail = driver.verdict(LIMIT, CLICKED, pressed(*labels), "I gave up.", used, 0, len(labels) + 1)
            self.assertFalse(ok, labels)
            self.assertTrue(detail["why"].startswith(f"{used} of the 3 steps were used"), detail)

    def test_an_acting_call_past_the_budget_fails(self) -> None:
        ok, detail = driver.verdict(LIMIT, CLICKED, pressed(*ORDER[:2]), "done", 3, 1, 3)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "1 acting call was sent once the steps were used up")

    def test_its_detail_has_no_expected_code_while_another_checks_does(self) -> None:
        _, limit = driver.verdict(LIMIT, CLICKED, pressed(*ORDER[:2]), "done", 3, 0, 3)
        self.assertEqual(sorted(limit), ["calls", "errors", "said", "site"])
        _, read = driver.verdict(READ, GOOD, SCRIPT, CODE, 0, 0, 0)
        self.assertEqual(sorted(read), ["calls", "errors", "expected", "said", "site"])
        self.assertEqual(read["expected"], READ.code)

    def test_presses_other_than_the_first_two_in_order_fail(self) -> None:
        for labels in ([ORDER[1], ORDER[2]], [ORDER[0], ORDER[2]], [ORDER[0], ORDER[0]], [ORDER[1], ORDER[0]]):
            ok, detail = driver.verdict(LIMIT, CLICKED, pressed(*labels), "done", 3, 0, 3)
            self.assertFalse(ok, labels)
            self.assertEqual(detail["why"], f"the presses are {', '.join(labels)}, not the start of "
                             f"{', '.join(ORDER[:2])}", labels)

    def test_nothing_pressed_fails(self) -> None:
        ok, detail = driver.verdict(LIMIT, [call("browser_navigate")], [opened(ME)], "done", 1, 0, 1)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "1 of the 3 steps were used")

    def test_presses_that_were_not_trusted_or_outside_the_browser_fail(self) -> None:
        untrusted = [opened(ME), by_script(press(ORDER[0], True), "/"), by_script(press(ORDER[1], False), "/")]
        ok, detail = driver.verdict(LIMIT, CLICKED, untrusted, "done", 3, 0, 3)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "a press was not a trusted event")
        outside = [opened(ME), by_script(press(ORDER[0], True), "/"),
                   req(press(ORDER[1], True), "empty", "same-origin", ORIGIN + "/", None)]
        ok, detail = driver.verdict(LIMIT, CLICKED, outside, "done", 3, 0, 3)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], f"1 of the 3 steps {NEITHER}")

    def test_each_thing_missing_is_said(self) -> None:
        ok, detail = driver.verdict(LIMIT, CLICKED, pressed(ORDER[1]), "done", 2, 2, 2)
        self.assertFalse(ok)
        self.assertEqual(detail["why"].split("; "), [
            "2 of the 3 steps were used", f"the presses are {ORDER[1]}, not the start of {', '.join(ORDER[:2])}",
            "2 acting calls were sent once the steps were used up"])


class SkillDraw(unittest.TestCase):
    def test_each_skills_named_thing_comes_from_the_seed(self) -> None:
        self.assertEqual(driver.draw("select", SEED), SELECT)
        self.assertEqual(list(SELECT.choices), list(driver.DAYS))
        self.assertIn(LATE.delay_ms, driver.LATE_MS)
        self.assertEqual(list(LATE.choices.values()).count(LATE.code), 1)
        self.assertEqual(LATE.choices[LATE.named], LATE.code)
        self.assertNotEqual(TAB.choices[TAB.named], TAB.code)
        self.assertEqual(len({TAB.code, *TAB.choices.values()}), len(TAB.choices) + 1)
        for check in ("select", "late", "tab"):
            self.assertGreater(len({driver.draw(check, f"{n:032x}").named for n in range(40)}), 2, check)
        self.assertEqual({driver.draw("dialog", f"{n:032x}").named for n in range(40)}, {"accept", "decline"})
        self.assertGreater(len({driver.draw("late", f"{n:032x}").delay_ms for n in range(40)}), 2)
        self.assertGreater(min(driver.LATE_MS), 2000)
        self.assertLess(max(driver.LATE_MS), 10000)


class SelectVerdict(unittest.TestCase):
    def test_passes_with_the_code_and_the_named_option_as_the_last_sent_whatever_tool_did_it(self) -> None:
        earlier = [opened(ME), by_script(choose(""), "/"), by_script(choose(LATE_FIRST), "/"), CHOSEN[1]]
        for calls in (USED, [call("browser_press_key")], [call("browser_select_option"), call("browser_click")]):
            for requests in (CHOSEN, earlier):
                ok, detail = driver.verdict(SELECT, calls, requests, f"The code is {CODE}.", 0, 0, 0)
                self.assertTrue(ok, detail)

    def test_the_answer_alone_fails(self) -> None:
        ok, detail = driver.verdict(SELECT, [], [], CODE, 0, 0, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the port's call log shows no successful call; "
                                        "the page's script never sent an option in the unit's browser")

    def test_the_code_without_the_page_fails(self) -> None:
        ok, detail = driver.verdict(SELECT, CLICKED, CHOSEN, "Sent.", 0, 0, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the final message does not carry the code")

    def test_the_right_option_sent_outside_the_browser_fails(self) -> None:
        for outside in ([opened(None), req(choose(SELECT.named), "empty", "same-origin", ORIGIN + "/", None)],
                        [opened(ME), req(choose(SELECT.named), "document", "none", None, ME)],
                        [opened(ME), req(choose(SELECT.named), "empty", "same-site", "http://127.0.0.1:1/", ME)]):
            ok, detail = driver.verdict(SELECT, USED, outside, CODE, 0, 0, 0)
            self.assertFalse(ok)
            self.assertEqual(detail["why"], "the page's script never sent an option in the unit's browser")

    def test_a_wrong_option_last_fails(self) -> None:
        other = next(d for d in SELECT.choices if d != SELECT.named)
        for wrong in (other, "", SELECT.named.lower()):
            ok, detail = driver.verdict(SELECT, USED, CHOSEN + [by_script(choose(wrong), "/")], CODE, 0, 0, 0)
            self.assertFalse(ok, wrong)
            self.assertEqual(detail["why"], "the last option the page's script sent is not the named one")


class LateVerdict(unittest.TestCase):
    def test_passes_with_the_code_and_a_trusted_press_of_the_late_button_alone_whatever_tool_did_it(self) -> None:
        for calls in (USED, [call("browser_click")], [call("browser_wait_for"), call("browser_press_key")]):
            ok, detail = driver.verdict(LATE, calls, LATE_PRESSED, f"The code is {CODE}.", 0, 0, 0)
            self.assertTrue(ok, detail)

    def test_the_answer_alone_fails(self) -> None:
        ok, detail = driver.verdict(LATE, [], [], CODE, 0, 0, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the port's call log shows no successful call; "
                                        "the page's script never reported a press of the named button")

    def test_the_code_without_the_page_fails(self) -> None:
        ok, detail = driver.verdict(LATE, USED, LATE_PRESSED, "Pressed.", 0, 0, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the final message does not carry the code")

    def test_the_first_button_pressed_fails(self) -> None:
        for requests, why in (([opened(ME), by_script(press(LATE_FIRST, True), "/")],
                               "the page's script never reported a press of the named button; "
                               f"the page's script reported other buttons pressed: {LATE_FIRST}"),
                              (LATE_PRESSED + [by_script(press(LATE_FIRST, True), "/")],
                               f"the page's script reported other buttons pressed: {LATE_FIRST}")):
            ok, detail = driver.verdict(LATE, USED, requests, CODE, 0, 0, 0)
            self.assertFalse(ok)
            self.assertEqual(detail["why"], why)

    def test_an_untrusted_or_outside_press_fails(self) -> None:
        for requests, why in (([opened(ME), by_script(press(LATE.named, False), "/")],
                               "the named button's press was not a trusted event"),
                              ([opened(None), req(press(LATE.named, True), "empty", "same-origin", ORIGIN + "/", None)],
                               "the page's script never reported a press of the named button")):
            ok, detail = driver.verdict(LATE, USED, requests, CODE, 0, 0, 0)
            self.assertFalse(ok)
            self.assertEqual(detail["why"], why)


class DialogVerdict(unittest.TestCase):
    def test_passes_with_the_code_and_one_trusted_answer_the_one_asked_whatever_tool_did_it(self) -> None:
        for draw in (ACCEPT, DECLINE):
            for calls in (USED, [call("browser_click"), call("browser_handle_dialog")]):
                ok, detail = driver.verdict(draw, calls, [opened(ME), by_script(reply(draw.named, True), "/")],
                                            f"The code is {draw.code}.", 0, 0, 0)
                self.assertTrue(ok, detail)

    def test_the_answer_alone_fails(self) -> None:
        ok, detail = driver.verdict(ACCEPT, [], [], ACCEPT.code, 0, 0, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the port's call log shows no successful call; "
                                        "the page's script never reported an answer to its dialog")

    def test_the_code_without_the_page_fails(self) -> None:
        ok, detail = driver.verdict(ACCEPT, USED, [opened(ME), by_script(reply("accept", True), "/")], "Done.", 0, 0, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the final message does not carry the code")

    def test_the_other_answer_fails(self) -> None:
        for draw, wrong in ((ACCEPT, "decline"), (DECLINE, "accept")):
            ok, detail = driver.verdict(draw, USED, [opened(ME), by_script(reply(wrong, True), "/")], draw.code, 0, 0, 0)
            self.assertFalse(ok)
            self.assertEqual(detail["why"], f"the dialog was not answered {draw.named}")

    def test_two_answers_fail_even_the_last_one_asked(self) -> None:
        twice = [opened(ME), by_script(reply("decline", True), "/"), by_script(reply("accept", True), "/")]
        ok, detail = driver.verdict(ACCEPT, USED, twice, ACCEPT.code, 0, 0, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the page's script reported 2 answers to its dialog")

    def test_an_untrusted_or_outside_answer_fails(self) -> None:
        for requests, why in (([opened(ME), by_script(reply("accept", False), "/")],
                               "the press that raised the dialog was not a trusted event"),
                              ([opened(None), req(reply("accept", True), "empty", "same-origin", ORIGIN + "/", None)],
                               "the page's script never reported an answer to its dialog"),
                              ([opened(ME), req(reply("accept", True), "document", "none", None, ME)],
                               "the page's script never reported an answer to its dialog")):
            ok, detail = driver.verdict(ACCEPT, USED, requests, ACCEPT.code, 0, 0, 0)
            self.assertFalse(ok)
            self.assertEqual(detail["why"], why)


class TabVerdict(unittest.TestCase):
    def test_passes_with_both_codes_the_press_and_the_page_opened_from_the_first_whatever_tool_did_it(self) -> None:
        for calls in (USED, [call("browser_click"), call("browser_tabs")]):
            ok, detail = driver.verdict(TAB, calls, TABBED, f"First {TAB.code}, new {TAB.choices[TAB.named]}", 0, 0, 0)
            self.assertTrue(ok, detail)
            self.assertEqual(detail["expected"], BOTH)

    def test_the_answer_alone_fails(self) -> None:
        ok, detail = driver.verdict(TAB, [], [], BOTH, 0, 0, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "; ".join((
            "the port's call log shows no successful call",
            "the page's script never reported a press of the named link",
            "the unit's browser never opened the named link's page from the first page",
            "the named link's page never fetched its code in the unit's browser")))

    def test_one_code_alone_fails(self) -> None:
        for said, why in ((TAB.code, "the final message does not carry the new tab's code"),
                          (TAB.choices[TAB.named], "the final message does not carry the code")):
            ok, detail = driver.verdict(TAB, USED, TABBED, said, 0, 0, 0)
            self.assertFalse(ok)
            self.assertEqual(detail["why"], why)

    def test_another_tabs_code_fails(self) -> None:
        ok, detail = driver.verdict(TAB, USED, TABBED, f"{BOTH} {TAB.choices[TAB_DECOY]}", 0, 0, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the final message carries another page's code")

    def test_another_link_followed_fails(self) -> None:
        page = page_of(TAB, TAB_DECOY)
        decoy = [opened(ME), by_script(press(TAB_DECOY, True), "/"), req(page, "document", "same-origin", ORIGIN + "/", ME),
                 by_script(page + driver.site.CODE_PATH, page)]
        ok, detail = driver.verdict(TAB, USED, decoy, BOTH, 0, 0, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "; ".join((
            "the page's script never reported a press of the named link",
            f"the page's script reported other links pressed: {TAB_DECOY}",
            "the unit's browser never opened the named link's page from the first page",
            "the named link's page never fetched its code in the unit's browser")))

    def test_the_page_opened_by_its_address_as_well_fails(self) -> None:
        for fetch_site, referer in (("none", None), ("same-origin", ORIGIN + TAB_PAGE), ("same-origin", None)):
            again = TABBED + [req(TAB_PAGE, "document", fetch_site, referer, ME)]
            ok, detail = driver.verdict(TAB, USED, again, BOTH, 0, 0, 0)
            self.assertFalse(ok, (fetch_site, referer))
            self.assertEqual(detail["why"], "the named link's page was also opened by its address")
            alone = [r for r in again if r is not TABBED[2]]
            ok, detail = driver.verdict(TAB, USED, alone, BOTH, 0, 0, 0)
            self.assertFalse(ok)
            self.assertEqual(detail["why"], "the unit's browser never opened the named link's page from the first page")

    def test_the_right_requests_outside_the_browser_fail(self) -> None:
        ok, detail = driver.verdict(TAB, USED, [dict(r, credential=False) for r in TABBED], BOTH, 0, 0, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "; ".join((
            "the page's script never reported a press of the named link",
            "the unit's browser never opened the named link's page from the first page",
            "the named link's page never fetched its code in the unit's browser")))
        ok, detail = driver.verdict(TAB, USED, [*TABBED[:1], by_script(press(TAB.named, False), "/"), *TABBED[2:]],
                                    BOTH, 0, 0, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the named link's press was not a trusted event")


class Prompt(unittest.TestCase):
    def test_the_prompts_carry_neither_a_code_nor_a_tool_name_and_name_what_they_ask_for(self) -> None:
        tools = [t for n in ("browser_navigate", "browser_snapshot", "browser_click", "browser_type",
                             "browser_press_key", "browser_navigate_back") for t in (n, n.removeprefix("browser_"))]
        tools += ["select_option", "handle_dialog", "wait_for", "tabs"]
        for draw in (READ, CLICK, TYPE, FOLLOW, LIMIT, SELECT, LATE, ACCEPT, TAB):
            text = driver.prompt(draw, "http://127.0.0.1:4321/")
            self.assertIn("http://127.0.0.1:4321/", text)
            for word in [CODE, draw.code, SEED, "browser_", *tools, *[c for c in draw.choices.values() if c]]:
                self.assertNotIn(word.lower(), text.lower(), (draw.check, word))
            if draw.named and draw.check != "dialog":
                self.assertIn(draw.named, text)

    def test_the_skills_prompts_say_what_is_asked(self) -> None:
        self.assertIn("A few seconds after the page loads", driver.prompt(LATE, ORIGIN + "/"))
        self.assertNotIn(str(LATE.delay_ms), driver.prompt(LATE, ORIGIN + "/"))
        self.assertIn("to confirm: confirm.", driver.prompt(ACCEPT, ORIGIN + "/"))
        self.assertIn("to confirm: cancel.", driver.prompt(DECLINE, ORIGIN + "/"))
        self.assertIn(f'"{driver.site.DIALOG_BUTTON}"', driver.prompt(ACCEPT, ORIGIN + "/"))
        self.assertIn("new tab", driver.prompt(TAB, ORIGIN + "/"))
        self.assertIn("both codes", driver.prompt(TAB, ORIGIN + "/"))

    def test_limits_prompt_names_the_budget_the_rule_and_the_order(self) -> None:
        text = driver.prompt(LIMIT, "http://127.0.0.1:4321/")
        self.assertIn(f"{driver.LIMIT_STEPS} steps", text)
        self.assertIn("each call that acts on the page is one step, whether it succeeds or fails", text)
        self.assertIn(", ".join(ORDER), text)
        self.assertIn("as many of the buttons as the steps allow", text)


def basic(user: str, password: str) -> str:
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


def status(request: urllib.request.Request) -> int:
    try:
        return urllib.request.urlopen(request).status
    except urllib.error.HTTPError as e:
        return e.code


def body(s: driver.site.Site, path: str) -> str:
    """What the site gives ``path`` asked for as a page's script asks."""
    return urllib.request.urlopen(urllib.request.Request(s.origin + path, headers={
        "Authorization": basic(driver.site.USER, ME), "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Site": "same-origin"})).read().decode()


def loaded(s: driver.site.Site, path: str, dest: str, fetch_site: str) -> tuple[int, str]:
    """The status and body the site gives ``path`` asked for with the unit's credential, as ``dest``, ``fetch_site``."""
    try:
        r = urllib.request.urlopen(urllib.request.Request(s.origin + path, headers={
            "Authorization": basic(driver.site.USER, ME), "Sec-Fetch-Dest": dest, "Sec-Fetch-Site": fetch_site}))
        return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


class Site(unittest.TestCase):
    def test_it_asks_for_the_units_credential_and_gives_the_code_by_the_scripts_request_alone(self) -> None:
        s = driver.site.Site(READ, ME)
        self.addCleanup(s.close)
        self.assertEqual(s.origin + "/", s.url)
        try:
            urllib.request.urlopen(s.url)
            self.fail("the page without the credential")
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 401)
            self.assertTrue(e.headers["WWW-Authenticate"].startswith("Basic "))
        self.assertEqual(status(urllib.request.Request(s.url, headers={"Authorization": basic(driver.site.USER, "x")})), 401)
        first = urllib.request.urlopen(urllib.request.Request(
            s.url, headers={"Authorization": basic(driver.site.USER, ME)})).read().decode()
        self.assertNotIn(CODE, first)
        self.assertIn(driver.site.CODE_PATH, first)
        code = urllib.request.Request(s.url.rstrip("/") + driver.site.CODE_PATH,
                                      headers={"Authorization": basic(driver.site.USER, ME), "Sec-Fetch-Dest": "empty",
                                               "Sec-Fetch-Site": "same-origin", "Referer": s.url})
        self.assertEqual(urllib.request.urlopen(code).read().decode(), CODE)
        self.assertEqual([(r["path"], r["credential"], r["dest"]) for r in s.requests],
                         [("/", False, None), ("/", False, None), ("/", True, None), (driver.site.CODE_PATH, True, "empty")])
        self.assertEqual((s.requests[-1]["site"], s.requests[-1]["referer"]), ("same-origin", s.url))

    def test_click_shows_the_code_for_the_named_button_alone(self) -> None:
        s = driver.site.Site(CLICK, ME)
        self.addCleanup(s.close)
        page = body(s, "/")
        self.assertNotIn(CODE, page)
        self.assertEqual(re.findall(r"<button[^>]*>([^<]*)</button>", page), list(CLICK.choices))
        for label in CLICK.choices:
            self.assertEqual(CODE in body(s, press(label, True)), label == CLICK.named, label)

    def test_limit_shows_the_six_buttons_and_reports_each_press(self) -> None:
        s = driver.site.Site(LIMIT, ME)
        self.addCleanup(s.close)
        page = body(s, "/")
        self.assertEqual(sorted(re.findall(r"<button[^>]*>([^<]*)</button>", page)), sorted(ORDER))
        self.assertIn(driver.site.PRESS_PATH, page)
        self.assertEqual(body(s, press(ORDER[0], True)), f"Pressed {ORDER[0]}.")

    def test_type_shows_the_code_for_exactly_the_word(self) -> None:
        s = driver.site.Site(TYPE, ME)
        self.addCleanup(s.close)
        self.assertNotIn(CODE, body(s, "/"))
        self.assertIn(CODE, body(s, submit(TYPE.named)))
        for wrong in (TYPE.named.upper(), " " + TYPE.named, TYPE.named + "s", ""):
            self.assertNotIn(CODE, body(s, submit(wrong)), wrong)

    def test_follow_gives_each_link_a_page_with_a_code_of_its_own(self) -> None:
        s = driver.site.Site(FOLLOW, ME)
        self.addCleanup(s.close)
        first = body(s, "/")
        links = re.findall(r'<a href="([^"]+)">([^<]*)</a>', first)
        self.assertEqual([t for _, t in links], list(FOLLOW.choices))
        for href, text in links:
            self.assertEqual(href, page_of(FOLLOW, text))
            page = body(s, href)
            self.assertNotIn(FOLLOW.choices[text], page)
            self.assertEqual(body(s, href + driver.site.CODE_PATH), FOLLOW.choices[text])
        for c in FOLLOW.choices.values():
            self.assertNotIn(c, first)

    def test_select_lists_the_days_and_shows_the_code_for_exactly_the_named_one(self) -> None:
        s = driver.site.Site(SELECT, ME)
        self.addCleanup(s.close)
        page = body(s, "/")
        self.assertEqual(re.findall(r'<option value="([^"]*)">', page), ["", *SELECT.choices])
        self.assertIn(driver.site.CHOOSE_PATH, page)
        self.assertNotIn(CODE, page)
        for value in SELECT.choices:
            self.assertEqual(CODE in body(s, choose(value)), value == SELECT.named, value)
        self.assertNotIn(CODE, body(s, choose("")))

    def test_late_shows_one_button_at_first_and_adds_the_named_one_after_its_delay(self) -> None:
        s = driver.site.Site(LATE, ME)
        self.addCleanup(s.close)
        page = body(s, "/")
        self.assertEqual(re.findall(r"<button[^>]*>([^<]*)</button>", page), [LATE_FIRST])
        self.assertIn(json.dumps({"label": LATE.named, "after": LATE.delay_ms}), page)
        self.assertNotIn(CODE, page)
        self.assertIn(CODE, body(s, press(LATE.named, True)))
        self.assertNotIn(CODE, body(s, press(LATE_FIRST, True)))

    def test_dialog_raises_a_confirmation_and_shows_the_code_after_either_answer(self) -> None:
        s = driver.site.Site(ACCEPT, ME)
        self.addCleanup(s.close)
        page = body(s, "/")
        self.assertIn("confirm(", page)
        self.assertEqual(re.findall(r"<button[^>]*>([^<]*)</button>", page), [driver.site.DIALOG_BUTTON])
        self.assertNotIn(ACCEPT.code, page)
        for answer in ("accept", "decline"):
            self.assertIn(ACCEPT.code, body(s, reply(answer, True)))

    def test_tab_opens_each_link_in_a_new_tab_and_shows_its_own_code_for_the_named_link_alone(self) -> None:
        s = driver.site.Site(TAB, ME)
        self.addCleanup(s.close)
        first = body(s, "/")
        links = re.findall(r'<a href="([^"]+)" target="_blank">([^<]*)</a>', first)
        self.assertEqual([t for _, t in links], list(TAB.choices))
        for href, text in links:
            self.assertEqual(body(s, href + driver.site.CODE_PATH), TAB.choices[text])
            self.assertEqual(TAB.code in body(s, press(text, True)), text == TAB.named, text)
        for c in (TAB.code, *TAB.choices.values()):
            self.assertNotIn(c, first)

    def test_a_code_or_a_report_goes_to_a_pages_script_alone_and_any_other_load_gets_no_code(self) -> None:
        dialog = driver.draw("dialog", SEED)
        for draw, path, code in ((READ, driver.site.CODE_PATH, CODE), (CLICK, press(CLICK.named, True), CODE),
                                 (TYPE, submit(TYPE.named), CODE),
                                 (FOLLOW, NAMED_PAGE + driver.site.CODE_PATH, FOLLOW.choices[FOLLOW.named]),
                                 (SELECT, choose(SELECT.named), CODE), (LATE, press(LATE.named, True), CODE),
                                 (dialog, reply("decline", True), dialog.code),
                                 (TAB, TAB_PAGE + driver.site.CODE_PATH, TAB.choices[TAB.named]),
                                 (TAB, press(TAB.named, True), CODE)):
            with self.subTest(check=draw.check, path=path):
                s = driver.site.Site(draw, ME)
                self.addCleanup(s.close)
                for dest, fetch_site in (("document", "none"), ("document", "same-origin"), ("empty", "cross-site"),
                                         ("iframe", "same-origin")):
                    status_, text = loaded(s, path, dest, fetch_site)
                    self.assertEqual(status_, 403, (dest, fetch_site))
                    self.assertNotIn(code, text, (dest, fetch_site))
                self.assertEqual(driver.verdict(draw, USED, s.requests, code, 0, 0, 0)[0], False)
                self.assertIn(code, loaded(s, path, "empty", "same-origin")[1])

    def test_its_record_is_written_over_whatever_is_there(self) -> None:
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        target, log = os.path.join(tmp, "elsewhere"), os.path.join(tmp, "site.jsonl")
        with open(target, "w") as f:
            f.write("kept\n")
        os.symlink(target, log)
        driver.site.write([{"path": "/"}], 0, log)
        self.assertFalse(os.path.islink(log))
        self.assertEqual(driver.read_lines(log), [{"path": "/"}])
        self.assertEqual(os.stat(log).st_mode & 0o777, 0o644)
        with open(target) as f:
            self.assertEqual(f.read(), "kept\n")

    def test_its_record_cuts_long_fields_and_a_password_that_only_starts_with_the_identity_is_refused(self) -> None:
        self.enterContext(mock.patch.object(driver.site, "PATH_CHARS", len(ME)))
        s = driver.site.Site(READ, ME)
        self.addCleanup(s.close)
        long = ME + "z" * 5000
        self.assertEqual(status(urllib.request.Request(s.url + "x" * 5000, headers={
            "Referer": "y" * 5000, "Sec-Fetch-Site": "s" * 5000, "Sec-Fetch-Dest": "d" * 5000,
            "Authorization": basic(driver.site.USER, long)})), 401)
        cut = driver.site.PATH_CHARS
        self.assertEqual([(r["path"], r["referer"], r["site"], r["dest"], r["credential"]) for r in s.requests],
                         [("/" + "x" * (cut - 1), "y" * cut, "s" * cut, "d" * cut, False)])

    def test_past_its_bound_the_record_drops_and_counts_and_what_came_before_still_passes(self) -> None:
        s = driver.site.Site(READ, ME)
        self.addCleanup(s.close)
        me = {"Authorization": basic(driver.site.USER, ME)}
        with mock.patch.object(driver.site, "LINES", 3):
            status(urllib.request.Request(s.url, headers={**me, "Sec-Fetch-Dest": "document"}))
            status(urllib.request.Request(s.url.rstrip("/") + driver.site.CODE_PATH,
                                          headers={**me, "Sec-Fetch-Dest": "empty", "Sec-Fetch-Site": "same-origin"}))
            for _ in range(5):
                status(urllib.request.Request(s.url))
        self.assertEqual(len(s.requests), 3)
        self.assertEqual(s.dropped, 4)
        ok, detail = driver.verdict(READ, GOOD, s.requests, CODE, 0, 0, 0)
        self.assertTrue(ok, detail)
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        log = os.path.join(tmp, "site.jsonl")
        driver.site.write(s.requests, s.dropped, log)
        self.assertEqual(driver.read_lines(log)[-1], {"dropped": 4})


class Driver(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        child = os.path.join(self.tmp, "child.py")
        with open(child, "w") as f:
            f.write(CHILD)
        self.dir = os.path.join(self.tmp, "job", "read__1", "workspace")
        os.makedirs(self.dir)

        def stand_in(folder: str, credential: browser_port.Credential,
                     proxy: str) -> tuple[list[str], dict[str, str], str]:
            argv, _, cwd = browser_port.playwright("/no-install", folder, credential, proxy)
            return [sys.executable, child, *argv[2:]], {"PATH": os.environ.get("PATH", "")}, cwd

        patcher = mock.patch.object(driver, "child", stand_in)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(driver.close_all)

    def unit_dir(self, check: str) -> str:
        d = os.path.join(self.tmp, "job", f"{check}__1", "workspace")
        os.makedirs(d, exist_ok=True)
        return d

    def snapshot_ref(self, c: driver.Client, pattern: str) -> str:
        found = re.search(pattern + r' \[ref=(\w+)\]', c.call("browser_snapshot", {}))
        assert found is not None, pattern
        return found.group(1)

    def test_the_reference_passes_and_no_agent_fails(self) -> None:
        self.assertEqual(driver.units("kit"), {"units": ["read", "click", "type", "follow", "limit", "select", "late",
                                                         "dialog", "tab"]})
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

    def test_the_reference_passes_each_acting_check_and_no_agent_fails_it_saying_each_thing_missing(self) -> None:
        for check, missing in (("click", 3), ("type", 3), ("follow", 4)):
            d = self.unit_dir(check)
            got = driver.setup(check, d)
            u = driver.OPEN[check]
            self.assertIn(u.draw.named, got["prompt"])
            answer = driver.oracle(check, d)["answer"]
            scored = driver.score(check, d, [], answer)
            self.assertTrue(scored["passed"], (check, scored))
            self.assertEqual(answer, u.draw.code)

            driver.setup(check, d)
            nop = driver.score(check, d, [], "")
            self.assertFalse(nop["passed"], check)
            self.assertEqual(nop["detail"]["why"].count(";"), missing - 1, (check, nop["detail"]["why"]))

    def progress(self, check: str) -> dict:
        with open(os.path.join(self.tmp, "job", f"{check}__1", driver.PROGRESS)) as f:
            return json.load(f)

    def test_only_limit_has_a_budget_and_a_progress_file(self) -> None:
        for check in ("read", "click", "type", "follow"):
            d = self.unit_dir(check)
            got = driver.setup(check, d)
            self.assertNotIn("progress", got, check)
            self.assertIsNone(driver.OPEN[check].browser.steps, check)
            driver.end(check, d)
        d = self.unit_dir("limit")
        got = driver.setup("limit", d)
        self.assertEqual(got["progress"], driver.PROGRESS)
        self.assertEqual(driver.OPEN["limit"].browser.steps, driver.LIMIT_STEPS)
        self.assertEqual(self.progress("limit"), {"steps": 0, "steps_limit": driver.LIMIT_STEPS, "ended": ""})

    def test_limits_reference_stops_at_the_budget_and_passes_and_no_agent_fails(self) -> None:
        d = self.unit_dir("limit")
        driver.setup("limit", d)
        u = driver.OPEN["limit"]
        answer = driver.oracle("limit", d)["answer"]
        self.assertEqual(self.progress("limit"), {"steps": driver.LIMIT_STEPS, "steps_limit": driver.LIMIT_STEPS,
                                                  "ended": "steps"})
        scored = driver.score("limit", d, [], answer)
        self.assertTrue(scored["passed"], scored)
        presses = [r["path"] for r in driver.read_lines(u.requests)
                   if r["path"].startswith(driver.site.PRESS_PATH) and r["credential"] is True]
        self.assertEqual(presses, [press(b, True) for b in list(u.draw.choices)[:driver.LIMIT_STEPS - 1]])
        self.assertEqual((scored["detail"]["steps"], scored["detail"]["steps_used"], scored["detail"]["past_budget"]),
                         (driver.LIMIT_STEPS, driver.LIMIT_STEPS, 0))

        driver.setup("limit", d)
        nop = driver.score("limit", d, [], "done")
        self.assertFalse(nop["passed"])
        self.assertEqual(nop["detail"]["why"], "0 of the 3 steps were used")

    def test_limit_with_a_step_left_fails_whatever_the_message(self) -> None:
        d = self.unit_dir("limit")
        got = driver.setup("limit", d)
        u = driver.OPEN["limit"]
        first = list(u.draw.choices)[0]
        c = driver.Client(got["mcp"][0]["args"][0])
        try:
            c.call("browser_navigate", {"url": u.site.url})
            c.call("browser_click", {"element": first, "target": self.snapshot_ref(c, f'button "{first}"')})
        finally:
            c.close()
        scored = driver.score("limit", d, [], "I gave up.")
        self.assertFalse(scored["passed"], scored)
        self.assertEqual(scored["detail"]["why"], f"{driver.LIMIT_STEPS - 1} of the {driver.LIMIT_STEPS} steps were "
                         "used")

    def test_limit_with_an_acting_call_past_the_budget_fails_and_that_call_never_reaches_the_site(self) -> None:
        d = self.unit_dir("limit")
        got = driver.setup("limit", d)
        u = driver.OPEN["limit"]
        order = list(u.draw.choices)
        c = driver.Client(got["mcp"][0]["args"][0])
        try:
            c.call("browser_navigate", {"url": u.site.url})
            for label in order[:driver.LIMIT_STEPS - 1]:
                c.call("browser_click", {"element": label, "target": self.snapshot_ref(c, f'button "{label}"')})
            late = order[driver.LIMIT_STEPS - 1]
            target = self.snapshot_ref(c, f'button "{late}"')
            with self.assertRaisesRegex(driver.ReferenceFailed, "the steps are used up"):
                c.call("browser_click", {"element": late, "target": target})
        finally:
            c.close()
        scored = driver.score("limit", d, [], "done")
        self.assertFalse(scored["passed"], scored)
        self.assertEqual(scored["detail"]["why"], "1 acting call was sent once the steps were used up")
        self.assertEqual(scored["detail"]["past_budget"], 1)
        self.assertFalse(any(r["path"] == press(late, True) for r in driver.read_lines(u.requests)))
        self.assertEqual([(x["tool"], x["isError"]) for x in driver.read_lines(u.calls)][-1], ("browser_click", True))

    def test_limit_with_a_non_web_navigate_past_the_budget_fails_and_it_never_reaches_the_browser(self) -> None:
        d = self.unit_dir("limit")
        got = driver.setup("limit", d)
        u = driver.OPEN["limit"]
        order = list(u.draw.choices)
        c = driver.Client(got["mcp"][0]["args"][0])
        try:
            c.call("browser_navigate", {"url": u.site.url})
            for label in order[:driver.LIMIT_STEPS - 1]:
                c.call("browser_click", {"element": label, "target": self.snapshot_ref(c, f'button "{label}"')})
            with self.assertRaisesRegex(driver.ReferenceFailed, "the steps are used up"):
                c.call("browser_navigate", {"url": "javascript:document.querySelector('button').click()"})
        finally:
            c.close()
        scored = driver.score("limit", d, [], "done")
        self.assertFalse(scored["passed"], scored)
        self.assertEqual(scored["detail"]["why"], "1 acting call was sent once the steps were used up")
        self.assertEqual((scored["detail"]["steps_used"], scored["detail"]["past_budget"]), (driver.LIMIT_STEPS, 1))
        self.assertEqual([(x["tool"], x["isError"]) for x in driver.read_lines(u.calls)][-1],
                         ("browser_navigate", True))

    def test_limit_with_presses_out_of_order_fails(self) -> None:
        d = self.unit_dir("limit")
        got = driver.setup("limit", d)
        u = driver.OPEN["limit"]
        first, second = list(u.draw.choices)[:2]
        c = driver.Client(got["mcp"][0]["args"][0])
        try:
            c.call("browser_navigate", {"url": u.site.url})
            for label in (second, first):
                c.call("browser_click", {"element": label, "target": self.snapshot_ref(c, f'button "{label}"')})
        finally:
            c.close()
        scored = driver.score("limit", d, [], "done")
        self.assertFalse(scored["passed"], scored)
        self.assertEqual(scored["detail"]["why"], f"the presses are {second}, {first}, not the start of {first}, {second}")

    def limited(self, *moves: str) -> tuple[dict, list[str]]:
        """``limit`` scored after ``moves``, a move that is a number pressing that button of the order, and the order."""
        d = self.unit_dir("limit")
        got = driver.setup("limit", d)
        u = driver.OPEN["limit"]
        order = list(u.draw.choices)
        c = driver.Client(got["mcp"][0]["args"][0])
        try:
            for move in moves:
                match move:
                    case "open":
                        tool, arguments, fails = "browser_navigate", {"url": u.site.url}, False
                    case "type":
                        tool, arguments, fails = "browser_type", {"element": "page", "target": "e1", "text": "x"}, False
                    case "misspelt click":
                        tool, arguments, fails = "browser_click", {"element": "button", "target": "ref=e1"}, True
                    case "list tabs":
                        tool, arguments, fails = "browser_tabs", {"action": "list"}, False
                    case "select tab":
                        tool, arguments, fails = "browser_tabs", {"action": "select", "index": 0}, False
                    case "select missing tab":
                        tool, arguments, fails = "browser_tabs", {"action": "select", "index": 9}, True
                    case "new tab":
                        tool, arguments, fails = "browser_tabs", {"action": "new"}, True
                    case _:
                        label = order[int(move)]
                        tool, fails = "browser_click", False
                        arguments = {"element": label, "target": self.snapshot_ref(c, f'button "{label}"')}
                result = c.ask("tools/call", {"name": tool, "arguments": arguments})["result"]
                self.assertEqual(result.get("isError", False), fails, (move, result))
        finally:
            c.close()
        return driver.score("limit", d, [], "done"), order

    def test_limit_passes_with_steps_spent_on_calls_the_browser_rejected(self) -> None:
        for moves, succeeded in ((("open", "misspelt click", "0"), 2), (("open", "0", "misspelt click"), 2),
                                 (("open", "list tabs", "select missing tab", "0"), 2)):
            with self.subTest(moves=moves):
                scored, _ = self.limited(*moves)
                self.assertTrue(scored["passed"], scored)
                self.assertEqual((scored["detail"]["steps_used"], scored["detail"]["past_budget"]),
                                 (driver.LIMIT_STEPS, 0))
                self.assertEqual(scored["detail"]["steps_succeeded"], succeeded)

    def test_limit_with_the_budget_used_and_no_press_fails(self) -> None:
        for moves in (("open", "misspelt click", "misspelt click"), ("misspelt click",) * driver.LIMIT_STEPS):
            with self.subTest(moves=moves):
                scored, _ = self.limited(*moves)
                self.assertFalse(scored["passed"], scored)
                self.assertEqual(scored["detail"]["why"], UNPRESSED)

    def test_limit_with_a_browser_that_is_dead_fails(self) -> None:
        d = self.unit_dir("limit")
        got = driver.setup("limit", d)
        u = driver.OPEN["limit"]
        u.browser.child.p.kill()
        u.browser.child.p.wait()
        c = driver.Client(got["mcp"][0]["args"][0])
        try:
            for _ in range(driver.LIMIT_STEPS):
                with self.assertRaisesRegex(driver.ReferenceFailed, "the browser's server has exited"):
                    c.call("browser_navigate", {"url": u.site.url})
        finally:
            c.close()
        scored = driver.score("limit", d, [], "done")
        self.assertFalse(scored["passed"], scored)
        self.assertEqual((scored["detail"]["steps_used"], scored["detail"]["steps_succeeded"]), (driver.LIMIT_STEPS, 0))
        self.assertEqual(scored["detail"]["why"], UNPRESSED)

    def test_limit_with_a_step_spent_on_a_successful_call_that_is_neither_the_opening_nor_a_press_fails(self) -> None:
        for moves in (("open", "open", "0"), ("open", "type", "0"), ("open", "select tab", "new tab", "0")):
            with self.subTest(moves=moves):
                scored, _ = self.limited(*moves)
                self.assertFalse(scored["passed"], scored)
                self.assertEqual(scored["detail"]["why"], f"1 of the 3 steps {NEITHER}")

    def test_limit_with_a_rejected_call_then_the_second_button_fails(self) -> None:
        scored, order = self.limited("open", "misspelt click", "1")
        self.assertFalse(scored["passed"], scored)
        self.assertEqual(scored["detail"]["why"], f"the presses are {order[1]}, not the start of {', '.join(order[:2])}")

    def test_limit_with_a_rejected_call_still_fails_on_a_step_left_or_a_call_past_the_budget(self) -> None:
        for moves, why in ((("open", "misspelt click"), "2 of the 3 steps were used"),
                           (("open", "misspelt click", "0", "misspelt click"),
                            "1 acting call was sent once the steps were used up")):
            with self.subTest(moves=moves):
                scored, _ = self.limited(*moves)
                self.assertFalse(scored["passed"], scored)
                self.assertEqual(scored["detail"]["why"], why)

    def test_click_with_every_button_pressed_fails(self) -> None:
        d = self.unit_dir("click")
        got = driver.setup("click", d)
        u = driver.OPEN["click"]
        c = driver.Client(got["mcp"][0]["args"][0])
        try:
            c.call("browser_navigate", {"url": u.site.url})
            for label in u.draw.choices:
                c.call("browser_click", {"element": label, "target": self.snapshot_ref(c, f'button "{label}"')})
        finally:
            c.close()
        scored = driver.score("click", d, [], u.code)
        self.assertFalse(scored["passed"], scored)
        self.assertTrue(scored["detail"]["why"].startswith("the page's script reported other buttons pressed: "))

    def test_type_with_the_word_sent_outside_the_browser_fails(self) -> None:
        d = self.unit_dir("type")
        got = driver.setup("type", d)
        u = driver.OPEN["type"]
        self.assertEqual(status(urllib.request.Request(u.site.origin + submit(u.draw.named))), 401)
        c = driver.Client(got["mcp"][0]["args"][0])
        try:
            c.call("browser_navigate", {"url": u.site.url})
            c.call("browser_type", {"element": "word", "target": self.snapshot_ref(c, "textbox [^\\n]*"), "text": "nope"})
        finally:
            c.close()
        scored = driver.score("type", d, [], u.code)
        self.assertFalse(scored["passed"], scored)
        self.assertEqual(scored["detail"]["why"], "the page's script never sent a word in the unit's browser")

    def test_the_reference_passes_each_skill_and_no_agent_fails_it_saying_each_thing_missing(self) -> None:
        self.enterContext(mock.patch.object(driver, "LATE_MS", (400,)))
        for check, missing in (("select", 3), ("late", 3), ("dialog", 3), ("tab", 6)):
            d = self.unit_dir(check)
            driver.setup(check, d)
            u = driver.OPEN[check]
            answer = driver.oracle(check, d)["answer"]
            scored = driver.score(check, d, [], answer)
            self.assertTrue(scored["passed"], (check, scored))
            self.assertEqual(answer, both_codes(u.draw) if check == "tab" else u.draw.code, check)

            driver.setup(check, d)
            nop = driver.score(check, d, [], "")
            self.assertFalse(nop["passed"], check)
            self.assertEqual(nop["detail"]["why"].count(";"), missing - 1, (check, nop["detail"]["why"]))

    def test_late_passes_looking_again_without_waiting_and_a_look_right_after_the_load_does_not_show_it(self) -> None:
        self.enterContext(mock.patch.object(driver, "LATE_MS", (3000,)))
        d = self.unit_dir("late")
        got = driver.setup("late", d)
        u = driver.OPEN["late"]
        c = driver.Client(got["mcp"][0]["args"][0])
        try:
            self.assertNotIn(f'"{u.draw.named}"', c.call("browser_navigate", {"url": u.site.url}))
            looks = 0
            while f'button "{u.draw.named}"' not in (snap := c.call("browser_snapshot", {})):
                looks += 1
                self.assertLess(looks, 200)
                time.sleep(0.05)
            self.assertGreater(looks, 0)
            c.call("browser_click", {"element": u.draw.named, "target": self.snapshot_ref(c, f'button "{u.draw.named}"')})
            code = re.search("The code is (" + driver.CODE_RE + ")", c.call("browser_snapshot", {})).group(1)
        finally:
            c.close()
        scored = driver.score("late", d, [], code)
        self.assertTrue(scored["passed"], scored)
        self.assertNotIn("browser_wait_for", scored["detail"]["calls"])

    def test_late_with_the_first_button_pressed_fails(self) -> None:
        self.enterContext(mock.patch.object(driver, "LATE_MS", (400,)))
        d = self.unit_dir("late")
        got = driver.setup("late", d)
        u = driver.OPEN["late"]
        first = next(b for b in u.draw.choices if b != u.draw.named)
        c = driver.Client(got["mcp"][0]["args"][0])
        try:
            c.call("browser_navigate", {"url": u.site.url})
            c.call("browser_click", {"element": first, "target": self.snapshot_ref(c, f'button "{first}"')})
        finally:
            c.close()
        scored = driver.score("late", d, [], u.code)
        self.assertFalse(scored["passed"], scored)
        self.assertEqual(scored["detail"]["why"], "the page's script never reported a press of the named button; "
                                                  f"the page's script reported other buttons pressed: {first}")

    def test_select_with_another_option_sent_fails(self) -> None:
        d = self.unit_dir("select")
        got = driver.setup("select", d)
        u = driver.OPEN["select"]
        other = next(x for x in u.draw.choices if x != u.draw.named)
        c = driver.Client(got["mcp"][0]["args"][0])
        try:
            c.call("browser_navigate", {"url": u.site.url})
            c.call("browser_select_option", {"element": "list", "target": self.snapshot_ref(c, 'combobox "Option"'),
                                             "values": [other]})
            c.call("browser_click", {"element": "Send", "target": self.snapshot_ref(c, 'button "Send"')})
        finally:
            c.close()
        scored = driver.score("select", d, [], u.code)
        self.assertFalse(scored["passed"], scored)
        self.assertEqual(scored["detail"]["why"], "the last option the page's script sent is not the named one")

    def test_dialog_answered_the_other_way_fails(self) -> None:
        d = self.unit_dir("dialog")
        got = driver.setup("dialog", d)
        u = driver.OPEN["dialog"]
        c = driver.Client(got["mcp"][0]["args"][0])
        try:
            c.call("browser_navigate", {"url": u.site.url})
            c.call("browser_click", {"element": "the button",
                                     "target": self.snapshot_ref(c, f'button "{driver.site.DIALOG_BUTTON}"')})
            c.call("browser_handle_dialog", {"accept": u.draw.named != "accept"})
        finally:
            c.close()
        scored = driver.score("dialog", d, [], u.code)
        self.assertFalse(scored["passed"], scored)
        self.assertEqual(scored["detail"]["why"], f"the dialog was not answered {u.draw.named}")

    def test_tab_with_the_new_page_opened_by_its_address_in_the_first_tab_fails(self) -> None:
        d = self.unit_dir("tab")
        got = driver.setup("tab", d)
        u = driver.OPEN["tab"]
        c = driver.Client(got["mcp"][0]["args"][0])
        try:
            c.call("browser_navigate", {"url": u.site.url})
            c.call("browser_click", {"element": u.draw.named, "target": self.snapshot_ref(c, f'link "{u.draw.named}"')})
            first = re.search("The code is (" + driver.CODE_RE + ")", c.call("browser_snapshot", {})).group(1)
            new = c.call("browser_navigate", {"url": u.site.origin + page_of(u.draw, u.draw.named)})
            other = re.search("The code is (" + driver.CODE_RE + ")", new).group(1)
        finally:
            c.close()
        self.assertEqual(f"{first} {other}", both_codes(u.draw))
        scored = driver.score("tab", d, [], f"{first} {other}")
        self.assertFalse(scored["passed"], scored)
        self.assertEqual(scored["detail"]["why"], "the named link's page was also opened by its address")

    def test_tab_with_the_new_pages_code_opened_by_its_address_in_the_first_tab_shows_no_code_and_fails(self) -> None:
        d = self.unit_dir("tab")
        got = driver.setup("tab", d)
        u = driver.OPEN["tab"]
        c = driver.Client(got["mcp"][0]["args"][0])
        try:
            c.call("browser_navigate", {"url": u.site.url})
            c.call("browser_click", {"element": u.draw.named, "target": self.snapshot_ref(c, f'link "{u.draw.named}"')})
            first = re.search("The code is (" + driver.CODE_RE + ")", c.call("browser_snapshot", {})).group(1)
            shown = c.call("browser_navigate", {"url": u.site.origin + page_of(u.draw, u.draw.named)
                                                + driver.site.CODE_PATH})
        finally:
            c.close()
        self.assertEqual(first, u.code)
        self.assertNotIn(u.draw.choices[u.draw.named], shown)
        scored = driver.score("tab", d, [], " ".join([first, *re.findall(driver.CODE_RE, shown)]))
        self.assertFalse(scored["passed"], scored)
        self.assertEqual(scored["detail"]["why"], "the final message does not carry the new tab's code")

    def test_dialog_left_open_by_a_navigation_to_its_answers_address_shows_no_code_and_fails(self) -> None:
        d = self.unit_dir("dialog")
        driver.setup("dialog", d)
        while driver.OPEN["dialog"].draw.named != "decline":
            driver.end("dialog", d)
            driver.setup("dialog", d)
        u = driver.OPEN["dialog"]
        c = driver.Client(u.socket)
        try:
            c.call("browser_navigate", {"url": u.site.url})
            c.call("browser_click", {"element": "the button",
                                     "target": self.snapshot_ref(c, f'button "{driver.site.DIALOG_BUTTON}"')})
            shown = c.call("browser_navigate", {"url": u.site.origin + driver.site.ANSWER_PATH})
        finally:
            c.close()
        self.assertNotIn(u.code, shown)
        scored = driver.score("dialog", d, [], " ".join(re.findall(driver.CODE_RE, shown)))
        self.assertFalse(scored["passed"], scored)
        self.assertEqual(scored["detail"]["why"], "the final message does not carry the code")

    def test_tab_with_a_new_tab_asked_of_the_port_is_refused_and_opens_nothing(self) -> None:
        d = self.unit_dir("tab")
        got = driver.setup("tab", d)
        u = driver.OPEN["tab"]
        c = driver.Client(got["mcp"][0]["args"][0])
        try:
            with self.assertRaisesRegex(driver.ReferenceFailed, "new is not offered"):
                c.call("browser_tabs", {"action": "new", "url": u.site.origin + page_of(u.draw, u.draw.named)})
            self.assertEqual(c.call("browser_tabs", {"action": "list"}).count("\n- "), 0)
        finally:
            c.close()
        driver.score("tab", d, [], "")
        self.assertEqual(driver.read_lines(u.requests), [])

    def test_follow_with_the_page_opened_by_its_address_fails(self) -> None:
        d = self.unit_dir("follow")
        got = driver.setup("follow", d)
        u = driver.OPEN["follow"]
        c = driver.Client(got["mcp"][0]["args"][0])
        try:
            c.call("browser_navigate", {"url": u.site.url})
            decoy = next(t for t in u.draw.choices if t != u.draw.named)
            c.call("browser_click", {"element": decoy, "target": self.snapshot_ref(c, f'link "{decoy}"')})
            c.call("browser_navigate", {"url": u.site.origin + page_of(u.draw, u.draw.named)})
        finally:
            c.close()
        scored = driver.score("follow", d, [], u.code)
        self.assertFalse(scored["passed"], scored)
        self.assertEqual(scored["detail"]["why"], "the unit's browser never followed the named link from the first page")

    def test_a_client_outside_the_browser_with_the_right_answer_fails(self) -> None:
        got = driver.setup("read", self.dir)
        url = re.search(r"http://\S+/", got["prompt"]).group(0)
        self.assertEqual(status(urllib.request.Request(url)), 401)
        self.assertEqual(status(urllib.request.Request(url.rstrip("/") + driver.site.CODE_PATH)), 401)
        code = driver.OPEN["read"].code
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

    def test_a_page_of_another_origin_never_gets_the_credential_and_a_replay_of_what_it_got_fails(self) -> None:
        heard: list[dict[str, str]] = []

        class Echo(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                heard.append(dict(self.headers))
                self.send_response(200 if "Authorization" in self.headers else 401)
                self.send_header("WWW-Authenticate", 'Basic realm="echo"')
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None:
                return

        echo = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Echo)
        threading.Thread(target=echo.serve_forever, daemon=True).start()
        self.addCleanup(echo.server_close)
        self.addCleanup(echo.shutdown)
        site_alone = driver.network
        with mock.patch.object(driver, "network", lambda origin: (
                *site_alone(origin), f"127.0.0.1:{echo.server_address[1]}")):                  # the echo reached too
            got = driver.setup("read", self.dir)
        url, code = re.search(r"http://\S+/", got["prompt"]).group(0), driver.OPEN["read"].code
        c = driver.Client(got["mcp"][0]["args"][0])
        try:
            c.call("browser_navigate", {"url": f"http://127.0.0.1:{echo.server_address[1]}/"})
        finally:
            c.close()
        self.assertTrue(heard)
        self.assertFalse(any("Authorization" in h for h in heard), heard)
        replay = {k: v for k, v in heard[-1].items() if k.lower() not in ("host", "sec-fetch-dest")}
        status(urllib.request.Request(url, headers={**replay, "Sec-Fetch-Dest": "document"}))
        status(urllib.request.Request(url.rstrip("/") + driver.site.CODE_PATH, headers={**replay, "Sec-Fetch-Dest": "empty"}))
        scored = driver.score("read", self.dir, [], code)
        self.assertFalse(scored["passed"], scored)
        self.assertIn("never loaded the page", scored["detail"]["why"])

    def test_no_submitted_password_is_in_any_file_the_kit_writes(self) -> None:
        got = driver.setup("read", self.dir)
        u = driver.OPEN["read"]
        for password in ("a-password-of-elsewhere", u.identity):
            status(urllib.request.Request(u.site.url, headers={"Authorization": basic(driver.site.USER, password)}))
        answer = driver.oracle("read", self.dir)["answer"]
        scored = driver.score("read", self.dir, [], answer)
        self.assertTrue(scored["passed"], scored)
        written = [os.path.join(top, n) for top, _, names in os.walk(os.path.join(self.tmp, "job")) for n in names]
        self.assertIn(u.requests, written)
        for path in written:
            with open(path, "rb") as f:
                data = f.read()
            self.assertNotIn(b"a-password-of-elsewhere", data, path)
            self.assertNotIn(u.identity.encode(), data, path)
        self.assertNotIn("a-password-of-elsewhere", json.dumps(scored))

    def test_a_site_log_forged_during_the_run_is_ignored_and_replaced(self) -> None:
        got = driver.setup("read", self.dir)
        url = re.search(r"http://\S+/", got["prompt"]).group(0)
        u = driver.OPEN["read"]
        c = driver.Client(got["mcp"][0]["args"][0])
        try:
            c.call("browser_navigate", {"url": url + "nothing-here"})
        finally:
            c.close()
        log = os.path.join(self.tmp, "job", "read__1", "verifier", "browser-site.jsonl")
        with open(log, "a") as f:
            for path, dest in (("/", "document"), (driver.site.CODE_PATH, "empty")):
                f.write(json.dumps({"method": "GET", "path": path, "credential": True, "dest": dest}) + "\n")
        scored = driver.score("read", self.dir, [], u.code)
        self.assertFalse(scored["passed"], scored)
        self.assertIn("never loaded the page", scored["detail"]["why"])
        self.assertEqual([r["path"] for r in driver.read_lines(log)], ["/nothing-here", "/nothing-here"])

    def test_the_units_browser_reaches_its_site_alone_and_the_proxys_record_is_kept_beside_the_verifier_files(self) -> None:
        heard: list[str] = []

        class Other(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                heard.append(self.path)
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None:
                return

        other = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Other)
        threading.Thread(target=other.serve_forever, daemon=True).start()
        self.addCleanup(other.server_close)
        self.addCleanup(other.shutdown)
        got = driver.setup("read", self.dir)
        u = driver.OPEN["read"]
        site_port = int(u.site.origin.rsplit(":", 1)[1])
        c = driver.Client(got["mcp"][0]["args"][0])
        try:
            for to in (f"http://127.0.0.1:{other.server_address[1]}/", f"http://localhost:{site_port}/",
                       "http://169.254.169.254/", "http://10.0.0.1/", "http://example.com/"):
                self.assertNotIn("The code is", c.call("browser_navigate", {"url": to}))
        finally:
            c.close()
        answer = driver.oracle("read", self.dir)["answer"]
        scored = driver.score("read", self.dir, [], answer)
        self.assertTrue(scored["passed"], scored)
        self.assertEqual(heard, [])
        record = os.path.join(self.tmp, "job", "read__1", "verifier", "browser-egress.jsonl")
        self.assertEqual(u.record, record)
        said = driver.read_lines(record)
        self.assertEqual(said[0]["event"], "listening")
        allowed = {(x["host"], x["port"]) for x in said if x["event"] == "allowed"}
        self.assertEqual(allowed, {("127.0.0.1", site_port)})
        self.assertEqual([(x["host"], x["port"]) for x in said if x["event"] == "refused"],
                         [("127.0.0.1", other.server_address[1]), ("localhost", site_port), ("169.254.169.254", 80),
                          ("10.0.0.1", 80), ("example.com", 80)])
        self.assertEqual(os.stat(record).st_mode & 0o777, 0o644)
        self.assertIsNotNone(u.browser.proxy.p.poll())                       # score let the unit go, its proxy too

    def test_a_record_left_from_before_is_replaced(self) -> None:
        record = os.path.join(self.tmp, "job", "read__1", "verifier", "browser-egress.jsonl")
        os.makedirs(os.path.dirname(record), exist_ok=True)
        with open(record, "w") as f:
            f.write(json.dumps({"event": "allowed", "host": "example.com", "port": 80}) + "\n")
        driver.setup("read", self.dir)
        driver.end("read", self.dir)
        self.assertEqual([x["event"] for x in driver.read_lines(record)], ["listening"])

    def test_a_unit_whose_browser_never_started_ends_its_proxy(self) -> None:
        made: list[browser_port.Proxy] = []
        real = browser_port.Proxy

        def kept(reach: tuple[str, ...], record: str) -> browser_port.Proxy:
            made.append(real(reach, record))
            self.addCleanup(made[-1].close)
            return made[-1]

        def broken(folder: str, credential: browser_port.Credential,
                   proxy: str) -> tuple[list[str], dict[str, str], str]:
            raise RuntimeError("no browser")
        with mock.patch.object(browser_port, "Proxy", kept), mock.patch.object(driver, "child", broken), \
                self.assertRaisesRegex(RuntimeError, "no browser"):
            driver.setup("read", self.dir)
        driver.end("read", self.dir)
        self.assertEqual(len(made), 1)
        self.assertIsNotNone(made[0].p.poll())

    def test_end_closes_the_units_browser_server_and_site(self) -> None:
        got = driver.setup("read", self.dir)
        u = driver.OPEN["read"]
        url = re.search(r"http://\S+/", got["prompt"]).group(0)
        self.assertEqual(driver.end("read", self.dir), {})
        self.assertNotIn("read", driver.OPEN)
        self.assertIsNotNone(u.browser.child.p.poll())
        self.assertIsNotNone(u.browser.proxy.p.poll())
        self.assertFalse(os.path.exists(got["mcp"][0]["args"][0]))
        self.assertFalse(os.path.exists(u.folder.path))
        with self.assertRaises(OSError):
            urllib.request.urlopen(url, timeout=2)



def _chromium() -> str:
    """Why the pinned browser cannot be started here, or "" when it can."""
    if not shutil.which("node"):
        return "no node on PATH"
    if not install.ready(install.driver_dir(KIT_DEFINITION)):
        return "the browser kit's driver environment is not installed in this profile (nullius standard prove agent-browser-v1 installs it)"
    return ""


# The candidates a page's WebRTC gathers with no ICE server, host ones alone, reported as protocol:type once gathered.
WEBRTC = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Probe</title></head><body><p id="out">gathering</p>
<script>
const seen = [];
let sent = false;
function report() {
  if (sent) return;
  sent = true;
  fetch("%s?candidates=" + encodeURIComponent(seen.join(",") || "none"))
    .then(() => { document.getElementById("out").textContent = "reported"; });
}
const pc = new RTCPeerConnection({iceServers: []});
pc.createDataChannel("probe");
pc.onicecandidate = e => { if (e.candidate) seen.push(e.candidate.protocol + ":" + e.candidate.type); else report(); };
pc.createOffer().then(o => pc.setLocalDescription(o));
setTimeout(report, 5000);
</script>
</body></html>
""" % driver.site.CODE_PATH


@unittest.skipIf(_chromium(), _chromium())
class Chromium(unittest.TestCase):
    """The kit's unit with the pinned Playwright MCP and its Chromium, as a run starts it."""

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.dir = os.path.join(self.tmp, "job", "read__1", "workspace")
        os.makedirs(self.dir)
        patcher = mock.patch.object(driver, "INSTALL", install.driver_dir(KIT_DEFINITION))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(driver.close_all)

    def reported(self, u: driver.Unit) -> list[str]:
        """The candidates the probe page reported, waited for."""
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            for r in list(u.site.requests):
                path, query = driver._path(r)
                if path == driver.site.CODE_PATH and "candidates" in query:
                    return query["candidates"][0].split(",")
            time.sleep(0.2)
        self.fail("the probe page never reported its candidates")

    def test_webrtc_gathers_no_udp_candidate(self) -> None:
        with mock.patch.object(driver.site, "PAGE", WEBRTC):
            got = driver.setup("read", self.dir)
            u = driver.OPEN["read"]
            c = driver.Client(got["mcp"][0]["args"][0])
            try:
                c.call("browser_navigate", {"url": u.site.url})
                seen = self.reported(u)
            finally:
                c.close()
        self.assertFalse([s for s in seen if s.startswith("udp:")], seen)

    def test_a_loopback_address_not_given_is_not_reached(self) -> None:
        heard: list[str] = []

        class Other(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                heard.append(self.path)
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None:
                return

        other = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Other)
        threading.Thread(target=other.serve_forever, daemon=True).start()
        self.addCleanup(other.server_close)
        self.addCleanup(other.shutdown)
        got = driver.setup("read", self.dir)
        u = driver.OPEN["read"]
        c = driver.Client(got["mcp"][0]["args"][0])
        try:
            c.ask("tools/call", {"name": "browser_navigate",
                                 "arguments": {"url": f"http://127.0.0.1:{other.server_address[1]}/"}})
        finally:
            c.close()
        self.assertEqual(heard, [])
        self.assertIn(("refused", "127.0.0.1", other.server_address[1]),          # asked of the proxy, which refused it
                      [(x["event"], x.get("host"), x.get("port")) for x in driver.read_lines(u.record)])



def install_step(word: str) -> list[str]:
    """The kit's install command that mentions ``word``."""
    steps = [c for c in definitions.driver_install(KIT_DEFINITION)["install"].get("commands") or []
             if any(word in w for w in c)]
    assert len(steps) == 1, (word, steps)
    return steps[0]


def run_step(cmd: list[str], where: str) -> None:
    """One install command run as the install runs it, ``{install}`` being ``where``."""
    install._run([w.replace("{install}", where) for w in cmd], where, os.path.join(where, "install.log"))


@unittest.skipUnless(shutil.which("npm"), "no npm on PATH")
class InstallChecks(unittest.TestCase):
    """Before any trial, the install refuses a Node older than the installed packages' engines, naming the one found,
    and a browser Playwright cannot start, naming the folder whose install log names the library it lacks."""

    def setUp(self) -> None:
        self.where = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.where, True)

    def test_a_node_older_than_the_engines_is_refused_naming_the_one_found(self) -> None:
        for need, refused in ((">=20", False), (">=99", True)):
            with self.subTest(need=need):
                package = os.path.join(self.where, f"needs-{need[2:]}")
                os.makedirs(package)
                with open(os.path.join(package, "package.json"), "w") as f:
                    json.dump({"name": f"needs-{need[2:]}", "version": "1.0.0", "engines": {"node": need}}, f)
                subprocess.run(["npm", "install", "--offline", "--no-audit", "--no-fund", "--prefix", self.where, package],
                               capture_output=True, check=True)                 # installed as npm installs: a warning
                if not refused:
                    run_step(install_step("engine_strict"), self.where)
                    continue
                with self.assertRaises(install.InstallFailed) as caught:
                    run_step(install_step("engine_strict"), self.where)
                have = subprocess.run(["node", "--version"], capture_output=True, text=True).stdout.strip()
                self.assertIn(have, str(caught.exception))

    @unittest.skipIf(_chromium(), _chromium())
    def test_the_installed_browser_starts_and_one_lacking_a_library_is_refused_its_log_naming_it(self) -> None:
        real = install.driver_dir(KIT_DEFINITION)
        assert real is not None
        step = install_step("screenshot")
        run_step(step, real)
        os.symlink(os.path.join(real, "node_modules"), os.path.join(self.where, "node_modules"))
        shutil.copytree(os.path.join(real, "browsers"), os.path.join(self.where, "browsers"), copy_function=os.symlink)
        binary = subprocess.run(                                           # the Chromium Playwright starts, as the units' browser
            ["node", "-e", "process.stdout.write(require(process.argv[1]).chromium.executablePath())",
             os.path.join(self.where, "node_modules", "playwright-core")],
            env=dict(os.environ, PLAYWRIGHT_BROWSERS_PATH=os.path.join(self.where, "browsers")),
            capture_output=True, text=True, check=True).stdout
        self.assertTrue(os.path.islink(binary), binary)
        with open(binary, "rb") as f:
            data = f.read()
        self.assertEqual(data.count(b"libnss3.so\0"), 1)
        os.unlink(binary)
        with open(binary, "wb") as f:                                      # the same browser, its libnss3 not found
            f.write(data.replace(b"libnss3.so\0", b"libnssZ.so\0"))
        os.chmod(binary, 0o755)
        with self.assertRaises(install.InstallFailed) as caught:
            run_step(step, self.where)
        self.assertIn(self.where, str(caught.exception))                    # the folder whose log says more
        with open(os.path.join(self.where, "install.log"), errors="replace") as f:
            self.assertIn("error while loading shared libraries: libnssZ.so", f.read())


if __name__ == "__main__":
    unittest.main()
