"""The kit's fixture website on 127.0.0.1: a page whose own script fetches the unit's code and shows it, and a log of
every request the site got, one JSON line each, outside the agent's workspace: its path, the identity it carried
(the ``HEADER`` the unit's browser sends) and its ``Sec-Fetch-Dest``. Standard library only."""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CODE_PATH = "/code"
HEADER = "X-Nullius-Browser"
PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Dispatch desk</title></head>
<body><h1>Dispatch desk</h1><p id="code">Loading the code...</p>
<script>fetch("%s").then(r => r.text()).then(t => { document.getElementById("code").textContent = "The code is " + t; });</script>
</body></html>
""" % CODE_PATH


class Site:
    """The site for one unit, at a free port, its requests appended to ``log``."""

    def __init__(self, code: str, log: str) -> None:
        lock = threading.Lock()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                with lock, open(log, "a", encoding="utf-8") as f:
                    f.write(json.dumps({"t": time.time(), "method": "GET", "path": self.path,
                                        "identity": self.headers.get(HEADER),
                                        "dest": self.headers.get("Sec-Fetch-Dest")}) + "\n")
                match self.path:
                    case "/":
                        self._send(200, "text/html; charset=utf-8", PAGE)
                    case p if p == CODE_PATH:
                        self._send(200, "text/plain; charset=utf-8", code)
                    case _:
                        self._send(404, "text/plain; charset=utf-8", "not found")

            def _send(self, status: int, kind: str, body: str) -> None:
                data = body.encode()
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, format: str, *args: object) -> None:
                return                                   # the site's own log is the JSON lines above

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_address[1]}/"
        threading.Thread(target=self.http.serve_forever, name="browser-kit-site", daemon=True).start()

    def close(self) -> None:
        self.http.shutdown()
        self.http.server_close()


def requests(log: str) -> list[dict]:
    """The requests the site logged; none when it logged nothing."""
    try:
        with open(log, encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]
    except FileNotFoundError:
        return []
