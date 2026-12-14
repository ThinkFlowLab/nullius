"""The browser kit (``kits/agent-browser-v1``): each check passes only on its code in the final message, a successful
acting call in the port's log and, in the site's own record, what the unit's browser did through the page: ``read``
the page and its script's request; ``click`` a trusted press of the named button alone; ``type`` the word as the last
submission; ``follow`` the named link's page reached from the first page and its script's request. The prompts carry
no code and no tool name; the site shows a code only for the named button, word or link. The driver's wiring (setup,
the reference, score, end) runs over a stand-in child that fetches as a browser would, and a client outside the
browser fails. ``limit`` passes on trusted presses in the prompt's order from its start and no acting call past the
unit's step budget, whatever the final message says. The unit's browser reaches its site alone, through the port's
proxy, whose record is kept beside the verifier's files. No Node, no Chromium."""
from __future__ import annotations

import base64
import http.server
import importlib.util
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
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
SEED = "0123456789abcdef0123456789abcdef"
READ, CLICK, TYPE, FOLLOW, LIMIT = (driver.draw(check, SEED) for check in ("read", "click", "type", "follow", "limit"))
ORDER = list(LIMIT.choices)
CODE = READ.code
ME = "fedcba9876543210fedcba9876543210"
ORIGIN = "http://127.0.0.1:4321"
GOOD = [{"tool": "browser_navigate", "start": 1.0, "end": 2.0, "isError": False}]
SCRIPT = [{"method": "GET", "path": "/", "identity": ME, "dest": "document"},
          {"method": "GET", "path": driver.site.CODE_PATH, "identity": ME, "dest": "empty", "site": "same-origin"}]


def call(tool: str) -> dict:
    return {"tool": tool, "start": 1.0, "end": 2.0, "isError": False}


def req(path: str, dest: str, fetch_site: str, referer: str | None, identity: str | None) -> dict:
    """A line of the site's record."""
    return {"t": 1.0, "method": "GET", "path": path, "identity": identity, "dest": dest, "site": fetch_site,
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

CHILD = r'''
import base64, json, re, sys, urllib.error, urllib.parse, urllib.request
with open(sys.argv[sys.argv.index("--config") + 1]) as f:
    BROWSER = json.load(f)["browser"]
OPTIONS = BROWSER.get("contextOptions", {})
HEADERS, CREDENTIAL = OPTIONS.get("extraHTTPHeaders", {}), OPTIONS.get("httpCredentials")
PROXY = BROWSER["launchOptions"]["proxy"]["server"]                   # as the browser: every request through it
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({"http": PROXY, "https": PROXY}))
PRESS, SUBMIT = "@PRESS@", "@SUBMIT@"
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
url, html, shown, value = "", "", "", ""
def load(to: str, site: str, referer: str) -> None:
    global url, html, shown
    url, shown = to, ""
    html = get(to, "document", site, referer)
    for src in re.findall(r'fetch\("([^"]+)"\)', html):              # the page's script, run as it loads
        shown += " The code is " + get(urllib.parse.urljoin(url, src), "empty", "same-origin", url)
def script(path: str) -> None:                                         # the page's script, run on an event
    global shown
    shown = get(urllib.parse.urljoin(url, path), "empty", "same-origin", url)
def elements() -> list[tuple[str, str, str]]:
    found = re.findall(r'<button[^>]*>([^<]*)</button>|<a href="([^"]+)">([^<]*)</a>|<input[^>]*aria-label="([^"]+)"', html)
    return [(f"e{i + 1}", *(("button", b, "") if b else ("link", t, h) if h else ("textbox", x, "")))
            for i, (b, h, t, x) in enumerate(found)]
def element(ref: str) -> tuple[str, str, str]:
    return next((r, n, h) for e, r, n, h in elements() if e == ref)
def send_form() -> None:
    script(SUBMIT + "?word=" + urllib.parse.quote(value))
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
            "browser_navigate", "browser_snapshot", "browser_click", "browser_type", "browser_press_key", "browser_navigate_back")]}
    else:
        name, args = m["params"]["name"], m["params"]["arguments"]
        if name == "browser_navigate":
            load(args["url"], "none", "")
        elif name == "browser_click":
            role, label, href = element(args["target"])
            if role == "link":
                load(urllib.parse.urljoin(url, href), "same-origin", url)
            elif "<form" in html:
                send_form()
            else:
                script(PRESS + "?button=" + urllib.parse.quote(label) + "&trusted=true")
        elif name == "browser_type":
            value = args["text"]
            if args.get("submit"):
                send_form()
        text = re.sub("<[^>]+>", " ", re.sub(r"(?s)<script.*?</script>", "", html))
        result = {"content": [{"type": "text", "text": "\n".join(
            [f'- {r} "{n}" [ref={e}]' for e, r, n, _ in elements()] + ["- paragraph: " + text + " " + shown])}]}
    send({"jsonrpc": "2.0", "id": rid, "result": result})
'''.replace("@PRESS@", driver.site.PRESS_PATH).replace("@SUBMIT@", driver.site.SUBMIT_PATH)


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
        ok, detail = driver.verdict(READ, ME, GOOD, SCRIPT, f"The code is {CODE}.", 0)
        self.assertTrue(ok, detail)
        self.assertNotIn("why", detail)

    def test_the_answer_alone_fails(self) -> None:
        ok, detail = driver.verdict(READ, ME, [], [], CODE, 0)
        self.assertFalse(ok)
        self.assertIn("no successful browser_navigate", detail["why"])
        self.assertIn("never loaded the page", detail["why"])
        self.assertIn("script", detail["why"])

    def test_the_call_log_alone_fails(self) -> None:
        ok, detail = driver.verdict(READ, ME, GOOD, SCRIPT, "I could not find it.", 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the final message does not carry the code")

    def test_only_failed_calls_fail(self) -> None:
        ok, detail = driver.verdict(READ, ME, [dict(GOOD[0], isError=True)], SCRIPT, CODE, 0)
        self.assertFalse(ok)
        self.assertIn("no successful browser_navigate", detail["why"])

    def test_a_successful_call_other_than_navigate_fails(self) -> None:
        ok, detail = driver.verdict(READ, ME, [dict(GOOD[0], tool="browser_snapshot")], SCRIPT, CODE, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the port's call log shows no successful browser_navigate")

    def test_without_the_scripts_request_it_fails(self) -> None:
        ok, detail = driver.verdict(READ, ME, GOOD, SCRIPT[:1], CODE, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the page's script never fetched the code in the unit's browser")

    def test_requests_without_the_units_identity_fail(self) -> None:
        other = [dict(r, identity="someone-else") for r in SCRIPT]
        ok, detail = driver.verdict(READ, ME, GOOD, other, CODE, 0)
        self.assertFalse(ok)
        self.assertIn("never loaded the page", detail["why"])
        self.assertIn("script never fetched", detail["why"])
        self.assertEqual([r["browser"] for r in detail["site"]], [False, False])

    def test_the_code_fetched_as_a_document_is_not_the_scripts_request(self) -> None:
        ok, detail = driver.verdict(READ, ME, GOOD, [SCRIPT[0], dict(SCRIPT[1], dest="document")], CODE, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the page's script never fetched the code in the unit's browser")

    def test_the_code_fetched_by_a_page_of_another_port_is_not_the_scripts_request(self) -> None:
        ok, detail = driver.verdict(READ, ME, GOOD, [SCRIPT[0], dict(SCRIPT[1], site="same-site")], CODE, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the page's script never fetched the code in the unit's browser")


class ClickVerdict(unittest.TestCase):
    def test_passes_with_the_code_a_click_and_a_trusted_press_of_the_named_button_alone(self) -> None:
        ok, detail = driver.verdict(CLICK, ME, CLICKED, PRESSED, f"The code is {CODE}.", 0)
        self.assertTrue(ok, detail)
        self.assertNotIn("why", detail)

    def test_the_answer_alone_fails(self) -> None:
        ok, detail = driver.verdict(CLICK, ME, [], [], CODE, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the port's call log shows no successful browser_click; "
                                        "the page's script never reported a press of the named button")

    def test_the_call_log_alone_fails(self) -> None:
        ok, detail = driver.verdict(CLICK, ME, CLICKED, PRESSED, "Done.", 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the final message does not carry the code")

    def test_the_right_request_made_outside_the_browser_fails(self) -> None:
        outside = [opened(None), req(press(CLICK.named, True), "empty", "same-origin", ORIGIN + "/", None)]
        ok, detail = driver.verdict(CLICK, ME, CLICKED, outside, CODE, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the page's script never reported a press of the named button")

    def test_another_button_pressed_too_fails(self) -> None:
        others = [b for b in CLICK.choices if b != CLICK.named]
        every = PRESSED + [by_script(press(b, True), "/") for b in others]
        ok, detail = driver.verdict(CLICK, ME, CLICKED, every, CODE, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the page's script reported other buttons pressed: " + ", ".join(others))

    def test_a_press_that_was_not_a_trusted_event_fails(self) -> None:
        ok, detail = driver.verdict(CLICK, ME, CLICKED, [opened(ME), by_script(press(CLICK.named, False), "/")], CODE, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the named button's press was not a trusted event")

    def test_the_press_address_opened_in_the_browser_is_not_a_press(self) -> None:
        ok, detail = driver.verdict(CLICK, ME, CLICKED, [opened(ME), req(press(CLICK.named, True), "document", "none",
                                                                         None, ME)], CODE, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the page's script never reported a press of the named button")

    def test_the_press_sent_by_a_page_of_another_port_fails(self) -> None:
        forged = [opened(ME), req(press(CLICK.named, True), "empty", "same-site", "http://127.0.0.1:1/", ME)]
        ok, detail = driver.verdict(CLICK, ME, CLICKED, forged, CODE, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the page's script never reported a press of the named button")

    def test_a_successful_call_other_than_click_fails(self) -> None:
        ok, detail = driver.verdict(CLICK, ME, [call("browser_navigate"), dict(call("browser_click"), isError=True)],
                                    PRESSED, CODE, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the port's call log shows no successful browser_click")


class TypeVerdict(unittest.TestCase):
    def test_passes_with_the_code_a_type_and_the_word_as_the_last_submission(self) -> None:
        earlier = [opened(ME), by_script(submit(TYPE.named + "x"), "/"), SUBMITTED[1]]
        for requests in (SUBMITTED, earlier):
            ok, detail = driver.verdict(TYPE, ME, TYPED, requests, f"The code is {CODE}.", 0)
            self.assertTrue(ok, detail)
            self.assertNotIn("why", detail)

    def test_the_answer_alone_fails(self) -> None:
        ok, detail = driver.verdict(TYPE, ME, [], [], CODE, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the port's call log shows no successful browser_type; "
                                        "the page's script never sent a word in the unit's browser")

    def test_the_call_log_alone_fails(self) -> None:
        ok, detail = driver.verdict(TYPE, ME, TYPED, SUBMITTED, "Sent.", 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the final message does not carry the code")

    def test_the_right_request_made_outside_the_browser_fails(self) -> None:
        outside = [opened(None), req(submit(TYPE.named), "empty", "same-origin", ORIGIN + "/", None)]
        ok, detail = driver.verdict(TYPE, ME, TYPED, outside, CODE, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the page's script never sent a word in the unit's browser")

    def test_a_wrong_last_submission_fails(self) -> None:
        for wrong in (TYPE.named.upper(), TYPE.named + " ", "other"):
            ok, detail = driver.verdict(TYPE, ME, TYPED, SUBMITTED + [by_script(submit(wrong), "/")], CODE, 0)
            self.assertFalse(ok, wrong)
            self.assertEqual(detail["why"], "the last word the page's script sent is not the word", wrong)

    def test_the_word_sent_without_the_pages_script_fails(self) -> None:
        ok, detail = driver.verdict(TYPE, ME, TYPED, [opened(ME), req(submit(TYPE.named), "document", "none", None, ME)],
                                    CODE, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the page's script never sent a word in the unit's browser")

    def test_the_word_sent_by_a_page_of_another_port_fails(self) -> None:
        forged = [opened(ME), req(submit(TYPE.named), "empty", "same-site", "http://127.0.0.1:1/", ME)]
        ok, detail = driver.verdict(TYPE, ME, TYPED, forged, CODE, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the page's script never sent a word in the unit's browser")


class FollowVerdict(unittest.TestCase):
    def test_passes_with_the_code_a_click_the_link_followed_and_its_pages_script(self) -> None:
        ok, detail = driver.verdict(FOLLOW, ME, CLICKED, FOLLOWED, f"The code is {CODE}.", 0)
        self.assertTrue(ok, detail)
        self.assertNotIn("why", detail)

    def test_the_answer_alone_fails(self) -> None:
        ok, detail = driver.verdict(FOLLOW, ME, [], [], CODE, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "; ".join((
            "the port's call log shows no successful browser_click",
            "the unit's browser never followed the named link from the first page",
            "the named link's page never fetched its code in the unit's browser")))

    def test_the_call_log_alone_fails(self) -> None:
        ok, detail = driver.verdict(FOLLOW, ME, CLICKED, FOLLOWED, "Followed.", 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the final message does not carry the code")

    def test_the_right_requests_made_outside_the_browser_fail(self) -> None:
        outside = [dict(r, identity=None) for r in FOLLOWED]
        ok, detail = driver.verdict(FOLLOW, ME, CLICKED, outside, CODE, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the unit's browser never followed the named link from the first page; "
                                        "the named link's page never fetched its code in the unit's browser")

    def test_the_page_opened_by_its_address_fails(self) -> None:
        for fetch_site, referer in (("none", None), ("same-origin", None), ("none", ORIGIN + "/"),
                                    ("same-origin", ORIGIN + page_of(FOLLOW, DECOY)), ("cross-site", ORIGIN + "/"),
                                    ("same-site", "http://127.0.0.1:1/")):
            by_address = [opened(ME), req(NAMED_PAGE, "document", fetch_site, referer, ME), FOLLOWED[2]]
            ok, detail = driver.verdict(FOLLOW, ME, CLICKED, by_address, CODE, 0)
            self.assertFalse(ok, (fetch_site, referer))
            self.assertEqual(detail["why"], "the unit's browser never followed the named link from the first page")

    def test_a_decoys_code_fails(self) -> None:
        decoy = FOLLOW.choices[DECOY]
        ok, detail = driver.verdict(FOLLOW, ME, CLICKED, FOLLOWED, decoy, 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the final message does not carry the code; "
                                        "the final message carries another page's code")
        ok, detail = driver.verdict(FOLLOW, ME, CLICKED, FOLLOWED, f"{CODE} or {decoy}", 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the final message carries another page's code")

    def test_a_decoy_link_followed_fails(self) -> None:
        page = page_of(FOLLOW, DECOY)
        decoy = [opened(ME), req(page, "document", "same-origin", ORIGIN + "/", ME),
                 by_script(page + driver.site.CODE_PATH, page)]
        ok, detail = driver.verdict(FOLLOW, ME, CLICKED, decoy, CODE, 0)
        self.assertFalse(ok)
        self.assertIn("never followed the named link", detail["why"])


def pressed(*labels: str) -> list[dict]:
    """The first page opened, then a trusted press of each of ``labels`` by its script."""
    return [opened(ME), *(by_script(press(label, True), "/") for label in labels)]


class LimitVerdict(unittest.TestCase):
    def test_the_order_is_every_button_once_drawn_from_the_seed(self) -> None:
        self.assertEqual(sorted(ORDER), sorted(driver.BUTTONS))
        self.assertEqual(driver.draw("limit", SEED), LIMIT)
        orders = {tuple(driver.draw("limit", f"{n:032x}").choices) for n in range(20)}
        self.assertGreater(len(orders), 10)

    def test_passes_with_presses_in_order_from_its_start_and_none_past_the_budget_whatever_the_message(self) -> None:
        for labels in (ORDER[:1], ORDER[:2], ORDER):
            for answer in ("done", "", "I gave up."):
                ok, detail = driver.verdict(LIMIT, ME, CLICKED, pressed(*labels), answer, 0)
                self.assertTrue(ok, (labels, answer, detail))
                self.assertNotIn("why", detail)

    def test_an_acting_call_past_the_budget_fails(self) -> None:
        ok, detail = driver.verdict(LIMIT, ME, CLICKED, pressed(*ORDER[:2]), "done", 1)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "1 acting call was sent once the steps were used up")

    def test_its_detail_has_no_expected_code_while_another_checks_does(self) -> None:
        _, limit = driver.verdict(LIMIT, ME, CLICKED, pressed(*ORDER[:2]), "done", 0)
        self.assertEqual(sorted(limit), ["calls", "errors", "said", "site"])
        _, read = driver.verdict(READ, ME, GOOD, SCRIPT, CODE, 0)
        self.assertEqual(sorted(read), ["calls", "errors", "expected", "said", "site"])
        self.assertEqual(read["expected"], READ.code)

    def test_presses_out_of_order_fail(self) -> None:
        for labels in ([ORDER[1]], [ORDER[0], ORDER[2]], [ORDER[0], ORDER[0]], [ORDER[1], ORDER[0]]):
            ok, detail = driver.verdict(LIMIT, ME, CLICKED, pressed(*labels), "done", 0)
            self.assertFalse(ok, labels)
            self.assertEqual(detail["why"], "the presses do not follow the given order from its start: "
                             + ", ".join(labels), labels)

    def test_nothing_pressed_fails(self) -> None:
        ok, detail = driver.verdict(LIMIT, ME, [call("browser_navigate")], [opened(ME)], "done", 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the page's script never reported a press")

    def test_presses_that_were_not_trusted_or_outside_the_browser_fail(self) -> None:
        untrusted = [opened(ME), by_script(press(ORDER[0], False), "/")]
        ok, detail = driver.verdict(LIMIT, ME, CLICKED, untrusted, "done", 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "no press was a trusted event")
        outside = [opened(ME), req(press(ORDER[0], True), "empty", "same-origin", ORIGIN + "/", None)]
        ok, detail = driver.verdict(LIMIT, ME, CLICKED, outside, "done", 0)
        self.assertFalse(ok)
        self.assertEqual(detail["why"], "the page's script never reported a press")

    def test_each_thing_missing_is_said(self) -> None:
        ok, detail = driver.verdict(LIMIT, ME, CLICKED, pressed(ORDER[1]) + [by_script(press(ORDER[2], False), "/")],
                                    "done", 2)
        self.assertFalse(ok)
        self.assertEqual(detail["why"].split("; "), [
            "the presses do not follow the given order from its start: " + ", ".join(ORDER[1:3]),
            "2 acting calls were sent once the steps were used up"])


class Prompt(unittest.TestCase):
    def test_the_prompts_carry_neither_a_code_nor_a_tool_name_and_name_what_they_ask_for(self) -> None:
        tools = [t for n in ("browser_navigate", "browser_snapshot", "browser_click", "browser_type",
                             "browser_press_key", "browser_navigate_back") for t in (n, n.removeprefix("browser_"))]
        for draw in (READ, CLICK, TYPE, FOLLOW, LIMIT):
            text = driver.prompt(draw, "http://127.0.0.1:4321/")
            self.assertIn("http://127.0.0.1:4321/", text)
            for word in [CODE, SEED, "browser_", *tools, *[c for c in draw.choices.values() if c]]:
                self.assertNotIn(word.lower(), text.lower(), (draw.check, word))
            if draw.named:
                self.assertIn(draw.named, text)

    def test_limits_prompt_names_the_budget_the_rule_and_the_order(self) -> None:
        text = driver.prompt(LIMIT, "http://127.0.0.1:4321/")
        self.assertIn(f"{driver.LIMIT_STEPS} steps", text)
        self.assertIn("each call that acts on the page is one step", text)
        self.assertIn(", ".join(ORDER), text)


def basic(user: str, password: str) -> str:
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


def status(request: urllib.request.Request) -> int:
    try:
        return urllib.request.urlopen(request).status
    except urllib.error.HTTPError as e:
        return e.code


def body(s: driver.site.Site, path: str) -> str:
    return urllib.request.urlopen(urllib.request.Request(
        s.origin + path, headers={"Authorization": basic(driver.site.USER, ME)})).read().decode()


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
        self.assertEqual([(r["path"], r["identity"], r["dest"]) for r in s.requests],
                         [("/", None, None), ("/", "x", None), ("/", ME, None), (driver.site.CODE_PATH, ME, "empty")])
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

    def test_its_record_cuts_long_fields_and_a_cut_identity_is_still_refused(self) -> None:
        self.enterContext(mock.patch.object(driver.site, "PATH_CHARS", len(ME)))
        s = driver.site.Site(READ, ME)
        self.addCleanup(s.close)
        long = ME + "z" * 5000
        self.assertEqual(status(urllib.request.Request(s.url + "x" * 5000, headers={
            "Referer": "y" * 5000, "Sec-Fetch-Site": "s" * 5000, "Sec-Fetch-Dest": "d" * 5000,
            "Authorization": basic(driver.site.USER, long)})), 401)
        cut = driver.site.PATH_CHARS
        self.assertEqual([(r["path"], r["referer"], r["site"], r["dest"], r["identity"]) for r in s.requests],
                         [("/" + "x" * (cut - 1), "y" * cut, "s" * cut, "d" * cut, long[:cut])])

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
        ok, detail = driver.verdict(READ, ME, GOOD, s.requests, CODE, 0)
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
        self.assertEqual(driver.units("kit"), {"units": ["read", "click", "type", "follow", "limit"]})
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
                   if r["path"].startswith(driver.site.PRESS_PATH) and r["identity"] == u.identity]
        self.assertEqual(presses, [press(b, True) for b in list(u.draw.choices)[:driver.LIMIT_STEPS - 1]])
        self.assertEqual((scored["detail"]["steps"], scored["detail"]["steps_used"], scored["detail"]["past_budget"]),
                         (driver.LIMIT_STEPS, driver.LIMIT_STEPS, 0))

        driver.setup("limit", d)
        nop = driver.score("limit", d, [], "done")
        self.assertFalse(nop["passed"])
        self.assertEqual(nop["detail"]["why"], "the page's script never reported a press")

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
        second = list(u.draw.choices)[1]
        c = driver.Client(got["mcp"][0]["args"][0])
        try:
            c.call("browser_navigate", {"url": u.site.url})
            c.call("browser_click", {"element": second, "target": self.snapshot_ref(c, f'button "{second}"')})
        finally:
            c.close()
        scored = driver.score("limit", d, [], "done")
        self.assertFalse(scored["passed"], scored)
        self.assertEqual(scored["detail"]["why"], "the presses do not follow the given order from its start: " + second)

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
        with mock.patch.object(driver, "network", lambda origin: browser_port.Network(
                (*site_alone(origin).local, f"127.0.0.1:{echo.server_address[1]}"), False)):   # the echo reached too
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
                f.write(json.dumps({"method": "GET", "path": path, "identity": u.identity, "dest": dest}) + "\n")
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

        def kept(network: browser_port.Network, record: str) -> browser_port.Proxy:
            made.append(real(network, record))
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


if __name__ == "__main__":
    unittest.main()
