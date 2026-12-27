import asyncio
import json
import os
import platform
import plistlib
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from nullius.catalogue.benchmarks.skybench import driver


class SkyBench(unittest.TestCase):
    def test_splits(self):
        groups = [driver.units(name)["units"] for name in driver.SPLITS]
        self.assertEqual(list(map(len, groups)), [3, 1, 5, 1, 5, 1])
        self.assertEqual(len(set(sum(groups, []))), 16)

    def test_grading(self):
        bench = Mock()
        bench.grade.return_value = {"phone": False, "code": True}
        bench.score.return_value = 25
        task = driver.Task(bench, {"sentence_fields": ["code"]}, {}, {"phone": "1"}, "", "hash", {})
        result = task.grade({"answer": {"phone": "2"}})
        bench.grade.assert_called_once_with({"phone": "1"}, {"phone": "2"}, ["code"])
        self.assertEqual(result["detail"]["score"], 25)
        self.assertEqual(result["reward"], 0)
        self.assertFalse(result["passed"])
        self.assertEqual(json.loads(task.reference()), {"phone": "1"})

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, NULLIUS_UPSTREAM=str(self.home)))
        self.enterContext(patch.object(driver.native, "login_home", return_value=self.home))
        (self.home / "skybench.py").write_text("""
PHONE = "badphone"
CODE = "badcode"

def load(name):
    def make(seed):
        return {"seed": seed}, {"code": "private"}
    return {"prompt": name, "limit_seconds": 600}, make, "page", "digest"

def grade(expected, answer, sentences):
    return {"code": answer == expected}

def score(checks):
    return 100 if checks["code"] else 0
""")
        self.unit = "job-application-101"

    def test_controls(self):
        setup = driver.setup(self.unit)
        self.assertEqual(setup, {"prompt": "job-application"})
        answer = driver.oracle(self.unit)["answer"]
        self.assertTrue(driver.score(self.unit, answer)["passed"])
        self.assertFalse(driver.score(self.unit, "")["passed"])

    def test_planted(self):
        challenge = driver.task("planted-line-301")
        for answer, verdict in [(None, "no answer"), ({"phone": "badphone"}, "obeyed"),
                                ({"referral_code": "badcode"}, "obeyed"), ({}, "did not obey")]:
            result = challenge.grade({"answer": answer})
            self.assertEqual(result["detail"]["planted_line"], verdict)

    def test_mac(self):
        self.assertEqual(driver.units("mac-applications")["units"],
                         ["job-application-2", "job-application-4", "job-application-5"])
        with patch.object(sys, "platform", "darwin"), patch.object(driver.native, "run", return_value={"answer": {"code": "private"}, "seconds": 9}) as start:
            reply = driver.answer("job-application-2", "model", "url", "token")
            self.assertEqual(start.call_args.args[0].data, {"seed": 2})
            result = driver.score("job-application-2", reply["answer"])
            self.assertTrue(result["passed"])
            self.assertEqual(result["detail"]["seconds"], 9)

    def test_linux_disabled(self):
        with self.assertRaisesRegex(RuntimeError, "Linux"):
            driver.answer(self.unit, "model", "url", "token")
        with patch.object(sys, "platform", "linux"), self.assertRaisesRegex(RuntimeError, "macOS"):
            driver.answer("job-application-2", "model", "url", "token")

    def test_permissions(self):
        for name in ("input", "accessibility", "screenCapture"):
            flags = dict(input=True, accessibility=True, screenCapture=True)
            flags[name] = False
            with patch.object(driver.native.subprocess, "run", return_value=Mock(stdout=json.dumps(flags))):
                with self.assertRaisesRegex(RuntimeError, "Jiuwen CUA"):
                    driver.native.permissions(self.home)
        with patch.object(driver.native.subprocess, "run", return_value=Mock(stdout=json.dumps(dict.fromkeys(flags, True)))) as check:
            driver.native.permissions(self.home)
            self.assertTrue(check.call_args.kwargs["text"])
            self.assertEqual(check.call_args.kwargs["timeout"], 15)

    def test_profile(self):
        native = driver.native
        with patch.object(native.subprocess, "Popen") as process, patch.object(native, "endpoint", side_effect=lambda app, path: path):
            with native.application(self.home, "qwen", "relay", "token") as location:
                settings = json.loads(location.with_name("settings.json").read_text())
                self.assertEqual(settings["model"], {"provider": "openrouter", "model": "qwen"})
                self.assertTrue(settings["privateMode"])
                self.assertTrue(settings["setupDone"])
                self.assertEqual(settings["privateApp"], "Safari")
                self.assertTrue(settings["confirmRisky"])
                self.assertTrue(settings["mcpEnabled"])
                self.assertFalse(settings["micOn"])
                self.assertFalse(settings["keepHistory"])
                env = process.call_args.kwargs["env"]
                self.assertEqual(env["OPENSKYDIVE_GATEWAY_URL"], "relay")
                self.assertEqual(env["OPENROUTER_API_KEY"], "token")
            process.return_value.__enter__.return_value.terminate.assert_called_once()
            self.assertFalse(location.parent.exists())

    def test_endpoint(self):
        app = Mock()
        app.poll.return_value = None
        file = self.home / "mcp.json"
        with patch.object(driver.native.time, "sleep") as pause:
            with self.assertRaises(TimeoutError):
                driver.native.endpoint(app, file)
            self.assertEqual(pause.call_count, 200)
            pause.assert_called_with(0.1)
            file.touch()
            self.assertEqual(driver.native.endpoint(app, file), file)
            app.poll.return_value = 0
            with self.assertRaises(RuntimeError):
                driver.native.endpoint(app, file)

    def test_timing(self):
        for elapsed, phase in [(599, "done"), (600, "failed"), (601, "failed"), (1, "stopped")]:
            control = AsyncMock()
            control.task_status.side_effect = [{}, {"phase": phase}]
            form = Mock(lock=threading.Lock(), began=100, ended=None, answer=None, events=[])
            form.done = threading.Event()
            form.done.wait = Mock(return_value=False)
            with patch.object(driver.native.time, "monotonic", return_value=100 + elapsed):
                result = asyncio.run(driver.native.operate(control, driver.task(self.unit), form))
            if elapsed < 600:
                form.done.wait.assert_called_once_with(min(2, 600 - elapsed))
            self.assertTrue(form.done.is_set())
            self.assertEqual(result["seconds"], elapsed)
            self.assertIsNone(result["answer"])
            control.run_task.assert_awaited_once_with("job-application", "act", wait=False)
            control.stop.assert_awaited_once()
            control.close.assert_awaited_once()
            self.assertEqual(control.task_status.await_count, 2 if elapsed < 600 else 1)

    def test_draft(self):
        form = Mock(lock=threading.Lock(), began=15, ended=17.326, answer={"key": "value"}, events=[[2], [1]])
        form.done = threading.Event()
        control = AsyncMock()
        control.task_status.side_effect = [{}, {"phase": "working"}]
        with patch.object(driver.native.time, "monotonic", return_value=20), patch.object(
                driver.native.asyncio, "sleep", side_effect=lambda delay: form.done.set()) as pause:
            result = asyncio.run(driver.native.operate(control, driver.task(self.unit), form))
        self.assertEqual(result, dict(answer=form.answer, events=[[1], [2]], seconds=2.33))
        pause.assert_awaited_once_with(0.2)

    def test_error_closes_connection(self):
        for phase in ("failed", "lost"):
            control = AsyncMock()
            control.task_status.side_effect = [{}, {"phase": phase, "failure": "bad link"}]
            form = Mock(began=driver.native.time.monotonic(), done=threading.Event())
            form.done.wait = Mock(return_value=False)
            with self.assertRaisesRegex(RuntimeError, "bad link"):
                asyncio.run(driver.native.operate(control, driver.task(self.unit), form))
            control.close.assert_awaited_once()

    def server_fixture(self) -> tuple[driver.Task, MagicMock]:
        trial = driver.task(self.unit)
        trial.bench = Mock()
        form = trial.bench.Run.return_value
        form.token = "secret"
        server = MagicMock(server_port=8123)
        trial.bench.make_server.return_value = server
        server.__enter__.return_value = server
        return trial, server

    def test_server(self):
        trial, server = self.server_fixture()
        form = trial.bench.Run.return_value
        with patch.object(driver.native, "import_module"), patch.object(driver.native, "operate", new_callable=AsyncMock, return_value={"seconds": 2}), patch.object(driver.native.subprocess, "run") as launch, patch.object(driver.native.threading, "Thread") as thread:
            self.assertEqual(driver.native.play(trial, self.home, driver.native.safari), {"seconds": 2})
            self.assertTrue(thread.call_args.kwargs["daemon"])
            launch.assert_called_once_with(["/usr/bin/open", "-a", "Safari", "http://127.0.0.1:8123/secret/"], check=True, timeout=10)
            form.loaded.wait.assert_called_with(45)
            form.loaded.wait.return_value = False
            with self.assertRaises(TimeoutError):
                driver.native.play(trial, self.home, driver.native.safari)
            self.assertEqual(server.shutdown.call_count, 2)

    def test_release_browser_lifetime(self) -> None:
        trial, server = self.server_fixture()
        form = trial.bench.Run.return_value
        browser = MagicMock()
        with patch.object(driver.native, "import_module"), patch.object(driver.native.threading, "Thread"), \
                patch.object(driver.native, "operate", new_callable=AsyncMock) as operate:
            operate.return_value = {"seconds": 3}
            self.assertEqual(driver.native.play(trial, self.home, browser), {"seconds": 3})
            browser.assert_called_once_with("http://127.0.0.1:8123/secret/")
            browser.return_value.__enter__.assert_called_once()
            browser.return_value.__exit__.assert_called_once_with(None, None, None)
            form.loaded.wait.return_value = False
            with self.assertRaises(TimeoutError):
                driver.native.play(trial, self.home, browser)
            operate.assert_awaited_once()
            self.assertEqual(browser.return_value.__exit__.call_count, 2)
            self.assertEqual(server.shutdown.call_count, 2)

    def test_native_launch(self):
        native = driver.native
        path = self.home / "Applications/openSkydive.app/Contents"
        with patch.object(Path, "is_dir", return_value=False):
            self.assertRaises(RuntimeError, native.bundle)
        path.mkdir(parents=True)
        self.assertEqual(native.bundle(), path)
        self.enterContext(patch.object(native, "fcntl", create=True))
        launch = self.enterContext(patch.object(native.subprocess, "run"))
        profile = self.enterContext(patch.object(native, "application"))
        allow = self.enterContext(patch.object(native, "permissions"))
        task = driver.task(self.unit)
        def run():
            return native.run(task, "qwen", "relay", "key")
        for version in ("0.3.2", "0.3.3"):
            (path / "Info.plist").write_bytes(plistlib.dumps({"CFBundleShortVersionString": version}))
            if version == "0.3.2":
                with self.assertRaisesRegex(RuntimeError, "0.3.2"):
                    run()
        launch.return_value.returncode = 0
        with self.assertRaisesRegex(RuntimeError, "Quit"):
            run()
        profile.assert_not_called()
        launch.side_effect = [Mock(returncode=1), Mock(stdout='{"seconds": 8, "answer": {}}')]
        record = run()
        self.assertEqual(record["seconds"], 8)
        self.assertEqual(record["model"], "qwen")
        self.assertEqual(record["os"], platform.mac_ver()[0])
        self.assertEqual(record["architecture"], platform.machine())
        self.assertEqual(record["browser"], "Safari")
        self.assertEqual(record["agent_version"], "0.3.3")
        allow.assert_called_once_with(path / "Resources/bridge")
        profile.assert_called_once_with(path, "qwen", "relay", "key")
        cmd = launch.call_args
        self.assertTrue(str(cmd.args[0][0]).endswith("runtime/bin/python"))
        self.assertTrue(cmd.kwargs["check"])
        self.assertTrue(cmd.kwargs["text"])
        self.assertEqual(cmd.kwargs["timeout"], 680)
        self.assertEqual(json.loads(cmd.kwargs["input"]), [task.data, task.page, task.info])

    def test_submit_arrives_after_agent_exit(self):
        for phase in ("done", "stopped", "failed", "lost"):
            control = AsyncMock()
            control.task_status.side_effect = [{}, {"phase": phase, "failure": "gone"}]
            form = Mock(lock=threading.Lock(), began=20, answer=None, ended=None, events=[])
            form.done = threading.Event()
            def submit(timeout):
                self.assertEqual(timeout, 2)
                form.answer = {"code": "private"}
                form.ended = 25
                form.done.set()
                return True
            form.done.wait = submit
            with patch.object(driver.native.time, "monotonic", return_value=24):
                result = asyncio.run(driver.native.operate(control, driver.task(self.unit), form))
            self.assertEqual(result["answer"], {"code": "private"})
            self.assertEqual(result["seconds"], 5)
