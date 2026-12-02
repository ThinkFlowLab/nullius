"""Claw-Eval's tools as a stdio MCP server: the upstream's schemas, the upstream's loop executing them.

The tools are the task's own and the upstream's sandbox tools, listed as the upstream's ``run_task``
lists them. Nothing runs here: each call goes to the driver (``CLAW_AT``, the unit's socket), where it
is the agent's next message to ``run_task``, which dispatches it; what the upstream answers, its images
included, comes back as the call's result. Ours is the pass-through alone."""
import contextlib
import json
import os
import socket
import sys

sys.path.insert(0, os.path.join(os.environ["CLAW_UPSTREAM"], "src"))
with contextlib.redirect_stdout(sys.stderr):                        # stdout carries the protocol, nothing else
    import anyio
    import mcp.types as types
    from mcp.server.lowlevel import Server
    from mcp.server.stdio import stdio_server

    from claw_eval.models.task import TaskDefinition
    from claw_eval.runner.sandbox_tools import SANDBOX_TOOLS


def call(at, name, arguments):
    """One call, through the driver: (content, is it an error)."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.connect(at)
            f = s.makefile("rwb")
            f.write((json.dumps({"name": name, "arguments": arguments}) + "\n").encode())
            f.flush()
            got = json.loads(f.readline())
        return ([types.TextContent(type="text", text=got["text"])]
                + [types.ImageContent(type="image", data=i["data"], mimeType=i["mime_type"]) for i in got["images"]]), got["isError"]
    except (OSError, ValueError, KeyError) as e:
        return [types.TextContent(type="text", text=f"Error: the benchmark could not be reached ({e})")], True


def main():
    task = TaskDefinition.from_yaml(os.environ["CLAW_TASK"])
    own = {t.name for t in task.tools}
    tools = list(task.tools) + [t for t in SANDBOX_TOOLS if t.name not in own]
    server = Server("claw-eval")

    @server.list_tools()
    async def list_tools():
        return [types.Tool(name=t.name, description=t.description, inputSchema=t.input_schema) for t in tools]

    @server.call_tool(validate_input=False)                         # the upstream answers a malformed call itself
    async def call_tool(name, arguments):
        content, error = await anyio.to_thread.run_sync(call, os.environ["CLAW_AT"], name, arguments or {})
        return types.CallToolResult(content=content, isError=error)

    async def serve():
        async with stdio_server() as (read, write):
            await server.run(read, write, server.create_initialization_options())

    anyio.run(serve)


if __name__ == "__main__":
    main()
