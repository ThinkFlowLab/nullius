"""Private pilot on the upstream web application with its task clock and verifier."""
import os
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import field
from typing import ClassVar

from pydantic import ConfigDict
from pydantic.dataclasses import dataclass

from werkzeug.serving import make_server
from werkzeug.test import Client
from werkzeug.wrappers import Request, Response

sys.path.insert(0, os.environ["NULLIUS_UPSTREAM"])
from examples.desktop_agents.launch import PROMPT, task_text
from realtime_tasks.registry import web_definitions
from realtime_tasks.web.app import app


def instruction(unit: str) -> str:
    return PROMPT.replace("{task}", task_text({"instruction": web_definitions()[unit]["prompt"]}))


@dataclass(config=ConfigDict(arbitrary_types_allowed=True))
class Episode:
    task_seconds: ClassVar[int] = 300
    unit: str
    reset: dict
    loaded: threading.Event = field(default_factory=threading.Event)
    started: threading.Event = field(default_factory=threading.Event)
    actions: list[float] = field(default_factory=list)
    origin: float = 0
    url: str = ""

    @property
    def path(self) -> str:
        return self.reset["path"]

    @property
    def client(self) -> Client:
        return Client(self.serve)

    @Request.application
    def serve(self, request: Request) -> Response:
        if request.path == "/start":
            self.loaded.set()
            return Response(f'<a href="{self.path}">Start task</a>', mimetype="text/html")
        if request.full_path == self.path and not self.started.is_set():
            self.origin = time.monotonic()
            self.started.set()
        if request.path == f"/api/{self.unit}/action" and len(self.actions) < 1000:
            self.actions.append(time.monotonic() - self.origin)
        return Response.from_app(app, request.environ)

    def phase(self) -> str:
        result = self.client.get(f"/api/{self.unit}/state", query_string={"episode": self.reset["episode"]})
        if result.status_code != 200:
            raise RuntimeError(f"Realtime-Bench state returned {result.status_code}")
        return result.json["phase"]

    def ended(self) -> bool:
        # Upstream advances the world on state reads. Evaluation only reads the last frame.
        elapsed = time.monotonic() - self.origin
        return self.phase() in ("resolved", "expired") or elapsed >= self.task_seconds

    def finish(self) -> dict:
        while not self.ended():
            time.sleep(0.5)
        return self.grade()

    def grade(self) -> dict:
        query = {k: self.reset[k] for k in ("generation", "episode")}
        result = self.client.get(f"/api/evaluation/{self.unit}", query_string=query)
        if result.status_code != 200:
            raise RuntimeError(f"Realtime-Bench evaluation returned {result.status_code}")
        return result.json


def reset(unit: str) -> Episode:
    web_definitions()[unit]
    response = app.test_client().post(f"/api/reset/{unit}", json={"seed": 42})
    if response.status_code != 200:
        raise RuntimeError(f"Realtime-Bench reset returned {response.status_code}")
    return Episode(unit, response.json)


@contextmanager
def session(unit: str) -> Iterator[Episode]:
    trial = reset(unit)
    with make_server("127.0.0.1", 0, trial.serve) as server:
        trial.url = f"http://127.0.0.1:{server.server_port}/start"
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            yield trial
        finally:
            server.shutdown()
            thread.join()
