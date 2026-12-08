"""A suite on its pages and from the builder: a group of the Benchmarks page, its own page, the Agent step's grid by the
members chosen, and a Run that starts an ordinary run per member and participant, queued, in the suite's own workspace.
The suite is the fixture's (tests/fixtures/suites), a user entry here: none is bundled."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from contextlib import ExitStack
from html import unescape
from pathlib import Path
from unittest.mock import patch

from nullius import execution, prerequisites, workspace
from .test_rerun_page import standard_job
from .test_routes import web


FIXTURE = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "suites"
CHECKS = {"version": 1, "harness": "standard", "name": "smoke-checks", "benchmark": "smoke", "others": ["nop"], "provider": "openai",
          "model": "", "where": "local", "datasets": ["gsm8k.test", "simpleqa.simpleqa"]}


class SuiteRoutes(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack(); self.addCleanup(self.stack.close)
        self.tmp = Path(tempfile.mkdtemp(prefix="nullius-suite-")); self.addCleanup(shutil.rmtree, self.tmp, True)
        shutil.copytree(FIXTURE, self.tmp / "catalogue" / "suites")
        self.stack.enter_context(patch.dict(os.environ, {"HOSTS": "", "RUNS_DIR": str(self.tmp / "runs"), "OPENAI_API_KEY": "sk-0123456789abcdef",
                                                         "NULLIUS_CATALOGUE": str(self.tmp / "catalogue")}))
        self.stack.enter_context(patch.dict(web.app.config, TESTING=True))
        self.stack.enter_context(patch.dict(execution.EXECUTIONS, clear=True))
        self.stack.enter_context(patch.object(prerequisites, "docker_here", lambda fresh=False: None))
        self.stack.enter_context(patch.object(web.shared, "WS_HOME", str(self.tmp / "workspaces")))
        self.stack.enter_context(patch.dict(web.shared.STATE, {"workspace": None, "roots": [], "job_roots": []}))
        self.started = []
        # started, and left waiting: no thread runs anything
        self.stack.enter_context(patch.object(execution.Execution, "start", lambda ex: self.started.append(ex) or ex))
        self.client = web.app.test_client()
        r = self.client.get("/new-run"); self.addCleanup(r.close)
        with self.client.session_transaction() as s:
            self.headers = {"Origin": "http://localhost", "X-CSRF-Token": s["csrf"]}

    def get(self, url):
        r = self.client.get(url); self.addCleanup(r.close)
        return r

    def post(self, url, body):
        r = self.client.post(url, data=json.dumps(body), content_type="application/json", headers=self.headers)
        self.addCleanup(r.close); return r

    def run_it(self, recipe=CHECKS):
        """Review, then Run with what Review showed."""
        digest = self.post("/new-run/runner", {"recipe": recipe}).get_json()["suite"]["digest"]
        return self.post("/run", {"recipe": recipe, "reviewed": digest})

    def test_the_pages_list_the_suite_apart_and_its_members(self):
        page = self.get("/benchmarks").get_data(as_text=True)
        self.assertLess(page.index("<h3>Suites</h3>"), page.index('href="/suites/smoke"'))
        self.assertLess(page.index('href="/suites/smoke"'), page.index("<h3>Benchmarks</h3>"))
        own = self.get("/suites/smoke")
        self.assertEqual(own.status_code, 200)
        self.assertIn('href="/benchmarks/longmemeval"', own.get_data(as_text=True))
        self.assertIn("Its own procedure", own.get_data(as_text=True))
        self.assertEqual(self.get("/suites/nope").status_code, 404)
        # a member is found by its name
        text = own.get_data(as_text=True)
        self.assertRegex(text, r'data-search="[^"]*gsm8k')
        self.assertIn('href="/benchmarks/gsm8k"', text)                     # no version of its own: its page

    def test_a_member_whose_pin_is_gone_is_said_on_the_suite_s_page_beside_the_others(self):
        tasks = self.tmp / "catalogue" / "suites" / "smoke" / "2026-12.json"
        tasks.write_text(tasks.read_text().replace("3101c7d5072418e28b9008a6636bde82a006892c", "c" * 40)      # GSM8K's
                         .replace('"humaneval"', '"nosuchbench"', 1))                                     # one the catalogue lacks
        text = self.get("/suites/smoke").get_data(as_text=True)
        self.assertIn("test (its pin is gone)", text)
        self.assertRegex(text, r'>GSM8K<')                                      # its benchmark's name, not its key
        self.assertNotRegex(text, r'>gsm8k<')
        self.assertIn(">desktop-env-v1.0.3<", text)                            # a version whole, a commit short
        self.assertIn(">ccccccc<", text)
        self.assertIn('href="/benchmarks/longmemeval"', text)
        self.assertIn("humaneval (not a standard benchmark)", text)
        self.assertNotIn('href="/benchmarks/nosuchbench"', text)                # no page to link to
        self.assertNotIn('href="None"', text)
        self.assertIn("The participant", text)

    def test_a_task_file_that_is_no_object_leaves_the_benchmarks_reachable(self):
        (self.tmp / "catalogue" / "suites" / "smoke" / "2026-12.json").write_text("[]")
        page = self.get("/benchmarks")
        self.assertEqual(page.status_code, 200)
        self.assertIn('href="/benchmarks/gsm8k"', page.get_data(as_text=True))
        self.assertEqual(self.get("/benchmarks/gsm8k").status_code, 200)

    def test_a_suite_named_as_a_benchmark_never_takes_its_place(self):
        shutil.copytree(self.tmp / "catalogue" / "suites" / "smoke", self.tmp / "catalogue" / "suites" / "gsm8k")
        out = self.post("/new-run/runner", {"recipe": dict(CHECKS, benchmark="gsm8k", datasets=["test"])}).get_json()
        self.assertEqual((out["errors"], "suite" in out, out["review"][0][1]), ([], False, "Benchmark"))
        self.assertNotIn('href="/suites/gsm8k"', self.get("/benchmarks").get_data(as_text=True))
    def test_a_member_s_job_page_says_the_tasks_its_benchmark_no_longer_has(self):
        line = "smoke@2026-12 lists 1 task that GSM8K's dataset test does not hold: 9999"
        standard_job(self.tmp / "jobs" / "m1", "m1", suite={"key": "smoke", "version": "2026-12", "member": "gsm8k.test", "participant": "nop",
                                                            "unsupported": [], "missing": ["9999"], "missing_line": line})
        web.shared.open_workspace(workspace.create(str(self.tmp / "workspaces"), [str(self.tmp / "jobs")], label="suite"))
        self.assertIn(f'<div class="alert" id="suite-missing">{line}</div>', unescape(self.get("/job/m1").get_data(as_text=True)))

if __name__ == "__main__":
    unittest.main()
