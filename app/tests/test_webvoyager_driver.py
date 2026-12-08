"""WebVoyager's driver: a stopped or timed-out runner leaves no process of its group, run.py gets no key of this
machine, a Chrome that starts only without its sandbox is started so, a judge out of time is the judge's failure,
and a run.py that never reached its first step is no score.
A fake upstream (run.py, prompts.py, evaluation/auto_eval.py) stands in for MinorJerry/WebVoyager."""
from __future__ import annotations

import importlib.util
import json
import os
import signal
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from unittest import mock

from tests.execution_support import gone

HERE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "nullius", "catalogue", "benchmarks", "webvoyager")
TASK = {"web_name": "ArXiv", "id": "ArXiv--0", "ques": "Find the latest preprint.", "web": "https://arxiv.org/"}
# a child that outlives its parent unless its process group is killed: its pid goes to CHILD
SPAWN = "import subprocess, sys, time; c = subprocess.Popen(['sleep', '60']); open(sys.argv[1], 'w').write(str(c.pid)); time.sleep(60)"


def load(up, dataset, selenium):
    spec = importlib.util.spec_from_file_location("webvoyager_driver", os.path.join(HERE, "driver.py"))
    module = importlib.util.module_from_spec(spec)
    with mock.patch.object(sys, "argv", ["driver.py", selenium]), \
            mock.patch.dict(os.environ, NULLIUS_UPSTREAM=up, NULLIUS_DATASET=dataset):
        spec.loader.exec_module(module)
    return module


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.up = os.path.join(self.tmp, "up")
        os.makedirs(os.path.join(self.up, "evaluation"))
        self.write("prompts.py", "SYSTEM_PROMPT = 'You browse.'\n")
        self.dataset = os.path.join(self.tmp, "tasks.jsonl")
        with open(self.dataset, "w") as f:
            f.write(json.dumps(TASK) + "\n")
        self.selenium = os.path.join(self.tmp, "selenium")
        os.makedirs(self.selenium)
        self.dir = os.path.join(self.tmp, "unit")
        os.makedirs(self.dir)
        self.driver = load(self.up, self.dataset, self.selenium)

    def write(self, name, text):
        with open(os.path.join(self.up, name), "w") as f:
            f.write(textwrap.dedent(text))

    def answer(self, seconds=600):
        with mock.patch.dict(os.environ, NULLIUS_DATASET=self.dataset):
            return self.driver.answer(unit="ArXiv--0", dir=self.dir, setup="model", model="any",
                                      base_url="http://127.0.0.1:9/u1/v1", key="relay-word", deadline=time.time() + seconds)


class Answer(Case):
    def run_py(self, messages, log="INFO - Iter: 0\n"):
        """A run.py that writes what the real one writes for its task, its own environment beside it."""
        self.write("run.py", f"""
            import json, os, sys
            a = sys.argv
            out = os.path.join(a[a.index('--output_dir') + 1], '20260101_00_00_00', 'task' + json.loads(open(a[a.index('--test_file') + 1]).readline())['id'])
            os.makedirs(out)
            json.dump({messages!r}, open(os.path.join(out, 'interact_messages.json'), 'w'))
            open(os.path.join(out, 'agent.log'), 'w').write({log!r})
            json.dump({{'env': dict(os.environ), 'argv': a}}, open(os.path.join({self.tmp!r}, 'seen.json'), 'w'))
            """)

    def test_run_py_gets_the_relay_and_no_key_of_this_machine(self):
        self.run_py([{"role": "system", "content": "s"}, {"role": "user", "content": "u"},
                     {"role": "assistant", "content": "Thought: done.\nAction: ANSWER; 42"}])
        keys = {"OPENAI_API_KEY": "made-up-openai", "OPENROUTER_API_KEY": "made-up-openrouter",
                "ANTHROPIC_API_KEY": "made-up-anthropic", "HF_TOKEN": "made-up-hf"}
        with mock.patch.dict(os.environ, keys):
            got = self.answer()
        self.assertEqual(got["answer"], "Thought: done.\nAction: ANSWER; 42")
        with open(os.path.join(self.tmp, "seen.json")) as f:
            seen = json.load(f)
        self.assertEqual(seen["env"]["OPENAI_BASE_URL"], "http://127.0.0.1:9/u1/v1")
        self.assertEqual(seen["argv"][seen["argv"].index("--api_key") + 1], "relay-word")
        for name, value in keys.items():
            self.assertNotIn(name, seen["env"])
            self.assertNotIn(value, json.dumps(seen))

    def test_a_chrome_that_starts_only_without_its_sandbox_is_started_so(self):
        # Ubuntu 23.10+ gives a Chrome in a user's folder no sandbox: it stops at once, saying to use --no-sandbox
        chrome = os.path.join(self.selenium, "chrome", "linux64", "119.0.6045.105", "chrome")
        os.makedirs(os.path.dirname(chrome))
        said = os.path.join(self.tmp, "chrome-args")
        self.run_py([{"role": "system", "content": "s"}, {"role": "user", "content": "u"},
                     {"role": "assistant", "content": "Action: ANSWER; 42"}])
        for blocked in (True, False):
            with open(chrome, "w") as f:
                f.write(f'#!/bin/sh\necho "$@" >> {said}\n'
                        + ('case " $* " in *" --no-sandbox "*) exit 0;; esac\n'
                           'echo "No usable sandbox! ... you can try using --no-sandbox." >&2\nexit 134\n' if blocked else ""))
            os.chmod(chrome, 0o755)
            self.driver._sandboxless.cache_clear()
            self.answer()
            with open(os.path.join(self.tmp, "seen.json")) as f:
                env = json.load(f)["env"]
            if blocked:
                subprocess.run([env["SE_BROWSER_PATH"], "--version"], check=True)
                with open(said) as f:
                    self.assertEqual(f.read().splitlines()[-1], "--no-sandbox --version")
            else:
                self.assertNotIn("SE_BROWSER_PATH", env)

    def test_a_run_py_that_never_reached_its_first_step_is_no_score(self):
        self.run_py([{"role": "system", "content": "s"}],
                    log="INFO - Iter: 0\nERROR - Driver error when adding set-of-mark.\nERROR - net::ERR_NAME_NOT_RESOLVED\n")
        with self.assertRaisesRegex(self.driver.EnvironmentSetupError, "ERR_NAME_NOT_RESOLVED"):
            self.answer()

    def test_a_model_call_that_failed_at_the_first_step_is_left_to_the_relays_record(self):
        # run.py breaks on a failed call with the user message written: the relay's record says why, not the driver
        self.run_py([{"role": "system", "content": "s"}, {"role": "user", "content": "u"}],
                    log="INFO - Error occurred, retrying. Error type: AuthenticationError\n")
        self.assertEqual(self.answer()["answer"], "")

    def test_a_run_py_past_its_deadline_is_the_agents_time_out(self):
        self.write("run.py", "import time\ntime.sleep(60)\n")
        with self.assertRaisesRegex(self.driver.AgentTimeoutError, "time ran out"):   # a kind Nullius never retries
            self.answer(self.driver.MARGIN_SECONDS + 2)


class Judge(Case):
    def test_a_judge_out_of_time_is_the_judges_failure_with_its_log(self):
        self.write("evaluation/auto_eval.py", """
            import time
            from types import SimpleNamespace
            OpenAI = lambda **k: SimpleNamespace()
            def auto_eval_by_gpt4v(process_dir, openai_client, api_model, img_num):
                print('Calling gpt4v API to get the auto evaluation......', flush=True)
                print('Error code: 429 - rate limited', flush=True)
                time.sleep(60)
            """)
        task_dir = os.path.join(self.dir, "results", "t", "taskArXiv--0")
        os.makedirs(task_dir)
        with open(os.path.join(task_dir, "interact_messages.json"), "w") as f:
            json.dump([{"role": "system", "content": "s"}, {"role": "assistant", "content": "Action: ANSWER; 42"}], f)
        judge = {"model": "j", "base_url": "http://127.0.0.1:9/u1-judge/v1", "key": "relay-word"}
        t0 = time.monotonic()
        with mock.patch.dict(os.environ, NULLIUS_DATASET=self.dataset):
            with self.assertRaisesRegex(self.driver.VerifierTimeoutError, "429 - rate limited"):
                self.driver.score(unit="ArXiv--0", dir=self.dir, setup="original", judge=judge,
                                  deadline=time.time() + self.driver.MARGIN_SECONDS + 2)
        self.assertLess(time.monotonic() - t0, 45)


class Group(Case):
    def spawn(self):
        child = os.path.join(self.tmp, "child")
        argv = [sys.executable, "-c", SPAWN, child]
        return argv, child

    def child_pid(self, child):
        for _ in range(200):
            if os.path.exists(child):
                with open(child) as f:
                    pid = f.read()
                if pid:
                    return int(pid)
            time.sleep(0.05)
        self.fail("the runner started no child")

    def test_a_stopped_run_leaves_no_process_of_its_group(self):
        argv, child = self.spawn()
        pids = []
        stopper = threading.Thread(target=lambda: (pids.append(self.child_pid(child)), self.driver.CLOSED.set()))
        stopper.start()
        with self.assertRaises(self.driver.CancelledError):
            self.driver._run(argv, self.dir, dict(os.environ), time.monotonic() + 60, os.path.join(self.dir, "run.log"))
        stopper.join()
        self.assertTrue(gone(pids[0]))

    def test_a_run_out_of_time_leaves_no_process_of_its_group(self):
        argv, child = self.spawn()
        pids = []
        watcher = threading.Thread(target=lambda: pids.append(self.child_pid(child)))
        watcher.start()
        with self.assertRaisesRegex(self.driver.EnvironmentSetupError, "time ran out"):
            self.driver._run(argv, self.dir, dict(os.environ), time.monotonic() + 3, os.path.join(self.dir, "run.log"))
        watcher.join()
        self.assertTrue(gone(pids[0]))


if __name__ == "__main__":
    unittest.main()
