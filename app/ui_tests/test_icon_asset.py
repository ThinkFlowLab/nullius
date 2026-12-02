"""Local icon references resolve to a cacheable sprite and follow source edits."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from .test_routes import web


class IconAsset(unittest.TestCase):
    def setUp(self):
        self.client = web.app.test_client()
        self.addCleanup(web.icons._read.cache_clear)

    def test_asset_is_public_conditional_and_all_local_references_resolve(self):
        with web.app.test_request_context():
            sprite = web.icons.icon_sprite()
            refs = web.icons.app.jinja_env.get_template("_icon_refs.html").render()
        url = "/static/icons/" + sprite["version"] + ".svg"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "image/svg+xml")
        self.assertIn("public", response.headers["Cache-Control"])
        self.assertIn("immutable", response.headers["Cache-Control"])
        self.assertNotIn("Set-Cookie", response.headers)
        root = ET.fromstring(response.data)
        ns = "{http://www.w3.org/2000/svg}"
        targets = {s.attrib["id"] for s in root.findall(f"./{ns}defs/{ns}symbol")}
        local = ET.fromstring(refs).findall("./defs/symbol")
        self.assertEqual({s.attrib["id"] for s in local}, targets)
        for symbol in local:
            self.assertEqual(symbol.find("use").attrib["href"], url + "#" + symbol.attrib["id"])
        for ref in root.iter(ns + "use"):
            self.assertIn(ref.attrib["href"].removeprefix("#"), targets)
        cached = self.client.get(url, headers={"If-None-Match": response.headers["ETag"]})
        self.assertEqual((cached.status_code, cached.data), (304, b""))
        head = self.client.head(url)
        self.assertEqual((head.status_code, head.data), (200, b""))
        self.assertEqual(head.headers["ETag"], response.headers["ETag"])
        self.assertEqual(self.client.get("/static/icons/not-the-content.svg").status_code, 404)

    def test_same_size_rewrite_with_restored_mtime_gets_a_new_url_and_body(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "icons.svg"
            source.write_bytes(web.icons.SOURCE.read_bytes())
            with patch.object(web.icons, "SOURCE", source), web.app.test_request_context():
                first = web.icons.icon_sprite()
                st = source.stat()
                source.write_text(source.read_text().replace("M1.5", "M2.5", 1))
                os.utime(source, ns=(st.st_atime_ns, st.st_mtime_ns))
                second = web.icons.icon_sprite()
                self.assertEqual(source.stat().st_size, st.st_size)
                self.assertNotEqual(first["version"], second["version"])
                self.assertNotEqual(first["body"], second["body"])
                self.assertEqual(self.client.get("/static/icons/" + first["version"] + ".svg").status_code, 404)
                response = self.client.get("/static/icons/" + second["version"] + ".svg")
                self.assertEqual(response.data, second["body"])
