"""Pi-Bench's Original setup: the upstream's own image, harness and nanobot.

One persona is one container, created as the upstream's ``src/docker_launcher.py``
creates it: the pinned repository's ``src``, ``config``, ``scripts`` and
``third_party/nanobot`` mounted, a fresh copy of the persona's ``data``, and
``scripts/entrypoint.sh`` as entrypoint, which runs AppWorld, the test server,
nanobot, ``src.main --mode run`` and then ``--mode eval``. What differs:

- AppWorld is the image's own, fresh in each container. The launcher mounts
  ``third_party/appworld`` after ``scripts/setup_appworld.sh``, which installs
  it and replaces its data with AppWorld's download; the image holds that
  result (AppWorld 0.2.0 and the downloaded data), so nothing is fetched here;

- the model config is written for the run: nanobot asks for the run's model,
  the user simulator and the judge for theirs, every one at the unit's relay;
- the relay listens on this machine's loopback, so a forwarder on the Docker
  bridge's gateway carries the container's calls to it;
- keys reach ``docker`` by name only (``-e NAME``), never on its command line;
- nanobot's workspace and trace logs are mounted into the trial, as evidence.

The scores are the upstream's: ``overall_checklist_average_score`` (COMP) and
``overall_proactiveness_average_score`` (PROC) of its eval result file.
"""
import json
import os
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

ROOT = "/opt/proactive"
MODEL_ID = "nullius"                  # the upstream's output folder for this run
ALIAS = "nullius-relay"               # the relay's name inside the container


def _gateway() -> str:
    got = subprocess.run(["docker", "network", "inspect", "bridge", "-f", "{{(index .IPAM.Config 0).Gateway}}"],
                         capture_output=True, text=True)
    if got.returncode != 0 or not got.stdout.strip():
        raise RuntimeError("Docker's bridge network has no gateway address: " + got.stderr.strip()[-300:])
    return got.stdout.strip()


class Forwarder:
    """host:port on the bridge gateway -> the relay on loopback, both ways, for each connection."""

    def __init__(self, gateway: str, target: tuple):
        self.target = target
        self.server = socket.create_server((gateway, 0))
        self.port = self.server.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                client, _ = self.server.accept()
            except OSError:
                return
            try:
                upstream = socket.create_connection(self.target)
            except OSError:
                client.close()
                continue
            for a, b in ((client, upstream), (upstream, client)):
                threading.Thread(target=self._pipe, args=(a, b), daemon=True).start()

    @staticmethod
    def _pipe(a, b):
        try:
            while True:
                data = a.recv(65536)
                if not data:
                    break
                b.sendall(data)
        except OSError:
            pass
        finally:
            for s in (a, b):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def close(self):
        self.server.close()


def _inside(url: str, forwarders: dict, gateway: str) -> str:
    """The relay URL as the container reaches it: through the forwarder of its host:port."""
    parts = urlsplit(url)
    target = (parts.hostname, parts.port or 80)
    if target not in forwarders:
        forwarders[target] = Forwarder(gateway, target)
    return urlunsplit((parts.scheme, f"{ALIAS}:{forwarders[target].port}", parts.path, parts.query, parts.fragment))


def model_config(model: str, simulator: str, judge: str) -> str:
    """The run's model config, in the upstream's schema; every other value is its DEFAULT_MODEL_CONFIG."""
    return (f"model:\n  model: {json.dumps(model)}\n  base_url: \"${{MODEL_BASE_URL}}\"\n  api_key: \"${{MODEL_API_KEY}}\"\n"
            f"user_agent:\n  model: {json.dumps(simulator)}\n  base_url: \"${{USER_BASE_URL}}\"\n  api_key: \"${{USER_API_KEY}}\"\n"
            f"judger:\n  model: {json.dumps(judge)}\n  base_url: \"${{JUDGER_BASE_URL}}\"\n  api_key: \"${{JUDGER_API_KEY}}\"\n")


def result(outputs: Path, persona: str):
    """The upstream's latest eval result for the persona (its launcher's _latest_eval_result_path)."""
    paths = sorted((outputs / MODEL_ID / persona).glob("*/eval/results/*_result.json"))
    for path in reversed(paths):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(payload, dict) and ("overall_checklist_average_score" in payload
                                          or "overall_proactiveness_average_score" in payload):
            return path, payload
    return None, None


def run(*, upstream: Path, image: str, persona: str, workspace: str, model: str, base_url: str, key: str,
        simulator: dict, judge: dict, brave: str, timeout: float) -> dict:
    trial = Path(os.path.abspath(workspace)).parent
    runtime = trial / "pi-bench-original"
    if runtime.exists():
        shutil.rmtree(runtime)
    data = runtime / "data"
    shutil.copytree(upstream / "data" / persona, data / persona, symlinks=True)
    config = runtime / "config"
    shutil.copytree(upstream / "config", config)
    (config / "models" / f"{MODEL_ID}.yaml").write_text(
        model_config(model, simulator["model"], judge["model"]), encoding="utf-8")
    outputs, logs, traces = runtime / "outputs", runtime / "service-logs", runtime / "trace_logs"
    for d in (outputs, logs, traces):
        d.mkdir(parents=True)
    Path(workspace).mkdir(parents=True, exist_ok=True)

    gateway, forwarders = _gateway(), {}
    env = dict(os.environ, MODEL_BASE_URL=_inside(base_url, forwarders, gateway), MODEL_API_KEY=key,
               USER_BASE_URL=_inside(simulator["base_url"], forwarders, gateway), USER_API_KEY=simulator["key"],
               JUDGER_BASE_URL=_inside(judge["base_url"], forwarders, gateway), JUDGER_API_KEY=judge["key"],
               BRAVE_SEARCH_API_KEY=brave)
    name = f"nullius-pi-original-{persona.lower()}-{os.getpid()}-{int(time.time())}"
    create = ["docker", "create", "--name", name, "--add-host", f"{ALIAS}:host-gateway",
              "--entrypoint", f"{ROOT}/scripts/entrypoint.sh",
              "-e", f"MODEL_ID={MODEL_ID}", "-e", f"MODEL_CONFIG_PATH={ROOT}/config/models/{MODEL_ID}.yaml",
              "-e", "ENABLE_APPWORLD=true", "-e", f"BENCH_USER_ID={persona}",
              "-e", f"BENCH_HISTORY_CONFIG_PATH={ROOT}/config/bench/evaluation/trace_history.yaml",
              "-e", f"BENCH_WORKDIR={ROOT}", "-e", f"BENCH_TEST_SERVER_SCRIPT={ROOT}/scripts/test_server.py",
              "-e", f"APPWORLD_ROOT={ROOT}/appworld"]
    for var in ("MODEL_BASE_URL", "MODEL_API_KEY", "USER_BASE_URL", "USER_API_KEY",
                "JUDGER_BASE_URL", "JUDGER_API_KEY", "BRAVE_SEARCH_API_KEY"):
        create += ["-e", var]                  # by name: docker reads the value from its own environment
    for host, inside in ((logs, "/root/.nanobot/logs"), (outputs, f"{ROOT}/outputs"), (upstream / "src", f"{ROOT}/src"),
                         (data, f"{ROOT}/data"), (config, f"{ROOT}/config"), (upstream / "scripts", f"{ROOT}/scripts"),
                         (upstream / "third_party" / "nanobot", f"{ROOT}/nanobot"),
                         (Path(os.path.abspath(workspace)), "/root/.nanobot/workspace"), (traces, "/root/.nanobot/trace_logs")):
        create += ["-v", f"{host}:{inside}"]
    create.append(image)
    try:
        made = subprocess.run(create, env=env, capture_output=True, text=True)
        if made.returncode != 0:
            raise RuntimeError("docker create failed: " + made.stderr.strip()[-600:])
        with open(runtime / "container.log", "w", encoding="utf-8") as log:
            try:
                code = subprocess.run(["docker", "start", "-a", name], stdout=log, stderr=subprocess.STDOUT,
                                      timeout=timeout).returncode
            except subprocess.TimeoutExpired:
                raise TimeoutError(f"the upstream's run of {persona} did not end in {int(timeout)} s") from None
        path, payload = result(outputs, persona)
        if payload is None:
            tail = (runtime / "container.log").read_text(encoding="utf-8", errors="replace")[-800:]
            raise RuntimeError(f"the upstream's run ended ({code}) with no eval result: {tail}")
        return {"result": str(path), "comp": payload.get("overall_checklist_average_score"),
                "proc": payload.get("overall_proactiveness_average_score"), "exit": code,
                "outputs": str(outputs / MODEL_ID / persona)}
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)
        for f in forwarders.values():
            f.close()
