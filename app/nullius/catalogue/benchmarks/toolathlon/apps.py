"""Toolathlon's local apps, one set per machine: its mail server (Poste), Canvas and WooCommerce, which
global_preparation/deploy_containers.sh starts before each of the upstream's runs.

Each app is started by its own deployment/<app>/scripts/setup.sh with the arguments deploy_containers.sh gives
it, from a copy of the upstream without its tasks, the first time a unit needs it. deploy_containers.sh itself is
not run: before starting the apps it prunes the machine's unused Docker volumes, images and day-old containers
and kills other programs on the apps' ports. Nor is its Kind cluster made: each Kubernetes task makes its own.

Drivers share the apps: each holds them through a holder process with a shared lock, which ends with its driver
however that ends; the last one stops the apps Nullius started, with the same scripts. An app already running is
used as it is, never stopped. Files the apps' containers wrote as root are removed through a container, never
the scripts' sudo.

python3 apps.py hold FD IMAGE: until stdin closes, then let go."""
import contextlib
import fcntl
import http.client
import os
import shutil
import signal
import socket
import subprocess
import sys
import time

BASE = f"/tmp/nullius-toolathlon-apps-{os.getuid()}"
COPY = os.path.join(BASE, "upstream")              # where the apps were started from, and are stopped from
# deploy_containers.sh: each app's setup.sh arguments, to start it and to stop it
ARGS = {"poste": (["start", "true"], ["stop", "true"]),
        "canvas": (["start"], ["stop"]),
        "woocommerce": (["start", "81", "20"], ["stop"])}
SERVERS = {"emails": "poste", "canvas": "canvas", "woocommerce": "woocommerce"}     # a task's server -> its app
# the programs each setup.sh runs on this machine: Canvas's HTTPS proxy is node, its certificate openssl
TOOLS = {"poste": ("jq",), "canvas": ("node", "openssl", "curl"), "woocommerce": ("jq", "curl")}
LEFT_OUT = ("tasks", "assets", "local_binary", ".git")
SETUP_SECONDS = 3600                               # a setup.sh, its image pulls included
STOP_SECONDS = 600
READY_SECONDS = 1800                               # deploy_containers.sh's READINESS_TIMEOUT_SECONDS
HOLDER = {}


def _http(port, path="/"):
    c = http.client.HTTPConnection("localhost", port, timeout=5)
    try:
        c.request("GET", path)
        r = c.getresponse()
        return r.status, r.read(4096)
    finally:
        c.close()


def _speaks(port, say, word):
    with socket.create_connection(("localhost", port), timeout=5) as s:
        s.sendall(say)
        heard, ends = b"", time.monotonic() + 5
        while word not in heard and time.monotonic() < ends:
            part = s.recv(4096)
            if not part:
                break
            heard += part
        return word in heard


# deploy_containers.sh's readiness probes
PROBES = {"canvas": lambda: any(w in _http(10001, "/api/v1/accounts")[1] for w in (b'"status"', b'"errors"')),
          "poste": lambda: _http(10005)[0] in (200, 302) and _speaks(1143, b"a1 CAPABILITY\r\n", b"IMAP4rev1")
          and all(_speaks(p, b"EHLO healthcheck\r\n", b"ESMTP") for p in (2525, 1587)),
          "woocommerce": lambda: _http(10003)[0] in (200, 302)}


def ready(app):
    try:
        return PROBES[app]()
    except (OSError, http.client.HTTPException):
        return False


def needed(servers):
    """The apps a task's MCP servers name, in deploy_containers.sh's order."""
    return [a for a in ARGS if a in {SERVERS[s] for s in servers if s in SERVERS}]


def _base():
    os.makedirs(BASE, mode=0o700, exist_ok=True)
    st = os.lstat(BASE)
    if not os.path.isdir(BASE) or os.path.islink(BASE) or st.st_uid != os.getuid():
        raise RuntimeError(f"{BASE} is not this user's own folder")


def lock(name):
    """An open lock file of this machine's, for flock."""
    _base()
    return os.open(os.path.join(BASE, name + ".lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)


def _wipe(path, image):
    """``path`` gone, root's files with it: the apps' containers write as root."""
    if not os.path.lexists(path):
        return
    parent, name = os.path.split(path)
    subprocess.run(["docker", "run", "--rm", "--network", "none", "--label", "nullius.benchmark=toolathlon",
                    "-v", f"{parent}:/p", "--entrypoint", "rm", image, "-rf", "/p/" + name],
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=600)
    if os.path.lexists(path):
        raise RuntimeError(f"could not remove {path}")


def _copy(up, image):
    """A fresh copy of the upstream without its tasks, with the README's install step."""
    _wipe(COPY, image)
    shutil.copytree(up, COPY, symlinks=True,
                    ignore=lambda d, names: [n for n in names if os.path.samefile(d, up) and n in LEFT_OUT])
    for name in ("global_configs", "token_key_session"):     # global_preparation/install_env_minimal.sh
        shutil.copyfile(os.path.join(COPY, "configs", name + "_example.py"), os.path.join(COPY, "configs", name + ".py"))


def _tail(path, n=6):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = [ln.strip() for ln in f.read().splitlines() if ln.strip()]
    except OSError:
        return "nothing logged"
    return " | ".join(lines[-n:])[-800:] or "nothing logged"


def _started(app):
    return os.path.join(BASE, app + ".started")


def _script(app, args, env, log=None):
    """The app's setup.sh in a session of its own, run with the upstream's environment."""
    with open(log or os.devnull, "w") as f:
        return subprocess.Popen(["bash", f"deployment/{app}/scripts/setup.sh", *args], cwd=COPY, env=env,
                                stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT, start_new_session=True)


def _wait(p, ends):
    """Nothing if the script succeeded, else how it failed; past ``ends``, its session is stopped."""
    try:
        code = p.wait(max(0.0, ends - time.monotonic()))
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(p.pid, signal.SIGKILL)
        p.wait()
        return "was stopped at its time limit"
    return f"exited {code}" if code else None


def _start(apps, env, image, logs):
    """Each app's setup.sh start, side by side as deploy_containers.sh runs them; then its probe, until ready."""
    for app in apps:                                         # stopped at the end even if it fails to start
        open(_started(app), "w").close()
    if "poste" in apps:                                      # its data, else the script's cleanup asks sudo
        _wipe(os.path.join(COPY, "deployment", "poste", "data"), image)
    log = {app: os.path.join(logs, f"apps-{app}.log") for app in apps}
    running = {app: _script(app, ARGS[app][0], env, log[app]) for app in apps}
    ends = time.monotonic() + SETUP_SECONDS
    why = {app: _wait(p, ends) for app, p in running.items()}
    failed = [f"{app}'s setup.sh {w}: {_tail(log[app])}" for app, w in why.items() if w]
    if failed:
        raise RuntimeError("; ".join(failed))
    ends = time.monotonic() + READY_SECONDS
    while not all(ready(a) for a in apps):
        if time.monotonic() > ends:
            raise RuntimeError(f"not ready in {READY_SECONDS} s: {', '.join(a for a in apps if not ready(a))}")
        time.sleep(5)


def start(apps, up, env, image, logs):
    """``apps`` ready, each started where it is not, and held until this process ends."""
    gate = lock("gate")
    try:
        fcntl.flock(gate, fcntl.LOCK_EX)
        holder = HOLDER.get("p")
        if holder is None or holder.poll() is not None:
            users = lock("users")
            fcntl.flock(users, fcntl.LOCK_SH)
            try:
                HOLDER["p"] = subprocess.Popen([sys.executable, "-I", os.path.abspath(__file__), "hold", str(users), image],
                                               env=env, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                               stderr=subprocess.DEVNULL, start_new_session=True, pass_fds=[users])
            finally:
                os.close(users)
        down = [a for a in apps if not ready(a)]
        lacking = sorted({t for a in down for t in TOOLS[a] if shutil.which(t, path=env.get("PATH")) is None})
        if lacking:
            raise RuntimeError(f"{', '.join(down)} need{'s' if len(down) == 1 else ''} {' and '.join(lacking)} on PATH")
        if down:
            if not any(ready(a) for a in ARGS) or not os.path.isdir(COPY):     # none runs: start from a fresh copy
                stop(image, env)
                _copy(up, image)
            _start(down, env, image, logs)
    finally:
        os.close(gate)


def stop(image, env):
    """The apps Nullius started, each stopped by its setup.sh, and the copy removed."""
    if os.path.isdir(COPY):
        _wipe(os.path.join(COPY, "deployment", "poste", "data"), image)
        for app, (_, args) in ARGS.items():
            if os.path.exists(_started(app)):
                _wait(_script(app, args, env), time.monotonic() + STOP_SECONDS)
        _wipe(COPY, image)
    for app in ARGS:
        if os.path.exists(_started(app)):
            os.unlink(_started(app))


def hold(users, image):
    sys.stdin.buffer.read()
    gate = lock("gate")
    try:
        fcntl.flock(gate, fcntl.LOCK_EX)
        try:
            fcntl.flock(users, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:                              # another driver still holds the apps
            return
        stop(image, dict(os.environ))                        # started by start(), with the upstream's environment
    finally:
        os.close(gate)


if __name__ == "__main__":
    hold(int(sys.argv[2]), sys.argv[3])
