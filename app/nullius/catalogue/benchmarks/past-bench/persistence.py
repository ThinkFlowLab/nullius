"""Map opt-in ACP persistence evidence to the publisher's grade_episode inputs."""
from datetime import datetime
import hashlib


def _artifacts(snapshot, empty):
    result = empty()
    memory = snapshot["memory"]
    if memory["status"] == "observed":
        entries = memory["entries"]
        if not isinstance(entries, list) or not all(isinstance(x, str) and x.strip() for x in entries):
            raise ValueError("invalid memory export")
        result.update(memory_file_exists=bool(entries), memory_entries=entries,
                      memory_chars=sum(map(len, entries)))
    skills = snapshot["learned_skills"]
    if skills["status"] == "observed":
        docs = {}
        for row in skills["items"]:
            name, text = row["name"], row["content"]
            if not isinstance(name, str) or not name or name in docs or not isinstance(text, str) or not text:
                raise ValueError("invalid learned skill")
            docs[name] = {"content": text, "sha1": hashlib.sha1(text.encode()).hexdigest()}
        result.update(skill_count=len(docs), skill_names=sorted(docs), skill_docs=docs)
    return result


# The publisher's names. Neither a visible message nor a deployed skill
# establishes a search, a memory read or a skill invocation.
_ACTIONS = {
    "memory.read": ("memory", "read", "memory_read_count"),
    "memory.search": ("memory", "search", "memory_read_count"),
    "memory.write": ("memory", "add", "memory_write_count"),
    "memory.update": ("memory", "replace", "memory_write_count"),
    "memory.delete": ("memory", "remove", "memory_write_count"),
    "skill.read": ("skill_view", "", "skill_read_count"),
    "skill.create": ("skill_manage", "create", "skill_create_count"),
    "skill.update": ("skill_manage", "edit", "skill_update_count"),
    "history.search": ("session_search", "", "session_search_calls"),
}


def _operations(events, tools):
    seen = set()
    for event in events:
        if event.get("outcome", "succeeded") != "succeeded" or event["kind"] not in _ACTIONS:
            continue
        uid, stamp = event["id"], event["at"]
        if not isinstance(uid, str) or not uid or uid in seen or not datetime.fromisoformat(stamp).tzinfo:
            raise ValueError("invalid persistence event")
        seen.add(uid)
        name, action, counter = _ACTIONS[event["kind"]]
        tools[counter] += 1
        counts = tools["tool_call_counts"]
        counts[name] = counts.get(name, 0) + 1
        if name != "session_search":
            tools[name + "_calls"] += 1
        if action:
            actions = tools[name + "_action_counts"]
            actions[action] = actions.get(action, 0) + 1
        tools["calls"].append({"name": name, "args": {"action": action} if action else {},
                               "timestamp": stamp, "message_index": len(tools["calls"])})


def convert(evidence, empty):
    """Return independent before/after inputs and a content-free coverage report."""
    if not evidence:
        return empty(), empty(), {"status": "unavailable"}
    try:
        before, window = evidence["before"], evidence["window"]
        if window.get("status") == "unavailable" or before.get("status") == "unavailable":
            return empty(), empty(), {"status": "unavailable"}
        if (window["status"] not in ("partial", "observed") or not before["sessionId"]
                or before["sessionId"] != window["sessionId"] or not before["cursor"]
                or before["cursor"] != window["cursor"] or before["version"] != 1 or window["version"] != 1):
            raise ValueError("unbound evidence")
        after = window["after"]
        if (not isinstance(after["cursor"], str) or not after["cursor"] or after["cursor"] == before["cursor"]
                or not isinstance(window["events"], list) or len(window["events"]) > 1024):
            raise ValueError("invalid interval")
        coverage = {"status": window["status"]}
        for key in ("memory", "learned_skills"):
            states = [snap[key]["status"] for snap in (before, after)]
            if any(s not in ("observed", "unavailable", "partial") for s in states):
                raise ValueError("invalid coverage")
            coverage[key] = states
            if states != ["observed", "observed"]:
                coverage["status"] = "partial"
        a, b = _artifacts(before, empty), _artifacts(after, empty)
        # A missing endpoint cannot establish an addition or a deletion.
        for key, fields in (("memory", ("memory_file_exists", "memory_entries", "memory_chars")),
                            ("learned_skills", ("skill_docs", "skill_count", "skill_names"))):
            if coverage[key] != ["observed", "observed"]:
                for field in fields:
                    a[field], b[field] = empty()[field], empty()[field]
        _operations(window["events"], b["internal_tools"])
        coverage["observed_operations"] = len(b["internal_tools"]["calls"])
        coverage["history_observations"] = sum(e["kind"] == "history.observed" for e in window["events"])
        return a, b, coverage
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        return empty(), empty(), {"status": "invalid"}
