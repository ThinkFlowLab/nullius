"""A workspace whose roots are no list of paths: listed with what to repair, never opened or renamed.
One with a root that cannot be searched: listed, its counts unknown; Runs and the command list the other roots' runs and name it."""
import io
import json
import os
import re
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ui_tests.test_routes import web
from nullius import workspace, workspace_cli
from nullius.runs import cli as runs_cli
from tests.test_cli_contract import harbor_job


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


@unittest.skipIf(os.geteuid() == 0, "root searches a folder whatever its mode")
class UnsearchableRoot(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name) / "workspaces"
        self.locked = locked = Path(temporary.name) / "locked"       # another user's folder, say
        locked.mkdir(); locked.chmod(0); self.addCleanup(locked.chmod, 0o755)
        for target in (patch.object(web.shared, "WS_HOME", str(self.home)),
                       patch.dict(web.shared.STATE, {"workspace": None, "roots": [], "label": "", "job_roots": []})):
            target.start()
            self.addCleanup(target.stop)
        self.ws = workspace.create(str(self.home), [str(locked)], "Locked", opened=False)
        self.client = web.app.test_client()

    def test_the_start_page_workspaces_and_the_command_list_it_without_counts(self):
        start, listed = (self.client.get(u) for u in ("/runs", "/workspaces"))
        self.assertEqual((start.status_code, listed.status_code), (200, 200))
        row = re.search(r"<span>Locked</span><small>(.*?)</small>", start.get_data(as_text=True), re.S).group(1)
        self.assertEqual(re.sub(r"<[^>]+>", "", row), "1 folder")
        self.assertNotIn(workspace.UNREADABLE, listed.get_data(as_text=True))           # its workspace.json reads
        self.assertIn('aria-label="Roots of Locked: 1"', listed.get_data(as_text=True))   # the root is unlinked from there
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(workspace_cli.main(["list", "--home", str(self.home), "--json"]), 0)
        self.assertEqual([(r["runs"], r["checks"]) for r in json.loads(out.getvalue())], [(None, None)])

    def test_runs_and_the_command_list_the_other_roots_and_name_it_in_one_line(self):
        jobs = self.locked.parent / "jobs"
        harbor_job(jobs, "job-a")
        sealed = Path(harbor_job(jobs, "job-b"))                                    # another user's job: entered, not listed
        sealed.chmod(0o111); self.addCleanup(sealed.chmod, 0o755)
        line = f'Cannot search <span class="mono">{self.locked}</span>: its runs are not listed.'
        with self.client.session_transaction() as session:
            session["csrf"] = "unsearchable-test"
        both = workspace.create(str(self.home), [str(jobs), str(self.locked)], "Both", opened=False)
        for ws, shown in ((self.ws, "Build a run"), (both, "job-a")):             # nothing else found: the first steps
            self.client.post(f"/workspaces/open/{ws.name}", data={"csrf": "unsearchable-test"}).close()
            page = self.client.get("/runs")
            self.addCleanup(page.close)
            self.assertEqual(page.status_code, 200, ws.label)
            self.assertIn(shown, page.get_data(as_text=True))
            self.assertEqual(page.get_data(as_text=True).count(line), 1, ws.label)
        self.assertEqual(self.client.get("/runs/pulse").status_code, 200)
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            self.assertEqual(runs_cli.main(["list", str(jobs), str(self.locked)]), 0)
        self.assertEqual((out.getvalue(), err.getvalue()), ("job-a\n", f"cannot search {self.locked}: its runs are not listed\n"))


if __name__ == "__main__":
    unittest.main()
