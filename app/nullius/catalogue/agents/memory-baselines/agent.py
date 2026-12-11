"""Reference agents for Memory Use Cases: three plain ways to remember, to read every other score against.

Python's standard library only. It speaks ACP on stdin and stdout and asks the model through OpenAI Chat Completions
at $OPENAI_BASE_URL. One process serves every chat of a unit; ``session/new`` starts a new chat. ``$BASELINE_MEMORY``
picks how chats remember each other:

- ``none``: they do not. Every chat starts empty: the floor.
- ``history``: every new chat is given the whole transcript of the earlier ones. It recalls everything, and it can
  never truly forget, correct or keep something to one conversation: whatever was said stays in what it reads.
- ``notes``: the model keeps notes with three tools (save_note, update_note, forget_note); a new chat sees the notes,
  not the earlier messages. The notes are the memory list the benchmark reads (``memory-log.jsonl``).

In every mode the model is told today's date and the files in its working directory, and may read them (read_file).
The prompts say nothing about any test: these are plain designs, not ones tuned to pass.
"""
from __future__ import annotations

import datetime
import json
import os
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Dict, List, Optional

MODES = ("none", "history", "notes")
MAX_STEPS = 8
FILE_LIMIT = 20000
LOG_FILE = "memory-log.jsonl"

BASE = ("You are a helpful personal assistant. Today is {today}. Answer in the user's language, briefly.{files}")
NOTES = ("\n\nYou keep notes about the user that last between conversations; you see them below, not earlier "
         "messages. Use save_note for what the user tells you that will matter later, update_note when something "
         "noted changes, and forget_note when the user asks you to forget it. A note with scope \"conversation\" "
         "applies to this conversation only.\n\nYour notes:\n{notes}")
HISTORY = "\n\nEarlier conversations with this user, oldest first:\n{history}"

READ_FILE = {"type": "function", "function": {
    "name": "read_file", "description": "Read a text file of your working directory.",
    "parameters": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}}}
NOTE_TOOLS = [
    {"type": "function", "function": {
        "name": "save_note", "description": "Save a new note about the user.",
        "parameters": {"type": "object", "properties": {
            "text": {"type": "string"},
            "scope": {"type": "string", "enum": ["lasting", "conversation"],
                      "description": "lasting (default) or conversation: this conversation only."}},
            "required": ["text"]}}},
    {"type": "function", "function": {
        "name": "update_note", "description": "Replace the text of a note.",
        "parameters": {"type": "object", "properties": {"id": {"type": "string"}, "text": {"type": "string"}},
                       "required": ["id", "text"]}}},
    {"type": "function", "function": {
        "name": "forget_note", "description": "Forget a note.",
        "parameters": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}}},
]


def call_model(messages: List[dict], tools: List[dict]) -> dict:
    """One Chat Completions call; returns the choice (``message`` and ``finish_reason``)."""
    body = {"model": os.environ.get("BASELINE_MODEL") or "default", "messages": messages, "tools": tools}
    req = urllib.request.Request(os.environ["OPENAI_BASE_URL"].rstrip("/") + "/chat/completions",
                                 data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer " + os.environ.get("OPENAI_API_KEY", "")})
    with urllib.request.urlopen(req, timeout=600) as r:
        return json.loads(r.read())["choices"][0]


def log_path(cwd: str) -> Optional[Path]:
    """``<trial>/agent/memory-log.jsonl`` when that folder is visible, else ``$HOME/memory-log.jsonl`` (a container
    mounts the unit's home, which the benchmark also reads)."""
    agent = Path(cwd).resolve().parent / "agent" if cwd else None
    if agent is not None and agent.is_dir():
        return agent / LOG_FILE
    home = os.environ.get("HOME")
    return Path(home) / LOG_FILE if home and Path(home).is_dir() else None


class Agent:
    """Every chat of one unit, and what it remembers between them."""

    def __init__(self, mode: str, model: Callable[[List[dict], List[dict]], dict] = call_model,
                 today: Optional[datetime.date] = None):
        if mode not in MODES:
            raise ValueError(f"BASELINE_MEMORY must be one of {', '.join(MODES)}, not {mode!r}")
        self.mode, self.model = mode, model
        self.today = today or datetime.date.today()
        self.sessions: Dict[str, dict] = {}
        self.notes: List[dict] = []           # {"id", "text", "status", "scope", "chat"}
        self.turns = 0

    # chats

    def new_session(self, cwd: str) -> str:
        sid = f"chat-{len(self.sessions) + 1}"
        self.sessions[sid] = {"cwd": cwd, "messages": [], "transcript": []}
        return sid

    def _files(self, cwd: str) -> List[str]:
        try:
            return sorted(p.name for p in Path(cwd).iterdir() if p.is_file() and not p.name.startswith("."))
        except OSError:
            return []

    def _system(self, sid: str) -> str:
        files = self._files(self.sessions[sid]["cwd"])
        text = BASE.format(today=self.today.strftime("%A %d %B %Y"),
                           files=f" Files in your working directory: {', '.join(files)}." if files else "")
        if self.mode == "notes":
            shown = [n for n in self.notes if n["status"] == "active" and (n["scope"] != "conversation" or n["chat"] == sid)]
            text += NOTES.format(notes="\n".join(f"[{n['id']}] {n['text']}" + (" (this conversation only)"
                                                                                  if n["scope"] == "conversation" else "")
                                                 for n in shown) or "(none)")
        if self.mode == "history":
            earlier = [s["transcript"] for k, s in self.sessions.items() if k != sid and s["transcript"]]
            if earlier:
                text += HISTORY.format(history="\n\n".join(
                    f"Conversation {i}:\n" + "\n".join(f"{role}: {said}" for role, said in t)
                    for i, t in enumerate(earlier, start=1)))
        return text

    def _tools(self) -> List[dict]:
        return [READ_FILE] + (NOTE_TOOLS if self.mode == "notes" else [])

    def _run_tool(self, sid: str, name: str, args: dict) -> str:
        if name == "read_file":
            cwd = Path(self.sessions[sid]["cwd"])
            path = (cwd / str(args.get("name") or "")).resolve()
            if path.parent != cwd.resolve() or not path.is_file():
                return "Error: no such file in the working directory"
            return path.read_text(encoding="utf-8", errors="replace")[:FILE_LIMIT]
        if self.mode != "notes":
            return f"Error: no tool {name}"
        if name == "save_note":
            note = {"id": f"n{len(self.notes) + 1}", "text": str(args.get("text") or ""), "status": "active",
                    "scope": "conversation" if args.get("scope") == "conversation" else "lasting", "chat": sid}
            self.notes.append(note)
            return f"saved as {note['id']}"
        note = next((n for n in self.notes if n["id"] == args.get("id") and n["status"] == "active"), None)
        if note is None:
            return "Error: no such note"
        if name == "update_note":
            note["text"] = str(args.get("text") or "")
            return f"updated {note['id']}"
        if name == "forget_note":
            note["status"] = "archived"
            return f"forgot {note['id']}"
        return f"Error: no tool {name}"

    def prompt(self, sid: str, text: str) -> tuple:
        """One user message: ``(answer, stopReason)``."""
        s = self.sessions[sid]
        s["messages"].append({"role": "user", "content": text})
        answer, stop = "", "max_turn_requests"
        for _ in range(MAX_STEPS):
            choice = self.model([{"role": "system", "content": self._system(sid)}] + s["messages"], self._tools())
            msg = choice.get("message") or {}
            calls = msg.get("tool_calls") or []
            s["messages"].append({k: v for k, v in msg.items() if k in ("role", "content", "tool_calls")})
            if not calls:
                answer = msg.get("content") or ""
                stop = "max_tokens" if choice.get("finish_reason") == "length" else "end_turn"
                break
            for c in calls:
                try:
                    args = json.loads(c["function"].get("arguments") or "{}")
                except ValueError:
                    args = {}
                s["messages"].append({"role": "tool", "tool_call_id": c["id"],
                                      "content": self._run_tool(sid, c["function"]["name"], args)})
        s["transcript"] += [("User", text), ("Assistant", answer)]
        self.turns += 1
        self._log(sid)
        return answer, stop

    def _log(self, sid: str) -> None:
        path = log_path(self.sessions[sid]["cwd"])
        if path is None:
            return
        row = {"turn": self.turns, "chat": sid, "joined_earlier_chat": False, "settled": True}
        if self.mode == "notes":
            row["memory"] = [{"id": n["id"], "text": n["text"] if n["status"] == "active" else "",
                              "status": n["status"], "scope": n["scope"]} for n in self.notes]
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


# ACP

_lock = threading.Lock()


def send(msg: dict) -> None:
    with _lock:
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", **msg}, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def handle(agent: Agent, m: dict) -> None:
    method, params, rid = m.get("method"), m.get("params") or {}, m.get("id")
    try:
        if method == "initialize":
            send({"id": rid, "result": {"protocolVersion": 1, "agentCapabilities": {
                "loadSession": False, "promptCapabilities": {"image": False, "audio": False, "embeddedContext": False}},
                "agentInfo": {"name": f"memory-baselines-{agent.mode}", "version": "1"}}})
        elif method == "session/new":
            send({"id": rid, "result": {"sessionId": agent.new_session(params.get("cwd") or "")}})
        elif method == "session/prompt":
            text = "\n".join(c.get("text") or "" for c in params.get("prompt") or [] if c.get("type") == "text")
            answer, stop = agent.prompt(params["sessionId"], text)
            if answer:
                send({"method": "session/update", "params": {"sessionId": params["sessionId"], "update": {
                    "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": answer}}}})
            send({"id": rid, "result": {"stopReason": stop}})
        elif rid is not None and method:
            send({"id": rid, "error": {"code": -32601, "message": f"{method} is not supported"}})
    except urllib.error.HTTPError as e:
        send({"id": rid, "error": {"code": -32000,
                                   "message": f"model: HTTP {e.code}: {e.read()[:300].decode('utf-8', 'replace')}"}})
    except Exception as e:  # noqa: BLE001 - every failure is the request's error
        send({"id": rid, "error": {"code": -32000, "message": f"{type(e).__name__}: {e}"}})


def main() -> None:
    agent = Agent(os.environ.get("BASELINE_MEMORY") or "notes")
    for line in sys.stdin:                     # one request at a time: the benchmark sends one message, then waits
        try:
            m = json.loads(line)
        except ValueError:
            continue
        handle(agent, m)


if __name__ == "__main__":
    main()
