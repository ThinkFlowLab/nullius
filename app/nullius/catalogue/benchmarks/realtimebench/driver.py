"""Run the ten Realtime-Bench 1.5 web tasks as private macOS pilots."""
import json
import os
import tempfile
import time
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor, wait
from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING

from nullius.standard.protocols.jsonl import serve

if __package__:
    from . import desktop
else:
    import desktop

if TYPE_CHECKING:
    from . import episode


class AgentTimeoutError(RuntimeError):
    pass


class CauseUnknownError(RuntimeError):
    pass


def episode_module() -> ModuleType:
    return import_module(".episode" if __package__ else "episode", __package__)


def units(dataset: str, **_: object) -> dict:
    if dataset != "web":
        raise KeyError(dataset)
    return {"units": sorted(episode_module().web_definitions())}


def setup(unit: str, **_: object) -> dict:
    return {"prompt": episode_module().instruction(unit)}


def monitor(trial: "episode.Episode", agent: Future[dict], location: Path) -> None:
    # Reserve the task clock and time for the bridge to acknowledge stop.
    deadline = time.monotonic() + desktop.CONTROL_SECONDS - trial.task_seconds - 10
    try:
        while not wait([agent], timeout=0.5).done:
            if trial.started.is_set():
                if trial.ended():
                    return
            elif time.monotonic() >= deadline:
                raise AgentTimeoutError("Agent did not press Start task in time")
    finally:
        if not agent.done():
            location.with_suffix(".stop").touch()


def operate(trial: "episode.Episode", link: tuple[Path, Path], prompt: str) -> dict:
    with ThreadPoolExecutor(max_workers=1) as pool:
        agent = pool.submit(desktop.run, link, prompt)
        monitor(trial, agent, link[1])
        result = agent.result()
    if result["outcome"] == "stopped":
        raise CancelledError("openSkydive stopped")
    if result["outcome"] not in ("done", "site_ended"):
        if trial.started.is_set() and trial.phase() == "resolved":
            return dict(result, evaluation=trial.grade())
        reason = result.get("failure") or result.get("waiting") or "no detail from bridge"
        raise CauseUnknownError(f"openSkydive {result['outcome']}: {reason}")
    if not trial.started.is_set():
        raise RuntimeError(f"Task did not start: {result}")
    return dict(result, evaluation=trial.grade() if result["outcome"] == "site_ended" else trial.finish())


def answer(unit: str, model: str, base_url: str, key: str, **_: object) -> dict:
    desktop.require_closed_browser()
    episode = episode_module()
    with desktop.application(model, base_url, key) as link, episode.session(unit) as trial:
        with tempfile.TemporaryDirectory() as profile:
            cmd = [str(desktop.browser()), f"--user-data-dir={profile}", "--guest", "--no-first-run",
                   "--no-default-browser-check", "--start-maximized", trial.url]
            env = {k: os.environ[k] for k in ("HOME", "PATH", "TMPDIR") if k in os.environ}
            env["HOME"] = str(desktop.native.login_home())
            with desktop.process(cmd, env) as chrome:
                if not trial.loaded.wait(12):
                    raise RuntimeError(f"Chrome did not load Start task (exit {chrome.poll()})")
                start = time.monotonic()
                result = operate(trial, link, episode.instruction(unit))
                record = dict(result, seconds=time.monotonic() - trial.origin,
                              startup=trial.origin - start, actions=trial.actions)
                return {"answer": json.dumps(record)}


def score(unit: str, answer: str, **_: object) -> dict:
    if answer:
        record = json.loads(answer)
    else:
        trial = episode_module().reset(unit)
        trial.client.get(trial.path)
        record = {"evaluation": trial.grade()}
    resolved = record["evaluation"].get("resolved")
    if type(resolved) is not bool:
        raise ValueError("Missing boolean Realtime-Bench verdict")
    return dict(reward=float(resolved), passed=resolved, detail=record)


if __name__ == "__main__":
    serve(dict(units=units, setup=setup, answer=answer, score=score))
