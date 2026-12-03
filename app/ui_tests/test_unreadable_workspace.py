"""A workspace whose roots are no list of paths: listed with what to repair, never opened or renamed."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ui_tests.test_routes import web
from nullius import workspace


class UnreadableWorkspace(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.home = self.root / "workspaces"
        for target in (patch.object(web.shared, "WS_HOME", str(self.home)),
                       patch.dict(web.shared.STATE, {"workspace": None, "roots": [], "label": "", "job_roots": []})):
            target.start()
            self.addCleanup(target.stop)
        self.ws = workspace.create(str(self.home), [str(self.root)], "Broken", opened=False)
        manifest = Path(self.ws.dir) / "workspace.json"
        manifest.write_text(json.dumps(dict(json.loads(manifest.read_text()), roots=None)))
        self.client = web.app.test_client()
        with self.client.session_transaction() as session:
            session["csrf"] = "unreadable-test"

    def post(self, route, **data):
        response = self.client.post(route, data={"csrf": "unreadable-test", **data}, follow_redirects=True)
        self.addCleanup(response.close)
        return response

    def test_the_runs_chooser_and_both_views_list_it_with_what_to_repair_and_no_launch_count(self):
        for url in ("/runs", "/workspaces", "/workspaces?view=cards"):
            response = self.client.get(url)
            self.addCleanup(response.close)
            self.assertEqual(response.status_code, 200, url)
            self.assertIn(workspace.UNREADABLE, response.get_data(as_text=True), url)
        self.assertNotIn("No launches in Broken", self.client.get("/workspaces").get_data(as_text=True))

    def test_its_roots_dialog_says_what_to_repair(self):
        response = self.client.get(f"/workspaces/{self.ws.name}/roots")
        self.addCleanup(response.close)
        self.assertEqual(response.status_code, 200)
        self.assertIn(workspace.UNREADABLE, response.get_data(as_text=True))

    def test_open_and_rename_are_refused_before_anything_changes(self):
        self.assertIn(workspace.UNREADABLE, self.post(f"/workspaces/open/{self.ws.name}").get_data(as_text=True))
        self.assertIsNone(web.shared.STATE["workspace"])
        self.assertIn(workspace.UNREADABLE, self.post("/workspaces/rename", name=self.ws.name, label="Fixed").get_data(as_text=True))
        self.assertEqual(sorted(os.listdir(self.home)), [self.ws.name])


if __name__ == "__main__":
    unittest.main()
