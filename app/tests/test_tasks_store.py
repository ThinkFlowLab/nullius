"""The tasks store (``standard/tasks/store.py``), the one writer of a person's tasks, and ``nullius standard task``:
a task is a folder; the first makes a Custom benchmark that loads and checks clean, an edit changes the id, the last
task removed removes the benchmark; a folder that is not a task's, a key another entry has, a link or a special
file are refused with nothing written; a crash between the writes is found by the next run; a host run's snapshot
carries the tasks that may travel; the compile and ``run`` refuse a machine a chosen task cannot run on, and judged
tasks without a judge; the example goes out, in and out again byte for byte. No key, no network, no container."""
from __future__ import annotations

import filecmp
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
PULL = "example.org/x@sha256:" + "0" * 64


class Scratch(unittest.TestCase):
    """A user catalogue of its own, and task folders to take in."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="nullius-store-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cat = os.path.join(self.tmp, "catalogue")
        patch = mock.patch.dict(os.environ, {"NULLIUS_HOME": os.path.join(self.tmp, "home"), "NULLIUS_CATALOGUE": self.cat})
        patch.start()
        self.addCleanup(patch.stop)
        self.here = os.path.join(self.cat, "benchmarks", KEY)

    def folder(self, name, files=None, at="given"):
        """A task's folder: its instruction, then ``files`` by path (None: none there)."""
        root = os.path.join(self.tmp, at, name)
        shutil.rmtree(root, ignore_errors=True)
        os.makedirs(root)
        for rel, text in {"instruction.md": f"Say {name}\n", **(files or {})}.items():
            if text is not None:
                Path(root, rel).parent.mkdir(parents=True, exist_ok=True)
                Path(root, rel).write_text(text)
        return root

    def add(self, name, files=None, key=KEY):
        return store.save(key, {name: self.folder(name, files)}, new={name})["tasks"][name]

    def edit(self, name, files=None):
        return store.save(KEY, {name: self.folder(name, files)})["tasks"][name]

    def doc(self):
        return json.loads(Path(self.here, "tasks.json").read_text())

    def bench(self):
        return definitions.get("benchmark", KEY)


class Store(Scratch):
    def test_the_first_task_makes_a_custom_benchmark_that_loads_and_checks_clean(self):
        saved = self.add("plain", {"task.json": '{"title": "Plain"}'})
        self.assertRegex(saved, r"^plain-[0-9a-f]{8}$")
        b = self.bench()
        self.assertEqual(definitions.problems(b, "benchmark"), [])
        self.assertEqual((b["needs"], b["datasets"][0]["units"], b["driver"]["command"][:3]), (["agent.task/v1"], 1, store.COMMAND))
        self.assertEqual(b["datasets"][0]["label"], "My tasks")                    # read by name: Runs by launch, the builder
        self.assertEqual(catalog.load().benchmark(KEY).origin, "custom")
        self.assertEqual(catalog.validate(catalog.load()), [])
        self.assertEqual(definitions.settings_problems([b]), [])
        self.assertNotIn("judge", b["score"])
        # data, a command verifier and a layer: the workspace, its reason naming the tasks, the layer an environment;
        # a rubric: judged, with no default judge
        self.add("look", {"verify.sh": "test -f a.txt", "data/a.txt": "hello\n", "data/sub/b.txt": "b\n"})
        self.add("layered", {"Dockerfile": "RUN true\n"})
        self.add("judged", {"rubric.md": "Pass when it says judged."})
        b = self.bench()
        self.assertEqual(definitions.problems(b, "benchmark"), [])
        self.assertEqual((b["needs"], b["score"]["runs_code"]), (["agent.task/v1", "agent.workspace/v1"], True))
        self.assertEqual(b["environments"], {"layered": {"summary": "The base image with the task layered's Dockerfile.",
                                                         "dockerfile": "tasks/layered/Dockerfile"}})
        self.assertEqual(b["score"]["judge"], {"says": "each task's rubric.md, against the agent's final answer"})
        self.assertIsNone(definitions.judge_of(b).get("model"))
        blind = {"key": "blind", "label": "Blind", "_kind": "agent", "offers": ["agent.task/v1"], "proven": {"agent.task/v1": {}}}
        self.assertIn("for the tasks look and layered, which Blind does not offer", match.fit(b, blind)[0])
        look = next(t for t in self.doc()["tasks"] if t["name"] == "look")
        self.assertEqual((look["verifier"], look["environment"], look["data"]), ("command", "base", {"files": 2, "bytes": 8}))
        self.assertEqual(Path(self.here, "tasks/look/data/sub/b.txt").read_text(), "b\n")
        self.assertEqual([t["name"] for t in self.doc()["tasks"]], ["plain", "look", "layered", "judged"])

    def test_an_edit_changes_the_id_and_the_title_alone_does_not(self):
        first = self.add("hello", {"answer.txt": "hello"})
        self.assertEqual(self.edit("hello", {"answer.txt": "hello", "task.json": '{"title": "Hi"}'}), first)
        self.assertEqual(self.doc()["tasks"][0]["title"], "Hi")
        second = self.edit("hello", {"answer.txt": "hello there"})
        self.assertNotEqual(second, first)
        self.assertEqual([t["id"] for t in self.doc()["tasks"]], [second])
        self.assertFalse(Path(self.here, "tasks/hello/task.json").exists())          # replaced whole: the title went
        # each file of the folder is in the id: data, a verifier swapped for another
        ids = {second}
        for files in ({"answer.txt": "hello there", "data/a.txt": "a"}, {"rubric.md": "hello there"}):
            ids.add(self.edit("hello", files))
        self.assertEqual(len(ids), 3, ids)

    def test_a_folder_that_is_not_a_tasks_is_refused_each_line_said_by_its_path_and_nothing_written(self):
        self.add("keep")
        before = sorted(p.relative_to(self.here).as_posix() for p in Path(self.here).rglob("*"))
        for files, line in (
                ({"notes.txt": "x"}, "bad/notes.txt: not a file of a task; move it into data/, or remove it"),
                ({"instruction.md": None}, "bad/instruction.md: missing; write the agent's prompt in it"),
                ({"instruction.md": " \n"}, "bad/instruction.md: empty; write the agent's prompt in it"),
                ({"answer.txt": "a", "rubric.md": "r"}, "bad: answer.txt and rubric.md: one verifier at most; keep one"),
                ({"verify.sh": ""}, "bad/verify.sh: empty; write the command, or remove it"),
                ({"task.json": "{"}, "bad/task.json: not JSON"),
                ({"task.json": '{"name": "x"}'}, "bad/task.json: name is not a field; it takes title, image and workdir"),
                ({"task.json": json.dumps({"image": PULL, "workdir": "/w"}), "Dockerfile": "RUN true\n"},
                 "bad/task.json: an image and a Dockerfile together; keep one"),
                ({"task.json": '{"workdir": "/w"}'}, "bad/task.json: workdir only with its own image"),
                ({"task.json": json.dumps({"image": PULL})}, "bad/task.json: with its own image, workdir is the absolute folder"),
                ({"Dockerfile": "FROM\tdebian:12\nRUN true\n"}, "bad/task.json: with its own image, workdir"),   # FROM and a tab
                ({"data": "a file"}, "bad/data: a folder of the trial's starting files, not a file")):
            with self.subTest(line), self.assertRaises(store.Refused) as said:
                self.add("bad", files)
            self.assertTrue(any(x.startswith(line) for x in said.exception.lines), said.exception.lines)
        for name in ("base", "own", "Upper"):
            with self.subTest(name), self.assertRaises(store.Refused):
                self.add(name)
        with self.assertRaisesRegex(store.Refused, f"keep: {KEY} has a task keep already; edit it"):
            self.add("keep")
        with self.assertRaisesRegex(store.NotFound, f"gone: {KEY} has no task gone"):
            self.edit("gone")
        self.assertEqual(sorted(p.relative_to(self.here).as_posix() for p in Path(self.here).rglob("*")), before)
        self.assertEqual([n for n in os.listdir(os.path.dirname(self.here))], [KEY])

    def test_a_name_that_is_not_a_task_s_copies_nothing_anywhere(self):
        root = self.folder("given", {"answer.txt": "a"})
        for name in ("../../../../escaped", os.path.join(self.tmp, "abs-escaped"), "../" + KEY):
            with self.subTest(name), self.assertRaisesRegex(store.Refused, "a task's name is lower case"):
                store.save(KEY, {name: root}, new={name})
            with self.subTest(name), self.assertRaisesRegex(store.Refused, "a task's name is lower case"):
                store.put(KEY, {name: {"instruction.md": b"x", "standard.json": b"{}"}}, new={name})
        self.assertEqual(set(os.listdir(self.tmp)) - {"given", "home", "catalogue"}, set())
        self.assertEqual(os.listdir(os.path.join(self.cat, "benchmarks")) if os.path.isdir(self.cat) else [], [])

    def test_a_file_and_a_folder_of_one_name_or_a_name_too_long_are_refused_under_the_file(self):
        for files, line in (({"data": b"x", "data/a.txt": b"a"}, "t/data/a.txt: cannot be written"),
                            ({"data/a.txt": b"a", "data": b"x"}, "t/data: cannot be written"),
                            ({"data/" + "a" * 300: b"a"}, f"t/data/{'a' * 300}: cannot be written")):
            with self.subTest(line), self.assertRaises(store.Refused) as said:
                store.put(KEY, {"t": {"instruction.md": b"x", **files}}, new={"t"})
            self.assertTrue(any(x.startswith(line) for x in said.exception.lines), said.exception.lines)

    def test_a_removed_task_takes_its_folder_and_the_last_removes_the_benchmark(self):
        self.add("one", {"data/a.txt": "a", "Dockerfile": "RUN true\n"})
        self.add("two")
        self.assertEqual(store.delete(KEY, "one"), {})
        self.assertFalse(os.path.exists(os.path.join(self.here, "tasks/one")))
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
            self.add("x", key=bundled)
        theirs = os.path.join(self.cat, "benchmarks", "theirs")
        os.makedirs(theirs)
        Path(theirs, "standard.json").write_text(json.dumps({"key": "theirs", "driver": {"command": ["python3", "driver.py"]}}))
        with self.assertRaisesRegex(store.Refused, "exists already"):
            self.add("x", key="theirs")
        self.assertEqual(sorted(os.listdir(os.path.join(self.cat, "benchmarks"))), ["theirs"])
        self.assertEqual(os.listdir(theirs), ["standard.json"])
        with self.assertRaisesRegex(store.Refused, "a conformance kit's: choose another key"):
            self.add("x", key="agent-task-v1")
        # an entry of the first format: refused in one line, never read as this one
        old = os.path.join(self.cat, "benchmarks", "older")
        os.makedirs(old)
        Path(old, "standard.json").write_text(json.dumps({"key": "older", "driver": {"command": store.COMMAND}}))
        Path(old, "tasks.json").write_text(json.dumps({"format": 1, "tasks": []}))
        with self.assertRaisesRegex(store.Refused, r"^older: tasks of an older format; delete benchmarks/older/ and add its tasks again$"):
            self.add("x", key="older")
        self.assertEqual([b["key"] for b in store.benchmarks()], [])

    def test_a_link_or_a_special_file_in_a_folder_is_refused(self):
        self.add("keep")
        before = sorted(p.relative_to(self.here).as_posix() for p in Path(self.here).rglob("*"))
        root = self.folder("look", {"data/sub/b.txt": "b"})
        os.symlink("/etc/hostname", os.path.join(root, "data", "link"))
        os.mkfifo(os.path.join(root, "data", "sub", "pipe"))
        with self.assertRaises(store.Refused) as said:
            store.save(KEY, {"look": root}, new={"look"})
        self.assertEqual(said.exception.lines, ["look/data/link: a link; give plain files", "look/data/sub/pipe: not a plain file; give plain files"])
        os.symlink(root, os.path.join(self.tmp, "linked"))
        for spelled in ("linked", "linked/"):                                      # a trailing slash follows no link either
            with self.subTest(spelled), self.assertRaisesRegex(store.Refused, "is not a folder"):
                store.save(KEY, {"look": os.path.join(self.tmp, spelled)}, new={"look"})
        self.assertEqual(sorted(p.relative_to(self.here).as_posix() for p in Path(self.here).rglob("*")), before)
        self.assertEqual([n for n in os.listdir(os.path.dirname(self.here))], [KEY])

    def test_what_cannot_be_read_is_refused_and_what_a_kill_left_goes(self):
        self.add("keep")
        root = self.folder("look", {"data/a.txt": "a"})
        locked = Path(root, "data", "locked"); locked.mkdir(); locked.chmod(0)
        self.addCleanup(locked.chmod, 0o755)
        if not os.access(locked, os.R_OK):                                        # root reads it all the same
            with self.assertRaisesRegex(store.Refused, "look/data/locked: cannot be read"):
                store.save(KEY, {"look": root}, new={"look"})
        # a file of a task is read inside its folder and nowhere else
        self.assertEqual(store.file(KEY, "keep", "instruction.md"), b"Say keep\n")
        for path in ("../../tasks.json", "/etc/hostname", "data", "nothing.md"):
            with self.subTest(path), self.assertRaises(store.NotFound):
                store.file(KEY, "keep", path)
        # a staging folder a kill left goes at the next save of its key; another key's stays
        left = [Path(self.cat, "benchmarks", n) for n in (f".tasks-{KEY}-abcd1234", ".tasks-my-tasks-two-abcd1234")]
        for p in left:
            p.mkdir()
        store.delete(KEY, "keep")
        self.assertEqual([p.exists() for p in left], [False, True])
        # the last task removed takes the benchmark's task sets with it
        self.add("keep")
        Path(self.cat, "sets", KEY).mkdir(parents=True)
        store.delete(KEY, "keep")
        self.assertFalse(Path(self.cat, "sets", KEY).exists())

    def test_a_crash_between_the_writes_is_found_by_the_next_run(self):
        self.add("hello", {"answer.txt": "hello"})
        write = ondisk.write_whole

        def dies_at_the_definition(path, data, mode=None):
            if path.endswith(os.sep + KEY + os.sep + "standard.json"):
                raise OSError("the machine stopped")
            write(path, data, mode)
        with mock.patch.object(store.ondisk, "write_whole", dies_at_the_definition), self.assertRaises(store.Refused):
            self.edit("hello", {"answer.txt": "goodbye"})
        b = self.bench()
        with self.assertRaisesRegex(install.InstallFailed, "sha256"):
            install.dataset(b, b["datasets"][0], None)
        self.edit("hello", {"answer.txt": "goodbye"})                       # saved again: whole
        b = self.bench()
        self.assertEqual(install.dataset(b, b["datasets"][0], None), os.path.join(self.here, "tasks.json"))

    def test_a_host_run_s_snapshot_carries_the_tasks_that_may_travel_and_not_data(self):
        self.add("look", {"data/a.txt": "a", "answer.txt": "a"})
        self.add("layered", {"Dockerfile": "RUN true\n", "task.json": '{"title": "L"}', "verify.sh": "true"})
        self.add("judged", {"rubric.md": "r"})
        _, root = payload.build(os.path.join(self.tmp, "cache"), catalogue=self.cat)
        sent = sorted(p.relative_to(root).as_posix() for p in Path(root, "app/nullius/catalogue/benchmarks", KEY).rglob("*") if p.is_file())
        self.assertEqual(sent, [f"app/nullius/catalogue/benchmarks/{KEY}/{rel}" for rel in (
            "benchmark.json", "standard.json", "tasks.json", "tasks/judged/instruction.md", "tasks/judged/rubric.md",
            "tasks/layered/Dockerfile", "tasks/layered/instruction.md", "tasks/layered/task.json", "tasks/layered/verify.sh")])
        # what travels is what the driver hashes: the same ids there
        there = os.path.join(root, "app/nullius/catalogue/benchmarks", KEY)
        for t in self.doc()["tasks"][1:]:
            self.assertEqual(driver.unit_id(t["name"], os.path.join(there, "tasks", t["name"])), t["id"])

    def test_a_machine_a_chosen_task_cannot_run_on_is_refused_by_the_compile_and_by_run(self):
        self.add("plain")
        self.add("look", {"data/a.txt": "a"})
        layered = self.add("layered", {"Dockerfile": "RUN true\n"})
        self.add("checked", {"verify.sh": "true"})
        b = self.bench()
        self.assertEqual(store.refused(b, "container"), [])
        self.assertEqual(store.refused(b, "local"), ["The tasks layered and checked run in a container only: choose the Container "
                                                     "backend, or leave them out."])
        self.assertEqual(store.refused(b, "container", elsewhere=True), [
            "The task look keeps its data or own image on this machine: run it here, or leave it out."])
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

    def test_judged_tasks_need_a_judge_named_by_the_compile_and_by_run_and_the_others_none(self):
        hello = self.add("hello", {"answer.txt": "hello"})
        self.add("judged", {"rubric.md": "Pass when it says judged."})
        b = self.bench()
        self.assertEqual((store.judged(b), store.judged(b, {hello})), ("the task judged is judged by a model", ""))
        self.add("graded", {"rubric.md": "r"})
        self.assertEqual(store.judged(self.bench()), "the tasks judged and graded are judged by a model")
        bundled = {k: definitions.load(k)[0] for k in ("benchmark", "agent", "module")}
        given = {"version": 1, "harness": "standard", "name": "mine-0101-120000", "benchmark": KEY, "dataset": KEY, "other": "goose",
                 "provider": "openai", "model": "gpt-5-mini", "where": "local", "backend": "container"}
        model = lambda **kw: [(e["message"], e.get("field")) for e in recipe.compile(dict(given, **kw), bundled)["errors"]
                              if e["step"] == recipe.STEP["model"]]
        self.assertEqual(model(), [("Choose a model for the judge: the tasks judged and graded are judged by a model.", "judge_model")])
        self.assertEqual((model(judge_model="gpt-5-mini"), model(units={KEY: [hello]})), ([], []))
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()), mock.patch.object(cli.settings, "load"), \
                mock.patch.object(cli.run, "run_and_report", return_value=("job", False)) as ran:
            self.assertEqual(cli.main(["run", KEY, "goose", "--model", "m", "--backend", "container", "--jobs", self.tmp]), 2)
            self.assertEqual(ran.call_count, 0)
            self.assertEqual(cli.main(["run", KEY, "goose", "--model", "m", "--backend", "container", "--jobs", self.tmp,
                                       "--units", f"ids:{hello}"]), 0)
            self.assertEqual(cli.main(["run", KEY, "goose", "--model", "m", "--backend", "container", "--jobs", self.tmp,
                                       "--judge-model", "j"]), 0)
        self.assertIn("refused: the tasks judged and graded are judged by a model: name one with --judge-model", out.getvalue())
        self.assertEqual([c.kwargs["judge_model"] for c in ran.call_args_list], [None, "j"])

    def test_a_suite_of_a_person_s_tasks_is_refused_for_what_the_tasks_it_lists_need_alone(self):
        plain = self.add("plain")
        checked = self.add("checked", {"verify.sh": "true"})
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

    def same(self, a, b):
        """Two folders hold the same files, byte for byte."""
        files = lambda root: sorted(p.relative_to(root).as_posix() for p in Path(root).rglob("*"))
        self.assertEqual(files(a), files(b))
        for rel in files(a):
            self.assertTrue(os.path.isdir(os.path.join(a, rel)) or filecmp.cmp(os.path.join(a, rel), os.path.join(b, rel), shallow=False), rel)
            self.assertEqual(os.stat(os.path.join(a, rel)).st_mode, os.stat(os.path.join(b, rel)).st_mode, rel)   # a script still runs

    def test_the_example_goes_in_and_out_byte_for_byte_and_show_edit_delete_say_its_files(self):
        given, out_dir = os.path.join(self.tmp, "example"), os.path.join(self.tmp, "out")
        code, out, err = self.cli("example", given)
        self.assertEqual((code, sorted(os.listdir(given))), (0, ["boxed", "hello", "notes"]), err)
        kinds = set()
        for name in ("hello", "notes", "boxed"):
            code, out, err = self.cli("add", KEY, os.path.join(given, name))
            self.assertEqual(code, 0, err)
            self.assertRegex(out, rf"saved the task {name} of {KEY}: {name}-[0-9a-f]{{8}}")
        for t in self.doc()["tasks"]:
            kinds.add(t["verifier"])
            self.assertEqual(self.cli("export", KEY, t["name"], out_dir)[0], 0)
        self.assertEqual(kinds, {"answer", "rubric", "command"})                  # one verifier each
        self.same(given, out_dir)
        self.same(store.EXAMPLE, out_dir)
        modes = os.path.join(self.tmp, "modes", "modes")                         # a script of data/ keeps its mode
        shutil.copytree(os.path.join(given, "boxed"), modes)
        Path(modes, "data", "run.sh").write_text("#!/bin/sh\n")
        os.chmod(os.path.join(modes, "data", "run.sh"), 0o755)
        self.assertEqual(self.cli("add", KEY, modes)[0], 0)
        self.assertEqual(self.cli("export", KEY, "modes", os.path.join(self.tmp, "modes-out"))[0], 0)
        self.same(os.path.dirname(modes), os.path.join(self.tmp, "modes-out"))
        self.assertEqual(self.cli("delete", KEY, "modes")[0], 0)
        self.assertEqual(self.cli("export", KEY, "hello", out_dir)[0], 2)          # never over a folder
        self.assertEqual(self.cli("example", given)[0], 2)
        code, out, _ = self.cli("show", KEY)
        self.assertIn("verifier: a command; data: 1 file, 6 bytes; environment: a layer on the base image", out)
        code, out, _ = self.cli("show", KEY, "notes", "--json")
        self.assertEqual([f["path"] for f in json.loads(out)["files"]], ["instruction.md", "rubric.md", "task.json", "data/meeting.txt"])
        # edit replaces the task whole, under another folder's name too
        other = os.path.join(self.tmp, "elsewhere")
        shutil.copytree(os.path.join(given, "hello"), other)
        Path(other, "answer.txt").write_text("hi\n")
        before = next(t["id"] for t in self.doc()["tasks"] if t["name"] == "hello")
        self.assertEqual(self.cli("edit", KEY, other, "--name", "hello")[0], 0)
        self.assertNotEqual(next(t["id"] for t in self.doc()["tasks"] if t["name"] == "hello"), before)
        self.assertEqual(self.cli("edit", KEY, other, "--name", "nothing")[0], 3)
        self.assertEqual(self.cli("add", KEY, other, "--name", "hello")[0], 2)
        for name in ("hello", "notes"):
            self.assertEqual(self.cli("delete", KEY, name)[0], 0)
        code, out, _ = self.cli("delete", KEY, "boxed")
        self.assertEqual(code, 0)
        self.assertIn("its last", out)
        self.assertEqual(self.cli("show", KEY)[0], 3)
        bundled = next(iter(catalog.folders(catalog.ROOT)))                       # not one of yours: not found, as the page says
        self.assertEqual(self.cli("show", bundled)[:2], (3, ""))
        self.assertIn(f"no tasks of yours named {bundled}", self.cli("delete", bundled, "x")[2])


if __name__ == "__main__":
    unittest.main()
