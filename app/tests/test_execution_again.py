"""One more part in an ended run's folder (``Execution.again``): chosen tasks of
its job run again where the run ran, here or on its host, the key read again and
sent as a run's, the job's own end kept."""
from __future__ import annotations

import json
import os
import shlex
import shutil
import threading
import unittest
from pathlib import Path
from unittest import mock

from nullius import execution, hosts
from nullius.standard.contract import definitions
from nullius.standard.pages import recipe
from nullius.standard.runner import run

from tests.execution_support import Base, HostBase


def part(script, n=1, job="j1", trials=("t1",)):
    return {"id": f"again-{n}", "label": f"{len(trials)} task of {job} again", "again": job, "trials": list(trials), "script": script}


class Here(Base):
    """A run on this machine, ended, then one more part in its folder: real bash, setsid, files."""

    def plan(self):
        made = 'mkdir -p "$NULLIUS_JOBS/j1" && echo "{}" > "$NULLIUS_JOBS/j1/result.json"'
        return execution.Plan(name="std-here", script="", runner="standard", model="m-1", key_var="OPENAI_API_KEY", url_var="",
                              parts=[{"id": "fake", "label": "Fake", "script": made}], jobs=[{"name": "j1", "agent": "fake/0.1"}])

    def test_a_part_runs_again_in_the_run_s_folder_with_the_key_read_now(self):
        ex = self.wait(execution.Execution(self.plan(), root=str(self.tmp / "runs"), key="sk-first-key-0001").start())
        self.assertEqual(ex.state, "done", ex.lines)
        first = ex.job_state("j1")
        self.assertIsNone(ex.holds("j1"))
        saved = self.tmp / "runs" / "std-here" / "plan.json"
        written = (saved.read_bytes(), saved.stat().st_mtime_ns, saved.stat().st_ino)
        gate = self.tmp / "go"
        script = f'until [ -e {shlex.quote(str(gate))} ]; do sleep 0.02; done; echo "again key=${{#API_TOKEN}} jobs=$NULLIUS_JOBS"'
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-second-key-2"}):
            ex.again(part(script))
        self.until(ex, "running")
        # while it runs, the job is going again: no end of its own, the run's state for it, its tasks named
        self.assertIsNone(ex.job_state("j1"))
        self.assertEqual(ex.live_state("j1"), "running")
        self.assertEqual(ex.again_of("j1")["trials"], ["t1"])
        with self.assertRaises(ValueError):
            ex.again(part("true", n=2))                                       # one part at a time
        gate.write_text("")
        self.wait(ex)
        self.assertEqual((ex.state, ex.exit_code), ("done", 0), ex.lines)
        d = self.tmp / "runs" / "std-here"
        self.assertEqual((d / "run-again-1.exit").read_text().strip(), "0")
        self.assertEqual((d / "run-fake.exit").read_text().strip(), "0")     # the first part's files are its own
        self.assertIn(f"again key=15 jobs={d / 'jobs'}", "\n".join(ex.lines))   # the key Settings holds now
        self.assertNotIn("sk-second-key-2", (d / "run.json").read_text())
        # the job's end is still its own part's; the run's record holds both parts
        self.assertEqual(ex.job_state("j1"), first)
        self.assertIsNone(ex.again_of("j1"))
        rec, plan = execution.recorded(str(d))
        self.assertEqual([p["id"] for p in plan["parts"]], ["fake", "again-1"])
        self.assertEqual(plan["parts"][1]["script"], script + "\n")
        # the part run again is the record's, its script its own file: the plan is as the run's start wrote it
        self.assertEqual((saved.read_bytes(), saved.stat().st_mtime_ns, saved.stat().st_ino), written)
        self.assertEqual([p["id"] for p in json.loads(written[0])["parts"]], ["fake"])
        self.assertEqual(json.loads((d / "run.json").read_text())["again"], [{k: v for k, v in part(script).items() if k != "script"}])
        self.assertEqual(sorted(rec["ends"]), ["again-1", "fake"])
        self.assertEqual(ex.part_for("j1"), "fake")
        # a restart reads it as it was
        execution.EXECUTIONS.clear()
        back = execution.Execution(execution.Plan.from_dict(plan), root=str(self.tmp / "runs"), record=rec)
        self.assertEqual((back.state, back.job_state("j1")), ("done", first))

    def test_a_part_whose_script_cannot_be_written_is_not_recorded(self):
        ex = self.wait(execution.Execution(self.plan(), root=str(self.tmp / "runs"), key="sk-first-key-0001").start())
        with mock.patch.object(execution, "_write_script", side_effect=OSError(28, "No space left on device")), self.assertRaises(OSError):
            ex.again(part("true"), env={"OPENAI_API_KEY": "sk-first-key-0001"})
        self.assertEqual([p["id"] for p in ex.plan.parts], ["fake"])
        ex._save()                                                            # a later save, a cap's
        execution.EXECUTIONS.clear()
        execution.restore(str(self.tmp / "runs"))
        self.assertEqual([e.plan.name for e in execution.EXECUTIONS.values()], ["std-here"])             # still read back

    def test_a_part_whose_record_cannot_be_saved_starts_nothing_and_changes_nothing(self):
        ex = self.wait(execution.Execution(self.plan(), root=str(self.tmp / "runs"), key="sk-first-key-0001").start())
        d = Path(ex.dir)
        files = {p.name: p.read_bytes() for p in d.iterdir() if p.is_file()}
        seen = lambda: (ex.thread, list(ex.events), list(ex.lines), ex.part, ex.state, ex.finished, ex._key, ex._planned,
                        [dict(p) for p in ex.plan.parts])
        before, real = seen(), execution.ondisk.write_whole
        def full(path, *a, **kw):
            if os.path.basename(path) == execution.RECORD:
                raise OSError(28, "No space left on device")
            return real(path, *a, **kw)
        with mock.patch.object(execution.ondisk, "write_whole", full), \
                mock.patch.object(execution.Execution, "_main_again") as worker, self.assertRaises(OSError):
            ex.again(part("true"), env={"OPENAI_API_KEY": "sk-second-key-2"})
        worker.assert_not_called()
        self.assertEqual(seen(), before)
        self.assertEqual({p.name: p.read_bytes() for p in d.iterdir() if p.is_file()}, files)    # no script, no log line
        self.wait(ex.again(part("true"), env={"OPENAI_API_KEY": "sk-second-key-2"}))              # the next try is the first
        self.assertEqual((ex.state, ex._key), ("done", "sk-second-key-2"), ex.lines)
        execution.EXECUTIONS.clear()
        execution.restore(str(self.tmp / "runs"))
        self.assertEqual([(e.plan.name, e.state, [p["id"] for p in e.plan.parts]) for e in execution.EXECUTIONS.values()],
                         [("std-here", "done", ["fake", "again-1"])])

    def test_a_part_named_as_one_before_is_refused_and_that_one_s_script_kept(self):
        ex = self.wait(execution.Execution(self.plan(), root=str(self.tmp / "runs"), key="sk-first-key-0001").start())
        self.wait(ex.again(dict(part("echo first"), id="again_1"), env={"OPENAI_API_KEY": "sk-first-key-0001"}))
        d = Path(ex.dir)
        files = {p.name: p.read_bytes() for p in d.iterdir() if p.is_file()}
        for same in ("again_1", "again 1"):                                       # its id, or another that writes its script
            with self.assertRaisesRegex(ValueError, "run-again_1.sh"):
                ex.again(dict(part("echo second"), id=same), env={"OPENAI_API_KEY": "sk-first-key-0001"})
        self.assertEqual({p.name: p.read_bytes() for p in d.iterdir() if p.is_file()}, files)
        self.assertEqual([p["id"] for p in ex.plan.parts], ["fake", "again_1"])

    def test_a_script_no_part_runs_is_kept_and_reused_only_when_it_is_the_same(self):
        ex = self.wait(execution.Execution(self.plan(), root=str(self.tmp / "runs"), key="sk-first-key-0001").start())
        orphan = Path(ex.dir) / "run-again-1.sh"                               # a run killed before its record
        for other in (b"echo other\n", b"true\r\n"):                             # a carriage return is bash's too
            orphan.write_bytes(other)
            with self.assertRaisesRegex(ValueError, "run-again-1.sh is there already"):
                ex.again(part("true"), env={"OPENAI_API_KEY": "sk-first-key-0001"})
            self.assertEqual((orphan.read_bytes(), [p["id"] for p in ex.plan.parts]), (other, ["fake"]))
        orphan.unlink(); os.mkfifo(orphan)                                      # never opened: no wait with the lock held
        said = []
        asked = threading.Thread(target=lambda: said.append(self.assertRaises(ValueError, ex.again, part("true"),
                                                                              env={"OPENAI_API_KEY": "sk-first-key-0001"})), daemon=True)
        asked.start(); asked.join(5)
        self.assertEqual((asked.is_alive(), len(said)), (False, 1))
        orphan.unlink()
        orphan.write_text("true\n")
        self.wait(ex.again(part("true"), env={"OPENAI_API_KEY": "sk-first-key-0001"}))
        self.assertEqual((ex.state, orphan.read_text()), ("done", "true\n"), ex.lines)

    @unittest.skipIf(os.geteuid() == 0, "root reads a file whatever its mode")
    def test_a_leftover_script_that_cannot_be_read_is_kept_and_said_with_its_path(self):
        ex = self.wait(execution.Execution(self.plan(), root=str(self.tmp / "runs"), key="sk-first-key-0001").start())
        orphan = Path(ex.dir) / "run-again-1.sh"
        orphan.write_text("true\n"); orphan.chmod(0)
        with self.assertRaisesRegex(execution.Unreadable, f"{orphan} could not be read .Permission denied."):
            ex.again(part("true"), env={"OPENAI_API_KEY": "sk-first-key-0001"})
        self.assertEqual(([p["id"] for p in ex.plan.parts], oct(orphan.stat().st_mode & 0o777)), (["fake"], "0o0"))

    def test_the_page_s_cap_the_job_now_holds_goes_with_the_record_that_starts_the_part(self):
        ex = self.wait(execution.Execution(self.plan(), root=str(self.tmp / "runs"), key="sk-first-key-0001").start())
        ex.caps = {"j1": 5.0}                                                   # changed again since the page read 4.0
        self.wait(ex.again(part("true"), env={"OPENAI_API_KEY": "sk-first-key-0001"}, settle=("j1", 4.0)))
        self.assertEqual(ex.caps, {"j1": 5.0})
        ex.caps = {"j1": 4.0, "j2": 1.0}
        self.wait(ex.again(part("true", n=2), env={"OPENAI_API_KEY": "sk-first-key-0001"}, settle=("j1", 4.0)))
        self.assertEqual((ex.caps, execution.recorded(ex.dir)[0]["caps"]), ({"j2": 1.0}, {"j2": 1.0}))

    def test_a_record_from_before_plan_json_keeps_every_file_when_the_rerun_cannot_be_saved(self):
        d = self.tmp / "runs" / "std-here"
        d.mkdir(parents=True)
        (d / "run.json").write_text(json.dumps({"id": "std-here-1", "plan": self.plan().to_dict(), "state": "done", "step": "run",
                                                "ends": {"fake": {"rc": 0, "at": 1_760_000_060.0, "label": "Fake"}}}))
        (d / "run-fake.sh").write_text("true"); os.chmod(d / "run-fake.sh", 0o700)
        execution.restore(str(self.tmp / "runs"))
        (ex,) = execution.EXECUTIONS.values()
        files = lambda: {p.name: (p.read_bytes(), p.stat().st_mode) for p in d.iterdir() if p.is_file()}
        before, real = files(), execution.ondisk.write_whole
        for fails in (execution.RECORD, "run-again-1.sh", execution.PLAN):
            def full(path, *a, **kw):
                if os.path.basename(path) == fails:
                    raise OSError(28, "No space left on device")
                return real(path, *a, **kw)
            with self.subTest(fails), mock.patch.object(execution.ondisk, "write_whole", full), \
                    mock.patch.object(execution.Execution, "_main_again") as worker:
                if fails == execution.PLAN:                                     # not written: the record stays one
                    ex.again(part("true"), env={"OPENAI_API_KEY": "sk-first-key-0001"})
                    self.assertEqual(sorted(files()), ["nullius.log", "run-again-1.sh", "run-fake.sh", "run.json"])
                    self.assertEqual(files()["run-fake.sh"], before["run-fake.sh"])
                    self.assertEqual([p["id"] for p in execution.recorded(str(d))[1]["parts"]], ["fake", "again-1"])
                else:
                    with self.assertRaises(OSError):
                        ex.again(part("true"), env={"OPENAI_API_KEY": "sk-first-key-0001"})
                    worker.assert_not_called()
                    self.assertEqual(files(), before)

    def test_a_part_run_again_that_fails_fails_the_run_and_not_the_job(self):
        ex = self.wait(execution.Execution(self.plan(), root=str(self.tmp / "runs"), key="sk-first-key-0001").start())
        first = ex.job_state("j1")
        self.wait(ex.again(part("echo 'refused: no such trial' >&2; exit 2"), env={"OPENAI_API_KEY": "sk-first-key-0001"}))
        self.assertEqual((ex.state, ex.exit_code), ("failed", 2))
        self.assertIn("refused: no such trial", "\n".join(ex.lines))
        self.assertEqual(ex.job_state("j1"), first)
        self.assertIsNone(ex.refused("j1"))
        self.assertFalse(ex.never_ran("j1"))

    def test_a_rerun_started_while_delete_reads_the_run_refuses_the_delete(self):
        ex = self.wait(execution.Execution(self.plan(), root=str(self.tmp / "runs"), key="sk-first-key-0001").start())
        execution.EXECUTIONS[ex.id] = ex
        gate, real = self.tmp / "go", execution._run_deletion
        self.addCleanup(gate.write_text, "")
        def rerun_meanwhile(*a, **kw):
            found = real(*a, **kw)                                              # Rerun pressed once the delete found the run ended
            ex.again(part(f"until [ -e {shlex.quote(str(gate))} ]; do sleep 0.02; done"), env={"OPENAI_API_KEY": "sk-first-key-0001"})
            return found
        with mock.patch.object(execution, "_run_deletion", rerun_meanwhile), \
                self.assertRaisesRegex(ValueError, r"^std-here is (preparing|running): stop it before you delete it$"):
            execution.delete(["std-here"], str(self.tmp / "ws"), str(self.tmp / "runs"))     # checked again under the lock
        self.assertTrue(os.path.isdir(ex.dir))
        gate.write_text("")
        self.assertEqual(self.wait(ex).state, "done", ex.lines)

    def test_a_rerun_waits_for_a_delete_that_holds_the_profile_and_then_finds_the_run_deleted(self):
        ex = self.wait(execution.Execution(self.plan(), root=str(self.tmp / "runs"), key="sk-first-key-0001").start())
        execution.EXECUTIONS[ex.id] = ex
        gate = self.tmp / "go"
        self.addCleanup(gate.write_text, "")
        slow = execution.Plan(name="std-two", script="", runner="standard", model="m-1", key_var="OPENAI_API_KEY", url_var="",
                              parts=[{"id": "slow", "label": "Slow", "script": f"until [ -e {shlex.quote(str(gate))} ]; do sleep 0.02; done"}])
        two = self.until(execution.Execution(slow, root=str(self.tmp / "runs"), key="sk-first-key-0001").start(), "running")
        execution.EXECUTIONS[two.id] = two
        reached, go, real, released = threading.Event(), threading.Event(), execution.trash.move, []
        def paused(*a, **kw):
            reached.set(); released.append(go.wait(10))
            return real(*a, **kw)
        args = (str(self.tmp / "ws"), str(self.tmp / "runs"))
        with mock.patch.object(execution.trash, "move", paused):
            first = threading.Thread(target=execution.delete, args=(["std-here"], *args))
            first.start(); self.addCleanup(go.set)
            self.assertTrue(reached.wait(10))                                   # Delete A, under the lock, about to move std-here
            with self.assertRaisesRegex(ValueError, "std-two is running"):
                execution.delete(["std-here", "std-two"], *args)                  # Delete B, over a launch with a running shard
            with self.assertRaises(execution.ondisk.Busy):
                ex.again(part("true"), env={"OPENAI_API_KEY": "sk-first-key-0001"})   # waits for A, then says to try again
            self.assertTrue(first.is_alive())
            go.set(); first.join(10)
        with self.assertRaisesRegex(ValueError, "std-here is being deleted"):
            ex.again(part("true"), env={"OPENAI_API_KEY": "sk-first-key-0001"})
        self.assertEqual((released, ex.state, os.path.exists(ex.dir), two.state), ([True], "done", False, "running"))

    def test_a_stop_waits_for_a_hold_of_the_profile_and_is_never_told_busy(self):
        gate = self.tmp / "go"
        self.addCleanup(gate.write_text, "")
        slow = execution.Plan(name="std-two", script="", runner="standard", model="m-1", key_var="OPENAI_API_KEY", url_var="",
                              parts=[{"id": "slow", "label": "Slow", "script": f"until [ -e {shlex.quote(str(gate))} ]; do sleep 0.02; done"}])
        ex = self.until(execution.Execution(slow, root=str(self.tmp / "runs"), key="sk-first-key-0001").start(), "running")
        taken, release = threading.Event(), threading.Event()
        def hold():                                                             # a Delete, between its look and its move
            with execution.identity.held():
                taken.set(); release.wait(10)
        holder = threading.Thread(target=hold); holder.start(); self.addCleanup(release.set)
        self.assertTrue(taken.wait(10))
        with mock.patch.object(execution.ondisk, "deadline", lambda *a: 0.0):   # were Stop to ask for one, it is past
            stop = threading.Thread(target=ex.stop); stop.start(); stop.join(0.3)
            self.assertEqual((stop.is_alive(), ex.state), (True, "running"))
            release.set(); stop.join(10)
        self.assertEqual(self.wait(ex).state, "stopped", ex.lines)

    def test_a_rerun_that_found_its_run_before_the_delete_never_reaches_a_new_run_of_its_name(self):
        ex = self.wait(execution.Execution(self.plan(), root=str(self.tmp / "runs"), key="sk-first-key-0001").start())
        execution.EXECUTIONS[ex.id] = ex
        execution.delete(["std-here"], str(self.tmp / "ws"), str(self.tmp / "runs"))
        new = self.wait(execution.Execution(self.plan(), root=str(self.tmp / "runs"), key="sk-first-key-0001").start())
        execution.EXECUTIONS[new.id] = new
        with self.assertRaisesRegex(ValueError, "std-here is being deleted: nothing was started"):
            ex.again(part("true"), env={"OPENAI_API_KEY": "sk-first-key-0001"})   # the page's POST, held since it found ex
        self.assertFalse((Path(new.dir) / "run-again-1.sh").exists())
        self.assertEqual(execution.recorded(new.dir)[0]["id"], new.id)

    def test_a_delete_waiting_on_a_rerun_s_hold_finds_it_running(self):
        ex = self.wait(execution.Execution(self.plan(), root=str(self.tmp / "runs"), key="sk-first-key-0001").start())
        execution.EXECUTIONS[ex.id] = ex
        gate = self.tmp / "go"
        self.addCleanup(gate.write_text, "")
        asked, real_held = threading.Event(), execution.identity.held
        def held(*a, **kw):
            if threading.current_thread().name == "deleter":
                asked.set()
            return real_held(*a, **kw)
        said, credentials = [], ex._credentials
        def slow_credentials(*a, **kw):                                         # Rerun, inside its hold of the profile
            deleter.start()
            self.assertTrue(asked.wait(10), "the delete never asked for the profile's lock")
            return credentials(*a, **kw)
        def deleting():
            try:
                execution.delete(["std-here"], str(self.tmp / "ws"), str(self.tmp / "runs"))
            except ValueError as e:
                said.append(str(e))
        deleter = threading.Thread(target=deleting, name="deleter")
        with mock.patch.object(execution.identity, "held", held), mock.patch.object(ex, "_credentials", slow_credentials):
            ex.again(part(f"until [ -e {shlex.quote(str(gate))} ]; do sleep 0.02; done"), env={"OPENAI_API_KEY": "sk-first-key-0001"})
            deleter.join(10)
        self.assertEqual(len(said), 1, said)
        self.assertRegex(said[0], r"^std-here is (preparing|running): stop it before you delete it$")
        self.assertTrue(os.path.isdir(ex.dir))
        self.assertIn(ex.id, execution.EXECUTIONS)
        gate.write_text("")
        self.assertEqual(self.wait(ex).state, "done", ex.lines)

    def test_the_cli_s_rerun_is_the_command_and_its_words_reach_it(self):
        """The generated command runs precisely the named tasks of a finished job."""
        dest = self.tmp / "catalogue/benchmarks/fakebench"
        shutil.copytree(Path(__file__).parent / "fixtures/standard/catalogue/benchmarks/fakebench", dest)
        spec = json.loads((dest / "standard.json").read_text())
        spec["controls"] = {"nop": {"source": "nullius", "from": "Empty answer."}}
        (dest / "standard.json").write_text(json.dumps(spec))
        (dest / "driver.py").write_text(
            'from nullius.standard.protocols.jsonl import serve\n'
            'serve({"units": lambda dataset: {"units": ["t1", "t 2", "untouched"]}, '
            '"setup": lambda unit, dir: {"prompt": ""}, '
            '"score": lambda **kw: {"reward": 0.0}})\n')
        bench = definitions.get("benchmark", "fakebench", str(self.tmp / "catalogue"))
        plan = self.plan()
        plan.parts[0]["script"] = "true"
        ex = self.wait(execution.Execution(plan, root=str(self.tmp / "runs"), key="sk-first-key-0001").start())
        path = Path(run.run(bench, definitions.control(bench, "nop"), model="", provider="custom",
                            jobs_root=ex.jobs, name="j1", env={}, concurrency=1, say=lambda s: None))
        names = {json.loads((p / "result.json").read_text())["standard"]["unit"]: p.name
                 for p in path.iterdir() if (p / "result.json").is_file()}
        untouched = (path / names["untouched"] / "result.json").read_bytes()
        self.wait(ex.again(recipe.again("j1", ["t1", "t 2"], reason="the provider's 'failure'", n=1), env={"OPENAI_API_KEY": "sk-first-key-0001"}))
        self.assertEqual((ex.state, ex.exit_code), ("done", 0), ex.lines)
        (record,) = json.loads((path / "result.json").read_text())["reruns"]
        self.assertEqual(record["trials"], [names["t1"], names["t 2"]])
        self.assertEqual([r["unit"] for r in record["replaced"]], ["t1", "t 2"])
        self.assertEqual(record["reason"], "the provider's 'failure'")
        self.assertEqual(sorted(p.name for p in (path / "retried").iterdir()),
                         sorted(names[u] + ".try-1" for u in ("t1", "t 2")))
        self.assertEqual((path / names["untouched"] / "result.json").read_bytes(), untouched)

    def test_a_job_no_longer_here_is_said(self):
        ex = self.wait(execution.Execution(self.plan(), root=str(self.tmp / "runs"), key="sk-first-key-0001").start())
        os.remove(self.tmp / "runs" / "std-here" / "jobs" / "j1" / "result.json")
        self.assertEqual(ex.holds("j1"), "This machine no longer holds j1")
        self.assertEqual(ex.holds("j2"), "std-here wrote no job j2")


class Recipe(Base):
    def test_the_part_names_the_job_the_trials_the_reason_and_the_cap(self):
        got = recipe.again("job-1", ["a__u0001", "b c"], reason="it's flaky", max_usd=0.25, n=3)
        self.assertEqual((got["id"], got["again"], got["trials"], got["label"]), ("again-3", "job-1", ["a__u0001", "b c"], "2 tasks of job-1 again"))
        line = next(l for l in got["script"].splitlines() if l.startswith("exec nullius standard "))
        self.assertEqual(shlex.split(line.replace('"${NULLIUS_JOBS:-jobs_standard}"', "JOBS"))[3:],
                         ["rerun", "JOBS/job-1", "--unit", "a__u0001", "--unit", "b c", "--reason", "it's flaky", "--max-usd", "0.25", "--from-run"])
        self.assertNotIn("--reason", recipe.again("job-1", ["a"])["script"])
        self.assertNotIn("--max-usd", recipe.again("job-1", ["a"])["script"])


class OnHost(HostBase):
    """A standard run on a host, ended, then one more part sent there: its folder is the run's own, the
    server's tree and the key go as a run's, the job comes back as a run's does."""
    COMMIT = "c0ffee" * 6 + "c0ff"

    def setUp(self):
        super().setUp()
        self.plan = execution.Plan(name="std-host", script="", host=hosts.parse("bench"), runner="standard", model="m-1",
                                   parts=[{"id": "fake", "label": "Fake", "script": "exec true\n"}],
                                   jobs=[{"name": "std-host", "agent": "fake/0.1"}])
        self.plan.key_var, self.plan.url_var = "OPENAI_API_KEY", ""
        (self.tmp / "standard-app" / self.COMMIT / "app").mkdir(parents=True)
        payload = mock.patch.object(execution.standard_payload, "build", return_value=(self.COMMIT, str(self.tmp / "standard-app" / self.COMMIT)))
        payload.start(); self.addCleanup(payload.stop)
        self.held = True

    def answer(self, argv, timeout=0, stdin=None):
        if argv[0] != "rsync" and "printf 'ok" in argv[-1]:
            self.calls.append((argv, stdin))
            return 0, "ok\nuv=yes\ndocker=yes\nharbor=no\nhostname=gpu-1\n"
        if argv[0] != "rsync" and "@held" in argv[-1]:
            self.calls.append((argv, stdin))
            return 0, "@held\n" if self.held else "@gone\n"
        return super().answer(argv, timeout, stdin)

    def test_the_part_is_sent_to_the_run_s_host_in_its_folder_with_the_key_and_the_job_comes_back(self):
        ex = self.wait(execution.Execution(self.plan, root=str(self.tmp / "runs"), run=self.answer, key="sk-first-key-0001", url="").start())
        self.assertEqual(ex.state, "done", ex.lines)
        self.assertIsNone(ex.holds("std-host"))
        self.calls.clear(); self.polls = 0
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-again-key-00003"}):
            ex.again(recipe.again("std-host", ["t1"], reason="flaky", n=1))
        self.wait(ex)
        self.assertEqual((ex.state, ex.exit_code), ("done", 0), ex.lines)
        commands = self.ssh_commands()
        self.assertFalse(any("@taken" in c for c in commands))               # its folder is its own: no name asked
        rsyncs = [c for c, _ in self.calls if c[0] == "rsync"]
        self.assertEqual(rsyncs[0][-2:], [str(self.tmp / "standard-app" / self.COMMIT) + "/", f"bench:~/.nullius/app/{self.COMMIT}"])
        self.assertIn("bench:~/.nullius/runs/std-host/jobs/", {c[-2] for c in rsyncs[1:]})     # the job mirrored back
        sent = next(c for c in commands if "cat > " in c and "run-again-1.sh" in c)
        self.assertIn('"$HOME/.nullius/runs/std-host/run-again-1.sh"', sent)
        script = next(s for c, s in self.calls if c[0] == "ssh" and "run-again-1.sh" in c[-1] and "cat > " in c[-1])
        self.assertIn('rerun "${NULLIUS_JOBS:-jobs_standard}"/std-host --unit t1 --reason flaky --from-run', script)
        launch, stdin = next((c, s) for c, s in self.calls if c[0] == "ssh" and "setsid nohup" in c[-1])
        self.assertIn('NULLIUS_JOBS="$HOME/.nullius/runs/std-host/jobs"', launch[-1])
        self.assertIn(f'NULLIUS_STANDARD="$HOME/.nullius/app/{self.COMMIT}"', launch[-1])
        self.assertIn("run-again-1.sh", launch[-1])
        self.assertEqual(stdin, "sk-again-key-00003\n\n@end\n")              # the key as a run's: stdin, read now
        self.assertNotIn("sk-again-key-00003", launch[-1])

    def test_a_host_that_no_longer_holds_the_job_is_said_and_nothing_is_sent(self):
        ex = self.wait(execution.Execution(self.plan, root=str(self.tmp / "runs"), run=self.answer, key="sk-first-key-0001", url="").start())
        self.held = False
        self.calls.clear()
        self.assertEqual(ex.holds("std-host"), "bench no longer holds std-host: nothing was started")
        self.assertEqual([c for c, _ in self.calls if c[0] == "rsync" or "setsid" in c[-1]], [])
        self.assertIn('[ -f "$HOME/.nullius/runs/std-host/jobs/std-host/result.json" ]', self.ssh_commands()[0])
        self.assertIn('[ -f "$HOME/.nullius/runs/std-host/jobs/std-host/config.json" ]', self.ssh_commands()[0])   # killed: rerun.killed
