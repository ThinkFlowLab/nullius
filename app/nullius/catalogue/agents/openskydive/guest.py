import json
import os
import signal
import subprocess
import sys
import threading
import time

END_SECONDS = 7.0
WORKER, RESET = b"computer_use_mcp.runtime", "computer_use_reset"


def environment():
    here = dict(os.environ)
    try:
        said = subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True, text=True, timeout=10,
                              check=True, env={"XDG_RUNTIME_DIR": f"/run/user/{os.getuid()}", **here}).stdout
    except (OSError, subprocess.SubprocessError):
        return here
    session = dict(line.split("=", 1) for line in said.splitlines() if "=" in line and "=$'" not in line)
    return {**session, **{k: v for k, v in here.items() if k.startswith("COMPUTER_USE_")}} if session else here


def processes():
    for name in filter(str.isdigit, os.listdir("/proc")):
        try:
            with open(f"/proc/{name}/stat", encoding="utf-8", errors="replace") as stat:
                parent, group = stat.read().rpartition(")")[2].split()[1:3]
        except (OSError, ValueError):
            continue
        yield int(name), int(parent), int(group)


def workers(leader):
    now = list(processes())
    ours = {pid for pid, _, group in now if group == leader}
    return ours, {group for pid, parent, group in now if parent in ours and works(pid)}


def kill(groups):
    for group in groups:
        try:
            os.killpg(group, signal.SIGKILL)
        except OSError:
            pass


def works(pid):
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as said:
            return WORKER in said.read().split(b"\0")
    except OSError:
        return False


def end(folder):
    ended, until = os.path.join(folder, "ended"), time.monotonic() + END_SECONDS
    try:
        open(os.path.join(folder, "stop"), "w").close()
        while not os.path.exists(ended) and time.monotonic() < until:
            time.sleep(0.02)
        if os.path.exists(ended):
            return
        with open(os.path.join(folder, "pid")) as said:
            leader = int(said.read())
        ours, theirs = workers(leader)
        kill([*theirs, *([leader] if ours else [])])
        with open(ended, "w") as said:
            said.write("killed")
    except (OSError, ValueError):
        pass


if sys.argv[1] == "--end":
    for earlier in sys.argv[2:]:
        end(earlier)
    sys.exit()

folder, quiet, command = sys.argv[1], float(sys.argv[2]), sys.argv[3:]
asked, looked, stopped = {}, time.monotonic(), 0
with open(os.path.join(folder, "server.err"), "ab") as errors:
    server = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors,
                              cwd=os.path.expanduser("~"), env=environment())


def note(line, answered):
    try:
        message = json.loads(line)
        method, ident = message.get("method"), message.get("id")
    except (ValueError, AttributeError):
        return
    if answered and method is None:
        if asked.pop(ident, None) == RESET:
            asked.clear()
    elif not answered and method == "notifications/cancelled":
        asked.pop((message.get("params") or {}).get("requestId"), None)
    elif not answered and method is not None and ident is not None:
        asked[ident] = (message.get("params") or {}).get("name")


def last_seen():
    try:
        with open(os.path.join(folder, "seen")) as seen:
            return float(seen.read())
    except (OSError, ValueError):
        return 0.0


def read():
    with open(os.path.join(folder, "out"), "ab", buffering=0) as out:
        for line in server.stdout:
            out.write(line)
            note(line, True)


reader = threading.Thread(target=read, daemon=True)
reader.start()
number = 1
try:
    while server.poll() is None:
        if os.path.exists(os.path.join(folder, "stop")):
            server.stdin.close()
            server.wait()
            break
        if asked and time.monotonic() - looked > quiet and time.monotonic() - last_seen() > quiet:
            groups, looked, stopped = workers(os.getpgrp())[1], time.monotonic(), stopped + 1
            open(os.path.join(folder, f"stopped-{stopped}"), "w").close()
            kill(groups)
        path = os.path.join(folder, f"in-{number}")
        if not os.path.exists(path):
            later = [int(name[3:]) for name in os.listdir(folder) if name.startswith("in-") and int(name[3:]) > number]
            if later and not os.path.exists(path):
                number = min(later)
            time.sleep(0.01)
            continue
        with open(path, "rb") as source:
            sent = source.read()
        looked = time.monotonic()
        for line in sent.splitlines():
            note(line, False)
        server.stdin.write(sent)
        server.stdin.flush()
        number += 1
except OSError:
    pass
finally:
    reader.join(5)
    with open(os.path.join(folder, "ended"), "w") as said:
        said.write(str(server.poll()))
