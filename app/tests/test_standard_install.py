"""Installs happen once, are checked, and two runs installing the same thing
at once take turns instead of undoing each other."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest import mock

from nullius import ondisk
from nullius.standard.contract import definitions
from nullius.standard.requirements import install


class UpstreamTest(unittest.TestCase):
    FORMAT = "sha1"

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(os.path.join(self.repo, "data"))
        with open(os.path.join(self.repo, "data", "items.json"), "w") as f:
            f.write("[1, 2, 3]\n")
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
        subprocess.run(["git", "init", "-q", f"--object-format={self.FORMAT}", self.repo], check=True)
        subprocess.run(git + ["-C", self.repo, "add", "."], check=True)
        subprocess.run(git + ["-C", self.repo, "commit", "-qm", "data"], check=True)
        self.commit = subprocess.run(["git", "-C", self.repo, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        self.bench = {"key": "b", "_here": self.tmp, "upstream": {"repository": self.repo, "tested": self.commit}}
        # A checkout must follow the pin even when this machine defaults to the other format.
        other = "sha256" if self.FORMAT == "sha1" else "sha1"
        self.enterContext(mock.patch.dict(os.environ, GIT_DEFAULT_HASH=other))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_two_runs_installing_at_once_both_get_the_whole_clone(self):
        home, got, errors = os.path.join(self.tmp, "home"), [], []

        def go():
            try:
                got.append(install.upstream(self.bench, home))
            except Exception as e:
                errors.append(e)
        ts = [threading.Thread(target=go) for _ in range(4)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(set(got)), 1)
        self.assertTrue(os.path.isfile(os.path.join(got[0], "data", "items.json")))

    def test_a_dataset_is_checked_by_its_digest(self):
        up = install.upstream(self.bench, os.path.join(self.tmp, "home"))
        right = ondisk.sha256_of(os.path.join(up, "data", "items.json"))
        self.assertTrue(install.dataset(self.bench, {"id": "d", "path": "data/items.json", "sha256": right}, up))
        with self.assertRaisesRegex(install.InstallFailed, "sha256"):
            install.dataset(self.bench, {"id": "d", "path": "data/items.json", "sha256": "0" * 64}, up)

    def test_slots_stay_inside_their_word(self):
        self.assertEqual(install.words(["{here}/a b.py", "--x={install}"], {"here": "/p q", "install": "/i"}),
                         ["/p q/a b.py", "--x=/i"])


class Sha256UpstreamTest(UpstreamTest):
    """The same of a repository whose commits are 64 characters."""
    FORMAT = "sha256"


class PipPins(unittest.TestCase):
    def test_git_and_release_pins_resolve_together_and_repin_installs_beside(self):
        pin = "sdk @ git+https://example.org/team/sdk.git@" + "a" * 40
        d = {"key": "a", "_kind": "agent", "install": {"pip": ["agent==1.0", pin]}}
        with tempfile.TemporaryDirectory() as home, mock.patch.object(install, "_run") as run:
            where = install.packages(d, home)
            command = run.call_args.args[0]
            self.assertEqual(command[:3], ["uv", "pip", "install"])
            self.assertEqual(command[-2:], ["agent==1.0", pin])
            other = dict(d, install={"pip": ["agent==1.0", pin[:-40] + "b" * 40]})
            self.assertNotEqual(install.packages_dir(other, home), where)

    def test_an_install_whose_venv_python_is_gone_is_installed_again(self):
        d = {"key": "a", "_kind": "agent", "install": {"pip": ["agent==1.0"]}}
        with tempfile.TemporaryDirectory() as home, mock.patch.object(install, "_run") as run:
            python = os.path.join(home, "python3")          # the interpreter uv links the venv to

            def step(cmd, where, *a, **k):
                if cmd[:2] == ["uv", "venv"]:
                    open(python, "w").close()
                    os.makedirs(os.path.join(where, ".venv", "bin"))
                    os.symlink(python, os.path.join(where, ".venv", "bin", "python"))
            run.side_effect = step
            where = install.packages(d, home)
            self.assertTrue(install.ready(where))
            calls = run.call_count
            self.assertEqual(install.packages(d, home), where)
            self.assertEqual(run.call_count, calls)          # a healthy one is reused
            os.remove(python)                                # a recreated container: the venv's Python is gone
            self.assertFalse(install.ready(where))
            self.assertEqual(install.packages(d, home), where)
            self.assertGreater(run.call_count, calls)
            self.assertTrue(install.ready(where))


class InstallEnv(unittest.TestCase):
    def test_a_process_gets_its_own_variables_and_the_prefetched_models(self):
        d = {"_here": "/def", "install": {"prefetch": ["a/b"]}, "env": {"HF_HUB_OFFLINE": "1", "WHERE": "{install}/x:{home}"}}
        self.assertEqual(install.process_env(d, "/inst", "/home"), {"HF_HUB_CACHE": "/inst/hf", "HF_HUB_OFFLINE": "1", "WHERE": "/inst/x:/home"})

    def test_a_downloaded_dataset_is_kept_only_when_its_digest_matches(self):
        import hashlib, http.server
        body = b"[1, 2]"
        requests = []
        class One(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                requests.append(self.path)
                self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), One)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        home = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, home, True)
        url = f"http://127.0.0.1:{srv.server_address[1]}/d.json"
        got = install.download(url, hashlib.sha256(body).hexdigest(), home)
        self.assertEqual(open(got, "rb").read(), body)
        self.assertEqual(install.download(url, hashlib.sha256(body).hexdigest(), home), got)
        self.assertEqual(requests, ["/d.json"])
        with self.assertRaises(install.InstallFailed):
            install.download(url, "0" * 64, home)
        self.assertFalse(os.path.exists(os.path.join(home, "datasets", "0" * 64, "d.json")))

    def test_an_install_step_is_never_given_a_key(self):
        env = {"PATH": "/bin", "HOME": "/h", "OPENAI_API_KEY": "sk-x", "API_TOKEN": "sk-x", "LLM_API_KEY": "sk-x", "GH_TOKEN": "t", "npm_config_cache": "/c",
               "GIT_CONFIG_KEY_0": "safe.directory"}
        self.assertEqual(install.install_env(env), {"PATH": "/bin", "HOME": "/h", "npm_config_cache": "/c", "GIT_CONFIG_KEY_0": "safe.directory"})

    def test_on_this_machine_uv_may_download_its_python_unless_told_otherwise(self):
        log = os.path.join(self.enterContext(tempfile.TemporaryDirectory()), "x.log")
        for given, want in (({}, "automatic"), ({"UV_PYTHON_DOWNLOADS": "never"}, "never")):
            with self.subTest(given=given), mock.patch.dict(os.environ, given), \
                 mock.patch.object(install.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as ran:
                if not given:
                    os.environ.pop("UV_PYTHON_DOWNLOADS", None)
                install._run(["uv", "venv", "x"], "/", log)
            self.assertEqual(ran.call_args.kwargs["env"]["UV_PYTHON_DOWNLOADS"], want)       # over /etc/uv/uv.toml

class DataDirTest(unittest.TestCase):
    def test_a_download_lands_in_the_data_dir_not_the_home(self):
        import hashlib, http.server
        from unittest import mock
        body = b"[3]"
        class One(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), One)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)
        tmp = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, tmp, True)
        digest = hashlib.sha256(body).hexdigest()
        with mock.patch.dict(os.environ, {"STANDARD_DATA_DIR": os.path.join(tmp, "big")}):
            got = install.download(f"http://127.0.0.1:{srv.server_address[1]}/d.json", digest, os.path.join(tmp, "home"))
        self.assertEqual(got, os.path.join(tmp, "big", digest, "d.json"))
        self.assertFalse(os.path.exists(os.path.join(tmp, "home")))


class PruneTest(unittest.TestCase):
    """A definition's caches leave the unit's home when it ends, and nothing
    outside the home ever does."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.home = os.path.join(self.tmp, "trial", ".home")
        for p in (".codex/.tmp/plugins/x", ".codex/sessions", ".npm/_cacache"):
            os.makedirs(os.path.join(self.home, p))
        self.outside = os.path.join(self.tmp, "outside")
        os.makedirs(self.outside)
        open(os.path.join(self.outside, "keep"), "w").close()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_declared_caches_go_and_the_rest_of_the_home_stays(self):
        gone = install.prune({"caches": ["{home}/.codex/.tmp", "{home}/.npm", "{home}/not-made"]}, self.home)
        self.assertEqual(len(gone), 2)
        self.assertFalse(os.path.exists(os.path.join(self.home, ".codex", ".tmp")))
        self.assertFalse(os.path.exists(os.path.join(self.home, ".npm")))
        self.assertTrue(os.path.isdir(os.path.join(self.home, ".codex", "sessions")))

    def test_a_path_out_of_the_home_is_left_alone(self):
        os.symlink(self.outside, os.path.join(self.home, "link"))
        install.prune({"caches": ["{home}/../../outside", "{home}/link", "/tmp", "{install}/x"]}, self.home)
        self.assertTrue(os.path.isfile(os.path.join(self.outside, "keep")))


class InBaseImageTest(unittest.TestCase):
    """On the container backend every npm, uv and Python step runs in the base
    image (``run_in``), git on this machine; a host is asked for neither Node
    nor uv. Without that, a machine with no npm is refused with a sentence,
    not a traceback."""

    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.agent = {"key": "a", "_kind": "agent", "install": {"npm": ["pkg@1.0.0"]}}

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def test_no_npm_and_no_container_is_refused_said(self):
        with mock.patch.object(install.shutil, "which", return_value=None):
            with self.assertRaisesRegex(install.InstallFailed, "npm is not on this machine.*container backend"):
                install.packages(self.agent, self.home)

    def test_every_step_but_git_runs_where_run_in_says_and_leaves_no_scratch(self):
        self.agent["install"].update(pip=["p==1"], project=".", prefetch=["m/x"])
        self.agent["upstream"] = {"repository": "https://example.org/r.git", "tested": "a" * 40}
        boxed = []

        def run_in(cmd, where, env=None):
            boxed.append((cmd, where, env))
            for scratch in install.SCRATCH:                     # what the install container leaves
                os.makedirs(os.path.join(where, scratch), exist_ok=True)
            return ["in-image"] + cmd
        # this machine's npm and uv are there, and not used
        with mock.patch.object(install.shutil, "which", return_value="/usr/bin/found"), \
                mock.patch.object(install, "_run") as ran:
            where = install.packages(self.agent, self.home, run_in=run_in, image="nullius/base:x")
        self.assertEqual([c[:2] for c, _, _ in boxed], [["npm", "install"], ["uv", "venv"], ["uv", "pip"], ["uv", "pip"],
                                                       [os.path.join(where, ".venv", "bin", "python"), "-c"]])
        self.assertEqual({w for _, w, _ in boxed}, {where})
        self.assertEqual(boxed[-1][2], {"HF_HUB_CACHE": os.path.join(where, install.HF)})
        here = [c.args[0] for c in ran.call_args_list if c.args[0][0] != "in-image"]
        self.assertEqual([c[0] for c in here], ["git"] * 3)                 # its credentials are this machine's
        self.assertTrue(os.path.exists(os.path.join(where, install.MARK)))
        for scratch in install.SCRATCH:
            self.assertFalse(os.path.exists(os.path.join(where, scratch)))

    def test_an_install_made_in_the_base_image_has_a_folder_of_its_own(self):
        here = install.packages_dir(self.agent, self.home)
        boxed = install.packages_dir(self.agent, self.home, "nullius/base:x")
        self.assertNotEqual(here, boxed)
        self.assertNotEqual(boxed, install.packages_dir(self.agent, self.home, "nullius/base:y"))
        self.assertEqual(os.path.dirname(here), os.path.dirname(boxed))

    def test_a_step_in_the_base_image_fails_by_its_own_name(self):
        with self.assertRaisesRegex(install.InstallFailed, r"^uv venv --quiet\.\.\.: exit 1"):
            install._run(["false", "run", "--rm"], self.home, os.path.join(self.home, "x.log"),
                         shown=["uv", "venv", "--quiet", "x"])

    def test_a_program_missing_is_an_install_failure(self):
        with self.assertRaisesRegex(install.InstallFailed, "no-such-program-here is not on this machine"):
            install._run(["no-such-program-here"], self.home, os.path.join(self.home, "x.log"))


class FilesTest(unittest.TestCase):
    def setUp(self):
        self.home = self.enterContext(tempfile.TemporaryDirectory())
        self.here = self.enterContext(tempfile.TemporaryDirectory())
        os.makedirs(os.path.join(self.here, "runtime"))
        self.write("one")
        self.agent = {"_kind": "agent", "key": "x", "_here": self.here, "install": {
            "files": ["runtime/build.sh"],
            "commands": [["sh", "{install}/files/runtime/build.sh", "{install}", "{cache}"]]}}

    def write(self, text):
        with open(os.path.join(self.here, "runtime", "build.sh"), "w") as f:
            f.write(f'echo {text} > "$1/made"; echo {text} >> "$2/log"\n')

    def test_the_commands_run_the_files_and_share_one_folder(self):
        first = install.packages(self.agent, self.home)
        self.assertEqual(install.packages(self.agent, self.home), first)
        self.write("two")
        second = install.packages(self.agent, self.home)
        self.assertNotEqual(first, second)
        self.assertEqual(install.builds(first), install.builds(second))
        for where, text in ((first, "one"), (second, "two")):
            with open(os.path.join(where, "made")) as f:
                self.assertEqual(f.read(), text + "\n")
        with open(os.path.join(install.builds(first), "log")) as f:
            self.assertEqual(f.read(), "one\ntwo\n")

    def test_a_missing_file_fails_the_install(self):
        self.agent["install"]["files"].append("runtime/absent")
        with self.assertRaisesRegex(install.InstallFailed, "file runtime/absent"):
            install.packages(self.agent, self.home)
        self.assertFalse(install.ready(install.packages_dir(self.agent, self.home)))

    def test_what_a_definition_may_name(self):
        def bad(**inst):
            return definitions._install(dict(self.agent, install=dict(self.agent["install"], **inst)))
        self.assertEqual(bad(), [])
        self.assertIn("is not in the definition's folder", bad(files=["runtime/absent"])[0])
        self.assertIn("relative", bad(files=["../build.sh"])[0])
        self.assertIn("relative", bad(files=[])[0])
        os.symlink("build.sh", os.path.join(self.here, "runtime", "link.sh"))
        self.assertIn("is a link", bad(files=["runtime/link.sh"])[0])
        self.assertIn("goes with commands", definitions._install(
            dict(self.agent, install={"files": ["runtime/build.sh"]}))[0])
        self.assertIn("relative", definitions._install(dict(self.agent, _kind="driver"))[0])


class WheelsTest(unittest.TestCase):
    """A wheel served by URL only (a model package) is downloaded into the
    install, kept only when its sha256 matches, and resolved with pip's pins."""

    def setUp(self):
        import hashlib, http.server
        self.body = b"PK not really a wheel"
        body = self.body
        class One(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), One)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        self.home = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.home, True)
        self.url = f"http://127.0.0.1:{srv.server_address[1]}/m/model-1.0-py3-none-any.whl"
        self.sha = hashlib.sha256(body).hexdigest()

    def module(self, sha):
        return {"key": "c", "_kind": "module", "install": {"pip": ["lib==1.0"], "wheels": [{"url": self.url, "sha256": sha}]}}

    def test_a_wheel_is_installed_with_the_pins_once_its_digest_matches(self):
        runs = []
        with mock.patch.object(install, "_run", side_effect=lambda cmd, *a, **k: runs.append(cmd)):
            where = install.packages(self.module(self.sha), self.home)
        wheel = os.path.join(where, install.WHEELS, "model-1.0-py3-none-any.whl")
        self.assertEqual(open(wheel, "rb").read(), self.body)
        self.assertEqual(runs[-1][-2:], ["lib==1.0", wheel])          # one resolution: the wheel's dependencies are pip's

    def test_a_wheel_of_the_definitions_folder_is_installed_again_once_built_again(self):
        import hashlib
        here = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, here, True)
        os.makedirs(os.path.join(here, "dist"))
        d = {"key": "a", "_kind": "agent", "_here": here, "install": {"pip": ["lib==1.0"], "wheels": [{"path": "dist/a-0.1-py3-none-any.whl"}]}}
        built, folders = os.path.join(here, "dist", "a-0.1-py3-none-any.whl"), []
        for body in (b"PK one", b"PK two"):
            with open(built, "wb") as f:
                f.write(body)
            runs = []
            with mock.patch.object(install, "_run", side_effect=lambda cmd, *a, **k: runs.append(cmd)):
                folders.append(install.packages(d, self.home))
            copied = os.path.join(folders[-1], install.WHEELS, "a-0.1-py3-none-any.whl")
            self.assertEqual(open(copied, "rb").read(), body)
            self.assertEqual(runs[-1][-2:], ["lib==1.0", copied])           # resolved with the pins, as a wheel by URL
            self.assertEqual(install.local_wheels(folders[-1]), [{"path": "dist/a-0.1-py3-none-any.whl", "sha256": hashlib.sha256(body).hexdigest()}])
        self.assertNotEqual(*folders)                                       # never the earlier build's install
        self.assertEqual(install.packages_dir(d, self.home), folders[1])
        os.remove(built)
        with mock.patch.object(install, "_run"), self.assertRaisesRegex(install.InstallFailed, "wheel dist/a-0.1-py3-none-any.whl: "):
            install.packages(d, self.home)
        self.assertEqual((install.local_wheels(install.packages_dir(d, self.home)), install.local_wheels("")), ([], []))
        with open(built, "wb") as f:                                        # nor one that cannot be read: its install says so
            f.write(b"PK three")
        os.chmod(built, 0)
        with mock.patch.object(install, "_run"), self.assertRaisesRegex(install.InstallFailed, "wheel dist/a-0.1-py3-none-any.whl: .*denied"):
            install.packages(d, self.home)

    def test_install_commands_run_last_in_the_install_folder(self):
        runs = []
        d = {"key": "a", "_kind": "agent", "install": {"pip": ["lib==1.0"], "commands": [["{install}/.venv/bin/python", "{install}/setup.py"]]}}
        with mock.patch.object(install, "_run", side_effect=lambda cmd, *a, **k: runs.append(cmd)):
            where = install.packages(d, self.home)
        self.assertEqual(runs[-1], [os.path.join(where, ".venv/bin/python"), os.path.join(where, "setup.py")])
        self.assertIn(["uv", "pip", "install", "--quiet", "--python", os.path.join(where, ".venv", "bin", "python"), "lib==1.0"], runs[:-1])
        self.assertTrue(os.path.exists(os.path.join(where, install.MARK)))

    def test_a_failed_install_command_leaves_no_marker(self):
        d = {"key": "a", "_kind": "agent", "install": {"commands": [["{install}/missing"]]}}
        def run(cmd, *a, **k):
            raise install.InstallFailed("missing: exit 1")
        with mock.patch.object(install, "_run", side_effect=run):
            with self.assertRaises(install.InstallFailed):
                install.packages(d, self.home)
        self.assertFalse(os.path.exists(os.path.join(install.packages_dir(d, self.home), install.MARK)))

    def test_a_wheel_whose_digest_differs_is_refused_and_not_kept(self):
        with mock.patch.object(install, "_run"):
            with self.assertRaisesRegex(install.InstallFailed, "wheel .*sha256"):
                install.packages(self.module("0" * 64), self.home)
        where = install.packages_dir(self.module("0" * 64), self.home)
        self.assertFalse(os.path.exists(os.path.join(where, install.WHEELS, "model-1.0-py3-none-any.whl")))
        self.assertFalse(os.path.exists(os.path.join(where, install.MARK)))

if __name__ == "__main__":
    unittest.main()
