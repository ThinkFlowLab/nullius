import json
import os
import select
import shutil
import subprocess
import tempfile
import threading
from contextlib import ExitStack
from importlib import import_module
from pathlib import Path

from nullius.standard.backends import container
from nullius.standard.protocols import computer_port as port

desktop = import_module("nullius.standard.kits.agent-computer-v1.desktop")
HERE = Path(__file__).resolve().parent


def image(log: Path) -> str:
    upstream = Path(os.environ["NULLIUS_UPSTREAM"])
    files = [Path(desktop.HERE) / name for name in ("session.py", "desktop-requirements.txt")]
    files.extend([HERE / "page.py", upstream / "skybench.py", upstream / "bench.js", upstream / "cloud/browser.sh"])
    with tempfile.TemporaryDirectory() as folder:
        for path in [*files, HERE / "env/desktop.Dockerfile"]:
            shutil.copyfile(path, Path(folder) / path.name)
        env = dict(base=desktop.BASE, dockerfile="desktop.Dockerfile", files=[p.name for p in files])
        return container.env_image(dict(key="skybench", _here=folder, environments={"desktop": env}), "desktop", str(log))


class Session:
    def __init__(self, trial: Path) -> None:
        self.trial = trial
        self.resources = ExitStack()
        self.error = None

    def start(self, data: dict, page: str, limit: int) -> dict:
        logs = self.trial / "verifier"
        logs.mkdir(exist_ok=True)
        self.desk = desktop.Desktop.start(image(logs), job=self.trial.parent.name)
        self.resources.callback(self.desk.remove)
        command = [container.DOCKER, "exec", "-i", "--user", "1001", self.desk.name, "python3", "/opt/page.py"]
        self.page = self.resources.enter_context(subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=self.resources.enter_context((logs / "page.log").open("wb"))))
        self.resources.callback(self.page.kill)
        self.send(json.dumps([data, page, limit]))
        url = self.receive()
        browser = self.desk.python(f"import subprocess; subprocess.Popen(['bash','/opt/browser.sh',{url!r}], "
                                   "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, "
                                   "start_new_session=True)")
        if not browser or browser["returncode"] or self.receive() != "ready":
            raise RuntimeError(f"SkyBench browser failed: {browser}")
        return self.connect(logs, limit)

    def connect(self, logs: Path, limit: int) -> dict:
        folder = self.resources.enter_context(tempfile.TemporaryDirectory(dir="/tmp"))
        socket = str(Path(folder) / "s")
        self.bridge = port.Bridge(self.desk, 200, 0.5, (1440, 900), "/tmp/agent", window=True,
                                  progress=str(self.trial / "progress.json"), prepared=str(logs / "computer-prepare.jsonl"))
        server = port.Server(self.bridge, socket, log=str(logs / "computer-calls.jsonl"))
        self.resources.callback(server.close)
        self.resources.callback(self.bridge.end_turn)
        self.loop = threading.Thread(target=self.play, daemon=True)
        self.loop.start()
        pipe = str(Path(port.__file__).with_name("computer_pipe.py"))
        return dict(mcp=[dict(name="computer", server="computer", args=[pipe, socket])],
                    agent_seconds=limit, progress="progress.json")

    def send(self, line: str) -> None:
        self.page.stdin.write((line + "\n").encode())
        self.page.stdin.flush()

    def receive(self) -> str:
        if not select.select([self.page.stdout], [], [], 75)[0]:
            raise TimeoutError("SkyBench page timed out")
        line = self.page.stdout.readline()
        if not line:
            raise RuntimeError("SkyBench stopped. See verifier/page.log")
        return line.decode().strip()

    def begin(self) -> None:
        self.bridge.close_window()
        self.send("start")
        if self.receive() != "started":
            raise RuntimeError("SkyBench clock failed to start")

        self.monitor = threading.Thread(target=self.watch, daemon=True)
        self.monitor.start()

    def watch(self) -> None:
        try:
            self.record = json.loads(self.page.stdout.readline())
        except Exception as exc:
            self.error = exc
        finally:
            self.bridge.end_turn()

    def play(self) -> None:
        try:
            for _ in range(self.bridge.steps):
                _, actions = self.bridge.predict("", None)
                for action in actions:
                    if action in ("DONE", "FAIL"):
                        return
                    if self.desk.act("pass" if action == "WAIT" else action)["reply"] is None:
                        raise TimeoutError("desktop action timed out")
                if self.bridge.ended:
                    return
        except Exception as exc:
            self.error = exc
        finally:
            self.bridge.finish()

    def result(self) -> dict:
        self.bridge.end_turn()
        self.loop.join(100)
        if self.error:
            raise self.error
        if self.loop.is_alive():
            raise TimeoutError("desktop failed to stop")
        if self.page.poll() is None:
            try:
                self.send("stop")
            except BrokenPipeError:
                pass  # A saved draft closes stdin before the engine reports exit.
        self.monitor.join(10)
        if self.monitor.is_alive():
            raise TimeoutError("SkyBench did not send the draft")
        if self.error:
            raise self.error
        return self.record

    def close(self) -> None:
        self.resources.close()
