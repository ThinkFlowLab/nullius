import asyncio
import io
import json
import os
import plistlib
import subprocess
import sys
import tempfile
import time
import unittest
from importlib import import_module
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from nullius.catalogue.benchmarks.realtimebench import desktop, driver
from nullius.standard.runner import payload


class Results(unittest.TestCase):
    def test_driver_loads_from_standalone_runner_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            _, snapshot = payload.build(root, catalogue=str(Path(root) / "empty"))
            app = Path(snapshot) / "app"
            command = [sys.executable, "-c", "from nullius.catalogue.benchmarks.realtimebench import driver"]
            result = subprocess.run(command, cwd=root, env={"PYTHONPATH": str(app)},
                                    capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_missing_app_guidance_applies_to_both_benchmarks(self) -> None:
        with patch.object(desktop.native, "login_home", return_value=Path("/empty")), patch.object(
            Path, "is_dir", return_value=False
        ), self.assertRaisesRegex(RuntimeError, "Install openSkydive in Applications"):
            desktop.native.bundle()

    def test_cost_requires_complete_billing(self) -> None:
        self.assertIsNone(desktop.cost([]))
        calls = [{"cost_usd": 0.02}, {"cost_usd": 0.05}]
        self.assertAlmostEqual(desktop.cost(calls), 0.07)
        self.assertIsNone(desktop.cost([*calls, {}]))
        self.assertEqual(desktop.cost([{"cost_usd": 0}]), 0)

    def test_site_grade_is_independent_of_agent_completion(self) -> None:
        for resolved in (True, False):
            record = {"evaluation": {"resolved": resolved}, "outcome": "done"}
            result = driver.score("trial", json.dumps(record))
            self.assertEqual(result, dict(reward=float(resolved), passed=resolved, detail=record))
        for bad in ({}, {"resolved": "false"}):
            with self.assertRaises(ValueError):
                driver.score("trial", json.dumps({"evaluation": bad}))

    def test_single_guest_browser(self) -> None:
        with patch.object(desktop.native, "login_home", return_value=Path("/guest")):
            latest = Path("/chromium-1223/Google Chrome for Testing")
            for builds in ([latest], [latest, Path("/chromium-1222"), Path("/chromium-1221")]):
                with patch.object(Path, "glob", return_value=builds):
                    self.assertEqual(desktop.browser(), latest)
            with patch.object(Path, "glob", return_value=[]):
                with self.assertRaises(FileNotFoundError):
                    desktop.browser()

    def test_isolated_chrome_settings(self) -> None:
        with patch.object(desktop.native, "login_home", return_value=Path("/login")), patch.dict(os.environ, OPENROUTER_API_KEY="secret", OPENSKYDIVE_MODEL="other"):
            env = desktop.environment(Path("/tmp/example"), "url", "relay-token")
        self.assertEqual(env["HOME"], "/login")
        self.assertEqual(env["OPENROUTER_API_KEY"], "relay-token")
        self.assertEqual(env["OPENSKYDIVE_HOME"], "/tmp/example")
        self.assertEqual(env["OPENSKYDIVE_GATEWAY_URL"], "url")
        self.assertNotIn("OPENSKYDIVE_MODEL", env)
        self.assertNotIn("secret", env.values())


@unittest.skipUnless(os.environ.get("NULLIUS_UPSTREAM"), "requires the pinned Realtime-Bench checkout")
class Web(unittest.TestCase):
    def test_private_tasks_and_unanswered_grades(self) -> None:
        tasks = driver.units("web")["units"]
        self.assertEqual(len(set(tasks)), 10)
        for task in tasks:
            self.assertIn("Start task", driver.setup(task)["prompt"])
            self.assertFalse(driver.score(task, "")["passed"])
        with self.assertRaises(KeyError):
            driver.setup("../other")

    def test_private_clock_and_verifier(self) -> None:
        task = driver.units("web")["units"][0]
        trial = driver.episode_module().reset(task)
        client = trial.client
        self.assertIn(b"Start task", client.get("/start").data)
        self.assertFalse(trial.started.is_set())
        self.assertEqual(client.get(trial.path).status_code, 200)
        self.assertTrue(trial.started.is_set())
        self.assertFalse(trial.grade()["resolved"])


class Unattended(unittest.TestCase):
    @unittest.skipUnless(os.name == "posix", "macOS desktop launcher")
    def test_waits_for_last_helper_write_after_parent_exit(self) -> None:
        helper = """
import os
import sys
import time
from pathlib import Path

if not os.fork():
    time.sleep(0.15)
    Path(sys.argv[1]).write_text("closed")
"""
        with tempfile.TemporaryDirectory() as folder:
            marker = Path(folder) / "finished"
            with desktop.process([sys.executable, "-c", helper, str(marker)], {}) as child:
                self.assertEqual(child.wait(timeout=3), 0)
            self.assertTrue(marker.exists())

    def test_guest_session_needs_no_click_confirmation(self) -> None:
        settings = desktop.settings("m")
        self.assertTrue(settings["privateMode"])
        self.assertEqual(settings["privateApp"], "Google Chrome for Testing")
        for key in ("confirmRisky", "confirmAll", "micOn", "keepHistory", "checkUpdates"):
            self.assertFalse(settings[key])
        for key in ("mcpEnabled", "setupDone", "setupSeen"):
            self.assertTrue(settings[key])
        self.assertEqual(settings["model"], {"provider": "openrouter", "model": "m"})

    def test_require_the_release_with_mac_app_detection(self) -> None:
        with tempfile.TemporaryDirectory() as root, patch.object(desktop.sys, "platform", "darwin"):
            info = Path(root) / "Info.plist"
            with patch.object(desktop.native, "bundle", return_value=Path(root)), patch.object(
                desktop.native, "permissions"
            ), patch.object(desktop.subprocess, "run") as run:
                run.return_value.returncode = 1
                info.write_bytes(plistlib.dumps({"CFBundleShortVersionString": "0.3.3"}))
                with self.assertRaisesRegex(RuntimeError, "0.3.4"):
                    desktop.check()
                info.write_bytes(plistlib.dumps({"CFBundleShortVersionString": "0.3.4"}))
                self.assertEqual(desktop.check(), Path(root))
                run.return_value.returncode = 0
                with self.assertRaisesRegex(RuntimeError, "Quit"):
                    desktop.check()

@unittest.skipUnless(os.environ.get("NULLIUS_UPSTREAM"), "requires the pinned Realtime-Bench checkout")
class Episodes(unittest.TestCase):
    def test_scoring_waits_for_terminal_result(self) -> None:
        trial = driver.episode_module().reset(driver.units("web")["units"][0])
        trial.client.get(trial.path)
        with patch.object(trial, "phase", side_effect=["active", "expired"]) as phase:
            self.assertFalse(trial.finish()["resolved"])
            self.assertEqual(phase.call_count, 2)

    def test_unknown_task_and_stale_evaluation(self) -> None:
        with self.assertRaises(KeyError):
            driver.units("games")
        trial = driver.episode_module().reset(driver.units("web")["units"][0])
        trial.reset["generation"] += 1
        with self.assertRaisesRegex(RuntimeError, "409"):
            trial.grade()

    def test_scoring_stops_at_the_task_deadline(self) -> None:
        trial = driver.episode_module().reset(driver.units("web")["units"][0])
        trial.client.get(trial.path)
        with patch.object(driver.episode_module().time, "monotonic", return_value=trial.origin + 300), patch.object(
            trial, "phase", return_value="active"
        ) as phase:
            self.assertFalse(trial.finish()["resolved"])
            phase.assert_called_once()

    def test_browser_activity_and_first_open(self) -> None:
        trial = driver.episode_module().reset(driver.units("web")["units"][0])
        client = trial.client
        self.assertFalse(trial.loaded.is_set())
        client.get("/start")
        self.assertTrue(trial.loaded.is_set())
        client.get(trial.path)
        origin = trial.origin
        client.get(trial.path)
        self.assertEqual(trial.origin, origin)
        self.assertEqual(trial.phase(), "active")
        self.assertEqual(trial.actions, [])
        with patch.object(driver.episode_module().time, "monotonic", return_value=origin + 2):
            client.post(f"/api/{trial.unit}/action", json={})
        self.assertEqual(trial.actions, [2])
        trial.actions = [0] * 1000
        client.post(f"/api/{trial.unit}/action", json={})
        self.assertEqual(len(trial.actions), 1000)
        trial.reset["episode"] = "stale"
        with self.assertRaisesRegex(RuntimeError, "409"):
            trial.phase()


class Hosting(unittest.TestCase):
    def test_existing_testing_browser_blocks_only_private_trials(self) -> None:
        with patch.object(desktop.sys, "platform", "darwin"), patch.object(
            desktop.subprocess, "run"
        ) as check, patch.object(desktop, "application") as launch:
            for status in (0, 2):
                check.return_value.returncode = status
                with self.assertRaisesRegex(RuntimeError, "Chrome for Testing"):
                    driver.answer("t", "m", "u", "k")
            launch.assert_not_called()
            self.assertIn(desktop.CHROME, check.call_args.args[0][-1])
            check.return_value.returncode = 1
            desktop.require_closed_browser()

    def test_agent_errors_and_cancellation_end_the_trial_without_a_score(self) -> None:
        with patch.object(desktop, "run") as run:
            trial = Mock(task_seconds=300)
            trial.ended.return_value = False
            for started in (True, False):
                trial.started.is_set.return_value = started
                for phase in ("failed", "lost", "idle"):
                    run.return_value = {"outcome": phase, "failure": "provider interrupted"}
                    with self.assertRaisesRegex(driver.CauseUnknownError, "provider interrupted"):
                        driver.operate(trial, (Path("bridge"), Path("mcp.json")), "task")
                run.return_value = {"outcome": "stopped"}
                with self.assertRaises(driver.CancelledError):
                    driver.operate(trial, (Path("bridge"), Path("mcp.json")), "task")
            trial.finish.assert_not_called()
            trial.started.is_set.return_value = True
            trial.phase.return_value = "resolved"
            trial.grade.return_value = {"resolved": True}
            run.return_value = {"outcome": "lost", "failure": "connection lost"}
            record = driver.operate(trial, (Path("bridge"), Path("mcp.json")), "task")
            self.assertTrue(record["evaluation"]["resolved"])
            self.assertEqual(record["failure"], "connection lost")

    def test_slow_start_leaves_time_for_the_task_and_shutdown(self) -> None:
        with tempfile.TemporaryDirectory() as root, patch.object(driver, "time") as clock:
            location = Path(root) / "mcp.json"
            trial = Mock(task_seconds=300)
            trial.started.is_set.return_value = False
            clock.monotonic.side_effect = [1, 62]
            with patch.object(desktop, "run", self.working_until_stop), self.assertRaises(driver.AgentTimeoutError):
                driver.operate(trial, (Path("bridge"), location), "task")
            self.assertTrue(location.with_suffix(".stop").exists())
            trial.grade.assert_not_called()

    def working_until_stop(self, link: tuple[Path, Path], prompt: str) -> dict:
        stop = link[1].with_suffix(".stop")
        for _ in range(300):
            if stop.exists():
                return {"outcome": "site_ended"}
            time.sleep(0.01)
        self.fail("Agent never received the stop request")

    def test_site_ends_a_working_agent_before_scoring(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            location = Path(root) / "mcp.json"
            trial = Mock(task_seconds=300)
            trial.started.is_set.return_value = True
            trial.ended.side_effect = [False, True]
            trial.grade.return_value = {"resolved": True}

            with patch.object(desktop, "run", self.working_until_stop):
                record = driver.operate(trial, (Path("bridge"), location), "task")
            self.assertEqual(record, {"outcome": "site_ended", "evaluation": {"resolved": True}})
            trial.finish.assert_not_called()

    def test_interrupted_relay_shutdown_leaves_cost_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, OPENROUTER_API_KEY="test-key"):
            prompt = Path(root) / "prompt.txt"
            prompt.write_text("official prompt")
            with patch.object(desktop.relay, "Relay") as relay, patch.object(desktop, "application"), patch.object(
                desktop, "run", side_effect=KeyboardInterrupt
            ):
                relay.return_value.start.return_value.stop.side_effect = SystemExit
                with self.assertRaises(SystemExit):
                    desktop.hosted(prompt, "test-model")
                self.assertEqual(json.loads((Path(root) / "billing.json").read_text()),
                                 {"model": "test-model", "calls": None, "usd": None})

    def test_relay_record_survives_interrupt(self) -> None:
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, OPENROUTER_API_KEY="test-key"):
            prompt = Path(root) / "prompt.txt"
            prompt.write_text("official prompt")
            with patch.object(desktop.relay, "Relay") as relay, patch.object(desktop, "application"), patch.object(
                desktop, "run", side_effect=KeyboardInterrupt
            ) as start:
                proxy = relay.return_value.start.return_value
                proxy.calls.return_value = [{"cost_usd": 0.12}]
                with self.assertRaises(KeyboardInterrupt):
                    desktop.hosted(prompt, "test-model")
                self.assertEqual(start.call_args.args[1], "official prompt")
                self.assertNotIn("OPENROUTER_API_KEY", os.environ)
                proxy.stop.assert_called_once()
                self.assertEqual(json.loads((Path(root) / "billing.json").read_text()),
                                 {"model": "test-model", "calls": 1, "usd": 0.12})

    def test_explicit_release_and_bridge(self) -> None:
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, REALTIME_OSD_APP=root):
            contents = Path(root) / "Contents"
            contents.mkdir()
            (contents / "Info.plist").write_bytes(plistlib.dumps({"CFBundleShortVersionString": "0.3.4"}))
            with patch.object(desktop.sys, "platform", "darwin"), patch.object(desktop.native, "permissions"), patch.object(
                desktop.native, "login_home", return_value=Path(root)
            ), patch.object(desktop.native, "fcntl", MagicMock(), create=True), patch.object(
                desktop.native, "endpoint", side_effect=lambda app, path: path
            ), patch.object(desktop, "process") as process, patch.object(desktop.subprocess, "run") as call:
                call.return_value.returncode = 1
                with desktop.application("m", "u", "k") as link:
                    bridge, location = link
                    home = location.parent
                    self.assertEqual(bridge, contents / "Resources/bridge")
                    self.assertEqual(location, home / "mcp.json")
                    self.assertEqual(json.loads((home / "settings.json").read_text()), desktop.settings("m"))
                    self.assertEqual(process.call_args.args[0], [str(contents / "MacOS/openskydive")])
                    call.return_value.stdout = '{"outcome":"done"}'
                    self.assertEqual(desktop.run(link, "request"), {"outcome": "done"})
                    self.assertTrue(call.call_args.kwargs["text"])
                    self.assertTrue(call.call_args.kwargs["check"])
                    self.assertEqual(call.call_args.kwargs["input"], "request")
                self.assertFalse(home.exists())

    def test_single_guest_trial_timing_and_load_errors(self) -> None:
        with patch.object(driver, "episode_module") as module, patch.object(desktop, "application"), patch.object(
            desktop, "require_closed_browser"
        ), patch.object(
            desktop, "browser"
        ), patch.object(desktop.native, "login_home", return_value=Path("/guest")), patch.object(
            desktop, "process"
        ) as process, patch.object(desktop, "run", return_value={"outcome": "done"}) as run, patch.object(
            driver, "time"
        ) as clock:
            trial = module.return_value.session.return_value.__enter__.return_value
            trial.task_seconds = 300
            trial.origin = 10
            trial.actions = [1]
            trial.finish.return_value = {"resolved": True}
            trial.loaded.wait.return_value = False
            with self.assertRaisesRegex(RuntimeError, "did not load"):
                driver.answer("t", "m", "u", "k")
            run.assert_not_called()
            self.assertIn("--guest", process.call_args.args[0])
            self.assertEqual(process.call_args.args[1]["HOME"], "/guest")
            trial.loaded.wait.return_value = True
            trial.started.is_set.return_value = False
            with self.assertRaisesRegex(RuntimeError, "did not start"):
                driver.answer("t", "m", "u", "k")
            trial.started.is_set.return_value = True
            clock.monotonic.side_effect = [8, 8, 25]
            result = json.loads(driver.answer("t", "m", "u", "k")["answer"])
            self.assertEqual((result["startup"], result["seconds"]), (2, 15))

    def test_pause_stops_without_answering_a_confirmation(self) -> None:
        agent = AsyncMock()
        agent.run_task.return_value = {"phase": "working"}
        agent.task_status.side_effect = [{"phase": "working", "steps": ["read"]},
                                         {"phase": "waiting_for_user", "steps": ["read", "click"]}]
        remote = Mock(RemoteControl=Mock(return_value=agent))
        with patch.dict(sys.modules, {"openskydive_bridge.app_link": Mock(), "openskydive_bridge.remote_control": remote}):
            control = import_module("nullius.catalogue.benchmarks.realtimebench.control")
            with patch.object(control, "time") as clock, patch.object(sys, "stdout", new_callable=io.StringIO) as out:
                clock.monotonic.side_effect = [1, 3, 5]
                asyncio.run(control.submit(Path("mcp.json"), "task"))
                self.assertEqual(json.loads(out.getvalue())["steps"], [2, 4])
                agent.run_task.assert_awaited_once_with("task", "act", wait=False)
                agent.stop.assert_awaited_once()
                agent.close.assert_awaited_once()

    def test_site_stop_is_distinct_from_a_user_stop(self) -> None:
        agent = AsyncMock()
        agent.run_task.return_value = {"phase": "working", "steps": []}
        agent.task_status.return_value = {"phase": "working", "steps": ["read"]}
        agent.stop.return_value = {"phase": "stopped"}
        remote = Mock(RemoteControl=Mock(return_value=agent))
        with tempfile.TemporaryDirectory() as root, patch.dict(
            sys.modules, {"openskydive_bridge.app_link": Mock(), "openskydive_bridge.remote_control": remote}
        ), patch.object(sys, "stdout", new_callable=io.StringIO) as out:
            control = import_module("nullius.catalogue.benchmarks.realtimebench.control")
            location = Path(root) / "mcp.json"
            location.with_suffix(".stop").touch()
            asyncio.run(asyncio.wait_for(control.submit(location, "task"), 2))
            self.assertEqual(json.loads(out.getvalue())["outcome"], "site_ended")
            agent.stop.assert_awaited_once()
            agent.close.assert_awaited_once()
            agent.stop.return_value = {"phase": "working"}
            with self.assertRaisesRegex(RuntimeError, "still working"):
                asyncio.run(asyncio.wait_for(control.submit(location, "task"), 2))

    @unittest.skipUnless(os.environ.get("NULLIUS_UPSTREAM"), "requires the pinned Realtime-Bench checkout")
    def test_pilot_uses_ephemeral_loopback_port_and_closes_it(self) -> None:
        module = driver.episode_module()
        task = driver.units("web")["units"][0]
        with patch.object(module, "make_server") as listen:
            server = listen.return_value.__enter__.return_value
            server.server_port = 8123
            with module.session(task) as current:
                self.assertEqual(listen.call_args.args[:2], ("127.0.0.1", 0))
                self.assertEqual(current.url, "http://127.0.0.1:8123/start")
            server.shutdown.assert_called_once()
