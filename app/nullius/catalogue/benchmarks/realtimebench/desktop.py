"""Start one Chrome-only openSkydive session for a Realtime-Bench task."""
import json
import os
import plistlib
import select
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from nullius import ondisk
from nullius.catalogue.benchmarks.skybench import native
from nullius.standard.calls import relay

CHROME = "Google Chrome for Testing"
OPENROUTER = "https://openrouter.ai/api/v1"
CONTROL_SECONDS = 360


def require_closed_browser() -> None:
    if sys.platform != "darwin":
        raise RuntimeError("The desktop launcher requires macOS")
    pattern = f"(^|/){CHROME}([[:space:]]|$)"
    status = subprocess.run(["/usr/bin/pgrep", "-f", pattern], stdout=subprocess.DEVNULL, timeout=5).returncode
    if status == 0:
        raise RuntimeError(f"Quit {CHROME} before running a private trial")
    if status != 1:
        raise RuntimeError(f"Could not check for {CHROME} (pgrep exit {status})")


def browser() -> Path:
    root = native.login_home() / "Library/Caches/ms-playwright"
    builds = sorted(root.glob(f"chromium-*/chrome-mac-*/{CHROME}.app/Contents/MacOS/{CHROME}"))
    if not builds:
        raise FileNotFoundError("Install Chrome for Testing with playwright install chromium")
    return builds[-1]


def environment(home: Path, url: str, key: str) -> dict[str, str]:
    env = {k: os.environ[k] for k in ("PATH", "TMPDIR", "LANG", "USER", "LOGNAME") if k in os.environ}
    return dict(env, HOME=str(native.login_home()), OPENSKYDIVE_HOME=str(home),
                OPENSKYDIVE_MCP_FILE=str(home / "mcp.json"), OPENSKYDIVE_GATEWAY_URL=url,
                OPENROUTER_API_KEY=key)


@contextmanager
def process(command: list[str], env: dict[str, str]) -> Iterator[subprocess.Popen[bytes]]:
    # The bridge inherits the writer and can still log after the app exits.
    reader, writer = os.pipe()
    with os.fdopen(reader, "rb") as lifetime:
        with os.fdopen(writer, "wb"):
            child = subprocess.Popen(command, env=env, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, pass_fds=(writer,))
        try:
            yield child
        finally:
            child.terminate()
            try:
                child.wait(3)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
            if not select.select([lifetime], [], [], 3)[0]:
                raise TimeoutError("Desktop helpers still running at profile cleanup")


def check() -> Path:
    if sys.platform != "darwin":
        raise RuntimeError("The desktop launcher requires macOS")
    path = Path(os.environ["REALTIME_OSD_APP"]) / "Contents" if "REALTIME_OSD_APP" in os.environ else native.bundle()
    version = plistlib.loads((path / "Info.plist").read_bytes())["CFBundleShortVersionString"]
    if version != "0.3.4":
        raise RuntimeError(f"Expected openSkydive 0.3.4, found {version}")
    if subprocess.run(["/usr/bin/pgrep", "-ix", "openskydive"], stdout=subprocess.DEVNULL).returncode != 1:
        raise RuntimeError("Quit openSkydive before running Realtime-Bench")
    native.permissions(path / "Resources/bridge")
    return path


def settings(model: str) -> dict:
    return dict(model=dict(provider="openrouter", model=model), micOn=False, keepHistory=False,
                privateMode=True, privateApp=CHROME, confirmRisky=False, confirmAll=False, mcpEnabled=True,
                setupSeen=True, setupDone=True, checkUpdates=False, lastVersion="999.0.0")


@contextmanager
def application(model: str, url: str, key: str) -> Iterator[tuple[Path, Path]]:
    path = check()
    with tempfile.TemporaryDirectory() as folder, (path / "Info.plist").open("rb") as lock:
        native.fcntl.flock(lock, native.fcntl.LOCK_EX | native.fcntl.LOCK_NB)
        home = Path(folder)
        (home / "settings.json").write_text(json.dumps(settings(model)))
        with process([str(path / "MacOS/openskydive")], environment(home, url, key)) as app:
            yield path / "Resources/bridge", native.endpoint(app, home / "mcp.json")


def run(link: tuple[Path, Path], prompt: str) -> dict:
    bridge, location = link
    cmd = [bridge / "runtime/bin/python", Path(__file__).with_name("control.py").resolve(), location]
    result = subprocess.run(cmd, input=prompt, text=True, timeout=CONTROL_SECONDS, check=True, stdout=subprocess.PIPE,
                            cwd=bridge, env={"PYTHONPATH": str(bridge), "HOME": str(native.login_home())})
    return json.loads(result.stdout)


def cost(calls: list[dict]) -> float | None:
    if not calls or any(call.get("cost_usd") is None for call in calls):
        return None
    return sum(call["cost_usd"] for call in calls)


def hosted(prompt_file: Path, model: str) -> None:
    folder = prompt_file.parent
    key = os.environ.pop("OPENROUTER_API_KEY")
    # The launcher can terminate the relay before outstanding requests finish.
    billing = folder / "billing.json"
    ondisk.write_whole(billing, json.dumps(dict(model=model, calls=None, usd=None)))
    proxy = relay.Relay(OPENROUTER, key, str(folder), model=model, max_calls=180).start()
    try:
        with application(model, proxy.url("calls"), relay.PLACEHOLDER_KEY) as link:
            result = run(link, prompt_file.read_text())
            print(json.dumps(result))
    finally:
        proxy.stop()
        calls = proxy.calls("calls")
        summary = dict(model=model, calls=len(calls), usd=cost(calls))
        ondisk.write_whole(billing, json.dumps(summary))


if __name__ == "__main__":
    hosted(Path(sys.argv[1]), os.environ["REALTIME_MODEL"])
