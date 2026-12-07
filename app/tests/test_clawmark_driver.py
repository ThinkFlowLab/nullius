"""ClawMark's driver: a task its framework could not run is no score, a credential stays out of what a trial
keeps, and a stopped unit leaves neither its runner nor its containers. A fake ``docker`` on PATH stands in."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "nullius", "catalogue", "benchmarks", "clawmark")


def load(up):
    spec = importlib.util.spec_from_file_location("clawmark_driver", os.path.join(HERE, "driver.py"))
    module = importlib.util.module_from_spec(spec)
    with mock.patch.object(sys, "argv", ["driver.py", os.path.join(HERE, "runner.py")]), \
            mock.patch.object(sys, "path", list(sys.path)), mock.patch.dict(os.environ, NULLIUS_UPSTREAM=up):
        spec.loader.exec_module(module)
    return module


def stage(id, success=True, error="", checks=()):
    v = [{"id": c, "passed": p, "weight": 1.0} for c, p in checks]
    return {"id": id, "success": success, "error": error, "verification": v,
            "verification_score": sum(x["passed"] for x in v) / len(v) if v else -1.0}


class Score(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.driver = load(tmp.name)

    def scored(self, *stages, score=0.5, log=""):
        out = os.path.join(self.dir, "results", "m", "t")
        os.makedirs(out)
        rubric = [v for s in stages for v in s["verification"]]
        with open(os.path.join(out, "result.json"), "w") as f:
            json.dump({"task_id": "t", "score": score, "stages": list(stages), "rubric": rubric}, f)
        with open(os.path.join(self.dir, "clawmark.log"), "w") as f:
            f.write(log)
        return self.driver.score(unit="eda__task1", dir=self.dir, setup="original")

    def test_the_upstreams_score_with_its_checks(self):
        got = self.scored(stage("stage0", checks=[("A", True), ("B", False)]),
                          log="12:00:00 ERROR clawmark: Checker 'B' raised: no sheet\n")
        self.assertEqual(got["reward"], 0.5)
        self.assertEqual((got["detail"]["checks_passed"], got["detail"]["checks_failed"], got["detail"]["checks_raised"]),
                         ("1 of 2", ["B"], ["B"]))

    def test_an_agents_failed_stage_is_scored(self):
        got = self.scored(stage("stage0", success=False, error="the agent exited 1", checks=[("A", False)]), score=0.0)
        self.assertEqual(got["reward"], 0.0)

    def test_a_stage_the_framework_could_not_run_is_no_score(self):
        with self.assertRaisesRegex(Exception, "could not run stage1: Notion API"):
            self.scored(stage("stage0", checks=[("A", True)]), stage("stage1", success=False, error="Notion API error 401"), score=1.0)

    def test_no_result_is_no_score(self):
        with self.assertRaisesRegex(Exception, "no result.json"):
            self.driver.score(unit="eda__task1", dir=self.dir, setup="original")

    def test_a_credential_the_agent_repeated_is_not_kept(self):
        google = os.path.join(self.dir, "google.json")
        with open(google, "w") as f:
            json.dump({"refresh_token": "made-up-refresh"}, f)
        kept = os.path.join(self.dir, "results")
        os.makedirs(kept)
        with open(os.path.join(kept, "messages.jsonl"), "w") as f:
            f.write("made-up-notion made-up-refresh words")
        self.driver._redact(kept, self.driver._hidden({"NOTION_AGENT_KEY": "made-up-notion", "GOOGLE_CREDENTIALS_PATH": google}))
        with open(os.path.join(kept, "messages.jsonl")) as f:
            self.assertEqual(f.read(), "[redacted] [redacted] words")

    def test_a_run_past_its_deadline_is_the_agents_time_out_or_its_checks(self):
        d, runner, unit = self.driver, os.path.join(self.dir, "runner.py"), os.path.join(self.dir, "unit")
        with open(runner, "w") as f:
            f.write("import sys\nsys.stdin.read()\n")                     # ends once its stdin closes, as runner.py does
        with mock.patch.object(d, "RUNNER", runner), mock.patch.object(d, "_image"), \
                mock.patch.object(d, "_compose", return_value="compose.yaml"), \
                mock.patch.object(d, "_task", return_value=mock.Mock(environments=[])):
            for kind, ask in (("AgentTimeoutError", lambda: d.answer("eda__task1", unit, "original", "m", "u", "k", deadline=0)),
                              ("VerifierTimeoutError", lambda: d.score("eda__task1", unit, deadline=0))):   # the null control
                with self.subTest(kind=kind):
                    with self.assertRaisesRegex(RuntimeError, "the unit's time ran out") as e:
                        ask()
                    self.assertEqual(type(e.exception).__name__, kind)       # a kind Nullius never retries


class Stop(unittest.TestCase):
    def test_the_runner_ends_once_its_driver_is_gone_and_removes_the_units_containers(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "clawmark", "sandbox"))
            open(os.path.join(d, "clawmark", "__init__.py"), "w").close()
            with open(os.path.join(d, "clawmark", "main.py"), "w") as f:
                f.write("import asyncio, sys\n"
                        "async def run():\n"
                        "    try:\n        print('started', flush=True)\n        await asyncio.sleep(60)\n"
                        "    finally:\n        print('cleaned up', flush=True)\n"
                        "def main():\n    asyncio.run(run())\n")
            fake = os.path.join(d, "docker")
            with open(fake, "w") as f:
                f.write(f'#!/bin/sh\necho "$*" >> {d}/asked\n[ "$1" = ps ] && echo cid1\n[ "$1" = inspect ] && echo proj\nexit 0\n')
            os.chmod(fake, 0o755)
            env = dict(os.environ, PATH=d + os.pathsep + os.environ["PATH"], PYTHONPATH=d, ANTHROPIC_API_BASE="https://example.org")
            p = subprocess.Popen([sys.executable, os.path.join(HERE, "runner.py"), "/unit/compose.yaml"], env=env,
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, start_new_session=True)
            self.addCleanup(p.kill)
            self.assertEqual(p.stdout.readline(), "started\n")
            t0 = time.time()
            p.stdin.close()
            self.assertEqual(p.stdout.read(), "cleaned up\n")
            self.assertEqual(p.wait(30), 130)
            p.stdout.close()
            self.assertLess(time.time() - t0, 30)
            with open(os.path.join(d, "asked")) as f:
                asked = f.read()
            self.assertIn("label=com.docker.compose.project.config_files=/unit/compose.yaml", asked)
            self.assertIn("rm -f -v cid1", asked)


if __name__ == "__main__":
    unittest.main()
