"""Claw-Eval's driver for the Nullius standard (JSON lines on stdin and stdout).

Everything the authors decide is their code at the pinned commit, imported from ``$NULLIUS_UPSTREAM``:

units  - the published splits, read from the tasks' own files: ``multi_turn`` has the simulated user,
         ``multimodal`` its tag, ``general`` the rest
setup  - for an agent: the task's mock services (``ServiceManager``) and sandbox container
         (``SandboxRunner``) are started, its files injected, and the prompt is the upstream's
         ``build_system_prompt``. The tools are served by ``mcp_server.py``
turn   - the upstream's ``run_task`` runs in a thread with ``AcpProvider`` in place of its model
         provider: each MCP call and each final message is the model's next reply, so the upstream
         dispatches the tools, counts turns, keeps the time, asks its simulated user and writes its trace
score  - the upstream's steps after the loop, in ``_run_single_task``'s order: grader files injected,
         the environment snapshot, local grader files, the task's grader with ``LLMJudge``
answer - Original: the upstream's ``_run_single_task`` whole, one trial

Ours, glue only: ``AcpProvider``, the socket the MCP server calls, a port range per unit, the sandbox
image's build (the upstream's Dockerfile without its mirror addresses), the fixtures' unpacking, and
one name: the judge and the simulated user are asked by a neutral model name, which the relay replaces.
With a name holding "gemini" the pinned judge calls a Gemini URL that OpenRouter and the relay do not
serve; any other name takes the upstream's own chat completions path.
"""
import base64
import contextlib
import fcntl
import hashlib
import json
import os
import queue
import re
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import uuid
from pathlib import Path

PROTOCOL, sys.stdout = sys.stdout, sys.stderr              # stdout is the protocol's: what the upstream prints goes to the log
UP = Path(os.environ["NULLIUS_UPSTREAM"])
sys.path.insert(0, str(UP / "src"))
os.chdir(UP)                                               # as its commands are run: from the repository's root
os.environ.setdefault("no_proxy", "localhost,127.0.0.1")   # as claw_eval.cli sets them
os.environ.setdefault("NO_PROXY", "localhost,127.0.0.1")

import docker
import yaml

from claw_eval import cli
from claw_eval.config import load_config
from claw_eval.graders.registry import get_grader
from claw_eval.models.content import TextBlock, ToolUseBlock
from claw_eval.models.message import Message
from claw_eval.models.scoring import compute_task_score, is_pass
from claw_eval.models.task import TaskDefinition
from claw_eval.models.trace import TokenUsage
from claw_eval.runner.loop import run_task
from claw_eval.runner.sandbox_runner import SandboxRunner
from claw_eval.runner.sandbox_tools import SANDBOX_TOOLS
from claw_eval.runner.services import ServiceManager
from claw_eval.runner.system_prompt import build_system_prompt
from claw_eval.runner.user_agent import UserAgent
from claw_eval.trace.reader import load_trace

from nullius.standard.protocols.jsonl import serve

CONFIGS = {"general": "config_general.yaml", "multimodal": "config_multimodal.yaml", "multi_turn": "config_user_agent.yaml"}
RELAYED = "relayed"            # the model name the judge and the simulated user are asked by: the relay sends the route's own
STRIDE, FIRST, SLOTS = 50, 5000, 300                       # cmd_batch's ports between two workers; ours start well above its own
WEB = ("web_real", "web_real_injection")
HOW = """

How this session works: your tools are those of the MCP server named claw-eval, given to this session. They act in the \
task's own sandbox, whose files are under /workspace; the folder you were started in is empty and is not looked at. \
Your final message in each turn is sent to the user.

The user says:"""
ENDED = "Error: the conversation has ended; this call was not made."
REPLY_SECONDS = 10             # what a turn keeps of its time, before its deadline, for this driver's own reply
STATE = {}


# -- the tasks, their files, the sandbox's image -----------------------------------------------------------
def dataset():
    return os.environ.get("NULLIUS_DATASET_ID") or "general"


def task_dir(unit):
    d = UP / "tasks" / unit
    if d.parent != UP / "tasks" or not (d / "task.yaml").is_file():
        raise ValueError(f"no task {unit!r}")
    return d


def units(dataset, setup=None, **_):
    out = []
    for f in sorted((UP / "tasks").glob("*/task.yaml")):
        t = TaskDefinition.from_yaml(f)
        split = "multi_turn" if t.user_agent.enabled else "multimodal" if "multimodal" in t.tags else "general"
        if split == dataset:
            out.append(f.parent.name)
    return {"units": out}


@contextlib.contextmanager
def locked(name):
    with open(UP / (name + ".lock"), "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def fixtures():
    """The files the repository leaves out, from the published archive: never over one it has."""
    archive = os.environ.get("NULLIUS_DATASET")
    if not archive:
        return
    with locked(".nullius-fixtures"):
        done = UP / ".nullius-fixtures"
        if done.exists():
            return
        with tarfile.open(archive, "r|gz") as tar:
            for m in tar:
                parts = Path(m.name).parts
                to = UP / "tasks" / Path(*parts)
                if m.isfile() and len(parts) > 2 and parts[1] == "fixtures" and ".." not in parts and not to.exists():
                    m.mode = 0o644
                    tar.extract(m, UP / "tasks", filter="data")
        done.touch()


def image():
    """The upstream's sandbox image, built once from its Dockerfile.agent: the same steps, from the default servers."""
    text = (UP / "Dockerfile.agent").read_text().replace("docker.m.daocloud.io", "docker.io").replace("mirrors.ustc.edu.cn", "deb.debian.org")
    text = re.sub(r"-i https://pypi\.tuna\.tsinghua\.edu\.cn/simple|--trusted-host pypi\.tuna\.tsinghua\.edu\.cn", "", text)
    h = hashlib.sha256(text.encode())
    for f in [UP / "requirements-sandbox-server.txt", *sorted((UP / "src/claw_eval/sandbox").glob("*.py"))]:
        h.update(f.read_bytes())
    tag = "nullius/claw-eval-sandbox:" + h.hexdigest()[:12]
    with locked(".nullius-image"):
        if subprocess.run(["docker", "image", "inspect", tag], capture_output=True).returncode:
            subprocess.run(["docker", "build", "-f", "-", "-t", tag, "."], cwd=UP, check=True, stdout=sys.stderr, input=text.encode())
    return tag


def asks_web(t):
    return any(s.name in WEB for s in t.services)


# -- one unit's ports, configuration and upstream parts ----------------------------------------------------
class EnvironmentSetupError(Exception):
    pass


class Slot:
    """A port offset of this machine's, held while the unit runs. A container an earlier run left in it is removed."""

    def __init__(self, ports):
        folder = Path(tempfile.gettempdir()) / f"nullius-claw-eval-{os.getuid()}"
        folder.mkdir(mode=0o700, exist_ok=True)
        for i in range(SLOTS):
            self.f = open(folder / str(i), "w")
            self.offset = FIRST + i * STRIDE
            with contextlib.suppress(OSError):
                fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if all(free(p + self.offset) for p in ports) and self.cleared():
                    break
            self.f.close()
        else:
            raise RuntimeError("no free port range for the task's mock services")

    def cleared(self):
        """Whether no container is left in this range by an earlier run: one found is removed."""
        left = [c for c in docker.from_env().containers.list(all=True, filters={"label": "app=claw-eval"})
                if c.name.endswith(f"-p{self.offset}")]
        for c in left:
            with contextlib.suppress(docker.errors.APIError):
                c.remove(force=True)
        return not left

    def close(self):
        self.f.close()


def free(port):
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("0.0.0.0", port))
            return True
        except OSError:
            return False


def option(name, default):
    return os.environ.get("NULLIUS_OPTION_" + name.upper()) or default


def reasoning_field():
    """The field that carries earlier reasoning back: the option's, or what the upstream infers from its base URL
    (OpenRouter ``reasoning``, else ``reasoning_content``), read from the run's provider since that URL is the relay's."""
    chosen = option("reasoning_field", "provider")
    if chosen != "provider":
        return chosen
    return "reasoning" if os.environ.get("NULLIUS_PROVIDER") == "openrouter" else "reasoning_content"


def config(where, judge, simulator=None, model=None):
    """The split's published configuration with the run's routes in it, written where ``load_config`` reads it."""
    raw = yaml.safe_load((UP / CONFIGS[dataset()]).read_text())
    raw["sandbox"] = {"image": image()}
    raw["judge"].update(api_key=judge["key"], base_url=judge["base_url"], model_id=RELAYED)
    raw["user_agent_model"] = ({"api_key": simulator["key"], "base_url": simulator["base_url"], "model_id": RELAYED}
                               if simulator else {})
    m = raw["model"]
    if model:
        temperature, effort = option("temperature", "0.0"), option("reasoning_effort", "high")
        m.update(api_key=model["key"], base_url=model["base_url"], model_id=model["model"],
                 reasoning_field=reasoning_field(),
                 input_modalities=option("input_modalities", "text").split("_"),
                 temperature=None if temperature == "default" else float(temperature))
        if effort == "default":
            m.pop("extra_body")
        else:
            m["extra_body"]["reasoning"]["effort"] = effort
    else:
        m.pop("api_key")
    path = os.path.join(where, "config.json")              # JSON is YAML; it holds the relay's word, never a key
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(raw, f)
    return path


class AcpProvider:
    """The agent where the upstream's loop asks its model: ``chat`` answers the calls waiting with what the loop
    found, or hands the user's message out, and returns the agent's next move."""

    def __init__(self, unit, model_id):
        self.u, self.model_id = unit, model_id

    def chat(self, messages, tools=None):
        u = self.u
        last = max((i for i, m in enumerate(messages) if m.role == "assistant"), default=0)
        tail = [b for m in messages[last + 1:] for b in m.content]
        if u.pending:
            result = next(b for b in tail if b.type == "tool_result")
            reply, u.pending = u.pending, None
            reply("\n".join(b.text for b in result.content), result.is_error,
                  [{"data": b.data, "mime_type": b.mime_type} for b in tail if b.type == "image"])
        elif not u.silent:
            u.out.put("\n".join(b.text for b in tail if b.type == "text"))
        if u.silent:
            return Message(role="assistant", content=[]), TokenUsage()
        what, value = u.inbox.get()
        u.steps += 1
        u.progress()
        if what == "call":
            name, arguments, u.pending = value
            block = ToolUseBlock(id="call_" + uuid.uuid4().hex[:16], name=str(name), input=arguments if isinstance(arguments, dict) else {})
            return Message(role="assistant", content=[block]), TokenUsage()
        return Message(role="assistant", content=[TextBlock(text=value)] if value else []), TokenUsage()


class Simulated(UserAgent):
    """The upstream's simulated user, who leaves once the agent has been cut off."""

    def generate_response(self, *a, **kw):
        return None if self.unit.silent else super().generate_response(*a, **kw)


class Unit:
    def __init__(self, unit, where):
        self.where = os.path.abspath(where)
        self.trial = os.path.dirname(self.where)
        self.dir = task_dir(unit)
        self.t = TaskDefinition.from_yaml(self.dir / "task.yaml")
        self.ports = [s.port for s in self.t.services]
        self.kept = contextlib.ExitStack()
        self.inbox, self.out = queue.Queue(), queue.Queue()
        self.lock = threading.Lock()
        self.pending = self.thread = self.error = self.trace = self.result = None
        self.silent = self.over = False
        self.steps = 0

    # -- what the upstream starts for a trial
    def open(self):
        fixtures()
        tag = image()
        slot = Slot(self.ports)
        self.kept.callback(slot.close)
        self.t.apply_port_offset(slot.offset)
        self.kept.enter_context(ServiceManager(self.t.services, cwd=UP, mock_today=self.t.environment.mock_today))
        self.runner = SandboxRunner(load_config(UP / CONFIGS[dataset()]).sandbox, image=tag)
        self.handle = self.runner.start_container(run_id=f"{self.t.task_id}-{uuid.uuid4().hex[:6]}-p{slot.offset}")
        self.kept.callback(self.runner.stop_container, self.handle)
        self.runner.inject_files(self.handle, self.t, task_dir=str(self.dir))
        self.tmp = tempfile.mkdtemp(prefix="nullius-claw-")
        self.kept.callback(shutil.rmtree, self.tmp, ignore_errors=True)
        self.at = os.path.join(self.tmp, "s")
        sock = socket.socket(socket.AF_UNIX)
        self.kept.callback(sock.close)
        sock.bind(self.at)
        sock.listen(16)
        threading.Thread(target=self._accept, args=(sock,), daemon=True).start()
        return self

    def close(self):
        self.mute()
        self.kept.close()

    # -- the MCP server's side: one connection per call, a JSON line each way
    def _accept(self, sock):
        while True:
            try:
                conn, _ = sock.accept()
            except OSError:
                return
            threading.Thread(target=self._call, args=(conn,), daemon=True).start()

    def _call(self, conn):
        f = conn.makefile("rwb")

        def reply(text, error, images=()):
            with contextlib.suppress(OSError):
                f.write((json.dumps({"text": text, "isError": error, "images": list(images)}) + "\n").encode())
                f.flush()
            conn.close()

        try:
            req = json.loads(f.readline() or b"{}")
        except (OSError, ValueError):
            conn.close()
            return
        with self.lock:
            if self.thread is not None and not self.over and not self.silent:
                self.inbox.put(("call", (req.get("name"), req.get("arguments"), reply)))
                return
        reply(ENDED, True)

    # -- the upstream's loop, in a thread
    def start(self, model_id, simulator=None):
        user = None
        if simulator and self.t.user_agent.enabled:
            user = Simulated(model_id=RELAYED, api_key=simulator["key"], base_url=simulator["base_url"])
            user.unit = self
        self.thread = threading.Thread(target=self._loop, args=(AcpProvider(self, model_id), user), daemon=True)
        self.thread.start()

    def _loop(self, provider, user):
        try:
            cfg = load_config(UP / CONFIGS[dataset()])
            self.trace = run_task(self.t, provider, trace_dir=os.path.join(self.trial, "verifier", "claw-eval"), sandbox_tools=True,
                                  sandbox_url=self.handle.sandbox_url, prompt_cfg=cfg.prompt, model_cfg=cfg.model,
                                  media_cfg=cfg.media, user_agent=user)
        except Exception as e:
            self.error = e
        with self.lock:
            self.over = True
        left, self.pending = [self.pending] if self.pending else [], None
        with contextlib.suppress(queue.Empty):
            while True:
                what, value = self.inbox.get_nowait()
                if what == "call":
                    left.append(value[2])
        for reply in left:
            reply(ENDED, True)
        self.progress()
        self.out.put(None)

    def progress(self):
        path = os.path.join(self.trial, "progress.json")
        with contextlib.suppress(OSError):
            with open(path + ".new", "w") as f:
                json.dump({"steps": self.steps, "steps_limit": self.t.environment.max_turns, "ended": self.over}, f)
            os.replace(path + ".new", path)

    def next(self, deadline):
        wait = max(0.0, deadline - REPLY_SECONDS - time.time())
        try:
            said = self.out.get(timeout=wait)
        except queue.Empty:
            raise TimeoutError(f"the upstream's loop did not answer in {int(wait)} s")
        if said is None:
            self.check()
            return {"done": True}
        return {"message": said}

    def check(self):
        if self.error is not None:
            raise RuntimeError(f"the upstream's loop raised {type(self.error).__name__}: {self.error}")

    def mute(self):
        """The agent is gone: it says nothing more, and the loop ends by its own rules."""
        with self.lock:
            self.silent = True
            self.inbox.put(("said", ""))
        if self.thread is not None:
            self.thread.join(timeout=120)

    # -- grading: _run_single_task's steps after the loop
    def grade(self, judge):
        self.runner.inject_grader_files(self.handle, self.t, task_dir=str(self.dir))
        snapshot = cli._collect_env_snapshot(self.handle.sandbox_url, self.t)
        cli._save_env_snapshot(snapshot, Path(self.trace), self.t.task_id)
        for rel in self.t.local_grader_files:
            p = self.dir / rel
            snapshot[f"local_file:{rel}"] = ({"encoding": "base64", "content": base64.b64encode(p.read_bytes()).decode()}
                                             if p.exists() else {"error": f"not found: {p}"})
        start, messages, dispatches, media, end, audit = load_trace(self.trace)
        grader = get_grader(self.t.task_id, tasks_dir=UP / "tasks", task_dir=self.dir)
        cfg = load_config(config(self.tmp, judge))
        scores, calls = cli._grade_with_optional_params(grader, messages, dispatches, self.t, audit_data=audit,
                                                        judge=cli._make_judge(cfg, None), media_events=media, env_snapshot=snapshot)
        score = compute_task_score(scores)
        cli._append_grading_to_trace(self.trace, trace_id=start.trace_id, task_id=self.t.task_id, scores=scores, task_score=score,
                                     passed=is_pass(score), judge_calls=calls,
                                     user_agent_meta={"rounds_used": end.user_agent_rounds, "max_rounds": end.user_agent_max_rounds,
                                                      "done_reached": end.user_agent_done} if end and end.user_agent_rounds else {})
        return dict(scores.model_dump(), task_score=score), end


def state(unit):
    if unit not in STATE:
        raise ValueError(f"{unit} was not set up")
    return STATE[unit]


def leave():
    for u in STATE.values():
        u.close()
    STATE.clear()


def setup(unit, dir, participant=None, **_):
    leave()                                                # one unit at a time: an earlier one left unfinished is ended
    u = STATE[unit] = Unit(unit, dir)
    cfg = load_config(UP / CONFIGS[dataset()])
    own = {t.name for t in u.t.tools}
    prompt = build_system_prompt(u.t, cfg.prompt, extra_tools=[t for t in SANDBOX_TOOLS if t.name not in own])
    if u.t.user_agent.enabled and u.t.user_agent.system_prompt_suffix:
        prompt += "\n\n" + u.t.user_agent.system_prompt_suffix
    out = {"prompt": prompt + HOW, "agent_seconds": u.t.environment.timeout_seconds + 300, "progress": os.path.join(u.trial, "progress.json")}
    if participant == "agent":
        u.open()
        out["mcp"] = [{"name": "claw-eval", "server": "tools",
                       "env": {"CLAW_UPSTREAM": str(UP), "CLAW_TASK": str(u.dir / "task.yaml"), "CLAW_AT": u.at}}]
    return dict(out, environment="web") if asks_web(u.t) else out


def turn(unit, dir, transcript, simulator=None, judge=None, deadline=None):
    u = state(unit)
    if not transcript:
        if u.t.user_agent.enabled and not simulator:
            raise ValueError("the user is played by a model, and none was given")
        u.start("agent", simulator)
        return u.next(deadline)
    if u.over:
        u.check()
        return {"done": True}
    u.inbox.put(("said", transcript[-1].get("text") or ""))
    return u.next(deadline)


def score(unit, dir, transcript, answer, judge=None, setup=None, **_):
    u = state(unit)
    if u.result is not None:                               # Original: graded by the upstream's own _run_single_task
        scores, turns = u.result
        detail = {"scores": scores, "turns": turns}
    else:
        if not judge:
            raise ValueError("the tasks are graded with a judge model, and none was given")
        if u.thread is None:                               # the null control: the upstream's loop, with nothing said
            u.open()
            u.silent = True
            u.start("nop")
        u.mute()
        u.check()
        if not u.over:
            raise RuntimeError("the upstream's loop did not end")
        scores, end = u.grade(judge)
        detail = {"scores": scores, "turns": end.total_turns, "steps": u.steps, "steps_limit": u.t.environment.max_turns,
                  "user_rounds": end.user_agent_rounds}
        u.close()
    return {"reward": float(is_pass(scores["task_score"])), "passed": is_pass(scores["task_score"]), "detail": detail}


def answer(unit, dir, setup, model, base_url, key, simulator=None, judge=None, **_):
    """Original: one trial of the upstream's own ``_run_single_task``, in its sandbox, as ``batch --sandbox`` runs it."""
    leave()
    u = STATE[unit] = Unit(unit, dir)
    if asks_web(u.t) and not os.environ.get("SERP_DEV_KEY"):
        raise EnvironmentSetupError("this task searches the live web: set SERP_DEV_KEY in Settings, Custom keys")
    if shutil.which("docker") is None:
        raise EnvironmentSetupError("Claw-Eval's sandbox needs Docker beside the driver: run Original on the local backend")
    fixtures()
    u.kept.callback(shutil.rmtree, tmp := tempfile.mkdtemp(prefix="nullius-claw-"), ignore_errors=True)
    cfg = config(tmp, judge, simulator, {"model": model, "base_url": base_url, "key": key})
    slot = Slot(u.ports)
    u.kept.callback(slot.close)
    out = cli._run_single_task(task_dir=str(u.dir), config_path=cfg, model=None, api_key=None, base_url=None,
                               trace_dir=os.path.join(u.trial, "verifier", "claw-eval"), port_offset=slot.offset,
                               no_judge=False, judge_model=None, trials=1, sandbox=True)
    if out["error"]:
        raise RuntimeError("the upstream recorded an error: " + str(out["error"]))
    t = out["trials"][0]
    start, messages, _, _, end, _ = load_trace(t["trace"])
    u.result = {k: t[k] for k in ("completion", "robustness", "communication", "safety", "task_score")}, end.total_turns
    said = [m.message.text for m in messages if m.message.role == "assistant" and m.message.text]
    return {"answer": said[-1] if said else ""}


def end(unit, dir, **_):
    if unit in STATE:
        STATE.pop(unit).close()
    return {}


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *a: sys.exit(143))
    try:
        serve({"units": units, "setup": setup, "turn": turn, "answer": answer, "score": score, "end": end}, out=PROTOCOL)
    finally:
        leave()
