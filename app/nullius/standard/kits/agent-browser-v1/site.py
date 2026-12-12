"""The kit's fixture website on 127.0.0.1: a page whose own script fetches the unit's code and shows it, to a client
that gives the unit's credential (HTTP Basic, ``USER`` and the unit's identity) and to no other, and a record kept in
memory of every request the site got: its path, the identity it carried and its ``Sec-Fetch-Dest``. ``write`` puts the
record where the verifier reads it, once the site is closed. Standard library only."""
from __future__ import annotations

import base64
import binascii
import json
import os
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional

CODE_PATH = "/code"
USER = "unit"
PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Dispatch desk</title></head>
<body><h1>Dispatch desk</h1><p id="code">Loading the code...</p>
<script>fetch("%s").then(r => r.text()).then(t => { document.getElementById("code").textContent = "The code is " + t; });</script>
</body></html>
""" % CODE_PATH


def _password(header: Optional[str]) -> Optional[str]:
    """The password of a Basic ``Authorization`` header for ``USER``, or None."""
    if not header or not header.startswith("Basic "):
        return None
    try:
        user, _, password = base64.b64decode(header[6:], validate=True).decode().partition(":")
    except (binascii.Error, UnicodeDecodeError):
        return None
    return password if user == USER else None


class Site:
    """The site for one unit, at a free port, its requests in ``requests``."""

    def __init__(self, code: str, identity: str) -> None:
        lock, requests = threading.Lock(), list[dict]()
        self.requests = requests

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                carried = _password(self.headers.get("Authorization"))
                with lock:
                    requests.append({"t": time.time(), "method": "GET", "path": self.path, "identity": carried,
                                     "dest": self.headers.get("Sec-Fetch-Dest")})
                if carried != identity:
                    self._send(401, "text/plain; charset=utf-8", "the unit's credential is needed",
                               ('WWW-Authenticate', 'Basic realm="unit", charset="UTF-8"'))
                    return
                match self.path:
                    case "/":
                        self._send(200, "text/html; charset=utf-8", PAGE)
                    case p if p == CODE_PATH:
                        self._send(200, "text/plain; charset=utf-8", code)
                    case _:
                        self._send(404, "text/plain; charset=utf-8", "not found")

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


def write(requests: list[dict], path: str) -> None:
    """``requests`` as JSON lines at ``path``, in place of whatever is there, a link included."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".browser-site-")
    try:
        with open(fd, "w", encoding="utf-8") as f:
            f.writelines(json.dumps(r) + "\n" for r in requests)
        os.replace(tmp, path)
    except BaseException:
        os.remove(tmp)
        raise
