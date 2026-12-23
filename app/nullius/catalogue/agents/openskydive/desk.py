from __future__ import annotations

import base64
import json
import os
import queue
import socket
import threading
import time

from port import PortError

WAIT_SECONDS = 16.0
WINDOW_SECONDS = 100.0
LOST_MOST = 3
UNKNOWN = ("The desktop did not answer this call: it is not known whether it ran, and its input may have been sent. "
           "Look at the screen before acting again.")
LOOKS = {"Check the app": "check", "List the apps": "listing", "List the app's windows": "listing",
         "Look at the app": "look", "Look at the window": "look"}

TOOLS = {"jsonrpc": "2.0", "id": "tools-before-the-task", "method": "tools/list", "params": {}}

RUN = """import json as _j, os as _o, subprocess as _s
try:
    _r = _s.run({command!r}, stdin=_s.DEVNULL, capture_output=True, text=True, timeout={seconds!r},
                env={{**_o.environ, **{variables!r}}})
    _v = {{'code': _r.returncode, 'out': _r.stdout, 'err': _r.stderr}}
except Exception as _e:
    _v = {{'code': 1, 'out': '', 'err': type(_e).__name__ + ': ' + str(_e)}}
with open({answer!r} + '.part', 'w') as _f:
    _j.dump(_v, _f)
_o.replace({answer!r} + '.part', {answer!r})
"""

START = """import json as _j, os as _o, subprocess as _s
try:
    _o.mkdir({folder!r})
    _s.Popen({command!r}, stdin=_s.DEVNULL, stdout=_s.DEVNULL, stderr=_s.DEVNULL, start_new_session=True,
             env={{**_o.environ, **{variables!r}}})
except FileExistsError:
    pass
with open({answer!r} + '.part', 'w') as _f:
    _j.dump({{'started': True}}, _f)
_o.replace({answer!r} + '.part', {answer!r})
"""

EXCHANGE = """import base64 as _b, json as _j, os as _o, time as _t
_d, _sent, _at, _id = {folder!r}, _b.b64decode({sent!r}), {at!r}, {ident!r}
if _sent:
    _p = _d + '/part-%d-%d' % ({number!r}, _o.getpid())
    with open(_p, 'wb') as _f:
        _f.write(_sent)
    try:
        _o.link(_p, _d + '/in-%d' % {number!r})
    except FileExistsError:
        pass
    _o.remove(_p)
_end, _lines, _found, _over = _t.monotonic() + {seconds!r}, [], False, False
while not _found:
    _over = _o.path.exists(_d + '/ended')
    if _o.path.exists(_d + '/out'):
        with open(_d + '/out', 'rb') as _f:
            _f.seek(_at)
            for _line in _f:
                if not _line.endswith(b'\\n'):
                    break
                _at += len(_line)
                _lines.append(_line.decode('utf-8', 'replace'))
                try:
                    _m = _j.loads(_line)
                except ValueError:
                    continue
                _found = _found or 'method' not in _m and _m.get('id') == _id
    if _found or _over or _t.monotonic() > _end:
        break
    _t.sleep(0.01)
with open({answer!r} + '.part', 'w') as _f:
    _j.dump({{'lines': _lines, 'at': _at, 'found': _found, 'over': _over}}, _f)
_o.replace({answer!r} + '.part', {answer!r})
"""


class Lost(PortError):
    pass


class Desk:
    def __init__(self, port, root, note):
        self.port, self.root, self.note = port, root, note
        self.folder = port.about["folder"]
        self.given, self.ready = threading.Event(), threading.Event()
        self.failed, self.left = None, port.about.get("steps_left")
        self.steps, self.kinds, self.slowest, self.in_flight = 0, {}, 0.0, None
        self.rooms = self.answers = 0
        self.lock = threading.Lock()
        self.variables = {"DISPLAY": ":0"}

    def act(self, code, kind, **fields):
        with self.lock:
            self.answers += 1
            path = f"{self.folder}/answer-{self.answers}.json"
            code, began = code.format(answer=path, **fields), time.monotonic()
            if not self.given.is_set():
                try:
                    return self._file(self.port.call("prepare", {"actions": [code], "files": [path]}), path)
                except PortError as error:
                    if "the task has been given" not in str(error):
                        raise
            self.in_flight = kind
            try:
                said = self.port.call("step", {"actions": [code], "files": [path]})
            finally:
                self.in_flight = None
            self.steps += 1
            self.kinds[kind] = self.kinds.get(kind, 0) + 1
            self.left, took = said.get("steps_left", self.left), round(time.monotonic() - began, 2)
            self.slowest = max(self.slowest, took)
            self.note("step", kind=kind, seconds=took, steps_left=self.left)
            return self._file(said, path)

    @staticmethod
    def _file(said, path):
        data = (said.get("files") or {}).get(path)
        if not isinstance(data, str):
            raise Lost(f"the desktop gave no answer: {str(data)[:200]}")
        try:
            return json.loads(base64.b64decode(data))
        except ValueError:
            raise Lost("the desktop's answer is not whole") from None

    def exchange(self, kind, sent, given_up=lambda: False, **fields):
        fields["sent"] = base64.b64encode(sent.encode()).decode()
        for attempt in range(LOST_MOST):
            try:
                return self.act(EXCHANGE, kind if attempt == 0 else "wait", **fields)
            except Lost as error:
                self.note("lost", kind=kind, why=str(error)[:200])
                if given_up():
                    raise
        raise Lost(f"the desktop gave no answer {LOST_MOST} times")

    def run(self, command, variables=None, seconds=110, kind="run"):
        return self.act(RUN, kind, command=command, seconds=seconds, variables={**self.variables, **(variables or {})})

    def listen(self, path):
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(path)
        os.chmod(path, 0o600)
        listener.listen(4)

        def accept():
            while True:
                try:
                    connection, _ = listener.accept()
                except OSError:
                    return
                threading.Thread(target=self._serve, args=(connection,), daemon=True).start()

        threading.Thread(target=accept, daemon=True).start()
        return listener

    def _serve(self, connection):
        with connection, connection.makefile("rb") as lines:
            try:
                asked = json.loads(lines.readline())
                if asked["args"][:2] == ["-m", "computer_use_mcp"]:
                    self._driver(connection, lines, asked["args"][2:], asked["env"])
                else:
                    said = self.run([f"{self.root}/python", *asked["args"]], asked["env"], kind="question")
                    connection.sendall(json.dumps(said).encode() + b"\n")
            except (PortError, OSError, ValueError, KeyError) as error:
                self.failed = f"{type(error).__name__}: {error}"
                self.note("driver_failed", why=self.failed[:600])
            finally:
                try:
                    connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def _driver(self, connection, lines, args, variables):
        self.rooms += 1
        folder = f"{self.folder}/driver-{self.rooms}"
        self.act(START, "start", folder=folder, variables={**self.variables, **variables},
                 command=["python3", f"{self.folder}/guest.py", folder, f"{self.root}/computer-use-mcp", *args])
        self.note("driver_started", args=args, variables=variables)
        asked, cancelled, at, number, waiting, tools = queue.Queue(), set(), 0, 0, [], None

        def read():
            for line in lines:
                message = json.loads(line)
                if message.get("method") == "notifications/cancelled":
                    cancelled.add((message.get("params") or {}).get("requestId"))
                asked.put((line.decode(), message))
            asked.put(None)

        threading.Thread(target=read, daemon=True).start()
        while (item := asked.get()) is not None:
            line, message = item
            waiting.append(line)
            if "method" not in message or "id" not in message:
                if message.get("method") == "notifications/initialized" and not self.given.is_set():
                    number += 1
                    said = self.exchange("protocol", "".join(waiting) + json.dumps(TOOLS) + "\n", folder=folder,
                                         at=at, ident=TOOLS["id"], number=number, seconds=WINDOW_SECONDS)
                    waiting.clear()
                    at, tools = said["at"], next((m["result"] for m in map(json.loads, said["lines"])
                                                  if m.get("id") == TOOLS["id"] and "result" in m), None)
                    if said["over"] or tools is None:
                        raise PortError("the driver in the desktop did not list its tools")
                    self.ready.set()
                continue
            if message["method"] == "tools/list" and tools is not None:
                waiting.pop()
                answer = json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": tools})
                connection.sendall(answer.encode() + b"\n")
                continue
            kind, began, sent = self._kind(message), time.monotonic(), "".join(waiting)
            step_kind = kind
            waiting.clear()
            while True:
                number += bool(sent)
                try:
                    said = self.exchange(step_kind, sent, lambda: message["id"] in cancelled or not asked.empty(),
                                         folder=folder, at=at, ident=message["id"], number=number,
                                         seconds=WAIT_SECONDS if self.given.is_set() else WINDOW_SECONDS)
                except Lost:
                    if kind == "protocol":
                        raise
                    result = {"content": [{"type": "text", "text": UNKNOWN}], "isError": True}
                    line = json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}) + "\n"
                    said = {"lines": [line], "at": at, "found": True, "over": False}
                sent, at, step_kind = "", said["at"], "wait"
                connection.sendall("".join(said["lines"]).encode())
                if said["over"] and not said["found"]:
                    raise PortError("the driver in the desktop has ended")
                if said["found"] or message["id"] in cancelled or not asked.empty():
                    break
            self.note("exchange", method=message["method"], kind=kind, cut=not said["found"],
                      seconds=round(time.monotonic() - began, 2))

    @staticmethod
    def _kind(message):
        if message["method"] != "tools/call":
            return "protocol"
        params = message.get("params") or {}
        arguments = params.get("arguments") or {}
        if params.get("name") == "computer_use_reset":
            return "reset"
        if arguments.get("_baseline") == "judged":
            return "check"
        return LOOKS.get(arguments.get("title"), "agent")
