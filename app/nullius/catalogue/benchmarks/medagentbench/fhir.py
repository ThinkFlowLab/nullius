"""The benchmark's FHIR server, the authors' image as published, one per machine.

Upstream runs one server for every task, read only: a POST is never sent to it.
Drivers share it: each has a holder process with a shared lock, which ends with
its driver however that ends, and the last one removes the container.

The server listens on a free port of 127.0.0.1. A connection the driver opens
to localhost:8080, the authors' address, goes there; any other address goes
where upstream sends it.

python3 fhir.py hold FD: until stdin closes, then let go."""
import fcntl
import os
import subprocess
import sys
import time

IMAGE = "jyxsu6/medagentbench@sha256:3fb83d7ed71c5476f9eb6212bd440a909ef7505922bbc757dc488a8fc0701966"
NAME = f"nullius-medagentbench-fhir-{os.getuid()}"
LOCK = f"/tmp/{NAME}"
READY_SECONDS = 420
GONE_SECONDS = 1800             # a busy daemon can take minutes to remove the server's written layer


def _open(path):
    return os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)


def _docker(*args, seconds=120):
    said = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=seconds, stdin=subprocess.DEVNULL)
    if said.returncode:
        raise RuntimeError(f"docker {args[0]}: {(said.stderr or said.stdout).strip()[-300:]}")
    return said.stdout.strip()


def _address():
    """The running server's host:port, else None."""
    try:
        if _docker("inspect", "-f", "{{.State.Running}} {{.Config.Image}}", NAME) == f"true {IMAGE}":
            return _docker("port", NAME, "8080/tcp").splitlines()[0]
    except RuntimeError:
        pass
    return None


def _remove():
    """The container gone, waited for: a run under its name before then is refused."""
    ends = time.monotonic() + GONE_SECONDS
    while subprocess.run(["docker", "inspect", NAME], capture_output=True, timeout=120).returncode == 0:
        subprocess.run(["docker", "rm", "-f", NAME], capture_output=True, timeout=GONE_SECONDS)
        if time.monotonic() > ends:
            raise RuntimeError(f"the last FHIR server was not removed in {GONE_SECONDS} s: docker rm -f {NAME}")
        time.sleep(2)


def _route(address):
    """Connections to localhost:8080 reach ``address``: requests', which the upstream's GETs use."""
    from urllib3.util import connection
    host, port = address.rsplit(":", 1)
    opened = getattr(connection.create_connection, "opened", connection.create_connection)

    def create_connection(where, *args, **kwargs):
        if where[0] in ("localhost", "127.0.0.1") and int(where[1]) == 8080:
            where = (host, int(port))
        return opened(where, *args, **kwargs)
    create_connection.opened = opened
    connection.create_connection = create_connection


def start(ready):
    """Start the server unless it runs, wait until ``ready()``, and hold it."""
    gate = _open(LOCK + ".gate")
    try:
        fcntl.flock(gate, fcntl.LOCK_EX)
        users = _open(LOCK + ".users")
        fcntl.flock(users, fcntl.LOCK_SH)
        try:
            holder = subprocess.Popen([sys.executable, "-I", os.path.abspath(__file__), "hold", str(users)],
                                      stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                      start_new_session=True, pass_fds=[users])
        finally:
            os.close(users)
        address = _address()
        if address is None:
            _remove()
            _docker("run", "-d", "--name", NAME, "-p", "127.0.0.1::8080", IMAGE, seconds=3600)
            address = _address()
            if address is None:
                raise RuntimeError("the FHIR server's container ended as it started")
        for name in ("no_proxy", "NO_PROXY"):          # never this machine's proxy
            hosts = [h for h in os.environ.get(name, "").split(",") if h]
            os.environ[name] = ",".join(hosts + [h for h in ("localhost", "127.0.0.1") if h not in hosts])
        _route(address)
        ends = time.monotonic() + READY_SECONDS
        while not ready():
            if time.monotonic() > ends:
                raise RuntimeError(f"the FHIR server was not ready in {READY_SECONDS} s: docker logs {NAME}")
            time.sleep(2)
        return holder
    finally:
        os.close(gate)


def hold(users):
    sys.stdin.buffer.read()
    gate = _open(LOCK + ".gate")
    fcntl.flock(gate, fcntl.LOCK_EX)
    try:
        fcntl.flock(users, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return
    _remove()


if __name__ == "__main__":
    hold(int(sys.argv[2]))
