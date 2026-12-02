"""Creating a workspace opens it with no runs."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ui_tests.test_routes import web
from nullius import workspace


class EmptyWorkspace(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.home = self.root / "workspaces"
        for target in (patch.object(web.shared, "WS_HOME", str(self.home)),
                       patch.dict(web.shared.STATE, {"workspace": None, "roots": [], "label": "", "job_roots": []})):
            target.start()
            self.addCleanup(target.stop)
        self.client = web.app.test_client()
        with self.client.session_transaction() as session:
            session["csrf"] = "empty-test"

    def post(self, route, **data):
        response = self.client.post(route, data={"csrf": "empty-test", **data})
        self.addCleanup(response.close)
        return response

    def test_a_name_alone_creates_and_opens_an_empty_workspace(self):
        response = self.post("/workspaces/create", name="Scratch")
        self.assertEqual(response.status_code, 302)
        ws = web.shared.STATE["workspace"]
        self.assertEqual((ws.name, ws.label, ws.roots), ("scratch", "Scratch", []))
        self.assertEqual(json.loads((self.home / "scratch/workspace.json").read_text())["roots"], [])
        html = self.client.get("/runs").get_data(as_text=True)
        self.assertIn("Open run builder", html)
        self.assertNotIn("Nothing job-shaped", html)

    def test_previously_converted_jobs_stay_readable_when_reopened(self):
        ws = workspace.create(str(self.home), [str(self.root / "source")], "Saved")
        converted = str(Path(ws.imports_dir) / "job")
        ws.job_roots = [converted]
        workspace.save(ws)
        web.shared.open_workspace(workspace.load(str(self.home), ws.name))
        self.assertIn(converted, web.shared.STATE["job_roots"])

    def test_a_blank_name_gives_two_random_words(self):
        self.post("/workspaces/create")
        ws = web.shared.STATE["workspace"]
        adjective, noun = ws.name.split("-")
        self.assertIn(adjective, workspace.ADJECTIVES)
        self.assertIn(noun, workspace.NOUNS)



    def test_the_form_needs_its_token(self):
        response = self.client.post("/workspaces/create", data={"name": "Scratch"})
        self.addCleanup(response.close)
        self.assertEqual(response.status_code, 403)
        self.assertFalse(self.home.exists())
