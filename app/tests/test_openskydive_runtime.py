import importlib.util
import io
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

RUNTIME = Path(__file__).resolve().parents[1] / "nullius/catalogue/agents/openskydive/runtime"


def load(name):
    spec = importlib.util.spec_from_file_location(f"openskydive_{name}", RUNTIME / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build = load("build")
identity = load("identity")
REF = "8f79c0b750aa7549c15d9632d83467f9c7c5ea9a"


def git(folder, *words):
    return subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *words],
                          check=True, capture_output=True, text=True).stdout.strip()


class RuntimeTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stderr(io.StringIO()))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cache, self.source = self.root / "cache", self.root / "source"
        scripts = self.source / "scripts"
        (scripts / "computer-use-patches").mkdir(parents=True)
        (scripts / "computer-use.ref").write_text(f"repo=https://example.invalid/cu\nref={'a' * 40}\nlinux_ref={REF}\n")
        (scripts / "computer_use_patches.py").write_text(f"print('{REF}')\n")
        (scripts / "computer-use-patches/0002-one.patch").write_text("one\n")
        git(self.root, "init", "-q", str(self.source))
        self.commit()
        self.made, self.whole = [], True
        self.enterContext(mock.patch.object(build, "build_driver", self.fake_driver))
        self.enterContext(mock.patch.object(build, "build_desktop", self.fake_desktop))
        self.enterContext(mock.patch.object(build, "participant", self.fake_participant))
        self.enterContext(mock.patch.object(build.platform, "machine", return_value="x86_64"))

    def commit(self):
        git(self.source, "add", "-A")
        git(self.source, "commit", "-q", "--allow-empty", "-m", "change")

    def fake_driver(self, work, facts, key):
        self.made.append("driver")
        wheel = work / "out" / "driver.whl"
        wheel.write_text(json.dumps(facts["patches"]))
        build.write_json(work / "out" / "record.json", {
            "key": key, "ref": facts["ref"], "patches": facts["patches"], "tree": "t", "wheel": wheel.name,
            "id": build.sha256(wheel)})

    def fake_desktop(self, work, _driver_dir, driver_record, key):
        self.made.append("desktop")
        archive = work / "out" / "desktop.tar.gz"
        stage = work / "stage"
        (stage / "env/bin").mkdir(parents=True)
        (stage / "driver").write_text(driver_record["id"])
        if self.whole:
            (stage / "env/bin/conda-unpack").write_text("unpack")
        build.pack(stage, archive)
        build.write_json(work / "out" / "record.json", {
            "key": key, "driver": driver_record["id"], "file": archive.name, "sha256": build.sha256(archive),
            "bytes": archive.stat().st_size})

    def fake_participant(self, _install, _source, _driver_dir, _driver_record, extras):
        self.made.append("participant" + "".join(f"+{name}" for name in extras))
        return {}

    def run_build(self, install="install", extra=(), commit=None):
        self.made.clear()
        return build.main(["--install", str(self.root / install), "--source", str(self.source), "--cache", str(self.cache),
                           *(["--commit", commit] if commit else []), *(w for x in extra for w in ("--extra", x))])

    def test_what_did_not_change_is_not_built_again(self):
        self.assertEqual(self.run_build(), 0)
        self.assertEqual(self.made, ["driver", "desktop", "participant"])
        self.assertEqual(self.run_build("other", extra=["live"]), 0)
        self.assertEqual(self.made, ["participant+live"])
        self.commit()
        self.assertEqual(self.run_build("third"), 0)
        self.assertEqual(self.made, ["participant"])
        (self.source / "scripts/computer-use-patches/0002-one.patch").write_text("two\n")
        self.commit()
        self.assertEqual(self.run_build("fourth"), 0)
        self.assertEqual(self.made, ["driver", "desktop", "participant"])

    def test_the_manifest_names_what_is_installed(self):
        self.run_build(extra=["live"], commit=git(self.source, "rev-parse", "HEAD"))
        out = self.root / "install/runtime"
        manifest = identity.manifest(self.root / "install")
        self.assertEqual(manifest["openskydive"]["commit"], git(self.source, "rev-parse", "HEAD"))
        self.assertEqual(manifest["driver"]["ref"], REF)
        self.assertEqual([patch["name"] for patch in manifest["driver"]["patches"]], ["0002-one.patch"])
        self.assertEqual(manifest["extras"], ["live"])
        self.assertEqual(build.sha256(out / manifest["desktop"]["file"]), manifest["desktop"]["sha256"])

    def test_the_source_is_fetched_at_its_commit(self):
        commit, target = git(self.source, "rev-parse", "HEAD"), self.root / "install/src"
        target.mkdir(parents=True)
        (target / "left").write_text("over")
        given = ["--install", str(self.root / "install"), "--cache", str(self.cache), "--repository", str(self.source)]
        with tempfile.TemporaryFile("w") as log, redirect_stderr(log):
            self.assertEqual(build.main([*given, "--commit", commit]), 0)
        self.assertEqual(git(target, "rev-parse", "HEAD"), commit)
        self.assertFalse((target / "left").exists())
        with self.assertRaises(SystemExit):
            build.main(given)

    def test_what_a_stopped_build_left_is_removed(self):
        self.run_build()
        target, = (path for path in (self.cache / "driver").iterdir() if path.is_dir())
        mine, other = target.with_name(f".{target.name}-dead"), target.with_name(".other-dead")
        for folder in (mine, other):
            (folder / "out").mkdir(parents=True)
        self.assertEqual(self.run_build("other"), 0)
        self.assertEqual(self.made, ["participant"])
        self.assertFalse(mine.exists())
        self.assertTrue(other.exists())

    def test_a_failed_build_is_not_kept(self):
        def fails(work, _driver_dir, _driver_record, _key):
            (work / "out" / "desktop.tar.gz").write_text("half")
            raise build.BuildFailed("no")
        with mock.patch.object(build, "build_desktop", fails):
            self.assertEqual(self.run_build(), 1)
        self.assertFalse((self.root / "install/runtime/manifest.json").exists())
        self.assertEqual([p.name for p in (self.cache / "desktop").iterdir() if p.suffix != ".lock"], [])
        self.assertEqual(self.run_build(), 0)
        self.assertEqual(self.made, ["desktop", "participant"])

    def test_a_damaged_build_is_refused(self):
        self.run_build()
        for path in (self.cache / "desktop").glob("*/desktop.tar.gz"):
            path.write_text("other")
        self.assertEqual(self.run_build("other"), 1)
        self.assertFalse((self.root / "other/runtime/manifest.json").exists())

    def test_a_kept_build_under_another_name_is_refused(self):
        for kind in ("driver", "desktop"):
            with self.subTest(kind):
                shutil.rmtree(self.cache, ignore_errors=True)
                self.run_build()
                old, = (p for p in (self.cache / kind).iterdir() if p.is_dir())
                kept = self.root / kind
                shutil.copytree(old, kept)
                patch = self.source / "scripts/computer-use-patches/0002-one.patch"
                patch.write_text(patch.read_text() + kind)
                self.commit()
                self.run_build("next")
                new, = (p for p in (self.cache / kind).iterdir() if p.is_dir() and p != old)
                shutil.rmtree(new)
                shutil.copytree(kept, new)
                self.assertEqual(self.run_build("next"), 1)
                self.assertFalse((self.root / "next/runtime/manifest.json").exists())

    def test_the_desktop_runs_its_own_python_alone(self):
        root = self.root / "desktop"
        (root / "env/bin").mkdir(parents=True)
        shutil.copy(RUNTIME / "desktop/python", root / "python")
        fake = root / "env/bin/python"
        fake.write_text('#!/bin/sh\necho "$1|$COMPUTER_USE_PYTHON|$PYTHONPATH|$PYTHONHOME|$DISPLAY"\n')
        fake.chmod(0o755)
        got = subprocess.run([root / "python", "-c", "x"], capture_output=True, text=True, check=True, env={
            "PATH": os.environ["PATH"], "PYTHONPATH": "/other", "PYTHONHOME": "/other", "DISPLAY": ":7",
            "COMPUTER_USE_PYTHON": "/other/python"}).stdout.strip()
        self.assertEqual(got, f"-I|{fake.resolve()}|||:7")

    def test_another_commit_or_an_edited_checkout_is_refused(self):
        self.assertEqual(self.run_build(commit="b" * 40), 1)
        (self.source / "scripts/computer-use.ref").write_text("repo=x\nref=y\n")
        self.assertEqual(self.run_build(), 1)
        self.assertEqual(self.made, [])

    def test_both_sides_must_hold_one_driver(self):
        self.run_build()
        install = self.root / "install"
        ours = identity.manifest(install)
        theirs = {name: ours[name] for name in ("schema", "platform", "driver")}
        self.assertEqual(identity.check(install, json.dumps(theirs)), ours["driver"]["id"])
        for name, value in (("id", "0" * 64), ("ref", "b" * 40), ("patches", []), ("tree", "u")):
            with self.assertRaisesRegex(identity.Mismatch, name):
                identity.check(install, dict(theirs, driver=dict(ours["driver"], **{name: value})))
        with self.assertRaises(identity.Mismatch):
            identity.check(install, {})

    def test_an_archive_does_not_depend_on_when_it_is_made(self):
        stage = self.root / "stage"
        (stage / "env").mkdir(parents=True)
        shutil.copy(RUNTIME / "desktop/python", stage / "python")
        os.symlink("python", stage / "env/link")
        first, second = self.root / "1.tar.gz", self.root / "2.tar.gz"
        build.pack(stage, first)
        os.utime(stage / "python", (1, 1))
        build.pack(stage, second)
        self.assertEqual(first.read_bytes(), second.read_bytes())
        with tarfile.open(first) as tar:
            self.assertEqual(sorted(tar.getnames()), ["env", "env/link", "python"])

    def pack_with(self, script):
        tools, work = self.root / "tools", self.root / "work"
        (tools / "bin").mkdir(parents=True)
        work.mkdir()
        program = tools / "bin/conda-pack"
        program.write_text("#!/bin/sh\nwhile [ $# -gt 0 ]; do [ \"$1\" = -o ] && out=$2; shift; done\n" + script)
        program.chmod(0o755)
        with open(self.root / "log", "w") as log, redirect_stderr(log):
            build.pack_environment(tools, self.root / "env", work / "stage", work / "tmp", build.variables(self.root))
        return work

    def test_the_desktop_is_packed_with_temporary_files_on_its_own_disk(self):
        with mock.patch.dict(os.environ, {"TMPDIR": "/another/disk"}):
            work = self.pack_with('mkdir -p "$out/bin"; echo "$TMPDIR" > "$out/bin/conda-unpack"\n')
        self.assertEqual((work / "stage/bin/conda-unpack").read_text().strip(), str(work / "tmp"))

    def test_a_desktop_packed_in_part_is_refused(self):
        self.whole = False
        self.assertEqual(self.run_build(), 1)
        self.assertFalse((self.root / "install/runtime/manifest.json").exists())
        self.assertEqual([p.name for p in (self.cache / "desktop").iterdir() if p.suffix != ".lock"], [])
        self.whole = True
        self.assertEqual(self.run_build(), 0)

    def test_a_desktop_kept_in_part_by_an_earlier_version_is_built_again(self):
        with mock.patch.object(build, "DESKTOP_BUILD", 1):
            self.assertEqual(self.run_build(), 0)
        archive, = (self.cache / "desktop").glob("*/desktop.tar.gz")
        (self.root / "empty").mkdir()
        build.pack(self.root / "empty", archive)
        record = build.read_json(archive.with_name("record.json"))
        build.write_json(archive.with_name("record.json"), dict(record, sha256=build.sha256(archive)))
        self.assertEqual(self.run_build("other"), 0)
        self.assertEqual(self.made, ["desktop", "participant"])

    def test_the_entry_builds_the_commit_it_names(self):
        entry = json.loads((RUNTIME.parent / "agent.json").read_text())
        for name, version in entry["versions"].items():
            live = name == "16a17a4"
            install, upstream = version["install"], version["upstream"]
            self.assertNotIn("project", install)
            command, = install["commands"]
            self.assertEqual(command[command.index("--commit") + 1], upstream["tested"])
            self.assertEqual(command[command.index("--repository") + 1], upstream["repository"])
            self.assertEqual(command[command.index("--install"):], [
                "--install", "{install}", "--repository", upstream["repository"], "--commit", upstream["tested"],
                "--cache", "{cache}", *(("--extra", "live") if live else ())])
            self.assertEqual({path.name for path in build.LOCKS.iterdir()},
                             {Path(name).name for name in (*build.DRIVER_LOCKS, *build.DESKTOP_LOCKS)}
                             | {f"{name}.pip" for name in (*build.PARTICIPANT_LOCKS, *build.EXTRAS)})
            self.assertEqual({name for name in install["files"] if "/locks/" in name},
                             {f"runtime/locks/{path.name}" for path in build.LOCKS.iterdir() if live or path.name != "live.pip"})

    def test_the_locks_pin_every_package(self):
        for path in build.LOCKS.glob("*.conda"):
            for line in path.read_text().splitlines()[1:]:
                self.assertRegex(line, r"^https://conda\.anaconda\.org/conda-forge/\S+#sha256:[0-9a-f]{64}$")
        for path in build.LOCKS.glob("*.pip"):
            wanted = [line for line in path.read_text().replace("\\\n", " ").splitlines()
                      if line.strip() and not line.lstrip().startswith("#")]
            self.assertTrue(wanted)
            for line in wanted:
                self.assertRegex(line, r"^[\w.\[\]-]+==\S+(\s+--hash=sha256:[0-9a-f]{64})+\s*$")

    def test_a_download_with_another_sum_is_refused(self):
        with mock.patch.object(build.urllib.request, "urlopen", return_value=io.BytesIO(b"other")), \
                self.assertRaisesRegex(build.BuildFailed, "not the pinned one"):
            build.fetch("https://example.invalid/x", "0" * 64, self.root / "taken")

    def test_two_installs_at_once_build_once(self):
        built = []

        def install():
            with build.published(self.cache, "desktop", "k" * 20) as (_, work):
                if work is not None:
                    time.sleep(0.5)
                    (work / "out/record.json").write_text("{}")
                    built.append(work)

        both = [threading.Thread(target=install) for _ in range(2)]
        for one in both:
            one.start()
        for one in both:
            one.join(20)
        self.assertEqual(len(built), 1)


class ParticipantTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ran, self.given = [], []
        self.listed = dict(build.pinned_in(("bridge", "backend", "live")), **{name: "1" for name in build.OWN})
        self.enterContext(mock.patch.object(build, "run", self.fake_run))

    def fake_run(self, command, given, capture=False):
        self.ran.append([str(word) for word in command])
        self.given.append(given)
        return json.dumps([{"name": n, "version": v} for n, v in self.listed.items()]) if capture else ""

    def install(self):
        return build.participant(self.root / "install", self.root / "src", self.root, {"wheel": "d.whl"}, ["live"])

    def test_only_the_locks_come_from_the_network(self):
        old = self.root / "install/.venv/old"
        old.mkdir(parents=True)
        self.assertEqual(self.install(), self.listed)
        self.assertFalse(old.exists())
        sync, = (words for words in self.ran if words[:3] == ["uv", "pip", "sync"])
        self.assertIn("--require-hashes", sync)
        self.assertEqual(sync[sync.index("--only-binary") + 1], ":all:")
        self.assertEqual(sync[-3:], [str(build.LOCKS / f"{name}.pip") for name in ("bridge", "backend", "live")])
        installs = [words for words in self.ran if words[:3] == ["uv", "pip", "install"]]
        self.assertEqual(len(installs), 2)
        for words in installs:
            self.assertIn("--no-index", words)
            self.assertIn("--no-deps", words)
        self.assertIn("--no-build-isolation", installs[1])

    def test_the_python_is_found_where_the_installer_keeps_it(self):
        with mock.patch.dict(os.environ, {"HOME": "/theirs", "UV_PYTHON_DOWNLOADS": "never"}):
            self.install()
        self.assertEqual(self.ran[0][:2], ["uv", "venv"])
        self.assertEqual((self.given[0]["HOME"], self.given[0]["UV_PYTHON_DOWNLOADS"]), ("/theirs", "never"))

    def test_a_package_outside_the_locks_is_refused(self):
        self.listed["extra"] = "1"
        with self.assertRaises(build.BuildFailed):
            self.install()


if __name__ == "__main__":
    unittest.main()
