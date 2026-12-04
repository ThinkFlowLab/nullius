"""``nullius.trash``: where an entry goes, what discovery leaves out, which intents may be acted on."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from unittest import mock

from nullius import identity, ondisk, paths, trash

T1, T2 = "0123456789abcdef" * 2, "f" * 32
APP = os.path.dirname(os.path.dirname(os.path.abspath(trash.__file__)))


def _note(name, fail=False):
    def step(path, data, env):
        if fail and not os.path.exists(os.path.join(paths.data_dir(env), "let")):
            raise trash.Pending("not yet")
        with open(os.path.join(paths.data_dir(env), "did"), "a") as f:
            f.write(name + "\n")
        return [f"{name} kept"] if name == "one" else None
    return name, step


# a kind whose steps only note that they ran; ``two`` waits for a file named ``let``
TOY = trash.Handler("run", "run.json", identity.run, identity.same_run, lambda data: set(data["payload"]) <= {"kept"},
                    (_note("one"), _note("two", fail=True)))

KILLED = """
import importlib, os, sys
from nullius import trash
module, _, name = sys.argv[1].rpartition(".")
at, when, real, calls = int(sys.argv[2]), sys.argv[3], trash._write, []
def write(*args):
    calls.append(1)
    if len(calls) == at and when == "before":
        os._exit(9)                                   # the step done, its record not written
    out = real(*args)
    if len(calls) == at and when == "after":
        os._exit(9)                                   # recorded, the next not begun
    return out
trash._write = write
if when == "last":
    rmdir = os.rmdir
    os.rmdir = lambda path, **kw: rmdir(path, **kw) if kw else os._exit(9)   # the intent gone, its folder not
trash.collect(getattr(importlib.import_module(module), name))
"""


def killed(env, handler, at, when) -> int:
    """``collect`` in a process of its own that exits, as a kill does, at its *at*-th write of
    an intent: before it, after it, or with ``last`` between the intent and its folder going."""
    return subprocess.run([sys.executable, "-c", KILLED, handler, str(at), when], env={**os.environ, **env, "PYTHONPATH": APP},
                          timeout=60).returncode


def tree(path) -> dict:
    """Every file under *path* with its bytes, every folder: what "left whole" compares."""
    out = {}
    for folder, _, files in os.walk(path):
        out[os.path.relpath(folder, path)] = None
        for name in files:
            with open(os.path.join(folder, name), "rb") as f:
                out[os.path.relpath(os.path.join(folder, name), path)] = f.read()
    return out


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "root")                 # runs and workspaces in one folder
        self.env = {"NULLIUS_HOME": os.path.join(self.tmp, "home"), "WORKSPACES_DIR": self.root, "RUNS_DIR": self.root}
        os.makedirs(paths.data_dir(self.env))
        os.mkdir(self.root)

    def entry(self, kind, name, token, intent=None, env=None, **files):
        """An entry as a producer leaves it: its intent and files, in place."""
        path = trash.destination(kind, name, token, env or self.env)
        os.mkdir(path)
        if intent is not None:
            files[trash.INTENT] = intent if isinstance(intent, (str, bytes)) else json.dumps(intent)
        for file, text in files.items():
            with open(os.path.join(path, file), "wb") as f:
                f.write(text if isinstance(text, bytes) else text.encode())
        return path

    def intent(self, kind="run", name="bench", token=T1, env=None):
        subject = {"generation": "g1"} if kind == "run" else {"uid": "u1", "device": 1, "inode": 2, "created": ""}
        return trash.intent(kind, name, token, subject, env=env or self.env)

    def read(self, kind, entry, env=None):
        return trash.read(kind, entry, env or self.env)


class Paths(Case):
    def test_the_token_follows_the_last_dot_of_one_path_component(self):
        self.assertEqual(trash.parse(f"a.{T1}"), ("a", T1))
        self.assertEqual(trash.parse(f"a.b.{T1}"), ("a.b", T1))    # never an entry of ``a``
        self.assertEqual(trash.parse(f"v1.2.{T1}.{T2}"), (f"v1.2.{T1}", T2))
        for other in ("a", T1, f".{T1}", f"a.{T1.upper()}", f"a.{T1[:-1]}", f"a.{T1}0", f"a-{T1}", ".collector.lock",
                      f"a/b.{T1}", f"../a.{T1}", f"/a.{T1}", f"...{T1}", f"..{T1}", f"a\0b.{T1}", "", None, 1):
            self.assertIsNone(trash.parse(other), other)
        self.assertRegex(trash.token(), r"\A[0-9a-f]{32}\Z")
        path = trash.destination("run", "a.b", T1, self.env)
        self.assertEqual(path, os.path.join(self.root, ".trash", "run", f"a.b.{T1}"))
        self.assertEqual(os.stat(os.path.dirname(path)).st_mode & 0o777, 0o700)
        good = self.intent()
        for name, token in (("", T1), ("a/b", T1), ("..", T1), (".", T1), ("a\0", T1), (None, T1), ("a", "nope"), ("a", T1.upper()), ("a", None)):
            with self.assertRaises(trash.Refused):                 # the builder, the reader and the validator, one check
                trash.destination("run", name, token, self.env)
            with self.assertRaises(trash.Invalid):
                trash.validate({**good, "name": name, "token": token}, "run", name, token, self.env)
            with self.assertRaises(trash.Invalid):
                trash.intent("run", name, token, {"generation": "g1"}, env=self.env)
        self.assertEqual(self.read("run", f"../run/a.b.{T1}"), (trash.UNRECOGNISED, None))
        for use in (lambda: trash.destination("job", "a", T1, self.env), lambda: self.read("job", f"a.{T1}"), lambda: trash.collector("job", self.env)):
            with self.assertRaises(trash.Refused):
                use()

    def test_a_run_and_a_workspace_of_one_name_neither_bar_nor_meet_each_other(self):
        run = self.entry("run", "same", T1, self.intent("run", "same"))
        workspace = self.entry("workspace", "same", T1, self.intent("workspace", "same"))
        self.assertNotEqual(run, workspace)
        self.assertEqual([self.read(kind, f"same.{T1}")[0] for kind in trash.KINDS], [trash.VALID] * 2)
        os.rename(os.path.join(run, trash.INTENT), os.path.join(run, "moved"))
        self.assertEqual(self.read("workspace", f"same.{T1}")[0], trash.VALID)
        with trash.collector("run", self.env), trash.collector("workspace", self.env):   # one collector per kind
            pass

    def test_each_kind_is_read_under_its_own_configured_root_only(self):
        runs = os.path.join(self.tmp, "runs")
        os.mkdir(runs)
        apart = {**self.env, "RUNS_DIR": runs}
        self.assertEqual(os.path.dirname(trash.destination("run", "a", T1, apart)), os.path.join(runs, ".trash", "run"))
        self.assertEqual(os.path.dirname(trash.destination("workspace", "a", T1, apart)), os.path.join(self.root, ".trash", "workspace"))
        link = os.path.join(self.tmp, "link")                      # a configured root may be an alias
        os.symlink(runs, link)
        self.assertEqual(trash.destination("run", "a", T1, {**apart, "RUNS_DIR": link}), os.path.join(runs, ".trash", "run", f"a.{T1}"))
        self.entry("run", "misplaced", T1, self.intent("run", "misplaced"))   # in the workspaces root: no run trash of this configuration
        self.entry("run", "hollow", T1)
        self.assertEqual(self.read("run", f"misplaced.{T1}", apart), (trash.UNREADABLE, None))
        self.assertEqual(self.read("run", f"hollow.{T1}", apart), (trash.UNREADABLE, None))   # not EMPTY there
        self.entry("run", "copied", T1, self.intent("run", "copied"), env=apart)   # an intent of the other configuration, copied over
        self.assertEqual(self.read("run", f"copied.{T1}", apart), (trash.FOREIGN, None))
        self.entry("run", "ours", T1, self.intent("run", "ours", env=apart), env=apart)
        self.assertEqual(self.read("run", f"ours.{T1}", apart)[0], trash.VALID)

    def test_an_existing_destination_refuses(self):
        path = self.entry("run", "a", T1, kept="x")
        with self.assertRaisesRegex(trash.Refused, "exists"):
            trash.destination("run", "a", T1, self.env)
        self.assertEqual(os.listdir(path), ["kept"])
        trash.destination("run", "a", T2, self.env)                # the same name under another token
        os.symlink(os.path.join(self.tmp, "nowhere"), os.path.join(self.root, ".trash", "run", f"b.{T1}"))   # a link to nothing counts
        with self.assertRaisesRegex(trash.Refused, "exists"):
            trash.destination("run", "b", T1, self.env)

    def test_trash_folders_that_are_not_ours_alone_refuse(self):
        def refused(reason, kind="run"):
            for use in (lambda: trash.destination(kind, "a", T1, self.env), lambda: self.read(kind, f"a.{T1}"),
                        lambda: trash.collector(kind, self.env)):
                with self.assertRaisesRegex(trash.Refused, reason):
                    use()
        trash.destination("run", "a", T1, self.env)
        top, kind = os.path.join(self.root, ".trash"), os.path.join(self.root, ".trash", "run")
        real = os.lstat
        def elsewhere_mounted(path):
            found = real(path)
            return os.stat_result((*found[:2], found.st_dev + 1, *found[3:])) if path == kind else found
        with mock.patch.object(os, "lstat", elsewhere_mounted):
            refused("another device")
        with mock.patch.object(os, "geteuid", lambda: os.stat(top).st_uid + 1):
            refused("another user")
        for folder in (kind, top):
            os.chmod(folder, 0o750)
            refused("not mode 0700")
            os.chmod(folder, 0o700)
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.mkdir(elsewhere, 0o700)
        os.symlink(elsewhere, os.path.join(top, "workspace"))
        refused("not a real folder", "workspace")
        os.rename(top, top + "-real")
        os.symlink(top + "-real", top)
        refused("not a real folder")
        self.assertEqual(os.listdir(elsewhere), [])                # nothing made through a link

    def test_only_the_trash_of_the_configured_roots_is_left_out_of_discovery(self):
        runs = os.path.join(self.tmp, "runs")
        env = {**self.env, "RUNS_DIR": runs}
        entry = self.entry("workspace", "w", T1)
        inner = os.path.join(runs, ".trash", "run", f"r.{T1}", "jobs")
        os.makedirs(inner)
        os.makedirs(os.path.join(self.root, "w", ".trash"))
        unrelated = os.path.join(self.tmp, "imports", ".trash", "job")   # a folder that merely has the name
        os.makedirs(unrelated)
        alias, into = os.path.join(self.tmp, "alias"), os.path.join(self.tmp, "into")
        os.symlink(self.root, alias)
        os.symlink(inner, into)                                    # an alias into real trash
        os.symlink(unrelated, os.path.join(entry, "out"))
        for inside in (os.path.join(self.root, ".trash"), entry, os.path.join(entry, "jobs", "j"), os.path.join(alias, ".trash", "workspace"),
                       os.path.join(runs, ".trash"), inner, into, os.path.join(into, "j"), os.path.join(self.root, "w", "..", ".trash", "workspace"),
                       os.path.join(into, ".."),                   # the entry itself: ``..`` after the link, not of its name
                       os.path.join(entry, "out", "..", "..", "..", "root", ".trash")):
            self.assertTrue(trash.in_trash(inside, env), inside)
        for outside in (self.root, runs, os.path.join(self.root, "w"), os.path.join(self.root, "w", ".trash"), os.path.join(self.root, ".trashed"),
                        unrelated, os.path.dirname(unrelated), os.path.join(entry, "out"), os.path.join(entry, "out", ".."),
                        os.path.join(entry, "..", "..", "..", "w")):
            self.assertFalse(trash.in_trash(outside, env), outside)
        self.assertFalse(trash.in_trash(os.path.join(runs, ".trash"), self.env))   # no root of this configuration
        os.symlink(unrelated, os.path.join(runs, "linked"))
        self.assertFalse(trash.in_trash(os.path.join(runs, "linked"), env))
        os.rename(os.path.join(runs, ".trash"), os.path.join(runs, "real"))
        os.symlink(os.path.join(runs, "real"), os.path.join(runs, ".trash"))
        for inside in (os.path.join(runs, ".trash"), os.path.join(runs, ".trash", "run", f"r.{T1}"), into):   # a linked one, and under it
            self.assertTrue(trash.in_trash(inside, env), inside)
        os.unlink(os.path.join(runs, ".trash"))
        os.symlink("/", os.path.join(runs, ".trash"))              # one that leads to the top: by component, not by prefix
        for inside in ("/", os.path.join(runs, ".trash"), os.path.join(runs, ".trash", "usr"), os.path.join(runs, "real")):
            self.assertTrue(trash.in_trash(inside, env), inside)


class Intents(Case):
    def tree(self):
        found = []
        for folder, _, files in os.walk(self.root):
            for file in sorted(files):
                with open(os.path.join(folder, file), "rb") as f:
                    found.append((folder, file, f.read()))
        return sorted(found)

    def test_only_a_whole_intent_of_this_entry_and_profile_is_valid(self):
        good = self.intent()
        self.assertEqual(set(good), {"version", "kind", "token", "name", "written", "origin", "subject", "steps", "pending", "payload"})
        self.entry("run", "bench", T1, good, kept="x")
        self.assertEqual(self.read("run", f"bench.{T1}"), (trash.VALID, good))
        done = {**good, "steps": {"detach": good["written"]}, "pending": {"step": "bytes", "reason": "busy", "at": good["written"]}}
        self.assertEqual(trash.validate(done, "run", "bench", T1, self.env), done)
        legacy = {"id": "bench-1", "started": 1.5, "device": 1, "inode": 2}
        self.assertEqual(trash.intent("run", "bench", T1, legacy, {"host": "h"}, self.env)["payload"], {"host": "h"})
        for subject, payload in (({"id": "bench-1"}, None), ({"generation": ""}, None), (legacy, []), (legacy, ""), (legacy, 0),
                                 (legacy, {1: "a", "1": "b"}), (legacy, {"deep": [{"raw": b"x"}]}), (legacy, {"pair": (1, 2)}),
                                 (legacy, {"n": float("nan")}), ({**legacy, "started": float("inf")}, None)):
            with self.assertRaises(trash.Invalid):                 # built as it is read: nothing put right in silence
                trash.intent("run", "bench", T1, subject, payload, self.env)
        other = {"NULLIUS_HOME": os.path.join(self.tmp, "other"), "WORKSPACES_DIR": self.root, "RUNS_DIR": self.root}
        os.makedirs(paths.data_dir(other))
        def at(name, **changed):
            return {**good, "name": name, "token": T2, **changed}
        cases = {
            "nothing": (None, trash.MISSING), "cut": (json.dumps(at("cut"))[:-9], trash.DAMAGED), "list": ("[]", trash.DAMAGED),
            "bytes": (b"\xff", trash.DAMAGED), "deep": ('{"a":' * 100000, trash.DAMAGED),
            "twice": (json.dumps(at("twice"))[:-1] + ', "version": 1}', trash.DAMAGED),
            "later": ({"version": 2, "what": "unknown here"}, trash.FUTURE), "zero": (at("zero", version=0), trash.DAMAGED),
            "true": (at("true", version=True), trash.DAMAGED),
            "huge": (at("huge", subject={"id": "b", "started": 10 ** 309, "device": 1, "inode": 2}), trash.DAMAGED),
            "kind": (at("kind", kind="workspace"), trash.DAMAGED), "token": (at("token", token=T1), trash.DAMAGED),
            "name": (at("other"), trash.DAMAGED), "extra": (at("extra", more=1), trash.DAMAGED),
            "short": ({k: v for k, v in at("short").items() if k != "payload"}, trash.DAMAGED),
            "when": (at("when", written="yesterday"), trash.DAMAGED), "leap": (at("leap", written="2026-12-04T10:00:61Z"), trash.DAMAGED),
            "sixty": (at("sixty", written="2026-12-04T10:00:60Z"), trash.DAMAGED), "loose": (at("loose", written="2026-12-4T10:00:00Z"), trash.DAMAGED),
            "never": (json.dumps(at("never", subject={"id": "b", "started": 0, "device": 1, "inode": 2})).replace('"started": 0', '"started": 1e400'), trash.DAMAGED), "steps": (at("steps", steps={"detach": True}), trash.DAMAGED),
            "pending": (at("pending", pending={"step": "bytes"}), trash.DAMAGED), "payload": (at("payload", payload=[]), trash.DAMAGED),
            "origin": (at("origin", origin={"data_dir": "/x"}), trash.DAMAGED),
            "subject": (at("subject", subject={"uid": "u1", "device": 1, "inode": 2, "created": ""}), trash.DAMAGED),
            "id": (at("id", subject={"id": "bench-1"}), trash.DAMAGED),
            "profile": (self.intent("run", "profile", T2, env=other), trash.FOREIGN),
            "roots": (self.intent("run", "roots", T2, env={**self.env, "WORKSPACES_DIR": self.tmp}), trash.FOREIGN),
        }
        for name, (intent, _) in cases.items():
            self.entry("run", name, T2, intent, kept="x")
        before = self.tree()
        for name, (_, state) in cases.items():
            self.assertEqual(self.read("run", f"{name}.{T2}"), (state, None), name)
        self.assertEqual(self.read("run", "stray"), (trash.UNRECOGNISED, None))
        self.assertEqual(self.read("run", f"bench.{T1}", other), (trash.FOREIGN, None))   # another profile's retry
        self.assertEqual(self.tree(), before)                      # every one kept whole

    def test_an_empty_entry_is_told_from_one_that_cannot_be_read(self):
        self.entry("run", "empty", T1)
        self.entry("run", "full", T1, kept="x")
        self.entry("run", "closed", T1, self.intent(name="closed"))
        kind = os.path.join(self.root, ".trash", "run")
        os.symlink(self.tmp, os.path.join(kind, f"link.{T1}"))
        os.mkfifo(os.path.join(kind, f"pipe.{T1}"))
        with open(os.path.join(kind, f"file.{T1}"), "w"):
            pass
        self.assertEqual(self.read("run", f"empty.{T1}"), (trash.EMPTY, None))
        self.assertEqual(self.read("run", f"full.{T1}"), (trash.MISSING, None))
        for name in ("link", "pipe", "file", "gone"):
            self.assertEqual(self.read("run", f"{name}.{T1}"), (trash.UNREADABLE, None), name)
        with mock.patch.object(os, "listdir", side_effect=PermissionError("no listing")):
            self.assertEqual(self.read("run", f"empty.{T1}"), (trash.UNREADABLE, None))
        real = os.open
        def no_intent(path, *a, **k):
            if path == trash.INTENT:
                raise PermissionError("no read")
            return real(path, *a, **k)
        with mock.patch.object(os, "open", no_intent):
            self.assertEqual(self.read("run", f"closed.{T1}"), (trash.UNREADABLE, None))
        self.assertEqual(self.read("run", f"closed.{T1}")[0], trash.VALID)

    def test_an_intent_that_is_no_regular_file_is_neither_read_nor_waited_for(self):
        real = self.entry("run", "real", T1, self.intent(name="real"))
        made = {"pipe": lambda path: os.mkfifo(path), "link": lambda path: os.symlink(os.path.join(real, trash.INTENT), path),
                "folder": lambda path: os.mkdir(path)}
        start = time.monotonic()
        for name, make in made.items():
            make(os.path.join(self.entry("run", name, T1), trash.INTENT))
            self.assertEqual(self.read("run", f"{name}.{T1}"), (trash.UNREADABLE, None), name)   # a pipe with no writer would wait for ever
        self.assertLess(time.monotonic() - start, 2)


class Collector(Case):
    def test_of_two_processes_one_collects_and_the_other_does_not_wait(self):
        with self.assertRaises(FileNotFoundError):                 # no trash, nothing to collect, nothing made
            trash.collector("run", self.env)
        self.assertEqual(os.listdir(self.root), [])
        self.entry("run", "a", T1)
        self.entry("workspace", "a", T1)
        script = textwrap.dedent("""
            import sys
            from nullius import trash
            with trash.collector("run"):
                print("collecting", flush=True)
                sys.stdin.read()
        """)
        app = os.path.dirname(os.path.dirname(os.path.abspath(trash.__file__)))
        other = subprocess.Popen([sys.executable, "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                 env={**os.environ, **self.env, "PYTHONPATH": app})
        self.addCleanup(other.wait, 5)
        self.addCleanup(other.stdin.close)
        self.assertEqual(other.stdout.readline(), "collecting\n")
        other.stdout.close()
        start = time.monotonic()
        with self.assertRaises(ondisk.Busy):
            with trash.collector("run", self.env):
                self.fail("two collectors")
        self.assertLess(time.monotonic() - start, 0.5)
        with trash.collector("workspace", self.env):               # the other kind's is its own
            pass
        other.stdin.close()
        other.wait(5)
        with trash.collector("run", self.env):
            pass
        self.assertEqual(sorted(os.listdir(os.path.join(self.root, ".trash", "run"))), [".collector.lock", f"a.{T1}"])
        self.assertEqual(self.read("run", ".collector.lock"), (trash.UNRECOGNISED, None))

    def test_a_collector_lock_that_is_a_link_or_a_pipe_is_refused_at_once(self):
        self.entry("run", "a", T1)
        lock, outside = os.path.join(self.root, ".trash", "run", ".collector.lock"), os.path.join(self.tmp, "outside")
        start = time.monotonic()
        for make in (lambda: os.symlink(outside, lock), lambda: os.symlink(self.tmp, lock), lambda: os.mkfifo(lock)):
            make()
            with self.assertRaises(OSError) as refused:
                with trash.collector("run", self.env):
                    self.fail("held through it")
            self.assertNotIsInstance(refused.exception, ondisk.Busy)
            os.unlink(lock)
        self.assertLess(time.monotonic() - start, 2)
        self.assertFalse(os.path.lexists(outside))                 # nothing made where the link led


class Collect(Case):
    def setUp(self):
        super().setUp()
        self.did = os.path.join(paths.data_dir(self.env), "did")

    def run_entry(self, name="bench", token=T1, **files):
        return self.entry("run", name, token, self.intent(name=name, token=token), **{"run.json": '{"generation": "g1"}', "log": "x", **files})

    def let(self):
        open(os.path.join(paths.data_dir(self.env), "let"), "w").close()

    def collect(self, **kw):
        return trash.collect(TOY, env=self.env, **kw)

    def test_each_step_is_recorded_once_done_and_the_intent_goes_last(self):
        self.assertEqual(self.collect(), [])                       # no trash: nothing made
        self.assertEqual(os.listdir(self.root), [])
        path, other = self.run_entry(), self.run_entry("other", T2)
        os.mkdir(os.path.join(path, "jobs"))
        [first, second] = self.collect()
        self.assertEqual(first, {"entry": f"bench.{T1}", "done": False, "step": "two", "reason": "not yet", "kept": ["one kept"]})
        self.assertEqual(second["entry"], f"other.{T2}")           # one failing does not stop the next
        state, intent = self.read("run", f"bench.{T1}")
        self.assertEqual((state, list(intent["steps"]), intent["pending"]["step"], intent["pending"]["reason"], intent["payload"]),
                         (trash.VALID, ["one"], "two", "not yet", {"kept": ["one kept"]}))
        self.assertEqual(sorted(os.listdir(path)), ["intent.json", "jobs", "log", "run.json"])   # no byte goes before its steps
        self.let()
        self.assertEqual(self.collect(only=T2), [{"entry": f"other.{T2}", "done": True, "step": None, "reason": "", "kept": ["one kept"]}])
        self.assertTrue(os.path.isdir(path))                       # retried by token: the other waits
        self.assertEqual(self.collect(), [{"entry": f"bench.{T1}", "done": True, "step": None, "reason": "", "kept": ["one kept"]}])
        with open(self.did) as f:
            self.assertEqual(f.read().split(), ["one", "one", "two", "two"])   # a step recorded is not run again
        self.assertEqual(os.listdir(os.path.join(self.root, ".trash", "run")), [".collector.lock"])

    def test_an_entry_that_cannot_be_trusted_is_left_whole_and_reported(self):
        self.let()
        far = {**self.env, "NULLIUS_HOME": os.path.join(self.tmp, "far")}
        os.makedirs(paths.data_dir(far))
        made = {"none": (None, trash.MISSING), "damaged": ("{", trash.DAMAGED), "later": (None, trash.FUTURE),
                "foreign": (None, trash.FOREIGN), "payload": (None, trash.DAMAGED), "another": (None, trash.UNPROVED),
                "norecord": (None, trash.UNPROVED), "unread": (None, trash.UNREADABLE)}
        if not os.geteuid():
            del made["unread"]                                     # root lists a folder of mode 0
        for name, (intent, _) in made.items():
            files = {"run.json": '{"generation": "g1"}', "log": "x"}
            if name == "foreign":
                intent = trash.intent("run", name, T1, {"generation": "g1"}, env=far)   # another profile, the same runs root
            elif name == "payload":
                intent = trash.intent("run", name, T1, {"generation": "g1"}, {"other": 1}, env=self.env)
            elif name == "later":
                intent = {**self.intent(name=name), "version": 2}
            elif name not in ("none", "damaged"):
                intent = self.intent(name=name)
            if name == "another":
                files["run.json"] = '{"generation": "g2"}'         # a run of that name, not the one deleted
            if name == "norecord":
                del files["run.json"]
            self.entry("run", name, T1, intent, **files)
        folder = os.path.join(self.root, ".trash", "run")
        with open(os.path.join(folder, "stray"), "w") as f:        # no entry's name
            f.write("x")
        os.mkdir(os.path.join(folder, f"empty.{T1}"))
        before = {n: tree(os.path.join(folder, n)) for n in os.listdir(folder)}
        if "unread" in made:
            os.chmod(os.path.join(folder, f"unread.{T1}"), 0)
            self.addCleanup(os.chmod, os.path.join(folder, f"unread.{T1}"), 0o700)
        found = {r["entry"]: r for r in self.collect()}
        self.assertEqual({n: r["reason"] for n, r in found.items() if not r["done"]},
                         {**{f"{name}.{T1}": why for name, (_, why) in made.items()}, "stray": trash.UNRECOGNISED})
        self.assertEqual([n for n, r in found.items() if r["done"]], [f"empty.{T1}"])   # recognised, seen to hold nothing
        del before[f"empty.{T1}"]
        if "unread" in made:
            os.chmod(os.path.join(folder, f"unread.{T1}"), 0o700)
        self.assertEqual({n: tree(os.path.join(folder, n)) for n in before}, before)
        self.assertFalse(os.path.exists(self.did))                 # no step ran

    def test_a_kill_between_any_two_writes_is_resumed(self):
        self.let()
        for at, when in (*((at, when) for at in (1, 2, 3) for when in ("before", "after")), (0, "last")):   # one, two, bytes
            with self.subTest(at=at, when=when):
                path = self.run_entry(token=T2)
                os.mkdir(os.path.join(path, "jobs"))
                self.assertEqual(killed(self.env, "tests.test_trash.TOY", at, when), 9)
                if when == "last":
                    self.assertEqual(os.listdir(path), [])         # the intent went last
                self.assertEqual([r["done"] for r in self.collect()], [True])
                self.assertFalse(os.path.lexists(path))
                with open(self.did) as f:
                    self.assertEqual(sorted(set(f.read().split())), ["one", "two"])
                os.unlink(self.did)

    def test_a_removal_of_bytes_stopped_part_way_is_finished(self):
        self.let()
        path = self.run_entry()
        with mock.patch.object(os, "unlink", side_effect=PermissionError(13, "Permission denied", "log")):
            [found] = self.collect()
        self.assertEqual((found["done"], found["step"], found["reason"]), (False, "bytes", "log: Permission denied"))
        self.assertEqual(sorted(os.listdir(path)), ["intent.json", "log", "run.json"])
        os.unlink(os.path.join(path, "log"))
        os.unlink(os.path.join(path, "run.json"))                  # as a kill after the record, removed last, leaves it
        with open(os.path.join(path, "." + T2 + ".part"), "w") as f:   # and one in a write of the intent
            f.write("{")
        self.assertEqual([r["done"] for r in self.collect()], [True])
        self.assertFalse(os.path.lexists(path))

    def test_steps_recorded_out_of_order_or_a_folder_among_the_parts_are_not_acted_on(self):
        self.let()
        skipped = self.run_entry("skipped")
        intent = self.intent(name="skipped")
        with open(os.path.join(skipped, trash.INTENT), "w") as f:  # ``two`` without ``one``: ``one`` would never run
            json.dump({**intent, "steps": {"two": intent["written"]}}, f)
        bare = self.entry("run", "bare", T2, {**self.intent(name="bare", token=T2), "steps": dict.fromkeys(("one", "two"), intent["written"])})
        os.mkdir(os.path.join(bare, "." + T1 + ".part"))           # named as a killed write's file, and no file
        with open(os.path.join(bare, "." + T1 + ".part", "verdict.json"), "w") as f:
            f.write("{}")
        whole = tree(skipped), tree(bare)
        self.assertEqual({r["entry"]: r["reason"] for r in self.collect()}, {f"skipped.{T1}": trash.DAMAGED, f"bare.{T2}": trash.UNPROVED})
        self.assertEqual(((tree(skipped), tree(bare)), os.path.exists(self.did)), (whole, False))

    def test_an_entry_the_filesystem_refuses_does_not_stop_the_next_and_a_token_is_one_or_none(self):
        self.let()
        folder = os.path.join(self.root, ".trash", "run")
        self.run_entry()
        os.mkdir(os.path.join(folder, f"a-empty.{T2}"))
        rmdir = os.rmdir
        with mock.patch.object(os, "rmdir", lambda path, **kw: rmdir(path, **kw) if kw or "a-empty" not in path else rmdir(os.path.join(path, "no"))):
            first, second = self.collect()
        self.assertEqual((first["done"], "No such file" in first["reason"], second["done"]), (False, True, True))
        for token in ("", "nope", T1.upper(), 0):
            with self.assertRaises(trash.Refused):                 # never taken for "every entry"
                self.collect(only=token)
        self.assertTrue(os.path.isdir(os.path.join(folder, f"a-empty.{T2}")))

    def test_a_second_process_does_not_collect_meanwhile(self):
        self.let()
        path = self.run_entry()
        script = "import sys\nfrom nullius import trash\nwith trash.collector('run'):\n    print('held', flush=True)\n    sys.stdin.read()\n"
        other = subprocess.Popen([sys.executable, "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                 env={**os.environ, **self.env, "PYTHONPATH": APP})
        self.addCleanup(other.wait, 5)
        self.addCleanup(other.stdout.close)
        self.addCleanup(other.stdin.close)
        self.assertEqual(other.stdout.readline(), "held\n")
        before = tree(path)
        with self.assertRaises(ondisk.Busy):                       # cleanup is running elsewhere
            self.collect()
        self.assertEqual(tree(path), before)
        other.stdin.close()
        other.wait(5)
        self.assertEqual([r["done"] for r in self.collect()], [True])
