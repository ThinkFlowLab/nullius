from __future__ import annotations

import base64
import hashlib
import os
import select
import socket
import ssl
import struct
import time
from typing import List, Optional, Tuple

TEXT, BINARY, CLOSE, PING, PONG = 1, 2, 8, 9, 10
MAX_MESSAGE = 64 << 20
UNREAD_PONGS = 1 << 20
LOOK = 0.5
_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_HEAD = 64 << 10
_READS = 32
_WAIT = (BlockingIOError, InterruptedError, ssl.SSLWantReadError, ssl.SSLWantWriteError)


class ProtocolError(Exception):
    def __init__(self, code: int, why: str):
        super().__init__(why)
        self.code = code


class Rejected(Exception):
    def __init__(self, status: int, headers: list, body: bytes):
        super().__init__(f"HTTP {status}")
        self.status, self.headers, self.body = status, headers, body


def accept(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + _GUID).encode()).digest()).decode()


def wanted(headers) -> bool:
    return ((headers.get("Upgrade") or "").strip().lower() == "websocket"
            and "upgrade" in [p.strip().lower() for p in (headers.get("Connection") or "").split(",")])


def key_of(headers) -> Optional[str]:
    key = (headers.get("Sec-WebSocket-Key") or "").strip()
    try:
        whole = len(base64.b64decode(key, validate=True)) == 16
    except ValueError:
        whole = False
    return key if whole and (headers.get("Sec-WebSocket-Version") or "").strip() == "13" else None


def _masked(data, mask: bytes) -> bytes:
    n = len(data)
    if not n:
        return b""
    over = (mask * (n // 4 + 1))[:n]
    return (int.from_bytes(data, "little") ^ int.from_bytes(over, "little")).to_bytes(n, "little")


def frame(opcode: int, data: bytes, masks: bool) -> bytes:
    n, bit = len(data), 0x80 if masks else 0
    head = bytes([0x80 | opcode])
    if n < 126:
        head += bytes([bit | n])
    elif n < 1 << 16:
        head += bytes([bit | 126]) + struct.pack("!H", n)
    else:
        head += bytes([bit | 127]) + struct.pack("!Q", n)
    if not masks:
        return head + data
    mask = os.urandom(4)
    return head + mask + _masked(data, mask)


class Peer:
    def __init__(self, sock, masks: bool, early: bytes = b""):
        sock.setblocking(False)
        self.sock, self.masks = sock, masks
        self.out = bytearray()
        self.gone = False
        self.unsent: Optional[float] = None
        self.stuck: Optional[float] = None
        self.more = bool(early)
        self.closed: Optional[Tuple[Optional[int], str]] = None
        self.closing = False
        self._in = bytearray(early)
        self._kind: Optional[int] = None
        self._parts = bytearray()
        self._pinged: Optional[bytes] = None

    @property
    def ended(self) -> bool:
        return self.gone or self.closed is not None

    def send(self, opcode: int, data: bytes) -> None:
        if not self.gone and not self.closing and self.unsent is None:
            self.out += frame(opcode, data, self.masks)

    def close(self, code: Optional[int], reason: str = "") -> None:
        if self.closing:
            return
        said = reason.encode("utf-8", "replace")[:123].decode("utf-8", "ignore").encode()
        self.send(CLOSE, b"" if code is None else struct.pack("!H", code) + said)
        self.closing = True

    def _answer(self) -> None:
        if self._pinged is not None and len(self.out) < UNREAD_PONGS:
            data, self._pinged = self._pinged, None
            self.send(PONG, data)

    def flush(self) -> None:
        while not self.gone and self.unsent is None:
            self._answer()
            if not self.out:
                return
            try:
                sent = self.sock.send(bytes(self.out[:1 << 18]))
            except _WAIT:
                self.stuck = self.stuck or time.time()
                return
            except (OSError, ValueError):
                self.unsent = time.time()
                self.out.clear()
                return
            self.stuck = None
            del self.out[:sent]

    def receive(self) -> List[Tuple[int, bytes]]:
        self.more = False
        for n in range(_READS):
            try:
                got = self.sock.recv(1 << 16)
            except _WAIT:
                break
            except (OSError, ValueError):
                got = b""
            if not got:
                self.lost()
                break
            self._in += got
            self.more = n == _READS - 1
        return self._messages()

    def hung_up(self) -> bool:
        if self.gone or not hasattr(select, "poll"):
            return False
        poll = select.poll()
        poll.register(self.sock, getattr(select, "POLLRDHUP", 0))
        return bool(poll.poll(0))

    def lost(self) -> None:
        self.gone, self.more = True, False
        self.out.clear()

    def _messages(self) -> List[Tuple[int, bytes]]:
        out = []
        while self.closed is None:
            got = self._frame()
            if got is None:
                break
            fin, opcode, data = got
            if opcode == CLOSE:
                self.closed = (struct.unpack("!H", data[:2])[0] if len(data) >= 2 else None, data[2:].decode("utf-8", "replace"))
            elif opcode == PING:
                self._pinged = data
                self._answer()
            elif opcode == PONG:
                continue
            else:
                if (opcode == 0) == (self._kind is None):
                    raise ProtocolError(1002, "a message's frames came out of order")
                self._kind = self._kind or opcode
                if len(self._parts) + len(data) > MAX_MESSAGE:
                    raise ProtocolError(1009, "a message is too long")
                self._parts += data
                if fin:
                    out.append((self._kind, bytes(self._parts)))
                    self._kind = None
                    self._parts = bytearray()
        return out

    def _frame(self):
        buf = self._in
        if len(buf) < 2:
            return None
        fin, opcode, masked, n = bool(buf[0] & 0x80), buf[0] & 0x0F, bool(buf[1] & 0x80), buf[1] & 0x7F
        if buf[0] & 0x70 or opcode not in (0, TEXT, BINARY, CLOSE, PING, PONG) or masked == self.masks:
            raise ProtocolError(1002, "a frame that is not valid here")
        if opcode >= CLOSE and (not fin or n > 125):
            raise ProtocolError(1002, "a control frame that is not valid")
        at = 2
        if n >= 126:
            size = 2 if n == 126 else 8
            if len(buf) < at + size:
                return None
            n = int.from_bytes(buf[at:at + size], "big")
            at += size
        if n > MAX_MESSAGE:
            raise ProtocolError(1009, "a message is too long")
        end = at + (4 if masked else 0) + n
        if len(buf) < end:
            return None
        data = bytes(buf[end - n:end])
        if masked:
            data = _masked(data, bytes(buf[at:at + 4]))
        del buf[:end]
        return fin, opcode, data


def dial(host: str, port: int, secure: bool, path: str, headers: dict, timeout: float, context=None, stopped=lambda: False) -> Peer:
    until = time.monotonic() + timeout
    sock = socket.create_connection((host, port), timeout=timeout)
    try:
        _within(sock, until)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        if secure:
            sock = (context or ssl.create_default_context()).wrap_socket(sock, server_hostname=host)
        key = base64.b64encode(os.urandom(16)).decode()
        name = f"[{host}]" if ":" in host else host
        own = {"Host": name if port == (443 if secure else 80) else f"{name}:{port}", "Upgrade": "websocket",
               "Connection": "Upgrade", "Sec-WebSocket-Key": key, "Sec-WebSocket-Version": "13"}
        lines = [f"GET {path} HTTP/1.1"]
        for k, v in {**headers, **own}.items():
            if _unsafe(k) or _unsafe(v):
                raise ValueError(f"the header {k!r} holds a character no header may")
            lines.append(f"{k}: {v}")
        sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
        status, said, rest = _answer(sock, until, stopped)
        given = {k.lower(): v for k, v in said}
        if status != 101:
            raise Rejected(status, said, _body(sock, given, rest, until))
        if given.get("sec-websocket-accept") != accept(key) or given.get("sec-websocket-extensions"):
            raise ConnectionError("the endpoint's answer to the upgrade is not valid")
        return Peer(sock, True, rest)
    except BaseException:
        sock.close()
        raise


def _unsafe(value) -> bool:
    return any(c in str(value) for c in "\r\n\0")


def _within(sock, until: float) -> None:
    left = until - time.monotonic()
    if left <= 0:
        raise TimeoutError("the endpoint did not finish the upgrade in time")
    sock.settimeout(left)


def _answer(sock, until: float, stopped) -> tuple:
    got = bytearray()
    while b"\r\n\r\n" not in got:
        if stopped():
            raise ConnectionError("the unit was asked to stop")
        _within(sock, until)
        sock.settimeout(min(sock.gettimeout(), LOOK))
        try:
            chunk = sock.recv(4096)
        except TimeoutError:
            continue
        if not chunk or len(got) > _HEAD:
            raise ConnectionError("the endpoint closed the connection during the upgrade")
        got += chunk
    head, _, rest = bytes(got).partition(b"\r\n\r\n")
    first, *lines = head.decode("latin-1").split("\r\n")
    bits = first.split(" ", 2)
    if len(bits) < 2 or not bits[1].isdigit():
        raise ConnectionError("the endpoint did not answer in HTTP")
    pairs = [(k.strip(), v.strip()) for k, sep, v in (line.partition(":") for line in lines) if sep]
    return int(bits[1]), pairs, rest


def _body(sock, headers: dict, rest: bytes, until: float) -> bytes:
    size = headers.get("content-length") or ""
    most = min(int(size), _HEAD) if size.isdigit() else _HEAD
    until = min(until, time.monotonic() + 3)
    try:
        while len(rest) < most:
            _within(sock, until)
            chunk = sock.recv(4096)
            if not chunk:
                break
            rest += chunk
    except OSError:
        pass
    return rest[:most]
