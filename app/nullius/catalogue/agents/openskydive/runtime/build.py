import argparse
import contextlib
import fcntl
import gzip
import hashlib
import json
import os
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
LOCKS = HERE / "locks"
SCHEMA = "openskydive.runtime/v1"
BUILD = 1
DESKTOP_BUILD = 2
UNPACK = "env/bin/conda-unpack"
PYTHON = "3.12"
PLATFORM = "linux-x86_64"
EXTRAS = ("live",)
DESKTOP_LIMIT = 256 * 1024 * 1024
MICROMAMBA = (
    "https://github.com/mamba-org/micromamba-releases/releases/download/2.10.0-1/micromamba-linux-64",
    "73ffc9f5294c552c6abf3c647a014e3076a19e6dccd01286302e923a1cba9d1d",
)
DRIVER_LOCKS = ("toolchain.conda", "toolchain.pip")
OWN = ("openjiuwen-computeruse", "openskydive-bridge")
PARTICIPANT_LOCKS = ("bridge", "backend")
DESKTOP_LOCKS = ("desktop.conda", "desktop.pip", "pack.conda")
DESKTOP_FILES = ("python", "computer-use-mcp", "setup")
UNUSED = (
    "conda-meta/*", "include/*", "share/man/*", "share/doc/*", "share/info/*", "share/gtk-doc/*", "share/locale/*",
    "share/gir-1.0/*", "share/fonts/*", "fonts/*", "lib/*.a", "lib/pkgconfig/*", "lib/cmake/*", "lib/tcl*", "lib/tk*",
    "lib/libtcl*", "lib/libtk*", "lib/python3.12/test/*", "lib/python3.12/idlelib/*", "lib/python3.12/tkinter/*",
    "lib/python3.12/ensurepip/*", "lib/python3.12/lib2to3/*", "lib/python3.12/config-3.12*",
    "lib/python3.12/site-packages/pip/*", "lib/python3.12/site-packages/setuptools/*",
    "x86_64-conda-linux-gnu/*", "compiler_compat/*",
)
KEPT = (
    "PATH", "LANG", "LC_ALL", "TMPDIR", "SSL_CERT_FILE", "SSL_CERT_DIR", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
    "ALL_PROXY", "http_proxy", "https_proxy", "no_proxy", "all_proxy", "UV_INDEX", "UV_INDEX_URL", "UV_DEFAULT_INDEX",
    "UV_EXTRA_INDEX_URL", "UV_PYTHON_INSTALL_MIRROR", "UV_PYTHON_INSTALL_DIR", "UV_CACHE_DIR", "PIP_INDEX_URL",
    "PIP_EXTRA_INDEX_URL",
)
DESKTOP_CHECK = """
import sys
from pathlib import Path
import computer_use, computer_use_mcp
from computer_use.interaction.read.accessibility._native import require_read_engine
from computer_use.paths import LINUX_RUNTIME
require_read_engine()
sys.path.insert(0, str(Path(computer_use.__file__).parent / "_resources" / LINUX_RUNTIME))
from computer_use_linux.runtime.resources import check_installation
check_installation(6, installed=True)
"""
BRIDGE_CHECK = """
import importlib, sys
from openskydive_bridge import driver_patches
from openskydive_bridge.doctor import runtime_problem
problem = runtime_problem(importlib.import_module)
if problem and not problem.endswith(": backend_missing"):
    raise SystemExit(problem)
driver_patches.require()
if not driver_patches.offers_element_baseline():
    raise SystemExit("the driver lacks the element check")
if "live" in sys.argv[1:]:
    for name in ("websockets", "httpx", "certifi", "opencc", "openskydive_bridge.live_gemini"):
        importlib.import_module(name)
"""


class BuildFailed(Exception):
    pass


def say(text):
    print(f"[openskydive-runtime] {text}", file=sys.stderr, flush=True)


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def key_of(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:20]


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path, value):
    Path(path).write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def variables(home, **more):
    kept = {name: os.environ[name] for name in KEPT if name in os.environ}
    kept.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    kept.update(HOME=str(home), PIP_DISABLE_PIP_VERSION_CHECK="1", PIP_NO_CACHE_DIR="1", GIT_TERMINAL_PROMPT="0")
    kept.update({name: str(value) for name, value in more.items()})
    return kept


def run(command, given, capture=False):
    command = [str(word) for word in command]
    say("$ " + " ".join(command)[:300])
    done = subprocess.run(command, env=given, text=True, check=False,
                          stdout=subprocess.PIPE if capture else sys.stderr)
    if done.returncode:
        raise BuildFailed(f"{' '.join(command[:4])} ended with exit code {done.returncode}")
    return done.stdout.strip() if capture else ""


def remove(folder):
    def allow(function, path, _error):
        os.chmod(os.path.dirname(path), stat.S_IRWXU)
        function(path)

    shutil.rmtree(folder, onerror=allow)


@contextlib.contextmanager
def published(root, kind, key):
    target = Path(root) / kind / key
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target.parent / f"{key}.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for left in target.parent.glob(f".{key}-*"):
            remove(left)
        if (target / "record.json").is_file():
            yield target, None
            return
        work = Path(tempfile.mkdtemp(prefix=f".{key}-", dir=target.parent))
        try:
            (work / "out").mkdir()
            (work / "home").mkdir()
            yield target, work
            if not (work / "out" / "record.json").is_file():
                raise BuildFailed(f"the {kind} build left no record")
            os.rename(work / "out", target)
        finally:
            remove(work)


def fetch(url, digest, target):
    request = urllib.request.Request(url, headers={"User-Agent": "openskydive-runtime"})
    try:
        with urllib.request.urlopen(request, timeout=120) as source, open(target, "wb") as out:
            shutil.copyfileobj(source, out)
    except OSError as error:
        raise BuildFailed(f"{url}: {error}") from error
    if sha256(target) != digest:
        raise BuildFailed(f"{url}: its sha256 is not the pinned one")


class Conda:
    def __init__(self, work):
        self.program = work / "micromamba"
        fetch(*MICROMAMBA, self.program)
        self.program.chmod(0o755)
        self.given = variables(work / "home", MAMBA_ROOT_PREFIX=work / "mamba", CONDA_PKGS_DIRS=work / "packages")

    def create(self, prefix, lock):
        run([self.program, "create", "--no-rc", "-y", "-q", "-p", prefix, "--file", LOCKS / lock], self.given)
        pinned = dict(line.split("#sha256:") for line in (LOCKS / lock).read_text(encoding="utf-8").splitlines()
                      if line.startswith("https://"))
        records = [read_json(path) for path in (prefix / "conda-meta").glob("*.json")]
        if {record["url"]: record["sha256"] for record in records} != pinned:
            raise BuildFailed(f"the packages of {lock} are not the pinned ones")


def checkout(repository, commit, target, given):
    run(["git", "init", "-q", target], given)
    run(["git", "-C", target, "fetch", "-q", "--depth", "1", repository, commit], given)
    run(["git", "-C", target, "checkout", "-q", "FETCH_HEAD"], given)


def source_facts(source):
    scripts, given = source / "scripts", variables(source)
    tool = scripts / "computer_use_patches.py"
    pins = dict(line.split("=", 1) for line in (scripts / "computer-use.ref").read_text(encoding="utf-8").splitlines()
                if "=" in line and not line.startswith("#"))
    git = ["git", "-c", f"safe.directory={source}", "-C", source]
    ref = run([sys.executable, "-I", tool, "ref"], given, capture=True)
    patches = [{"name": path.name, "sha256": sha256(path)}
               for path in sorted((scripts / "computer-use-patches").glob("*.patch"))]
    if len(ref) != 40 or not patches:
        raise BuildFailed("the openSkydive checkout names no driver commit or no patches")
    if run([*git, "status", "--porcelain", "--untracked-files=no"], given, capture=True):
        raise BuildFailed("the openSkydive checkout has changes that are not committed")
    return {"commit": run([*git, "rev-parse", "HEAD"], given, capture=True), "repo": pins["repo"], "ref": ref,
            "patches": patches, "tool": tool}


def made_of(target, record, wanted):
    if {name: record.get(name) for name in wanted} != wanted:
        raise BuildFailed(f"{target} holds another build than its name says: remove it")


def locks_of(names):
    return {name: sha256(LOCKS / name) for name in names}


def driver(cache, facts):
    key = key_of({"build": BUILD, "ref": facts["ref"], "patches": facts["patches"], "locks": locks_of(DRIVER_LOCKS),
                  "tool": sha256(facts["tool"]), "platform": PLATFORM})
    with published(cache, "driver", key) as (target, work):
        say(f"driver {facts['ref'][:8]} with {len(facts['patches'])} patches: {'building' if work else 'ready'}")
        if work is not None:
            build_driver(work, facts, key)
    record = read_json(target / "record.json")
    made_of(target, record, {"key": key, "ref": facts["ref"], "patches": facts["patches"]})
    if sha256(target / record["wheel"]) != record["id"]:
        raise BuildFailed(f"the kept driver {target} is damaged: remove it")
    return target, record


def build_driver(work, facts, key):
    code, tools, given = work / "computer-use", work / "tools", variables(work / "home")
    checkout(facts["repo"], facts["ref"], code, given)
    run([sys.executable, "-I", facts["tool"], "apply", code], given)
    tree = run(["git", "-C", code, "rev-parse", "refs/openskydive/patched^{tree}"], given, capture=True)
    Conda(work).create(tools, "toolchain.conda")
    python, compiler = tools / "bin/python", tools / "bin/x86_64-conda-linux-gnu-cc"
    given = variables(work / "home", PATH=f"{tools}/bin:/usr/local/bin:/usr/bin:/bin", CARGO_HOME=work / "cargo",
                      COMPUTER_USE_PYTHON=python, CC=compiler, CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_LINKER=compiler)
    run([python, "-m", "pip", "install", "-q", "--require-hashes", "--only-binary=:all:", "-r",
         LOCKS / "toolchain.pip"], given)
    run([python, "-m", "build", "--wheel", "--no-isolation", "--outdir", work / "wheel", code], given)
    wheels = list((work / "wheel").glob("openjiuwen_computeruse-*.whl"))
    if len(wheels) != 1:
        raise BuildFailed("the driver build made no single wheel")
    check_wheel(wheels[0])
    shutil.copyfile(wheels[0], work / "out" / wheels[0].name)
    write_json(work / "out" / "record.json", {"key": key, "ref": facts["ref"], "patches": facts["patches"],
                                              "tree": tree, "wheel": wheels[0].name, "id": sha256(wheels[0])})


def check_wheel(path):
    with zipfile.ZipFile(path) as wheel:
        names = set(wheel.namelist())
    needed = ("computer_use/_resources/backend.json", "computer_use/interaction/read/accessibility/_ax_read.abi3.so",
              "computer_use/_resources/os_adapter/linux/.build/runtime/__main__.py", "computer_use_mcp/leftover.py",
              "computer_use/session/element_baseline.py")
    skipped = ("computer_use/_resources/backend-status.json",
               "computer_use/interaction/read/accessibility/_ax_read_status.json")
    wrong = [name for name in needed if name not in names] + [name for name in skipped if name in names]
    if wrong:
        raise BuildFailed(f"the driver wheel is incomplete: {', '.join(wrong)}")


def desktop(cache, driver_dir, driver_record):
    key = key_of({"build": DESKTOP_BUILD, "driver": driver_record["id"], "locks": locks_of(DESKTOP_LOCKS),
                  "unused": UNUSED, "files": {name: sha256(HERE / "desktop" / name) for name in DESKTOP_FILES}})
    with published(cache, "desktop", key) as (target, work):
        say(f"desktop environment: {'building' if work else 'ready'}")
        if work is not None:
            build_desktop(work, driver_dir, driver_record, key)
            check_archive(work / "out/desktop.tar.gz")
    record = read_json(target / "record.json")
    made_of(target, record, {"key": key, "driver": driver_record["id"]})
    if sha256(target / record["file"]) != record["sha256"]:
        raise BuildFailed(f"the kept desktop environment {target} is damaged: remove it")
    check_archive(target / record["file"])
    return target, record


def build_desktop(work, driver_dir, driver_record, key):
    prefix, tools, stage, given = work / "env", work / "pack", work / "stage", variables(work / "home")
    conda, python = Conda(work), prefix / "bin/python"
    conda.create(prefix, "desktop.conda")
    conda.create(tools, "pack.conda")
    run([python, "-m", "pip", "install", "-q", "--require-hashes", "--only-binary=:all:", "-r",
         LOCKS / "desktop.pip"], given)
    run([python, "-m", "pip", "install", "-q", "--no-deps", "--no-index", driver_dir / driver_record["wheel"]], given)
    run([python, "-m", "pip", "check"], given)
    run([python, "-I", "-c", DESKTOP_CHECK], dict(given, COMPUTER_USE_PYTHON=str(python)))
    versions = json.loads(run([python, "-m", "pip", "list", "--format", "json"], given, capture=True))
    run([python, "-I", "-m", "compileall", "-q", "-f", "-j", "4", "--invalidation-mode", "unchecked-hash",
         prefix / "lib/python3.12"], given)
    stage.mkdir()
    pack_environment(tools, prefix, stage / "env", work / "tmp", given)
    for name in DESKTOP_FILES:
        shutil.copyfile(HERE / "desktop" / name, stage / name)
        (stage / name).chmod(0o755)
    write_json(stage / "runtime.json", {"schema": SCHEMA, "platform": PLATFORM, "driver": driver_record,
                                        "versions": {item["name"]: item["version"] for item in versions}})
    archive = work / "out" / "desktop.tar.gz"
    pack(stage, archive)
    if archive.stat().st_size > DESKTOP_LIMIT:
        raise BuildFailed("the desktop archive is over 256 MiB")
    write_json(work / "out" / "record.json", {
        "key": key, "driver": driver_record["id"], "file": archive.name, "sha256": sha256(archive),
        "bytes": archive.stat().st_size,
        "unpacked_bytes": sum(path.lstat().st_size for path in stage.rglob("*") if not path.is_dir()),
    })


def check_archive(path):
    with tarfile.open(path) as tar:
        if not any(member.name == UNPACK and member.size for member in tar):
            raise BuildFailed(f"the desktop environment {path} is incomplete: it has no {UNPACK}")


def pack_environment(tools, prefix, target, temporary, given):
    temporary.mkdir()
    exclude = [word for pattern in UNUSED for word in ("--exclude", pattern)]
    run([tools / "bin/conda-pack", "-q", "-p", prefix, "-o", target, "--format", "no-archive",
         "--ignore-missing-files", *exclude], dict(given, TMPDIR=str(temporary)))


def pack(stage, archive):
    def plain(info):
        info.uid = info.gid = info.mtime = 0
        info.uname = info.gname = ""
        return info

    with open(archive, "wb") as raw, gzip.GzipFile("", "wb", 6, raw, mtime=0) as packed, \
            tarfile.open(fileobj=packed, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for path in sorted(stage.rglob("*")):
            tar.add(path, arcname=path.relative_to(stage).as_posix(), recursive=False, filter=plain)


def pinned_in(names):
    return dict(line.split()[0].split("==") for name in names
                for line in (LOCKS / f"{name}.pip").read_text(encoding="utf-8").splitlines() if "==" in line)


def participant(install, source, driver_dir, driver_record, extras):
    folder, given, locks = install / ".venv", variables(install), (*PARTICIPANT_LOCKS, *extras)
    python, pip = folder / "bin/python", ["uv", "pip", "install", "--quiet", "--no-deps", "--no-index"]
    if folder.exists():
        remove(folder)
    run(["uv", "venv", "--quiet", "--python-preference", "only-managed", "--python", PYTHON, folder], dict(os.environ))
    run(["uv", "pip", "sync", "--quiet", "--compile-bytecode", "--require-hashes", "--only-binary", ":all:",
         "--python", python, *(LOCKS / f"{name}.pip" for name in locks)], given)
    run([*pip, "--compile-bytecode", "--python", python, driver_dir / driver_record["wheel"]], given)
    run([*pip, "--no-build-isolation", "--python", python, "-e", source / "bridge"], given)
    run([python, "-I", "-m", "compileall", "-q", source / "bridge/openskydive_bridge"], given)
    run(["uv", "pip", "check", "--python", python], given)
    run([python, "-I", "-c", BRIDGE_CHECK, *extras], given)
    listed = json.loads(run(["uv", "pip", "list", "--python", python, "--format", "json"], given, capture=True))
    versions = {item["name"]: item["version"] for item in listed}
    if {name: version for name, version in versions.items() if name not in OWN} != pinned_in(locks):
        raise BuildFailed("the packages of the bridge's environment are not the pinned ones")
    return versions


def build(options):
    started = time.monotonic()
    install = Path(options.install).resolve()
    source = Path(options.source).resolve() if options.source else install / "src"
    cache, out = Path(options.cache or install / ".runtime-cache").resolve(), install / "runtime"
    if (sys.platform, platform.machine()) != ("linux", "x86_64"):
        raise BuildFailed("the runtime is built on Linux x86_64 only")
    if not options.source:
        if source.exists():
            remove(source)
        checkout(options.repository, options.commit, source, dict(os.environ, GIT_TERMINAL_PROMPT="0"))
    facts, extras = source_facts(source), sorted(set(options.extra))
    if options.commit and options.commit != facts["commit"]:
        raise BuildFailed(f"the checkout is at {facts['commit']}, not at {options.commit}")
    out.mkdir(parents=True, exist_ok=True)
    (out / "manifest.json").unlink(missing_ok=True)
    driver_dir, driver_record = driver(cache, facts)
    desktop_dir, desktop_record = desktop(cache, driver_dir, driver_record)
    versions = participant(install, source, driver_dir, driver_record, extras)
    archive = out / desktop_record["file"]
    archive.unlink(missing_ok=True)
    shutil.copyfile(desktop_dir / desktop_record["file"], archive)
    write_json(out / ".manifest.json", {
        "schema": SCHEMA, "platform": PLATFORM, "openskydive": {"commit": facts["commit"]}, "driver": driver_record,
        "desktop": desktop_record, "extras": extras, "versions": versions,
    })
    os.replace(out / ".manifest.json", out / "manifest.json")
    if not options.cache:
        remove(cache)
    say(f"ready in {time.monotonic() - started:.0f} s: {out / 'manifest.json'}")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="build.py")
    parser.add_argument("--install", required=True)
    parser.add_argument("--source")
    parser.add_argument("--repository")
    parser.add_argument("--commit")
    parser.add_argument("--cache")
    parser.add_argument("--extra", action="append", default=[], choices=EXTRAS)
    options = parser.parse_args(argv)
    if not options.source and not (options.repository and options.commit):
        parser.error("--source, or --repository with --commit")
    try:
        build(options)
    except (BuildFailed, OSError) as error:
        say(f"failed: {error}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
