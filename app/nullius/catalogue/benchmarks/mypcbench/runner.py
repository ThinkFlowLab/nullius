"""One unit of an agent on MyPCBench: the upstream's MyPCBenchEnv and its own run_single_example, called as they are,
with the computer port's bridge as the loop's agent (nullius.standard.protocols.computer_port, agent.computer/v1).

    runner.py TASK_JSON RESULT_DIR CONTAINER SOCKET_DIR LIFELINE_FD STEPS PAUSE OUT_DIR

The driver starts it, with the upstream's agent-harness and Nullius on its import path, beside the unit's container
(MYPCBENCH_REUSE_CONTAINER). It serves the MCP servers computer at SOCKET_DIR/s and shell at SOCKET_DIR/shell, and says it is ready in
SOCKET_DIR/ready.json once the loop asks for the agent's first step, and that the window before the task is closed in
SOCKET_DIR/given.json. The end of the lifeline ends it; its keeper removes the container."""
import base64
import json
import os
import shlex
import sys
import threading
import time

from nullius.standard.protocols import computer_port as port

FOLDER, CHUNK = "/tmp/agent", 60000                  # a command's argument is at most 128 KiB
SCREEN = (1280, 800)
# the display, as the upstream's own _execute_pyautogui names it: a prepare's code imports pyautogui
DISPLAY = ("import os\nos.environ.setdefault('DISPLAY', ':0')\n"
           "os.environ.setdefault('XAUTHORITY', '/run/user/1000/gdm/Xauthority')\n")


class Desktop:
    """The port's operations over the upstream's own controller methods."""

    def __init__(self, env):
        self.env, self.shot = env, None

    def observation(self):
        return self.shot or self.capture()

    def python(self, code):
        return self.env._execute_command(["python3", "-c", DISPLAY + code])

    def upload(self, path, data):
        for i in range(0, max(len(data), 1), CHUNK):
            part = base64.b64encode(data[i:i + CHUNK]).decode()
            reply = self.python(f"import base64\nopen({path!r}, {'ab' if i else 'wb'!r}).write(base64.b64decode({part!r}))")
            if reply.get("returncode") != 0:
                raise RuntimeError(f"the desktop did not write {path}: {reply}")

    def read(self, path):
        at = shlex.quote(path)
        reply = self.env._execute_shell(f"if [ -e {at} ]; then base64 -w0 {at}; else exit 44; fi")
        if reply.get("returncode") == 44:
            return None
        if reply.get("returncode") != 0:
            raise RuntimeError(str(reply.get("error")))
        return base64.b64decode(reply["output"])

    def capture(self):
        png = self.env._get_screenshot()
        if not png:
            raise RuntimeError("the desktop gave no screenshot")
        return png

    def password(self):
        return self.env.client_password


class Watched:
    """The env as the loop is handed it: each step's screenshot is kept for the bridge, and Python the upstream's
    one-line wrapper cannot hold (a first statement with a block) is handed to it as one exec."""

    def __init__(self, env, desktop):
        self._env, self._desktop = env, desktop

    def step(self, action, pause):
        if action.strip().upper() not in ("WAIT", "DONE", "FAIL"):
            try:
                compile("import time; " + action, "action", "exec")
            except (SyntaxError, ValueError):
                action = f"exec({action!r})"
        out = self._env.step(action, pause)
        self._desktop.shot = out[0].get("screenshot")
        return out

    def __getattr__(self, name):
        return getattr(self._env, name)


BASH = {"name": "bash", "description": "One step: a bash command run in the desktop as its user, up to 110 seconds. "
                                       "Returns its output, its errors and its exit code, the output cut at 10000 "
                                       "characters. Taken once the task is given.",
        "inputSchema": {"type": "object", "required": ["command"],
                        "properties": {"command": {"type": "string", "minLength": 1}}}}
OUT = FOLDER + "/.bash-output.json"
RUN = ("import json, subprocess\ntry:\n    r = subprocess.run({command!r}, shell=True, executable='/bin/bash', "
       "capture_output=True, text=True, timeout=110)\n    said = [r.returncode, r.stdout, r.stderr]\n"
       "except subprocess.TimeoutExpired:\n    said = [-1, '', 'Command timed out after 110s']\n"
       "open({out!r}, 'w').write(json.dumps(said))")


def said(rc, output, error):
    """What the upstream's own claude_cuabash answers a bash call (its _execute_bash): the text, and whether it failed."""
    text = "\n".join([p for p in (output, error and f"stderr: {error}") if p] + ([f"(exit code {rc})"] if rc else []))
    text = text or "(no output)"
    if len(text) > 10000:
        text = text[:10000] + f"\n... (truncated, {len(text)} total chars)"
    return text, bool(rc or error)


class Shell(port.Server):
    """The MCP server shell: bash, the shell MyPCBench's own agents have. A command is a step of the bridge, as a turn
    of the upstream's agent that only runs bash is a step of its loop: the step's action runs it, and the step reads
    its output back."""

    def handle(self, m, wire):
        method = m.get("method") if isinstance(m, dict) else None
        if method not in ("initialize", "tools/list") or m.get("jsonrpc") != "2.0" or "id" not in m:
            return super().handle(m, wire)
        result = ({"protocolVersion": (m.get("params") or {}).get("protocolVersion") or port.PROTOCOL,
                   "capabilities": {"tools": {}}, "serverInfo": {"name": "shell", "version": "1"}}
                  if method == "initialize" else {"tools": [BASH]})
        return {"jsonrpc": "2.0", "id": m["id"], "result": result}

    def call(self, rid, params, wire):
        args = params.get("arguments")
        command = args.get("command") if isinstance(args, dict) else None
        # other arguments are let be, as Codex's max_output_tokens: the output is cut as the upstream's agent cuts it
        if params.get("name") != "bash" or not isinstance(command, str) or not command.strip():
            wire.send({"jsonrpc": "2.0", "id": rid,
                       "error": {"code": -32602, "message": "the one tool is bash, with a command"}})
            return

        def reply(call, value, image, error):
            if error is None:
                got = (value.get("files") or {}).get(OUT)
                text, failed = said(*json.loads(base64.b64decode(got))) if isinstance(got, str) else (
                    f"the command's output could not be read: {got}", True)
            else:
                text, failed = str(error), True
            self.record({"tool": "bash", "start": call.start, "end": time.time(), "isError": failed})
            wire.send({"jsonrpc": "2.0", "id": rid,
                       "result": {"content": [{"type": "text", "text": text}], "isError": failed}})
            wire.answered()

        wire.opened()
        call = port.Call("step", {"actions": [RUN.format(command=command, out=OUT)], "files": [OUT],
                                  "response": "bash: " + command}, reply)
        try:
            port.checked(call, self.bridge.screen, self.bridge.folder)
        except Exception as e:
            call.answer(error=f"the command could not be taken: {e}")
            return
        self.bridge.submit(call)


class Turn:
    """What the lifeline reaches."""

    def __init__(self, bridge, given):
        self.end_turn, self.bridge, self.given = bridge.end_turn, bridge, given

    def close_window(self):
        self.bridge.close_window()
        port.ready(self.given, ok=True)


def main(task, results, container, sockets, life, steps, pause, out):
    with open(task, encoding="utf-8") as f:
        task = json.load(f)[0]
    ready = os.path.join(sockets, "ready.json")
    try:
        from env import MyPCBenchEnv
        from run_mypcbench import run_single_example
        env = MyPCBenchEnv(container_name=container, backend="docker")
        desktop = Desktop(env)
        bridge = port.Bridge(desktop, int(steps), float(pause), SCREEN, FOLDER, window=True,
                             on_first=lambda: port.ready(ready, ok=True, password=env.client_password),
                             progress=os.path.join(out, "progress.json"),
                             prepared=os.path.join(out, "computer-prepare.jsonl"))
        computer = port.Server(bridge, os.path.join(sockets, "s"), os.path.join(out, "computer-calls.jsonl"))
        shell = Shell(bridge, os.path.join(sockets, "shell"), os.path.join(out, "computer-calls.jsonl"))
        threading.Thread(target=port.lifeline, args=(int(life), Turn(bridge, os.path.join(sockets, "given.json"))),
                         daemon=True).start()
        where = os.path.join(results, task["id"])
        os.makedirs(where, exist_ok=True)
        run_single_example(bridge, Watched(env, desktop), task, int(steps), where, float(pause), 7200)
        bridge.finish()
        computer.close(flush_seconds=2)
        shell.close(flush_seconds=2)
    except Exception as e:
        port.ready(ready, ok=False, error=f"{type(e).__name__}: {e}")
        raise


if __name__ == "__main__":
    main(*sys.argv[1:])
