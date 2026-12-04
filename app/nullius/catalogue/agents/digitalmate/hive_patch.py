"""Identity of the explicitly selected local DigitalMate product patch."""
import hashlib
from pathlib import Path
import subprocess

PATCH_SHA256 = "6ec6d4ce77fcde00d0ddf16a04371e4554151df3f4e2979296beebc6a797d522"


def receipt(revision, patch=None):
    if patch is not None and patch != PATCH_SHA256:
        raise ValueError("Unknown DigitalMate product patch")
    return f"hive-v1\n{revision}\n" + (f"mcp-patch:{patch}\n" if patch else "")


def apply(source):
    patch = Path(__file__).with_name("hive_session_mcp.patch")
    if hashlib.sha256(patch.read_bytes()).hexdigest() != PATCH_SHA256:
        raise ValueError("DigitalMate MCP patch digest mismatch")
    command = ["git", "-C", str(source), "apply", "--check"]
    if subprocess.run(command + ["--reverse", str(patch)], capture_output=True).returncode == 0:
        return
    subprocess.run(command + [str(patch)], check=True)
    subprocess.run(["git", "-C", str(source), "apply", str(patch)], check=True)
