"""``nullius.identity``: the profile a workspaces folder belongs to, the workspace a folder holds."""
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock

from nullius import identity, ondisk, paths


def put(folder, name, data):
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, name), "w") as f:
        json.dump(data, f)


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def profile(self, name, **roots):
        env = {"NULLIUS_HOME": os.path.join(self.tmp, name), **roots}
        os.makedirs(paths.data_dir(env))
        return env


class Profile(Case):
    def test_of_two_profiles_taking_an_unmarked_root_at_once_one_owns_it(self):
        root = os.path.join(self.tmp, "shared")
        os.mkdir(root)
        envs = [self.profile("a", WORKSPACES_DIR=root), self.profile("b", WORKSPACES_DIR=root)]
        both, link, refused, owned = threading.Barrier(2, timeout=5), os.link, [], []
        def together(src, dst):
            both.wait()                                            # each has written its own record, neither has linked
            return link(src, dst)
        def take(env):
            try:
                identity.own(root, env)
                owned.append(env)
            except identity.NotOwner as error:
                refused.append(str(error))
        with mock.patch.object(os, "link", together):
            threads = [threading.Thread(target=take, args=(env,)) for env in envs]
            for t in threads: t.start()
            for t in threads: t.join(10)
        self.assertEqual((len(owned), len(refused)), (1, 1))
        owner = paths.data_dir(owned[0])
        self.assertEqual(refused, [f"This workspaces folder belongs to the profile at {owner}."])
        self.assertEqual(os.listdir(root), [identity.OWNER])       # nothing left beside it
        identity.own(root, owned[0])                               # every later use compares
        loser = next(env for env in envs if env is not owned[0])
        with self.assertRaisesRegex(identity.NotOwner, owner):
            identity.own(root, loser)
        record = os.path.join(root, identity.OWNER)
        kept = os.path.join(self.tmp, "kept")
        os.rename(record, kept)
        for made in ("{", json.dumps({"profile": 1}), json.dumps({"profile": owner, "more": 1}), os.mkfifo, lambda path: os.symlink(kept, path)):
            if callable(made):
                made(record)
            else:
                with open(record, "w") as f:
                    f.write(made)
            with self.assertRaisesRegex(identity.NotOwner, "cannot be read"):
                identity.own(root, owned[0])                       # never read as ours, never taken over, never waited for
            os.unlink(record)
        os.rename(kept, record)
        identity.own(root, owned[0])

    def test_a_first_claim_under_a_closed_umask_is_read_back_by_its_owner(self):
        root, env = os.path.join(self.tmp, "w"), self.profile("a")
        os.mkdir(root)
        old = os.umask(0o477)
        try:
            identity.own(root, env)
        finally:
            os.umask(old)
        self.assertEqual(os.stat(os.path.join(root, identity.OWNER)).st_mode & 0o777, 0o600)
        identity.own(root, env)


class Held(Case):
    def test_a_nested_hold_is_had_at_once_and_another_thread_is_told_busy_until_the_outer_one_ends(self):
        env, said = self.profile("a"), []

        def other():
            try:
                with identity.held(time.monotonic(), env):
                    said.append("had")
            except ondisk.Busy as e:
                said.append(str(e))

        def ask():
            asking = threading.Thread(target=other)
            asking.start(); asking.join(10)
        with identity.held(env=env):
            with identity.held(time.monotonic(), env):         # this thread's own: no wait, though the deadline is past
                ask()
            ask()                                              # the inner hold's end left the outer one held
        ask()
        busy = "Nullius is busy with another change on this profile: try again in a moment"
        self.assertEqual(said, [busy, busy, "had"])


class Workspace(Case):
    def make(self, name, **record):
        folder = os.path.join(self.tmp, name)
        put(folder, "workspace.json", {"name": name, "label": name, "roots": [], **record})
        return folder

    def test_it_is_the_uid_and_a_rename_keeps_it(self):
        folder = self.make("w", uid="u1", created="2026-01-01T00:00:00Z")
        self.assertEqual(identity.workspace(folder), "u1")
        os.rename(folder, folder + "-renamed")
        self.assertEqual(identity.workspace(folder + "-renamed"), "u1")
        self.make("w", uid="u2", created="2026-01-01T00:00:00Z")   # another under its name
        self.assertEqual(identity.workspace(folder + "/"), "u2")
        self.assertIsNone(identity.workspace(os.path.join(self.tmp, "gone")))

    def test_one_without_a_uid_is_its_created_time(self):
        folder = self.make("old", created="2025-01-01T00:00:00Z")
        self.assertEqual(identity.workspace(folder), "2025-01-01T00:00:00Z")
        self.make("old", created="2025-01-02T00:00:00Z")           # rewritten in place: another
        self.assertEqual(identity.workspace(folder), "2025-01-02T00:00:00Z")

    def test_one_with_nothing_to_match_or_of_another_version_is_no_one(self):
        self.assertIsNone(identity.workspace(self.make("blank", uid="", created="")))
        self.assertIsNone(identity.workspace(self.make("later", uid="u1", version=2)))   # one ``workspace.load`` does not read
        put(os.path.join(self.tmp, "cut"), "workspace.json", {"name": "cut"})
        self.assertIsNone(identity.workspace(os.path.join(self.tmp, "cut")))
