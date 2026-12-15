"""The tasks driver, spoken to in JSON lines as the runner starts it: ``python3 -m`` with the driver's PYTHONPATH."""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from nullius.standard.backends import container
from nullius.standard.protocols import jsonl
from nullius.standard.runner import run
from nullius.standard.tasks import driver
from tests import PATIENCE

PULL = "example.org/task@sha256:" + "0" * 64


class Judge(BaseHTTPRequestHandler):
    """A stand-in judge: answers each chat request with ``said``, and keeps what it was asked."""
    said, asked = "", []

    def log_message(self, *a):
        pass

    def do_POST(self):
        Judge.asked.append((self.path, self.headers.get("Authorization"), json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
        body = json.dumps({"choices": [{"message": {"role": "assistant", "content": Judge.said}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class TasksDriver(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="nullius-tasks-"); self.addCleanup(shutil.rmtree, self.tmp, True)
        self.here = os.path.join(self.tmp, "mine")
        folders = {
            "plain": {},
            "answer": {"answer.txt": "quartz\n"},
            "command": {"verify.sh": "test -f a.txt", "data/a.txt": "hello\n", "data/sub/b.txt": "b\n"},
            "layered": {"verify.sh": "true", "Dockerfile": "RUN true\n"},
            "built": {"verify.sh": "test -f /app/a.txt", "Dockerfile": "FROM busybox\n", "task.json": '{"workdir": "/app"}',
                      "data/a.txt": "a\n"},
            "pulled": {"task.json": json.dumps({"image": PULL, "workdir": "/srv"})},
            "judged": {"rubric.md": "Pass when it names a mineral."}}
        kinds = {"plain": ("none", "base"), "answer": ("answer", "base"), "command": ("command", "base"),
                 "layered": ("command", "dockerfile"), "built": ("command", "build"), "pulled": ("none", "pull"),
                 "judged": ("rubric", "base")}
        self.tasks = {}
        for name, files in folders.items():
            for rel, text in {"instruction.md": "Say " + name, **files}.items():
                Path(self.here, "tasks", name, rel).parent.mkdir(parents=True, exist_ok=True)
                Path(self.here, "tasks", name, rel).write_text(text)
            v, e = kinds[name]
            self.tasks[name] = {"name": name, "title": name.title(), "verifier": v, "environment": e,
                                **({"image": PULL} if e == "pull" else {}),
                                **({"workdir": json.loads(files["task.json"])["workdir"]} if "task.json" in files else {}),
                                "data": {"files": sum(r.startswith("data/") for r in files), "bytes": 0},
                                "id": driver.unit_id(name, os.path.join(self.here, "tasks", name))}
        Path(self.here, "standard.json").write_text(json.dumps({"key": "mine", "environments": {
            "layered": {"summary": "a layer", "dockerfile": "tasks/layered/Dockerfile"}, driver.OWN: {"summary": "own", "image": "own"}}}))
        os.chmod(os.path.join(self.here, "tasks/command/data/a.txt"), 0o444)
        Path(self.here, "tasks.json").write_text(json.dumps({"format": driver.FORMAT, "tasks": list(self.tasks.values())}))
        self.ws = os.path.join(self.tmp, "ws"); os.makedirs(self.ws)
        self.bin = os.path.join(self.tmp, "bin"); os.makedirs(self.bin)
        self.argv_log = os.path.join(self.tmp, "docker-argv.json")
        with open(os.path.join(self.bin, "docker"), "w") as f:          # a check's container: records it, runs it here
            f.write(f"#!{sys.executable}\nimport json, subprocess, sys\na = sys.argv[1:]\n"
                    f"if a[:1] != ['run']: print('OK'); sys.exit(0)\njson.dump(a, open({self.argv_log!r}, 'w'))\n"
                    "w = a.index('-w')\nsys.exit(subprocess.run(a[w + 3:], cwd=a[w + 1]).returncode)\n")
        os.chmod(os.path.join(self.bin, "docker"), 0o755)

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

    def test_a_rubric_is_judged_by_the_runs_judge_and_an_unreadable_verdict_is_an_error(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Judge)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        judge = {"model": "judge-1", "base_url": f"http://127.0.0.1:{server.server_port}/v1", "key": "relay-word"}
        d, Judge.asked[:] = self.driver(), []
        for said, verdict in (("PASS\nQuartz is a mineral.", "pass"), ("**Fail**: it names no mineral.", "fail")):
            Judge.said = said
            reply = d.request("score", unit=self.id("judged"), dir=self.ws, transcript=[], answer="quartz", judge=judge, timeout=PATIENCE)
            self.assertEqual((reply["passed"], reply["reward"], reply["detail"]["verdict"]), (verdict == "pass", float(verdict == "pass"), verdict))
        self.assertEqual(reply["detail"]["why"], "it names no mineral.")
        path, auth, body = Judge.asked[0]
        self.assertEqual((path, auth, body["model"]), ("/v1/chat/completions", "Bearer relay-word", "judge-1"))
        self.assertEqual(body["messages"][1]["content"], "Task instruction:\nSay judged\n\nRubric:\nPass when it names a mineral."
                                                         "\n\nThe agent's final answer:\nquartz")
        Judge.said = "I would say it is fine."
        with self.assertRaisesRegex(jsonl.Failed, "VerifierError: the judge's reply is not a pass or a fail"):
            d.request("score", unit=self.id("judged"), dir=self.ws, transcript=[], answer="quartz", judge=judge, timeout=PATIENCE)
        with self.assertRaisesRegex(jsonl.Failed, "VerifierError: a model as judge needs the run's judge model"):
            d.request("score", unit=self.id("judged"), dir=self.ws, transcript=[], answer="quartz", timeout=PATIENCE)

    def test_a_command_verifier_runs_in_a_container_of_the_units_image_never_here(self):
        with self.assertRaisesRegex(jsonl.Failed, "EnvironmentSetupError: not run: a command verifier needs the container backend"):
            self.driver().request("setup", unit=self.id("command"), dir=self.ws, timeout=PATIENCE)
        d = self.in_containers()
        d.request("setup", unit=self.id("command"), dir=self.ws, timeout=PATIENCE)
        self.assertTrue(d.request("score", unit=self.id("command"), dir=self.ws, transcript=[], answer="", timeout=PATIENCE)["passed"])
        argv = json.loads(Path(self.argv_log).read_text())
        self.assertEqual((argv[:4], argv[argv.index("-w") + 2]), (["run", "--rm", "--network", "none"], "nullius/base:test"))
        os.remove(os.path.join(self.ws, "a.txt"))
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
        copied = Path(self.ws, "a.txt")
        self.assertEqual((copied.read_text(), Path(self.ws, "sub", "b.txt").read_text()), ("hello\n", "b\n"))
        copied.write_text("changed by the agent\n")
        again = os.path.join(self.tmp, "ws2"); os.makedirs(again)
        d.request("setup", unit=self.id("command"), dir=again, timeout=PATIENCE)
        self.assertEqual(Path(again, "a.txt").read_text(), "hello\n")

    def test_each_environment_is_its_setup_reply(self):
        d = self.driver()
        setup = {n: d.request("setup", unit=self.id(n), dir=self.ws, timeout=PATIENCE) for n in ("plain", "built", "pulled")}
        self.assertEqual(setup["plain"], {"prompt": "Say plain"})
        self.assertEqual(setup["built"], {"prompt": "Say built", "environment": driver.OWN, "image": {"build": "tasks/built"},
                                          "workdir": "/app", "prepare": {"copy": {"tasks/built/data": "/app"},
                                                                         "run": ["chmod", "-R", "a+rwX", "/app/a.txt"]},
                                          "verify": {"run": ["sh", "-c", "test -f /app/a.txt"], "seconds": driver.CHECK_SECONDS}})
        self.assertEqual(setup["pulled"], {"prompt": "Say pulled", "environment": driver.OWN, "image": {"pull": PULL}, "workdir": "/srv"})
        self.assertFalse(os.path.exists(os.path.join(self.ws, "a.txt")))         # an own image takes its data by prepare
        layered = self.in_containers().request("setup", unit=self.id("layered"), dir=self.ws, timeout=PATIENCE)
        self.assertEqual(layered, {"prompt": "Say layered", "environment": "layered"})
        for exit, passed in ((0, True), (1, False)):
            reply = d.request("score", unit=self.id("built"), dir=self.ws, transcript=[], answer="",
                              verified={"exit": exit, "timed_out": False, "output": "out"}, timeout=PATIENCE)
            self.assertEqual(reply["passed"], passed)

    def test_an_edited_task_is_another_unit_and_its_old_id_is_not_run(self):
        folder = os.path.join(self.here, "tasks", "command")
        before = self.id("command")
        self.assertRegex(before, r"^command-[0-9a-f]{8}$")
        for rel, text, same in (("task.json", '{"title": "Another title"}', True), ("instruction.md", "Say more", False),
                                ("verify.sh", "false", False), ("data/a.txt", "edited\n", False), ("data/new.txt", "", False)):
            path = Path(folder, rel)
            was = path.read_bytes() if path.exists() else None
            if path.exists():
                os.chmod(path, 0o644)
            path.write_text(text)
            self.assertEqual(driver.unit_id("command", folder) == before, same, rel)
            path.write_bytes(was) if was is not None else path.unlink()
        self.assertEqual(driver.unit_id("command", folder), before)
        self.assertEqual(driver.unit_id("renamed", folder)[len("renamed-"):], before[len("command-"):])   # the name is not hashed
        Path(folder, "instruction.md").write_text("Say more")
        with self.assertRaisesRegex(jsonl.Failed, "EnvironmentSetupError: not run: the task changed after it was saved"):
            self.in_containers().request("setup", unit=before, dir=self.ws, timeout=PATIENCE)


if __name__ == "__main__":
    unittest.main()
