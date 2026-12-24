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
HOLD_SECONDS = 1.0
END_SECONDS = 30
QUIET_SECONDS = 10.0
RESET_SECONDS = 2.0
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
    _s.run({before!r}, stdin=_s.DEVNULL, stdout=_s.DEVNULL, stderr=_s.DEVNULL, timeout=60)
    _p = _s.Popen({command!r}, stdin=_s.DEVNULL, stdout=_s.DEVNULL, stderr=_s.DEVNULL, start_new_session=True,
                  env={{**_o.environ, **{variables!r}}})
    with open({folder!r} + '/pid', 'w') as _f:
        _f.write(str(_p.pid))
except FileExistsError:
    pass
with open({answer!r} + '.part', 'w') as _f:
    _j.dump({{'started': True}}, _f)
_o.replace({answer!r} + '.part', {answer!r})
"""

EXCHANGE = """import base64 as _b, json as _j, os as _o, subprocess as _s, time as _t
_d, _sent, _at, _ids = {folder!r}, _b.b64decode({sent!r}), {at!r}, {idents!r}
if _sent:
    _p = _d + '/part-%d-%d' % ({number!r}, _o.getpid())
    with open(_p, 'wb') as _f:
        _f.write(_sent)
    try:
        _o.link(_p, _d + '/in-%d' % {number!r})
    except FileExistsError:
        pass
    _o.remove(_p)
_end, _lines, _found, _over, _seen = _t.monotonic() + {seconds!r}, [], [], False, 0.0
while True:
    if _t.monotonic() - _seen > 0.5:
        _seen = _t.monotonic()
        with open(_d + '/seen.part', 'w') as _f:
            _f.write(repr(_seen))
        _o.replace(_d + '/seen.part', _d + '/seen')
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
                if 'method' not in _m and 'id' in _m:
                    _found.append(_m['id'])
    if _over or _t.monotonic() > _end or any(_i in _ids for _i in _found):
        break
    _t.sleep(0.01)
_closed = bool({last!r}) and not any(_i in _ids for _i in _found)
if _closed:
    _s.run({last!r}, stdin=_s.DEVNULL, stdout=_s.DEVNULL, stderr=_s.DEVNULL, timeout=30)
with open({answer!r} + '.part', 'w') as _f:
    _j.dump({{'lines': _lines, 'at': _at, 'answered': _found, 'closed': _closed,
              'stopped': sum(_n.startswith('stopped-') for _n in _o.listdir(_d)), 'over': _over}}, _f)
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
        self.spent, self.refused, self.loose = lambda: None, False, set()
        self.stopped, self.finished = 0, False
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
            if self.left == 0:
                self.refused = True
                self.spent()
                raise PortError("the steps are used up")
            self.in_flight = kind
            try:
                said = self.port.call("step", {"actions": [code], "files": [path]})
            except PortError:
                self._recount(kind)
                raise
            finally:
                self.in_flight = None
            self._counted(kind, said.get("steps_left", self.left))
            if said.get("done"):
                late = threading.Timer(RESET_SECONDS if kind == "reset" else 0.0, self.spent)
                late.daemon = True
                late.start()
            took = round(time.monotonic() - began, 2)
            self.slowest = max(self.slowest, took)
            self.note("step", kind=kind, seconds=took, steps_left=self.left)
            return self._file(said, path)

    def finish(self, words):
        with self.lock:
            self._counted("done", self.port.call("done", {"message": words}).get("steps_left", self.left))
            self.finished = True

    def _counted(self, kind, left):
        self.steps, self.left = self.steps + 1, left
        self.kinds[kind] = self.kinds.get(kind, 0) + 1

    def _recount(self, kind):
        try:
            left = self.port.call("info", {}, 10).get("steps_left")
        except PortError:
            return
        if left is not None and self.left is not None and left < self.left:
            self._counted(kind, left)
        if left == 0:
            self.refused = True
            self.spent()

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
            last = fields["last"] if self.given.is_set() and self.left == 1 and self.loose else []
            try:
                return self.act(EXCHANGE, kind if attempt == 0 else "wait", **{**fields, "last": last})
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
                if self.finished:
                    self.note("after_the_end", why=str(error)[:600])
                    return
                self.failed = f"{type(error).__name__}: {error}"
                self.note("driver_failed", why=self.failed[:600])
            finally:
                try:
                    connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def _driver(self, connection, lines, args, variables):
        self.rooms += 1
        guest, folder = f"{self.folder}/guest.py", f"{self.folder}/driver-{self.rooms}"
        end = ["python3", guest, "--end", folder]
        earlier = [f"{self.folder}/driver-{number}" for number in range(1, self.rooms)]
        self.act(START, "start", folder=folder, variables={**self.variables, **variables},
                 before=["python3", guest, "--end", *earlier],
                 command=["python3", guest, folder, str((self.port.about.get("pause") or 0) + QUIET_SECONDS),
                          f"{self.root}/computer-use-mcp", *args])
        self.note("driver_started", args=args, variables=variables)
        asked, closed = queue.Queue(), threading.Event()

        def read():
            try:
                for line in lines:
                    asked.put((line.decode(), json.loads(line)))
            except (OSError, ValueError):
                pass
            closed.set()
            asked.put(None)

        def tell(words):
            try:
                connection.sendall(words.encode())
            except OSError:
                closed.set()

        threading.Thread(target=read, daemon=True).start()
        waiting, calls, urgent, tools, at, number, stopped = [], {}, False, None, 0, 0, 0
        self.loose = loose = set()

        def over(ident, cut):
            kind, began, method = calls.pop(ident)
            self.note("exchange", method=method, kind=kind, cut=cut, seconds=round(time.monotonic() - began, 2))

        while True:
            try:
                item = asked.get(timeout=0 if calls else HOLD_SECONDS if urgent else None)
            except queue.Empty:
                item = ()
            if item is None or closed.is_set():
                break
            step = "wait" if calls else "cancel"
            if item:
                line, message = item
                method, ident = message.get("method"), message.get("id")
                if method == "tools/list" and tools is not None:
                    answer = json.dumps({"jsonrpc": "2.0", "id": ident, "result": tools})
                    tell(answer + "\n")
                    continue
                waiting.append(line)
                if method == "notifications/cancelled":
                    gone = (message.get("params") or {}).get("requestId")
                    if gone in calls:
                        over(gone, True)
                    urgent = True
                    continue
                if method is None:
                    urgent = True
                elif ident is None:
                    if method == "notifications/initialized" and not self.given.is_set():
                        number += 1
                        said = self.exchange("protocol", "".join(waiting) + json.dumps(TOOLS) + "\n", folder=folder,
                                             at=at, idents=[TOOLS["id"]], number=number, last=[],
                                             seconds=WINDOW_SECONDS)
                        waiting.clear()
                        at, tools = said["at"], next((m["result"] for m in map(json.loads, said["lines"])
                                                      if m.get("id") == TOOLS["id"] and "result" in m), None)
                        if said["over"] or tools is None:
                            raise PortError("the driver in the desktop did not list its tools")
                        self.ready.set()
                    continue
                else:
                    step = self._kind(message)
                    if step == "reset":
                        for cut in list(calls):
                            over(cut, True)
                    calls[ident] = (step, time.monotonic(), method)
                    if step not in ("reset", "protocol"):
                        loose.add(ident)
            number += bool(waiting)
            sent, urgent = "".join(waiting), False
            waiting.clear()
            window = WAIT_SECONDS if self.given.is_set() else WINDOW_SECONDS
            try:
                said = self.exchange(step, sent, lambda: not asked.empty(), folder=folder, at=at, idents=list(calls),
                                     number=number, seconds=window if calls else 0.0, last=end)
            except Lost:
                if any(kind == "protocol" for kind, _, _ in calls.values()):
                    raise
                result = {"content": [{"type": "text", "text": UNKNOWN}], "isError": True}
                for ident in list(calls):
                    tell(json.dumps({"jsonrpc": "2.0", "id": ident, "result": result}) + "\n")
                    over(ident, False)
                continue
            at = said["at"]
            if said["stopped"] > stopped:
                self.stopped += said["stopped"] - stopped
                stopped = said["stopped"]
                self.note("action_stopped", why="no exchange had asked for its answer")
            if said["closed"]:
                loose.clear()
            tell("".join(said["lines"]))
            for ident in said["answered"]:
                loose.discard(ident)
                if ident in calls:
                    if calls[ident][0] == "reset":
                        loose.clear()
                    over(ident, False)
            if said["over"] and calls:
                raise PortError("the driver in the desktop has ended")
        if loose and self.given.is_set():
            self.run(end, kind="end", seconds=END_SECONDS)
            loose.clear()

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
