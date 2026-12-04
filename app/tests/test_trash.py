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

from nullius import ondisk, paths, trash

T1, T2 = "0123456789abcdef" * 2, "f" * 32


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
