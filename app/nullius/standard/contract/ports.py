"""The ports of version 1: what each one promises, and the kit that proves it.

A port's name carries its version. Its contract never changes under the same
name: a different contract is a new version, and a definition naming the old
one keeps meaning the old one. ``label`` is what a page calls it. ``kit`` is the folder under ``standard/kits/``
holding the tiny benchmark that proves the port, or None while a port is
defined ahead of its first benchmark.
"""
from __future__ import annotations

import re

from . import names

NAME = re.compile(r"^(agent|cap)\.[a-z][a-z0-9-]{0,31}/v[1-9][0-9]{0,2}$")

PORTS = {
    "agent.task/v1": {
        "label": "One task",
        "family": "agent",
        "summary": "One prompt in, one turn; the answer is the agent's final message.",
        "kit": "agent-task-v1",
    },
    "agent.workspace/v1": {
        "label": "Workspace files",
        "family": "agent",
        "summary": "The session's working directory is the unit's workspace; the agent reads and writes files there.",
        "kit": "agent-workspace-v1",
    },
    "agent.tools/v1": {
        "label": "MCP tools",
        "family": "agent",
        "summary": "The agent calls the tools of the MCP servers given to its session.",
        "kit": "agent-tools-v1",
    },
    "agent.conversation/v1": {
        "label": "Conversation",
        "family": "agent",
        "summary": "Several prompts in one session, each answered in its own turn, the earlier ones remembered.",
        "kit": "agent-conversation-v1",
    },
    "agent.history/v1": {
        "label": "History",
        "family": "agent",
        "summary": "Dated messages told one by one, each with the reply it had, then a new conversation that keeps "
                   "what was told, and a dated question answered in it.",
        "kit": "agent-history-v1",
    },
    "agent.search/v1": {
        "label": "Search",
        "family": "agent",
        "summary": "Search an HTTP collection, retrieve a source and answer with its evidence using the agent's available tools.",
        "kit": "agent-search-v1",
    },
    "agent.browser/v1": {
        "label": "Browser",
        "family": "agent",
        "summary": "A browser reached through an MCP server Nullius starts.",
        "kit": None,
    },
    "agent.computer/v1": {
        "label": "Computer use",
        "family": "agent",
        "summary": "A desktop the agent sees in screenshots and drives with mouse and keyboard actions, reached through "
                   "steps alone: what the agent learns of it comes in a step's answer.",
        "kit": "agent-computer-v1",
    },
    "cap.memory/v1": {
        "label": "Memory",
        "family": "module",
        "summary": "add {session} then recall {question, date} -> {memory}: what it kept that bears on the question, "
                   "asked on date when the benchmark gives one.",
        "kit": "cap-memory-v1",
    },
}


def family(port: str) -> str:
    """``agent`` or ``module``: the side of a pairing a port belongs to."""
    return "module" if names.port(port).startswith("cap.") else port.split(".", 1)[0]


def known(port: str) -> bool:
    return names.port(port) in PORTS
