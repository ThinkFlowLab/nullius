"""Run a test suite one module per process, several at a time.

    python3 app/tests/parallel.py                      # the backend suite
    python3 app/tests/parallel.py --docker             # with the docker tier: the tests that run containers
    python3 app/tests/parallel.py app/ui_tests         # the route suite (needs Flask)

The same tests `unittest discover -s <dir> -t app` runs, in about half the
time on four cores: each module is its own `python -m unittest` from `app/`,
so a module that patches a global patches only its own process. Prints the
output of every module that failed and the ten slowest modules, and exits 1
if any failed. Module elapsed times overlap because modules run in parallel.
Standard library only.

The Docker tier builds and runs containers with `--docker`; CI runs it nightly.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def module_name(test) -> str:
    """The module to run for a discovered test.

    A module that failed to import is discovered as ``unittest.loader._FailedTest``
    with the module name kept as its method name; running that name reports the
    real import error instead of a misleading "No module named 'loader'".
    """
    if type(test).__module__ == "unittest.loader":
        return test._testMethodName
    return type(test).__module__


def modules(start: str) -> list:
    """Every test module discover would load under ``start``, by dotted name."""
    def walk(suite):
        for t in suite:
            if isinstance(t, unittest.TestSuite):
                yield from walk(t)
            else:
                yield t
    sys.path.insert(0, APP)
    found = unittest.defaultTestLoader.discover(start, top_level_dir=APP)
    return sorted({module_name(t) for t in walk(found)})


def run(name: str):
    t = time.perf_counter()
    # a profile of its own: its lock (``identity.held``) is across processes, and modules run at once
    with tempfile.TemporaryDirectory(prefix="nullius-profile-", dir=os.environ.get("NULLIUS_HOME")) as profile:
        p = subprocess.run([sys.executable, "-m", "unittest", name], cwd=APP, capture_output=True, text=True,
                           env={**os.environ, "NULLIUS_HOME": profile})
    return name, p.returncode, p.stderr, time.perf_counter() - t


def _suite(argv, selected=None) -> int:
    start = os.path.abspath(argv[0] if argv else os.path.join(APP, "tests"))
    names = modules(start) if selected is None else selected
    t = time.perf_counter()
    with ThreadPoolExecutor(max_workers=max(2, os.cpu_count() or 2) * 2) as pool:
        results = list(pool.map(run, names))
    failed = [r for r in results if r[1] != 0]
    for name, _, err, _ in failed:
        print(f"== {name}\n{err}")
    if results:
        print("Slowest modules (elapsed time; parallel runs overlap):")
        for name, code, _, elapsed in sorted(results, key=lambda r: (-r[3], r[0]))[:10]:
            print(f"  {elapsed:7.2f} s  {name}" + (" [failed]" if code else ""))
    tests = sum(int(line.split()[1]) for _, _, err, _ in results for line in err.splitlines() if line.startswith("Ran "))
    print(f"{tests} tests in {len(names)} modules, {time.perf_counter() - t:.0f} s: "
          + (f"{len(failed)} module(s) failed" if failed else "OK"))
    return 1 if failed else 0


def main(argv, *, selected=None) -> int:
    argv = list(argv)
    docker = "--docker" in argv
    if docker:
        argv.remove("--docker")
    # Route modules load settings during discovery, before setUp can isolate
    # them. Never let the test runner open a developer's saved profile.
    with tempfile.TemporaryDirectory(prefix="nullius-tests-") as profile:
        with patch.dict(os.environ, {"NULLIUS_HOME": profile, **({"NULLIUS_TEST_DOCKER": "1"} if docker else {})}):
            if not docker:
                os.environ.pop("NULLIUS_TEST_DOCKER", None)
            for name in ("NULLIUS_CATALOGUE", "WORKSPACES_DIR", "RUNS_DIR", "SECRETS_DIR",
                         "STANDARD_DIR", "STANDARD_DATA_DIR", "HARBOR_PINS", "NULLIUS_PRICES"):
                os.environ.pop(name, None)
            return _suite(argv, selected)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
