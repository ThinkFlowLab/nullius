import os
import signal
import subprocess
import sys
import threading
import time

END_SECONDS = 7.0
WORKER = b"computer_use_mcp.runtime"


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
        now = list(processes())
        ours = {pid for pid, _, group in now if group == leader}
        workers = {group for pid, parent, group in now if parent in ours and works(pid)}
        for group in workers | ({leader} if ours else set()):
            try:
                os.killpg(group, signal.SIGKILL)
            except OSError:
                pass
        with open(ended, "w") as said:
            said.write("killed")
    except (OSError, ValueError):
        pass


if sys.argv[1] == "--end":
    for earlier in sys.argv[2:]:
        end(earlier)
    sys.exit()

folder, command = sys.argv[1], sys.argv[2:]
with open(os.path.join(folder, "server.err"), "ab") as errors:
    server = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors,
                              cwd=os.path.expanduser("~"), env=environment())


def read():
    with open(os.path.join(folder, "out"), "ab", buffering=0) as out:
        for line in server.stdout:
            out.write(line)


reader = threading.Thread(target=read, daemon=True)
reader.start()
number = 1
try:
    while server.poll() is None:
        if os.path.exists(os.path.join(folder, "stop")):
            server.stdin.close()
            server.wait()
            break
        path = os.path.join(folder, f"in-{number}")
        if not os.path.exists(path):
            later = [int(name[3:]) for name in os.listdir(folder) if name.startswith("in-") and int(name[3:]) > number]
            if later and not os.path.exists(path):
                number = min(later)
            time.sleep(0.01)
            continue
        with open(path, "rb") as source:
            server.stdin.write(source.read())
        server.stdin.flush()
        number += 1
except OSError:
    pass
finally:
    reader.join(5)
    with open(os.path.join(folder, "ended"), "w") as said:
        said.write(str(server.poll()))
