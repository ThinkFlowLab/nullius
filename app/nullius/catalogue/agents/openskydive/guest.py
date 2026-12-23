import os
import subprocess
import sys
import threading
import time

folder, command = sys.argv[1], sys.argv[2:]
with open(os.path.join(folder, "server.err"), "ab") as errors:
    server = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors,
                              cwd=os.path.expanduser("~"))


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
        time.sleep(0.01)
        continue
    with open(path, "rb") as source:
        server.stdin.write(source.read())
    server.stdin.flush()
    number += 1
reader.join(5)
with open(os.path.join(folder, "ended"), "w") as end:
    end.write(str(server.returncode))
