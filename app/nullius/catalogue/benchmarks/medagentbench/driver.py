"""MedAgentBench's driver for the Nullius standard: the authors' code at the pinned commit, imported.

units  - the data file's ids
setup  - the authors' task loop (``MedAgentBench.start_sample``) started on the
         unit, with its own ``Session``; the prompt is its first message
turn   - the agent's message handed to that loop, through the session's
         controller as the upstream's task worker does; its answer is the next
         message
answer - the original: the authors' ``HTTPAgent``, from their configuration, in
         the same loop
score  - the authors' ``eval`` and their ``refsol.py`` (Box, by its digest), on
         what ``calculate_overall`` grades: an output with a result
oracle - the reference answers of Harbor's adapter, said through the same loop

Ours: the thread the loop runs in, the FHIR server's container (``fhir.py``).
"""
import asyncio
import concurrent.futures
import copy
import importlib
import importlib.machinery
import importlib.util
import json
import os
import sys
import threading
import time
import types
from pathlib import Path

PROTOCOL, sys.stdout = sys.stdout, sys.stderr      # the upstream prints: stdout is the protocol's
UP = os.environ["NULLIUS_UPSTREAM"]
sys.path.insert(0, UP)
for name in ("src.client", "src.client.agents"):   # without their __init__, which import FastChat and torch
    sys.modules[name] = types.ModuleType(name)
    sys.modules[name].__path__ = [os.path.join(UP, *name.split("."))]

import fhir
from nullius.standard.protocols.jsonl import serve
from src.configs import ConfigLoader
from src.server.task import Session
from src.typings import AgentContextLimitException, AgentOutput, AgentOutputStatus, InstanceFactory, SampleStatus, TaskOutput

TASK = "medagentbench-std"
REPLY_SECONDS = 10                                 # what a request keeps of its time, before its deadline, for this driver's own reply
STATE, SERVER = {}, {}


def _module(name, path):
    spec = importlib.util.spec_from_loader(name, importlib.machinery.SourceFileLoader(name, path))   # a download has no .py
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def config():
    c = ConfigLoader().load_from(os.path.join(UP, "configs/tasks/task_assembly.yaml"))[TASK]
    p = dict(c["parameters"], data_file=os.environ["NULLIUS_DATASET"])
    p["func_file"] = os.path.join(UP, p["func_file"])
    if os.environ.get("NULLIUS_OPTION_MAX_ROUND"):
        p["max_round"] = int(os.environ["NULLIUS_OPTION_MAX_ROUND"])
    return dict(c, parameters=p)


def task():
    """The authors' task, once its FHIR server answers."""
    if "task" not in SERVER:
        c = config()
        base = c["parameters"]["fhir_api_base"]
        _module("src.server.tasks.medagentbench.refsol", os.environ["NULLIUS_FILE_REFSOL"])
        utils = importlib.import_module("src.server.tasks.medagentbench.utils")
        SERVER.update(base=base, up=lambda: utils.verify_fhir_server(base))
        SERVER["holder"] = fhir.start(SERVER["up"])
        SERVER["task"] = InstanceFactory(**c).create()
    return SERVER["task"]


def index(unit):
    rows = json.loads(Path(os.environ["NULLIUS_DATASET"]).read_text())
    return next(i for i, r in enumerate(rows) if r["id"] == unit)


class Sample:
    """One task in the authors' loop, in a thread of its own."""

    def __init__(self, unit, deadline):
        self.task, self.index = task(), index(unit)
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self._run, daemon=True).start()
        self._wait(self._start(), deadline)
        self.output = self._pull(None, deadline)

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    async def _start(self):
        self.session = Session()                   # its locks belong to this loop
        self.running = self.loop.create_task(self._sample())

    async def _sample(self):
        out = await self.task.start_sample(self.index, self.session)
        await self.session.controller.env_finish(
            TaskOutput(index=self.index, status=out.status, result=out.result, history=self.session.history))

    def _pull(self, said, deadline):
        async def pull():
            return await self.session.controller.agent_pull(said)
        return self._wait(pull(), deadline)

    def _wait(self, step, deadline):
        """One answer of the loop (a GET at most), before the request's deadline."""
        wait = max(0.0, deadline - REPLY_SECONDS - time.time())
        try:
            return asyncio.run_coroutine_threadsafe(step, self.loop).result(wait)
        except concurrent.futures.TimeoutError:
            raise TimeoutError(f"the authors' loop did not answer in {int(wait)} s") from None

    @property
    def over(self):
        return self.output.status != SampleStatus.RUNNING

    def say(self, deadline, content=None, **kw):
        self.output = self._pull(AgentOutput(content=content, **kw), deadline)

    def close(self):
        self.loop.call_soon_threadsafe(self.loop.stop)


def units(dataset, setup=None, **_):
    return {"units": [r["id"] for r in json.loads(Path(os.environ["NULLIUS_DATASET"]).read_text())]}


def setup(unit, dir, deadline=None):
    for s in STATE.values():
        s.close()
    STATE.clear()
    s = STATE[unit] = Sample(unit, deadline)
    return {"prompt": s.output.history[-1].content}


def turn(unit, dir, transcript, deadline=None, **_):
    s = STATE[unit]
    if not s.over:
        s.say(deadline, transcript[-1].get("text") or "")
    return {"done": True} if s.over else {"message": s.output.history[-1].content}


def answer(unit, dir, setup, model, base_url, key, deadline=None, **_):
    if setup != "original":
        raise ValueError(f"MedAgentBench has no {setup} setup")
    globals()["setup"](unit, dir, deadline)        # a setup's unit is sent no setup
    s = STATE[unit]
    c = ConfigLoader().load_from(os.path.join(UP, "configs/agents/api_agents.yaml"))["gpt-4o-mini"]
    p = copy.deepcopy(c["parameters"])
    p["url"] = base_url.rstrip("/") + "/chat/completions"
    p["headers"]["Authorization"] = "Bearer " + key
    p["body"]["model"] = model
    for name, kind in (("temperature", float), ("max_tokens", int)):
        value = os.environ.get("NULLIUS_OPTION_" + name.upper())
        if value == "default":
            p["body"].pop(name)
        elif value:
            p["body"][name] = kind(value)
    agent = InstanceFactory(module="src.client.agents.http_agent.HTTPAgent", parameters=p).create()
    while not s.over:
        try:
            s.say(deadline, agent.inference([h.dict() for h in s.output.history]))
        except AgentContextLimitException:
            s.say(deadline, status=AgentOutputStatus.AGENT_CONTEXT_LIMIT)
    said = [h.content for h in s.output.history if h.role == "agent"]
    return {"answer": said[-1] if said else ""}


def score(unit, dir, transcript, answer, **_):
    s = STATE[unit]
    out = s.output
    grade = importlib.import_module("src.server.tasks.medagentbench.eval").eval
    passed = False
    if s.over and out.result is not None:
        if not SERVER["up"]():
            raise RuntimeError("VerifierError: the FHIR server does not answer")
        passed = grade(s.task.data[s.index], out, SERVER["base"]) is True
        if not passed and not SERVER["up"]():
            raise RuntimeError("VerifierError: the FHIR server does not answer")
    said = [h.content.strip() for h in out.history if h.role == "agent"]
    return {"reward": float(passed), "passed": passed,
            "detail": {"category": unit.split("_")[0], "status": out.status.value if s.over else "no answer",
                       "result": out.result, "steps": len(said), "steps_limit": s.task.max_round,
                       "gets": sum(m.startswith("GET") for m in said), "posts": sum(m.startswith("POST") for m in said)}}


def oracle(unit, dir, deadline=None):
    s = STATE[unit]
    sys.modules.setdefault("refsol_pkg", types.ModuleType("refsol_pkg")).refsol = \
        sys.modules["src.server.tasks.medagentbench.refsol"]
    adapter = _module("medagentbench_logic", os.environ["NULLIUS_FILE_REFERENCE"])
    case = s.task.data[s.index]
    said = adapter.run_oracle({"task_id": unit, "eval_MRN": case.get("eval_MRN"), "sol": case.get("sol"),
                               "fhir_api_base": SERVER["base"]}, Path(dir) / ".reference.json")
    for m in [h["content"] for h in said["history"] if h["role"] == "agent"] + [f"FINISH({json.dumps(said['result'])})"]:
        s.say(deadline, m)
    return {"answer": m}


if __name__ == "__main__":
    serve({"units": units, "setup": setup, "turn": turn, "answer": answer, "score": score, "oracle": oracle}, PROTOCOL)
