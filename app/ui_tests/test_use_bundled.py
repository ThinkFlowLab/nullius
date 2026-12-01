"""Switching catalogue sources removes only the chosen user override."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from nullius.catalogue import catalog, storage
from nullius.standard.contract import definitions
from .test_routes import web


class UseBundled(unittest.TestCase):
    entries = (("benchmarks", "gsm8k", "benchmark.json"),
               ("agents", "goose", "agent.json"),
               ("modules", "keyword-memory", "capability.json"))

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, NULLIUS_HOME=str(self.root),
                                     NULLIUS_CATALOGUE=str(self.root / "catalogue")))
        self.enterContext(patch.dict(web.shared.STATE, workspace=None, roots=[], job_roots=[], label=""))
        self.enterContext(patch.object(web.shared, "WS_HOME", str(self.root / "workspaces")))
        self.client = web.app.test_client()
        with self.client.session_transaction() as session:
            session["csrf"] = "restore-test"

    def override(self, group, key, filename):
        bundled = catalog.ROOT if group == "benchmarks" else definitions.CATALOGUE
        folder = Path(storage.writable_dir(group, key, bundled))
        file = folder / filename
        data = json.loads(file.read_text())
        data["title" if group == "benchmarks" else "label"] = "Customized entry"
        file.write_text(json.dumps(data))
        return folder

    def test_all_entry_pages_restore_their_bundle_and_clear_the_action(self):
        for group, key, filename in self.entries:
            with self.subTest(group=group):
                page = f"/{group}/{key}"
                self.assertNotIn(b"Use bundled entry", self.client.get(page).data)
                folder = self.override(group, key, filename)
                response = self.client.get(page)
                self.assertEqual(response.status_code, 200)
                self.assertIn(b"Customized entry", response.data)
                self.assertIn(b"Keep my copy", response.data)
                endpoint = f"/catalogue/{group}/{key}/use-bundled"
                self.assertIn(f'action="{endpoint}"'.encode(), response.data)
                self.assertTrue(folder.exists(), "viewing the action must not remove anything")
                self.assertEqual(self.client.get(endpoint).status_code, 405)
                response = self.client.post(endpoint + "?v=custom-version", data={"csrf": "restore-test"})
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response.location, page)
                self.assertFalse(folder.exists())
                response = self.client.get(response.location)
                self.assertEqual(response.status_code, 200)
                self.assertNotIn(b"Customized entry", response.data)
                self.assertNotIn(b"Use bundled entry", response.data)

    def test_a_proof_of_a_bundled_entry_shows_on_its_page_and_survives_a_copy_and_its_removal(self):
        record = lambda cur: cur["proven"]["agent.task/v1"].update(passed="41/41")
        definitions.save(definitions.get("agent", "goose"), record)
        self.assertFalse((self.root / "catalogue").exists())
        page = self.client.get("/agents/goose").data
        self.assertIn(b"41/41", page)
        self.assertNotIn(b"Use bundled entry", page)
        folder = self.override("agents", "goose", "agent.json")
        definitions.save(definitions.get("agent", "goose"), record)             # proven on the copy, as before
        self.client.post("/catalogue/agents/goose/use-bundled", data={"csrf": "restore-test"})
        self.assertFalse(folder.exists())
        self.assertIn(b"41/41", self.client.get("/agents/goose").data)
        # proofs the bundled entry cannot take: the copy stays, and the page says which
        folder = self.override("agents", "goose", "agent.json")
        document = json.loads((folder / "proofs.json").read_text())
        (folder / "proofs.json").write_text(json.dumps(dict(document, key="other")))
        response = self.client.post("/catalogue/agents/goose/use-bundled", data={"csrf": "restore-test"}, follow_redirects=True)
        self.assertTrue(folder.exists())
        self.assertIn(b"Agent goose: the copy is kept.", response.data)

    def test_a_reset_form_open_since_before_the_rename_still_resets(self):
        folder = self.override("modules", "keyword-memory", "capability.json")
        response = self.client.post("/catalogue/capabilities/keyword-memory/use-bundled", data={"csrf": "restore-test"})
        self.assertEqual((response.status_code, response.location), (302, "/modules/keyword-memory"))
        self.assertFalse(folder.exists())

    def test_restore_requires_local_same_origin_csrf_and_a_bundled_counterpart(self):
        folder = self.override(*self.entries[0])
        endpoint = "/catalogue/benchmarks/gsm8k/use-bundled"
        for options in ({"data": {}}, {"data": {"csrf": "wrong"}},
                        {"data": {"csrf": "restore-test"}, "headers": {"Origin": "https://foreign.invalid"}},
                        {"data": {"csrf": "restore-test"}, "environ_overrides": {"REMOTE_ADDR": "203.0.113.9"}}):
            self.assertEqual(self.client.post(endpoint, **options).status_code, 403)
            self.assertTrue(folder.exists())
        custom = folder.with_name("custom")
        custom.mkdir()
        self.assertEqual(self.client.post("/catalogue/benchmarks/custom/use-bundled", data={"csrf": "restore-test"}).status_code, 409)
        self.assertTrue(custom.exists())
        self.assertEqual(self.client.post("/catalogue/other/gsm8k/use-bundled", data={"csrf": "restore-test"}).status_code, 404)
