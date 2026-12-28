"""Submit one launcher instruction through the installed openSkydive bridge."""
import asyncio
import json
import sys
import time
from pathlib import Path

from openskydive_bridge.app_link import AppLink, read_endpoint
from openskydive_bridge.remote_control import RemoteControl


async def submit(location: Path, prompt: str) -> None:
    agent = RemoteControl(lambda: AppLink.open(read_endpoint(location)))
    try:
        start = time.monotonic()
        result = await agent.run_task(prompt, "act", wait=False)
        steps: list[float] = []
        stop = location.with_suffix(".stop")
        while result["phase"] == "working":
            if stop.exists():
                result = await agent.stop()
                if result["phase"] == "working":
                    raise RuntimeError("openSkydive is still working after stop")
                if result["phase"] == "stopped":
                    result["phase"] = "site_ended"
                break
            await asyncio.sleep(0.1)
            result = await agent.task_status()
            steps.extend([round(time.monotonic() - start, 3)] * (len(result["steps"]) - len(steps)))
        if result["phase"] in ("paused", "waiting_for_user"):
            await agent.stop()
        print(json.dumps(dict(outcome=result["phase"], steps=steps, failure=result.get("failure"), waiting=result.get("waiting_for"))))
    finally:
        await agent.close()


if __name__ == "__main__":
    asyncio.run(submit(Path(sys.argv[1]), sys.stdin.read()))
