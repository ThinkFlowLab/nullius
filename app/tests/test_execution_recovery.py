"""Recovering runs after a restart: records, processes, results and exactly-once launches."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from nullius import execution

from tests.execution_support import Base, HostBase, gone

APP = str(Path(__file__).resolve().parents[1])


class Restart(Base):
    """A run outlives Nullius: the record on disk, the part still running
    detached, and restore() picking it up."""

    def abandon(self, ex):
        """What a dead Nullius looks like to the run: its thread never acts again
        - a look it had in flight answered or not, it writes no record and no log."""
        ex._sh = lambda *a, **k: threading.Event().wait() or (0, "")
        ex._save = lambda: None; ex.log = lambda line: None
        execution.EXECUTIONS.clear()

    def recorded(self, d, key):
        for _ in range(200):
            try:
                v = json.loads((d / "run.json").read_text()).get(key)
                if v:
                    return v
            except (OSError, ValueError):
                pass
            time.sleep(0.02)
        self.fail(f"{key} never recorded")

    def test_a_running_part_is_followed_again_after_a_restart(self):
        d = self.tmp / "r"
        parts = [{"id": "slow", "label": "slow run", "script": "sleep 0.6; echo slow done"}, {"id": "next", "label": "next run", "script": "echo next"}]
        ex = execution.Execution(execution.Plan(name="r", script="", parts=parts), root=str(self.tmp)).start()
        self.until(ex, "running"); self.recorded(d, "pid")
        rec = json.loads((d / "run.json").read_text()); self.assertEqual((rec["state"], rec["part"]), ("running", 0))
        self.abandon(ex)                                       # Nullius goes away; the process on the target lives on
        back = execution.restore(str(self.tmp))
        self.assertEqual([e.plan.name for e in back], ["r"]); again = back[0]
        self.wait(again)
        self.assertEqual((again.state, again.exit_code), ("done", 0), again.lines)
        text = "\n".join(again.lines)
        self.assertIn("Nullius is back; picking the run up at slow run", text); self.assertIn("slow done", text); self.assertIn("next", (d / "run-next.log").read_text())

    def test_a_second_process_on_one_runs_root_resumes_nothing(self):
        """Two Nullius started on one profile: one follows the run, the other
        is refused, and the lock goes with the process that held it."""
        launches = self.tmp / "launches"
        parts = [{"id": "slow", "label": "slow", "script": "sleep 2; echo slow done"},
                 {"id": "next", "label": "next", "script": f"echo launched >> {launches}"}]
        ex = execution.Execution(execution.Plan(name="r", script="", parts=parts), root=str(self.tmp)).start()
        self.until(ex, "running"); self.recorded(self.tmp / "r", "pid")
        self.abandon(ex)                                       # the first Nullius is gone; the part runs on
        child = ("import sys; from nullius import execution; execution.SYNC_EVERY = 0.05\n"
                 "try: back = execution.restore(sys.argv[1])\n"
                 "except execution.Followed: back = None\n"
                 "print(back and [e.plan.name for e in back], flush=True); [e.thread.join(20) for e in back or ()]")
        kids = [subprocess.Popen([sys.executable, "-c", child, str(self.tmp)], env=dict(os.environ, PYTHONPATH=APP),
                                 stdout=subprocess.PIPE, text=True) for _ in range(2)]
        said = sorted(k.communicate(timeout=60)[0].strip() for k in kids)
        log = (self.tmp / "r" / "nullius.log").read_text()
        self.assertEqual(said, ["None", "['r']"], log)                 # one follows it, the other is refused
        self.assertEqual(log.count("Nullius is back"), 1, log)
        self.assertEqual(launches.read_text().split(), ["launched"])
        self.assertEqual(execution.restore(str(self.tmp)), [])        # not refused once that process is gone; the run has ended

    def test_a_trial_line_is_said_once_across_a_restart(self):
        """The trials already said are part of the record: a restart says the
        ones that end after it, not again the ones the log holds already."""
        d, gate = self.tmp / "r", self.tmp / "gate"
        self.addCleanup(lambda: gate.exists() or gate.write_text(""))
        end = lambda n: f'{{"event":"trial.end","trial":"t{n}","task":"task-{n}","outcome":"resolved","reward":1.0}}'
        parts = [{"id": "a", "label": "a", "script": f"mkdir -p $NULLIUS_JOBS/r-a; printf '%s\\n' '{end(1)}' '{end(2)}' >> $NULLIUS_JOBS/r-a/events.jsonl"},
                 {"id": "b", "label": "b", "script": f"while [ ! -e {gate} ]; do sleep 0.02; done; mkdir -p $NULLIUS_JOBS/r-b; echo '{end(3)}' >> $NULLIUS_JOBS/r-b/events.jsonl"}]
        ex = execution.Execution(execution.Plan(name="r", script="", parts=parts), root=str(self.tmp)).start()
        for _ in range(500):                                   # a said, b launched: the record of a run between trials
            rec = json.loads((d / "run.json").read_text())
            if rec["part"] == 1 and rec["pid"]:
                break
            time.sleep(0.02)
        self.assertEqual([l for l in ex.lines if "task-" in l], ["  ✓ r-a · task-1 · resolved · reward 1.0", "  ✓ r-a · task-2 · resolved · reward 1.0"])
        self.abandon(ex)
        again = execution.restore(str(self.tmp))[0]
        gate.write_text(""); self.wait(again)
        self.assertEqual((again.state, again.exit_code), ("done", 0), again.lines)
        said = ["  ✓ r-a · task-1 · resolved · reward 1.0", "  ✓ r-a · task-2 · resolved · reward 1.0", "  ✓ r-b · task-3 · resolved · reward 1.0"]
        self.assertEqual([l for l in again.lines if "task-" in l], said)
        self.assertEqual([l for l in (d / "nullius.log").read_text().splitlines() if "task-" in l], said)
        # a record from before the trials were kept loads, with none said yet
        old = json.loads((d / "run.json").read_text()); old.pop("feeds")
        before = execution.Execution(execution.Plan(name="r", script="", parts=parts), root=str(self.tmp), record=old)
        before._trial_lines()
        self.assertEqual(len([l for l in before.lines if "task-" in l]), 6)

    END = '{"event":"trial.end","trial":"t%d","task":"task-%d","outcome":"resolved","reward":1.0}\n'

    def said(self, d):
        return [l.split(" · ")[1] for l in (d / "nullius.log").read_text().splitlines() if "task-" in l]

    def test_a_restart_in_the_middle_of_a_feed_says_each_trial_once(self):
        """The record holds how far each feed was read, not the trials: it is as
        large after 300 trial ends as after one, and a restart reads on from there."""
        d = self.tmp / "r"; feed = d / "jobs" / "r-a" / "events.jsonl"; feed.parent.mkdir(parents=True)
        ex = execution.Execution(execution.Plan(name="r", script="true"), root=str(self.tmp))
        sizes = []
        for n in range(1, 301):
            with open(feed, "a") as fh:
                fh.write('{"event":"trial.phase","trial":"t%d"}\n' % n + self.END % (n, n))
            ex._trial_lines(); sizes.append((d / "run.json").stat().st_size)
        rec = json.loads((d / "run.json").read_text())
        self.assertEqual((rec["version"], rec["feeds"], "seen_trials" in rec), (execution.VERSION, {"r-a": feed.stat().st_size}, False))
        self.assertLessEqual(sizes[-1] - sizes[0], len(str(feed.stat().st_size)))   # the position's own digits, nothing per trial
        half = self.END % (301, 301)
        with open(feed, "a") as fh:
            fh.write(half[:40])                                 # a line the feed's writer is in the middle of
        ex._trial_lines(); execution.EXECUTIONS.clear()
        back = execution.Execution(execution.Plan.from_dict(execution.recorded(str(d))[1]), root=str(self.tmp), record=execution.recorded(str(d))[0])
        with open(feed, "a") as fh:
            fh.write(half[40:] + self.END % (302, 302))
        back._trial_lines(); back._trial_lines()
        self.assertEqual(self.said(d), [f"task-{n}" for n in range(1, 303)])

    class Gone(BaseException):
        """Nullius killed."""

    def gone_after(self, ex, n, during=None):
        """``ex._trial_lines()`` with Nullius killed as it opens the log for its
        trial line ``n + 1``; ``during(path)`` first at each feed it opens."""
        real, log, opened = open, ex.log_path, [0]

        def opener(path, mode="r", *a, **k):
            if str(path) == log and "a" in mode:
                opened[0] += 1
                if opened[0] > n:
                    raise self.Gone()
            elif during and str(path).endswith("events.jsonl"):
                during(path)
            return real(path, mode, *a, **k)
        with patch.object(execution, "open", opener, create=True):
            try:
                ex._trial_lines()
            except self.Gone:
                pass
        execution.EXECUTIONS.clear()

    def restarted(self, d, redact=()):
        rec, plan = execution.recorded(str(d))
        ex = execution.Execution(execution.Plan.from_dict(plan), root=str(self.tmp), record=rec)
        ex._redact = list(redact)
        return ex

    def two_jobs(self, d, a="r-a", b="r-b", redact=()):
        """A run that said task-1, with three more ends in job ``a`` and one in ``b``."""
        (d / "jobs" / a).mkdir(parents=True); (d / "jobs" / b).mkdir()
        ex = execution.Execution(execution.Plan(name=d.name, script="true"), root=str(self.tmp)); ex._redact = list(redact)
        (d / "jobs" / a / "events.jsonl").write_text(self.END % (1, 1)); ex._trial_lines()
        with open(d / "jobs" / a / "events.jsonl", "a") as fh:
            fh.write("".join(self.END % (n, n) for n in (2, 3, 4)))
        (d / "jobs" / b / "events.jsonl").write_text(self.END % (9, 9))
        return ex

    def test_nullius_gone_at_any_line_of_a_batch_says_each_trial_once(self):
        """Killed before, between or after a batch's lines, a line half written
        too, then a record saved before the restart's first look: each once."""
        for n in range(5):
            with self.subTest(n):
                d = self.tmp / f"r{n}"; ex = self.two_jobs(d)
                self.gone_after(ex, n)
                if n < 4:
                    with open(d / "nullius.log", "a") as fh:
                        fh.write("  ✓ r-")                      # the next line, cut short
                self.restarted(d)._save(); execution.EXECUTIONS.clear()
                back = self.restarted(d); back._trial_lines(); back._trial_lines()
                self.assertEqual(self.said(d), ["task-1", "task-2", "task-3", "task-4", "task-9"])

    def test_two_jobs_said_alike_each_keep_their_line(self):
        secrets = ("SECRETVALUE1", "SECRETVALUE2")
        d = self.tmp / "r"
        ex = execution.Execution(execution.Plan(name="r", script="true"), root=str(self.tmp)); ex._redact = list(secrets); ex._save()
        for s in secrets:
            (d / "jobs" / f"r-{s}").mkdir(parents=True); (d / "jobs" / f"r-{s}" / "events.jsonl").write_text(self.END % (1, 1))
        self.gone_after(ex, 1)
        back = self.restarted(d, secrets); back._trial_lines()
        self.assertEqual((d / "nullius.log").read_text().splitlines(), ["  ✓ r-[REDACTED] · task-1 · resolved · reward 1.0"] * 2)

    def test_a_part_line_like_a_trial_line_is_not_taken_for_it(self):
        d = self.tmp / "r"; ex = self.two_jobs(d)
        ex.log("  ✓ r-a · task-2 · resolved · reward 1.0")       # a part printed it
        self.gone_after(ex, 0)
        back = self.restarted(d); back._trial_lines()
        self.assertEqual(self.said(d), ["task-1", "task-2", "task-2", "task-3", "task-4", "task-9"])

    def test_a_record_saved_during_the_first_look_after_a_restart_keeps_what_was_said(self):
        d = self.tmp / "r"; ex = self.two_jobs(d)
        self.gone_after(ex, 1)
        back = self.restarted(d)

        def stop(path):                                         # a Stop from the page as the look reads a feed
            t = threading.Thread(target=back.stop); t.start(); t.join(5)
            raise self.Gone()
        self.gone_after(back, 99, during=stop)
        again = self.restarted(d); again._trial_lines()
        self.assertEqual(self.said(d), ["task-1", "task-2", "task-3", "task-4", "task-9"])

    def test_a_feed_away_at_the_first_look_is_said_once_when_back(self):
        d = self.tmp / "r"; ex = self.two_jobs(d)
        self.gone_after(ex, 1)
        feed = d / "jobs" / "r-a" / "events.jsonl"; feed.rename(d / "away")
        back = self.restarted(d); back._trial_lines()
        (d / "away").rename(feed); execution.EXECUTIONS.clear()
        again = self.restarted(d); again._trial_lines()
        self.assertEqual(self.said(d), ["task-1", "task-2", "task-9", "task-3", "task-4"])

    def failing(self, saves, appends):
        """The record's writes and the log's appends, numbered from 1: ``"no"``
        refuses one, ``"gone"`` kills Nullius there."""
        real_write, real_open, n = execution.ondisk.write_whole, open, {"save": 0, "append": 0}

        def refuse(kind, which):
            n[kind] += 1
            if which.get(n[kind]) == "gone":
                raise self.Gone()
            if which.get(n[kind]) == "no":
                raise PermissionError(13, "read-only")

        def write(path, *a, **k):
            if str(path).endswith("run.json"):
                refuse("save", saves)
            return real_write(path, *a, **k)

        def opener(path, mode="r", *a, **k):
            if str(path).endswith("nullius.log") and "a" in mode:
                refuse("append", appends)
            return real_open(path, mode, *a, **k)
        return write, opener

    def test_a_refused_trial_line_is_never_taken_for_the_next(self):
        """Of two lines of one length, the first refused, the second not: Nullius
        gone before its record says neither as said in place of the other."""
        d = self.tmp / "r"; (d / "jobs" / "r-a").mkdir(parents=True)
        ex = execution.Execution(execution.Plan(name="r", script="true"), root=str(self.tmp)); ex._save()
        (d / "jobs" / "r-a" / "events.jsonl").write_text(self.END % (1, 1) + self.END % (2, 2))
        write, opener = self.failing(saves={2: "gone"}, appends={1: "no"})
        with patch.object(execution.ondisk, "write_whole", write), patch.object(execution, "open", opener, create=True):
            try:
                ex._trial_lines()
            except self.Gone:
                pass
        execution.EXECUTIONS.clear()
        back = self.restarted(d); back._trial_lines()
        self.assertEqual(sorted(self.said(d)), ["task-1", "task-2"])

    def test_no_trial_line_is_written_or_repaired_without_its_record(self):
        """A run folder that takes no record: no trial line is written, before a
        batch or after a restart, and a line logged meanwhile is never cut as one."""
        d = self.tmp / "r"; ex = self.two_jobs(d)
        with patch.object(execution.ondisk, "write_whole", side_effect=PermissionError(13, "read-only")):
            ex._trial_lines()
        self.assertEqual(self.said(d), ["task-1"])
        self.gone_after(ex, 0)                                  # gone with its record kept, before its first line
        with patch.object(execution.ondisk, "write_whole", side_effect=PermissionError(13, "read-only")):
            back = self.restarted(d)
            back.log("  a part's line, longer than the trial lines it follows, and whole")
        execution.EXECUTIONS.clear()
        again = self.restarted(d); again._trial_lines()
        self.assertEqual(self.said(d), ["task-1", "task-2", "task-3", "task-4", "task-9"])

    def test_a_cut_the_log_cannot_repair_now_is_repaired_at_the_next_restart(self):
        d = self.tmp / "r"; ex = self.two_jobs(d)
        self.gone_after(ex, 0)
        with open(d / "nullius.log", "ab") as fh:
            fh.write("  ✓".encode()[:3])                        # inside the mark's bytes
        with patch.object(execution.os, "truncate", side_effect=PermissionError(13, "read-only")):
            back = self.restarted(d)
            self.assertIn("pending", json.loads((d / "run.json").read_text()))
        execution.EXECUTIONS.clear()
        again = self.restarted(d); again._trial_lines()
        self.assertEqual(self.said(d), ["task-1", "task-2", "task-3", "task-4", "task-9"])

    def test_a_look_after_storage_returns_says_each_trial_once(self):
        """Restored where the lines a dead Nullius left could not be settled - the
        record refused, or a cut line it could not take out - the same process
        says each trial once when storage takes them again, and shows no cut line."""
        for refused in ("record", "cut"):
            with self.subTest(refused):
                d = self.tmp / refused; ex = self.two_jobs(d)
                self.gone_after(ex, 1)
                if refused == "cut":
                    with open(d / "nullius.log", "ab") as fh:
                        fh.write("  ✓".encode()[:3])
                with patch.object(execution.ondisk, "write_whole", side_effect=PermissionError(13, "read-only")) if refused == "record" else \
                        patch.object(execution.os, "truncate", side_effect=PermissionError(13, "read-only")):
                    back = self.restarted(d); back._trial_lines()
                back._trial_lines(); back._trial_lines()
                self.assertEqual(self.said(d), ["task-1", "task-2", "task-3", "task-4", "task-9"])
                self.assertNotIn("\ufffd", "\n".join(back.lines))

    def test_a_part_line_read_while_trial_lines_are_unsettled_is_in_the_log(self):
        """A part's line read after the record refused to settle a dead Nullius's
        lines, and its offset saved: it is in the log, whatever comes next."""
        d = self.tmp / "r"; ex = self.two_jobs(d)
        self.gone_after(ex, 1)
        with patch.object(execution.ondisk, "write_whole", side_effect=PermissionError(13, "read-only")):
            back = self.restarted(d)
        back._read("a part's own line"); back.log_offset = 18; back._save()
        execution.EXECUTIONS.clear()
        again = self.restarted(d); again._trial_lines()
        self.assertIn("a part's own line", (d / "nullius.log").read_text().splitlines())
        self.assertEqual(sorted(self.said(d)), ["task-1", "task-2", "task-3", "task-4", "task-9"])

    def test_a_part_ends_only_once_its_last_output_and_trials_are_said(self):
        """A part that has ended, followed while a dead Nullius's trial lines
        cannot be settled: its end waits until they are, and its last line is said."""
        d = self.tmp / "r"; ex = self.two_jobs(d)
        self.gone_after(ex, 1)
        (d / "run-a.log").write_text("the part's last line\n"); (d / "run-a.exit").write_text("0")
        real, refused = execution.ondisk.write_whole, [0]

        def write(path, *a, **k):                               # the record refused at the first three tries
            if str(path).endswith("run.json") and refused[0] < 3:
                refused[0] += 1
                raise PermissionError(13, "read-only")
            return real(path, *a, **k)
        with patch.object(execution.ondisk, "write_whole", write):
            back = self.restarted(d)
            rc = back._follow({"id": "a", "label": "a", "script": "true"})
        self.assertEqual(rc, 0)
        self.assertIn("the part's last line", (d / "nullius.log").read_text().splitlines())
        self.assertEqual(self.said(d), ["task-1", "task-2", "task-3", "task-4", "task-9"])

    def test_a_log_that_cannot_be_read_keeps_its_trial_lines_pending(self):
        d = self.tmp / "r"; ex = self.two_jobs(d)
        self.gone_after(ex, 1)
        real = open

        def opener(path, mode="r", *a, **k):
            if str(path).endswith("nullius.log") and "b" in mode:
                raise PermissionError(13, "write-only")
            return real(path, mode, *a, **k)
        with patch.object(execution, "open", opener, create=True):
            back = self.restarted(d); back._trial_lines()
        self.assertIn("pending", json.loads((d / "run.json").read_text()))
        back._trial_lines(); back._trial_lines()
        self.assertEqual(self.said(d), ["task-1", "task-2", "task-3", "task-4", "task-9"])

    def test_a_stop_is_never_written_onto_a_cut_line(self):
        """A Stop while a cut trial line could not be taken out: the Stop is
        recorded at once, its line written whole once the cut one is out."""
        d = self.tmp / "r"; ex = self.two_jobs(d)
        self.gone_after(ex, 1)
        with open(d / "nullius.log", "ab") as fh:
            fh.write("  ✓".encode()[:3])
        with patch.object(execution.os, "truncate", side_effect=PermissionError(13, "read-only")):
            back = self.restarted(d)
            back.stop()
        self.assertEqual(json.loads((d / "run.json").read_text())["state"], "stopping")
        back._trial_lines()
        log = (d / "nullius.log").read_bytes().decode("utf-8").splitlines()
        self.assertIn("— stop requested", log)
        self.assertEqual(self.said(d), ["task-1", "task-2", "task-3", "task-4", "task-9"])

    def test_the_plan_and_each_script_are_written_once(self):
        """``plan.json`` holds the plan and the recipe, the scripts are their own
        files, and a trial end rewrites none of them."""
        d = self.tmp / "r"
        parts = [{"id": "a", "label": "a", "script": f"mkdir -p $NULLIUS_JOBS/r-a; printf '%s' '{self.END % (1, 1)}' >> $NULLIUS_JOBS/r-a/events.jsonl"},
                 {"id": "b", "label": "b", "script": "echo b\n"}]
        plan = execution.Plan(name="r", script="echo whole", parts=parts + [{"id": "none", "label": "none"}], recipe={"benchmark": "demo"})
        ex = execution.Execution(plan, root=str(self.tmp)); ex._save()
        first = {n: ((d / n).stat().st_ino, (d / n).stat().st_mtime_ns) for n in ("plan.json", "run.sh", "run-a.sh", "run-b.sh")}
        time.sleep(0.01)
        self.wait(ex.start())
        self.assertEqual((ex.state, self.said(d)), ("done", ["task-1"]), ex.lines)
        # a launch here never opens a script again: one cut short would leave it empty for the record to read back
        self.assertEqual({n: ((d / n).stat().st_ino, (d / n).stat().st_mtime_ns) for n in first}, first)
        saved = json.loads((d / "plan.json").read_text())
        self.assertEqual((saved["recipe"], "script" in saved, saved["parts"]), ({"benchmark": "demo"}, False, [{"id": "a", "label": "a"}, {"id": "b", "label": "b"}, {"id": "none", "label": "none", "script": ""}]))
        self.assertNotIn("plan", json.loads((d / "run.json").read_text()))
        self.assertEqual([(d / n).read_text() for n in ("run.sh", "run-a.sh", "run-b.sh")], ["echo whole\n", parts[0]["script"] + "\n", "echo b\n"])
        execution.EXECUTIONS.clear(); execution.restore(str(self.tmp))
        back = execution.EXECUTIONS[ex.id].plan
        self.assertEqual((back.recipe, back.script, back.steps()), ({"benchmark": "demo"}, "echo whole\n", [dict(parts[0], script=parts[0]["script"] + "\n"), parts[1]]))
        self.assertFalse((d / "run-none.sh").exists())

    def test_a_record_from_before_the_plan_file_restores_and_resumes(self):
        """A run folder written before ``version``: its plan and scripts in
        ``run.json`` with the trials it said. It waits again at its pause, runs
        on, says only the trial that ended since, and is recorded as runs are now."""
        d = self.tmp / "r"; feed = d / "jobs" / "r-a" / "events.jsonl"; feed.parent.mkdir(parents=True)
        feed.write_text("".join(self.END % (n, n) for n in (1, 2, 3)))
        parts = [{"id": "a", "label": "a", "script": "exit 2"},
                 {"id": "b", "label": "b", "script": f"mkdir -p $NULLIUS_JOBS/r-b; printf '%s' '{self.END % (4, 4)}' >> $NULLIUS_JOBS/r-b/events.jsonl"}]
        plan = execution.Plan(name="r", script="exit 2", parts=parts, recipe={"benchmark": "demo"}).to_dict()
        (d / "run.json").write_text(json.dumps({
            "id": "r-1", "plan": plan, "state": "paused", "step": "run", "part": 1, "pid": None, "log_offset": 0, "exit_code": None, "error": None,
            "question": "a exited 2. Continue with b, or stop?", "ends": {"a": {"rc": 2, "at": 1.0, "label": "a"}}, "started": 1.0, "finished": None,
            "harbor": "harbor", "tasks_on_target": "", "app_on_target": "", "catalogue_on_target": "", "workspace": "", "launched": "a",
            "seen_trials": [["r-a", "t1"], ["r-a", "t2"]]}, indent=1))
        again = execution.restore(str(self.tmp))[0]
        self.assertEqual((again.id, again.plan.recipe, again.plan.steps()), ("r-1", {"benchmark": "demo"}, parts))
        self.until(again, "paused"); again.continue_(); self.wait(again)
        self.assertEqual((again.state, self.said(d)), ("done", ["task-3", "task-4"]), again.lines)
        rec, saved = execution.recorded(str(d))
        self.assertEqual((rec["version"], "plan" in rec, "seen_trials" in rec, sorted(rec["feeds"])), (execution.VERSION, False, False, ["r-a", "r-b"]))
        self.assertEqual(execution.Plan.from_dict(saved).steps(), [dict(p, script=p["script"] + "\n") for p in parts])
        execution.EXECUTIONS.clear(); execution.restore(str(self.tmp))
        execution.EXECUTIONS["r-1"]._trial_lines()
        self.assertEqual(self.said(d), ["task-3", "task-4"])

    def test_a_pause_waits_again_after_a_restart(self):
        parts = [{"id": "a", "label": "a", "script": "exit 2"}, {"id": "b", "label": "b", "script": "echo b"}]
        ex = execution.Execution(execution.Plan(name="r", script="", parts=parts), root=str(self.tmp)).start()
        self.until_recorded(ex, "paused"); self.abandon(ex)
        again = execution.restore(str(self.tmp))[0]
        self.until(again, "paused"); self.assertIn("a exited 2", again.question)
        again.continue_(); self.wait(again)
        self.assertEqual(again.state, "done"); self.assertIn("b", (self.tmp / "r" / "run-b.log").read_text())

    def test_an_ended_runs_log_is_read_when_its_page_asks_not_at_start(self):
        from unittest import mock
        ex = self.wait(execution.Execution(execution.Plan(name="fin", script="echo said-once"), root=str(self.tmp)).start())
        execution.EXECUTIONS.clear()
        with mock.patch.object(execution, "progress") as prog:
            execution.restore(str(self.tmp))
            prog.parse.assert_not_called()                          # nothing of the log read at start-up
        again = execution.EXECUTIONS[ex.id]
        self.assertIn("said-once", "\n".join(again.lines))          # read on first asking, all of it
        self.assertEqual(again.summary()["lines"], len(again.lines))

    def test_a_record_from_before_the_fixed_endpoint_still_restores(self):
        """A plan written before ``base_url`` loads with none, and goes on with the
        settings it named."""
        old = execution.Plan(name="old", script="true", model="m").to_dict(); del old["base_url"]
        self.assertEqual((old["key_var"], old["url_var"]), ("MODEL_API_KEY", "MODEL_API_URL"))
        (self.tmp / "old").mkdir()
        (self.tmp / "old" / "run.json").write_text(json.dumps({"id": "old-1", "plan": old, "state": "done", "exit_code": 0}))
        execution.restore(str(self.tmp), env={"MODEL_API_KEY": "sk-router-0123456789", "MODEL_API_URL": "https://router.example/v1"})
        ex = execution.EXECUTIONS["old-1"]
        self.assertEqual((ex.state, ex.plan.base_url), ("done", ""))
        self.assertEqual((ex._key, ex._url), ("sk-router-0123456789", "https://router.example/v1"))


class CrashBetweenParts(Base):
    """Nullius can die at any instant. Each record a run saves after its
    first part ended - with the run directory as it was at that save - is
    restored on its own, and must end as the run did uninterrupted: asked
    where it was asked, nothing asked once answered, each part's own result."""

    def live(self, parts):
        """The run uninterrupted, a Continue for its pause; every save kept
        with a copy of the run directory: (the run, the records, the pid each
        part ran as, how many records came before the Continue)."""
        snaps = self.tmp / "snaps"
        ex = execution.Execution(execution.Plan(name="r", script="", parts=parts), root=str(self.tmp / "live"))
        records, pids, real_save, real_launch = [], {}, ex._save, ex._launch
        def save(*a, **k):
            saved = real_save(*a, **k)
            dest = snaps / str(len(records)) / "r"
            shutil.copytree(ex.dir, dest)
            records.append(json.loads((dest / "run.json").read_text()))
            return saved
        def launch(part):
            ok = real_launch(part); pids[part["id"]] = ex.pid
            return ok
        ex._save, ex._launch = save, launch
        ex.start()
        answered = None
        for _ in range(500):
            if not ex.thread.is_alive():
                break
            if any(r["state"] == "paused" for r in records) and answered is None:
                answered = len(records); ex.continue_()
            ex.thread.join(0.02)
        self.wait(ex)
        return ex, records, pids, answered

    def drive(self, ex):
        """A restored run to its end, answering a pause as the live one was: (the run, whether it asked)."""
        asked = False
        for _ in range(500):
            if not ex.thread.is_alive():
                break
            if ex.state == "paused" and not asked:
                asked = True; ex.continue_()
            ex.thread.join(0.02)
        return self.wait(ex), asked

    def test_a_restart_after_any_save_between_parts_ends_as_the_run_would(self):
        cases = {"both pass": [{"id": "a", "label": "a", "script": "true"}, {"id": "b", "label": "b", "script": "echo b"}],
                 "first fails": [{"id": "a", "label": "a", "script": "exit 2"}, {"id": "b", "label": "b", "script": "echo b"}],
                 "last fails": [{"id": "a", "label": "a", "script": "true"}, {"id": "b", "label": "b", "script": "exit 4"}]}
        for case, parts in cases.items():
            with self.subTest(case):
                self.tmp = Path(tempfile.mkdtemp(prefix="nullius-crash-")); self.addCleanup(shutil.rmtree, self.tmp, True)
                live, records, pids, answered = self.live(parts)
                ends = {k: v["rc"] for k, v in live.ends.items()}
                window = [k for k, rec in enumerate(records) if rec["state"] in execution.ALIVE and "a" in rec["ends"]
                          and (rec["part"] == len(parts) or rec["pid"] != pids[parts[rec["part"]]["id"]])]
                self.assertTrue(window)
                for k in window:
                    execution.EXECUTIONS.clear()
                    back = execution.restore(str(self.tmp / "snaps" / str(k)))
                    self.assertEqual(len(back), 1, (k, records[k]))
                    again, asked = self.drive(back[0])
                    self.assertEqual((again.state, again.exit_code, again.error), (live.state, live.exit_code, live.error), (k, records[k], again.lines))
                    self.assertEqual({p: v["rc"] for p, v in again.ends.items()}, ends, (k, records[k]))
                    self.assertEqual(asked, answered is not None and k < answered, (k, records[k]))
                for k, rec in enumerate(records):
                    # a pid recorded is the pid of the part the record says is running, never one that ended
                    if rec["pid"] is not None:
                        self.assertLess(rec["part"], len(parts), (k, rec))
                        self.assertEqual(rec["pid"], pids[parts[rec["part"]]["id"]], (k, rec))

    def test_a_record_from_before_a_part_s_end_was_one_save_ends_as_the_run_would(self):
        """A record can name part N+1 while holding part N's pid and no ``ends``.
        With only N's exit code on the target, restore resumes the next part."""
        cases = {"both pass": [{"id": "a", "label": "a", "script": "true"}, {"id": "b", "label": "b", "script": "echo b"}],
                 "first fails": [{"id": "a", "label": "a", "script": "exit 2"}, {"id": "b", "label": "b", "script": "echo b"}],
                 "last fails": [{"id": "a", "label": "a", "script": "true"}, {"id": "b", "label": "b", "script": "exit 4"}]}
        for case, parts in cases.items():
            self.tmp = Path(tempfile.mkdtemp(prefix="nullius-old-")); self.addCleanup(shutil.rmtree, self.tmp, True)
            live, _, pids, _ = self.live(parts)
            ran = self.tmp / "live" / "r"
            for n in range(len(parts)):                                 # the save as part n ended
                for with_ends in (True, False):
                    with self.subTest(case, ended=parts[n]["id"], ends=with_ends):
                        d = self.tmp / f"old-{n}-{with_ends}" / "r"; d.mkdir(parents=True)
                        for p in parts[:n + 1]:                         # what the old launcher left: no pid file
                            for ext in ("sh", "log", "exit"):
                                shutil.copy(ran / f"run-{p['id']}.{ext}", d / f"run-{p['id']}.{ext}")
                        rec = {"id": "r-1", "plan": execution.Plan(name="r", script="", parts=parts).to_dict(), "state": "running", "step": "run",
                               "part": n + 1, "pid": pids[parts[n]["id"]], "log_offset": (d / f"run-{parts[n]['id']}.log").stat().st_size,
                               "exit_code": None, "error": None, "question": None, "started": live.started, "finished": None,
                               "harbor": "harbor", "tasks_on_target": ""}
                        if with_ends:
                            rec["ends"] = {p["id"]: dict(live.ends[p["id"]]) for p in parts[:n + 1]}
                        (d / "run.json").write_text(json.dumps(rec))
                        execution.EXECUTIONS.clear()
                        back = execution.restore(str(d.parent))
                        self.assertEqual(len(back), 1)
                        again, asked = self.drive(back[0])
                        self.assertEqual((again.state, again.exit_code, again.error), (live.state, live.exit_code, live.error), again.lines)
                        self.assertEqual({p: v["rc"] for p, v in again.ends.items()},
                                         {p: v["rc"] for p, v in live.ends.items() if with_ends or p in [q["id"] for q in parts[n:]]})
                        self.assertEqual(asked, n + 1 < len(parts) and live.ends[parts[n]["id"]]["rc"] != 0)   # asked where the run asked
                        self.assertNotIn("gone without an exit code", "\n".join(again.lines))
                        self.assertEqual([l for l in again.lines if l.startswith("— running ")], ["— running b on this machine"] if n == 0 else [])   # b launched once, or not again


class StaleProcess(Base):
    """A pid kept in a record outlives the process it named: by the time the
    record is read again it can be anybody's. A Stop signals a pid only while
    it still runs the part's script in the run directory."""

    def stranger(self):
        """An unrelated process, a session leader of its own as a part's detached shell is."""
        p = subprocess.Popen(["sleep", "60"], start_new_session=True)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        return p

    def write(self, parts, files, **rec):
        d = self.tmp / "r"; d.mkdir(parents=True, exist_ok=True)
        for name, text in files.items():
            (d / name).write_text(text)
        base = {"id": "r-1", "plan": execution.Plan(name="r", script="", parts=parts).to_dict(), "step": "run", "log_offset": 0,
                "exit_code": None, "error": None, "question": None, "started": time.time(), "finished": None, "harbor": "harbor", "tasks_on_target": ""}
        (d / "run.json").write_text(json.dumps(dict(base, **rec)))
        execution.EXECUTIONS.clear()

    def test_an_old_paused_record_s_pid_is_never_signalled(self):
        """A paused record's ended-part pid must not be signalled on Stop."""
        other = self.stranger()
        parts = [{"id": "a", "label": "a", "script": "exit 2"}, {"id": "b", "label": "b", "script": "echo b"}]
        self.write(parts, {"run-a.sh": "exit 2\n", "run-a.log": "", "run-a.exit": "2\n"}, state="paused", part=1, pid=other.pid,
                   ends={"a": {"rc": 2, "at": time.time(), "label": "a"}}, question="a exited 2. Continue with b, or stop?")
        back = execution.restore(str(self.tmp))
        again = self.until(back[0], "paused")
        record = lambda: json.loads((self.tmp / "r" / "run.json").read_text())
        for _ in range(250):                                                               # the pid is dropped, then saved
            if record()["pid"] is None:
                break
            time.sleep(0.02)
        self.assertIsNone(record()["pid"]); self.assertIsNone(again.pid)                  # the pause's pid dropped: its part ended
        again.stop(); self.wait(again)
        self.assertEqual(again.state, "stopped")
        time.sleep(0.2); self.assertIsNone(other.poll(), "a Stop signalled a process that was not the part's")
        self.assertFalse((self.tmp / "r" / "run-b.log").exists())

    def test_a_running_part_s_pid_given_to_another_process_is_never_signalled(self):
        """The part died while Nullius was away and its pid went to another
        process: a Stop leaves that process alone."""
        other = self.stranger()
        parts = [{"id": "a", "label": "a", "script": "sleep 30"}]
        self.write(parts, {"run-a.sh": "sleep 30\n", "run-a.log": "", "run-a.pid": f"{other.pid}\n"}, state="stopping", part=0, pid=other.pid)
        back = execution.restore(str(self.tmp))
        self.wait(back[0])
        self.assertEqual(back[0].state, "stopped")
        time.sleep(0.2); self.assertIsNone(other.poll(), "a Stop signalled a process that was not the part's")


class CrashAtLaunch(Base):
    """Nullius can die after a part's detached shell has started on the
    target and before its pid is in the record. A restart follows that part
    by the pid it wrote beside its log; it never starts it a second time."""
    CRASH = type("Crash", (Exception,), {})

    def die_after_launching(self, ex, part_id):
        """The run dies the moment the launcher for ``part_id`` has returned:
        the detached shell is running, its pid never saved."""
        real, printed = ex._sh, []
        def sh(command, timeout=600.0, stdin=None):
            out = real(command, timeout, stdin)
            if "setsid nohup" in command and f"run-{part_id}.sh" in command:
                printed.append(int(out[1].strip()))
                ex._save = lambda: None; ex.log = lambda line: None             # nothing more reaches the record or the log
                raise self.CRASH("Nullius is gone")
            return out
        ex._sh = sh
        return printed

    def test_a_part_started_before_its_pid_was_saved_runs_once(self):
        for crashed, settled in (("a", "log"), ("b", "exit")):      # still running at the restart; ended by then
            with self.subTest(crashed):
                root = self.tmp / crashed; marker = root / "ran"
                parts = [{"id": "a", "label": "a", "script": f"echo a >> {marker}; echo a-out; sleep 0.5"},
                         {"id": "b", "label": "b", "script": f"echo b >> {marker}; echo b-out; exit 3"}]
                ex = execution.Execution(execution.Plan(name="r", script="", parts=parts), root=str(root))
                printed = self.die_after_launching(ex, crashed)
                self.wait(ex.start())
                rec = json.loads((root / "r" / "run.json").read_text())
                self.assertEqual((rec["state"], rec["part"], rec["pid"]), ("running", parts.index(next(p for p in parts if p["id"] == crashed)), None))
                for _ in range(1000):                                   # what the target has done by the time Nullius is back
                    if (root / "r" / f"run-{crashed}.{settled}").exists():
                        break
                    time.sleep(0.01)
                else:
                    self.fail(f"run-{crashed}.{settled} never appeared")
                execution.EXECUTIONS.clear()
                back = execution.restore(str(root))
                self.assertEqual(len(back), 1); again = self.wait(back[0])
                self.assertEqual((again.state, again.exit_code, again.error), ("failed", 3, "b exited 3"), again.lines)
                self.assertEqual({p: v["rc"] for p, v in again.ends.items()}, {"a": 0, "b": 3})
                self.assertEqual(marker.read_text(), "a\nb\n")                         # each part ran once
                self.assertIn(f"{crashed}-out", again.lines)                           # its log read from its start
                self.assertIn(f"— following {crashed} again on this machine", again.lines)
                # the pid the detached shell wrote is the one the launcher printed: the one followed, and killed by a Stop
                self.assertEqual(int((root / "r" / f"run-{crashed}.pid").read_text()), printed[0])


class RestoreFindsThePart(Base):
    """A restart that finds a record it cannot take at its word - a part being
    launched, an old record's pid, an old part with no pid file - asks the
    target what is there: the part's claim and pid file, and the processes
    running its script in its run directory."""
    CRASH = type("Crash", (Exception,), {})
    OLD_LAUNCHER = ("cd {d} || exit 1; setsid nohup bash -c 'bash run-{p}.sh </dev/null >run-{p}.log 2>&1; echo $? >run-{p}.exit' "
                    "</dev/null >/dev/null 2>&1 & echo $!")              # A running part without a pid file.

    def setUp(self):
        super().setUp()
        self.marker = self.tmp / "ran"

    def record(self, d, parts, **rec):
        base = {"id": "r-1", "plan": execution.Plan(name="r", script="", parts=parts).to_dict(), "state": "running", "step": "run", "log_offset": 0,
                "exit_code": None, "error": None, "question": None, "started": time.time(), "finished": None, "harbor": "harbor", "tasks_on_target": ""}
        (d / "run.json").write_text(json.dumps(dict(base, **rec)))
        execution.EXECUTIONS.clear()

    def old_part(self, d, part):
        """``part`` started on the target by the launcher from before the pid file."""
        (d / f"run-{part['id']}.sh").write_text(part["script"] + "\n")
        out = subprocess.run(["bash", "-c", self.OLD_LAUNCHER.format(d=d, p=part["id"])], capture_output=True, text=True).stdout
        for _ in range(250):                                                # its detached shell has opened the log
            if (d / f"run-{part['id']}.log").exists():
                return int(out.strip())
            time.sleep(0.02)
        self.fail("the old launcher did not start the part")

    def dead_pid(self):
        p = subprocess.Popen(["true"]); p.wait()
        return p.pid

    def crash_at(self, ex, before_running=False, edit=lambda c: c):
        """The run dies at its first part's launcher: once it has answered, or
        - ``before_running`` - while it is still on its way to the target,
        which it reaches later all the same. (command, stdin) of that launcher."""
        real, sent = ex._sh, []
        def sh(command, timeout=600.0, stdin=None):
            if "setsid nohup" not in command:
                return real(command, timeout, stdin)
            sent.append((edit(command), stdin))
            if not before_running:
                real(edit(command), timeout, stdin)
            ex._save = lambda: None; ex.log = lambda line: None
            raise self.CRASH("Nullius is gone")
        ex._sh = sh
        return sent

    def restored(self, root):
        back = execution.restore(str(root))
        self.assertEqual(len(back), 1)
        self.addCleanup(back[0].stop)
        return back[0]

    def test_a_restart_before_the_part_wrote_its_pid_follows_it_and_never_starts_it_again(self):
        parts = [{"id": "a", "label": "a", "script": f"echo a >> {self.marker}; echo a-out"}]
        ex = execution.Execution(execution.Plan(name="r", script="", parts=parts), root=str(self.tmp))
        # its detached shell slow to write its pid: the restart looks before it has
        self.crash_at(ex, edit=lambda c: c.replace("bash -c 'echo $$ >", "bash -c 'sleep 1; echo $$ >"))
        self.wait(ex.start())
        self.assertFalse((self.tmp / "r" / "run-a.pid").exists())
        again = self.wait(self.restored(self.tmp))
        self.assertEqual((again.state, again.exit_code), ("done", 0), again.lines)
        self.assertEqual(self.marker.read_text(), "a\n")                                     # it ran once
        self.assertIn("a-out", again.lines)
        self.assertIn("— following a again on this machine", again.lines)

    def test_a_launcher_that_reaches_the_target_after_the_restart_started_the_part_starts_nothing(self):
        """Nullius went while the launcher was on its way; the restart found
        nothing and started the part; the launcher then arrives."""
        parts = [{"id": "a", "label": "a", "script": f"echo a >> {self.marker}"}]
        ex = execution.Execution(execution.Plan(name="r", script="", parts=parts), root=str(self.tmp))
        sent = self.crash_at(ex, before_running=True)
        self.wait(ex.start())
        again = self.wait(self.restored(self.tmp))
        self.assertEqual((again.state, again.exit_code), ("done", 0), again.lines)
        command, stdin = sent[0]
        late = subprocess.run(["bash", "-c", command], input=stdin, capture_output=True, text=True).stdout.split()
        for word in late:
            if word.isdigit():
                self.assertTrue(gone(int(word), 10))
        self.assertEqual(self.marker.read_text(), "a\n")                                     # the late launcher started nothing

    def test_a_part_claimed_by_a_launcher_that_never_started_it_is_started_once(self):
        """The claim, and nothing after it - no pid, no process - however long
        the restart waits: the launcher died before it started the part."""
        self.addCleanup(setattr, execution, "LAUNCH_GRACE", execution.LAUNCH_GRACE); execution.LAUNCH_GRACE = 0.6
        d = self.tmp / "r"; d.mkdir()
        parts = [{"id": "a", "label": "a", "script": f"echo a >> {self.marker}"}]
        (d / "run-a.sh").write_text(parts[0]["script"] + "\n"); (d / "run-a.launch").write_text("")
        self.record(d, parts, part=0, pid=None)
        again = self.wait(self.restored(self.tmp))
        self.assertEqual((again.state, again.exit_code), ("done", 0), again.lines)
        self.assertEqual(self.marker.read_text(), "a\n")
        self.assertEqual([l for l in again.lines if l.startswith("— running ")], ["— running a on this machine"])

    def test_an_old_record_saved_as_the_next_part_was_launched_follows_that_part(self):
        """A record names b but holds a's pid, and b has no pid file.
        Restore finds b by its command line, follows it to completion and
        reads its log from the start."""
        for ended in (False, True):
            for with_ends in (True, False):
                with self.subTest(ended=ended, ends=with_ends):
                    root = self.tmp / f"old-{ended}-{with_ends}"; d = root / "r"; d.mkdir(parents=True); gate = root / "gate"
                    self.addCleanup(lambda g=gate: g.exists() or g.write_text(""))                 # b never outlives the test
                    parts = [{"id": "a", "label": "a", "script": "echo a-out"},
                             {"id": "b", "label": "b", "script": f"while [ ! -e {gate} ]; do sleep 0.02; done; echo b-out; exit 0"}]
                    for name, text in (("run-a.sh", "echo a-out\n"), ("run-a.log", "a-out\n"), ("run-a.exit", "0\n")):
                        (d / name).write_text(text)
                    b = self.old_part(d, parts[1])
                    if ended:
                        gate.write_text(""); self.assertTrue(gone(b, 10)); self.assertTrue((d / "run-b.exit").exists())
                    rec = {"part": 1, "pid": self.dead_pid(), "log_offset": len("a-out\n")}
                    if with_ends:
                        rec["ends"] = {"a": {"rc": 0, "at": time.time(), "label": "a"}}
                    self.record(d, parts, **rec)
                    again = self.restored(root)
                    if not ended:                                                    # b runs on while the restart follows it, then ends
                        for _ in range(500):
                            if "— following b again on this machine" in again.lines or not again.thread.is_alive():
                                break
                            time.sleep(0.02)
                        again.thread.join(0.5); gate.write_text("")
                    self.wait(again)
                    self.assertEqual((again.state, again.exit_code, again.error), ("done", 0, None), again.lines)
                    self.assertEqual({p: v["rc"] for p, v in again.ends.items()}, {"a": 0, "b": 0})
                    self.assertIn("b-out", again.lines)                                  # b's log, from its start
                    self.assertNotIn("gone without an exit code", "\n".join(again.lines))
                    self.assertFalse(any(l.startswith("— running ") for l in again.lines))   # b never started again

    def test_an_old_part_gone_without_an_exit_code_fails_and_the_run_goes_on(self):
        """No pid file, no exit code, no process running its script: the part
        is gone, exit 1, as a live run says of a pid that vanished - and the
        run asks, as it would have. So too for a pid since given to another
        process."""
        other = subprocess.Popen(["sleep", "60"], start_new_session=True); self.addCleanup(lambda: (other.kill(), other.wait()))
        parts = [{"id": "a", "label": "a", "script": "echo a-out"}, {"id": "b", "label": "b", "script": "echo b-out"}]
        for case, pid in (("no pid", None), ("a pid now another's", other.pid)):
            with self.subTest(case):
                root = self.tmp / case.replace(" ", "-"); d = root / "r"; d.mkdir(parents=True)
                (d / "run-a.sh").write_text("echo a-out\n"); (d / "run-a.log").write_text("a-out\n")
                self.record(d, parts, part=0, pid=pid)
                again = self.restored(root)
                self.until(again, "paused", 5)
                self.assertIn("a exited 1. Continue with b", again.question)
                self.assertIn("  a is gone without an exit code", again.lines)
                again.continue_(); self.wait(again)
                self.assertEqual({p: v["rc"] for p, v in again.ends.items()}, {"a": 1, "b": 0})
                self.assertIsNone(other.poll())


class RestartOnHost(HostBase):
    """A restart asks the host what a part left in its run directory before
    it trusts the record."""

    def recorded(self, plan, before=False, **fields):
        """``before``: as a Nullius before ``plan.json`` recorded it."""
        ex = execution.Execution(plan, root=str(self.tmp / "runs"), run=self.answer, key="k" * 20)
        ex._save()
        path = self.tmp / "runs" / plan.name / "run.json"
        rec = json.loads(path.read_text()); rec.update(fields)
        if before:
            rec = {k: v for k, v in rec.items() if k not in ("version", "feeds", "caps", "again")}
            rec.update(plan=plan.to_dict(), seen_trials=[]); (path.parent / "plan.json").unlink()
        path.write_text(json.dumps(rec))
        execution.EXECUTIONS.clear(); self.calls.clear()

    def holding(self, files):
        """The host, its run directory holding ``files`` ({name: content})."""
        def answer(argv, timeout=0, stdin=None):
            if argv[0] == "ssh" and "@file" in argv[-1]:
                self.calls.append((argv, stdin))
                return 0, "".join(f"@file {n} {v}\n" for n, v in files.items() if n in argv[-1])
            return self.answer(argv, timeout, stdin)
        return answer

    def test_a_part_started_before_its_pid_was_saved_is_followed_by_the_pid_it_wrote(self):
        self.recorded(self.plan, state="running", step="run", part=0, pid=None, harbor="harbor")
        self.followed_by_the_pid_it_wrote()

    def test_a_run_of_one_part_recorded_before_the_plan_file_is_followed_as_it_ran(self):
        """Launched as ``run-run.sh`` by a Nullius before: found by it still."""
        self.recorded(self.plan, before=True, state="running", step="run", part=0, pid=None, harbor="harbor")
        self.followed_by_the_pid_it_wrote()
        self.assertTrue((self.tmp / "runs" / self.plan.name / "plan.json").exists())                          # recorded as runs are now

    def followed_by_the_pid_it_wrote(self):
        back = execution.restore(str(self.tmp / "runs"), run=self.holding({"run-run.pid": "4242", "run-run.log": ""}), key="k" * 20)
        self.assertEqual(len(back), 1); self.wait(back[0])
        self.assertEqual((back[0].state, back[0].exit_code), ("done", 0), back[0].lines)
        self.assertFalse(any("setsid nohup" in c[-1] for c, _ in self.calls))                                  # not started a second time
        follows = [c[-1] for c, _ in self.calls if "__nullius__" in c[-1]]
        self.assertTrue(follows and all("for p in 4242 " in c and execution._script_rx(self.plan.steps()[0]) in c for c in follows))   # 4242, while it runs the part
        self.assertIn("harbor: starting", back[0].lines)                                                         # its log, from its start

    def test_a_stop_cut_short_before_the_pid_was_saved_kills_the_part_it_finds(self):
        self.recorded(self.plan, state="stopping", step="run", part=0, pid=None, harbor="harbor")
        back = execution.restore(str(self.tmp / "runs"), run=self.holding({"run-run.pid": "4242", "run-run.log": ""}), key="k" * 20)
        self.wait(back[0])
        self.assertEqual(back[0].state, "stopped")
        self.assertTrue(self.killed(4242))
        self.assertFalse(any("setsid nohup" in c[-1] for c, _ in self.calls))

    def test_a_record_from_before_a_part_s_end_was_one_save_asks_then_launches_the_next_part(self):
        """The record names b with a's pid and no ``ends``. Only a's exit code
        is on the host; restore asks before launching b."""
        self.plan.parts = [{"id": "a", "label": "a", "script": "exit 2"}, {"id": "b", "label": "b", "script": "true"}]
        self.recorded(self.plan, state="running", step="run", part=1, pid=4242, harbor="harbor")
        back = execution.restore(str(self.tmp / "runs"), run=self.holding({"run-a.pid": "4242", "run-a.log": "", "run-a.exit": "2"}), key="k" * 20)
        again = self.until(back[0], "paused")
        self.assertIn("a exited 2. Continue with b", again.question)
        self.assertFalse(any("__nullius__" in c[-1] for c, _ in self.calls))                                  # b never followed by a's pid
        again.continue_(); self.wait(again)
        self.assertEqual((again.state, again.exit_code), ("done", 0), again.lines)
        self.assertEqual([c[-1].count("run-b.sh") for c, _ in self.calls if "setsid nohup" in c[-1]], [1])        # b launched, once
        self.assertEqual({p: v["rc"] for p, v in again.ends.items()}, {"a": 2, "b": 0})


class PartPidsWithoutProc(unittest.TestCase):
    """A target with no /proc (not Linux) cannot prove a pid is still the
    part's; it falls back to whether the pid lives, so a running part is
    never reported gone there."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="nullius-pids-"); self.addCleanup(shutil.rmtree, self.dir, True)
        Path(self.dir, "run-a.sh").write_text("sleep 30\n")
        self.part = subprocess.Popen(["bash", "run-a.sh"], cwd=self.dir, start_new_session=True)
        self.addCleanup(self.end_part)
        Path(self.dir, "run-a.pid").write_text(f"{self.part.pid}\n")

    def end_part(self):
        """The part's whole session - its bash and the sleep under it."""
        try:
            os.killpg(self.part.pid, 9)
        except ProcessLookupError:
            pass
        self.part.wait()

    def ask(self, pids=(), part=None):
        out = subprocess.run(["bash", "-c", execution._part_pids(part or {"id": "a"}, pids)], cwd=self.dir, capture_output=True, text=True, timeout=10)
        return [int(l) for l in out.stdout.split()]

    def test_a_running_part_is_found_with_proc_and_without(self):
        self.assertEqual(self.ask(), [self.part.pid])
        with patch.object(execution, "PROC", os.path.join(self.dir, "no-proc")):
            self.assertIn(self.part.pid, self.ask())

    def test_a_run_of_one_part_is_found_by_run_sh_and_by_the_run_run_sh_it_ran_before(self):
        whole = execution.Plan(name="r", script="sleep 30").steps()[0]
        self.assertEqual(self.ask(part=whole), [])                                   # run-a.sh is another part's
        for name in ("run.sh", "run-run.sh"):
            with self.subTest(name=name):
                Path(self.dir, name).write_text("sleep 30\n")
                p = subprocess.Popen(["bash", name], cwd=self.dir, start_new_session=True)
                try:
                    self.assertEqual(self.ask(part=whole), [p.pid])
                finally:
                    os.killpg(p.pid, 9); p.wait()

    def test_without_proc_a_dead_pid_is_not_taken_for_the_part(self):
        dead = subprocess.Popen(["true"]); dead.wait()
        with patch.object(execution, "PROC", os.path.join(self.dir, "no-proc")):
            self.assertNotIn(dead.pid, self.ask([dead.pid]))


if __name__ == "__main__":
    unittest.main()
