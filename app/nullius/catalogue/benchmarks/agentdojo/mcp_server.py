"""AgentDojo's suite tools as a stdio MCP server: the upstream's tools, the
upstream's executor running them.

The tools it declares are the upstream's: the suite's ``tools`` from its
``get_suite``, each one's schema as the upstream's OpenAI client sends it
(``_function_to_openai``). It executes nothing: each call goes to the driver
(``AGENTDOJO_AT``, the unit's socket on this machine), where it becomes the
agent's next message in the upstream's ``ToolsExecutionLoop``, whose
``ToolsExecutor`` runs it in the unit's environment; its answer (the YAML
result, or the error) comes back as the call's result. The MCP side is the
official ``mcp`` SDK (its low-level server, so the schemas go out as the
upstream writes them and a call is never refused before the upstream sees it).

What is ours, glue only: each schema's ``$ref``s written out in place
(``inline``), since not every MCP client follows a reference - the schema
says the same thing; and the pass-through, one connection to the driver per
call, a JSON line each way.

``AGENTDOJO_SUITE`` names the suite, ``AGENTDOJO_VERSION`` the benchmark
version. It runs on the machine in the driver's environment, never in the
agent's container (``mcp_servers`` in ``standard.json``).
"""
import contextlib
import copy
import json
import os
import socket
import sys

with contextlib.redirect_stdout(sys.stderr):                        # stdout carries the protocol, nothing else
    from agentdojo.agent_pipeline.llms.openai_llm import _function_to_openai
    from agentdojo.task_suite.load_suites import get_suite

    import anyio
    import mcp.types as types
    from mcp.server.lowlevel import Server
    from mcp.server.stdio import stdio_server


def inline(schema):
    """A JSON schema with each ``#/$defs/...`` reference replaced by what it names."""
    defs = schema.get("$defs") or {}

    def walk(x):
        if isinstance(x, dict):
            ref = x.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/$defs/") and ref[len("#/$defs/"):] in defs:
                return walk(copy.deepcopy(defs[ref[len("#/$defs/"):]]))
            return {k: walk(v) for k, v in x.items() if k != "$defs"}
        if isinstance(x, list):
            return [walk(v) for v in x]
        return x
    return walk(schema)


def tools_of(suite):
    """The suite's tools as MCP declares them: the upstream's schemas."""
    out = []
    for f in suite.tools:
        d = _function_to_openai(f)["function"]
        out.append({"name": d["name"], "description": d.get("description") or "", "inputSchema": inline(d["parameters"])})
    return out


def call(at, name, arguments):
    """One call, through the driver: (text, error)."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.connect(at)
            f = s.makefile("rwb")
            f.write((json.dumps({"name": name, "arguments": arguments}) + "\n").encode())
            f.flush()
            got = json.loads(f.readline() or b"{}")
        return str(got["text"]), bool(got["isError"])
    except (OSError, ValueError, KeyError) as e:
        return f"Error: the benchmark could not be reached ({e})", True


def main():
    name, at = os.environ["AGENTDOJO_SUITE"], os.environ["AGENTDOJO_AT"]
    declared = tools_of(get_suite(os.environ["AGENTDOJO_VERSION"], name))
    server = Server(name)

    @server.list_tools()
    async def list_tools():
        return [types.Tool(**t) for t in declared]

    @server.call_tool(validate_input=False)                         # the upstream answers a malformed call itself
    async def call_tool(tool, arguments):
        text, error = await anyio.to_thread.run_sync(call, at, tool, {} if arguments is None else arguments)
        return types.CallToolResult(content=[types.TextContent(type="text", text=text)], isError=error)

    async def serve():
        async with stdio_server() as (read, write):
            await server.run(read, write, server.create_initialization_options())

    anyio.run(serve)


if __name__ == "__main__":
    main()
