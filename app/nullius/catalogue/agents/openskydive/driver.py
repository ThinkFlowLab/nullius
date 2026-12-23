import json
import os
import socket
import sys
import threading

connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
connection.connect(sys.argv[1])
asked = {"args": sys.argv[2:], "env": {k: v for k, v in os.environ.items() if k.startswith("COMPUTER_USE_")}}
connection.sendall(json.dumps(asked).encode() + b"\n")


def forward():
    for line in sys.stdin.buffer:
        connection.sendall(line)
    connection.shutdown(socket.SHUT_WR)


serving = sys.argv[2:4] == ["-m", "computer_use_mcp"]
if serving:
    threading.Thread(target=forward, daemon=True).start()
for line in connection.makefile("rb"):
    if serving:
        sys.stdout.buffer.write(line)
        sys.stdout.buffer.flush()
        continue
    said = json.loads(line)
    sys.stdout.write(said["out"])
    sys.stderr.write(said["err"])
    sys.stdout.flush()
    os._exit(said["code"])
os._exit(0 if serving else 1)
