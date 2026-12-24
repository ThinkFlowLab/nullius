from __future__ import annotations

import json
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
DRIVER, IDENTITY = (os.path.join(HERE, name) for name in ("driver.py", "runtime/identity.py"))
sys.path[:0] = [HERE, os.path.dirname(IDENTITY)]

from desk import Desk  # noqa: E402
from port import Port, PortError  # noqa: E402

START_SECONDS = 170.0
QUIET_SECONDS = 20.0
SETTLE_SECONDS = 45.0
MODEL_EVENT, MODEL_EVENT_KEPT = b"INFO llm: ", 300
TASK = "t1"
ENDS = ("done", "failed", "stopped")
READY = {"keys": "keys_ready", "pointer": "pointer_ready"}
ITERATIONS = re.compile(r"\bmax(?:imum)?[ _]iterations\b", re.I)
UNPACK = ("import os, sys, tarfile\n"
          "t = tarfile.open(sys.argv[1])\n"
          "t.extractall(sys.argv[2], **({'filter': 'fully_trusted'} "
          "if hasattr(tarfile, 'fully_trusted_filter') else {}))\n"
          "t.close()\nos.remove(sys.argv[1])")
ADJUSTMENTS = (
    {"what": "driver", "product": "a child process on the bridge's own computer",
     "here": "in the desktop, each of its calls carried by a counted step",
     "why": "the port is the desktop's only door"},
    {"what": "a driver call over 16 seconds", "product": "one call",
     "here": "one more counted step for each further 16 seconds; what the product cuts at 15 is reset only after the "
             "step under way, so the model can read that the reset was not confirmed",
     "why": "the port answers nothing else during a step"},
    {"what": "a driver call whose answer was lost", "product": "no such case",
     "here": "asked for again, twice at most; then the model reads that it is not known whether the call ran",
     "why": "a step's answer can be lost on its way"},
    {"what": "an action nobody waits for", "product": "runs until the bridge ends it",
     "here": "stopped once no step has asked for its answer for 10 seconds past the benchmark's pause",
     "why": "a run can be cut off, or its desktop stand still"},
    {"what": "the desktop's last step", "product": "no limit on them", "here": "the product is stopped after it",
     "why": "it can do nothing more, and each further model call would be paid for"},
    {"what": "the driver's Python", "product": "the bridge's own", "here": "named by OPENSKYDIVE_DRIVER_PYTHON",
     "why": "it runs in the desktop"},
    {"what": "the driver's working folder and environment", "product": "the bridge's own",
     "here": "the desktop user's home and session", "why": "the programs it opens get them"},
    {"what": "the end of a task", "product": "a word to the person",
     "here": "also the port's done, with that word, when a step is left for it",
     "why": "a benchmark may read the answer there"},
    {"what": "the overlay's replies about keys, pointer and hands", "product": "the overlay gives them",
     "here": "given at once", "why": "there is no overlay"},
    {"what": "permission questions", "product": "a person answers", "here": "the client answers, each one recorded",
     "why": "nobody is there to ask"},
)
MODEL_ADDRESS = {"what": "the model's address", "product": "the provider's own", "here": "the run's relay",
                 "why": "the run meters every call"}


class NotStarted(Exception):
    pass


class BridgeLost(Exception):
    pass


def through_loopback(url):
    parts = urllib.parse.urlsplit(url)
    if parts.hostname in ("127.0.0.1", "localhost", "::1") or parts.scheme in ("https", "wss"):
        return url
    target = (parts.hostname, parts.port or 80)
    listener = socket.create_server(("127.0.0.1", 0))

    def copy(source, sink):
        try:
            while data := source.recv(65536):
                sink.sendall(data)
        except OSError:
            pass
        for end in (source, sink):
            try:
                end.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def serve():
        while True:
            near, _ = listener.accept()
            try:
                far = socket.create_connection(target, timeout=30)
                far.settimeout(None)
            except OSError:
                near.close()
                continue
            for pair in ((near, far), (far, near)):
                threading.Thread(target=copy, args=pair, daemon=True).start()

    threading.Thread(target=serve, daemon=True).start()
    return urllib.parse.urlunsplit(parts._replace(netloc=f"127.0.0.1:{listener.getsockname()[1]}"))


def asked(given):
    streaming = given.get("OSD_STREAMING", "cascaded")
    return {"streaming": streaming, "agent": given["OSD_AGENT"], "model": given["OSD_MODEL"],
            "provider": given["OSD_PROVIDER"] if streaming == "cascaded" else None,
            "reasoning_effort": given["OSD_REASONING"], "live_reopen_at": given.get("OSD_LIVE_REOPEN", "product")}


def settings(given):
    streaming, name, model = given.get("OSD_STREAMING", "cascaded"), given["OSD_AGENT"], given["OSD_MODEL"]
    chosen, effort = {"OPENSKYDIVE_AGENT": name}, given["OSD_REASONING"]
    if effort != "default":
        chosen["OPENSKYDIVE_REASONING"] = effort
    if streaming == "end-to-end":
        if not given.get("OSD_LIVE_URL"):
            raise NotStarted("this Nullius has no live route for the model")
        if given["OSD_LIVE_REOPEN"] != "product":
            chosen["OPENSKYDIVE_LIVE_REOPEN_AT"] = given["OSD_LIVE_REOPEN"]
        return {**chosen, "OPENSKYDIVE_BRAIN": "gemini-live", "OPENSKYDIVE_LIVE_MODEL": model,
                "OPENSKYDIVE_GEMINI_URL": through_loopback(given["OSD_LIVE_URL"]), "GEMINI_API_KEY": given["OSD_KEY"]}
    base = through_loopback(given["OSD_BASE_URL"])
    if given["OSD_PROVIDER"] == "custom":
        return {**chosen, "OPENSKYDIVE_PROVIDER": "custom", "OPENSKYDIVE_MODEL": model, "OPENSKYDIVE_API_BASE": base,
                "OPENSKYDIVE_API_KEY": given["OSD_KEY"]}
    return {**chosen, "OPENSKYDIVE_PROVIDER": "openrouter", "OPENSKYDIVE_MODEL": model, "OPENSKYDIVE_GATEWAY_URL": base,
            "OPENROUTER_API_KEY": given["OSD_KEY"]}


class Trial:
    def __init__(self, agent, cwd, servers):
        self.agent, self.began = agent, time.monotonic()
        self.out = os.path.join(cwd, "openskydive")
        os.makedirs(self.out, exist_ok=True)
        self.lock, self.saving = threading.Lock(), threading.Lock()
        self.stage, self.closing = "reading the installed runtime", False
        self.bridge = self.port = self.desk = None
        self.events = queue.Queue()
        self.questions = 0
        self.asked = []
        self.record = {"schema": "nullius.openskydive/v1", "started": False, "ended": False, "cancelled": False,
                       "adjustments": [MODEL_ADDRESS, *ADJUSTMENTS]}
        self.private = tempfile.mkdtemp(prefix="osd-")
        self.servers = servers

    def open(self):
        try:
            self._open(self.servers)
        except Exception as error:
            why = f"{self.stage}: {type(error).__name__}: {error}"[:2000]
            self.save(why=why)
            raise NotStarted(why) from error

    def note(self, event, **fields):
        with self.lock, open(os.path.join(self.out, "events.jsonl"), "a", encoding="utf-8") as log:
            log.write(json.dumps({"t": round(time.time(), 3), "event": event, **fields}, ensure_ascii=False) + "\n")

    def save(self, **fields):
        with self.saving:
            self.record.update(fields)
            if self.desk is not None:
                self.record["desktop"] = {"steps": self.desk.steps, "steps_left": self.desk.left,
                                          "by_kind": dict(self.desk.kinds), "in_flight": self.desk.in_flight,
                                          "slowest_step_seconds": self.desk.slowest,
                                          "unanswered_calls": len(self.desk.loose),
                                          "stopped_actions": self.desk.stopped}
            self.record["permissions"] = {"asked": len(self.asked), "allowed": sum(a["allowed"] for a in self.asked)}
            path = os.path.join(self.out, "result.json")
            with open(path + ".part", "w", encoding="utf-8") as result:
                json.dump(self.record, result, ensure_ascii=False, indent=1)
            os.replace(path + ".part", path)

    def _open(self, servers):
        given = os.environ
        install = given["OSD_INSTALL"]
        server = next((s for s in servers if s.get("name") == "computer"), None)
        if server is None:
            raise NotStarted("the session has no computer port")
        variables = settings(given)
        with open(os.path.join(install, "runtime", "manifest.json"), encoding="utf-8") as manifest:
            built = json.load(manifest)
        self.log = open(os.path.join(self.out, "bridge.log"), "ab")
        self.stage = "opening the computer port"
        self.port = Port(server, self.log, self.began + START_SECONDS)
        root = f"{self.port.about['folder']}/runtime"
        self.desk = Desk(self.port, root, self.note)
        self.desk.spent = lambda: self.events.put({"type": "spent"})
        self.record["product"] = {"commit": built["openskydive"]["commit"], "driver": built["driver"]}
        self.record["asked"] = asked(given)
        self.record["limits"] = {"desktop_steps": self.port.about.get("steps"),
                                 "pause_seconds": self.port.about.get("pause")}
        if self.port.about.get("pause"):
            self.record["adjustments"].append({
                "what": "the time of one driver call",
                "product": "15 seconds to send input, 60 to read, 5 to confirm a reset",
                "here": f"{self.port.about['pause']:g} seconds of each go to the pause after a step",
                "why": "the benchmark pauses after every step"})
        self._desktop(install, built, root)
        self.stage = "starting the bridge and its driver"
        self._bridge(install, variables)
        self.port.until = None
        self.save(started=True, start_seconds=round(time.monotonic() - self.began, 1))

    def _desktop(self, install, built, root):
        packed = built["desktop"]
        self.stage = "sending the runtime to the desktop"
        self.port.upload(os.path.join(HERE, "guest.py"), "guest.py")
        self.port.upload(os.path.join(install, "runtime", packed["file"]), "runtime.tar", packed["sha256"])
        self.note("uploaded", seconds=round(time.monotonic() - self.began, 1))
        self.stage = "setting up the desktop"
        for command in (["python3", "-c", UNPACK, f"{self.port.about['folder']}/runtime.tar", root], [f"{root}/setup"]):
            said = self.desk.run(command)
            if said["code"] != 0:
                raise NotStarted(f"{command[0]} failed in the desktop: {(said['err'] or said['out'])[-600:]}")
        said = self.desk.run(["cat", f"{root}/runtime.json"])
        from identity import check

        check(install, json.loads(said["out"]))
        self.note("desktop_ready", seconds=round(time.monotonic() - self.began, 1))

    def _bridge(self, install, variables):
        door = os.path.join(self.private, "driver")
        self.listener = self.desk.listen(door)
        python = os.path.join(self.private, "python")
        with open(python, "w", encoding="utf-8") as script:
            script.write(f'#!/bin/sh\nexec "{sys.executable}" -I "{DRIVER}" "{door}" "$@"\n')
        os.chmod(python, 0o700)
        kept = {k: v for k, v in os.environ.items()
                if not k.startswith("OSD_") and k not in ("DISPLAY", "WAYLAND_DISPLAY")}
        for name in ("NO_PROXY", "no_proxy"):
            kept[name] = ",".join(filter(None, (kept.get(name), "127.0.0.1", "localhost")))
        self.bridge = subprocess.Popen(
            [f"{install}/.venv/bin/python", "-m", "openskydive_bridge"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, cwd=self.private,
            env={**kept, **variables, "OPENSKYDIVE_DRIVER_PYTHON": python,
                 "OPENSKYDIVE_RUN_LOGS": os.path.join(self.out, "runs")})
        self.logging = threading.Thread(target=self._keep_log, args=(self.bridge.stderr,), daemon=True)
        self.logging.start()
        threading.Thread(target=self._read, daemon=True).start()
        while not self.desk.ready.wait(0.2):
            if self.bridge.poll() is not None:
                raise NotStarted(f"the bridge ended with {self.bridge.returncode} before the task")
            if self.desk.failed:
                raise NotStarted(self.desk.failed)
            if time.monotonic() - self.began > START_SECONDS:
                raise NotStarted(f"the agent was not ready in {START_SECONDS:g} s")

    def _keep_log(self, lines):
        for line in lines:
            if line.startswith(MODEL_EVENT) and len(line) > MODEL_EVENT_KEPT:
                left = len(line) - MODEL_EVENT_KEPT
                line = line[:MODEL_EVENT_KEPT] + b" ... %d bytes left out: the run keeps each exchange\n" % left
            try:
                os.write(self.log.fileno(), line)
            except OSError:
                pass

    def _read(self):
        for line in self.bridge.stdout:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("dir") == "event":
                self.events.put(event)
        self.events.put({"type": "gone"})

    def tell(self, kind, **fields):
        line = json.dumps({"dir": "command", "type": kind, **fields}, ensure_ascii=False)
        self.bridge.stdin.write((line + "\n").encode())
        self.bridge.stdin.flush()

    def tell_or_note(self, kind, **fields):
        try:
            self.tell(kind, task=TASK, **fields)
        except OSError:
            self.note("bridge_gone", told=kind)

    def ask(self, event):
        self.questions += 1
        call = {"toolCallId": f"question-{self.questions}", "title": event.get("question") or "", "status": "pending"}
        options = [{"optionId": "yes", "name": event.get("allow") or "Allow", "kind": "allow_once"},
                   {"optionId": "no", "name": "Skip", "kind": "reject_once"}]
        asked = {"allowed": False}
        self.asked.append(asked)
        self.note("question", question=event.get("question"))
        self.save()
        outcome = (self.agent.request("session/request_permission", {
            "sessionId": self.agent.session, "toolCall": call, "options": options}) or {}).get("outcome") or {}
        allowed = outcome.get("outcome") == "selected" and outcome.get("optionId") == "yes"
        asked["allowed"] = allowed
        self.note("permission", question=event.get("question"), allowed=allowed)
        self.save()
        self.tell("answer", task=TASK, id=event["id"], allow=allowed)

    def run(self, text):
        try:
            if self.bridge.poll() is not None or self.desk.failed:
                raise NotStarted(self.desk.failed or f"the bridge ended with {self.bridge.returncode} before the task")
            self.desk.given.set()
            self.note("task")
            self.save(model=None)
            self.tell("start", task=TASK, text=text, mode="act")
        except (NotStarted, OSError) as error:
            why = f"giving the task: {type(error).__name__}: {error}"[:2000]
            self.save(started=False, why=why)
            raise NotStarted(why) from error
        shown, last, until = 0, None, None
        while last is None:
            try:
                event = self.events.get(timeout=until and max(0.0, until - time.monotonic()))
            except queue.Empty:
                event = {"type": "stopped", "task": TASK, "silent": True}
            kind = event["type"]
            if kind == "spent":
                if until is None:
                    until = time.monotonic() + QUIET_SECONDS
                    self.note("steps_used_up")
                    self.tell_or_note("stop")
            elif kind == "gone":
                last = ({"type": "cancelled", "gone": True} if self.closing or self.record["cancelled"] else
                        {"type": "failed", "reason": "the bridge ended during the task", "gone": True})
            elif event.get("task") != TASK:
                continue
            elif kind in ENDS:
                last = event
            elif kind == "confirm":
                threading.Thread(target=self.ask, args=(event,), daemon=True).start()
            elif kind in READY and event.get("active"):
                self.tell_or_note(READY[kind])
            elif kind == "hands" and event.get("state") == "busy":
                self.tell_or_note("hands_ready", agreement=event["agreement"], ok=True)
            elif kind == "task_model":
                self.save(model={"name": event.get("model"), "live": event.get("brain")})
            elif kind == "step":
                shown += 1
                self.agent.update({"sessionUpdate": "tool_call", "toolCallId": f"step-{shown}", "title": event["title"],
                                   "kind": "execute", "status": "completed"})
                self.save()
            elif kind == "paused":
                self.note("paused", reason=event.get("reason"))
        self.cut = until is not None
        self._ended(last, shown)
        self._settle()
        words = self._ended(last, shown)
        if last.get("gone") and not (self.cut or self.desk.refused or self.closing or self.record["cancelled"]):
            raise BridgeLost(words)
        if last["type"] == "done" and self.desk.left != 0 and not self.record["cancelled"]:
            try:
                self.desk.finish(words)
                self.save()
            except PortError as error:
                self.note("done_refused", why=str(error)[:300])
        self.desk.finished = True
        if words:
            self.agent.update({"sessionUpdate": "agent_message_chunk", "messageId": "last",
                               "content": {"type": "text", "text": words}})
        return "end_turn"

    def _ended(self, last, shown):
        words = last.get("summary") if last["type"] == "done" else last.get("reason") or ""
        out_of_calls = last["type"] == "failed" and ITERATIONS.search(words)
        self.save(ended=not (last.get("gone") or last.get("silent")), end=last["type"], words=words,
                  shown_steps=last.get("steps", shown),
                  seconds=round(time.monotonic() - self.began, 1),
                  limit_reached=("desktop_steps" if self.cut or self.desk.refused else
                                 "agent_iterations" if out_of_calls else None))
        if self.desk.failed and last["type"] != "done":
            self.save(why=self.desk.failed)
        return words

    def _settle(self):
        until, seen, since = time.monotonic() + SETTLE_SECONDS, self.desk.steps, time.monotonic()
        while time.monotonic() < until and time.monotonic() - since < 1.0:
            time.sleep(0.1)
            if self.desk.lock.locked() or self.desk.steps != seen:
                seen, since = self.desk.steps, time.monotonic()

    def stop(self):
        self.save(cancelled=True)
        if self.bridge is not None and self.bridge.poll() is None:
            try:
                self.tell("stop", task=TASK)
            except OSError:
                pass

    def close(self):
        if self.record["started"] and "end" not in self.record and not self.closing:
            self.closing = True
            self.save(cancelled=True)
        if self.bridge is not None:
            try:
                self.bridge.stdin.close()
                self.bridge.wait(timeout=8)
            except (OSError, subprocess.TimeoutExpired):
                self.bridge.kill()
            self.logging.join(timeout=5)
        if self.desk is not None and self.record["started"]:
            self.save()
        if self.port is not None:
            self.port.close()
        shutil.rmtree(self.private, ignore_errors=True)


class Agent:
    def __init__(self):
        self.out = os.fdopen(os.dup(1), "w", encoding="utf-8")
        os.dup2(2, 1)
        self.sending, self.waiting, self.number = threading.Lock(), {}, 0
        self.trial, self.session = None, "openskydive"

    def send(self, message):
        with self.sending:
            self.out.write(json.dumps({"jsonrpc": "2.0", **message}, ensure_ascii=False) + "\n")
            self.out.flush()

    def update(self, update):
        self.send({"method": "session/update", "params": {"sessionId": self.session, "update": update}})

    def request(self, method, params):
        self.number += 1
        number, answer = f"osd-{self.number}", queue.Queue()
        self.waiting[number] = answer
        self.send({"id": number, "method": method, "params": params})
        return answer.get()

    def handle(self, message):
        method, params = message["method"], message.get("params") or {}
        try:
            if method == "initialize":
                result = {"protocolVersion": 1, "agentCapabilities": {"loadSession": False},
                          "agentInfo": {"name": "openSkydive", "version": os.environ.get("OSD_VERSION", "")}}
            elif method == "session/new":
                if self.trial is not None:
                    raise NotStarted("one session a process")
                self.trial = Trial(self, params["cwd"], params.get("mcpServers") or [])
                self.trial.open()
                result = {"sessionId": self.session}
            elif method == "session/prompt":
                result = {"stopReason": self.trial.run("".join(block.get("text", "") for block in params["prompt"]))}
            else:
                self.send({"id": message["id"], "error": {"code": -32601, "message": f"no {method}"}})
                return
            self.send({"id": message["id"], "result": result})
        except Exception as error:
            sys.stderr.write(f"openskydive: {type(error).__name__}: {error}\n")
            words = f"{type(error).__name__}: {error}"[:1000]
            self.send({"id": message["id"], "error": {"code": -32603, "message": words}})
            if method == "session/new" and self.trial is not None and not self.trial.record["started"]:
                self.trial.close()

    def serve(self):
        for line in sys.stdin:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if "method" not in message:
                answer = self.waiting.pop(message.get("id"), None)
                if answer is not None:
                    answer.put(message.get("result"))
            elif message["method"] == "session/cancel":
                if self.trial is not None:
                    self.trial.stop()
            elif "id" in message:
                threading.Thread(target=self.handle, args=(message,), daemon=True).start()
        if self.trial is not None:
            self.trial.close()


if __name__ == "__main__":
    Agent().serve()
