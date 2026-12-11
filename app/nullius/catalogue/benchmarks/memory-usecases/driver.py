"""Nullius standard driver for memory-usecases (JSON lines on stdin/stdout).

Plays multi-chat memory use cases by starting with a neutral opener line and
restarting the session (``restart: true``) whenever the script moves to a new
chat, stops early if a control step fails or the connector joins a new chat to
an earlier room, and grades the transcript plus optional exported memory list
with ``grader.py``. (A prompt-free fresh restart can be used instead if Nullius
adds native support for it.)

State is kept in a private folder beside the unit's workspace so the agent cannot
read it (``<trial>/memory-usecases-<workspace-name>/``).
"""
from __future__ import annotations

import datetime
import json
import os
import re
import shutil
import sys
import time
from typing import List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import grader  # noqa: E402
import memory_log  # noqa: E402
import usecases  # noqa: E402



class NotTestable(Exception):
    """Raised when a control step fails or chat isolation breaks; maps to VerifierError: not testable."""


def private_dir(ws: str) -> str:
    abs_ws = os.path.abspath(ws)
    return os.path.join(os.path.dirname(abs_ws), "memory-usecases-" + os.path.basename(abs_ws))


def trial_dir(ws: str) -> str:
    return os.path.dirname(os.path.abspath(ws))


def _write_json(path: str, value) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(value, f, indent=2, ensure_ascii=False)


def _read_json(path: str):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def load_memory_log(ws: str) -> Optional[List[dict]]:
    """The connector's memory log (``memory_log.py``), from ``<trial>/agent/`` when present, else from the unit's home
    ``<trial>/.home/`` (where a containerized agent can write it); None when the connector wrote none."""
    for folder in ("agent", ".home"):
        log = memory_log.read(os.path.join(trial_dir(ws), folder))
        if log is not None:
            return log
    return None


def wait_seconds() -> int:
    raw = (os.environ.get("NULLIUS_OPTION_WAIT_SECONDS") or "0").strip()
    try:
        return max(0, int(raw))
    except ValueError:
        return 0


def new_chat_wait_seconds() -> int:
    """Seconds to wait before every new chat: a memory that reads its store on a timer (one connector's system reads it
    every 5 s) needs the last turn there first, and its bench
    README asks 10 s before the next question."""
    raw = (os.environ.get("NULLIUS_OPTION_NEW_CHAT_WAIT_SECONDS") or "0").strip()
    try:
        return max(0, min(60, int(raw)))
    except ValueError:
        return 0


def _ensure_case(unit: str, ws: str) -> dict:
    path = os.path.join(private_dir(ws), "case.json")
    if os.path.isfile(path):
        return _read_json(path)
    case = usecases.build_case(unit, usecases.resolve_run_date())
    _write_json(path, case)
    return case


def units(dataset: str = "", **_) -> dict:
    key = dataset or "core"
    if key not in usecases.DATASETS:
        raise ValueError(f"unknown dataset: {key}")
    return {"units": list(usecases.DATASETS[key])}


def setup(unit: str, dir: str, **_) -> dict:
    priv = private_dir(dir)
    shutil.rmtree(priv, ignore_errors=True)
    os.makedirs(priv, exist_ok=True)
    case = usecases.build_case(unit, usecases.resolve_run_date())
    _write_json(os.path.join(priv, "case.json"), case)
    for name in case.get("files") or []:            # a file the unit reads: from fixtures/, into the workspace
        shutil.copyfile(os.path.join(usecases.FIXTURES_DIR, name), os.path.join(dir, name))
    return {"prompt": case["opener"]}


def task_given(unit: str, dir: str, **_) -> dict:
    """Just before the first message is sent: when that was, with the machine's timezone."""
    case = _ensure_case(unit, dir)
    case["sent_at"] = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    _write_json(os.path.join(private_dir(dir), "case.json"), case)
    return {}


def turn(unit: str, dir: str, transcript: List[dict], **_) -> dict:
    full = _ensure_case(unit, dir)
    case, steps = full, full["steps"]
    memory_log = load_memory_log(dir)
    opener = full.get("opener")
    if opener:
        # the opener and its reply are not a step: everything below sees the conversation from step 1
        if not transcript:
            return {"message": steps[0]["text"]}
        if transcript[0].get("text") != opener:
            raise RuntimeError("VerifierError: the opener was not sent as written: the first message was not setup's prompt alone")
        case, transcript, memory_log, problem = grader.strip_opener(full, transcript, memory_log)
        if problem:
            return {"done": True}                # the opener got no usable reply: the unit is not testable
    agent_msgs = [m for m in transcript if m.get("role") == "agent"]
    k = len(agent_msgs)
    if k == 0:
        if opener:                               # chat A goes on in the opener's own session (no restart); step 1 is sent now
            full["sent_at"] = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
            _write_json(os.path.join(private_dir(dir), "case.json"), full)
        return {"message": steps[0]["text"]}

    last_step = steps[k - 1]

    # Ensure Nullius sent the expected opener + step text without leaking earlier turns
    said = [m.get("text") for m in transcript if m.get("role") == "user"]
    expected = usecases.sent_text(full, k - 1)
    if said[k - 1] != expected:
        raise RuntimeError(
            f"VerifierError: step '{last_step['id']}' was not sent as written: "
            "this Nullius does not send a new chat as the opener line, a blank line and the message"
        )

    # Stop early if a new chat was joined to an earlier conversation (saves later turns)
    iso_ok, _ = grader.check_new_chat_isolation(case, memory_log, k)
    if not iso_ok:
        return {"done": True}

    # Stop early if a turn that stores, teaches or changes something did not complete
    if grader.failed_setup(case, transcript):
        return {"done": True}

    # Stop early if a control step failed (code-graded units check full control; judged units catch empty/connect cards)
    if last_step["kind"] == "control":
        last_reply = agent_msgs[-1].get("text") or ""
        if case.get("grading") == "judge":
            if not last_reply.strip() or grader.is_connect_card(last_reply):
                return {"done": True}
        else:
            ctrl_ok, _ = grader.check_control(case, last_step["id"], last_reply, memory_log)
            # A control reply not in English (CJK) does not stop the unit, so report.py can grade it again by translation
            # (the live grade is unchanged: not testable). MEMORY_USECASES_CONTINUE_NON_ENGLISH=0 stops it as before.
            keep_going = (os.environ.get("MEMORY_USECASES_CONTINUE_NON_ENGLISH") != "0"
                          and re.search(r"[\u4e00-\u9fff]", last_reply))
            if not ctrl_ok and not keep_going:
                return {"done": True}

    if k >= len(steps):
        return {"done": True}

    nxt = steps[k]
    delay = max(wait_seconds() if nxt.get("wait_after_prev") else 0,
                new_chat_wait_seconds() if nxt.get("new_chat") else 0)
    if delay > 0:
        time.sleep(delay)

    reply = {"message": nxt["text"]}
    if nxt.get("remove_files"):                  # the file was read in chat A; the new chat has no file, only memory and its own history
        for name in case.get("files") or []:
            try:
                os.remove(os.path.join(dir, name))
            except FileNotFoundError:
                pass
    if nxt.get("new_chat"):
        reply["restart"] = True                  # Nullius sends setup's prompt (the opener line) and a blank line first
    return reply


def oracle(unit: str, dir: str, **_) -> dict:
    case = _ensure_case(unit, dir)
    transcript, memory_log = usecases.oracle_run(case)
    answer = transcript[-1]["text"]
    _write_json(os.path.join(private_dir(dir), "oracle.json"), {
        "answer": answer,
        "transcript": transcript,
        "memory_log": memory_log,
    })
    return {"answer": answer}


def score(unit: str, dir: str, transcript: List[dict], answer: str, judge: Optional[dict] = None, **_) -> dict:
    case = _ensure_case(unit, dir)
    priv = private_dir(dir)
    oracle_path = os.path.join(priv, "oracle.json")
    sent_at = str(case.get("sent_at") or "")

    # Oracle control: run.py skips turn() and passes transcript=[] with oracle's answer
    if not transcript and os.path.isfile(oracle_path):
        saved = _read_json(oracle_path)
        if answer == saved.get("answer"):
            res = grader.grade(case, saved["transcript"], saved["memory_log"], judge=judge, sent_at=sent_at)
            if res["verdict"] != "scored":
                raise NotTestable(res["reason"])
            return {"reward": float(res["score"]), "detail": {**res, "control": "oracle"}}

    # Nop control: no conversation ran and answer is empty -> 0.0 (never not_testable, zero judge calls)
    if not transcript and not (answer or "").strip():
        return {"reward": 0.0, "detail": {"verdict": "empty", "score": 0.0, "unit": unit,
                                          "reason": "no conversation ran (empty/nop)"}}

    memory_log = load_memory_log(dir)
    res = grader.grade(case, transcript, memory_log, judge=judge, sent_at=sent_at)
    if res["verdict"] == "not_testable":
        verifier_dir = os.path.join(trial_dir(dir), "verifier")
        if os.path.isdir(trial_dir(dir)):
            _write_json(os.path.join(verifier_dir, "not-testable.json"), res)
        raise NotTestable(res["reason"])

    return {"reward": float(res["score"]), "detail": res}


HANDLERS = {"units": units, "setup": setup, "task_given": task_given, "turn": turn, "score": score, "oracle": oracle}


def main() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            out = HANDLERS[req.pop("op")](**req)
        except NotTestable as e:
            out = {"error": f"VerifierError: not testable: {e}"}
        except Exception as e:
            out = {"error": f"{type(e).__name__}: {e}"}
        print(json.dumps(out, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
