"""``nullius.trash``: where an entry goes while it is deleted, what discovery leaves out, its intent."""
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from nullius import identity, paths, trash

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

    def intent(self, kind="run", name="bench", env=None):
        return trash.intent(kind, os.path.join(self.root, name), env=env or self.env)

    def read(self, kind, entry, env=None):
        return trash.read(kind, entry, env or self.env)


class Paths(Case):
    def test_the_token_follows_the_last_dot_of_one_path_component(self):
        self.assertEqual(trash.parse(f"a.{T1}"), ("a", T1))
        self.assertEqual(trash.parse(f"a.b.{T1}"), ("a.b", T1))    # never an entry of ``a``
        self.assertEqual(trash.parse(f"v1.2.{T1}.{T2}"), (f"v1.2.{T1}", T2))
        for other in ("a", T1, f".{T1}", f"a.{T1.upper()}", f"a.{T1[:-1]}", f"a.{T1}0", f"a-{T1}", 
                      f"a/b.{T1}", f"../a.{T1}", f"/a.{T1}", f"...{T1}", f"..{T1}", f"a\0b.{T1}", "", None, 1):
            self.assertIsNone(trash.parse(other), other)
        self.assertRegex(trash.token(), r"\A[0-9a-f]{32}\Z")
        path = trash.destination("run", "a.b", T1, self.env)
        self.assertEqual(path, os.path.join(self.root, trash.FOLDER, "run", f"a.b.{T1}"))
        self.assertEqual(os.stat(os.path.dirname(path)).st_mode & 0o777, 0o700)
        for name, token in (("", T1), ("a/b", T1), ("..", T1), (".", T1), ("a\0", T1), (None, T1), ("a", "nope"), ("a", T1.upper()), ("a", None)):
            with self.assertRaises(trash.Refused):
                trash.destination("run", name, token, self.env)
        self.assertIsNone(self.read("run", f"../run/a.b.{T1}"))
        for use in (lambda: trash.destination("job", "a", T1, self.env), lambda: trash.intent("job", self.root, self.env)):
            with self.assertRaises(trash.Refused):
                use()

    def test_a_run_and_a_workspace_of_one_name_neither_bar_nor_meet_each_other(self):
        run = self.entry("run", "same", T1, self.intent("run", "same"))
        workspace = self.entry("workspace", "same", T1, self.intent("workspace", "same"))
        self.assertNotEqual(run, workspace)
        self.assertEqual([self.read(kind, f"same.{T1}")["kind"] for kind in trash.KINDS], list(trash.KINDS))
        os.rename(os.path.join(run, trash.INTENT), os.path.join(run, "moved"))
        self.assertIsNone(self.read("run", f"same.{T1}"))
        self.assertEqual(self.read("workspace", f"same.{T1}")["kind"], "workspace")

    def test_each_kind_is_read_under_its_own_configured_root_only(self):
        runs = os.path.join(self.tmp, "runs")
        os.mkdir(runs)
        apart = {**self.env, "RUNS_DIR": runs}
        self.assertEqual(os.path.dirname(trash.destination("run", "a", T1, apart)), os.path.join(runs, trash.FOLDER, "run"))
        self.assertEqual(os.path.dirname(trash.destination("workspace", "a", T1, apart)), os.path.join(self.root, trash.FOLDER, "workspace"))
        link = os.path.join(self.tmp, "link")                      # a configured root may be an alias
        os.symlink(runs, link)
        self.assertEqual(trash.destination("run", "a", T1, {**apart, "RUNS_DIR": link}), os.path.join(runs, trash.FOLDER, "run", f"a.{T1}"))
        self.entry("run", "misplaced", T1, self.intent("run", "misplaced"))   # in the workspaces root: no run trash of this configuration
        self.entry("run", "hollow", T1)
        self.assertIsNone(self.read("run", f"misplaced.{T1}", apart))
        self.entry("run", "ours", T1, self.intent("run", "ours", env=apart), env=apart)
        self.assertEqual(self.read("run", f"ours.{T1}", apart)["kind"], "run")

    def test_an_existing_destination_refuses(self):
        path = self.entry("run", "a", T1, kept="x")
        with self.assertRaisesRegex(trash.Refused, "exists"):
            trash.destination("run", "a", T1, self.env)
        self.assertEqual(os.listdir(path), ["kept"])
        trash.destination("run", "a", T2, self.env)                # the same name under another token
        os.symlink(os.path.join(self.tmp, "nowhere"), os.path.join(self.root, trash.FOLDER, "run", f"b.{T1}"))   # a link to nothing counts
        with self.assertRaisesRegex(trash.Refused, "exists"):
            trash.destination("run", "b", T1, self.env)

    def test_deleting_folders_that_are_not_ours_alone_refuse(self):
        def refused(reason, kind="run"):
            for use in (lambda: trash.destination(kind, "a", T1, self.env), lambda: trash.folder(kind, env=self.env)):
                with self.assertRaisesRegex(trash.Refused, reason):
                    use()
        trash.destination("run", "a", T1, self.env)
        top, kind = os.path.join(self.root, trash.FOLDER), os.path.join(self.root, trash.FOLDER, "run")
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

    def test_only_the_deleting_folder_of_the_configured_roots_is_left_out_of_discovery(self):
        runs = os.path.join(self.tmp, "runs")
        env = {**self.env, "RUNS_DIR": runs}
        entry = self.entry("workspace", "w", T1)
        inner = os.path.join(runs, trash.FOLDER, "run", f"r.{T1}", "jobs")
        os.makedirs(inner)
        os.makedirs(os.path.join(self.root, "w", trash.FOLDER))
        unrelated = os.path.join(self.tmp, "imports", trash.FOLDER, "job")   # a folder that merely has the name
        os.makedirs(unrelated)
        alias, into = os.path.join(self.tmp, "alias"), os.path.join(self.tmp, "into")
        os.symlink(self.root, alias)
        os.symlink(inner, into)                                    # an alias into real trash
        os.symlink(unrelated, os.path.join(entry, "out"))
        for inside in (os.path.join(self.root, trash.FOLDER), entry, os.path.join(entry, "jobs", "j"), os.path.join(alias, trash.FOLDER, "workspace"),
                       os.path.join(runs, trash.FOLDER), inner, into, os.path.join(into, "j"), os.path.join(self.root, "w", "..", trash.FOLDER, "workspace"),
                       os.path.join(into, ".."),                   # the entry itself: ``..`` after the link, not of its name
                       os.path.join(entry, "out", "..", "..", "..", "root", trash.FOLDER)):
            self.assertTrue(trash.in_trash(inside, env), inside)
        for outside in (self.root, runs, os.path.join(self.root, "w"), os.path.join(self.root, "w", trash.FOLDER), os.path.join(self.root, ".deletingx"),
                        unrelated, os.path.dirname(unrelated), os.path.join(entry, "out"), os.path.join(entry, "out", ".."),
                        os.path.join(entry, "..", "..", "..", "w")):
            self.assertFalse(trash.in_trash(outside, env), outside)
        self.assertFalse(trash.in_trash(os.path.join(runs, trash.FOLDER), self.env))   # no root of this configuration
        os.symlink(unrelated, os.path.join(runs, "linked"))
        self.assertFalse(trash.in_trash(os.path.join(runs, "linked"), env))
        os.rename(os.path.join(runs, trash.FOLDER), os.path.join(runs, "real"))
        os.symlink(os.path.join(runs, "real"), os.path.join(runs, trash.FOLDER))
        for inside in (os.path.join(runs, trash.FOLDER), os.path.join(runs, trash.FOLDER, "run", f"r.{T1}"), into):   # a linked one, and under it
            self.assertTrue(trash.in_trash(inside, env), inside)
        os.unlink(os.path.join(runs, trash.FOLDER))
        os.symlink("/", os.path.join(runs, trash.FOLDER))              # one that leads to the top: by component, not by prefix
        for inside in ("/", os.path.join(runs, trash.FOLDER), os.path.join(runs, trash.FOLDER, "usr"), os.path.join(runs, "real")):
            self.assertTrue(trash.in_trash(inside, env), inside)


class Intents(Case):
    def test_an_intent_is_its_kind_original_path_and_profile_only(self):
        good = self.intent()
        self.assertEqual(good, {"kind": "run", "path": os.path.join(self.root, "bench"), "profile": identity.profile(self.env)})
        self.entry("run", "bench", T1, good, kept="x")
        self.assertEqual(self.read("run", f"bench.{T1}"), good)
        cases = {"nothing": None, "cut": json.dumps(good)[:-3], "list": "[]", "bytes": b"\xff",
                 "extra": {**good, "more": 1}, "short": {"kind": "run", "path": "/x"}, "number": {**good, "path": 1},
                 "kind": {**good, "kind": "workspace"}}
        for name, intent in cases.items():
            self.entry("run", name, T2, intent, kept="x")
            self.assertIsNone(self.read("run", f"{name}.{T2}"), name)
        self.assertIsNone(self.read("run", "stray"))
        self.assertEqual(os.listdir(os.path.join(self.root, trash.FOLDER, "run", f"cut.{T2}")).count("kept"), 1)   # kept whole

    def test_an_intent_that_is_no_regular_file_or_under_a_link_is_not_read(self):
        real = self.entry("run", "real", T1, self.intent(name="real"))
        made = {"pipe": lambda path: os.mkfifo(path), "link": lambda path: os.symlink(os.path.join(real, trash.INTENT), path),
                "folder": lambda path: os.mkdir(path)}
        for name, make in made.items():
            make(os.path.join(self.entry("run", name, T1), trash.INTENT))
            self.assertIsNone(self.read("run", f"{name}.{T1}"), name)   # a pipe with no writer would wait for ever
        os.symlink(real, os.path.join(self.root, trash.FOLDER, "run", f"linked.{T1}"))
        self.assertIsNone(self.read("run", f"linked.{T1}"))
