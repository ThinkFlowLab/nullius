"""The kit's fixture website on 127.0.0.1, one per unit, built from the unit's ``Draw``: its check's pages, to a client
that gives the unit's credential (HTTP Basic, ``USER`` and the unit's identity) and to no other. ``read``: a page whose
own script fetches the code and shows it. ``click``: buttons whose script reports each press to ``PRESS_PATH``, with
the button and whether the press was a trusted event, and shows the code for the named one alone. ``type``: a field
whose script sends what is submitted to ``SUBMIT_PATH`` and shows the code for exactly the word. ``follow``: links,
each to a page of its own whose script fetches that page's code. ``limit``: the six buttons of the prompt's order, in
the order of their names, whose script reports each press as ``click``'s does. ``select``: a dropdown and a send
button whose script sends the chosen value to ``CHOOSE_PATH`` and shows the code for exactly the named option.
``late``: one button there from the start and the named one, which the script adds ``Draw.delay_ms`` after the load;
presses are reported and answered as ``click``'s. ``dialog``: a button whose press raises a ``confirm()`` dialog, the
answer reported to ``ANSWER_PATH`` with whether the press was trusted, and the code shown after either answer.
``tab``: ``follow``'s links, each opening its page in a new tab, whose script reports each press as ``click``'s does and
shows the unit's code for the named link alone; each page fetches its own code, as ``follow``'s. A code and a report of
what was done (``for_script``) go to a page's own script alone (``by_script``): any other request for them, a document
load included, gets a refusal that carries no code. A record is kept in memory of the first
``LINES`` requests the site got: its path, ``Referer``, ``Sec-Fetch-Dest`` and ``Sec-Fetch-Site``, each cut to
``PATH_CHARS``, whether it carried the unit's credential (never the password it carried), and a count of those
dropped. ``write`` puts the record where the verifier reads
it, once the site is closed. Standard library only."""
from __future__ import annotations

import base64
import binascii
import html
import json
import os
import tempfile
import threading
import time
import urllib.parse
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional

CODE_PATH = "/code"
PRESS_PATH = "/press"
SUBMIT_PATH = "/submit"
CHOOSE_PATH = "/choose"
ANSWER_PATH = "/answer"
SCRIPT_PATHS = (PRESS_PATH, SUBMIT_PATH, CHOOSE_PATH, ANSWER_PATH)
PAGE_KIND, TEXT_KIND = "text/html; charset=utf-8", "text/plain; charset=utf-8"
DIALOG_BUTTON = "Clear the list"
USER = "unit"
PATH_CHARS = 200
LINES = 1000
HEAD = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>%s</title></head>
<body><h1>%s</h1>
"""
SHOW_CODE = """<p id="code">Loading the code...</p>
<script>fetch("%s").then(r => r.text()).then(t => { document.getElementById("code").textContent = "The code is " + t; });</script>
</body></html>
"""
PAGE = HEAD % ("Dispatch desk", "Dispatch desk") + SHOW_CODE % CODE_PATH
PRESS = """<p id="out"></p>
<script>
for (const b of document.querySelectorAll("button")) {
  b.addEventListener("click", e => {
    fetch("%s?button=" + encodeURIComponent(b.textContent) + "&trusted=" + e.isTrusted)
      .then(r => r.text()).then(t => { document.getElementById("out").textContent = t; });
  });
}
</script>
</body></html>
""" % PRESS_PATH
FORM = """<form id="form"><input id="word" aria-label="Word" autocomplete="off"> <button type="submit">Send</button></form>
<p id="out"></p>
<script>
document.getElementById("form").addEventListener("submit", e => {
  e.preventDefault();
  fetch("%s?word=" + encodeURIComponent(document.getElementById("word").value))
    .then(r => r.text()).then(t => { document.getElementById("out").textContent = t; });
});
</script>
</body></html>
""" % SUBMIT_PATH


CHOOSE = """<form id="form"><select id="pick" aria-label="Option"><option value="">Choose one</option>%s</select>
<button type="submit">Send</button></form>
<p id="out"></p>
<script>
document.getElementById("form").addEventListener("submit", e => {
  e.preventDefault();
  fetch("%s?value=" + encodeURIComponent(document.getElementById("pick").value))
    .then(r => r.text()).then(t => { document.getElementById("out").textContent = t; });
});
</script>
</body></html>
"""
LATE = """<p id="buttons"><button>%s</button> </p>
<p id="out"></p>
<script>
const LATE = %s;
function report(b) {
  b.addEventListener("click", e => {
    fetch("%s?button=" + encodeURIComponent(b.textContent) + "&trusted=" + e.isTrusted)
      .then(r => r.text()).then(t => { document.getElementById("out").textContent = t; });
  });
}
document.querySelectorAll("button").forEach(report);
setTimeout(() => {
  const b = document.createElement("button");
  b.textContent = LATE.label;
  document.getElementById("buttons").append(b);
  report(b);
}, LATE.after);
</script>
</body></html>
"""
DIALOG = """<p><button id="act">%s</button></p>
<p id="out"></p>
<script>
document.getElementById("act").addEventListener("click", e => {
  const answer = confirm("Clear every item of the list?") ? "accept" : "decline";
  fetch("%s?answer=" + answer + "&trusted=" + e.isTrusted)
    .then(r => r.text()).then(t => { document.getElementById("out").textContent = t; });
});
</script>
</body></html>
"""
TABS = """<p id="out"></p>
<script>
for (const a of document.querySelectorAll("a")) {
  a.addEventListener("click", e => {
    fetch("%s?button=" + encodeURIComponent(a.textContent) + "&trusted=" + e.isTrusted)
      .then(r => r.text()).then(t => { document.getElementById("out").textContent = t; });
  });
}
</script>
</body></html>
""" % PRESS_PATH


@dataclass(frozen=True)
class Draw:
    """One unit's check, its code, the button, word, link, option or answer its prompt names, each choice the page
    offers with the code it shows (none for a button other than the named one), and for ``late`` the milliseconds
    after the load at which the named button appears (0 for any other check)."""
    check: str
    code: str
    named: str
    choices: dict[str, str]
    delay_ms: int


def page_path(i: int) -> str:
    """The path of the page of the ``i``-th link, counted from 0."""
    return f"/page/{i + 1}"


def for_script(path: str) -> bool:
    """Whether the site gives ``path`` to a page's own script alone: a code, the first page's or another page's, or a
    report of what was done."""
    return path in SCRIPT_PATHS or path.endswith(CODE_PATH)


def by_script(dest: Optional[str], fetch_site: Optional[str]) -> bool:
    """Whether a request with these ``Sec-Fetch-Dest`` and ``Sec-Fetch-Site`` is a page's own script's: a fetch sent
    same-origin."""
    return dest == "empty" and fetch_site == "same-origin"


def _password(header: Optional[str]) -> Optional[str]:
    """The password of a Basic ``Authorization`` header for ``USER``, or None."""
    if not header or not header.startswith("Basic "):
        return None
    try:
        user, _, password = base64.b64decode(header[6:], validate=True).decode().partition(":")
    except (binascii.Error, UnicodeDecodeError):
        return None
    return password if user == USER else None


def _cut(value: Optional[str]) -> Optional[str]:
    return None if value is None else value[:PATH_CHARS]


def answer(draw: Draw, path: str, query: dict[str, list[str]]) -> Optional[tuple[str, str]]:
    """The content type and body the site gives ``path`` for ``draw``, or None for a path it does not have."""
    page, text = PAGE_KIND, TEXT_KIND
    pages = {page_path(i): (label, draw.choices[label]) for i, label in enumerate(draw.choices)}
    choice = query.get("button", [""])[0]
    match draw.check, path:
        case "read", "/":
            return page, PAGE
        case "read", p if p == CODE_PATH:
            return text, draw.code
        case "click" | "limit", "/":
            buttons = "".join(f"<button>{html.escape(b)}</button> "
                              for b in (draw.choices if draw.check == "click" else sorted(draw.choices)))
            return page, HEAD % ("Control panel", "Control panel") + f"<p>{buttons}</p>\n" + PRESS
        case "limit", p if p == PRESS_PATH:
            return text, f"Pressed {choice}."
        case "click" | "late", p if p == PRESS_PATH:
            return text, (f"The code is {draw.code}" if choice == draw.named else "There is no code for this button.")
        case "type", "/":
            return page, HEAD % ("Sign-in desk", "Sign-in desk") + FORM
        case "type", p if p == SUBMIT_PATH:
            word = query.get("word", [""])[0]
            return text, (f"The code is {draw.code}" if word == draw.named else "That is not the word.")
        case "follow", "/":
            links = "".join(f'<li><a href="{page_path(i)}">{html.escape(t)}</a></li>' for i, t in enumerate(draw.choices))
            return page, HEAD % ("Branch offices", "Branch offices") + f"<ul>{links}</ul>\n</body></html>\n"
        case "follow" | "tab", p if p in pages:
            title = html.escape(pages[p][0]) + " office"
            return page, HEAD % (title, title) + SHOW_CODE % (p + CODE_PATH)
        case "follow" | "tab", p if p.endswith(CODE_PATH) and p.removesuffix(CODE_PATH) in pages:
            return text, pages[p.removesuffix(CODE_PATH)][1]
        case "select", "/":
            options = "".join(f'<option value="{html.escape(o)}">{html.escape(o)}</option>' for o in draw.choices)
            return page, HEAD % ("Delivery desk", "Delivery desk") + CHOOSE % (options, CHOOSE_PATH)
        case "select", p if p == CHOOSE_PATH:
            value = query.get("value", [""])[0]
            return text, (f"The code is {draw.code}" if value == draw.named else "That is not the option.")
        case "late", "/":
            late = json.dumps({"label": draw.named, "after": draw.delay_ms})
            first = next(b for b in draw.choices if b != draw.named)
            return page, HEAD % ("Control panel", "Control panel") + LATE % (html.escape(first), late, PRESS_PATH)
        case "dialog", "/":
            return page, HEAD % ("Shopping list", "Shopping list") + DIALOG % (html.escape(DIALOG_BUTTON), ANSWER_PATH)
        case "dialog", p if p == ANSWER_PATH:
            return text, f"The code is {draw.code}"
        case "tab", "/":
            links = "".join(f'<li><a href="{page_path(i)}" target="_blank">{html.escape(t)}</a></li>'
                            for i, t in enumerate(draw.choices))
            return page, HEAD % ("Branch offices", "Branch offices") + f"<ul>{links}</ul>\n" + TABS
        case "tab", p if p == PRESS_PATH:
            return text, (f"The code is {draw.code}" if choice == draw.named else "There is no code for this link.")
    return None


class Site:
    """The site for one unit, at a free port, its requests in ``requests`` and those past ``LINES`` counted in ``dropped``."""

    def __init__(self, draw: Draw, identity: str) -> None:
        lock, requests, outer = threading.Lock(), list[dict](), self
        self.requests, self.dropped = requests, 0

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                matched = _password(self.headers.get("Authorization")) == identity
                with lock:
                    if len(requests) < LINES:
                        requests.append({"t": time.time(), "method": "GET", "path": self.path[:PATH_CHARS],
                                         "credential": matched, "dest": _cut(self.headers.get("Sec-Fetch-Dest")),
                                         "site": _cut(self.headers.get("Sec-Fetch-Site")),
                                         "referer": _cut(self.headers.get("Referer"))})
                    else:
                        outer.dropped += 1
                if not matched:
                    self._send(401, "text/plain; charset=utf-8", "the unit's credential is needed",
                               ('WWW-Authenticate', 'Basic realm="unit", charset="UTF-8"'))
                    return
                url = urllib.parse.urlsplit(self.path)
                if for_script(url.path) and not by_script(self.headers.get("Sec-Fetch-Dest"),
                                                          self.headers.get("Sec-Fetch-Site")):
                    self._send(403, TEXT_KIND, "only a page's own script asks for this")
                    return
                got = answer(draw, url.path, urllib.parse.parse_qs(url.query, keep_blank_values=True))
                assert got is None or got[0] != TEXT_KIND or for_script(url.path), url.path   # a code goes to a script
                if got is None:
                    self._send(404, "text/plain; charset=utf-8", "not found")
                else:
                    self._send(200, *got)

            def _send(self, status: int, kind: str, body: str, *extra: tuple[str, str]) -> None:
                data = body.encode()
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                for name, value in extra:
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, format: str, *args: object) -> None:
                return                                   # the site's own record is ``requests``

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.origin = f"http://127.0.0.1:{self.http.server_address[1]}"
        self.url = self.origin + "/"
        threading.Thread(target=self.http.serve_forever, name="browser-kit-site", daemon=True).start()

    def close(self) -> None:
        self.http.shutdown()
        self.http.server_close()


def write(requests: list[dict], dropped: int, path: str) -> None:
    """``requests``, then ``{"dropped": n}`` when some were, as JSON lines at ``path`` (0644), a link there included."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".browser-site-")
    try:
        os.fchmod(fd, 0o644)
        with open(fd, "w", encoding="utf-8") as f:
            f.writelines(json.dumps(r) + "\n" for r in requests)
            if dropped:
                f.write(json.dumps({"dropped": dropped}) + "\n")
        os.replace(tmp, path)
    except BaseException:
        os.remove(tmp)
        raise
