"""The tasks store (``standard/tasks/store.py``), the one writer of a person's tasks, and ``nullius standard task``:
the first task makes a Custom benchmark that loads and checks clean, an edit changes the id, the last task removed
removes the benchmark; a key another entry has, a link or a special file in a data folder are refused with nothing
written; a crash between the writes is found by the next run; a host run's snapshot carries the entry but not its
files; the compile and ``run`` refuse a machine a chosen task cannot run on. No key, no network, no container."""
from __future__ import annotations

import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from nullius import ondisk
from nullius.catalogue import catalog
from nullius.standard import cli
from nullius.standard.contract import definitions, match
from nullius.standard.pages import recipe
from nullius.standard.requirements import install
from nullius.standard.runner import payload
from nullius.standard.tasks import driver, store

KEY = "my-tasks"


def task(name, **over):
    return dict({"name": name, "title": "", "instruction": f"Say {name}", "verifier": None, "data": [], "environment": None,
                 "workdir": None}, **over)


class Scratch(unittest.TestCase):
    """A user catalogue of its own, and a data folder to take in."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="nullius-store-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cat = os.path.join(self.tmp, "catalogue")
        patch = mock.patch.dict(os.environ, {"NULLIUS_HOME": os.path.join(self.tmp, "home"), "NULLIUS_CATALOGUE": self.cat})
        patch.start()
        self.addCleanup(patch.stop)
        self.here = os.path.join(self.cat, "benchmarks", KEY)
        self.notes = self.folder("notes", {"a.txt": "hello\n", "sub/b.txt": "b\n"})

    def folder(self, name, files):
        root = os.path.join(self.tmp, "given", name)
        for rel, text in files.items():
            Path(root, rel).parent.mkdir(parents=True, exist_ok=True)
            Path(root, rel).write_text(text)
        return root

    def doc(self, name="tasks.json"):
        return json.loads(Path(self.here, name).read_text())

    def bench(self):
        return definitions.get("benchmark", KEY)


class Store(Scratch):
    def test_the_first_task_makes_a_custom_benchmark_that_loads_and_checks_clean(self):
        saved = store.save(KEY, task("plain", title="Plain"))["task"]
        self.assertRegex(saved["id"], r"^plain-[0-9a-f]{8}$")
        b = self.bench()
        self.assertEqual(definitions.problems(b, "benchmark"), [])
        self.assertEqual((b["needs"], b["datasets"][0]["units"], b["driver"]["command"]), (["agent.task/v1"], 1, store.COMMAND))
        self.assertEqual(b["datasets"][0]["label"], "My tasks")                    # read by name: Runs by launch, the builder
        self.assertEqual(catalog.load().benchmark(KEY).origin, "custom")
        self.assertEqual(catalog.validate(catalog.load()), [])
        self.assertEqual(definitions.settings_problems([b]), [])
        # a data folder, a command verifier and a layer: the workspace, its reason naming the tasks, the layer an environment
        store.save(KEY, task("look", data=["notes"], verifier={"command": "test -f notes/a.txt"}), {"notes": self.notes})
        store.save(KEY, task("layered", environment={"dockerfile": "RUN true\n"}))
        b = self.bench()
        self.assertEqual(definitions.problems(b, "benchmark"), [])
        self.assertEqual((b["needs"], b["score"]["runs_code"]), (["agent.task/v1", "agent.workspace/v1"], True))
        self.assertEqual(b["environments"], {"layered": {"summary": "The base image with the task layered's Dockerfile.",
                                                         "dockerfile": "env/layered.Dockerfile"}})
        blind = {"key": "blind", "label": "Blind", "_kind": "agent", "offers": ["agent.task/v1"], "proven": {"agent.task/v1": {}}}
        self.assertIn("for the tasks look and layered, which Blind does not offer", match.fit(b, blind)[0])
        self.assertEqual(self.doc()["data"], {"notes": {"files": 2, "bytes": 8}})
        self.assertEqual(Path(self.here, "files/data/notes/sub/b.txt").read_text(), "b\n")
        self.assertEqual([t["name"] for t in self.doc()["tasks"]], ["plain", "look", "layered"])

    def test_an_edit_changes_the_id_and_the_title_alone_does_not(self):
        first = store.save(KEY, task("hello", verifier={"answer": "hello"}))["task"]["id"]
        self.assertEqual(store.save(KEY, task("hello", title="Hi", verifier={"answer": "hello"}), was="hello")["task"]["id"], first)
        second = store.save(KEY, task("hello", verifier={"answer": "hello there"}), was="hello")["task"]["id"]
        self.assertNotEqual(second, first)
        self.assertEqual([t["id"] for t in self.doc()["tasks"]], [second])
        # a data folder two tasks share: taking it in again changes both ids, and says so
        store.save(KEY, task("a", data=["notes"]), {"notes": self.notes})
        b_id = store.save(KEY, task("b", data=["notes"]))["task"]["id"]
        Path(self.notes, "c.txt").write_text("more\n")
        got = store.save(KEY, task("a", data=["notes"]), {"notes": self.notes}, was="a")
        self.assertEqual(list(got["changed"]), ["b"])
        self.assertNotEqual(got["changed"]["b"], b_id)
        self.assertEqual(self.doc()["data"]["notes"]["files"], 3)
        # what the trial's copy keeps of the folder is in the id too: a file's executable bit, an empty folder
        ids = [got["task"]["id"]]
        for change in (lambda: os.chmod(Path(self.notes, "c.txt"), 0o755), lambda: os.mkdir(Path(self.notes, "empty"))):
            change()
            ids.append(store.save(KEY, task("a", data=["notes"]), {"notes": self.notes}, was="a")["task"]["id"])
        self.assertEqual(len(set(ids)), 3, ids)

    def test_a_removed_task_takes_what_only_it_named_and_the_last_removes_the_benchmark(self):
        store.save(KEY, task("one", data=["notes"], environment={"dockerfile": "RUN true\n"}), {"notes": self.notes})
        store.save(KEY, task("two"))
        self.assertEqual(store.delete(KEY, "one"), {})
        self.assertFalse(os.path.exists(os.path.join(self.here, "files/data/notes")))
        self.assertFalse(os.path.exists(os.path.join(self.here, "env/one.Dockerfile")))
        self.assertEqual(self.bench()["datasets"][0]["units"], 1)
        with self.assertRaises(store.NotFound):
            store.delete(KEY, "one")
        self.assertEqual(store.delete(KEY, "two"), {"removed": self.here})
        self.assertFalse(os.path.exists(self.here))
        self.assertEqual(os.listdir(os.path.dirname(self.here)), [])               # no staging left behind
        self.assertIsNone(self.bench())

    def test_a_key_another_entry_has_is_refused_and_nothing_is_written(self):
        bundled = next(iter(catalog.folders(catalog.ROOT)))
        with self.assertRaisesRegex(store.Refused, "exists already"):
            store.save(bundled, task("x"))
        theirs = os.path.join(self.cat, "benchmarks", "theirs")
        os.makedirs(theirs)
        Path(theirs, "standard.json").write_text(json.dumps({"key": "theirs", "driver": {"command": ["python3", "driver.py"]}}))
        with self.assertRaisesRegex(store.Refused, "exists already"):
            store.save("theirs", task("x"))
        self.assertEqual(sorted(os.listdir(os.path.join(self.cat, "benchmarks"))), ["theirs"])
        self.assertEqual(os.listdir(theirs), ["standard.json"])
        for name in ("base", "own", "Upper"):
            with self.subTest(name), self.assertRaises(store.Refused):
                store.save(KEY, task(name))
        with self.assertRaisesRegex(store.Refused, "workdir: with its own image"):
            store.save(KEY, task("img", environment={"image": "example.org/x@sha256:" + "0" * 64}))
        with self.assertRaisesRegex(store.Refused, "workdir: with its own image"):       # FROM and a tab: its own image too
            store.save(KEY, task("tab", environment={"dockerfile": "FROM\tdebian:12\nRUN true\n"}))
        self.assertFalse(os.path.exists(self.here))

    def test_a_link_or_a_special_file_in_a_data_folder_is_refused(self):
        store.save(KEY, task("keep"))
        before = sorted(p.relative_to(self.here).as_posix() for p in Path(self.here).rglob("*"))
        os.symlink("/etc/hostname", os.path.join(self.notes, "link"))
        with self.assertRaisesRegex(store.Refused, "data notes: link is a link"):
            store.save(KEY, task("look", data=["notes"]), {"notes": self.notes})
        os.remove(os.path.join(self.notes, "link"))
        os.mkfifo(os.path.join(self.notes, "sub", "pipe"))
        with self.assertRaisesRegex(store.Refused, "data notes: sub/pipe is not a plain file"):
            store.save(KEY, task("look", data=["notes"]), {"notes": self.notes})
        self.assertEqual(sorted(p.relative_to(self.here).as_posix() for p in Path(self.here).rglob("*")), before)
        self.assertEqual([n for n in os.listdir(os.path.dirname(self.here))], [KEY])

    def test_what_cannot_be_taken_in_or_read_is_refused_and_what_a_kill_left_goes(self):
        store.save(KEY, task("keep"))
        for given, words in (({"notes": ""}, "data notes: give its path"),):
            with self.subTest(words), self.assertRaisesRegex(store.Refused, words):
                store.save(KEY, task("look", data=["notes"]), given)
        locked = Path(self.notes, "locked"); locked.mkdir(); locked.chmod(0)
        self.addCleanup(locked.chmod, 0o755)
        if not os.access(locked, os.R_OK):                                        # root reads it all the same
            with self.assertRaisesRegex(store.Refused, "data notes: locked cannot be read"):
                store.save(KEY, task("look", data=["notes"]), {"notes": self.notes})
        for key, words in (("agent-task-v1", "a conformance kit's: choose another key"),):
            with self.subTest(key), self.assertRaisesRegex(store.Refused, words):
                store.save(key, task("x"))
        # a Dockerfile tasks.json names outside the entry is not read
        doc = self.doc()
        doc["tasks"][0]["environment"] = {"dockerfile": "../../../given/notes/a.txt"}
        Path(self.here, "tasks.json").write_text(json.dumps(doc))
        with self.assertRaisesRegex(store.Refused, "tasks.json"):
            store.form(KEY, "keep")
        # a staging folder a kill left goes at the next save of its key; another key's stays
        left = [Path(self.cat, "benchmarks", n) for n in (f".tasks-{KEY}-abcd1234", ".tasks-my-tasks-two-abcd1234")]
        for p in left:
            p.mkdir()
        store.delete(KEY, "keep")
        self.assertEqual([p.exists() for p in left], [False, True])
        # the last task removed takes the benchmark's task sets with it
        store.save(KEY, task("keep"))
        Path(self.cat, "sets", KEY).mkdir(parents=True)
        store.delete(KEY, "keep")
        self.assertFalse(Path(self.cat, "sets", KEY).exists())

    def test_a_crash_between_the_writes_is_found_by_the_next_run(self):
        store.save(KEY, task("hello", verifier={"answer": "hello"}))
        write = ondisk.write_whole

        def dies_at_the_definition(path, data, mode=None):
            if path.endswith(os.sep + KEY + os.sep + "standard.json"):
                raise OSError("the machine stopped")
            write(path, data, mode)
        with mock.patch.object(store.ondisk, "write_whole", dies_at_the_definition), self.assertRaises(store.Refused):
            store.save(KEY, task("hello", verifier={"answer": "goodbye"}), was="hello")
        b = self.bench()
        with self.assertRaisesRegex(install.InstallFailed, "sha256"):
            install.dataset(b, b["datasets"][0], None)
        store.save(KEY, task("hello", verifier={"answer": "goodbye"}), was="hello")          # saved again: whole
        b = self.bench()
        self.assertEqual(install.dataset(b, b["datasets"][0], None), os.path.join(self.here, "tasks.json"))

    def test_a_host_run_s_snapshot_carries_the_entry_and_not_its_files(self):
        store.save(KEY, task("look", data=["notes"]), {"notes": self.notes})
        store.save(KEY, task("layered", environment={"dockerfile": "RUN true\n"}))
        _, root = payload.build(os.path.join(self.tmp, "cache"), catalogue=self.cat)
        sent = sorted(p.relative_to(root).as_posix() for p in Path(root, "app/nullius/catalogue/benchmarks", KEY).rglob("*") if p.is_file())
        self.assertEqual(sent, [f"app/nullius/catalogue/benchmarks/{KEY}/{rel}"
                                for rel in ("benchmark.json", "env/layered.Dockerfile", "standard.json", "tasks.json")])

    def test_a_machine_a_chosen_task_cannot_run_on_is_refused_by_the_compile_and_by_run(self):
        store.save(KEY, task("plain"))
        store.save(KEY, task("look", data=["notes"]), {"notes": self.notes})
        layered = store.save(KEY, task("layered", environment={"dockerfile": "RUN true\n"}))["task"]["id"]
        store.save(KEY, task("checked", verifier={"command": "true"}))
        b = self.bench()
        self.assertEqual(store.refused(b, "container"), [])
        self.assertEqual(store.refused(b, "local"), ["The tasks layered and checked run in a container only: choose the Container "
                                                     "backend, or leave them out."])
        self.assertEqual(store.refused(b, "container", elsewhere=True), [
            "The task look keeps its data folders or own image on this machine: run it here, or leave it out."])
        self.assertEqual(len(store.refused(b, "boat")), 2)                         # a layer needs a container, data stays here
        self.assertEqual(store.refused(b, "local", ids={layered}), [
            "The task layered runs in a container only: choose the Container backend, or leave it out."])
        bundled = {k: definitions.load(k)[0] for k in ("benchmark", "agent", "module")}
        given = {"version": 1, "harness": "standard", "name": "mine-0101-120000", "benchmark": KEY, "dataset": KEY, "other": "goose",
                 "provider": "openai", "model": "gpt-5-mini", "unsandboxed": True}
        where = lambda **kw: [e["message"] for e in recipe.compile(dict(given, **kw), bundled)["errors"] if e["step"] == recipe.STEP["where"]]
        self.assertEqual(where(where="local", backend="container"), [])
        self.assertEqual(where(where="local"), store.refused(b, "local"))
        self.assertIn(store.refused(b, "container", elsewhere=True)[0], where(where="me@bench", backend="container"))
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), mock.patch.object(cli.settings, "load"), \
                mock.patch.object(cli.run, "run_and_report", side_effect=AssertionError("nothing runs")):
            self.assertEqual(cli.main(["run", KEY, "goose", "--model", "m", "--unsandboxed"]), 2)
        self.assertIn("refused: The tasks layered and checked run in a container only", out.getvalue())
        # what the limit leaves out is not refused: plain and look, the first two, run on local processes
        self.assertEqual((store.refused(b, "local", limit=2), where(where="local", limit=2)), ([], []))
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()), mock.patch.object(cli.settings, "load"), \
                mock.patch.object(cli.run, "run_and_report", return_value=("job", False)) as ran:
            cli.main(["run", KEY, "goose", "--model", "m", "--unsandboxed", "--limit", "2", "--jobs", self.tmp])
        self.assertEqual(ran.call_count, 1)

    def test_a_suite_of_a_person_s_tasks_is_refused_for_what_the_tasks_it_lists_need_alone(self):
        plain = store.save(KEY, task("plain"))["task"]["id"]
        checked = store.save(KEY, task("checked", verifier={"command": "true"}))["task"]["id"]
        for name, listed in (("texts", plain), ("commands", checked)):
            folder = Path(self.cat, "suites", name)
            folder.mkdir(parents=True)
            (folder / "v.json").write_text(json.dumps({"tasks": [{"benchmark": KEY, "version": "1", "dataset": KEY, "task": listed}]}))
            (folder / "suite.json").write_text(json.dumps({"schema": "nullius.suite/v1", "key": name, "label": name, "summary": "S",
                                                           "default": "v", "versions": {"v": {"tasks": "v.json"}}}))
        given = {"version": 1, "harness": "standard", "name": "s", "others": ["goose"], "provider": "openai", "model": "gpt-5-mini",
                 "unsandboxed": True, "where": "local", "datasets": [f"{KEY}.{KEY}"]}
        where = lambda suite: [e["message"] for e in recipe.compile(dict(given, benchmark=suite))["errors"] if e["step"] == recipe.STEP["where"]]
        self.assertEqual(where("texts"), [])
        self.assertEqual(where("commands"), store.refused(self.bench(), "local"))
        for suite, code in (("texts", 0), ("commands", 3)):
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(io.StringIO()), mock.patch.object(cli.settings, "load"), \
                    mock.patch.object(cli.run, "run_and_report", return_value=("job", False)) as ran:
                self.assertEqual(cli.main(["run", suite, "goose", "--model", "m", "--unsandboxed", "--jobs", self.tmp]), code, out.getvalue())
            self.assertEqual(ran.call_count, 1 - code // 3, out.getvalue())


class Command(Scratch):
    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), mock.patch.object(cli.settings, "load"):
            code = cli.main(["task", *args])
        return code, out.getvalue(), err.getvalue()

    def test_add_show_edit_delete_round_trip(self):
        prompt = Path(self.tmp, "prompt.txt"); prompt.write_text("Read the notes.\nSay done.")
        layer = Path(self.tmp, "layer.Dockerfile"); layer.write_text("RUN true\n")
        code, out, err = self.cli("add", KEY, "notes", "--title", "Read notes", "--instruction", f"@{prompt}",
                                  "--command", "test -f notes/a.txt", "--data", f"notes={self.notes}", "--dockerfile", str(layer))
        self.assertEqual(code, 0, err)
        first = self.doc()["tasks"][0]
        self.assertIn(f"saved the task notes of {KEY}: {first['id']}", out)
        self.assertEqual(store.form(KEY, "notes"), {"name": "notes", "title": "Read notes", "instruction": "Read the notes.\nSay done.",
                                                    "verifier": {"command": "test -f notes/a.txt"}, "data": ["notes"],
                                                    "environment": {"dockerfile": "RUN true\n"}, "workdir": None})
        code, out, _ = self.cli("show", KEY, "notes", "--json")
        self.assertEqual((code, json.loads(out)["sizes"]), (0, {"notes": {"files": 2, "bytes": 8}}))
        code, out, _ = self.cli("show", KEY)
        self.assertIn("verifier: a command; data: notes (2 files, 8 bytes); environment: a layer on the base image", out)
        code, out, err = self.cli("edit", KEY, "notes", "--answer", "done", "--no-image")
        self.assertEqual(code, 0, err)
        self.assertEqual(store.form(KEY, "notes")["verifier"], {"answer": "done"})
        self.assertEqual((store.form(KEY, "notes")["data"], store.form(KEY, "notes")["environment"]), (["notes"], None))
        self.assertNotEqual(self.doc()["tasks"][0]["id"], first["id"])
        self.assertEqual(self.cli("edit", KEY, "nothing", "--title", "x")[0], 3)
        self.assertEqual(self.cli("add", KEY, "notes", "--instruction", "again")[0], 2)
        code, out, _ = self.cli("delete", KEY, "notes")
        self.assertEqual(code, 0)
        self.assertIn("its last", out)
        self.assertEqual(self.cli("show", KEY)[0], 3)
        bundled = next(iter(catalog.folders(catalog.ROOT)))                       # not one of yours: not found, as the page says
        self.assertEqual(self.cli("show", bundled)[:2], (3, ""))
        self.assertIn(f"no tasks of yours named {bundled}", self.cli("delete", bundled, "x")[2])


if __name__ == "__main__":
    unittest.main()
