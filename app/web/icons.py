"""Shared UI symbols as a content-versioned asset, with local references on each page."""
from __future__ import annotations

from functools import lru_cache
import hashlib
from pathlib import Path
import xml.etree.ElementTree as ET

from flask import Response, abort, request

from .core import APP_DIR, app

SOURCE = Path(APP_DIR) / "templates" / "_icons.svg"


@lru_cache(maxsize=2)
def _read(path, signature):
    text = app.jinja_env.from_string(path.read_text(encoding="utf-8")).render()
    root = ET.fromstring(text)
    symbols = tuple((s.attrib["id"], s.attrib["viewBox"]) for s in root.findall("./defs/symbol"))
    body = text.replace("<svg ", '<svg xmlns="http://www.w3.org/2000/svg" ', 1).encode()
    return {"body": body, "version": hashlib.sha256(body).hexdigest(), "symbols": symbols}


@app.template_global()
def icon_sprite():
    st = SOURCE.stat()
    return _read(SOURCE, (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns))


@app.get("/static/icons/<version>.svg")
def icon_asset(version):
    sprite = icon_sprite()
    if version != sprite["version"]:
        abort(404)
    response = Response(sprite["body"], mimetype="image/svg+xml")
    response.set_etag(version)
    response.cache_control.public = True
    response.cache_control.max_age = 31536000
    response.cache_control.immutable = True
    return response.make_conditional(request)
