"""WebVoyager's driver for the Nullius standard (JSON lines on stdin and stdout).

Each unit is one task of the dataset file, run by the upstream's own agent at the tested commit
($NULLIUS_UPSTREAM): run.py opens the task's website in a headless Chrome and asks its model for one
action per step; evaluation/auto_eval.py's judge reads the task, the answer and the last screenshots.

    driver.py [SELENIUM]

units    - the dataset's task ids, in file order, a space written as "_" (a trial's name takes no space)
describe - each task's question and its website, from the dataset file alone
answer   - a setup's (original, model): run.py on a test file of the one task, with run.sh's flags (the
           README's text-only flags with the accessibility tree), the unit's folder as its output and
           download folders, and the run's model as --api_model (the model setup: runs_as, the relay
           sending the model chosen). Chrome is the one the driver's install downloaded (SELENIUM),
           found by Selenium Manager from its SE_ variables; where the machine gives it no sandbox (Ubuntu
           23.10 and later, root), started with --no-sandbox, as Chrome's own message says
score    - the upstream's auto_eval_by_gpt4v on the task's folder (auto_eval_one.py), with run_eval.sh's
           15 screenshots and the judge's route; a control's unit (no setup) gets the folder run.py leaves
           when no step runs: its interact_messages.json with the system message alone
setup    - a control's unit only: the task's question

run.py gets only the variables below: no key of this machine; its --api_key is the relay's word."""
import contextlib
import functools
import glob
import json
import os
import queue
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import time

UP = os.environ["NULLIUS_UPSTREAM"]
HERE = os.path.dirname(os.path.abspath(__file__))
SELENIUM = sys.argv[1] if len(sys.argv) > 1 else ""     # the driver's install: Chrome and chromedriver
CHROME = "119"                                          # as the install's command downloads it
STANDARD_FILE = os.path.join(HERE, "standard.json")
JUDGE = os.path.join(HERE, "auto_eval_one.py")
RESULTS, DOWNLOADS, TEST_FILE, LOG, CONTROL = "results", "downloads", "task.jsonl", "run.log", "control"
# run.sh; the README's text-only script for the accessibility tree
MAX_ITER = "15"
FLAGS = {"screenshots": ["--headless", "--max_iter", MAX_ITER, "--max_attached_imgs", "3", "--temperature", "1",
                         "--fix_box_color", "--seed", "42"],
         "accessibility_tree": ["--headless", "--max_iter", MAX_ITER, "--max_attached_imgs", "1", "--temperature", "1",
                                "--text_only", "--seed", "42"]}
JUDGE_SCREENSHOTS = "15"                                # run_eval.sh's --max_attached_imgs
KEPT = ("PATH", "HOME", "USER", "LANG", "LC_ALL", "TMPDIR", "XDG_RUNTIME_DIR",
        "http_proxy", "https_proxy", "no_proxy", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY")
STOP_SECONDS = 30
# each request's deadline (driver.deadline), taken onto the monotonic clock as the request comes: each bound ends
# early enough for the stop (STOP_SECONDS) and the reply
MARGIN_SECONDS = 120


class EnvironmentSetupError(RuntimeError):
    pass


class VerifierError(RuntimeError):
    pass


class CancelledError(RuntimeError):
    pass


class AgentTimeoutError(RuntimeError):
    pass


class VerifierTimeoutError(RuntimeError):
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


def _tasks():
    """The dataset file's tasks, as run.py reads its --test_file: one JSON object a line."""
    path = os.environ.get("NULLIUS_DATASET") or ""
    if not path:
        raise RuntimeError("no dataset file ($NULLIUS_DATASET)")
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def _unit_id(task):
    return task["id"].replace(" ", "_")


def _task(unit):
    found = [t for t in _tasks() if _unit_id(t) == unit]
    if len(found) != 1:
        raise RuntimeError(f"no task {unit}")
    return found[0]


def units(**_):
    return {"units": [_unit_id(t) for t in _tasks()]}


def describe(**_):
    """Each task from the dataset file alone: its question and its website."""
    out = {}
    for t in _tasks():
        line = " ".join(str(t["ques"]).split())
        title = line if len(line) <= 100 else line[:100].rsplit(" ", 1)[0] + " ..."
        out[_unit_id(t)] = {"title": title, "text": str(t["ques"]), "categories": {"website": t["web_name"]}}
    return {"units": out}


def setup(unit, dir, **_):
    """A control's unit (the setups run the upstream's agent, with no setup): the task's question."""
    return {"prompt": _task(unit)["ques"]}


def _tail(log, n=3):
    try:
        with open(log, encoding="utf-8", errors="replace") as f:
            lines = [ln.strip() for ln in f.read().splitlines() if ln.strip()]
    except OSError:
        return "nothing logged"
    return " | ".join(lines[-n:])[:600] or "nothing logged"


def _run(argv, cwd, env, until, log):
    """The program in a session of its own, its output in ``log``; stopped with its browser when the run is stopped
    or the time runs out. Its exit code."""
    with open(log, "w") as f:
        p = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT,
                             start_new_session=True)
    why = None
    while p.poll() is None:
        if CLOSED.wait(1) or time.monotonic() > until:
            why = "the run was stopped" if CLOSED.is_set() else "the time ran out"
            os.killpg(p.pid, signal.SIGTERM)
            try:
                p.wait(STOP_SECONDS)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
                p.wait()
            break
    with contextlib.suppress(ProcessLookupError):       # what run.py left of its group: Chrome, chromedriver
        os.killpg(p.pid, signal.SIGKILL)
    if why:
        raise (CancelledError if CLOSED.is_set() else EnvironmentSetupError)(why)
    return p.returncode


def _base_env():
    return {**{k: v for k, v in os.environ.items() if k in KEPT}, "PYTHONUNBUFFERED": "1"}


@functools.lru_cache(maxsize=None)
def _sandboxless():
    """The install's Chrome if it starts here only without its sandbox, else "": on Ubuntu 23.10 and later a Chrome
    in a user's folder gets none, and as root Chrome takes none; it then stops, saying to use --no-sandbox. Tried once."""
    found = sorted(glob.glob(os.path.join(glob.escape(SELENIUM), "chrome", "*", CHROME + ".*", "chrome")))
    if not found:
        return ""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        p = subprocess.Popen(["sh", "-c", 'ulimit -c 0; exec "$0" "$@"', found[-1], "--headless", "--no-first-run",
                              "--user-data-dir=" + os.path.join(tmp, "profile"), "--dump-dom", "about:blank"],
                             env={**_base_env(), "HOME": tmp}, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.PIPE, start_new_session=True)
        try:
            said = p.communicate(timeout=60)[1].decode("utf-8", "replace")
        except subprocess.TimeoutExpired:
            said = ""
        with contextlib.suppress(ProcessLookupError):
            os.killpg(p.pid, signal.SIGKILL)
        p.wait()
    return found[-1] if p.returncode and "--no-sandbox" in said else ""


def _chrome(dir):
    """What Selenium Manager is told of Chrome beyond the install: nothing where its Chrome starts with its sandbox,
    else a script in the unit's folder that starts it with --no-sandbox."""
    chrome = _sandboxless()
    if not chrome:
        return {}
    path = os.path.join(dir, "chrome")
    with open(path, "w") as f:
        f.write(f'#!/bin/sh\nexec {shlex.quote(chrome)} --no-sandbox "$@"\n')
    os.chmod(path, 0o755)
    return {"SE_BROWSER_PATH": path}


def _task_dir(dir, task):
    """The task's folder run.py wrote: <output_dir>/<its start time>/task<id>."""
    found = glob.glob(os.path.join(glob.escape(os.path.join(dir, RESULTS)), "*", glob.escape("task" + task["id"])))
    if len(found) != 1:
        raise EnvironmentSetupError(f"run.py wrote no folder for task {task['id']}: " + _tail(os.path.join(dir, LOG)))
    return found[0]


def answer(unit, dir, setup, model, base_url, key, deadline, **_):
    task = _task(unit)
    if setup == "model":
        model = _load(STANDARD_FILE)["setups"]["model"]["runs_as"]      # the relay sends the model chosen
    elif setup != "original":
        raise RuntimeError(f"unknown setup {setup}")
    if not SELENIUM or not os.path.isdir(SELENIUM):
        raise EnvironmentSetupError("no Chrome: the definition's command names the driver's install")
    observation = os.environ.get("NULLIUS_OPTION_OBSERVATION", "screenshots")
    if observation not in FLAGS:
        raise RuntimeError(f"unknown observation {observation}")
    until = time.monotonic() + deadline - time.time() - MARGIN_SECONDS
    if os.path.lexists(os.path.join(dir, RESULTS)):     # an earlier attempt's folder, kept aside
        os.replace(os.path.join(dir, RESULTS), os.path.join(dir, f"{RESULTS}.{time.time_ns()}"))
    os.makedirs(os.path.join(dir, DOWNLOADS), exist_ok=True)
    with open(os.path.join(dir, TEST_FILE), "w", encoding="utf-8") as f:
        f.write(json.dumps(task) + "\n")
    env = {**_base_env(), "OPENAI_BASE_URL": base_url,
           "SE_CACHE_PATH": SELENIUM, "SE_BROWSER_VERSION": CHROME, "SE_OFFLINE": "true", **_chrome(dir)}
    argv = [sys.executable, os.path.join(UP, "run.py"), "--test_file", os.path.join(dir, TEST_FILE),
            "--api_key", key, "--api_model", model, "--output_dir", os.path.join(dir, RESULTS),
            "--download_dir", os.path.join(dir, DOWNLOADS), *FLAGS[observation]]
    try:
        code = _run(argv, dir, env, until, os.path.join(dir, LOG))
    except EnvironmentSetupError as e:                  # its time ran out: the agent's
        raise AgentTimeoutError(str(e)) from None
    if code:
        raise EnvironmentSetupError(f"run.py exited {code}: " + _tail(os.path.join(dir, LOG)))
    task_dir = _task_dir(dir, task)
    messages = _load(os.path.join(task_dir, "interact_messages.json"))
    if len(messages) == 1:                              # its system message alone: it broke before its first observation
        raise EnvironmentSetupError("run.py ended before its first step: " + _tail(os.path.join(task_dir, "agent.log")))
    last = messages[-1]
    said = last.get("content") if last.get("role") == "assistant" else ""
    return {"answer": said if isinstance(said, str) else "", "model": model}


def _judge(task_dir, judge, log, deadline):
    """auto_eval_one.py on the task's folder: {"result": 1, 0 or None, "said": the judge's reply}."""
    out = os.path.join(os.path.dirname(task_dir), "judged.json")
    env = _base_env()
    argv = [sys.executable, JUDGE, UP, task_dir, out, JUDGE_SCREENSHOTS]
    if judge:
        argv += [judge["model"], judge["base_url"], judge["key"]]
    until = time.monotonic() + deadline - time.time() - MARGIN_SECONDS
    try:
        code = _run(argv, os.path.dirname(task_dir), env, until, log)
    except EnvironmentSetupError:                       # auto_eval asks again until it has a reply: the judge's failure
        raise VerifierTimeoutError("the judge gave no verdict in time: " + _tail(log))
    if code or not os.path.exists(out):
        raise VerifierError(f"auto_eval exited {code}: " + _tail(log))
    return _load(out)


def _control_dir(dir, task):
    """What run.py leaves for a task when no step runs: its folder with interact_messages.json, the system
    message alone (print_message of [{'role': 'system', ...}])."""
    if UP not in sys.path:
        sys.path.insert(0, UP)
    from prompts import SYSTEM_PROMPT                    # the upstream's own, as run.py starts its messages
    task_dir = os.path.join(dir, CONTROL, "task" + task["id"])
    os.makedirs(task_dir, exist_ok=True)
    with open(os.path.join(task_dir, "interact_messages.json"), "w", encoding="utf-8") as f:
        json.dump([{"role": "system", "content": SYSTEM_PROMPT}], f, indent=2)
    return task_dir


def score(unit, dir, setup=None, judge=None, deadline=None, **_):
    task = _task(unit)
    if setup is None:                                   # the core sends a control's unit no setup
        task_dir = _control_dir(dir, task)
    elif setup not in ("original", "model"):
        raise RuntimeError("only the upstream's own agent runs this benchmark: its Original setup")
    elif not judge:
        raise VerifierError("no judge: the official one, gpt-4-vision-preview, is retired; run with --judge-model")
    else:
        task_dir = _task_dir(dir, task)
    r = _judge(task_dir, judge, os.path.join(dir, "judge.log"), deadline)
    if r["result"] is None:
        raise VerifierError("the judge's reply says neither SUCCESS nor NOT SUCCESS: " + str(r["said"])[-300:])
    passed = r["result"] == 1
    messages = _load(os.path.join(task_dir, "interact_messages.json"))
    return {"reward": 1.0 if passed else 0.0, "passed": passed,
            "detail": {"judge_said": r["said"], "steps": sum(1 for m in messages if m.get("role") == "assistant"),
                       "steps_limit": int(MAX_ITER)}}


if __name__ == "__main__":
    HANDLERS = {"units": units, "describe": describe, "setup": setup, "answer": answer, "score": score}
    threading.Thread(target=_read, daemon=True).start()
    while (line := LINES.get()) is not None:
        try:
            req = json.loads(line)
            with contextlib.redirect_stdout(sys.stderr):
                out = HANDLERS[req.pop("op")](**req)
        except Exception as e:
            out = {"error": f"{type(e).__name__}: {e}"}
        print(json.dumps(out), flush=True)
