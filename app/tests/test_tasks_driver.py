"""The tasks driver, spoken to in JSON lines as the runner starts it: ``python3 -m`` with the driver's PYTHONPATH."""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from nullius.standard.backends import container
from nullius.standard.protocols import jsonl
from nullius.standard.runner import run
from nullius.standard.tasks import driver
from tests import PATIENCE

PULL = "example.org/task@sha256:" + "0" * 64


class TasksDriver(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="nullius-tasks-"); self.addCleanup(shutil.rmtree, self.tmp, True)
        self.here = os.path.join(self.tmp, "mine")
        for rel, text in {"files/data/notes/a.txt": "hello\n", "files/data/notes/sub/b.txt": "b\n",
                          "env/layered.Dockerfile": "RUN true\n", "files/image/own/Dockerfile": "FROM busybox\n",
                          "standard.json": json.dumps({"key": "mine", "environments": {
                              "layered": {"summary": "a layer", "dockerfile": "env/layered.Dockerfile"},
                              driver.OWN: {"summary": "own", "image": "own"}}})}.items():
            Path(self.here, rel).parent.mkdir(parents=True, exist_ok=True)
            Path(self.here, rel).write_text(text)
        os.chmod(os.path.join(self.here, "files/data/notes/a.txt"), 0o444)
        self.tasks = {t["name"]: dict({"title": t["name"].title(), "instruction": "Say " + t["name"], "verifier": None,
                                       "data": [], "environment": None, "workdir": None}, **t) for t in [
            {"name": "plain"},
            {"name": "answer", "verifier": {"answer": "quartz"}},
            {"name": "command", "verifier": {"command": "test -f notes/a.txt"}, "data": ["notes"]},
            {"name": "layered", "verifier": {"command": "true"}, "environment": {"dockerfile": "env/layered.Dockerfile"}},
            {"name": "built", "verifier": {"command": "test -d /app/notes"}, "data": ["notes"],
             "environment": {"build": "files/image/own"}, "workdir": "/app"},
            {"name": "pulled", "environment": {"pull": PULL}, "workdir": "/srv"}]}
        for t in self.tasks.values():
            t["id"] = driver.unit_id(t, self.here)
        self.save()
        self.ws = os.path.join(self.tmp, "ws"); os.makedirs(self.ws)
        self.bin = os.path.join(self.tmp, "bin"); os.makedirs(self.bin)
        self.argv_log = os.path.join(self.tmp, "docker-argv.json")
        with open(os.path.join(self.bin, "docker"), "w") as f:          # a check's container: records it, runs it here
            f.write(f"#!{sys.executable}\nimport json, subprocess, sys\na = sys.argv[1:]\n"
                    f"if a[:1] != ['run']: print('OK'); sys.exit(0)\njson.dump(a, open({self.argv_log!r}, 'w'))\n"
                    "w = a.index('-w')\nsys.exit(subprocess.run(a[w + 3:], cwd=a[w + 1]).returncode)\n")
        os.chmod(os.path.join(self.bin, "docker"), 0o755)

    def save(self):
        Path(self.here, "tasks.json").write_text(json.dumps({"format": driver.FORMAT, "tasks": list(self.tasks.values())}))

    def driver(self, **env):
        d = jsonl.Proc(["python3", "-m", "nullius.standard.tasks.driver"], self.tmp,
                       dict(os.environ, PYTHONPATH=run.driver_path(), NULLIUS_DATASET=os.path.join(self.here, "tasks.json"), **env),
                       os.path.join(self.tmp, "driver.log")).start()
        self.addCleanup(d.close)
        return d

    def in_containers(self):
        return self.driver(**{container.CHECK_IMAGE: "nullius/base:test", "PATH": self.bin + os.pathsep + os.environ["PATH"]})

    def id(self, name):
        return self.tasks[name]["id"]

    def test_it_lists_and_describes_its_tasks(self):
        d = self.driver()
        self.assertEqual(d.request("units", dataset="mine", timeout=PATIENCE)["units"], [t["id"] for t in self.tasks.values()])
        got = d.request("describe", dataset="mine", timeout=PATIENCE)["units"]
        self.assertEqual(got[self.id("built")], {"title": "Built", "text": "Say built",
                                                  "categories": {"verifier": "command", "environment": "build"}})
        self.assertEqual(got[self.id("plain")]["categories"], {"verifier": "none", "environment": "base"})

    def test_no_verifier_is_not_checked_and_an_answer_is_the_final_message_stripped(self):
        d = self.driver()
        self.assertEqual(d.request("score", unit=self.id("plain"), dir=self.ws, transcript=[], answer="x", timeout=PATIENCE),
                         {"checked": False, "detail": {}})
        said = {a: d.request("score", unit=self.id("answer"), dir=self.ws, transcript=[], answer=a, timeout=PATIENCE)["passed"]
                for a in (" quartz\n", "Quartz", "quartz.")}
        self.assertEqual(said, {" quartz\n": True, "Quartz": False, "quartz.": False})

    def test_a_command_verifier_runs_in_a_container_of_the_units_image_never_here(self):
        with self.assertRaisesRegex(jsonl.Failed, "EnvironmentSetupError: not run: a command verifier needs the container backend"):
            self.driver().request("setup", unit=self.id("command"), dir=self.ws, timeout=PATIENCE)
        d = self.in_containers()
        d.request("setup", unit=self.id("command"), dir=self.ws, timeout=PATIENCE)
        self.assertTrue(d.request("score", unit=self.id("command"), dir=self.ws, transcript=[], answer="", timeout=PATIENCE)["passed"])
        argv = json.loads(Path(self.argv_log).read_text())
        self.assertEqual((argv[:4], argv[argv.index("-w") + 2]), (["run", "--rm", "--network", "none"], "nullius/base:test"))
        shutil.rmtree(os.path.join(self.ws, "notes"))
        reply = d.request("score", unit=self.id("command"), dir=self.ws, transcript=[], answer="", timeout=PATIENCE)
        self.assertEqual((reply["passed"], reply["detail"]["exit"]), (False, 1))
        # a layer's check runs in the layer, built on the run's base image
        d.request("score", unit=self.id("layered"), dir=self.ws, transcript=[], answer="", timeout=PATIENCE)
        bench = dict(json.loads(Path(self.here, "standard.json").read_text()), _here=self.here)
        argv = json.loads(Path(self.argv_log).read_text())
        self.assertEqual(argv[argv.index("-w") + 2], container.env_tag(bench, "layered", "nullius/base:test"))

    def test_each_trial_gets_its_data_fresh_and_writable(self):
        d = self.in_containers()
        self.assertEqual(d.request("setup", unit=self.id("command"), dir=self.ws, timeout=PATIENCE), {"prompt": "Say command"})
        copied = Path(self.ws, "notes", "a.txt")
        self.assertEqual((copied.read_text(), Path(self.ws, "notes", "sub", "b.txt").read_text()), ("hello\n", "b\n"))
        copied.write_text("changed by the agent\n")
        again = os.path.join(self.tmp, "ws2"); os.makedirs(again)
        d.request("setup", unit=self.id("command"), dir=again, timeout=PATIENCE)
        self.assertEqual(Path(again, "notes", "a.txt").read_text(), "hello\n")

    def test_each_environment_is_its_setup_reply(self):
        d = self.driver()
        setup = {n: d.request("setup", unit=self.id(n), dir=self.ws, timeout=PATIENCE) for n in ("plain", "built", "pulled")}
        self.assertEqual(setup["plain"], {"prompt": "Say plain"})
        self.assertEqual(setup["built"], {"prompt": "Say built", "environment": driver.OWN, "image": {"build": "files/image/own"},
                                          "workdir": "/app", "prepare": {"copy": {"files/data/notes": "/app/notes"},
                                                                         "run": ["chmod", "-R", "a+rwX", "/app/notes"]},
                                          "verify": {"run": ["sh", "-c", "test -d /app/notes"], "seconds": driver.CHECK_SECONDS}})
        self.assertEqual(setup["pulled"], {"prompt": "Say pulled", "environment": driver.OWN, "image": {"pull": PULL}, "workdir": "/srv"})
        self.assertFalse(os.path.exists(os.path.join(self.ws, "notes")))         # an own image takes its data by prepare
        layered = self.in_containers().request("setup", unit=self.id("layered"), dir=self.ws, timeout=PATIENCE)
        self.assertEqual(layered, {"prompt": "Say layered", "environment": "layered"})
        for exit, passed in ((0, True), (1, False)):
            reply = d.request("score", unit=self.id("built"), dir=self.ws, transcript=[], answer="",
                              verified={"exit": exit, "timed_out": False, "output": "out"}, timeout=PATIENCE)
            self.assertEqual(reply["passed"], passed)

    def test_an_edited_task_is_another_unit_and_its_old_id_is_not_run(self):
        t = self.tasks["command"]
        before = driver.unit_id(t, self.here)
        self.assertEqual(driver.unit_id(dict(t, title="Another title"), self.here), before)
        for change in ({"instruction": "Say more"}, {"verifier": {"command": "false"}}, {"data": []}, {"workdir": "/w"}):
            self.assertNotEqual(driver.unit_id(dict(t, **change), self.here), before, change)
        self.assertRegex(before, r"^command-[0-9a-f]{8}$")
        layered = driver.unit_id(self.tasks["layered"], self.here)
        Path(self.here, "env/layered.Dockerfile").write_text("RUN false\n")
        self.assertNotEqual(driver.unit_id(self.tasks["layered"], self.here), layered)
        os.chmod(os.path.join(self.here, "files/data/notes/a.txt"), 0o644)
        Path(self.here, "files/data/notes/a.txt").write_text("edited\n")
        self.assertNotEqual(driver.unit_id(t, self.here), before)
        with self.assertRaisesRegex(jsonl.Failed, "EnvironmentSetupError: not run: the task changed after it was saved"):
            self.in_containers().request("setup", unit=before, dir=self.ws, timeout=PATIENCE)


if __name__ == "__main__":
    unittest.main()
