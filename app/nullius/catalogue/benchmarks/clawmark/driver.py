"""ClawMark's driver for the Nullius standard (JSON lines on stdin and stdout).

Each unit is one task run by ClawMark's own CLI at the tested commit
($NULLIUS_UPSTREAM), in a process of its own (runner.py): its loader, stages,
services, OpenClaw container and checkers.

units    - the dataset's tasks as domain__taskN, by the upstream's loader
setup    - the task's PROMPT, for the null control
answer   - the Original setup: `clawmark --task`, its model calls through the unit's relay
score    - the upstream's result.json; for the null control, its run by runner.py with no agent.
           A task the framework could not run to its end is the score's error, never a 0

A task with a Notion or Google account runs alone on this machine, as the
upstream's own loop runs them: the accounts' pages and sheets go by name."""
import contextlib
import fcntl
import glob
import hashlib
import json
import os
import pwd
import queue
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

UP = os.environ["NULLIUS_UPSTREAM"]
RUNNER = sys.argv[1]
sys.path.insert(0, os.path.join(UP, "src"))
TASKS = os.path.join(UP, "tasks")
DOCKER = os.path.join(UP, "docker")
RESULTS = "results"
LOG = "clawmark.log"
# the compose file's images, by digest: it names radicale with no version, so its newest at import
RADICALE = "tomsquest/docker-radicale@sha256:665b9016dcee945d3ba3fa1825c9baa9337b2ede6a10eb62c347ebeac6b62ff0"
GREENMAIL = "greenmail/standalone@sha256:d556b8c7df01ba04a0e0f67dacab2c5f75a61207a51774e0654c179b83a671e1"
LOCKS = os.path.join(tempfile.gettempdir(), f"nullius-clawmark-{os.getuid()}")
ACCOUNTS = {"notion": ("NOTION_ADMIN_KEY", "NOTION_AGENT_KEY"), "google_sheets": ("GOOGLE_CREDENTIALS_PATH",)}
PAGES = {"NOTION_SOURCE_PAGE": "ClawMark Source Hub", "NOTION_EVAL_PAGE": "ClawMark Eval Hub"}
KEPT = ("PATH", "HOME", "USER", "LANG", "LC_ALL", "TMPDIR", "DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG", "XDG_RUNTIME_DIR",
        "http_proxy", "https_proxy", "no_proxy", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY")
# a driver's HOME is not the user's, whose ~/.docker holds the compose plugin
os.environ.setdefault("DOCKER_CONFIG", os.path.join(pwd.getpwuid(os.getuid()).pw_dir, ".docker"))
STOP_SECONDS = 180
CHECKER_RAISED = re.compile(r"Checker '([^']+)' raised: ")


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


def _task(unit):
    from clawmark.task_loader import load_task_py
    return load_task_py(Path(TASKS, *unit.split("__")))


def units(dataset=None, setup=None):
    from clawmark.task_loader import discover_task_dirs
    name = os.environ.get("NULLIUS_DATASET_ID") or dataset
    domains = sorted(d for d in os.listdir(TASKS) if os.path.isdir(os.path.join(TASKS, d)))
    if name in domains:
        domains = [name]
    out = [f"{d}__{t.name}" for d in domains for t in discover_task_dirs(Path(TASKS, d))]
    without = {"no_accounts": set(ACCOUNTS), "no_google": {"google_sheets"}}.get(name)
    if without:
        out = [u for u in out if not without & set(_task(u).environments)]
    return {"units": out}


def setup(unit, dir, **_):
    return {"prompt": _task(unit).prompt}


def _docker(*args, seconds=120):
    try:
        return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=seconds)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise EnvironmentSetupError(f"docker {args[0]}: {type(e).__name__}") from None


@contextlib.contextmanager
def _locked(name, until=None):
    os.makedirs(LOCKS, mode=0o700, exist_ok=True)
    with open(os.path.join(LOCKS, name + ".lck"), "a") as f:
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if CLOSED.wait(1):
                    raise CancelledError("the run was stopped before the task started")
                if until and time.time() > until:
                    raise EnvironmentSetupError("the unit's time ran out while another task held what it waits for")
        yield f


def _image():
    """The upstream's main image, from its own Dockerfile, built once on this machine."""
    with open(os.path.join(DOCKER, "Dockerfile"), "rb") as f:
        tag = "nullius/clawmark-main:" + hashlib.sha256(f.read()).hexdigest()[:12]
    if _docker("image", "inspect", tag).returncode:
        with _locked("image"):
            if _docker("image", "inspect", tag).returncode:
                print(f"building {tag}: the upstream's Dockerfile, about 7 GB of Whisper models among it", file=sys.stderr, flush=True)
                p = subprocess.Popen(["docker", "build", "-t", tag, "-f", os.path.join(DOCKER, "Dockerfile"), DOCKER],
                                     stdin=subprocess.DEVNULL, stdout=sys.stderr, stderr=sys.stderr)
                while p.poll() is None:
                    if CLOSED.wait(1):
                        p.terminate()
                        raise CancelledError("the run was stopped while the image was built")
                if p.returncode:
                    raise EnvironmentSetupError(f"the upstream's image did not build (docker build exited {p.returncode}): see the driver's log")
    return tag


def _compose(dir, image):
    """The upstream's compose file, with its images pinned and the relay's host name."""
    path = os.path.join(dir, "compose.yaml")
    override = os.path.join(dir, "compose.override.yaml")
    with open(override, "w") as f:
        json.dump({"services": {"main": {"image": image, "extra_hosts": ["host.docker.internal:host-gateway"]},
                                "radicale": {"image": RADICALE}, "greenmail": {"image": GREENMAIL}}}, f)
    with open(path, "w") as f:
        json.dump({"include": [{"path": [os.path.join(DOCKER, "docker-compose.yaml"), override]}]}, f)
    return path


def _account_env(environments):
    """What the task's accounts need, and nothing of an account it does not use."""
    out, missing = {}, []
    for env, names in ACCOUNTS.items():
        if env in environments:
            out.update({n: os.environ.get(n, "") for n in names})
            missing += [n for n in names if not os.environ.get(n)]
    if missing:
        raise EnvironmentSetupError("the task needs " + ", ".join(missing).replace("GOOGLE_CREDENTIALS_PATH", "GOOGLE_CREDENTIALS")
                                    + ": set them in Settings")
    if "notion" in environments:
        out.update(PAGES)
    return out


def _hidden(env):
    """The credentials an agent could have repeated in what the unit keeps."""
    out = [env[n] for n in ACCOUNTS["notion"] if env.get(n)]
    if env.get("GOOGLE_CREDENTIALS_PATH"):
        with contextlib.suppress(OSError, ValueError, AttributeError):
            with open(env["GOOGLE_CREDENTIALS_PATH"], encoding="utf-8") as f:
                google = json.load(f)
            out += [google[k] for k in ("token", "refresh_token", "client_secret") if google.get(k)]
    return [s.encode() for s in out]


def _redact(dir, secrets):
    for path in glob.iglob(os.path.join(glob.escape(dir), "**"), recursive=True) if secrets else ():
        if os.path.isfile(path) and not os.path.islink(path):
            with contextlib.suppress(OSError):
                with open(path, "rb") as f:
                    data = f.read()
                clean = data
                for s in secrets:
                    clean = clean.replace(s, b"[redacted]")
                if clean != data:
                    with open(path, "wb") as f:
                        f.write(clean)


def _fresh(dir):
    os.makedirs(dir, exist_ok=True)
    ns = time.time_ns()
    for name in (RESULTS, LOG):
        if os.path.lexists(os.path.join(dir, name)):
            os.replace(os.path.join(dir, name), os.path.join(dir, f"{name}.{ns}"))


def _run(unit, dir, env, until, *flags):
    """runner.py on the unit, in a session of its own: it cleans up once its stdin closes, however this driver ends."""
    _fresh(dir)
    environments = _task(unit).environments
    accounts = _account_env(environments)
    with contextlib.ExitStack() as held:
        compose = _compose(dir, _image())
        if any(e in ACCOUNTS for e in environments):
            held.enter_context(_locked("accounts", until))
        full = {**{k: v for k, v in os.environ.items() if k in KEPT}, **accounts, **env, "PYTHONUNBUFFERED": "1",
                "PYTHONPATH": os.path.join(UP, "src")}
        with open(os.path.join(dir, LOG), "w") as log:
            p = subprocess.Popen([sys.executable, RUNNER, compose, *flags, "--task", os.path.join(TASKS, *unit.split("__")),
                                  "--results-dir", RESULTS, "--compose-file", compose],
                                 cwd=dir, env=full, stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        why = None
        while p.poll() is None:
            if CLOSED.wait(1) or time.time() > until:
                why = "the run was stopped" if CLOSED.is_set() else "the unit's time ran out"
                p.stdin.close()
                try:
                    p.wait(STOP_SECONDS)
                except subprocess.TimeoutExpired:
                    os.killpg(p.pid, signal.SIGKILL)
                    p.wait()
                break
        _redact(dir, _hidden(accounts))
        if why:
            raise (CancelledError if CLOSED.is_set() else EnvironmentSetupError)(why)
    if p.returncode:
        raise EnvironmentSetupError(f"clawmark exited {p.returncode}: see the unit's {LOG}")


def _turn_seconds():
    with open(os.path.join(os.path.dirname(os.path.abspath(RUNNER)), "standard.json"), encoding="utf-8") as f:
        d = json.load(f)
    return d["setups"]["original"]["turn_seconds"], d["limits"]["score_seconds"]


def answer(unit, dir, setup, model, base_url, key, **_):
    if setup != "original":
        raise RuntimeError(f"unknown setup {setup}")
    until = time.time() + _turn_seconds()[0] - STOP_SECONDS - 30
    api = os.environ.get("NULLIUS_OPTION_API_FORMAT", "anthropic")
    base = base_url if api == "openrouter" else base_url.removesuffix("/v1")
    inputs = os.environ.get("NULLIUS_OPTION_MODEL_INPUTS", "text_image").split("_")
    _run(unit, dir, {"ANTHROPIC_API_KEY": key, "ANTHROPIC_API_BASE": base, "MODEL": model, "API_FORMAT": api}, until,
         "--model-inputs", *inputs)
    return {"answer": "", "model": model}


def score(unit, dir, setup=None, answer=None, **_):
    if setup is None:
        until = time.time() + _turn_seconds()[1] - STOP_SECONDS - 30
        _run(unit, dir, {"ANTHROPIC_API_KEY": "none", "MODEL": "none"}, until, "--nop")
    found = glob.glob(os.path.join(glob.escape(dir), RESULTS, "**", "result.json"), recursive=True)
    if len(found) != 1:
        raise VerifierError(f"no result.json: see the unit's {LOG}")
    with open(found[0], encoding="utf-8") as f:
        result = json.load(f)
    # the upstream scores what ran before a framework failure over the checks it reached: not the task's score
    broken = next((s for s in result["stages"] if not s["success"] and s["verification_score"] < 0), None)
    if broken:
        stage = "the task" if broken["id"] == "FRAMEWORK_ERROR" else broken["id"]
        raise EnvironmentSetupError(f"ClawMark could not run {stage}: {broken['error'][:300]}")
    with open(os.path.join(dir, LOG), encoding="utf-8", errors="replace") as f:
        raised = sorted(set(CHECKER_RAISED.findall(f.read())))
    rubric = result["rubric"]
    return {"reward": result["score"],
            "detail": {"checks_passed": f"{sum(r['passed'] for r in rubric)} of {len(rubric)}",
                       "checks_failed": [r["id"] for r in rubric if not r["passed"]],
                       "checks_raised": raised,
                       "stages": {s["id"]: s["verification_score"] for s in result["stages"] if s["verification"]},
                       "agent_errors": {s["id"]: s["error"][-300:] for s in result["stages"] if not s["success"]}}}


if __name__ == "__main__":
    HANDLERS = {"units": units, "setup": setup, "answer": answer, "score": score}
    threading.Thread(target=_read, daemon=True).start()
    while (line := LINES.get()) is not None:
        try:
            req = json.loads(line)
            with contextlib.redirect_stdout(sys.stderr):
                out = HANDLERS[req.pop("op")](**req)
        except Exception as e:
            out = {"error": f"{type(e).__name__}: {e}"}
        print(json.dumps(out), flush=True)
