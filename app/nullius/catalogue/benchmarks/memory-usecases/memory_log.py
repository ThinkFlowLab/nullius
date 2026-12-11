"""The memory log a connector may write: what the benchmark reads beside the chat (contract v1, CONNECTORS.md).

A connector appends one JSON line per turn, in order (the opener's turn first), to ``memory-log.jsonl`` in
``<trial>/agent/`` (or the unit's home when the agent runs in a container). Every field is optional except ``turn``:

- ``turn``: the turn's number, from 1.
- ``chat``: an id of the conversation the turn went to. Two turns of one chat share it; a new chat has a new one.
- ``joined_earlier_chat``: true when the system put this turn into an earlier conversation instead of the new chat it
  was asked to start (the unit is then not testable).
- ``memory``: the saved memory list after the turn, as ``[{"id", "text", "status", "scope"}]``; ``status`` is
  ``active`` or anything else for a forgotten entry (``archived``, ``deleted``...). Leave it out when the system cannot
  list its memory: the benchmark then grades the replies only (``chat_only``).
- ``settled``: false when the list was still changing when the connector stopped waiting.

A connector may add fields of its own (what was said, the reply, how long it waited): the benchmark ignores them.

How a turn ended is not in the log: it is the ACP ``stopReason`` of ``session/prompt``. A reply that is the system's
own error rather than an answer (it ran out of tokens, it was cut off) must end with a ``stopReason`` other than
``end_turn`` (``max_tokens`` for a length limit): the benchmark never reads a product's error wording.

Logs written before the contract (``memory-export.jsonl``, ``orbit-memory.jsonl``, with ``room`` and Orbit's
``thread_by``) are read through ``normalise`` so recorded runs grade as before.
"""
from __future__ import annotations

import json
import os
from typing import List, Optional

LOG_FILE = "memory-log.jsonl"
LEGACY_FILES = ("memory-export.jsonl", "orbit-memory.jsonl")
SCHEMA_FILE = "memory-log.schema.json"


def normalise_row(row: dict) -> dict:
    """``row`` in contract fields; a row already in them comes back unchanged."""
    out = dict(row)
    if "chat" not in out and out.get("room") is not None:
        out["chat"] = out["room"]
    if "joined_earlier_chat" not in out and "thread_by" in out:
        out["joined_earlier_chat"] = out["thread_by"] == "found"     # Orbit's routing: "found" put it in an old chat
    return out


def normalise(log: Optional[List[dict]]) -> Optional[List[dict]]:
    return None if log is None else [normalise_row(r) for r in log]


def read(folder: str) -> Optional[List[dict]]:
    """The log in ``folder`` (the contract's file first, then the legacy names), normalised; None when there is none."""
    for name in (LOG_FILE, *LEGACY_FILES):
        path = os.path.join(folder, name)
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as f:
                return normalise([json.loads(line) for line in f if line.strip()])
    return None
