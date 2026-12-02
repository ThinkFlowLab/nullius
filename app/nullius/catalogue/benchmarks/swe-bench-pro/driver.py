"""SWE-bench Pro V2's driver for the Nullius standard (JSON lines on stdin and stdout).

Each task is a folder of the upstream at its pinned commit, ``v2/tasks/<instance>``, in Harbor's
layout: ``instruction.md`` (the prompt), ``task.toml`` (its limits), ``environment/Dockerfile``
(``FROM`` the authors' prebuilt image), ``tests/`` (``test.sh``, which writes
``/logs/verifier/reward.txt``) and ``solution/`` (``solve.sh``, which applies the authors'
reference patch).

units    - V2: every task the release's checksum list names; HARD-51: the ids of its list, in
           the list's order
describe - the instruction as the task's text, the first line of its pull request description
           as its title, and its repository (from the instance id) as a category
setup    - the instruction as the prompt, verbatim; the task's own image (``image``: the
           authors' prebuilt image, pulled by the digest its tag had when pinned here,
           ``images.json``, with the memory and CPUs its task.toml asks for); its own agent
           timeout (``agent_seconds``, task.toml's agent.timeout_sec); and its check
           (``verify``): the upstream's capture runs in the agent's container; test.sh runs
           there for the in-place score, then the upstream replay commands apply only the
           captured patch in a fresh container of the same image and limits. test.sh runs
           again there for the authoritative score.
score    - the fresh reward test.sh wrote; the in-place reward is kept in detail.in_place
oracle   - the reference control: ``solution/`` copied to ``/solution`` and ``solve.sh`` run in
           the task's container, as the agent would have worked

The driver never runs docker: the run does each step in the unit's container.
"""
import ast
import json
import os
import re
import sys
import tomllib

HERE = os.path.dirname(os.path.abspath(__file__))
TASKS = "v2/tasks"                       # the release's task folders, in the upstream
HARD51 = "swe-bench-pro-hard51"          # the dataset whose file is an id list; the other's is the checksum list
LOGS = "/logs/verifier"                  # where test.sh writes its reward and its parsed results
CAPTURED = "/logs/agent/model.patch"     # where the protocol's capture writes the agent's diff

# The authors' prebuilt image of each task (task.toml's environment.docker_image,
# ghcr.io/scaleapi/swe-bench_pro-v2:<instance>) with the digest its tag had when pinned here, as
# <name>:<tag>@sha256:<digest>: `cli pins` asks the registry what each tag names now.
with open(os.path.join(HERE, "images.json")) as f:
    IMAGES = json.load(f)

_capture = None


def pull(reference):
    """A pin as ``image.pull`` takes it: by its digest alone. Its tag, the instance id, may hold capitals, which
    the standard's reference does not allow, and the digest names the image without it."""
    name, _, digest = reference.rpartition("@")
    repo, colon, tag = name.rpartition(":")
    return (repo if colon and "/" not in tag else name) + "@" + digest


def capture() -> str:
    """The locked protocol's capture of the agent's diff, as its agents run it once the agent has ended and before
    the verifier: ``_CAPTURE`` of ``v2/tooling/locked_claude_code.py``, read from the upstream's source without
    importing it (the module imports Harbor, which a driver that runs no Harbor does not have)."""
    global _capture
    if _capture is None:
        with open(os.path.join(os.environ["NULLIUS_UPSTREAM"], "v2", "tooling", "locked_claude_code.py")) as f:
            tree = ast.parse(f.read())
        found = [ast.literal_eval(n.value) for n in tree.body
                 if isinstance(n, ast.Assign) and any(getattr(t, "id", "") == "_CAPTURE" for t in n.targets)]
        if len(found) != 1 or not isinstance(found[0], str):
            raise ValueError("v2/tooling/locked_claude_code.py: one _CAPTURE command was expected")
        _capture = found[0]
    return _capture


def replay() -> str:
    """The pinned replay agent's literal commands, without importing its Harbor dependencies."""
    with open(os.path.join(os.environ["NULLIUS_UPSTREAM"], "v2", "tooling", "patch_replay.py")) as f:
        tree = ast.parse(f.read())
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "PatchReplayAgent")
    method = next(n for n in cls.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "run")
    commands = [ast.literal_eval(k.value) for n in ast.walk(method)
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                and isinstance(n.func.value, ast.Name) and n.func.value.id == "environment" and n.func.attr == "exec"
                for k in n.keywords if k.arg == "command"]
    if len(commands) != 2 or not all(isinstance(c, str) for c in commands):
        raise ValueError("patch_replay.py: two literal environment commands were expected")
    return "; ".join(commands)


def task(unit):
    """The task's folder in the upstream and its task.toml."""
    if unit not in IMAGES:
        raise ValueError(f"{unit} is not a task of this benchmark's datasets")
    here = os.path.join(os.environ["NULLIUS_UPSTREAM"], TASKS, unit)
    with open(os.path.join(here, "task.toml"), "rb") as f:
        return here, tomllib.load(f)


def ids(dataset):
    """The dataset's instance ids, from its file: HARD-51's list, one id a line; else the release's checksum
    list (a digest and a path under v2/ a line), every task that has a task.toml."""
    with open(os.environ["NULLIUS_DATASET"]) as f:
        lines = [line.strip() for line in f if line.strip()]
    if dataset == HARD51:
        return lines
    paths = (line.split(None, 1)[1].split("/") for line in lines)
    return sorted(p[1] for p in paths if len(p) == 3 and p[0] == "tasks" and p[2] == "task.toml")


def units(dataset, **_):
    return {"units": ids(dataset)}


def title(text):
    """A task's title for a listing: the first line of its pull request description that says something,
    without its Markdown marks and a leading "Title:" or "Problem statement" (a line that is only that label is
    passed over), up to a heading written on the same line."""
    for line in text.split("<pr_description>", 1)[-1].splitlines():
        line = re.sub(r"^(?:(?:issue\s+)?tit+le|problem\s+statement)\b[\s:*]*", "", line.strip().strip("#*\"' "), flags=re.I)
        line = re.split(r"\s(?:#{2,}|\*\*)\s", line, maxsplit=1)[0].strip("#*\"' ")
        if line:
            return line
    return ""


def describe(dataset, **_):
    out = {}
    for unit in ids(dataset):
        here, _t = task(unit)
        with open(os.path.join(here, "instruction.md")) as f:
            text = f.read()
        repo = re.match(r"instance_(.+?)__(.+)-[0-9a-f]{40}", unit)
        out[unit] = {"title": title(text), "text": text.strip(),
                     "categories": {"repo": "/".join(repo.groups()) if repo else None}}
    return {"units": out}


def setup(unit, dir):
    here, t = task(unit)
    with open(os.path.join(here, "instruction.md")) as f:
        prompt = f.read()
    env, verifier = t.get("environment") or {}, t.get("verifier") or {}
    image = {"pull": pull(IMAGES[unit])}
    if env.get("memory_mb"):
        image["memory_mb"] = env["memory_mb"]
    if env.get("cpus"):
        image["cpus"] = env["cpus"]
    agent = (t.get("agent") or {}).get("timeout_sec")
    check = f"rm -f -- {LOGS}/reward.txt {LOGS}/reward.json; exec bash /tests/test.sh"
    common = {"copy": {f"{TASKS}/{unit}/tests": "/tests"}, "collect": LOGS,
              "seconds": verifier.get("timeout_sec") or 3000,
              "network": verifier.get("network_mode") == "public"}
    # Missing or empty patches apply nothing, exactly as PatchReplayAgent does.
    apply = (f"cp {CAPTURED} {LOGS}/model.patch; "
             f"if [ -s {CAPTURED} ]; then cp {CAPTURED} /tmp/replay.patch; {replay()}; fi; {check}")
    return {"prompt": prompt, "environment": "task", "image": image,
            "env": {"MSWEA_MINI_CONFIG_PATH": "/tmp/nullius-mini-config/mini_toolcall.yaml"},
            "mount": {"v2/tooling/configs": "/tmp/nullius-mini-config"},
            **({"agent_seconds": int(agent)} if agent else {}),
            "verify": {**common, "run": ["bash", "-c", apply],
                       "capture": {"run": ["bash", "-c", capture()], "collect": os.path.dirname(CAPTURED), "seconds": 300},
                       "in_place": {**common, "run": ["bash", "-c", check]}}}



def score(unit, dir, transcript, answer, verified=None):
    if not verified:
        return {"reward": 0.0, "passed": False, "detail": {"why": "the task's check did not run"}}
    detail = {"exit": verified.get("exit"), "timed_out": verified.get("timed_out"),
              "output": (verified.get("output") or "")[-3000:]}
    try:
        with open(os.path.join(verified["dir"], "reward.txt")) as f:
            reward = float(f.read().strip() or 0)
    except (OSError, ValueError):
        detail["why"] = "test.sh wrote no reward"
        reward = 0.0
    if verified.get("timed_out"):
        reward = 0.0
    if verified.get("in_place"):
        detail["in_place"] = score(unit, dir, transcript, answer, verified=verified["in_place"])
    return {"reward": 1.0 if reward >= 1.0 else 0.0, "passed": reward >= 1.0, "detail": detail}


def oracle(unit, dir):
    here, t = task(unit)
    return {"answer": "", "solve": {"copy": {f"{TASKS}/{unit}/solution": "/solution"}, "run": ["bash", "/solution/solve.sh"],
                                    "seconds": (t.get("agent") or {}).get("timeout_sec") or 900}}


HANDLERS = {"units": units, "describe": describe, "setup": setup, "score": score, "oracle": oracle}
for line in sys.stdin:
    try:
        req = json.loads(line)
        out = HANDLERS[req.pop("op")](**req)
    except Exception as e:
        out = {"error": f"{type(e).__name__}: {e}"}
    print(json.dumps(out), flush=True)
