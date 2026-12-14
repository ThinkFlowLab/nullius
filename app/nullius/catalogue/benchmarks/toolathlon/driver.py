"""Toolathlon's driver for the Nullius standard (JSON lines on stdin and stdout).

Each unit is one task of tasks/finalpool, run by the upstream's own batch
runner at the tested commit ($NULLIUS_UPSTREAM): run_parallel.py, as
scripts/run_parallel.sh calls it, on that one task. Its
scripts/run_single_containerized.sh starts the task image, runs the task's
preprocess, the upstream's agent loop with the task's MCP servers, then the
task's evaluator, each in that container.

    driver.py IMAGE

units    - the dataset's tasks, in the order of their folders
describe - each task's English prompt (docs/task.md) and the services it needs
answer   - the original and model setups: run_parallel.py on the one task, with
           run_parallel.sh's settings (100 steps, 5400 seconds, 65536 tokens,
           the unified provider, its run config) in a copy of the upstream in the
           unit's folder, the model client pointed at the unit's relay
score    - the task's eval_res.json, which the upstream's evaluator wrote

A task of local-apps first has the upstream's apps its MCP servers name (apps.py), runs alone beside itself and
its task_conflict.json group on this machine, and leaves no Kind cluster behind.

The copy holds the README's install step (configs/*_example.py copied to
their names) and the runner's own writes, so the shared clone stays as
fetched. The task's container writes the dumps as root: they are given back to
this user after the run. The runner gets only the variables below: no key of
this machine. `uv run` uses the driver's install (the upstream's lock),
never a new environment."""
import contextlib
import fcntl
import glob
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import threading
import time

import apps

UP = os.environ["NULLIUS_UPSTREAM"]
IMAGE = sys.argv[1]
VENV = os.path.dirname(os.path.dirname(sys.executable))
POOL = "finalpool"
SRC, DUMPS, LOG, CONFIG, LIST = ".toolathlon", "dumps", "run_parallel.log", "run_config.json", "task_list.txt"
# scripts/run_parallel.sh
MAX_STEPS, TIMEOUT, MAX_TOKENS = "100", 5400, 65536
KEPT = ("PATH", "HOME", "USER", "LANG", "LC_ALL", "TMPDIR", "XDG_RUNTIME_DIR", "DOCKER_HOST",
        "http_proxy", "https_proxy", "no_proxy", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY")
STOP_SECONDS = 60
MARGIN_SECONDS = 120
TURN_SECONDS = 7680                     # standard.json's turn_seconds: the run's, and the apps' readiness wait


class EnvironmentSetupError(RuntimeError):
    pass


class VerifierError(RuntimeError):
    pass


class CancelledError(RuntimeError):
    pass


LINES, CLOSED = queue.Queue(), threading.Event()


def _read():
    for line in sys.stdin:
        LINES.put(line)
    CLOSED.set()
    LINES.put(None)


def _load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# The tasks whose MCP servers, local tools, preprocess and evaluator need no account of a third-party service
# (configs/token_key_session_example.py left as shipped) and no app of global_preparation/deploy_containers.sh.
# nvidia-stock-analysis names a web_search server that configs/mcp_servers lacks: the runner skips it, so no Serper key.
NO_ACCOUNTS = ("arrange-workspace", "cooking-guidance", "courses-ta-hws", "detect-revised-terms", "dietary-health",
               "excel-data-transformation", "excel-market-research", "find-alita-paper", "imagenet",
               "interview-report", "invoice-org", "latex-prompt-box", "nvidia-stock-analysis", "paper-checker",
               "ppt-analysis", "privacy-desensitization", "reimbursement-form-filler", "sales-accounting",
               "shopping-helper", "stock-build-position", "travel-exchange", "university-course-selection",
               "yahoo-analysis")
# The tasks whose only services are the apps of global_preparation/deploy_containers.sh: its mail server, Canvas,
# WooCommerce, or a Kind cluster the task makes itself
LOCAL_APPS = ("apply-phd-email", "canvas-art-manager", "canvas-art-quiz", "canvas-do-quiz",
              "canvas-homework-grader-python", "canvas-list-test", "canvas-new-students-notification",
              "canvas-submit-late-work", "course-assistant", "filter-low-selling-products", "git-bug-hunt",
              "inventory-sync", "k8s-deployment-cleanup", "k8s-mysql", "k8s-redis-helm-upgrade",
              "woocommerce-new-product", "woocommerce-update-cover")
DATASETS = {"no-accounts": NO_ACCOUNTS, "local-apps": LOCAL_APPS}


def _all():
    root = os.path.join(UP, "tasks", POOL)
    return sorted(t for t in os.listdir(root) if os.path.isfile(os.path.join(root, t, "task_config.json")))


def _tasks(dataset):
    if dataset not in DATASETS:
        raise RuntimeError(f"no dataset {dataset}")
    tasks = _all()
    missing = [t for t in DATASETS[dataset] if t not in tasks]
    if missing:
        raise RuntimeError(f"not in tasks/{POOL}: {', '.join(missing)}")
    return [t for t in tasks if t in DATASETS[dataset]]


def units(dataset=None, **_):
    return {"units": _tasks(os.environ.get("NULLIUS_DATASET_ID") or dataset)}


def describe(dataset=None, **_):
    out = {}
    for t in _tasks(os.environ.get("NULLIUS_DATASET_ID") or dataset):
        root = os.path.join(UP, "tasks", POOL, t)
        try:
            with open(os.path.join(root, "docs", "task.md"), encoding="utf-8") as f:
                text = f.read()
        except OSError:
            text = ""
        cfg = _load(os.path.join(root, "task_config.json"))
        out[t] = {"title": t, "text": text, "categories": {"servers": ", ".join(cfg.get("needed_mcp_servers") or [])}}
    return {"units": out}


def _copy(dest):
    """The upstream with the README's install step, hard-linked where the file system allows."""
    if os.path.isdir(dest):
        shutil.rmtree(dest)
    try:
        shutil.copytree(UP, dest, symlinks=True, ignore=shutil.ignore_patterns(".git"), copy_function=os.link)
    except OSError:
        shutil.rmtree(dest, ignore_errors=True)
        shutil.copytree(UP, dest, symlinks=True, ignore=shutil.ignore_patterns(".git"))
    for name in ("global_configs", "token_key_session"):     # global_preparation/install_env_minimal.sh
        shutil.copyfile(os.path.join(dest, "configs", name + "_example.py"), os.path.join(dest, "configs", name + ".py"))


def _config(model):
    """The run config scripts/run_parallel.sh writes for its run, as it writes it."""
    return {"global_task_config": {"max_turns": 50, "max_steps_under_single_turn_mode": int(MAX_STEPS),
                                   "dump_path": "/workspace/dumps", "direct_to_dumps": True},
            "mcp": {"server_config_path": "configs/mcp_servers"},
            "agent": {"model": {"short_name": model, "provider": "unified"},
                      "generation": {"max_tokens": MAX_TOKENS},
                      "tool": {"tool_choice": "auto", "parallel_tool_calls": True, "max_inner_turns": 2000}},
            "user": {"model": {"short_name": "gpt-5", "provider": "openrouter"},
                     "generation": {"temperature": 1.0, "top_p": 1.0, "max_tokens": 1024}}}


def _tail(log, n=4):
    try:
        with open(log, encoding="utf-8", errors="replace") as f:
            lines = [ln.strip() for ln in f.read().splitlines() if ln.strip()]
    except OSError:
        return "nothing logged"
    return " | ".join(lines[-n:])[:800] or "nothing logged"


def _run(argv, cwd, env, until, log):
    """The runner in a session of its own; stopped (its trap removes the task's container) when the run is
    stopped or the unit's time runs out. Its exit code."""
    with open(log, "w") as f:
        p = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT,
                             start_new_session=True)
    why = None
    while p.poll() is None:
        if CLOSED.wait(1) or time.monotonic() > until:
            why = "the run was stopped" if CLOSED.is_set() else "the unit's time ran out"
            os.killpg(p.pid, signal.SIGTERM)
            try:
                p.wait(STOP_SECONDS)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
                p.wait()
            break
    with contextlib.suppress(ProcessLookupError):
        os.killpg(p.pid, signal.SIGKILL)
    if why:
        raise (CancelledError if CLOSED.is_set() else EnvironmentSetupError)(why)
    return p.returncode


def _own(path):
    """The task's container writes the dumps as root: given back to this user, so the trial can be removed."""
    if os.path.isdir(path):
        subprocess.run(["docker", "run", "--rm", "--network", "none", "--label", "nullius.benchmark=toolathlon",
                        "-v", f"{path}:/dumps", "--entrypoint", "chown", IMAGE, "-R", f"{os.getuid()}:{os.getgid()}",
                        "/dumps"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=300, check=False)


def _groups():
    with contextlib.suppress(OSError, ValueError):
        return _load(os.path.join(UP, "tasks", POOL, "task_conflict.json")).get("conflict_groups") or []
    return []


@contextlib.contextmanager
def _alone(unit, until):
    """The task alone on this machine's apps: never beside itself, nor beside a task of its task_conflict.json
    group, which the upstream's runner keeps apart."""
    fds = []
    try:
        for name in sorted({unit} | {"+".join(sorted(g)) for g in _groups() if unit in g}):
            fds.append(apps.lock(name))
            while True:
                try:
                    fcntl.flock(fds[-1], fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() > until:
                        raise EnvironmentSetupError(f"{name.replace('+', ' or ')} ran on this machine until the unit's time ran out")
                    if CLOSED.wait(1):
                        raise CancelledError("the run was stopped")
        yield
    finally:
        for fd in fds:
            os.close(fd)


def _clusters(unit):
    """The Kind clusters a task's scripts make: each cluster_name, with configs/ports_config.yaml's suffix."""
    with open(os.path.join(UP, "configs", "ports_config.yaml"), encoding="utf-8") as f:
        suffix = re.search(r'^instance_suffix:\s*"([^"]*)"', f.read(), re.M)
    names = set()
    for path in glob.glob(os.path.join(UP, "tasks", POOL, unit, "scripts", "*.sh")):
        with open(path, encoding="utf-8", errors="replace") as f:
            names.update(re.findall(r'^cluster_name="([\w.-]+)"', f.read(), re.M))
    return sorted(n + (suffix.group(1) if suffix else "") for n in names)


def _remove_clusters(names):
    """The task's Kind clusters removed: its scripts delete one only before making it again."""
    for name in names:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            ids = subprocess.run(["docker", "ps", "-aq", "--filter", f"label=io.x-k8s.kind.cluster={name}"],
                                 capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL).stdout.split()
            if ids:
                subprocess.run(["docker", "rm", "-f", "-v", *ids], capture_output=True, timeout=600, stdin=subprocess.DEVNULL)


def answer(unit, dir, setup, model, base_url, key, **_):
    began = time.monotonic()
    if setup not in ("original", "model"):
        raise RuntimeError(f"unknown setup {setup}")
    if unit not in _all():
        raise RuntimeError(f"no task {unit}")
    if shutil.which("docker") is None:
        raise EnvironmentSetupError("the task's container needs docker on PATH")
    base = {**{k: v for k, v in os.environ.items() if k in KEPT}, "PYTHONUNBUFFERED": "1",
            "PATH": os.path.join(VENV, "bin") + os.pathsep + os.environ.get("PATH", ""),
            "UV_PROJECT_ENVIRONMENT": VENV, "UV_NO_SYNC": "1", "UV_PYTHON_DOWNLOADS": "never"}
    if unit in LOCAL_APPS:
        servers = _load(os.path.join(UP, "tasks", POOL, unit, "task_config.json")).get("needed_mcp_servers") or []
        try:
            apps.start(apps.needed(servers), UP, base, IMAGE, dir)
        except (RuntimeError, OSError, subprocess.SubprocessError) as e:
            raise EnvironmentSetupError(f"the upstream's apps did not start: {e}")
    src = os.path.join(dir, SRC)
    _copy(src)
    # where run_parallel.sh writes it: the runner copies scripts/ into the task's container
    config = os.path.join("scripts", "temp_configs", CONFIG)
    os.makedirs(os.path.join(src, "scripts", "temp_configs"), exist_ok=True)
    for path in (os.path.join(src, config), os.path.join(dir, CONFIG)):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(_config(model), f, indent=2)
    with open(os.path.join(dir, LIST), "w", encoding="utf-8") as f:
        f.write(unit + "\n")
    env = {**base, "TOOLATHLON_OPENAI_BASE_URL": base_url, "TOOLATHLON_OPENAI_API_KEY": key}
    argv = ["uv", "run", "run_parallel.py", "--tasks_folder", POOL, "--tag", "quickstart",
            "--model_short_name", model, "--provider", "unified", "--maxstep", MAX_STEPS, "--workers", "1",
            "--timeout", str(TIMEOUT), "--dump_path", os.path.join(dir, DUMPS),
            "--eval_config", config, "--image_name", IMAGE, "--runner", "containerized",
            "--task_list", os.path.join(dir, LIST)]
    until = min(time.monotonic() + TIMEOUT + 600, began + TURN_SECONDS) - MARGIN_SECONDS
    with _alone(unit, until) if unit in LOCAL_APPS else contextlib.nullcontext():
        try:
            code = _run(argv, src, env, until, os.path.join(dir, LOG))
        finally:
            shutil.rmtree(src, ignore_errors=True)
            _own(os.path.join(dir, DUMPS))
            if unit in LOCAL_APPS:
                _remove_clusters(_clusters(unit))
    if code:
        raise EnvironmentSetupError(f"run_parallel.py exited {code}: " + _tail(os.path.join(dir, LOG)))
    return {"answer": "", "model": model}


def _timed_out(dir):
    """run_parallel.py's own mark of a task it stopped at --timeout, in a log under the unit's folder."""
    for root, _, files in os.walk(dir):
        for name in files:
            if name.endswith(".log"):
                with contextlib.suppress(OSError), open(os.path.join(root, name), encoding="utf-8", errors="replace") as f:
                    if "TIMEOUT after" in f.read():
                        return True
    return False


def score(unit, dir, setup=None, **_):
    task = os.path.join(dir, DUMPS, POOL, unit)
    path = os.path.join(task, "eval_res.json")
    if not os.path.isfile(path):
        if _timed_out(dir):                         # counted in the upstream's total, never passed
            return {"reward": 0.0, "passed": False, "detail": {"failure": f"timed out after {TIMEOUT} seconds"}}
        run = os.path.join(task, "run.log")
        raise VerifierError(f"no eval_res.json for {unit}: " + _tail(run if os.path.isfile(run) else os.path.join(dir, LOG)))
    r = _load(path)
    passed = r.get("pass") is True
    detail = {"failure": str(r.get("failure") or "")[-1500:] or None, "details": r.get("details")}
    with contextlib.suppress(OSError, ValueError):
        status = _load(os.path.join(task, "status.json"))
        detail["status"] = status
    with contextlib.suppress(OSError, ValueError):
        detail["key_stats"] = _load(os.path.join(task, "traj_log.json")).get("key_stats")
    return {"reward": 1.0 if passed else 0.0, "passed": passed, "detail": detail}


if __name__ == "__main__":
    HANDLERS = {"units": units, "describe": describe, "answer": answer, "score": score}
    threading.Thread(target=_read, daemon=True).start()
    while (line := LINES.get()) is not None:
        try:
            req = json.loads(line)
            with contextlib.redirect_stdout(sys.stderr):
                out = HANDLERS[req.pop("op")](**req)
        except Exception as e:
            out = {"error": f"{type(e).__name__}: {e}"}
        print(json.dumps(out), flush=True)
