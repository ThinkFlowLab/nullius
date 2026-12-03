"""Prepare DigitalMate and WorkSwarm in Nullius's container installation."""
from __future__ import annotations

from pathlib import Path


def prepare_runtime(location: Path, revision: str, step, patch=None) -> None:
    """Use the product's wheel builder and the same two environments as its image."""
    marker = location / ".digitalmate-runtime-ready"
    from hive_patch import receipt as runtime_receipt, apply
    receipt = runtime_receipt(revision, patch)
    if marker.is_file() and marker.read_text() == receipt:
        return
    marker.unlink(missing_ok=True)
    source, runtime = location / "src", location / "runtime"
    if patch:
        apply(source)
    python = str(location / ".venv/bin/python")
    wheels = location / "runtime-wheels"
    step(["uv", "venv", "--seed", "--python", python, str(runtime)])
    step([str(runtime / "bin/python"), str(source / "harness/personal-agent/deploy/install_runtime.py"),
          "--harness-dir", str(source / "harness"), "--wheel-dir", str(wheels)])
    core = list(wheels.glob("openjiuwen-*.whl"))
    if len(core) != 1:
        raise RuntimeError("Product runtime installation must produce exactly one local agent-core wheel")
    # Hive runs agent-core tools in the Host as well as in the owned Bee runtime.
    step(["uv", "pip", "install", "--python", python, str(source),
          str(source / "plugins"), str(source / "temp/history-context-recovery"), str(core[0]),
          str(source / "harness/personal-agent/services/agent_bridge") + "[geo,agent]"])
    step(["uv", "pip", "check", "--python", python])
    marker.write_text(receipt)
