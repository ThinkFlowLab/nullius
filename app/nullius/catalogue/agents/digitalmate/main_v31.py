"""Start latest main's v3.1 Home bring-up and answer one Nullius task over HM-C1."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from urllib.parse import urlsplit

from websockets.sync.client import connect


DEFAULT_TEMPLATE = Path(__file__).with_name("startup.template.toml")
BUDGET = float(os.environ.get("DIGITALMATE_TASK_TIMEOUT", "1500"))


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def render_config(config_path: Path, port: int, state: Path, run: Path, mobile: Path,
                  endpoint: str, model: str, source: Path, template: Path) -> None:
    text = template.read_text(encoding="utf-8")
    text = text.replace("__PORT__", str(port))
    text = text.replace("__STATE__", str(state))
    text = text.replace("__RUN__", str(run))
    text = text.replace("__MOBILE__", str(mobile))
    text = text.replace("__API_BASE__", endpoint)
    text = text.replace("__ROOT__", str(source))
    parts = urlsplit(endpoint)
    host = parts.hostname or ""
    if parts.scheme == "http" and host not in {"localhost", "127.0.0.1", "::1"}:
        text = text.replace("__ALLOWED_HOST__", host)
    else:
        text = text.replace('http_allowed_host = "__ALLOWED_HOST__"\n', "")
    text = text.replace("models.__MODEL__", 'models."' + model + '"')
    text = text.replace("__MODEL__", model)
    config_path.write_text(text, encoding="utf-8")


def stop(service: subprocess.Popen) -> None:
    try:
        os.killpg(service.pid, signal.SIGTERM)
    except ProcessLookupError:
        service.wait()
        return
    try:
        service.wait(timeout=15)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(service.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    service.wait()


class Rpc:
    def __init__(self, socket, deadline: float):
        self.socket, self.deadline = socket, deadline
        self.sequence = 0

    def call(self, method: str, params: dict, limit: float = 60.0) -> dict:
        self.sequence += 1
        request_id = f"nullius-{self.sequence}"
        self.socket.send(json.dumps({"type": "request", "id": request_id,
                                     "method": method, "params": params}, ensure_ascii=False))
        end = min(time.monotonic() + limit, self.deadline)
        while True:
            left = end - time.monotonic()
            if left <= 0:
                raise TimeoutError(method)
            frame = json.loads(self.socket.recv(timeout=max(0.05, left)))
            if frame.get("type") == "event":
                continue
            if frame.get("id") != request_id:
                continue
            if "error" in frame:
                error = frame["error"] or {}
                raise RuntimeError(f"{method}: {error.get('code') or error}")
            return frame.get("result") or {}


def answer(port: int, prompt: str, deadline: float) -> str:
    url = f"ws://127.0.0.1:{port}/digitalmate/ws?binding_id=default"
    with connect(url, open_timeout=30, proxy=None, max_size=32 * 1024 * 1024) as socket:
        rpc = Rpc(socket, deadline)
        rpc.call("session.open", {"device_capabilities": []})
        operation = str(uuid.uuid4())
        receipt = rpc.call("message.send", {"operation_id": operation, "text": prompt})
        if receipt.get("status") != "accepted":
            print("send not accepted: " + json.dumps(receipt), file=sys.stderr)
            return ""
        while time.monotonic() < deadline:
            time.sleep(1.5)
            try:
                reply = rpc.call("reply.get", {"send_operation_id": operation})
            except RuntimeError as error:
                if "UNAVAILABLE" in str(error) or "NOT_FOUND" in str(error):
                    continue
                raise
            status = reply.get("status")
            if status == "completed":
                listing = rpc.call("message.list", {})
                for message in listing.get("messages") or []:
                    if message.get("reply_to") == operation:
                        return str(message.get("text") or "").strip()
                return ""
            if status in ("failed", "stopped"):
                print("turn " + status + ": " + json.dumps(reply), file=sys.stderr)
                return ""
    return ""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install", type=Path, required=True)
    parser.add_argument("--template", type=Path, default=DEFAULT_TEMPLATE,
                        help="The startup.toml template shipped beside this adapter")
    parser.add_argument("prompt")
    args = parser.parse_args()
    install = args.install.resolve()
    source = install / "src"
    python = install / ".venv/bin/python"
    if not python.is_file() or not source.is_dir():
        raise SystemExit("DigitalMate installation is not prepared")
    for name in ("API_BASE", "API_KEY", "MODEL_NAME"):
        if not os.environ.get(name):
            raise SystemExit("Nullius relay setting is missing: " + name)
    deadline = time.monotonic() + BUDGET
    with tempfile.TemporaryDirectory(prefix="dmmain-", dir="/tmp") as temporary:
        root = Path(temporary)
        state, run, mobile, home = root / "state", root / "run", root / "mobile", root / "home"
        for directory in (state, run, mobile, home):
            directory.mkdir(mode=0o700)
        port = free_port()
        config_path = root / "startup.toml"
        render_config(config_path, port, state, run, mobile,
                      str(os.environ["API_BASE"]).rstrip("/"), str(os.environ["MODEL_NAME"]), source,
                      args.template)
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(("DIGITALMATE_", "ORBIT_", "LUNA_"))
               and key not in {"PYTHONPATH", "PYTHONHOME", "PYTHONUSERBASE", "HF_TOKEN",
                               "NULLIUS_LICENCES", "OPENROUTER_API_KEY", "OPENAI_API_KEY",
                               "ANTHROPIC_API_KEY", "MODEL_API_KEY", "GH_TOKEN", "GITHUB_TOKEN"}}
        env.update(
            HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"),
            XDG_CACHE_HOME=str(home / ".cache"), XDG_DATA_HOME=str(home / ".local/share"),
            PYTHONNOUSERSITE="1",
            PYTHONPATH=":".join(str(path) for path in (
                source, source / "plugins/beebou/src", source / "server/agent_service/bot_contracts/src")),
            DIGITALMATE_MODEL_API_KEY=str(os.environ["API_KEY"]),
            DIGITALMATE_SERVER_MODE="home-bringup",
        )
        for key in ("NO_PROXY", "no_proxy"):
            env[key] = ",".join(filter(None, (env.get(key), "127.0.0.1,localhost,::1")))
        log = (root / "server.log").open("wb")
        service = subprocess.Popen([str(python), "-m", "server.entry", str(config_path)],
                                   env=env, cwd=source, stdin=subprocess.DEVNULL,
                                   stdout=log, stderr=log, start_new_session=True)
        previous = {}
        def interrupted(signum, _frame):
            raise SystemExit(128 + signum)
        for signum in (signal.SIGTERM, signal.SIGINT):
            previous[signum] = signal.signal(signum, interrupted)
        try:
            startup_deadline = time.monotonic() + 180
            while time.monotonic() < startup_deadline:
                if service.poll() is not None:
                    raise RuntimeError("DigitalMate server exited during startup; inspect stderr")
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=1):
                        break
                except OSError:
                    time.sleep(0.5)
            else:
                raise RuntimeError("DigitalMate server did not listen in 180 seconds")
            result = answer(port, args.prompt, deadline)
            print(result, flush=True)
            return 0
        except Exception as error:
            print(f"adapter error: {error}", file=sys.stderr)
            print("", flush=True)
            return 0
        finally:
            stop(service)
            for signum, handler in previous.items():
                signal.signal(signum, handler)
            try:
                log.close()
                tail = (root / "server.log").read_bytes()[-32768:]
                if tail:
                    sys.stderr.write(tail.decode("utf-8", "replace"))
            except OSError:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
