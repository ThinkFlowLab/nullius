import os
import subprocess
import sys
import threading
import time


def environment():
    here = dict(os.environ)
    try:
        said = subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True, text=True, timeout=10,
                              check=True, env={"XDG_RUNTIME_DIR": f"/run/user/{os.getuid()}", **here}).stdout
    except (OSError, subprocess.SubprocessError):
        return here
    session = dict(line.split("=", 1) for line in said.splitlines() if "=" in line and "=$'" not in line)
    return {**session, **{k: v for k, v in here.items() if k.startswith("COMPUTER_USE_")}} if session else here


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
while server.poll() is None:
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
reader.join(5)
with open(os.path.join(folder, "ended"), "w") as end:
    end.write(str(server.returncode))
