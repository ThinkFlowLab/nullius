"""A queue: runs of one launch, one after the other, across a Stop, a Delete and a restart at each of its boundaries."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

from nullius import execution

from tests.execution_support import Base


class Queue(Base):
    def setUp(self):
        super().setUp()
        self.addCleanup(setattr, execution, "QUEUE_POLL", execution.QUEUE_POLL); execution.QUEUE_POLL = 0.02
        self.root, self.order = self.tmp / "runs", self.tmp / "order"

    def plans(self, scripts):
        """A plan per script, named q1, q2...: each says its name in ``order`` first, and waits for the run before it."""
        names = [f"q{i}" for i in range(1, len(scripts) + 1)]
        return [execution.Plan(name=n, script=f"echo {n} >> {self.order}; {s}", queue="one-launch", queue_runs=names, after=names[i - 1] if i else "")
                for i, (n, s) in enumerate(zip(names, scripts))]

    def launch(self, *scripts):
        return execution.start_all([execution.Execution(p, root=str(self.root)) for p in self.plans(scripts)])

    def ran(self):
        return self.order.read_text().split() if self.order.exists() else []

    def test_each_run_starts_once_the_one_before_it_ended_and_a_failed_one_does_not_stop_the_next(self):
        gate = self.tmp / "gate"
        q1, q2, q3 = self.launch(f"while [ ! -e {gate} ]; do sleep 0.02; done", "exit 3", "true")
        self.until_recorded(q1, "running")
        time.sleep(0.3)
        self.assertEqual((self.ran(), q2.state, q2.step, q3.state), (["q1"], "preparing", "queued", "preparing"))
        self.assertIn("— waiting for q1 to end", q2.lines)
        self.assertEqual((q1.live_state("q1"), q2.live_state("q2")), ("running", "queued"))      # as the Runs page says it
        gate.write_text("")
        for ex in (q1, q2, q3):
            self.wait(ex)
        self.assertEqual((self.ran(), [e.state for e in (q1, q2, q3)]), (["q1", "q2", "q3"], ["done", "failed", "done"]))
        self.assertGreaterEqual(q3.started, q2.finished)                      # its start is its turn, not the launch
        self.assertEqual(execution.recorded(q3.dir)[1]["after"], "q2")        # the link is in the plan the launch saved

    def test_a_record_that_cannot_be_read_holds_the_queue_until_it_can(self):
        q1, q2 = self.launch("true", "true")
        self.wait(q1); self.wait(q2)
        q3 = execution.Execution(execution.Plan(name="q3", script="true", queue="one-launch", queue_runs=["q1", "q2", "q3"], after="gone"), root=str(self.root)).start()
        time.sleep(0.3)
        self.assertEqual(q3.state, "preparing")
        self.assertIn("— the record of gone cannot be read; the queue is held until it can", q3.lines)
        (self.root / "gone").mkdir(); (self.root / "gone" / "run.json").write_text('{"state": "running", "queue": "one-launch"}')
        time.sleep(0.2)
        self.assertEqual(q3.state, "preparing")                               # a run not ended, as far as its record says
        (self.root / "gone" / "run.json").write_text('{"state": "failed", "queue": "another-launch"}')
        time.sleep(0.2)
        self.assertEqual(q3.state, "preparing")                               # a run of that name another launch made
        self.assertIn("— the record of gone is not this launch's; the queue is held until it can", q3.lines)
        mine = json.loads((self.root / "q2" / "run.json").read_text())
        (self.root / "gone" / "run.json").write_text(json.dumps(mine))        # a sibling's record copied over it: ended, of this queue
        time.sleep(0.2)
        self.assertEqual(q3.state, "preparing")
        self.assertIn("— the record of gone is not that run's first attempt; the queue is held until it can", q3.lines)
        for other in ({"version": execution.VERSION}, {"again": [{"id": "again-1"}]}):
            (self.root / "gone" / "run.json").write_text(json.dumps({**mine, "id": "gone-1", **other}))
            time.sleep(0.2)
            self.assertEqual(q3.state, "preparing", other)
        (self.root / "gone" / "run.json").write_text(json.dumps(dict(mine, id="gone-1", state="failed")))
        self.assertEqual(self.wait(q3).state, "done")

    def test_an_end_that_was_not_saved_holds_the_next_run_until_it_is(self):
        real, refuse = execution.Execution._save, [True]
        def save(ex, *a, **kw):
            if ex.plan.name == "q1" and ex.state == "done" and refuse[0]:
                return False                                                 # the disk was full as it ended
            return real(ex, *a, **kw)
        with patch.object(execution.Execution, "_save", save):
            q1, q2 = self.launch("true", "true")
            self.wait(q1); time.sleep(0.3)
            self.assertEqual((q2.state, self.ran()), ("preparing", ["q1"]))
            self.assertIn("— the end of q1 is not saved yet; the queue is held until it can", q2.lines)
            refuse[0] = False
            self.assertEqual(self.wait(q2).state, "done")

    def test_stop_ends_the_run_under_way_and_every_run_waiting_and_none_starts_after_a_restart(self):
        q1, q2, q3 = runs = self.launch("sleep 30", "true", "true")
        self.until_recorded(q1, "running")
        self.assertTrue(execution.stop(q3))                                   # any of its runs: the Stop is the queue's
        for ex in runs:
            self.wait(ex)
        self.assertEqual(([e.state for e in runs], self.ran()), (["stopped"] * 3, ["q1"]))
        self.assertTrue((self.root / "q1" / execution.QUEUE_STOP).exists())
        self.assertIn("✕ stopped before the run: exit 130", q2.lines)
        execution.EXECUTIONS.clear()
        self.assertEqual(execution.restore(str(self.root)), [])

    def test_no_run_of_an_open_queue_is_deleted_or_run_again(self):
        gate = self.tmp / "gate"
        q1, q2, q3 = self.launch("true", f"while [ ! -e {gate} ]; do sleep 0.02; done", "true")
        self.wait(q1); self.until_recorded(q2, "running")
        for names in (["q1"], ["q1", "q2", "q3"]):
            with self.assertRaisesRegex(ValueError, "stop"):
                execution.delete(names, str(self.tmp / "ws"), str(self.root))
        self.assertRaisesRegex(ValueError, "q1 is one of a suite's runs", execution.deletable, ["q1"], str(self.root))
        with self.assertRaisesRegex(ValueError, "one of a suite's runs, and some have not ended"):
            q1.again({"id": "again-1", "label": "again", "script": "true", "again": "job"})
        gate.write_text("")
        self.wait(q2); self.wait(q3)
        gone = execution.delete(["q1", "q2", "q3"], str(self.tmp / "ws"), str(self.root))
        self.assertEqual((gone["stays"], sorted(os.listdir(self.root))), ([], [".lock"] if (self.root / ".lock").exists() else []))

    KILLED = ("import json, os, re, signal, sys\n"
              "sys.path.insert(0, sys.argv[1]); from nullius import execution\n"
              "root, plans, end, mark, stop = json.loads(sys.argv[2])\n"
              "execution.QUEUE_POLL = execution.SYNC_EVERY = 0.02\n"
              "real = execution.ondisk.write_whole\n"
              "def call(path, data, *a, **k):\n"
              "    out = real(path, data, *a, **k)\n"
              "    if end in str(path) and (re.search(mark[3:], data) if mark.startswith('re:') else mark in data): os.kill(os.getpid(), signal.SIGKILL)\n"
              "    return out\n"
              "execution.ondisk.write_whole = call\n"
              "execution.docker_here = lambda *a, **k: None\n"
              "exs = execution.start_all([execution.Execution(execution.Plan(**p), root=root) for p in plans])\n"
              "if stop:\n"
              "    while not os.path.exists(stop): pass\n"
              "    execution.stop(exs[-1])\n"
              "for ex in exs: ex.thread.join(60)\n")

    def killed(self, scripts, end, mark, stop=False):
        """The queue of *scripts* launched in a process of its own, killed just after it wrote *mark* to a file whose path holds *end*; *stop*: it stops the queue once q1 runs."""
        app = str(Path(execution.__file__).resolve().parents[1])
        plans = [{"name": p.name, "script": p.script, "queue": p.queue, "queue_runs": p.queue_runs, "after": p.after} for p in self.plans(scripts)]
        return subprocess.run([sys.executable, "-c", self.KILLED, app, json.dumps([str(self.root), plans, end, mark, str(self.order) if stop else ""])], timeout=60).returncode

    def test_a_queue_killed_at_any_of_its_boundaries_runs_each_of_its_runs_once_in_order_after_a_restart(self):
        for case, end, mark in (("the launch decided, none started", ".launch-", '"committed"'),
                                ("q1 ended, q2 not yet promoted", "q1/run.json", '"state": "done"'),
                                ("q2 promoted, nothing of it started", "q2/run.json", '"promoted": true'),
                                ("q2 ended failed, q3 not yet promoted", "q2/run.json", '"state": "failed"'),
                                ("q3 promoted", "q3/run.json", '"promoted": true'),
                                ("q1 under way", "q1/run.json", '"state": "running"'),            # between two boundaries
                                ("q2 under way", "q2/run.json", '"state": "running"')):
            with self.subTest(case=case):
                slug = case.replace(" ", "-").replace(",", "")
                self.root, self.order = self.tmp / slug, self.tmp / (slug + ".order")
                self.assertEqual(self.killed(["true", "exit 3", "true"], end, mark), -9)
                back = execution.restore(str(self.root))
                for ex in back:
                    self.wait(ex, 20)
                states = {e.plan.name: e.state for e in execution.EXECUTIONS.values()}
                self.assertEqual((self.ran(), states), (["q1", "q2", "q3"], {"q1": "done", "q2": "failed", "q3": "done"}), case)
                execution.EXECUTIONS.clear()

    def test_a_queue_killed_as_its_stop_was_saved_starts_nothing_more_after_a_restart(self):
        self.assertEqual(self.killed(["sleep 30", "true", "true"], execution.QUEUE_STOP, '"at"', stop=True), -9)
        for ex in execution.restore(str(self.root)):
            self.wait(ex, 30)
        self.assertEqual(({e.plan.name: e.state for e in execution.EXECUTIONS.values()}, self.ran()),
                         ({"q1": "stopped", "q2": "stopped", "q3": "stopped"}, ["q1"]))

    AGAIN = {"id": "again-1", "label": "again", "script": "sleep 30", "again": "job"}

    def test_a_run_again_after_a_stop_is_its_own_and_one_does_not_hold_the_others(self):
        q1, q2 = runs = self.launch("sleep 30", "true")
        self.until_recorded(q1, "running")
        execution.stop(q1)
        for ex in runs:
            self.wait(ex)
        q1.again(dict(self.AGAIN))                                            # the queue closed: its Stop is past
        self.until_recorded(q1, "running")
        self.assertFalse(execution.queue_open(q2))                            # one run again does not hold the launch
        execution.deletable(["q2"], str(self.root))
        execution.EXECUTIONS.clear()                                          # Nullius restarted: the old flag is not this attempt's
        back, = execution.restore(str(self.root))
        time.sleep(0.3)
        self.assertEqual((back.plan.name, back.state), ("q1", "running"))
        flag = self.root / "q1" / execution.QUEUE_STOP
        flag.unlink()
        self.assertTrue(execution.stop(back))                                 # its own Stop, not the queue's
        self.assertEqual((self.wait(back).state, flag.exists()), ("stopped", False))

    def test_a_flag_another_launch_left_stops_nothing(self):
        gate = self.tmp / "gate"
        q1, q2 = self.launch(f"while [ ! -e {gate} ]; do sleep 0.02; done", "true")
        self.until_recorded(q1, "running")
        (self.tmp / "flag").write_text('{"queue": "another-launch"}')         # put there whole: one half written cannot be read, and stops
        os.replace(self.tmp / "flag", self.root / "q1" / execution.QUEUE_STOP)
        gate.write_text("")
        self.assertEqual([self.wait(e).state for e in (q1, q2)], ["done", "done"])

    def test_a_stop_asked_again_is_saved_while_a_record_does_not_say_its_run_ended(self):
        q1, q2 = self.launch("true", "true")
        self.wait(q1); self.wait(q2)
        rec = json.loads((self.root / "q2" / "run.json").read_text())
        (self.root / "q2" / "run.json").write_text(json.dumps(dict(rec, state="preparing", promoted=False)))   # its end never reached the disk
        self.assertTrue(execution.stop(q1))
        self.assertEqual(json.loads((self.root / "q1" / execution.QUEUE_STOP).read_text())["queue"], "one-launch")
        execution.EXECUTIONS.clear()
        for ex in execution.restore(str(self.root)):
            self.wait(ex)
        self.assertEqual(self.ran(), ["q1", "q2"])                            # q2 is not started a second time

    def test_a_queue_s_records_are_of_a_version_an_older_nullius_leaves_alone(self):
        q1, q2 = self.launch("true", "true")
        self.wait(q1); self.wait(q2)
        rec = json.loads((self.root / "q2" / "run.json").read_text())
        self.assertEqual((rec["version"], rec["queue"]), (execution.QUEUE_VERSION, "one-launch"))
        self.assertGreater(rec["version"], execution.VERSION)
        with patch.object(execution, "QUEUE_VERSION", execution.VERSION):     # as a Nullius from before queues reads it
            self.assertRaisesRegex(ValueError, "a later Nullius", execution.recorded, str(self.root / "q2"))
        plan = json.loads((self.root / "q1" / "plan.json").read_text())
        (self.root / "q1" / "plan.json").write_text(json.dumps(dict(plan, go_on=True)))
        self.assertRaisesRegex(ValueError, "a suite's joined plan, of a design that was dropped", execution.recorded, str(self.root / "q1"))

    def lost(self, script="sleep 3", then=("true",)):
        """q1 under way, its process alive, Nullius killed, and its plan not to be read back at the restart."""
        self.assertEqual(self.killed([script, *then], "q1/run.json", r're:"pid": \d'), -9)
        self.plan = (self.root / "q1" / "plan.json").read_text()
        (self.root / "q1" / "plan.json").write_text("{")
        execution.restore(str(self.root))
        return [next(e for e in execution.EXECUTIONS.values() if e.plan.name == n) for n in ("q1", "q2")]

    def test_a_run_whose_plan_cannot_be_read_back_holds_the_next_one_until_its_process_is_gone(self):
        q1, q2 = self.lost()
        time.sleep(1)
        self.assertEqual((self.ran(), q1.state, q2.state), (["q1"], "running", "preparing"))     # q1's part runs on: q2 does not start
        self.assertTrue(q1.lost and execution.queue_open(q2))
        self.assertEqual([e.plan.name for e in execution.queue_of(q2)], ["q1", "q2"])            # on the launch, under its Stop
        self.assertRaisesRegex(ValueError, "stop", execution.delete, ["q1", "q2"], str(self.tmp / "ws"), str(self.root))
        self.wait(q1, 20)
        self.assertEqual(self.wait(q2, 20).state, "done")
        rec = json.loads((self.root / "q1" / "run.json").read_text())
        self.assertEqual((rec["state"], q1.state, self.ran()), ("failed", "failed", ["q1", "q2"]))
        self.assertGreaterEqual(json.loads((self.root / "q2" / "run.json").read_text())["started"], rec["finished"])
        self.assertIn("could not be picked up again", rec["error"])
        self.assertIn("the runs after it go on", (self.root / "q1" / "nullius.log").read_text())
        execution.EXECUTIONS.clear()                                          # the restart after: still one of its launch
        self.assertEqual(execution.restore(str(self.root)), [])
        self.assertEqual({e.plan.name: (e.state, bool(e.lost)) for e in execution.EXECUTIONS.values()}, {"q1": ("failed", True), "q2": ("done", False)})
        self.assertEqual(execution.delete(["q1", "q2"], str(self.tmp / "ws"), str(self.root))["stays"], [])

    def test_a_plan_that_can_be_read_again_is_picked_up_not_failed(self):
        q1, q2 = self.lost()
        time.sleep(0.3)
        (self.root / "q1" / "plan.json").write_text(self.plan)                # unreadable once
        for _ in range(100):
            q1 = next(e for e in execution.EXECUTIONS.values() if e.plan.name == "q1")
            if not q1.lost:
                break
            time.sleep(0.05)
        self.assertEqual((self.wait(q1, 20).state, self.wait(q2, 20).state, self.ran()), ("done", "done", ["q1", "q2"]))

    def test_the_stop_of_a_queue_ends_a_run_held_without_its_plan(self):
        q1, q2 = self.lost("sleep 30")
        self.assertTrue(execution.stop(q2))
        self.wait(q1, 20); self.wait(q2, 20)
        self.assertEqual((json.loads((self.root / "q1" / "run.json").read_text())["state"], q2.state, self.ran()), ("stopped", "stopped", ["q1"]))
        self.assertEqual(execution._in_folder(q1.dir), [])
        self.assertFalse(execution.queue_open(q2))

    def test_a_stop_that_cannot_be_saved_tells_no_run(self):
        q1, q2 = self.launch("sleep 30", "true")
        self.until_recorded(q1, "running")
        real = execution.ondisk.write_whole
        def full(path, *a, **kw):
            if str(path).endswith(execution.QUEUE_STOP):
                raise OSError(28, "No space left on device")
            return real(path, *a, **kw)
        with patch.object(execution.ondisk, "write_whole", full):
            self.assertFalse(execution.stop(q1))
        time.sleep(0.2)
        self.assertEqual((q1.state, q2.state), ("running", "preparing"))      # none was told: none ends without the flag
        self.assertTrue(execution.stop(q1))
        self.assertEqual([self.wait(e).state for e in (q1, q2)], ["stopped", "stopped"])

    def test_a_run_again_that_finished_is_not_stopped_by_the_old_flag_at_a_restart(self):
        q1, q2 = runs = self.launch("sleep 30", "true")
        self.until_recorded(q1, "running")
        execution.stop(q1)
        for ex in runs:
            self.wait(ex)
        q1.again(dict(self.AGAIN, script="true"))
        self.assertEqual(self.wait(q1).state, "done")
        rec = json.loads((self.root / "q1" / "run.json").read_text())
        (self.root / "q1" / "run.json").write_text(json.dumps(dict(rec, state="running", finished=None)))   # killed between its part's end and its own
        self.assertTrue((self.root / "q1" / execution.QUEUE_STOP).exists())
        execution.EXECUTIONS.clear()
        back, = execution.restore(str(self.root))
        self.assertEqual((back.plan.name, self.wait(back).state), ("q1", "done"))

    def test_a_name_another_launch_took_neither_holds_the_queue_nor_gets_its_stop(self):
        q1, q2 = self.launch("true", "true")
        self.wait(q1); self.wait(q2)
        execution.delete(["q1"], str(self.tmp / "ws"), str(self.root))       # the queue closed: each run is its own
        other = execution.Execution(execution.Plan(name="q1", script="true", queue="another-launch", queue_runs=["q1"]), root=str(self.root))
        self.wait(execution.start_all([other])[0])
        self.assertFalse(execution.queue_open(q2))
        execution.deletable(["q2"], str(self.root))
        rec = json.loads((self.root / "q2" / "run.json").read_text())
        (self.root / "q2" / "run.json").write_text(json.dumps(dict(rec, state="running")))     # its end unsaved: a Stop would be saved
        self.assertTrue(execution.stop(q2))
        self.assertFalse((self.root / "q1" / execution.QUEUE_STOP).exists())  # not in the other launch's folder

    def test_a_name_reserved_by_another_launch_with_no_record_yet_does_not_get_the_stop(self):
        q1, q2 = self.launch("true", "true")
        self.wait(q1); self.wait(q2)
        execution.delete(["q1"], str(self.tmp / "ws"), str(self.root))
        other = [execution.Execution(execution.Plan(name="q1", script="true", queue="another-launch", queue_runs=["q1"]), root=str(self.root))]
        execution.reserve(other)                                              # its folder is there, its first record is not
        self.assertFalse((self.root / "q1" / "run.json").exists())
        rec = json.loads((self.root / "q2" / "run.json").read_text())
        (self.root / "q2" / "run.json").write_text(json.dumps(dict(rec, state="running")))     # a Stop would be saved
        self.assertTrue(execution.stop(q2))
        self.assertFalse((self.root / "q1" / execution.QUEUE_STOP).exists())
        self.assertEqual(self.wait(execution.start_all(other, reserved=True)[0]).state, "done")   # and it starts as reserved

    def test_a_run_again_held_without_its_plan_does_not_take_the_old_stop(self):
        q1, q2 = runs = self.launch("sleep 30", "true")
        self.until_recorded(q1, "running")
        execution.stop(q1)
        for ex in runs:
            self.wait(ex)
        q1.again(dict(self.AGAIN))
        self.until_recorded(q1, "running")
        for _ in range(200):
            if execution._in_folder(q1.dir): break
            time.sleep(0.02)
        (self.root / "q1" / "plan.json").write_text("{")
        execution.EXECUTIONS.clear()                                          # Nullius restarted: the flag of the Stop before is still there
        execution.restore(str(self.root))
        held = next(e for e in execution.EXECUTIONS.values() if e.plan.name == "q1")
        time.sleep(0.5)
        self.assertEqual((bool(held.lost), held.rerunning(), held.state, json.loads((self.root / "q1" / "run.json").read_text())["state"]),
                         (True, True, "running", "running"))
        self.assertTrue(execution.stop(held))                                 # its own Stop ends it
        self.wait(held, 20); q1.stop(); self.wait(q1, 20)
        self.assertEqual(held.state, "stopped")

    def test_a_queue_is_open_by_its_records_not_by_what_this_process_holds(self):
        q1, q2 = self.launch("true", "true")
        self.wait(q1); self.wait(q2)
        rec = json.loads((self.root / "q2" / "run.json").read_text())
        (self.root / "q2" / "run.json").write_text(json.dumps(dict(rec, state="running")))
        execution.EXECUTIONS.pop(q2.id)                                       # not held here
        self.assertTrue(execution.queue_open(q1))
        self.assertRaisesRegex(ValueError, "stop", execution.deletable, ["q1"], str(self.root))
        (self.root / "q2" / "run.json").write_text(json.dumps(rec))
        self.assertFalse(execution.queue_open(q1))

    def test_a_waiting_run_reads_its_key_as_its_turn_comes(self):
        gate, env = self.tmp / "gate", dict(os.environ, MY_KEY="at-launch")
        plans = self.plans([f"while [ ! -e {gate} ]; do sleep 0.02; done", "true"])
        for p in plans:
            p.key_var = "MY_KEY"
        q1, q2 = execution.start_all([execution.Execution(p, root=str(self.root), env=env) for p in plans])
        self.until_recorded(q1, "running")
        env["MY_KEY"] = "set-since"                                           # changed in Settings while q2 waited
        gate.write_text("")
        self.wait(q2)
        self.assertEqual((q1._key, q2._key), ("at-launch", "set-since"))
