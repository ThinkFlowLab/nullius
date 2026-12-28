"""Run the ten Realtime-Bench 1.5 web tasks as private macOS pilots."""
import json
import os
import tempfile
import time
from importlib import import_module
from types import ModuleType
from typing import TYPE_CHECKING

from nullius.standard.protocols.jsonl import serve

if __package__:
    from . import desktop
else:
    import desktop

if TYPE_CHECKING:
    from . import episode


def episode_module() -> ModuleType:
    return import_module(".episode" if __package__ else "episode", __package__)


def units(dataset: str, **_: object) -> dict:
    if dataset != "web":
        raise KeyError(dataset)
    return {"units": sorted(episode_module().web_definitions())}


def setup(unit: str, **_: object) -> dict:
    return {"prompt": episode_module().instruction(unit)}


def answer(unit: str, model: str, base_url: str, key: str, **_: object) -> dict:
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
                result = desktop.run(link, episode.instruction(unit))
                if not trial.started.is_set():
                    raise RuntimeError(f"Task did not start: {result}")
                record = dict(result, evaluation=trial.finish(), seconds=time.monotonic() - trial.origin,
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
