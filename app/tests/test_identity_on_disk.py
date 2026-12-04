"""``nullius.identity``: the profile a root belongs to, the same workspace, the same run."""
import json
import os
import shutil
import tempfile
import threading
import unittest
from unittest import mock

from nullius import identity, paths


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
    def test_an_origin_is_its_own_profile_and_roots_and_no_other(self):
        a, b = self.profile("a"), self.profile("b")
        recorded = json.loads(json.dumps(identity.origin(a)))
        self.assertTrue(identity.same_origin(recorded, a))
        self.assertFalse(identity.same_origin(recorded, b))
        for moved in ("WORKSPACES_DIR", "RUNS_DIR"):               # the same profile, a root relocated
            self.assertFalse(identity.same_origin(recorded, {**a, moved: os.path.join(self.tmp, "elsewhere")}))
        self.assertFalse(identity.same_origin({**recorded, "runs_root": 1}, a))
        self.assertFalse(identity.same_origin(recorded, {"NULLIUS_HOME": os.path.join(self.tmp, "none")}))
        os.rename(a["NULLIUS_HOME"], a["NULLIUS_HOME"] + "-old")    # another profile made at the same path
        os.makedirs(paths.data_dir(a))
        self.assertFalse(identity.same_origin(recorded, a))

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
        record, mine = os.path.join(root, identity.OWNER), identity.origin(owned[0])["data_dir"]
        kept = os.path.join(self.tmp, "kept")
        os.rename(record, kept)
        wrong = ["{", json.dumps({"version": True, "data_dir": mine}), json.dumps({"version": 2, "data_dir": mine}),
                 json.dumps({"version": 1, "data_dir": {**mine, "device": True}}), json.dumps({"version": 1, "data_dir": {**mine, "inode": str(mine["inode"])}}),
                 json.dumps({"version": 1, "data_dir": mine})[:-1] + ', "version": 1}', os.mkfifo, lambda path: os.symlink(kept, path)]
        for made in wrong:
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


class Workspace(Case):
    def make(self, name, **record):
        folder = os.path.join(self.tmp, name)
        put(folder, "workspace.json", {"name": name, **record})
        return folder

    def test_a_rename_keeps_it_and_a_copy_under_its_name_is_another(self):
        folder = self.make("w", uid="u1", created="2026-01-01T00:00:00Z")
        before = identity.workspace(folder)
        self.assertEqual((before["uid"], before["created"], before["inode"]), ("u1", "2026-01-01T00:00:00Z", os.stat(folder).st_ino))
        os.rename(folder, folder + "-renamed")
        renamed = identity.workspace(folder + "-renamed")
        self.assertTrue(identity.same_workspace(before, renamed))
        self.assertEqual(identity.digest(before), identity.digest(renamed))
        shutil.copytree(folder + "-renamed", folder)               # a replacement carrying the copied UID
        copy = identity.workspace(folder)
        self.assertEqual(copy["uid"], "u1")
        self.assertFalse(identity.same_workspace(before, copy))
        self.assertNotEqual(identity.digest(before), identity.digest(copy))
        self.assertFalse(identity.same_workspace(before, identity.workspace(os.path.join(self.tmp, "gone"))))
        self.assertFalse(identity.same_workspace(None, None))

    def test_it_is_read_through_a_folder_its_caller_holds(self):
        folder = self.make("w", uid="u1", created="2026-01-01T00:00:00Z")
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        before = identity.workspace(fd)
        self.assertEqual(before, identity.workspace(folder))
        os.rename(folder, folder + "-renamed")
        self.make("w", uid="u2", created="2026-02-02T00:00:00Z")   # another under its name: the held folder is still the first
        self.assertEqual(identity.workspace(fd), before)
        self.assertEqual(identity.workspace(folder)["uid"], "u2")
        os.fstat(fd)                                               # left open for its caller
        run = os.path.join(self.tmp, "run")
        put(run, "run.json", {"generation": "g1"})
        held = os.open(run, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, held)
        self.assertEqual(identity.run(held), {"generation": "g1"})

    def test_one_with_nothing_to_match_or_no_regular_record_is_no_one(self):
        for record in ({}, {"created": ""}, {"uid": "", "created": ""}, {"uid": None, "created": "2026-01-01T00:00:00Z"}, {"uid": 1}):
            folder = self.make("w", **record)
            os.unlink(os.path.join(folder, "workspace.json"))
            put(folder, "workspace.json", record)                  # not even a name
            self.assertIsNone(identity.workspace(folder), record)
        self.assertIsNotNone(identity.workspace(self.make("first", uid="u1")))          # from before versions
        self.assertIsNotNone(identity.workspace(self.make("now", uid="u1", version=1)))
        for version in (2, "1", True, None):                       # one ``workspace.load`` does not read
            self.assertIsNone(identity.workspace(self.make(f"v{version}", uid="u1", version=version)), version)
        parent, link = os.path.join(self.tmp, "parent"), os.path.join(self.tmp, "w-link")
        os.symlink(self.tmp, parent)
        os.symlink(os.path.join(self.tmp, "now"), link)
        self.assertEqual(identity.workspace(os.path.join(parent, "now")), identity.workspace(os.path.join(self.tmp, "now")))   # an aliased root
        for spelt in ("", "/", "/.", "/./", "//.//"):
            self.assertIsNone(identity.workspace(link + spelt), spelt)   # a link in its place lends nothing, however it is spelt
            self.assertIsNotNone(identity.workspace(os.path.join(self.tmp, "now") + spelt), spelt)
        self.assertIsNotNone(identity.workspace(link + "/../now/"))   # ``..`` after a link is the system's to read
        empty = {"uid": "", "device": 1, "inode": 2, "created": ""}
        self.assertFalse(identity.valid_workspace(empty))
        self.assertFalse(identity.same_workspace(empty, empty))
        real = self.make("real", uid="u1")
        for made in (os.mkfifo, lambda path: os.symlink(os.path.join(real, "workspace.json"), path)):
            os.unlink(os.path.join(folder, "workspace.json"))
            made(os.path.join(folder, "workspace.json"))
            self.assertIsNone(identity.workspace(folder))          # a pipe is not waited for, a link not followed

    def test_one_without_a_uid_needs_its_folder_and_created_time_all_three(self):
        folder = self.make("old", created="2025-01-01T00:00:00Z")
        before = identity.workspace(folder)
        self.assertEqual(before["uid"], "")
        self.assertTrue(identity.same_workspace(before, identity.workspace(folder)))
        self.assertTrue(identity.same_workspace(before, json.loads(json.dumps(before))))   # as an intent carries it
        for field, other in (("created", "2025-01-02T00:00:00Z"), ("device", before["device"] + 1), ("inode", before["inode"] + 1), ("uid", "u1")):
            self.assertFalse(identity.same_workspace(before, {**before, field: other}), field)
            self.assertNotEqual(identity.digest(before), identity.digest({**before, field: other}), field)
        self.make("old", created="2025-01-02T00:00:00Z")           # rewritten in place: the same folder, another created
        self.assertFalse(identity.same_workspace(before, identity.workspace(folder)))
        self.assertFalse(identity.same_workspace(before, {k: v for k, v in before.items() if k != "created"}))


class Run(Case):
    def test_two_runs_with_one_id_and_start_are_two_runs(self):
        record = {"id": "bench-1700000000", "started": 1700000000.5}
        first, second = os.path.join(self.tmp, "runs", "bench"), os.path.join(self.tmp, "other", "bench")
        put(first, "run.json", record)
        put(second, "run.json", record)
        a, b = identity.run(first), identity.run(second)
        self.assertEqual((a["id"], a["started"]), (b["id"], b["started"]))
        self.assertTrue(identity.same_run(a, identity.run(first)))
        self.assertFalse(identity.same_run(a, b))
        self.assertFalse(identity.same_run({"id": a["id"]}, {"id": a["id"]}))   # an id alone proves nothing
        self.assertFalse(identity.same_run(a, {**a, "started": a["started"] + 1}))
        put(first, "run.json", {**record, "generation": "g1"})
        put(second, "run.json", {**record, "generation": "g2"})
        new = identity.run(first)
        self.assertEqual(new, {"generation": "g1"})
        self.assertTrue(identity.same_run(new, {"generation": "g1"}))
        self.assertFalse(identity.same_run(new, identity.run(second)))
        self.assertFalse(identity.same_run(new, a))                # confirmed before it had one: confirm again
        put(first, "run.json", {"id": "bench-1700000000"})
        self.assertIsNone(identity.run(first))
        for generation in (None, "", 1):                           # there and worthless: never the older proof instead
            put(first, "run.json", {**record, "generation": generation})
            self.assertIsNone(identity.run(first), generation)
        self.assertFalse(identity.same_run({**a, "generation": None}, {**a, "generation": None}))
        self.assertFalse(identity.same_run({**a, "device": True}, {**a, "device": True}))
        with open(os.path.join(first, "run.json"), "w") as f:
            f.write('{"id": "bench-1700000000", "started": 1e400}')   # read as infinity
        self.assertIsNone(identity.run(first))
        for never in (float("inf"), float("nan")):
            self.assertFalse(identity.valid_run({**a, "started": never}))
        os.symlink(second, os.path.join(self.tmp, "linked"))
        self.assertEqual(identity.run(second), {"generation": "g2"})
        for spelt in ("", "/", "/.", "/./"):
            self.assertIsNone(identity.run(os.path.join(self.tmp, "linked") + spelt), spelt)   # as ``execution.run_folder`` refuses it
            self.assertEqual(identity.run(second + spelt), {"generation": "g2"}, spelt)
        self.assertFalse(identity.valid_run({**a, "started": 10 ** 309}))
