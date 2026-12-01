"""MyPCBench's driver for the Nullius standard (JSON lines on stdin and stdout).

Everything that acts and scores is MyPCBench's own code at the tested commit
($NULLIUS_UPSTREAM), run as published on one task in the unit's folder.

units    - every task of the dataset, by its id, in the file's order
setup    - the task's instruction. For an agent (agent.computer/v1):
           runner.py, which holds the upstream's loop with the computer port's
           bridge as its agent, and the shell its own agents have (runner.py's
           Shell); the prompt is the instruction, then the context the upstream
           gives each of its own agents
task_given, end - an agent's unit: the window before the task closes; the
           unit's runner and VM go
answer   - a setup's (original, model): agent-harness/run_mypcbench.py with the
           run's agent (agents.json), its client pointed at the unit's relay
score    - agent-harness/judge_results.py on what the runner wrote, its judge
           asked through the run's judge route. An agent's turn is ended first,
           and the loop's end awaited; the null control first runs the
           upstream's dummy agent

The VM is the upstream's image at a digest, in a container of the driver's
own that the runner attaches to (MYPCBENCH_REUSE_CONTAINER, the upstream's
docs/DOCKER.md), so it is pinned, gets /dev/kvm and no other privilege, and has
one owner: a keeper process in a session of its own, which ends the runner and
removes the container once this driver lets go of it or is gone.
"""
import json
import contextlib
import ipaddress
import urllib.parse
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
UP = os.environ.get("NULLIUS_UPSTREAM", "")
# The definition's command names these files so a host's runner snapshot carries them.
_ARGS = sys.argv[1:5] if sys.argv[1:2] != ["--keep"] else []
AGENTS_FILE, RUNNER = _ARGS[:2] if len(_ARGS) >= 2 else [os.path.join(HERE, "agents.json"), os.path.join(HERE, "runner.py")]
CONTACTS = _ARGS[2] if len(_ARGS) >= 3 else os.path.join(HERE, "contacts.py")
IMAGES_FILE = _ARGS[3] if len(_ARGS) >= 4 else os.path.join(HERE, "images.json")
API_PORT, APP_PORTS = 5000, range(3001, 3019)       # env.py's CONTROL_API_PORT and the apps' ports it publishes
RESULTS = "results"
AGENT_SECONDS = 7200                                 # an agent's, the upstream's --timeout
READY_SECONDS = 1500                                 # an agent's VM: the upstream's 900 s to boot, its apps warmed
ENDED_SECONDS = 120                                  # the loop's end once the turn has ended, its last action included
LIVE = {}                                            # an agent's unit: its runner, VM, lifeline and socket folder
# not a name that starts with "gemini", which the upstream's judge would send to Google's own client: this one goes to
# its OpenAI-compatible client, and the judge route pins the model that is asked
JUDGE = "google/gemini-3.1-flash-lite-preview"
# variables of the user's that would change the upstream's agents or judge
OURS = ("MYPCBENCH_", "ANTHROPIC_", "OPENAI_", "GEMINI_", "GOOGLE_", "OSWORLD_", "PERSONA", "SANDBOX_LOGIN_EMAIL")


def _tasks():
    with open(os.environ["NULLIUS_DATASET"], encoding="utf-8") as f:
        return {t["id"]: t for t in json.load(f)}


def units(dataset=None, setup=None):
    return {"units": list(_tasks())}


def preflight(participant, model, roles, setup=None, **_):
    """Capture the published clients' first requests on synthetic input, with no VM
    and no network. SDK transport interception ends before any response or action."""
    import asyncio
    import base64
    import io
    from unittest.mock import patch
    import httpx
    import anthropic._base_client as anthropic_client
    from PIL import Image

    class Captured(BaseException):
        def __init__(self, request):
            self.request = {"path": request.url.raw_path.decode(), "body": json.loads(request.content),
                            "headers": {k: v for k, v in request.headers.items()
                                        if k in ("anthropic-beta", "anthropic-version")}}

    def send(client, request, **kw):
        raise Captured(request)

    async def async_send(client, request, **kw):
        raise Captured(request)

    requests, unchecked = [], {}
    image = io.BytesIO()
    Image.new("RGB", (1280, 800), "white").save(image, format="PNG")
    png = image.getvalue()
    effort = os.environ.get("NULLIUS_OPTION_REASONING_EFFORT", "high")
    env = _env(ANTHROPIC_API_KEY="nullius-relay", ANTHROPIC_BASE_URL="http://127.0.0.1:9",
               OPENAI_API_KEY="nullius-relay", OPENAI_BASE_URL="http://127.0.0.1:9/v1",
               MYPCBENCH_CLAUDE_EFFORT=effort, MYPCBENCH_OPENAI_REASONING_EFFORT=effort)
    with patch.dict(os.environ, env, clear=True), patch.object(sys, "path", [os.path.join(UP, "agent-harness"), *sys.path]), \
            contextlib.ExitStack() as capture, contextlib.redirect_stdout(sys.stderr):
        clients = {httpx, getattr(anthropic_client, "httpx2", httpx)}
        for client in clients:
            capture.enter_context(patch.object(client.Client, "send", send))
            capture.enter_context(patch.object(client.AsyncClient, "send", async_send))
        for role in roles:
            try:
                if role == "agent" and participant == "setup":
                    from run_mypcbench import get_agent
                    name, spec = _agent()
                    asked = spec["models"][0] if setup == "model" else model
                    agent = get_agent(name, asked, (1280, 800), "password",
                                      no_computer=name == "claude_cuabash" and os.environ.get("NULLIUS_OPTION_COMPUTER", "on") == "off")
                    agent.reset()
                    agent.predict("Reply OK without taking any action.", {"screenshot": png})
                elif role == "judge":
                    from utils.osworld_full_traj_judge import _make_openai_client, _judge_one_rubric_openai
                    async def judge():
                        async with _make_openai_client() as client:
                            await _judge_one_rubric_openai(client, JUDGE, "Compatibility check. Reply OK.",
                                                          [{"data_url": "data:image/png;base64," + base64.b64encode(png).decode()}])
                    asyncio.run(judge())
                else:
                    unchecked[role] = "no request capture available before the task environment starts"
                    continue
            except Captured as captured:
                requests.append(dict(captured.request, role=role))
            except Exception as e:
                raise RuntimeError(f"{role} request capture failed: {type(e).__name__}: {e}") from e
            else:
                raise RuntimeError(f"{role} request capture returned without a model request")
    return {"requests": requests, "unchecked": unchecked}


def setup(unit, dir, participant=None, **_):
    prompt = _tasks()[unit]["instruction"]
    return _serve(unit, dir, prompt) if participant == "agent" else {"prompt": prompt}


def _agent():
    with open(AGENTS_FILE, encoding="utf-8") as f:
        specs = {e["start"]["driver"]["agent"]: dict(e["start"]["driver"], models=e["models"])
                 for e in json.load(f)["agents"].values()}
    name = os.environ.get("NULLIUS_OPTION_AGENT") or next(iter(specs))
    return name, specs[name]


def _env(**extra):
    """The upstream's processes': none of the user's own settings of it, and python3 is this environment's, which
    the judge's command starts by that name."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(OURS)}
    return dict(env, PATH=os.path.dirname(sys.executable) + os.pathsep + os.environ.get("PATH", ""), **extra)


def _tail(log, n=3):
    try:
        with open(log, encoding="utf-8", errors="replace") as f:
            lines = [ln.strip() for ln in f if ln.strip()]
    except OSError:
        return "no log"
    return " | ".join(lines[-n:])[:600] or "nothing logged"


# -- the unit's VM and its keeper ---------------------------------------------------------------------------------


def keep(name):
    """Read process groups and extra containers, one a line. When the pipe closes, end the groups and remove
    the containers, again a little later for one whose creation the engine had already accepted."""
    groups, containers = [], [name]
    for line in sys.stdin:
        if line.startswith("container "):
            containers.append(line.strip().split(" ", 1)[1])
        elif line.strip():
            groups.append(int(line))
    for pgid in groups:
        try:
            os.killpg(pgid, signal.SIGKILL)
        except OSError:
            pass
    for wait in (0, 3, 10):
        time.sleep(wait)
        for container in containers:
            subprocess.run(["docker", "rm", "-f", container], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class VM:
    """The unit's container, as the upstream's env.py starts it (its ports, its variables), and its keeper."""

    def __enter__(self):
        from nullius.standard.backends import container
        with open(IMAGES_FILE, encoding="utf-8") as f:
            image = json.load(f)[os.environ.get("NULLIUS_OPTION_VM_IMAGE", "current")]["image"]
        self.socket_door = container.use_socket_doors()
        self.relay_image = container.base_image() if self.socket_door else ""
        self.name = "nullius-mypcbench-" + uuid.uuid4().hex[:12]
        self.keeper = subprocess.Popen([sys.executable, os.path.abspath(__file__), "--keep", self.name],
                                       stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       start_new_session=True, text=True)
        try:
            ports = [a for p in (API_PORT, 5901, *APP_PORTS) for a in ("-p", f"127.0.0.1:0:{p}")]
            r = subprocess.run(["docker", "run", "-d", "--name", self.name, "--device", "/dev/kvm",
                                "-e", "PERSONA=michael_scott", "-e", "VM_ID=michael_scott", "-e", "WORLD=scranton-office",
                                *ports, image], capture_output=True, text=True)
            if r.returncode:
                raise RuntimeError("EnvironmentSetupError: the task's VM did not start: " + r.stderr.strip()[-400:])
        except BaseException:
            self.__exit__()
            raise
        return self

    def owns(self, pid):
        self.keeper.stdin.write(f"{pid}\n")
        self.keeper.stdin.flush()

    def owns_container(self, name):
        self.keeper.stdin.write(f"container {name}\n")
        self.keeper.stdin.flush()

    def __exit__(self, *_):
        self.keeper.stdin.close()                    # it outlives this driver; nothing waits for it


def _run(argv, dir, env, log, what, vm=None):
    with open(log, "a") as f:
        p = subprocess.Popen(argv, cwd=dir, env=env, stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                             start_new_session=vm is not None)
    if vm:
        vm.owns(p.pid)
    if p.wait():
        raise RuntimeError(f"{what} exited {p.returncode}: {_tail(log)}")


def _task_file(unit, dir):
    path = os.path.join(dir, "task.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump([_tasks()[unit]], f)
    return path


def _contacts(vm, directory, simulator):
    """The existing chat services, with a task-scoped relay endpoint reachable from the VM."""
    from nullius.standard.backends.container import Loopback, slug
    door = Loopback(simulator["base_url"], image=vm.relay_image, job=vm.name)
    if vm.socket_door:
        vm.owns_container(f"nullius-{slug(vm.name)}-model")
    try:
        door.start()
        host = door.hosts.get(door.NAME, "")
        ipaddress.ip_address(host)  # KVM's Docker bridge must be on this machine
        url = urllib.parse.urlsplit(door.base)
        route = dict(simulator, base_url=urllib.parse.urlunsplit(
            (url.scheme, f"{host}:{url.port}", url.path, url.query, url.fragment)))
        path = os.path.join(directory, "contacts.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(route, f)
        _run([sys.executable, CONTACTS, vm.name, path], directory,
             _env(PYTHONPATH=os.path.join(UP, "agent-harness"), MYPCBENCH_REUSE_CONTAINER="1"),
             os.path.join(directory, "contacts.log"), "configure chat contacts", vm)
        return door
    except BaseException:
        door.stop()
        raise


def _runner(unit, dir, agent, model, simulator=None, **client):
    """The upstream's runner on the one task: its result.txt and rubric_bundle.json."""
    if os.path.isdir(os.path.join(dir, RESULTS)):    # the runner skips a task that has a result
        shutil.rmtree(os.path.join(dir, RESULTS))
    tasks, log = _task_file(unit, dir), os.path.join(dir, "run_mypcbench.log")
    argv = [sys.executable, os.path.join(UP, "agent-harness", "run_mypcbench.py"), "--backend", "docker",
            "--agent_type", agent, "--model", model, "--tasks_dir", tasks, "--result_dir", os.path.join(dir, RESULTS),
            "--max_steps", os.environ.get("NULLIUS_OPTION_MAX_STEPS", "100"),
            "--sleep_after", os.environ.get("NULLIUS_OPTION_PAUSE", "1.0")]
    if agent == "claude_cuabash" and os.environ.get("NULLIUS_OPTION_COMPUTER", "on") == "off":
        argv.append("--no-computer")
    effort = os.environ.get("NULLIUS_OPTION_REASONING_EFFORT", "high")
    with VM() as vm, contextlib.ExitStack() as stack:
        if simulator:
            door = _contacts(vm, dir, simulator)
            stack.callback(door.stop)
        _run(argv + ["--container_name", vm.name], dir,
             _env(MYPCBENCH_REUSE_CONTAINER="1", MYPCBENCH_CLAUDE_EFFORT=effort,
                  MYPCBENCH_OPENAI_REASONING_EFFORT=effort, **client), log, "run_mypcbench.py", vm)
    where = os.path.join(dir, RESULTS, unit)
    try:
        with open(os.path.join(where, "incomplete.txt"), encoding="utf-8") as f:
            raise RuntimeError("the upstream's runner did not finish the task: " + f.read().strip()[:400])
    except FileNotFoundError:
        pass
    if not os.path.exists(os.path.join(where, "rubric_bundle.json")):
        raise RuntimeError("the upstream's runner wrote no rubric_bundle.json: " + _tail(log))
    return where


def _steps(where):
    with open(os.path.join(where, "traj.jsonl"), encoding="utf-8") as f:
        return [json.loads(ln) for ln in f if ln.strip()]


def answer(unit, dir, setup, model, base_url, key, simulator=None, **_):
    if not simulator:
        raise RuntimeError("MyPCBench needs the chat contacts’ simulator route")
    name, spec = _agent()
    if setup == "model":
        model = spec["models"][0]                    # the agent's own: the relay sends the model chosen
    elif model not in spec["models"]:
        raise RuntimeError(f"{model} is not one of the {name} agent's models ({', '.join(spec['models'])}): "
                           "choose one of them, or the model setup")
    base = base_url[:-3] if base_url.endswith("/v1") else base_url       # an Anthropic client adds /v1/messages
    client = {k: v.replace("{base_url}", base_url).replace("{base}", base).replace("{key}", key)
              for k, v in spec["env"].items()}
    steps = _steps(_runner(unit, dir, name, model, simulator=simulator, **client))
    return {"answer": str(steps[-1].get("response") or "") if steps else "", "model": model}


# -- an agent's unit ------------------------------------------------------------------------------------------------
CONTEXT = """import datetime
from agents.prompts import build_mypcbench_context
print(build_mypcbench_context(has_bash=True).format(
    CLIENT_PASSWORD="{CLIENT_PASSWORD}", CURRENT_DATE=datetime.datetime.today().strftime("%A, %B %d, %Y")))"""


def _work(dir):
    """The trial's .work/mypcbench/, beside the agent's workspace and outside it."""
    return os.path.join(os.path.dirname(os.path.abspath(dir)), ".work", "mypcbench")


def _serve(unit, dir, instruction):
    import nullius
    from nullius.standard.protocols import computer_pipe
    out = _work(dir)
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    paths = os.pathsep.join([os.path.join(UP, "agent-harness"), os.path.dirname(os.path.dirname(os.path.abspath(nullius.__file__)))])
    context = subprocess.run([sys.executable, "-c", CONTEXT], env=_env(PYTHONPATH=paths), capture_output=True, text=True,
                             check=True).stdout
    vm = VM().__enter__()
    live = LIVE[dir] = {"vm": vm, "sockets": tempfile.mkdtemp(prefix="mypcbench-"), "life": None, "p": None}
    try:
        r, live["life"] = os.pipe()
        with open(os.path.join(out, "runner.log"), "a") as log:
            live["p"] = subprocess.Popen(
                [sys.executable, RUNNER, _task_file(unit, out), os.path.join(out, RESULTS), vm.name, live["sockets"], str(r),
                 os.environ.get("NULLIUS_OPTION_MAX_STEPS", "100"), os.environ.get("NULLIUS_OPTION_PAUSE", "1.0"), out],
                cwd=out, env=_env(PYTHONPATH=paths, MYPCBENCH_REUSE_CONTAINER="1"), stdin=subprocess.DEVNULL, stdout=log,
                stderr=subprocess.STDOUT, start_new_session=True, pass_fds=(r,))
        os.close(r)
        vm.owns(live["p"].pid)
        said = _word(live, "ready.json", READY_SECONDS, "its VM and its task's setup")
    except BaseException:
        end(unit, dir)
        raise
    context = context.strip().replace("{CLIENT_PASSWORD}", said["password"])
    return {"prompt": f"{instruction}\n\n{context}\n\nThe desktop's shell is the tool bash of the MCP server shell, each "
                      "command a step; any other shell you have runs on another machine, which has none of Michael's "
                      "files or apps. Give your final answer as the message of done.",
            "mcp": [{"name": "computer", "server": "computer",
                     "args": [os.path.abspath(computer_pipe.__file__), os.path.join(live["sockets"], "s")]},
                    {"name": "shell", "server": "shell",
                     "args": [os.path.abspath(computer_pipe.__file__), os.path.join(live["sockets"], "shell")]}],
            "agent_seconds": AGENT_SECONDS, "progress": os.path.join(".work", "mypcbench", "progress.json")}


def _word(live, name, seconds, what):
    """What the runner wrote in the socket's folder, once it has; then gone."""
    path, until = os.path.join(live["sockets"], name), time.time() + seconds
    while not os.path.exists(path):
        if live["p"].poll() is not None or time.time() > until:
            raise RuntimeError(f"EnvironmentSetupError: the runner did not get past {what}")
        time.sleep(0.2)
    with open(path, encoding="utf-8") as f:
        said = json.load(f)
    os.unlink(path)
    if not said.get("ok"):
        raise RuntimeError(f"EnvironmentSetupError: {what}: {said.get('error')}")
    return said


def task_given(unit, dir, simulator=None, **_):
    if not simulator:
        raise RuntimeError("MyPCBench needs the chat contacts’ simulator route")
    LIVE[dir]["contacts"] = _contacts(LIVE[dir]["vm"], _work(dir), simulator)
    os.write(LIVE[dir]["life"], b"task-given\n")
    _word(LIVE[dir], "given.json", 30, "the window before the task")
    return {}


def end(unit, dir, **_):
    live = LIVE.pop(dir, None)
    if live:
        if live.get("contacts"):
            live["contacts"].stop()
        live["vm"].__exit__()
        if live["life"] is not None:
            os.close(live["life"])
        shutil.rmtree(live["sockets"], ignore_errors=True)
    return {}


def _agent_results(unit, dir):
    """The agent's turn has ended: the loop ends by itself, and packs what the judge reads."""
    live, out = LIVE[dir], _work(dir)
    try:
        os.write(live["life"], b"turn-end\n")
    except BrokenPipeError:                          # the loop has ended already, as after done
        pass
    try:
        code = live["p"].wait(ENDED_SECONDS)
    except subprocess.TimeoutExpired:
        raise RuntimeError("the upstream's loop did not end after the agent's turn") from None
    finally:
        end(unit, dir)
    if code or not os.path.exists(os.path.join(out, RESULTS, unit, "rubric_bundle.json")):
        raise RuntimeError("the upstream's loop did not finish the task: " + _tail(os.path.join(out, "runner.log")))
    with open(os.path.join(out, "progress.json"), encoding="utf-8") as f:
        return json.load(f)


def score(unit, dir, setup=None, judge=None, **_):
    if not judge:
        raise RuntimeError("MyPCBench is scored by its judge, and this run gives it no judge route")
    ended = {}
    if dir in LIVE:
        ended = {k: v for k, v in _agent_results(unit, dir).items() if k in ("steps", "steps_limit", "ended")}
        dir = _work(dir)
    where = os.path.join(dir, RESULTS, unit)
    if not ended and setup not in ("original", "model"):           # the null control: the upstream's dummy agent
        where = _runner(unit, dir, "dummy", "dummy")
    log = os.path.join(dir, "judge_results.log")
    _run([sys.executable, os.path.join(UP, "agent-harness", "judge_results.py"), "--result_dir",
          os.path.join(dir, RESULTS), "--force"], dir,
         _env(OPENAI_BASE_URL=judge["base_url"], OPENAI_API_KEY=judge["key"], MYPCBENCH_RUBRIC_JUDGE_MODEL=JUDGE),
         log, "judge_results.py")
    with open(os.path.join(dir, RESULTS, "scores.json"), encoding="utf-8") as f:
        row = json.load(f)["rows"][0]
    if row["score"] is None:                         # the upstream counts it as 0: here the unit has no score
        raise RuntimeError(f"the upstream's judge gave no score ({row['status']}): " + str(row.get("raw"))[-400:])
    with open(os.path.join(where, "osworld_full_traj_result.json"), encoding="utf-8") as f:
        said = json.load(f)
    rubrics = [{k: r[k] for k in ("criterion", "weight", "success", "reasoning")} for r in said["rubric_results"]]
    return {"reward": row["score"], "passed": row["score"] >= 0.999,
            "detail": {"score": row["score"], "judge": judge["model"], "rubrics": rubrics, "steps": len(_steps(where)), **ended,
                       # a judge call that failed is a rubric failed, as the upstream scores it
                       "judge_errors": sum(r["reasoning"].startswith("Error judging rubric") for r in rubrics)}}


HANDLERS = {"units": units, "setup": setup, "answer": answer, "score": score, "preflight": preflight,
            "task_given": task_given, "end": end}


def _read(live):
    """Nullius closed this driver's input: it exits at once, which closes the keeper's pipe."""
    for line in sys.stdin:
        live.append(line)
        WAKE.set()
    os._exit(0)


WAKE = threading.Event()


def main():
    lines = []
    threading.Thread(target=_read, args=(lines,), daemon=True).start()
    while True:
        WAKE.wait()
        WAKE.clear()
        while lines:
            try:
                req = json.loads(lines.pop(0))
                out = HANDLERS[req.pop("op")](**req)
            except Exception as e:
                said = str(e)
                out = {"error": said if said.startswith("EnvironmentSetupError: ") else f"{type(e).__name__}: {said}"}
            print(json.dumps(out), flush=True)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--keep"]:
        keep(sys.argv[2])
    else:
        main()
