import json
import select
import sys
import threading
import time

import skybench


def main() -> None:
    data, page, limit = json.loads(input())
    run = skybench.Run(data)
    server = skybench.make_server(run, page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"http://127.0.0.1:{server.server_port}/{run.token}/", flush=True)
    if not run.loaded.wait(60):
        raise TimeoutError("Chromium failed to load SkyBench")
    print("ready", flush=True)
    if input() != "start":
        raise ValueError("expected start")
    run.start()
    print("started", flush=True)
    while not run.done.is_set() and time.monotonic() - run.began < limit:
        if select.select([sys.stdin], [], [], 0.1)[0]:
            break
    with run.lock:
        run.done.set()
        elapsed = (run.ended or time.monotonic()) - run.began
        record = dict(answer=run.answer, seconds=round(elapsed, 2), events=sorted(run.events))
    print(json.dumps(record), flush=True)
    server.shutdown()
    server.server_close()


if __name__ == "__main__":
    main()
