"""MyPCBench's driver over a stand-in upstream and a stand-in docker: the container each unit's VM has is removed however
the unit ends, what the judge says is the score, and an agent's step reaches the upstream's loop."""
from __future__ import annotations

import base64
import importlib.util
import io
import json
import re
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENTRY = os.path.join(APP, "nullius", "catalogue", "benchmarks", "mypcbench")

DOCKER = "#!/bin/sh\necho \"$*\" >> \"$DOCKER_LOG\"\n"
DOCKER += 'if [ "$1" = network ]; then echo 127.0.0.1; fi\n'
RUNNER = '''
import argparse, json, os, time
def run_single_example(agent, env, task, max_steps, result_dir, sleep_after, timeout):
    rows, obs = [], env.reset(task_config=task)
    for n in range(max_steps):
        response, actions = agent.predict(task["instruction"], obs)
        if not actions: break
        done = False
        for action in actions:
            obs, _, done, _ = env.step(action, sleep_after)
            rows.append({"response": response, "action": action})
        if done: break
    pack(result_dir, rows)
def pack(where, rows):
    os.makedirs(where, exist_ok=True)
    open(os.path.join(where, "traj.jsonl"), "w").write("".join(json.dumps(r) + "\\n" for r in rows))
    open(os.path.join(where, "rubric_bundle.json"), "w").write("{}")
if __name__ == "__main__":
    p = argparse.ArgumentParser()
    for a in ("backend", "agent_type", "model", "tasks_dir", "result_dir", "max_steps", "sleep_after", "container_name"):
        p.add_argument("--" + a)
    a = p.parse_args()
    if a.model == "hang": time.sleep(60)
    task = json.load(open(a.tasks_dir))[0]
    where = os.path.join(a.result_dir, task["id"])
    if task["id"] == "broken":
        os.makedirs(where); open(os.path.join(where, "incomplete.txt"), "w").write("errored: no VM")
    else:
        pack(where, [{"response": a.agent_type + " " + a.model + " " + os.environ.get("ANTHROPIC_BASE_URL", "none")}])
'''
ENV = '''
import base64, os
PNG = b"\\x89PNG"
class MyPCBenchEnv:
    client_password = "password"
    def __init__(self, **k): pass
    def _start_container(self): pass
    def _wait_for_ready(self): pass
    def reset(self, task_config): return {"screenshot": PNG}
    def step(self, action, pause): return {"screenshot": PNG}, 0.0, action in ("DONE", "FAIL"), {}
    def _execute_command(self, command, shell=False): return {"returncode": 0, "output": "made\\n"}
    def _get_screenshot(self): return PNG
    def _execute_shell(self, command):
        if "nullius.conf" in command:
            if os.path.exists(os.path.join(os.path.dirname(os.environ["DOCKER_LOG"]), "fail-contacts")):
                return {"returncode": 1}
            open(os.path.join(os.path.dirname(os.environ["DOCKER_LOG"]), "contacts-command"), "w").write(command)
            return {"returncode": 0}
        if ".bash-output.json" not in command: return {"returncode": 44}
        return {"returncode": 0, "output": base64.b64encode(b'[2, "hi\\\\n", "oops"]').decode()}
'''
JUDGE = '''
import argparse, json, os
p = argparse.ArgumentParser(); p.add_argument("--result_dir"); p.add_argument("--force", action="store_true")
root = p.parse_args().result_dir
assert os.environ["OPENAI_BASE_URL"] == "http://relay/j/v1" and not os.environ["MYPCBENCH_RUBRIC_JUDGE_MODEL"].startswith("gemini")
unit = os.listdir(root)[0]
said = [l for l in open(os.path.join(root, unit, "traj.jsonl"))]
score = None if "nothing" in "".join(said) else 1.0 if "answer" in "".join(said) else 0.5
rubrics = [{"criterion": "c", "weight": 1.0, "success": False, "reasoning": "Error judging rubric R1: 500"}]
json.dump({"rubric_results": rubrics}, open(os.path.join(root, unit, "osworld_full_traj_result.json"), "w"))
json.dump({"rows": [{"score": score, "status": "judge_error" if score is None else "judged"}]}, open(os.path.join(root, "scores.json"), "w"))
'''
GIVEN = {"model": "gemini", "base_url": "http://relay/j/v1", "key": "k"}


class RootlessContacts(unittest.TestCase):
    def test_each_relay_has_an_image_and_a_keeper_even_when_start_fails(self):
        from nullius.standard.backends import container
        spec = importlib.util.spec_from_file_location("mypcbench_driver", os.path.join(ENTRY, "driver.py"))
        driver = importlib.util.module_from_spec(spec)
        with patch.object(sys, "argv", ["driver.py"]):
            spec.loader.exec_module(driver)
        started, keepers = [], []

        def keeper(*args, **kwargs):
            pipe = io.StringIO()
            keepers.append(pipe)
            return SimpleNamespace(stdin=pipe)

        def docker(args, **kwargs):
            if args[0] == "run":
                started.append(args)
                raise container.Unavailable("relay startup failed")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with tempfile.TemporaryDirectory() as directory, \
             patch.object(container, "use_socket_doors", return_value=True), \
             patch.object(container, "base_image", return_value="nullius/base:test") as base, \
             patch.object(container, "SocketDoor", return_value=SimpleNamespace(path="/tmp/relay-socket", stop=lambda: None)), \
             patch.object(container, "make_bridge"), patch.object(container, "client_env", side_effect=lambda env: env), \
             patch.object(container, "_docker", side_effect=docker), \
             patch.object(container, "_user", return_value="0:0"), \
             patch.object(container, "_userns", return_value=[]), \
             patch.object(container, "way_out", return_value=[]), \
             patch.object(container, "_security_opt", return_value=[]), \
             patch.object(driver.subprocess, "Popen", side_effect=keeper), \
             patch.object(driver.subprocess, "run", return_value=SimpleNamespace(returncode=0)):
            for _ in range(2):
                with driver.VM() as vm:
                    with self.assertRaisesRegex(container.Unavailable, "relay startup failed"):
                        driver._contacts(vm, directory, GIVEN)
                    argv = started[-1]
                    name = argv[argv.index("--name") + 1]
                    self.assertEqual(argv[argv.index("python3") - 1], "nullius/base:test")
                    self.assertIn("container " + name + "\n", keepers[-1].getvalue())
            self.assertEqual(base.call_count, 2)
        self.assertNotEqual(started[0][started[0].index("--name") + 1],
                            started[1][started[1].index("--name") + 1])

        with patch.object(driver.sys, "stdin", ["123\n", "container relay-test\n"]), \
             patch.object(driver.os, "killpg") as kill, patch.object(driver.time, "sleep"), \
             patch.object(driver.subprocess, "run") as remove:
            driver.keep("vm-test")
        kill.assert_called_once_with(123, driver.signal.SIGKILL)
        self.assertEqual([c.args[0][-1] for c in remove.call_args_list], ["vm-test", "relay-test"] * 3)


class MyPCBench(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        for path, text in {"up/agent-harness/run_mypcbench.py": RUNNER, "up/agent-harness/env.py": ENV,
                           "up/agent-harness/judge_results.py": JUDGE, "up/agent-harness/agents/__init__.py": "",
                           "up/agent-harness/agents/prompts.py": "def build_mypcbench_context(has_bash): return 'the context'",
                           "bin/docker": DOCKER, "log": "",
                           "tasks.json": json.dumps([{"id": i, "instruction": "do " + i} for i in ("a", "broken")])}.items():
            where = os.path.join(self.dir, path)
            os.makedirs(os.path.dirname(where), exist_ok=True)
            with open(where, "w") as f:
                f.write(text)
        os.chmod(os.path.join(self.dir, "bin", "docker"), 0o755)
        self.unit = os.path.join(self.dir, "trial", "workspace")
        os.makedirs(self.unit)
        self.env = dict(os.environ, NULLIUS_UPSTREAM=os.path.join(self.dir, "up"), DOCKER_LOG=os.path.join(self.dir, "log"),
                   NULLIUS_DATASET=os.path.join(self.dir, "tasks.json"), PYTHONPATH=APP, TMPDIR=self.dir,
                   MYPCBENCH_RUBRIC_JUDGE_MODEL="gemini-user", PATH=os.path.join(self.dir, "bin") + os.pathsep + os.environ["PATH"])
        self.start()
        self.addCleanup(self._close)

    def start(self, image=None, images_file=None):
        env = dict(self.env)
        env.pop("NULLIUS_OPTION_VM_IMAGE", None)
        if image is not None:
            env["NULLIUS_OPTION_VM_IMAGE"] = image
        with open(os.path.join(ENTRY, "standard.json")) as f:
            command = json.load(f)["driver"]["command"]
        if images_file:
            command[-1] = images_file
        self.p = subprocess.Popen([sys.executable, *(arg.replace("{here}", ENTRY) for arg in command[1:])],
                                  env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def _close(self):
        self.p.kill()
        self.p.wait()
        for f in (self.p.stdin, self.p.stdout):
            f.close()

    def send(self, op, **kw):
        self.p.stdin.write(json.dumps({"op": op, **kw}) + "\n")
        self.p.stdin.flush()

    def ask(self, op, unit="a", **kw):
        if op in ("task_given", "answer"):
            kw.setdefault("simulator", dict(GIVEN, model="gpt-5.4-mini"))
        self.send(op, unit=unit, dir=self.unit, **kw)
        return json.loads(self.p.stdout.readline())

    def docker(self, word, seconds=10):
        until = time.time() + seconds
        while time.time() < until:
            with open(os.path.join(self.dir, "log")) as f:
                said = [ln.split() for ln in f if ln.startswith(word)]
            if said:
                return said
            time.sleep(0.05)
        return []

    def original(self, unit="a", model="claude-opus-4-6", setup="original"):
        return self.ask("answer", unit, setup=setup, model=model, base_url="http://relay/u/v1", key="k")

    def test_a_setup_runs_the_upstream_through_the_relay_and_its_judge_scores_it(self):
        self.assertEqual(self.original()["answer"], "claude_cuabash claude-opus-4-6 http://relay/u")
        with open(os.path.join(self.dir, "contacts-command")) as f:
            script = f.read()
            self.assertIn("mypcbench-workbuzz.service.d/nullius.conf", script)
            settings = base64.b64decode(re.search(r"echo ([A-Za-z0-9+/=]+) \|", script)[1]).decode()
            self.assertIn('Environment="LLM_MODEL=gpt-5.4-mini"', settings)
            self.assertIn('Environment="LLM_BASE_URL=http://127.0.0.1:', settings)
            self.assertIn('Environment="OPENAI_API_KEY=' + GIVEN["key"] + '"', settings)
        self.assertEqual(self.docker("run")[0][3], self.docker("rm")[0][2])                 # the unit's own container
        got = self.ask("score", setup="original", judge=GIVEN)
        self.assertEqual((got["reward"], got["passed"], got["detail"]["judge_errors"]), (0.5, False, 1))
        self.assertEqual(self.original(model="any/model", setup="model")["answer"].split()[1], "claude-opus-4-6")
        self.assertIn("not one of", self.original(model="any/model")["error"])

    def test_chat_configuration_failure_stops_the_task_and_removes_its_vm(self):
        with open(os.path.join(self.dir, "fail-contacts"), "w"):
            pass
        self.assertIn("chat services did not accept", self.original()["error"])
        self.assertEqual(self.docker("run")[0][3], self.docker("rm")[0][2])

    def test_image_choice_reaches_upstream_and_external_agents(self):
        images_file = os.path.join(self.dir, "images.json")
        with open(images_file, "w") as f:
            json.dump({"current": {"image": "test:current"}, "paper": {"image": "test:paper"}}, f)
        for choice, image in ((None, "test:current"), ("paper", "test:paper")):
            with self.subTest(image=choice):
                self._close()
                self.start(choice, images_file)
                self.assertIn("answer", self.original())
                self.assertEqual(self.docker("run")[-1][-1], image)
                self.assertIn("prompt", self.ask("setup", participant="agent"))
                self.assertEqual(self.docker("run")[-1][-1], image)
                self.assertEqual(self.ask("end"), {})

    def test_no_result_and_no_judge_are_errors(self):
        self.assertIn("errored: no VM", self.original("broken")["error"])
        self.assertIn("no judge route", self.ask("score", setup="original")["error"])

    def test_a_driver_that_is_killed_leaves_no_container(self):
        self.send("answer", unit="a", dir=self.unit, setup="model", model="m", base_url="http://relay/u/v1", key="k", simulator=dict(GIVEN, model="gpt-5.4-mini"))
        self.docker("run")
        self.p.kill()
        self.assertTrue(self.docker("rm"))

    def test_an_agent_acts_in_the_upstream_loop_and_its_turn_is_scored(self):
        setup = self.ask("setup", participant="agent")
        self.assertIn("do a\n\nthe context", setup["prompt"])
        with socket.socket(socket.AF_UNIX) as s, socket.socket(socket.AF_UNIX) as t:
            s.connect(setup["mcp"][0]["args"][1])
            t.connect(setup["mcp"][1]["args"][1])
            wire, shell = s.makefile("rw"), t.makefile("rw")
            self.addCleanup(wire.close)
            self.addCleanup(shell.close)

            def call(n, name, on=wire, method="tools/call", **args):
                on.write(json.dumps({"jsonrpc": "2.0", "id": n, "method": method,
                                     "params": {"name": name, "arguments": args}}) + "\n")
                on.flush()
                return json.loads(on.readline())["result"]
            self.assertEqual([t["name"] for t in call(0, "", shell, "tools/list")["tools"]], ["bash"])
            self.assertTrue(call(1, "click", x=1, y=1).get("isError"))                        # no step before the task
            self.assertTrue(call(1, "bash", shell, command="ls").get("isError"))
            self.assertEqual(self.ask("task_given"), {})
            bash = call(5, "bash", shell, command="ls", max_output_tokens=9)              # one step, as upstream's
            self.assertEqual((bash["content"][0]["text"], bash["isError"]), ("hi\n\nstderr: oops\n(exit code 2)", True))
            self.assertFalse(call(2, "click", x=1, y=1).get("isError"))
            self.assertFalse(call(3, "step", actions=["for i in range(2):\n    pyautogui.press('a')"]).get("isError"))
            self.assertFalse(call(4, "done", message="the answer").get("isError"))
        got = self.ask("score", judge=GIVEN)
        self.assertEqual((got["reward"], got["passed"], got["detail"]["ended"], got["detail"]["steps"]),
                         (1.0, True, "done", 4), got)
        self.assertTrue(self.docker("rm"))
        self.assertEqual(self.ask("end"), {})

    def test_an_agent_that_never_acts_is_scored_as_the_desktop_stands(self):
        self.ask("setup", participant="agent")
        self.ask("task_given")
        self.assertEqual(self.ask("score", judge=GIVEN)["detail"]["steps"], 0)


if __name__ == "__main__":
    unittest.main()
