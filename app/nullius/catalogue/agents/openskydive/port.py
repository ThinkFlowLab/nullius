from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import threading
import time

CHUNK = 4 * 1024 * 1024


class PortError(Exception):
    pass


class Port:
    def __init__(self, server: dict, log, until=None):
        self.until = until
        env = {item["name"]: item["value"] for item in server.get("env") or []}
        self.process = subprocess.Popen([server["command"], *(server.get("args") or [])], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=log, env={**os.environ, **env})
        self.answers, self.arrived, self.sending = {}, threading.Condition(), threading.Lock()
        self.number, self.gone = 0, False
        threading.Thread(target=self._read, daemon=True).start()
        self._ask("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                 "clientInfo": {"name": "openskydive", "version": "1"}}, 60)
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.about = self.call("info", {}, 120)

    def _read(self):
        for line in self.process.stdout:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if isinstance(message, dict) and "id" in message and "method" not in message:
                with self.arrived:
                    self.answers[message["id"]] = message
                    self.arrived.notify_all()
        with self.arrived:
            self.gone = True
            self.arrived.notify_all()

    def _send(self, message):
        with self.sending:
            try:
                self.process.stdin.write((json.dumps(message) + "\n").encode())
                self.process.stdin.flush()
            except (OSError, ValueError) as error:
                raise PortError(f"the computer port is closed: {error}") from None

    def _ask(self, method, params, seconds):
        with self.arrived:
            self.number += 1
            number = self.number
        if self.until is not None:
            seconds = min(seconds, max(0.0, self.until - time.monotonic()))
        self._send({"jsonrpc": "2.0", "id": number, "method": method, "params": params})
        until = time.monotonic() + seconds
        with self.arrived:
            while number not in self.answers:
                left = until - time.monotonic()
                if self.gone or left <= 0:
                    raise PortError("the computer port has closed" if self.gone else
                                    f"the computer port gave no answer in {seconds:.0f} s")
                self.arrived.wait(left)
            answer = self.answers.pop(number)
        if "error" in answer:
            raise PortError(f"the computer port refused {method}: {str(answer['error'])[:300]}")
        return answer.get("result") or {}

    def call(self, tool, arguments, seconds=300.0):
        result = self._ask("tools/call", {"name": tool, "arguments": arguments}, seconds)
        text = "\n".join(block.get("text", "") for block in result.get("content") or [] if block.get("type") == "text")
        if result.get("isError"):
            raise PortError(text[:600] or f"{tool} failed")
        try:
            return json.loads(text)
        except ValueError:
            raise PortError(f"{tool} gave no JSON: {text[:200]}") from None

    def upload(self, path, name, digest=None):
        size = os.path.getsize(path)
        if digest is None:
            with open(path, "rb") as source:
                digest = hashlib.sha256(source.read()).hexdigest()
        try:
            if self.call("upload", {"path": name, "sha256": digest}).get("size") == size:
                return
        except PortError:
            pass
        sent = 0
        with open(path, "rb") as source:
            while (block := source.read(CHUNK)) or not sent:
                more = {"append": True} if sent else {"sha256": digest}
                held = self.call("upload", {"path": name, "data": base64.b64encode(block).decode(), **more}).get("size")
                sent += len(block)
                if held != sent:
                    raise PortError(f"the desktop holds {held} bytes of {name}, {sent} were sent")
                if not block:
                    break

    def close(self):
        try:
            self.process.stdin.close()
            self.process.wait(timeout=8)
        except (OSError, subprocess.TimeoutExpired):
            self.process.kill()
