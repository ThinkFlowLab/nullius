"""Run one SkyBench form through the installed app's local MCP connection."""
from __future__ import annotations

import asyncio
import json
import os
import platform
import plistlib
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from contextlib import AbstractContextManager, contextmanager
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from typing import Iterator, TYPE_CHECKING

if sys.platform == "darwin":
    import fcntl
    import pwd

if TYPE_CHECKING:
    from .driver import Task


def login_home() -> Path:
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def permissions(bridge: Path) -> None:
    check = "from computer_use_native_tools.native import permissions_cli; raise SystemExit(permissions_cli())"
    result = subprocess.run([bridge / "runtime/bin/python", "-c", check], cwd=bridge, timeout=15,
                            env=dict(os.environ, HOME=str(login_home())), text=True, stdout=subprocess.PIPE)
    flags = json.loads(result.stdout.splitlines()[0])
    if not all(flags[name] for name in ("accessibility", "input", "screenCapture")):
        raise RuntimeError("Enable Accessibility and Screen Recording for Jiuwen CUA before starting SkyBench")


def bundle() -> Path:
    home = login_home()
    for folder in (home / "Applications", Path("/Applications")):
        path = folder / "openSkydive.app/Contents"
        if path.is_dir():
            return path
    raise RuntimeError("Install openSkydive 0.3.3 in Applications")


@contextmanager
def application(path: Path, model: str, url: str, key: str) -> Iterator[Path]:
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        settings = dict(model=dict(provider="openrouter", model=model), micOn=False, keepHistory=False,
                        privateMode=True, privateApp="Safari", confirmRisky=True, mcpEnabled=True, setupDone=True)
        (root / "settings.json").write_text(json.dumps(settings))
        env = dict(os.environ, HOME=str(login_home()), OPENSKYDIVE_HOME=folder, OPENSKYDIVE_GATEWAY_URL=url, OPENROUTER_API_KEY=key)
        with subprocess.Popen([path / "MacOS/openskydive"], env=env, stdout=sys.stderr) as app:
            try:
                yield endpoint(app, root / "mcp.json")
            finally:
                app.terminate()
                try:
                    app.wait(5)
                except subprocess.TimeoutExpired:
                    app.kill()


def endpoint(app: subprocess.Popen, file: Path) -> Path:
    for _ in range(200):
        if app.poll() is not None:
            raise RuntimeError("openSkydive exited during startup")
        if file.is_file():
            return file
        time.sleep(0.1)
    raise TimeoutError("openSkydive did not publish its MCP endpoint")


async def operate(control: object, trial: Task, form: object) -> dict:
    await control.task_status()
    form.start()
    try:
        await control.run_task(trial.info["prompt"], "act", wait=False)
        deadline = form.began + trial.info["limit_seconds"]
        while not form.done.is_set() and time.monotonic() < deadline:
            status = await control.task_status()
            if status["phase"] in ("done", "stopped", "failed", "lost"):
                # Safari's asynchronous Save draft POST can arrive after the agent exits.
                saved = form.done.wait(min(2, deadline - time.monotonic()))
                if not saved and status["phase"] in ("failed", "lost"):
                    raise RuntimeError(status["failure"])
                break
            await asyncio.sleep(0.2)
        with form.lock:
            form.done.set()
            elapsed = (form.ended or time.monotonic()) - form.began
            return dict(answer=form.answer, seconds=round(elapsed, 2), events=sorted(form.events))
    finally:
        try:
            await control.stop()
        finally:
            await control.close()


@contextmanager
def safari(url: str) -> Iterator[None]:
    subprocess.run(["/usr/bin/open", "-a", "Safari", url], check=True, timeout=10)
    yield


def play(trial: Task, location: Path, open_page: Callable[[str], AbstractContextManager[None]]) -> dict:
    link = import_module("openskydive_bridge.app_link")
    remote = import_module("openskydive_bridge.remote_control")
    control = remote.RemoteControl(lambda: link.AppLink.open(link.read_endpoint(location)))
    form = trial.bench.Run(trial.data)
    with trial.bench.make_server(form, trial.page) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/{form.token}/"
            with open_page(url):
                if not form.loaded.wait(45):
                    raise TimeoutError("Browser did not load SkyBench")
                return asyncio.run(operate(control, trial, form))
        finally:
            server.shutdown()


def run(trial: Task, model: str, url: str, key: str) -> dict:
    path = bundle()
    version = plistlib.loads((path / "Info.plist").read_bytes())["CFBundleShortVersionString"]
    if version != "0.3.3":
        raise RuntimeError(f"Expected openSkydive 0.3.3, found {version}")
    with (path / "Info.plist").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if subprocess.run(["/usr/bin/pgrep", "-ix", "openskydive"], stdout=subprocess.DEVNULL).returncode != 1:
            raise RuntimeError("Quit openSkydive before running SkyBench")
        bridge = path / "Resources/bridge"
        permissions(bridge)
        with application(path, model, url, key) as location:
            reply = subprocess.run([bridge / "runtime/bin/python", __file__, location], cwd=bridge,
                                   env=dict(os.environ, PYTHONPATH=os.pathsep.join([str(bridge), os.environ["NULLIUS_UPSTREAM"]])),
                                   input=json.dumps([trial.data, trial.page, trial.info]), text=True,
                                   stdout=subprocess.PIPE, check=True, timeout=680)
            record = json.loads(reply.stdout)
    return dict(record, os=platform.mac_ver()[0], architecture=platform.machine(),
                browser="Safari", agent_version=version, model=model)


if __name__ == "__main__":
    data, page, info = json.load(sys.stdin)
    trial = SimpleNamespace(bench=import_module("skybench"), data=data, page=page, info=info)
    print(json.dumps(play(trial, Path(sys.argv[1]), safari)))
