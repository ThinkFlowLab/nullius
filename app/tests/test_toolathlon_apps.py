"""Toolathlon's local apps: started from a fresh copy with the upstream's environment, held by every driver that
uses them, stopped by the last one only; a task never runs beside itself or its task_conflict.json group.

The apps' setup.sh scripts are stand-ins that log their arguments and a variable of the environment they got, and
mark their app up or down. Docker is never called and no holder process is started.
"""
import fcntl
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[1] / "nullius" / "catalogue" / "benchmarks" / "toolathlon"
SCRIPT = """echo "$APP $* $MARK" >> "$CALLS"
case "$1" in start) [ "$FAIL" = "$APP" ] && exit 1; touch "$FLAGS/$APP" ;; stop) rm -f "$FLAGS/$APP" ;; esac
"""


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ToolathlonAppsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.up, self.flags, self.calls, self.logs, base = (root / n for n in ("up", "flags", "calls", "logs", "base"))
        self.apps = load("toolathlon_apps", HERE / "apps.py")
        for app in self.apps.ARGS:
            script = self.up / "deployment" / app / "scripts" / "setup.sh"
            script.parent.mkdir(parents=True)
            script.write_text(f"APP={app}\n{SCRIPT}")
        for folder in (self.up / "configs", self.up / "tasks" / "finalpool", self.flags, self.logs):
            folder.mkdir(parents=True)
        for name in ("global_configs", "token_key_session"):
            (self.up / "configs" / f"{name}_example.py").write_text("")
        (self.up / "tasks" / "finalpool" / "task_conflict.json").write_text(
            json.dumps({"conflict_groups": [["canvas-submit-late-work", "canvas-do-quiz"]]}))
        self.env = {"PATH": os.environ["PATH"], "FLAGS": str(self.flags), "CALLS": str(self.calls), "MARK": "upstream-env"}
        p = patch.multiple(self.apps, BASE=str(base), COPY=str(base / "upstream"), TOOLS={a: () for a in self.apps.ARGS},
                           HOLDER={"p": SimpleNamespace(poll=lambda: None)},           # a holder runs: none started
                           ready=lambda app: (self.flags / app).exists(),
                           _wipe=lambda path, image: shutil.rmtree(path, ignore_errors=True))
        p.start()
        self.addCleanup(p.stop)

    def logged(self):
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def test_the_last_holder_stops_the_apps_with_the_upstreams_environment(self):
        start = lambda apps, **env: self.apps.start(apps, str(self.up), {**self.env, **env}, "image", str(self.logs))
        with self.assertRaisesRegex(RuntimeError, "poste's setup.sh exited 1"):
            start(["poste"], FAIL="poste")
        start(["canvas"])                                     # none runs: the failed one stopped, a fresh copy
        start(["canvas", "woocommerce"])                      # canvas runs: woocommerce beside it
        self.assertEqual(self.logged(), ["poste start true upstream-env", "poste stop true upstream-env",
                                         "canvas start upstream-env", "woocommerce start 81 20 upstream-env"])
        self.assertFalse(os.path.exists(os.path.join(self.apps.COPY, "tasks")))
        first, last = self.apps.lock("users"), self.apps.lock("users")
        for fd in (first, last):
            fcntl.flock(fd, fcntl.LOCK_SH)
        with patch.object(sys, "stdin", SimpleNamespace(buffer=io.BytesIO())), patch.dict(os.environ, self.env):
            self.apps.hold(first, "image")                    # another driver holds them still
            self.assertEqual(len(self.logged()), 4)
            os.close(first)
            self.apps.hold(last, "image")
        os.close(last)
        self.assertEqual(self.logged()[4:], ["canvas stop upstream-env", "woocommerce stop upstream-env"])
        self.assertEqual(sorted(os.listdir(self.apps.BASE)), ["gate.lock", "users.lock"])

    def test_a_task_waits_while_itself_or_its_conflict_group_runs(self):
        with patch.dict(os.environ, {"NULLIUS_UPSTREAM": str(self.up)}), patch.object(sys, "argv", ["driver.py", "image"]), \
                patch.dict(sys.modules, {"apps": self.apps}):
            driver = load("toolathlon_driver", HERE / "driver.py")
        past = time.monotonic() - 1                           # a unit that waits fails at once
        with driver._alone("canvas-do-quiz", time.monotonic() + 60):
            for unit in ("canvas-do-quiz", "canvas-submit-late-work"):
                with self.assertRaisesRegex(driver.EnvironmentSetupError, "ran on this machine"):
                    with driver._alone(unit, past):
                        pass
            with driver._alone("inventory-sync", past):
                pass
        with driver._alone("canvas-submit-late-work", past):
            pass


if __name__ == "__main__":
    unittest.main()
