"""SWE-bench captures the submitted diff before its evaluator changes the checkout; SWE-bench Pro's check does the
same with its upstream's capture."""
import importlib.util
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

from nullius.standard.backends import container
from nullius.standard.proofs import pins
from tests import APP

DRIVER = Path(APP, "nullius/catalogue/benchmarks/swe-bench-verified/driver.py")
PRO = Path(APP, "nullius/catalogue/benchmarks/swe-bench-pro/driver.py")


from tests import APP

BENCHMARKS = Path(APP, "nullius/catalogue/benchmarks")


class Patch(unittest.TestCase):
    DRIVER = BENCHMARKS / "swe-bench-verified/driver.py"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        (self.repo / "edit").write_text("base\n")
        (self.repo / "delete").write_text("delete\n")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.base = self.git("rev-parse", "HEAD").strip()

        self.grade = mock.Mock(return_value={"unit": {"resolved": False, "patch_successfully_applied": False}})
        modules = {name: types.ModuleType(name) for name in
                   ("pyarrow", "pyarrow.parquet", "swebench", "swebench.harness",
                    "swebench.harness.grading", "swebench.harness.utils")}
        modules["swebench.harness.grading"].get_eval_report = self.grade
        modules["swebench.harness.utils"].make_test_spec = lambda _: types.SimpleNamespace(eval_script="unused")
        spec = importlib.util.spec_from_file_location("swebench_driver", self.DRIVER)
        self.driver = importlib.util.module_from_spec(spec)
        with mock.patch.dict(sys.modules, modules), mock.patch.object(sys, "stdin", io.StringIO()):
            spec.loader.exec_module(self.driver)
        self.driver.WORKDIR = str(self.repo)
        self.driver.RESULTS = str(self.root / "results")
        Path(self.driver.RESULTS).mkdir()
        self.driver._rows = {"unit": {"instance_id": "unit", "base_commit": self.base, "problem_statement": "Fix"}}
        self.driver.IMAGES = {"unit": "unused"}
        self.eval = self.root / "eval.sh"
        self.eval.write_text("echo evaluator > eval-only\n")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], text=True)

    def capture(self, env=None):
        setup = self.driver.setup("unit", str(self.root))
        self.assertEqual(container.task_env_problems(setup.get("env", {})), [])
        step = setup["verify"]
        command = step["run"][-1].replace("/eval.sh", str(self.eval))
        subprocess.run([*step["run"][:-1], command], check=True, capture_output=True, env=env)
        self.assertEqual(step["collect"], self.driver.RESULTS)
        return Path(self.driver.RESULTS, "model.patch")

    def test_empty_patch_reaches_the_grader_as_no_submission(self):
        patch = self.capture()
        self.assertEqual(patch.read_bytes(), b"")
        self.driver.score("unit", str(self.root), [], "", verified={"dir": self.driver.RESULTS})
        self.assertIsNone(self.grade.call_args.args[1]["model_patch"])
        self.assertTrue(Path(self.driver.RESULTS, "report.json").is_file())

    def test_committed_staged_unstaged_new_deleted_and_binary_changes_are_kept(self):
        (self.repo / "edit").write_text("committed\n")
        self.git("commit", "-qam", "agent commit")
        (self.repo / "staged").write_text("staged\n")
        self.git("add", "staged")
        (self.repo / "edit").write_text("final\n")
        (self.repo / "new file").write_text("new\n")
        (self.repo / "binary").write_bytes(b"\x00\xff\x01")
        (self.repo / "delete").unlink()
        patch = self.capture()
        self.assertNotIn("eval-only", patch.read_text())
        self.assertTrue((self.repo / "eval-only").is_file())
        self.driver.score("unit", str(self.root), [], "", verified={"dir": self.driver.RESULTS})
        self.assertEqual(self.grade.call_args.args[1]["model_patch"], patch.read_text())

        self.git("reset", "--hard", self.base)
        self.git("clean", "-fd")
        self.git("apply", str(patch))
        self.assertEqual((self.repo / "edit").read_text(), "final\n")
        self.assertEqual((self.repo / "staged").read_text(), "staged\n")
        self.assertEqual((self.repo / "new file").read_text(), "new\n")
        self.assertEqual((self.repo / "binary").read_bytes(), b"\x00\xff\x01")
        self.assertFalse((self.repo / "delete").exists())

    def test_capture_failure_does_not_run_evaluator(self):
        self.driver._rows["unit"]["base_commit"] = "missing-commit"
        with self.assertRaises(subprocess.CalledProcessError):
            self.capture()
        self.assertFalse((self.repo / "eval-only").exists())

    def test_missing_patch_is_not_treated_as_a_submission(self):
        with self.assertRaises(FileNotFoundError):
            self.driver.score("unit", str(self.root), [], "", verified={"dir": self.driver.RESULTS})
        self.grade.assert_not_called()

    def test_change_in_another_encoding_is_still_scored(self):
        (self.repo / "edit").write_bytes(b"caf\xe9\n")
        patch = self.capture()
        self.assertIn(b"caf\xe9", patch.read_bytes())
        self.driver.score("unit", str(self.root), [], "", verified={"dir": self.driver.RESULTS})
        self.assertTrue(self.grade.call_args.args[1]["model_patch"])


class ProCheck(unittest.TestCase):
    """SWE-bench Pro's check on a made-up task folder: its upstream's capture first, the patch in the collected
    folder, a reward left before the tests removed, test.sh run whatever the capture did."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo, self.logs, self.tests = self.root / "repo", self.root / "logs" / "verifier", self.root / "test.sh"
        self.captured = self.root / "logs" / "agent" / "model.patch"
        self.repo.mkdir()
        self.logs.mkdir(parents=True)
        for args in (("init", "-q"), ("config", "user.name", "Test"), ("config", "user.email", "test@example.invalid")):
            self.git(*args)
        (self.repo / "edit").write_text("base\n")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        # the upstream as the driver reads it: one task's folder, and the capture its tooling names
        task = self.root / "up" / "v2" / "tasks" / "unit"
        task.mkdir(parents=True)
        (task / "task.toml").write_text('[agent]\ntimeout_sec = 3000.0\n[verifier]\ntimeout_sec = 3000.0\nnetwork_mode = "public"\n')
        (task / "instruction.md").write_text("Fix\n")
        (self.root / "up" / "v2" / "tooling").mkdir()
        (self.root / "up" / "v2" / "tooling" / "patch_replay.py").write_text(
            "class PatchReplayAgent:\n    async def run(self, instruction, environment, context):\n"
            f"        await environment.exec(command={f'git -C {self.repo} apply /tmp/replay.patch'!r})\n"
            "        await environment.exec(command='true')\n")
        self.capture_is(f"mkdir -p {self.captured.parent}; cd {self.repo} && git add -A; "
                        f"git diff --cached > {self.captured}; git reset -q; true")
        env = mock.patch.dict(os.environ, {"NULLIUS_UPSTREAM": str(self.root / "up")})
        env.start()
        self.addCleanup(env.stop)
        spec = importlib.util.spec_from_file_location("swebench_pro_driver", PRO)
        self.driver = importlib.util.module_from_spec(spec)
        with mock.patch.object(sys, "stdin", io.StringIO()):
            spec.loader.exec_module(self.driver)
        self.driver.IMAGES = {"unit": "ghcr.io/example/image:Unit-1@sha256:" + "a" * 64}
        self.driver.LOGS, self.driver.CAPTURED = str(self.logs), str(self.captured)

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], text=True)

    def capture_is(self, command):
        (self.root / "up" / "v2" / "tooling" / "locked_claude_code.py").write_text(f"_CAPTURE = (\n    {command!r}\n)\n")

    def check(self, tests):
        """The check's command run here, with ``tests`` as the task's test.sh: its exit code."""
        self.tests.write_text(tests)
        setup = self.driver.setup("unit", str(self.root))
        self.assertEqual(container.task_env_problems(setup.get("env", {})), [])
        step = setup["verify"]
        self.assertEqual(step["collect"], str(self.logs))
        subprocess.run(step["capture"]["run"], check=True, capture_output=True)
        self.git("reset", "--hard", "HEAD")
        self.git("clean", "-fd")
        command = step["run"][-1].replace("/tests/test.sh", str(self.tests)).replace("/tmp/replay.patch", str(self.root / "replay.patch"))
        return subprocess.run([*step["run"][:-1], command], capture_output=True).returncode

    def score(self):
        return self.driver.score("unit", str(self.root), [], "", verified={"dir": str(self.logs)})

    def test_the_diff_is_captured_before_the_tests_change_the_checkout(self):
        (self.repo / "edit").write_text("agent\n")
        self.assertEqual(self.check(f"echo tests > {self.repo}/tests-only\necho 1 > {self.logs}/reward.txt\n"), 0)
        patch = (self.logs / "model.patch").read_text()
        self.assertIn("+agent", patch)
        self.assertNotIn("tests-only", patch)
        self.assertTrue((self.repo / "tests-only").is_file())
        self.assertEqual(self.score()["reward"], 1.0)

    def test_a_reward_left_before_the_tests_is_removed(self):
        (self.logs / "reward.txt").write_text("1\n")
        (self.logs / "reward.json").write_text('{"reward": 1}')
        self.assertEqual(self.check("exit 3\n"), 3)              # the tests end before they write one
        self.assertEqual([p.name for p in self.logs.iterdir()], ["model.patch"])
        got = self.score()
        self.assertEqual((got["reward"], got["passed"], got["detail"]["why"]), (0.0, False, "test.sh wrote no reward"))

    def test_a_failed_capture_cannot_be_regraded(self):
        self.capture_is("false")
        with self.assertRaises(subprocess.CalledProcessError):
            self.check(f"echo 1 > {self.logs}/reward.txt\n")
        self.assertFalse((self.logs / "reward.txt").exists())

    def test_reward_comes_from_regrading_and_the_original_score_is_kept(self):
        original = self.root / "original"
        original.mkdir()
        (original / "reward.txt").write_text("1")
        (self.logs / "reward.txt").write_text("0")
        result = self.driver.score("unit", str(self.root), [], "", verified={"dir": str(self.logs),
                                   "in_place": {"dir": str(original), "exit": 0, "timed_out": False}})
        self.assertEqual(result["reward"], 0)
        self.assertFalse(result["passed"])
        self.assertEqual(result["detail"]["in_place"]["reward"], 1)

    def test_a_pin_keeps_its_tag_for_pins_and_is_pulled_by_its_digest(self):
        image = self.driver.setup("unit", str(self.root))["image"]
        self.assertEqual(image["pull"], "ghcr.io/example/image@sha256:" + "a" * 64)
        self.assertEqual(container.spec_problems(image), [])
        self.assertEqual(pins.target(self.driver.IMAGES["unit"])[2], "Unit-1")


class MultilingualPatch(Patch):
    """The same cases over SWE-bench Multilingual's driver, with proxy handling supplied by the container backend."""
    DRIVER = BENCHMARKS / "swe-bench-multilingual/driver.py"
