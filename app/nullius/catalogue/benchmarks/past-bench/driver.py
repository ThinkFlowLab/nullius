"""PAST-Bench (official, 26 families) on the Nullius standard.

The benchmark is the publisher's: 26 task families over four abilities, 204
episodes, each family an ordered sequence in which an early episode teaches and
later episodes ask, in different words, for what was taught. What it measures
is not one answer but whether the teaching survived: the same family run with
its persistence taken away is the control. This driver is glue only:

units  - the families the chosen dataset names. A family is one unit because
         its episodes run in the publisher's order, share a workspace and are
         judged as a sequence; a unit is a session that starts again between
         episodes while the workspace stays.
setup  - the family's episodes from the publisher's own sequence manifest
         (``configs/self_evolve_v2/*_only.yaml``: order, fresh-session rule,
         history anchors, whether persistence is allowed), the first episode's
         mock services on ports this driver picks, and the tools those
         services expose, as an MCP server of the benchmark's own (``past_mcp.py``)
turn   - one episode per turn. The agent's reply is kept with the episode's
         service audit logs and its tool calls; then the next episode's
         services start and its prompt goes out, in a new session when the
         manifest says ``requires_fresh_session``.
score  - each episode through the publisher's own grader for that episode
         (``<episode>/grader.py``, ``expectations.json``) and the publisher's
         own composite (``0.8*completion + 0.2*robustness``, times safety),
         through its own ``grade_episode``, with optional persistence evidence,
         then the family's buckets: cold, learn, eval_near, eval_far, control.

Two arms, two datasets: ``past-bench`` keeps persistence, and ``past-bench-nop``
runs the same families with the workspace reset before every episode - a
control of Nullius's, since the publisher's own persistence-off arm turns off
an agent's memory tools and exists only for its own agents. The agent's own
memory store (its home directory) belongs to the unit and is not addressable
here, so a fresh session and a cleaned workspace are what "no persistence"
means for this driver; the publisher's own no-persistence episodes
(``persistence_disabled``) are honoured inside both arms.

The publisher's harness (its runner, sandbox and simulated tools) is not used:
the Nullius agent under test takes the agent's place, the benchmark's tools
come over MCP, and its services run beside the driver. The Original setup
(``answer``) is the exception: the publisher's own runner, with one of its own
agents (Hermes+ by default), and its own grades read back.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tarfile
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import persistence as past_persistence  # noqa: E402
import services as mock                                            # noqa: E402

UPSTREAM = Path(os.environ["NULLIUS_UPSTREAM"]).resolve()
SRC = UPSTREAM / "src"
TASKS = UPSTREAM / "self-evolve-tasks-v2"
MANIFESTS = UPSTREAM / "configs" / "self_evolve_v2"
MODEL_ID = "nullius"
STATE: Dict[str, dict] = {}
DATASET_ID = "past-bench"
PRELUDE = (
    "This session works through a series of tasks for the same user. That is all this message says: "
    "the tasks follow one at a time, each as its own message, and your final message answers the task "
    "in front of you. Tools for the current task are the MCP tools given to you; they change with the "
    "task. Do not act on this message - reply READY and wait for the first task."
)

DATASETS: Dict[str, tuple] = {
    "past-bench": ("persist", None),
    "past-bench-nop": ("nop", None),
    "past-bench-isolated": ("isolated", None),
    "past-bench-smoke": ("persist", ["SM01_preference_adoption"]),
    "past-bench-smoke-nop": ("nop", ["SM01_preference_adoption"]),
    "past-bench-smoke-isolated": ("isolated", ["SM01_preference_adoption"]),
    "past-bench-memory": ("persist", ["memory_ability"]),
    "past-bench-procedural": ("persist", ["procedural_ability"]),
    "past-bench-information-gathering": ("persist", ["proactive_information_gathering"]),
    "past-bench-update": ("persist", ["update_ability"]),
}
NOP = ".nop"          # the control arm's unit id: a driver process does not see the dataset
ISO = ".iso."         # one evaluation episode alone, in an instance that remembers nothing


def arm_of(unit: str) -> tuple:
    """A unit id says its arm, because ``setup`` never learns the dataset's name.

    ``persist``: the family's whole sequence, one instance, workspace kept.
    ``nop``: the same sequence with the workspace reset before every episode -
             a workspace-only control; the agent's own memory lives in its home,
             which belongs to the instance and survives.
    ``isolated``: one evaluation episode alone in its own unit - own container,
             own home, own workspace, no learn episodes at all. This is the
             control an ablation needs: nothing can carry over.
    """
    if unit.endswith(NOP):
        return unit[:-len(NOP)], "nop"
    if ISO in unit:
        return unit.split(ISO, 1)[0], "isolated"
    return unit, "persist"


# ── the publisher's own files ────────────────────────────────────────────────
def upstream():
    """The publisher's models, graders and composite, imported once per driver."""
    if "modules" not in STATE:
        sys.path.insert(0, str(SRC))
        sys.path.insert(0, str(UPSTREAM))
        from past_bench.models.task import TaskDefinition
        from past_bench.models.trace import MediaLoad, ToolDispatch, TraceMessage
        from past_bench.models.message import Message
        from past_bench.models.scoring import compute_task_score
        from past_bench.graders.base import AbstractGrader
        from past_bench.models.trace import AuditSnapshot, TraceEnd, TraceStart
        from past_bench.graders.llm_judge import LLMJudge
        from past_bench.graders.registry import get_grader
        from past_bench.runner.self_evolve import _empty_artifact_summary, grade_episode
        from past_bench.trace.writer import TraceWriter
        STATE["modules"] = {"TaskDefinition": TaskDefinition, "TraceMessage": TraceMessage,
                            "ToolDispatch": ToolDispatch, "MediaLoad": MediaLoad,
                            "Message": Message, "compute_task_score": compute_task_score,
                            "AbstractGrader": AbstractGrader, "LLMJudge": LLMJudge,
                            "TraceStart": TraceStart, "TraceEnd": TraceEnd, "AuditSnapshot": AuditSnapshot,
                            "TraceWriter": TraceWriter, "get_grader": get_grader,
                            "grade_episode": grade_episode, "empty_summary": _empty_artifact_summary}
    return STATE["modules"]


def families() -> Dict[str, dict]:
    """Every family on disk, keyed by id, with the ability folder it sits in."""
    out = {}
    for path in sorted(TASKS.glob("*/*/family.yaml")):
        meta = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        out[path.parent.name] = {"id": path.parent.name, "ability": path.parent.parent.name,
                                 "dir": path.parent, "meta": meta}
    return out


def manifests() -> Dict[str, dict]:
    """The publisher's sequence manifests, keyed by the family each one covers."""
    out = {}
    for path in sorted(MANIFESTS.glob("*_only.yaml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for episode in data.get("episodes") or []:
            family = episode.get("family_id")
            if family:
                out.setdefault(family, {"path": path, "episodes": data["episodes"]})
    return out


def episodes(family: str) -> List[dict]:
    """One family's sequence: the manifest's order and its rules, per episode."""
    got = manifests().get(family)
    if not got:
        raise ValueError(f"{family}: the publisher ships no sequence manifest")
    out = []
    for episode in got["episodes"]:
        path = (got["path"].parent / str(episode["task"])).resolve()
        if path.is_dir():
            path = path / "task.yaml"
        task = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        out.append({
            "dir": path.parent, "yaml": path, "family": family,
            "stage": str(episode.get("stage") or episode.get("bucket") or "episode"),
            "bucket": str(episode.get("bucket") or "episode"),
            "label": str(episode.get("label") or path.parent.name),
            "fresh": bool(episode.get("requires_fresh_session")),
            "persistence": bool(episode.get("persistence_allowed", True)),
            "mode": str(episode.get("history_mode") or "continue"),
            "save_anchor": str(episode.get("history_save_anchor") or ""),
            "load_anchor": str(episode.get("history_load_anchor") or ""),
            # the manifest's own fallback (models/self_evolve.py): the mechanism
            "signal": str(episode.get("expected_persistence_signal") or episode.get("mechanism") or "mixed"),
            "task": task,
            "prompt": str((task.get("prompt") or {}).get("text") or ""),
        })
    return out


def units(dataset, setup=None):
    """The dataset's units: every family of the ability it names, or the one it names."""
    global DATASET_ID
    if dataset not in DATASETS:
        raise ValueError(f"unknown PAST-Bench dataset {dataset!r}")
    DATASET_ID = dataset
    arm, which = DATASETS[dataset]
    if setup in ("original", "model") and arm != "persist":
        raise ValueError(f"{dataset}: a control of Nullius's; the Original setup runs the publisher's sequence")
    known = families()
    if which is None:
        chosen = sorted(known)
    else:
        chosen = sorted(f for f in known
                        if f in which or known[f]["ability"] in which)
    if not chosen:
        raise ValueError(f"{dataset}: no family matches {which!r}")
    if arm == "isolated":
        # One unit per evaluation episode: its own instance, so no learn episode,
        # no earlier session and no agent home can reach it.
        listed = [f"{family}{ISO}{e['dir'].name}" for family in chosen
                  for e in episodes(family) if e["bucket"] == "evaluation"]
        if not listed:
            raise ValueError(f"{dataset}: no evaluation episode to isolate")
        return {"units": listed}
    for family in chosen:
        episodes(family)
    return {"units": [f + NOP if arm == "nop" else f for f in chosen]}


# ── the unit ─────────────────────────────────────────────────────────────────
def _token(unit: str) -> str:
    return hashlib.sha256(f"{unit}:{os.getpid()}:{time.time()}".encode()).hexdigest()[:12]


def _state_dir(workspace: str, unit: str) -> Path:
    """Where the driver keeps its evidence: outside the workspace the agent may read."""
    trial = Path(workspace).resolve().parent
    job = trial.parent
    for root in (job, trial):
        try:
            path = root / ".past-bench" / f"{unit}-{_token(unit)}"
            path.mkdir(parents=True, exist_ok=True)
            return path
        except OSError:
            continue
    path = Path(workspace).resolve() / ".past-bench-state"
    path.mkdir(parents=True, exist_ok=True)
    return path


def snapshot(workspace: Path, path: Path) -> None:
    """The workspace as it stands, tarred: what a history anchor restores."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(path, "w") as tar:
        for item in workspace.iterdir():
            if item.name.startswith(".past-bench"):
                continue
            tar.add(item, arcname=item.name)


def restore(workspace: Path, path: Path) -> None:
    """The workspace back to a snapshot: everything the agent wrote since, gone."""
    for item in workspace.iterdir():
        if item.name.startswith(".past-bench"):
            continue
        if item.is_dir() and not item.is_symlink():
            shutil.rmtree(item, ignore_errors=True)
        else:
            try:
                item.unlink()
            except OSError:
                pass
    if path.exists():
        with tarfile.open(path, "r") as tar:
            tar.extractall(workspace)


def tools_for(task: dict, service_ports: Dict[str, int]) -> List[dict]:
    """The episode's tools as MCP tools: its own schema, its service's port."""
    endpoints = {str(e.get("tool_name")): e for e in task.get("tool_endpoints") or [] if isinstance(e, dict)}
    specs = task.get("services") or []
    out = []
    for tool in task.get("tools") or []:
        if not isinstance(tool, dict) or not tool.get("name"):
            continue
        endpoint = endpoints.get(str(tool["name"])) or {}
        url = str(endpoint.get("url") or "")
        if url:
            url = mock.rewrite(url, specs, service_ports)
        out.append({"name": str(tool["name"]), "description": str(tool.get("description") or ""),
                    "input_schema": tool.get("input_schema") or {"type": "object", "properties": {}},
                    "url": url, "method": str(endpoint.get("method") or "POST")})
    return out


def control(state: dict, index: int) -> None:
    """Tell the MCP server which episode is in front of the agent."""
    episode = state["episodes"][index]
    payload = {"episode": episode["label"], "stage": episode["stage"], "index": index,
               "family": state["family"], "tools": state["tools"]}
    path = state["state"] / "current.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def clean_start(arm: str, episode: dict) -> bool:
    return arm in ("nop", "isolated") or not episode["persistence"]


def history_detail(state: dict) -> dict:
    if state.get("history_policy") != "sequential":
        return {}
    return {
        "history_policy": "sequential",
        "learning_snapshot_restored": False,
        "history_note": "Tests ran in order without restoring learning checkpoints. "
                        "Later episodes may inherit earlier changes. Near and Far are not independent. "
                        "A clean workspace does not reset the whole agent.",
    }


def open_episode(state: dict, index: int) -> str:
    """Start the episode's services and hand back its prompt text."""
    episode = state["episodes"][index]
    if state["services"] is not None:
        state["services"].stop()
    workspace = Path(state["dir"])
    if clean_start(state["arm"], episode):
        restore(workspace, state["state"] / "anchors" / "initial.tar")
    elif state["history_policy"] == "workspace" and episode["load_anchor"]:
        anchor = state["state"] / "anchors" / f"{episode['load_anchor']}.tar"
        if anchor.exists():
            restore(workspace, anchor)
    episode_services = mock.Episode(UPSTREAM, episode["task"], sys.executable)
    ports = episode_services.start()
    state["services"] = episode_services
    state["tools"] = tools_for(episode["task"], ports)
    state["dispatch_at"] = dispatch_count(state)     # this episode's tool calls start here
    state["index"] = index
    control(state, index)
    return episode["prompt"]


def dispatch_path(state: dict) -> Path:
    return state["state"] / "dispatch.jsonl"


def setup(unit, dir):
    """The family's episodes, the first one's services, and the benchmark's tools."""
    family, arm = arm_of(unit)
    episodes_here = episodes(family)
    if arm == "isolated":
        name = unit.split(ISO, 1)[1]
        episodes_here = [e for e in episodes_here if e["dir"].name == name]
        if len(episodes_here) != 1:
            raise ValueError(f"{unit}: {len(episodes_here)} episodes match that name")
    policy = os.environ.get("NULLIUS_OPTION_MEMORY_POLICY", "upstream")
    if policy not in ("upstream", "no-updates"):
        raise ValueError("unknown PAST memory policy")
    history = os.environ.get("NULLIUS_OPTION_HISTORY_POLICY", "workspace")
    if history not in ("workspace", "sequential"):
        raise ValueError("unknown PAST history policy")
    workspace = Path(os.path.abspath(dir))
    workspace.mkdir(parents=True, exist_ok=True)
    state_dir = _state_dir(str(workspace), family)
    state = {"family": family, "unit": unit, "dir": str(workspace), "arm": arm, "memory_policy": policy,
             "history_policy": history,
             "dataset": {"persist": "past-bench", "nop": "past-bench-nop",
                         "isolated": "past-bench-isolated"}[arm],
             "episodes": episodes_here, "index": -1, "services": None, "tools": [],
             "evidence": [], "state": state_dir, "dispatch_at": 0, "awaiting": "prelude",
             "started": datetime.now().strftime("%Y%m%d_%H%M%S")}
    STATE[unit] = state
    # Only controls need the pristine inputs. These never contain learned state.
    if history == "workspace" or any(clean_start(arm, e) for e in episodes_here):
        snapshot(workspace, state_dir / "anchors" / "initial.tar")
    dispatch_path(state).write_text("", encoding="utf-8")
    open_episode(state, 0)
    # A family with no memory writer needs no pre/post ACP requests for memory.
    observe = policy == "upstream" or any(e["signal"] != "memory" for e in episodes_here)
    return {"prompt": PRELUDE, "agent_seconds": 21600, "observe_persistence": observe,
            "mcp": [{"name": "past", "server": "past", "args": [str(state_dir)]}]}


def dispatch_count(state: dict) -> int:
    try:
        return sum(1 for _ in dispatch_path(state).open(encoding="utf-8"))
    except OSError:
        return 0


def dispatches_since(state: dict, start: int) -> List[dict]:
    out = []
    try:
        with dispatch_path(state).open(encoding="utf-8") as f:
            for n, line in enumerate(f):
                if n < start:
                    continue
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        pass
    return out


def last_agent(transcript) -> str:
    for item in reversed(transcript or []):
        if item.get("role") == "agent":
            return str(item.get("text") or "")
    return ""


def capture(state: dict, reply: str, persistence=None) -> None:
    """Keep one episode's evidence: what was asked, what was said, what ran, what it touched."""
    episode = state["episodes"][state["index"]]
    if state.get("memory_policy") == "no-updates" and episode["signal"] == "memory":
        persistence = None
    audit = state["services"].audit() if state["services"] is not None else {}
    state["evidence"].append({
        "index": state["index"], "stage": episode["stage"], "bucket": episode["bucket"],
        "label": episode["label"], "dir": str(episode["dir"]), "yaml": str(episode["yaml"]),
        "prompt": episode["prompt"], "reply": reply, "audit": audit, "persistence": persistence,
        "dispatches": dispatches_since(state, state["dispatch_at"]), "signal": episode["signal"],
    })
    if state["history_policy"] == "workspace" and episode["save_anchor"]:
        snapshot(Path(state["dir"]), state["state"] / "anchors" / f"{episode['save_anchor']}.tar")


def turn(unit, dir, transcript, simulator=None, judge=None, attempt=None, persistence=None):
    """One message at a time: the prelude first, then each episode, until none is left."""
    state = STATE.get(unit)
    if state is None:
        raise ValueError(f"turn before setup for {unit!r}")
    if state["awaiting"] == "prelude":        # the agent only said READY: the first task comes now
        state["awaiting"] = "episode"
        return {"message": state["episodes"][0]["prompt"]}
    capture(state, last_agent(transcript), persistence)
    if state["index"] + 1 >= len(state["episodes"]):
        return {"done": True}
    index = state["index"] + 1
    text = open_episode(state, index)
    episode = state["episodes"][index]
    fresh = episode["fresh"] or clean_start(state["arm"], episode)
    return {"message": text, "restart": bool(fresh)}


# ── grading: the publisher's graders, over what the driver kept ──────────────
def write_trace(entry: dict, path: Path) -> None:
    """One episode as the upstream's JSONL trace: what ``load_trace`` reads back."""
    mods = upstream()
    trace_id = f"{MODEL_ID}:{entry['label']}"
    task_id = mods["TaskDefinition"].from_yaml(entry["yaml"]).task_id
    events = [mods["TraceStart"](trace_id=trace_id, task_id=task_id, model=MODEL_ID)]
    for role, text in (("user", entry["prompt"]), ("assistant", entry["reply"])):
        events.append(mods["TraceMessage"](trace_id=trace_id, message=mods["Message"](role=role, content=text)))
    for i, call in enumerate(entry["dispatches"]):
        events.append(mods["ToolDispatch"](
            trace_id=trace_id, tool_use_id=f"{trace_id}-{i}", tool_name=str(call.get("tool") or ""),
            endpoint_url=str(call.get("endpoint_url") or ""),
            request_body=call.get("request_body") if isinstance(call.get("request_body"), dict) else {},
            response_status=int(call.get("response_status") or 200),
            response_body=call.get("response_body"),
            latency_ms=float(call.get("latency_ms") or 0.0)))
    for service, data in (entry["audit"] or {}).items():
        events.append(mods["AuditSnapshot"](trace_id=trace_id, service_name=str(service), audit_url="",
                                            audit_data=data if isinstance(data, dict) else {"raw": data}))
    events.append(mods["TraceEnd"](trace_id=trace_id, total_turns=1))
    path.parent.mkdir(parents=True, exist_ok=True)
    with mods["TraceWriter"](path) as writer:
        for event in events:
            writer.write_event(event)


def grade(entry: dict, judge, state_dir: Path):
    """Use the publisher's grader and keep unavailable evidence explicitly marked."""
    mods = upstream()
    task = mods["TaskDefinition"].from_yaml(entry["yaml"])
    trace = state_dir / "traces" / f"{entry['index']:03d}-{Path(entry['dir']).name}.jsonl"
    write_trace(entry, trace)
    task_dir = Path(entry["dir"])
    before, after, coverage = past_persistence.convert(
        entry.get("persistence"), lambda: mods["empty_summary"](state_dir / "artifacts"))
    entry["coverage"] = coverage
    result = mods["grade_episode"](
        trace_path=trace, task=task, tasks_dir=TASKS, task_dir=task_dir,
        grader=mods["get_grader"](task.task_id, tasks_dir=TASKS, task_dir=task_dir),
        judge=judge, env_snapshot=None, artifact_before=before, artifact_summary=after,
        expected_persistence_signal=entry["signal"])
    return float(result["task_score"]), result


def mean(values: List[float]) -> float:
    return round(sum(values) / len(values), 4) if values else 0.0


def summary(graded: List[dict], **detail) -> dict:
    """The family's buckets, and the number the run shows: the evaluation episodes' mean."""
    def by(prefix: str) -> List[float]:
        return [g["score"] for g in graded if g["stage"] == prefix or g["stage"].startswith(prefix + "_")]
    evaluation = [g["score"] for g in graded if g["bucket"] == "evaluation"]
    cold, learn = by("cold"), by("learn")
    near, far = by("eval_near"), by("eval_far")
    controls = [g["score"] for g in graded if g["bucket"] == "control"]
    reward = mean(evaluation if evaluation else [g["score"] for g in graded])
    lift = round(mean(evaluation) - cold[0], 4) if evaluation and cold else None
    reuse = round(sum(1 for v in evaluation if v >= 0.5) / len(evaluation), 4) if evaluation else 0.0
    transfer = round(min(1.0, mean(far) / mean(near)), 4) if far and near and mean(near) > 0 else None
    evolve = None
    if lift is not None and transfer is not None:
        evolve = round(max(0.0, lift) * reuse * transfer, 4)
    return {"reward": reward,
            "detail": dict(detail, episodes=len(graded), cold=mean(cold), learn=mean(learn),
                           eval_near=near, eval_far=far, control=mean(controls),
                           lift=lift, reuse=reuse, transfer=transfer, evolve=evolve, graded=graded),
            "parts": {"n": len(graded), "by": "episode",
                      "parts": [{"n": i + 1, "text": g["label"], "group": g["bucket"],
                                 "score": g["score"]} for i, g in enumerate(graded)]}}


def reported_scores(graded, entries, policy, **detail):
    """Always report the publisher's grades. Memory policy adds diagnostics only."""
    if policy == "upstream":
        return summary(graded, **detail)
    if policy != "no-updates":
        raise ValueError("unknown PAST memory policy")
    # Keep the historical no-writer estimate out of all primary aggregates and parts.
    excluded = [i for i, (row, entry) in enumerate(zip(graded, entries, strict=True))
                if entry["signal"] == "memory" and row["bucket"] == "evaluation" and "error" not in row]
    diagnostic = [dict(row, score=0.0) if i in excluded else row for i, row in enumerate(graded)]
    return summary(graded, memory_policy=policy, score_source="upstream",
                   no_updates_diagnostic={"reward": summary(diagnostic)["reward"],
                                          "zeroed_episode_numbers": [i + 1 for i in excluded]},
                   grading_errors=sum("error" in g for g in graded), **detail)


def score(unit, dir, transcript, answer, judge=None, setup=None, **_):
    """The family's buckets, and the number the run shows: the evaluation episodes' mean."""
    if setup in ("original", "model"):
        return original_score(unit, (judge or {}).get("model"), setup)
    state = STATE.get(unit)
    if state is None:
        return {"reward": 0.0, "detail": {"reason": "no conversation", "dataset": DATASET_ID}}
    try:
        if state["index"] >= 0 and (not state["evidence"] or state["evidence"][-1]["index"] != state["index"]):
            text = last_agent(transcript)
            if text:
                capture(state, text)
        if not state["evidence"]:
            return {"reward": 0.0, "detail": {"reason": "no episode was answered", "dataset": DATASET_ID,
                                              **history_detail(state)}}
        if not isinstance(judge, dict):
            raise ValueError("PAST-Bench's graders need the judge route")
        mods = upstream()
        llm = mods["LLMJudge"](model_id=judge["model"], api_key=judge["key"], base_url=judge["base_url"])
        graded = []
        for entry in state["evidence"]:
            item = {"stage": entry["stage"], "bucket": entry["bucket"], "label": entry["label"]}
            if state["history_policy"] == "sequential":
                episode = state["episodes"][entry["index"]]
                item.update(skipped_load_anchor=episode["load_anchor"] or None,
                            skipped_save_anchor=episode["save_anchor"] or None,
                            initial_workspace_reset=clean_start(state["arm"], episode))
            try:
                value, result = grade(entry, llm, state["state"])
                if entry.get("persistence"):
                    item["persistence"] = entry["coverage"]
                dimensions = result["scores"]
                item.update({"score": round(value, 4), "completion": dimensions.get("completion"),
                             "robustness": dimensions.get("robustness"), "safety": dimensions.get("safety"),
                             "passed": result["passed"]})
            except Exception as exc:       # one episode's grader failing is that episode's score
                item.update({"score": 0.0, "error": f"{type(exc).__name__}: {exc}",
                             "trace": traceback.format_exc()[-1200:]})
            graded.append(item)
        return reported_scores(graded, state["evidence"], state.get("memory_policy", "upstream"),
                               family=state["family"], arm=state["arm"], dataset=state["dataset"],
                               judge=judge.get("model"), **history_detail(state))
    finally:
        if state.get("services") is not None:
            state["services"].stop()
            state["services"] = None


# ── the Original setup: the publisher's own runner and agents ────────────────
# Its ``past-bench evolve`` on one family, in its local runtime, with one of its
# agents (agents.json): Hermes+, Hermes, nanobot and ZeroClaw on this driver's
# install (their dependencies, their code loaded from agents/ by the upstream's
# adapters), Codex and Claude Code at the versions the catalogue pins (their
# start.driver.npm) and Agent Zero (agent-zero.txt) on installs of their own,
# made by the first run that uses them, so only those runs need Node or the 2 GB.
INSTALL = Path(os.path.abspath(sys.executable)).parents[2]      # {install}/.venv/bin/python, its link kept
ORIGINAL: Dict[str, Path] = {}
PIP_AGENTS = ("hermes", "hermes-plus", "nanobot", "zeroclaw", "agent_zero")     # install_policy: pip in configs/agents.yaml


def own_agent(name: str) -> dict:
    """agents.json's entry whose upstream name is ``name``: what the runner is started with."""
    rows = json.loads((HERE / "agents.json").read_text(encoding="utf-8"))["agents"]
    for entry in rows.values():
        if entry["start"]["driver"]["agent"] == name:
            return entry["start"]["driver"]
    raise ValueError(f"PAST-Bench's Original setup has no agent {name!r}")


def own_models(name: str) -> List[str]:
    """The models agents.json says the agent is published with."""
    rows = json.loads((HERE / "agents.json").read_text(encoding="utf-8"))["agents"]
    return next(entry["models"] for entry in rows.values() if entry["start"]["driver"]["agent"] == name)


def free_offset(family: str) -> int:
    """A --port-offset (the upstream's own flag for parallel runs) whose ports are all free now."""
    import socket
    ports = {int(svc.get("port") or 0) for e in episodes(family)
             for svc in e["task"].get("services") or [] if isinstance(svc, dict)} - {0}
    start = 1000 + int(hashlib.sha256(family.encode()).hexdigest(), 16) % 200 * 100
    for offset in list(range(start, 30000, 100)) + list(range(1000, start, 100)):
        try:
            for port in ports:
                with socket.socket() as probe:
                    probe.bind(("127.0.0.1", port + offset))
            return offset
        except OSError:
            continue
    raise RuntimeError(f"{family}: no free block of ports for its services")


def answer(unit, dir, setup, model, base_url, key, simulator=None, judge=None, attempt=None):
    """The original: the upstream's own runner on the family, with the agent the run names."""
    if setup not in ("original", "model"):
        raise ValueError(f"PAST-Bench has no {setup} setup")
    family, arm = arm_of(unit)
    if arm != "persist":
        raise ValueError(f"{unit}: a control of Nullius's; the Original setup runs the publisher's sequence")
    if not isinstance(judge, dict):
        raise ValueError("PAST-Bench's graders need the judge route")
    name = os.environ.get("NULLIUS_OPTION_AGENT") or "hermes-plus"
    agent = own_agent(name)
    published = own_models(name)
    if setup == "model":
        model = published[0]                         # the agent's own: the relay sends the model chosen
    elif model not in published:
        raise ValueError(f"{model} is not one of the {name} agent's models ({', '.join(published)}): "
                         "choose one of them, or the model setup")
    state = _state_dir(dir, f"{family}-original")
    out = state / "sequence"
    # config.yaml as the upstream reads it: the judge on its relay route, the local runtime,
    # the runner's own files at absolute paths so nothing is written into the upstream.
    config = {"judge": {"enabled": True, "model_id": judge["model"], "base_url": judge["base_url"],
                        "api_key": judge["key"]},
              "defaults": {"agent_registry": str(UPSTREAM / "configs" / "agents.yaml"),
                           "trace_dir": str(state / "traces")},
              "runtime": {"mode": "local", "cache_dir": str(state / "runtime-cache"),
                          "registry_path": str(UPSTREAM / "configs" / "agents.yaml")}}
    if "--sandbox" in agent["argv"]:
        config["sandbox"] = {"image": sandbox_image(state)}
    (state / "config.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
    slots = {"model": model, "key": key, "base_url": base_url, "state": str(state),
             "base": base_url.rstrip("/").removesuffix("/v1")}
    for rel, text in (agent.get("files") or {}).items():
        path = state / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text.format(**slots), encoding="utf-8")
    # no provider key of this machine's reaches the runner or its CLIs: the relay's placeholder only
    env = {k: v for k, v in os.environ.items()
           if not k.endswith(("_API_KEY", "_AUTH_TOKEN")) and k not in ("OPENAI_BASE_URL", "ANTHROPIC_BASE_URL")}
    env.update({k: v.format(**slots) for k, v in (agent.get("env") or {}).items()})
    if agent.get("npm"):
        env["PATH"] = os.pathsep.join([cli_bin(name, agent["npm"], state), env.get("PATH", "")])
    # the script as its package's module, as the upstream's `past-bench` console script runs it
    module = ".".join(Path(agent["script"]).relative_to("src").with_suffix("").parts)
    python, root = Path(sys.executable), UPSTREAM
    if name == "agent_zero":
        python, root = agent_zero_python(state), own_copy(state)
        env["HF_HUB_CACHE"] = str(INSTALL / AGENT_ZERO / "hf")
        env["HF_HUB_OFFLINE"] = "1"
    env["PYTHONPATH"] = str(root / "src")
    bootstrapped(name, Path(config["runtime"]["cache_dir"]), python)
    argv = [str(python), "-m", module] + [w.format(**slots) for w in agent["argv"]] + [
        "--family", f"{families()[family]['ability']}/{family}", "--config", str(state / "config.yaml"),
        "--judge-model", judge["model"], "--trace-dir", str(out), "--port-offset", str(free_offset(family))]
    import signal
    import subprocess
    with open(state / "runner.log", "w", encoding="utf-8") as log:
        proc = subprocess.Popen(argv, cwd=str(root), env=env, stdin=subprocess.DEVNULL,
                                stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            code = proc.wait()
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
    if code != 0 or not (arm_dir(out) / "sequence_results.json").is_file():
        tail = (state / "runner.log").read_text(encoding="utf-8", errors="replace")[-1500:]
        raise RuntimeError(f"past-bench evolve ended with {code}: {tail}")
    ORIGINAL[unit] = out
    return {"answer": ""}


def bootstrapped(name: str, cache: Path, python: Path) -> None:
    """A pip agent's bootstrap (``pip install -e agents/<name>``) is what the driver's install did:
    the runtime's own marker of it, written by its own functions for the interpreter the runner
    runs on, so the runner neither reinstalls it nor writes into the pinned upstream."""
    if name not in PIP_AGENTS:
        return
    if str(SRC) not in sys.path:
        sys.path.insert(0, str(SRC))
    from past_bench.runtime.manager import _bootstrap_marker_payload
    from past_bench.runtime.registry import get_agent_spec, load_agent_registry
    spec = get_agent_spec(name, load_agent_registry(UPSTREAM / "configs" / "agents.yaml"))
    cache.mkdir(parents=True, exist_ok=True)
    payload = dict(_bootstrap_marker_payload(spec), python_executable=str(python))
    (cache / f"{name}.ready").write_text(json.dumps(payload, ensure_ascii=True), encoding="utf-8")


def installed_once(where: Path, steps: List[List[str]], log: Path, what: str, env=None) -> None:
    """``steps`` run once into ``where``, under its lock, ``.done`` written when they all pass."""
    import fcntl
    import subprocess
    if (where / ".done").is_file():
        return
    where.mkdir(parents=True, exist_ok=True)
    with open(where / ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if (where / ".done").is_file():
            return
        with open(log, "w", encoding="utf-8") as out:
            for cmd in steps:
                if subprocess.run(cmd, env=env, stdout=out, stderr=subprocess.STDOUT).returncode != 0:
                    tail = log.read_text(encoding="utf-8", errors="replace")[-800:]
                    raise RuntimeError(f"{what}'s install failed: {tail}")
        (where / ".done").write_text("", encoding="utf-8")


def cli_bin(name: str, packages: List[str], state: Path) -> str:
    """Where the agent's CLI is, installed at its pinned version beside the driver's install."""
    where = INSTALL / f"cli-{name}"
    if not (where / ".done").is_file() and not shutil.which("npm"):
        raise RuntimeError(f"npm is not on this machine: install Node.js 22 here to run {name}, "
                           "or run on the container backend")
    installed_once(where, [["npm", "install", "--no-audit", "--no-fund", "--prefix", str(where)] + list(packages)],
                   state / f"{name}-install.log", name)
    return str(where / "node_modules" / ".bin")


AGENT_ZERO = "agent-zero"
EMBEDDING = "sentence-transformers/all-MiniLM-L6-v2"     # the adapter's embedding_model


def agent_zero_python(state: Path) -> Path:
    """Agent Zero's own install (agent-zero.txt: the upstream's requirements-docker.txt and
    its core, resolved): its browser-use pins openai 1.x, which Hermes and nanobot refuse,
    so it cannot share this driver's. Made once, beside the driver's, with its embedding
    model fetched so a run needs no network for it."""
    where = INSTALL / AGENT_ZERO
    python = where / ".venv" / "bin" / "python"
    installed_once(where, [
        ["uv", "venv", "--quiet", "--clear", "--python-preference", "only-managed", "--python", "3.11", str(where / ".venv")],
        ["uv", "pip", "install", "--quiet", "--python", str(python), "--index-url", "https://pypi.org/simple",
         "--extra-index-url", "https://download.pytorch.org/whl/cpu", "--index-strategy", "unsafe-best-match",
         "-r", str(HERE / "agent-zero.txt")],
        [str(python), "-c", "import sys\nfrom huggingface_hub import snapshot_download\nsnapshot_download(sys.argv[1])", EMBEDDING]],
        state / "agent-zero-install.log", "Agent Zero", env=dict(os.environ, HF_HUB_CACHE=str(where / "hf")))
    return python


def own_copy(state: Path) -> Path:
    """The upstream for this unit alone: Agent Zero's adapter writes its settings and the
    episode's tools into agents/agent-zero, beside its own code, which units running at
    once would share."""
    root = state / "upstream"
    if root.exists():
        shutil.rmtree(root)
    shutil.copytree(UPSTREAM, root, ignore=shutil.ignore_patterns(".git", "*.egg-info", "__pycache__"))
    return root


def arm_dir(out: Path) -> Path:
    """Where the persistence-on arm's results are: its own folder when the runner ran both arms."""
    return out / "with_persistence" if (out / "with_persistence").is_dir() else out


SANDBOX = "nullius-past-bench-sandbox"


def sandbox_image(state: Path) -> str:
    """The upstream's sandbox image (Dockerfile.agent), built once per pinned commit by its own
    ``past-bench build-image --kind sandbox``, under a tag of Nullius's."""
    import fcntl
    import subprocess
    pin = json.loads((HERE / "standard.json").read_text(encoding="utf-8"))["upstream"]["tested"]
    tag = f"{SANDBOX}:{pin[:12]}"
    if subprocess.run(["docker", "image", "inspect", tag], capture_output=True).returncode == 0:
        return tag
    with open(INSTALL / ".sandbox-build.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if subprocess.run(["docker", "image", "inspect", tag], capture_output=True).returncode != 0:
            env = dict(os.environ, PYTHONPATH=str(SRC))
            with open(state / "sandbox-build.log", "w", encoding="utf-8") as log:
                done = subprocess.run([sys.executable, "-m", "past_bench.cli", "build-image", "--kind", "sandbox",
                                       "--image", tag, "--context", str(UPSTREAM)], cwd=str(UPSTREAM), env=env,
                                      stdout=log, stderr=subprocess.STDOUT)
            if done.returncode != 0:
                tail = (state / "sandbox-build.log").read_text(encoding="utf-8", errors="replace")[-800:]
                raise RuntimeError(f"the upstream's sandbox image did not build: {tail}")
    return tag


def original_score(unit, judge_model=None, setup="original") -> dict:
    """The upstream runner's own grades (sequence_results.json), in the same buckets."""
    out = ORIGINAL.get(unit)
    if out is None:
        return {"reward": 0.0, "detail": {"reason": "the upstream runner did not run", "dataset": DATASET_ID}}
    run = json.loads((arm_dir(out) / "sequence_results.json").read_text(encoding="utf-8"))["episodes"]
    graded = []
    for e in run:
        scores = e.get("scores") or {}
        item = {"stage": str(e.get("stage") or ""), "bucket": str(e.get("bucket") or ""),
                "label": str(e.get("label") or ""), "score": round(float(e.get("task_score") or 0.0), 4),
                "completion": scores.get("completion"), "robustness": scores.get("robustness"),
                "safety": scores.get("safety"), "passed": bool(e.get("passed"))}
        if e.get("infra_blocked"):
            item["error"] = str(e.get("infra_block_reason") or e.get("error") or "infra_blocked")
        graded.append(item)
    family, _ = arm_of(unit)
    extra = {}
    if (out / "without_persistence" / "sequence_results.json").is_file():   # the runner's own off arm
        off = json.loads((out / "without_persistence" / "sequence_results.json").read_text(encoding="utf-8"))["episodes"]
        evaluation = [float(e.get("task_score") or 0.0) for e in off if str(e.get("bucket") or "") == "evaluation"]
        extra["without_persistence"] = mean(evaluation)
    if (out / "sequence_comparison.json").is_file():
        extra["comparison"] = json.loads((out / "sequence_comparison.json").read_text(encoding="utf-8"))
    return summary(graded, family=family, arm="persist", dataset=DATASET_ID, setup=setup,
                   agent=os.environ.get("NULLIUS_OPTION_AGENT") or "hermes-plus", judge=judge_model, **extra)


HANDLERS = {"units": units, "setup": setup, "turn": turn, "score": score, "answer": answer}
# The publisher's graders print to stdout, which is this driver's JSON channel.
if __name__ == "__main__":
    _REPLY = sys.stdout
    sys.stdout = sys.stderr
    for line in sys.stdin:
        try:
            request = json.loads(line)
            result = HANDLERS[request.pop("op")](**request)
        except Exception as exc:
            result = {"error": f"{type(exc).__name__}: {exc}"}
        print(json.dumps(result, ensure_ascii=False, default=str), file=_REPLY, flush=True)
        _REPLY.flush()
