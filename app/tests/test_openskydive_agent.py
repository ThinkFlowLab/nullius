import base64
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import textwrap
import threading
import time
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

from nullius import prices as price_list
from nullius.standard.contract import definitions
from nullius.standard.pages import recipe
from nullius.standard.protocols import acp
from nullius.standard.runner import payload, run

ENTRY = Path(__file__).resolve().parents[1] / "nullius/catalogue/agents/openskydive"
sys.path.insert(0, str(ENTRY))

import agent  # noqa: E402
import desk  # noqa: E402

PORT = """
import base64, json, os, subprocess, sys, time
root, steps, pause, lost = sys.argv[1], int(sys.argv[2]), float(sys.argv[3]), json.loads(sys.argv[4])
unsaid, torn = json.loads(sys.argv[5]), json.loads(sys.argv[6])
folder, given, used = root + "/agent", root + "/given", 0
os.makedirs(folder)

def run(a):
    for code in a["actions"]:
        print(code, file=open(root + "/codes", "a"))
        done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
        if done.returncode:
            raise ValueError(done.stderr[-500:])
    return {n: base64.b64encode(open(n, "rb").read()).decode() if os.path.exists(n) else None for n in a["files"]}

def call(tool, a):
    global used
    if tool == "info":
        return {"steps": steps, "steps_left": steps - used, "pause": pause, "folder": folder}
    if tool in ("upload", "prepare") and os.path.exists(given):
        raise ValueError("the task has been given: " + tool)
    if tool == "upload":
        if "data" not in a:
            raise ValueError("not held")
        with open(folder + "/" + a["path"], "ab" if a.get("append") else "wb") as f:
            f.write(base64.b64decode(a["data"]))
        return {"size": os.path.getsize(folder + "/" + a["path"])}
    if tool == "prepare":
        return {"files": run(a)}
    if used >= steps:
        raise ValueError("the steps are used up")
    if os.path.exists(root + "/done"):
        raise ValueError("the task has ended (done)")
    used += 1
    if tool == "done":
        open(root + "/done", "w").write(a["message"])
        return {"steps_left": steps - used, "done": True}
    answer = run({**a, "actions": []} if used in lost else a)
    answer = {n: None for n in answer} if used in unsaid else answer
    answer = {n: v[:8] for n, v in answer.items()} if used in torn else answer
    time.sleep(pause)
    return {"steps_left": steps - used, "done": used >= steps, "files": answer}

for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    result = {}
    if m["method"] == "tools/call":
        try:
            said = json.dumps(call(m["params"]["name"], m["params"]["arguments"]))
            result = {"content": [{"type": "text", "text": said}]}
        except Exception as e:
            result = {"content": [{"type": "text", "text": str(e)}], "isError": True}
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": result}), flush=True)
"""

DRIVER = """
import json, os, subprocess, sys, time
log = open(sys.argv[1], "a", buffering=1)
log.write(json.dumps({"args": sys.argv[2:], "prestart": os.environ.get("COMPUTER_USE_PRESTART_WORKER"),
                      "cwd": os.getcwd(), "session": os.environ.get("SESSION"),
                      "server": os.environ.get("SERVER_ONLY")}) + "\\n")
for line in sys.stdin:
    m = json.loads(line)
    log.write(json.dumps(m.get("params", {}).get("name") or m["method"]) + "\\n")
    if "id" not in m:
        continue
    code = str(m.get("params", {}).get("arguments", {}).get("code"))
    if code == "die":
        sys.exit(3)
    if code == "asks":
        print(json.dumps({"jsonrpc": "2.0", "id": "q", "method": "ping"}), flush=True)
        code = json.loads(sys.stdin.readline())["result"]
    if code == "late":
        act = "import sys, time; time.sleep(4); print(chr(34) + 'acted' + chr(34), file=open(sys.argv[2], 'a'))"
        subprocess.run([sys.executable, "-c", act, "computer_use_mcp.runtime", sys.argv[1]], start_new_session=True)
    time.sleep(float(code[6:]) if code.startswith("sleep ") else 0)
    result = {"tools": ["listed"]} if m["method"] == "tools/list" else {"said": code}
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": result}), flush=True)
"""

BRIDGE = """
import json, os, subprocess, sys
assert sys.argv[1:] == ["-m", "openskydive_bridge"], sys.argv
state = {k: v for k, v in os.environ.items() if k.startswith(("OPEN", "OSD_", "GEMINI", "DISPLAY", "NO_", "no_"))}
json.dump(state, open(os.environ["HOME"] + "/bridge.json", "w"))
print(os.getpid(), file=open(os.environ["HOME"] + "/bridge.pid", "w"))
if os.environ["OPENSKYDIVE_MODEL"] == "broken":
    sys.exit(4)
python = os.environ["OPENSKYDIVE_DRIVER_PYTHON"]
assert subprocess.run([python, "-c", "print(6 * 7)"], capture_output=True, text=True).stdout == "42\\n"
assert subprocess.run([python, "-c", "raise SystemExit(5)"]).returncode == 5
number = 0

def open_driver():
    global driver
    driver = subprocess.Popen([python, "-m", "computer_use_mcp", "--allow-global-input"],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                              env={**os.environ, "COMPUTER_USE_PRESTART_WORKER": "1"})

open_driver()

def note(method, **params):
    print(json.dumps({"jsonrpc": "2.0", "method": method, "params": params}), file=driver.stdin, flush=True)

def ask(method, wait=True, **params):
    global number
    number += 1
    line = json.dumps({"jsonrpc": "2.0", "id": number, "method": method, "params": params})
    print(line, file=driver.stdin, flush=True)
    return json.loads(driver.stdout.readline())["result"] if wait else None

def use(code, wait=True, **more):
    return ask("tools/call", wait, name="computer_use", arguments={"code": code, **more})

def say(kind, **fields):
    print(json.dumps({"dir": "event", "type": kind, "task": "t1", **fields}), flush=True)

ask("initialize")
note("notifications/initialized")
start = json.loads(sys.stdin.readline())
words = start["text"].split("\\n")[0]
logged = ["INFO llm: " + "e" * 400000, "ERROR llm: " + "f" * 5000, "INFO session: ready"]
print(*logged, sep="\\n", file=sys.stderr, flush=True)
say("task_model", model="openrouter/m", brain=False)
if words == "use":
    assert ask("tools/list") == {"tools": ["listed"]}
    use("apps", title="List the apps")
    say("step", n=1, title="Click it", dry=False)
    say("keys", active=True)
    assert json.loads(sys.stdin.readline())["type"] == "keys_ready"
    said = use("click", title="Click it")
    said = said.get("said") or said["content"][0]["text"]
    ask("tools/call", name="computer_use_reset", arguments={})
    say("done", summary="It said " + said, steps=1)
elif words == "late reset":
    use("click")
    say("done", summary="Clicked.", steps=1)
    import time
    time.sleep(2.5)
    ask("tools/call", False, name="computer_use_reset", arguments={})
elif words == "ask":
    say("confirm", id="c1", question="Send it?", allow="Send")
    say("done", summary=json.dumps(json.loads(sys.stdin.readline())["allow"]), steps=0)
elif words == "thrice":
    said = []
    for code in ("first", "second", "third", "fourth"):
        got = use(code)
        said.append(got.get("said") or "unknown")
    say("done", summary=" ".join(said), steps=4)
elif words == "cancels":
    use("never", wait=False)
    ask("tools/call", False, name="computer_use_reset", arguments={})
    while json.loads(driver.stdout.readline())["id"] != number:
        pass
    say("done", summary="cancelled", steps=1)
elif words == "wait":
    use("click", title="Click it")
    say("confirm", id="c1", question="Send it?", allow="Send")
    while json.loads(sys.stdin.readline())["type"] != "stop":
        pass
    say("stopped", steps=1)
    ask("tools/call", name="computer_use_reset", arguments={})
elif words == "deaf":
    use("click", title="Click it")
    say("confirm", id="c1", question="Send it?", allow="Send")
    say("step", n=1, title="Click it", dry=False)
    import time
    time.sleep(60)
elif words == "dies":
    say("keys", active=True)
    os._exit(1)
elif words == "cut":
    use("sleep 1.6", wait=False)
    import time
    time.sleep(0.6)
    ask("tools/call", False, name="computer_use_reset", arguments={})
    driver.stdout.readline()
    driver.stdout.readline()
    say("done", summary="cut", steps=1)
elif words == "restarts":
    import time
    use("late", wait=False)
    time.sleep(1)
    driver.kill()
    open_driver()
    ask("initialize")
    note("notifications/initialized")
    say("done", summary=use("again")["said"], steps=2)
elif words == "leaves":
    import time
    use("late", wait=False)
    time.sleep(1)
    os._exit(1)
elif words == "is cut off":
    import time
    use("late", wait=False)
    time.sleep(0.5)
    driver.kill()
    os._exit(1)
elif words == "answers":
    use("asks", wait=False)
    question = json.loads(driver.stdout.readline())
    print(json.dumps({"jsonrpc": "2.0", "id": question["id"], "result": "fine"}), file=driver.stdin, flush=True)
    say("done", summary=json.loads(driver.stdout.readline())["result"]["said"], steps=1)
elif words == "runs out":
    use("late", wait=False)
    import time
    time.sleep(0.5)
    ask("tools/call", False, name="computer_use_reset", arguments={})
    assert json.loads(sys.stdin.readline())["type"] == "stop"
    say("stopped", steps=1)
elif words == "resets last":
    use("one")
    ask("tools/call", name="computer_use_reset", arguments={})
    assert json.loads(sys.stdin.readline())["type"] == "stop"
    say("stopped", steps=2)
elif words == "holds":
    use("late", wait=False)
elif words == "takes back":
    import time
    use("click")
    note("notifications/cancelled", requestId=number)
    time.sleep(2.5)
    say("done", summary="taken back", steps=1)
elif words in ("goes on", "is deaf"):
    use("one")
    use("two")
    assert json.loads(sys.stdin.readline())["type"] == "stop"
    if words == "goes on":
        say("stopped", steps=2)
elif words == "iterations":
    say("failed", reason="Max iterations reached without completion", detail="nothing changed")
elif words == "gone":
    sys.exit(0)
elif words == "driver":
    use("die", wait=False)
    say("failed", reason="driver: " + repr(driver.stdout.readline()), detail="nothing changed")
sys.stdin.read()
"""

IDENTITY = """
def check(install, theirs):
    if theirs != {"driver": "same"}:
        raise ValueError("the desktop's driver differs")
"""


class AgentTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        for name in ("home", "work", "desk", "entry/runtime", "install/runtime", "install/.venv/bin", "runtime", "bin"):
            (self.root / name).mkdir(parents=True)
        for name in ("agent.py", "desk.py", "driver.py", "guest.py", "port.py"):
            shutil.copy(ENTRY / name, self.root / "entry" / name)
        for name, text in {"port.py": PORT, "driver.py": DRIVER, "bridge.py": BRIDGE,
                           "entry/runtime/identity.py": IDENTITY}.items():
            (self.root / name).write_text(textwrap.dedent(text))
        self.program("install/.venv/bin/python", f'exec {sys.executable} "{self.root}/bridge.py" "$@"')
        self.program("runtime/python", f'exec {sys.executable} "$@"')
        self.program("runtime/computer-use-mcp",
                     f'exec {sys.executable} "{self.root}/driver.py" "{self.root}/driver.jsonl" "$@"')
        self.program("runtime/setup", "true")
        self.program("bin/systemctl", 'echo "SESSION=desk"; echo "PATH=$PATH"')
        self.pack({"driver": "same"})

    def program(self, name, text):
        (self.root / name).write_text(f"#!/bin/sh\n{text}\n")
        (self.root / name).chmod(0o755)

    def pack(self, runtime):
        (self.root / "runtime/runtime.json").write_text(json.dumps(runtime))
        packed = self.root / "install/runtime/desktop.tar.gz"
        with tarfile.open(packed, "w:gz") as archive:
            for path in (self.root / "runtime").iterdir():
                archive.add(path, path.name)
        digest = hashlib.sha256(packed.read_bytes()).hexdigest()
        (self.root / "install/runtime/manifest.json").write_text(json.dumps({
            "openskydive": {"commit": "c0"}, "driver": {"id": "d0"},
            "desktop": {"file": packed.name, "sha256": digest}}))

    def client(self, grant=None, **changed):
        env = {"PATH": f"{self.root}/bin:{os.environ['PATH']}", "SERVER_ONLY": "1",
               "HOME": str(self.root / "home"), "DISPLAY": ":99",
               "PYTHONDONTWRITEBYTECODE": "1",
               "OSD_INSTALL": str(self.root / "install"), "OSD_AGENT": "jiuwen",
               "OSD_MODEL": "m", "OSD_PROVIDER": "openrouter", "OSD_BASE_URL": "http://127.0.0.1:9/u/v1",
               "OSD_KEY": "k", "OSD_REASONING": "default", "OSD_STREAMING": "cascaded",
               "OSD_LIVE_REOPEN": "product", **changed}
        client = acp.Client([sys.executable, str(self.root / "entry/agent.py")], env, str(self.root / "agent.log"),
                            cwd=str(self.root / "work"), grant=self.grant if grant is None else grant).start()
        self.addCleanup(client.close)
        return client

    grant = True

    pause, lost, unsaid, torn = 0, [], [], []

    def session(self, client, steps=20):
        return client.new_session(str(self.root / "work"), [
            {"name": "computer", "command": sys.executable,
             "args": [str(self.root / "port.py"), str(self.root / "desk"), str(steps), str(self.pause),
                      json.dumps(self.lost), json.dumps(self.unsaid), json.dumps(self.torn)]}])

    def run_task(self, words, steps=20, **changed):
        client = self.client(**changed)
        session = self.session(client, steps)
        (self.root / "desk/given").touch()
        turn = client.prompt(session, words + "\n\nThe password is x.", timeout=60)
        return turn, self.result()

    def lost_in(self, words, steps=20):
        with self.assertRaisesRegex(acp.AgentFailed, "the bridge ended during the task"):
            self.run_task(words, steps)
        return self.result()

    def until(self, ready, seconds=30):
        end = time.monotonic() + seconds
        while not ready():
            self.assertLess(time.monotonic(), end, "it did not happen in time")
            time.sleep(0.05)

    def events(self):
        path = self.root / "work/openskydive/events.jsonl"
        lines = path.read_text().splitlines() if path.exists() else []
        return [json.loads(line)["event"] for line in lines]

    def result(self):
        return json.loads((self.root / "work/openskydive/result.json").read_text())

    def driver(self):
        return [json.loads(line) for line in (self.root / "driver.jsonl").read_text().splitlines()]

    def test_the_product_bridge_works_on_the_desktop_through_counted_steps(self):
        turn, result = self.run_task("use")
        self.assertEqual((turn.text, turn.stop), ("It said click", "end_turn"))
        self.assertEqual(result["desktop"]["by_kind"], {"listing": 1, "agent": 1, "reset": 1, "done": 1})
        self.assertEqual((result["desktop"]["steps"], result["desktop"]["steps_left"]), (4, 16))
        self.assertEqual((result["started"], result["ended"], result["end"], result["limit_reached"]),
                         (True, True, "done", None))
        self.assertEqual((result["product"], result["model"]["name"]),
                         ({"commit": "c0", "driver": {"id": "d0"}}, "openrouter/m"))
        self.assertEqual(self.driver(), [{"args": ["--allow-global-input"], "prestart": "1",
                                          "cwd": os.path.realpath(self.root / "home"), "session": "desk",
                                          "server": None}, "initialize",
                                         "notifications/initialized", "tools/list", "computer_use", "computer_use",
                                         "computer_use_reset"])
        self.assertTrue(all(set(a) == {"what", "product", "here", "why"} for a in result["adjustments"]))
        self.assertIn("driver", [a["what"] for a in result["adjustments"]])

    def test_a_desktop_without_a_session_manager_keeps_the_environment_it_has(self):
        self.program("bin/systemctl", "exit 1")
        self.run_task("use")
        self.assertEqual((self.driver()[0]["session"], self.driver()[0]["server"]), (None, "1"))

    def test_the_bridge_gets_the_products_settings_and_none_of_this_machines_desktop(self):
        self.run_task("use")
        given = json.loads((self.root / "home/bridge.json").read_text())
        others = ("NO_", "no_", "OPENSKYDIVE_DRIVER_PYTHON", "OPENSKYDIVE_RUN_LOGS")
        self.assertEqual({k: v for k, v in given.items() if not k.startswith(others)}, {
            "OPENSKYDIVE_AGENT": "jiuwen", "OPENSKYDIVE_PROVIDER": "openrouter", "OPENSKYDIVE_MODEL": "m",
            "OPENSKYDIVE_GATEWAY_URL": "http://127.0.0.1:9/u/v1", "OPENROUTER_API_KEY": "k"})

    def test_the_reasoning_effort_reaches_the_product_where_it_has_one(self):
        result = self.run_task("use", OSD_REASONING="low")[1]
        given = json.loads((self.root / "home/bridge.json").read_text())
        self.assertEqual((given["OPENSKYDIVE_REASONING"], result["asked"]["reasoning_effort"]), ("low", "low"))
        self.assertEqual(result["asked"]["provider"], "openrouter")

    def test_a_proxy_never_stands_between_the_bridge_and_loopback(self):
        self.run_task("use", HTTP_PROXY="http://proxy:1", NO_PROXY="relay")
        given = json.loads((self.root / "home/bridge.json").read_text())
        self.assertEqual((given["NO_PROXY"], given["no_proxy"]), ("relay,127.0.0.1,localhost", "127.0.0.1,localhost"))

    def test_the_log_leaves_out_the_bodies_of_model_events_alone(self):
        self.run_task("use")
        lines = (self.root / "work/openskydive/bridge.log").read_text().splitlines()
        event = next(line for line in lines if line.startswith("INFO llm: "))
        self.assertLess(len(event), 400)
        self.assertIn("bytes left out", event)
        self.assertIn("ERROR llm: " + "f" * 5000, lines)
        self.assertIn("INFO session: ready", lines)

    def test_end_to_end_gives_the_task_to_the_live_session(self):
        for reopen, more in (("product", {}), ("70000", {"OPENSKYDIVE_LIVE_REOPEN_AT": "70000"})):
            with self.subTest(reopen=reopen):
                self.assertEqual(agent.settings({
                    "OSD_STREAMING": "end-to-end", "OSD_AGENT": "jiuwen", "OSD_MODEL": "gemini-4-live", "OSD_KEY": "k",
                    "OSD_LIVE_URL": "ws://127.0.0.1:9/u/live", "OSD_LIVE_REOPEN": reopen, "OSD_REASONING": "default",
                    "OSD_PROVIDER": "openrouter"}), {
                        "OPENSKYDIVE_AGENT": "jiuwen", "OPENSKYDIVE_BRAIN": "gemini-live",
                        "OPENSKYDIVE_LIVE_MODEL": "gemini-4-live", "OPENSKYDIVE_GEMINI_URL": "ws://127.0.0.1:9/u/live",
                        "GEMINI_API_KEY": "k", **more})

    LIVE = "openskydive@16a17a4"
    ALONE = (({"streaming": "end-to-end", "agent": "classic"}, "agent: classic works only with streaming=cascaded"),
             ({"streaming": "end-to-end", "model_settings": "custom"}, "model_settings: custom works only with streaming=cascaded"),
             ({"streaming": "end-to-end", "reasoning_effort": "low"},
              "reasoning_effort: low works only with streaming=cascaded and model_settings=openrouter"),
             ({"live_reopen_at": "70000"}, "live_reopen_at: 70000 works only with streaming=end-to-end"))

    def test_a_setting_its_mode_cannot_use_is_refused_before_the_run(self):
        ours = definitions.find(definitions.load("agent", every=True)[0], self.LIVE)
        bench = next(d for d in definitions.load("benchmark")[0] if d["key"] == "osworld1")
        for options, why in (*self.ALONE, ({"model_settings": "custom", "reasoning_effort": "low"}, "and model_settings=openrouter")):
            provider = "google" if options.get("streaming") == "end-to-end" else "openrouter"
            with self.subTest(options=options):
                with self.assertRaisesRegex(run.Refused, why):
                    run.Run(bench, ours, model="m", provider=provider, jobs_root=str(self.root), name="x", backend="container",
                            options=options, env={"OPENROUTER_API_KEY": "k", "GOOGLE_API_KEY": "k"})
                made = recipe.compile({"version": 1, "harness": "standard", "name": "x", "benchmark": "osworld1", "datasets": ["test_small"],
                                       "others": [self.LIVE], "model": "m", "backend": "container", "provider": provider,
                                       "options": {self.LIVE: options}})
                self.assertTrue([e for e in made["errors"] if why in e["message"]], made["errors"])

    def test_the_mode_that_works_today_stays_the_default_and_the_other_version_is_named(self):
        every = definitions.load("agent", every=True)[0]
        for ref in ("openskydive", "openskydive@e4a7bbe"):
            entry = definitions.find(every, ref)
            self.assertEqual((entry["_version"], entry["model"]["apis"]), ("e4a7bbe", ["chat"]))
            self.assertNotIn("live", entry["install"]["commands"][0])
            self.assertIn("openskydive@16a17a4 has it", definitions.options_of(entry, {"streaming": "end-to-end"})[1][0])
        given = {"OSD_AGENT": "jiuwen", "OSD_MODEL": "m", "OSD_KEY": "k", "OSD_REASONING": "default", "OSD_PROVIDER": "openrouter",
                 "OSD_BASE_URL": "http://127.0.0.1:9/v1"}
        self.assertEqual((agent.asked(given)["provider"], agent.asked(given)["streaming"]), ("openrouter", "cascaded"))
        self.assertIsNone(agent.asked({**given, "OSD_STREAMING": "end-to-end"})["provider"])
        self.assertEqual(agent.settings(given), agent.settings({**given, "OSD_STREAMING": "cascaded", "OSD_LIVE_REOPEN": "product"}))
        self.assertEqual(set(definitions.find(every, "openskydive")["model"]["env"]), {"OSD_BASE_URL", *(set(given) - {"OSD_BASE_URL"})})

    def test_the_builder_asks_for_the_prices_a_live_session_needs(self):
        base = {"version": 1, "harness": "standard", "name": "x", "benchmark": "osworld1", "datasets": ["test_small"], "others": [self.LIVE],
                "model": "gemini-4-live", "backend": "container", "provider": "google", "max_usd": 5}
        short = {"input": 0.75, "output": 4.5}
        for options, row, said in (({"streaming": "end-to-end"}, short, True), ({"streaming": "end-to-end"}, {**short, **dict.fromkeys(price_list.LIVE, 1.0)}, False),
                                   ({}, short, False)):
            with self.subTest(options=options, row=row):
                made = recipe.compile({**base, "options": {self.LIVE: options}, **({} if options else {"provider": "openrouter"})},
                                      unpriced=lambda models: [], unheard=lambda model: price_list.unheard(row))
                self.assertEqual(any("prices of pictures and sound for gemini-4-live" in e["message"] for e in made["errors"]), said, made["errors"])

    def test_a_live_run_with_a_cap_finds_googles_own_name_in_the_price_list(self):
        ours = definitions.find(definitions.load("agent", every=True)[0], self.LIVE)
        bench = next(d for d in definitions.load("benchmark")[0] if d["key"] == "osworld1")
        listed = {"gemini/gemini-4-live": {"input": 0.75, "output": 4.5, "image_input": 1.0, "audio_input": 3.0, "audio_output": 12.0}}
        with mock.patch.object(price_list, "load", lambda env=None: {"models": listed, "own": {}, "from": "x", "on": "y"}):
            made = run.Run(bench, ours, model="gemini-4-live", provider="google", jobs_root=str(self.root), name="x", backend="container",
                           options={"streaming": "end-to-end"}, env={"GOOGLE_API_KEY": "k"}, max_usd=5)
            self.assertEqual(made.prices["gemini-4-live"], listed["gemini/gemini-4-live"])
            self.assertEqual(made.prices_record()["models"]["gemini-4-live"]["source"], "list")

    def test_a_price_of_ones_own_under_googles_name_is_said_to_be_ones_own(self):
        whole = {"input": 1, "output": 2, "image_input": 1, "audio_input": 1, "audio_output": 1}
        ours = definitions.find(definitions.load("agent", every=True)[0], self.LIVE)
        bench = next(d for d in definitions.load("benchmark")[0] if d["key"] == "osworld1")
        with mock.patch.object(price_list, "load", lambda env=None: {"models": {}, "own": {"gemini/gemini-4-live": whole}, "from": None, "on": None}):
            made = run.Run(bench, ours, model="gemini-4-live", provider="google", jobs_root=str(self.root), name="x", backend="container",
                           options={"streaming": "end-to-end"}, env={"GOOGLE_API_KEY": "k"}, max_usd=5)
            self.assertEqual(made.prices_record()["models"]["gemini-4-live"]["source"], "own")

    def test_proving_an_agents_ports_refuses_a_provider_its_first_mode_cannot_use(self):
        for provider, fits in (("openrouter", True), ("google", False)):
            made = recipe.conformance("agent", self.LIVE, model="m", provider=provider, unsandboxed=True, stamp="s")
            self.assertEqual(not any("does not serve what" in e for e in made["errors"]), fits, made["errors"])

    def test_only_a_priced_live_model_is_found_without_googles_prefix(self):
        whole = {"input": 1, "output": 2, "image_input": 1, "audio_input": 1, "audio_output": 1}
        listed = {"gemini/free": {"input": 0.0, "output": 0.0}, "gemini/free-live": dict.fromkeys(whole, 0.0), "gemini/chat": {"input": 1, "output": 2},
                  "gemini/live": whole, "gemini/both": whole, "both": {"input": 3, "output": 4}}
        with mock.patch.object(price_list, "load", lambda env=None: {"models": listed, "own": {}, "from": "x", "on": "y"}):
            rows = price_list.table()
        self.assertEqual(set(rows) - set(listed), {"live"})
        self.assertEqual(rows["both"], listed["both"])

    def test_each_mode_runs_only_on_a_provider_that_serves_it(self):
        entry = definitions.find(definitions.load("agent", every=True)[0], self.LIVE)
        env = {name: "k" for name in ("OPENROUTER_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY")}
        for mode, serves, lacks in (("cascaded", "openrouter", "google"), ("end-to-end", "google", "openrouter")):
            with self.subTest(mode=mode):
                speaking = definitions.spoken_with(entry, {"streaming": mode})
                run.key_header(serves, speaking, env)
                with self.assertRaisesRegex(run.Refused, "does not serve"):
                    run.key_header(lacks, speaking, env)

    def test_the_builders_command_and_a_run_agree_on_each_modes_provider(self):
        key = json.loads((ENTRY / "agent.json").read_text())["key"]
        agents = [d["_ref"] for d in definitions.load("agent", every=True)[0] if d["_ref"] == self.LIVE]
        self.assertEqual(len(agents), 1, key)
        base = {"version": 1, "harness": "standard", "name": "x", "benchmark": "osworld1", "datasets": ["test_small"],
                "others": agents, "model": "m", "backend": "container"}
        for mode, serves, lacks in (("cascaded", "openrouter", "google"), ("end-to-end", "google", "openrouter")):
            for provider, fits in ((serves, True), (lacks, False)):
                with self.subTest(mode=mode, provider=provider):
                    made = recipe.compile(dict(base, provider=provider, options={agents[0]: {"streaming": mode}}))
                    refused = [e for e in made["errors"] if "does not serve what openSkydive" in e["message"]]
                    self.assertEqual(not refused, fits, made["errors"])

    def test_a_run_is_refused_before_it_starts_on_a_provider_its_mode_cannot_use(self):
        ours = definitions.find(definitions.load("agent", every=True)[0], self.LIVE)
        bench = next(d for d in definitions.load("benchmark")[0] if d["key"] == "osworld1")
        keys = {"OPENROUTER_API_KEY": "k", "GOOGLE_API_KEY": "k"}
        for mode, lacks in (("cascaded", "google"), ("end-to-end", "openrouter")):
            with self.subTest(mode=mode), self.assertRaisesRegex(run.Refused, "does not serve what openskydive"):
                run.Run(bench, ours, model="m", provider=lacks, jobs_root=str(self.root), name="x", backend="container",
                        options={"streaming": mode}, env=keys)

    def test_a_question_is_put_to_the_client_and_its_answer_is_recorded(self):
        for self.grant in (True, False):
            with self.subTest(grant=self.grant):
                self.setUp()
                turn, result = self.run_task("ask")
                self.assertEqual(turn.text, "true" if self.grant else "false")
                self.assertEqual(result["permissions"], {"asked": 1, "allowed": int(self.grant)})
                self.assertIn("Send it?", [e["update"].get("toolCall", {}).get("title") for e in turn.events])

    def test_the_products_answer_reaches_the_benchmark(self):
        turn, result = self.run_task("use")
        self.assertEqual((self.root / "desk/done").read_text(), "It said click")
        self.assertEqual((result["desktop"]["steps"], result["desktop"]["steps_left"]), (4, 16))
        self.setUp()
        self.run_task("iterations")
        self.assertFalse((self.root / "desk/done").exists())

    def test_what_the_product_does_after_the_end_is_no_failure(self):
        client = self.client()
        session = self.session(client)
        (self.root / "desk/given").touch()
        self.assertEqual(client.prompt(session, "late reset", timeout=60).text, "Clicked.")
        self.until(lambda: "after_the_end" in self.events())
        self.assertNotIn("driver_failed", self.events())
        self.assertIsNone(self.result().get("why"))
        self.setUp()
        client = self.client()
        session = self.session(client, steps=1)
        (self.root / "desk/given").touch()
        client.prompt(session, "late reset", timeout=60)
        self.until(lambda: "after_the_end" in self.events())
        self.assertNotIn("driver_failed", self.events())

    def test_the_products_call_ceiling_is_told_apart(self):
        turn, result = self.run_task("iterations")
        self.assertEqual((result["end"], result["limit_reached"]), ("failed", "agent_iterations"))

    def test_used_up_steps_are_told_apart(self):
        turn, result = self.run_task("driver", steps=1)
        self.assertEqual((result["limit_reached"], result["end"]), ("desktop_steps", "failed"))

    def test_a_driver_that_ends_is_seen_by_the_bridge(self):
        turn, result = self.run_task("driver")
        self.assertEqual((turn.text, result["ended"]), ("driver: ''", True))

    def test_a_bridge_that_ends_during_the_task_is_recorded(self):
        result = self.lost_in("gone")
        self.assertEqual((result["started"], result["ended"], result["end"]), (True, False, "failed"))

    def test_a_bridge_that_ends_before_the_task_is_given_is_recorded(self):
        client = self.client()
        session = self.session(client)
        bridge = int((self.root / "home/bridge.pid").read_text())
        os.kill(bridge, signal.SIGKILL)
        self.until(lambda: not self.alive(bridge))
        with self.assertRaisesRegex(acp.AgentFailed, "before the task"):
            client.prompt(session, "use", timeout=30)
        self.assertEqual((self.result()["started"], self.result()["ended"]), (False, False))
        self.assertIn("giving the task", self.result()["why"])

    def cut_off(self, client):
        session = self.session(client)
        (self.root / "desk/given").touch()
        with self.assertRaises(acp.Timeout):
            client.prompt(session, "wait", timeout=6)
        return self.result()

    def test_a_turn_the_client_cuts_off_leaves_its_true_record(self):
        self.pause = 3
        result = self.cut_off(self.client(grant=False))
        self.assertEqual((result["cancelled"], result["ended"], result["end"]), (True, True, "stopped"))
        self.assertGreaterEqual(result["desktop"]["by_kind"]["agent"], 1)
        self.assertEqual(result["permissions"], {"asked": 1, "allowed": 0})

    def test_a_bridge_deaf_to_the_stop_still_leaves_what_was_done(self):
        client = self.client()
        session = self.session(client)
        (self.root / "desk/given").touch()
        with self.assertRaises(acp.Timeout):
            client.prompt(session, "deaf", timeout=8)
        result = self.result()
        self.assertEqual((result["cancelled"], result["ended"], result.get("end")), (True, False, None))
        self.assertEqual((result["desktop"]["steps"], result["permissions"]), (1, {"asked": 1, "allowed": 1}))

    def test_a_client_that_just_leaves_is_not_a_failure_of_the_product(self):
        client = self.client(grant=False)
        session = self.session(client)
        (self.root / "desk/given").touch()
        turn = threading.Thread(target=lambda: self.quietly(client, session), daemon=True)
        turn.start()
        self.until(lambda: "question" in self.events())
        client.close()
        turn.join(10)
        result = self.result()
        self.assertEqual((result["cancelled"], result["ended"]), (True, False))
        self.assertIn(result.get("end"), (None, "cancelled"))
        self.assertNotIn("bridge ended", result.get("words") or "")

    @staticmethod
    def quietly(client, session, words="wait"):
        try:
            client.prompt(session, words, timeout=60)
        except Exception:
            pass

    def test_a_bridge_that_dies_as_it_is_answered_is_recorded(self):
        result = self.lost_in("dies")
        self.assertEqual((result["words"], result["ended"], result["cancelled"]),
                         ("the bridge ended during the task", False, False))

    def test_a_question_nobody_answers_is_in_the_record(self):
        client = self.client()
        client._serve = lambda method, params: threading.Event().wait()
        result = self.cut_off(client)
        self.assertEqual((result["cancelled"], result["permissions"]), (True, {"asked": 1, "allowed": 0}))
        events = (self.root / "work/openskydive/events.jsonl").read_text()
        self.assertEqual((events.count('"event": "question"'), events.count('"event": "permission"')), (1, 0))

    def test_a_step_that_did_not_run_is_asked_for_again(self):
        self.lost = [2]
        turn, result = self.run_task("use")
        self.assertEqual((turn.text, result["desktop"]["by_kind"]),
                         ("It said click", {"listing": 1, "agent": 1, "wait": 1, "reset": 1, "done": 1}))
        self.assertEqual(self.driver().count("computer_use"), 2)

    def test_an_action_whose_answer_was_lost_or_torn_is_not_done_again(self):
        for name in ("unsaid", "torn"):
            with self.subTest(name=name):
                self.setUp()
                self.unsaid, self.torn = [], []
                setattr(self, name, [2])
                turn, result = self.run_task("use")
                self.assertEqual((turn.text, result["desktop"]["by_kind"]),
                                 ("It said click", {"listing": 1, "agent": 1, "wait": 1, "reset": 1, "done": 1}))
                self.assertEqual(self.driver().count("computer_use"), 2)

    def test_the_driver_goes_on_after_any_number_of_lost_calls(self):
        self.lost = list(range(1, 10))
        turn, result = self.run_task("thrice")
        self.assertEqual(turn.text, "unknown unknown unknown fourth")
        self.assertEqual(self.driver()[-1], "computer_use")

    def test_a_call_given_up_while_it_was_lost_is_not_delivered(self):
        self.lost, self.pause = [1], 1
        turn, result = self.run_task("cancels")
        self.assertEqual((turn.text, self.driver()[-1]), ("cancelled", "computer_use_reset"))
        self.assertNotIn("computer_use", self.driver())

    def exchanged(self, number, words, late=0.0):
        code = desk.EXCHANGE.format(folder=str(self.root), sent=base64.b64encode(words.encode()).decode(), at=0,
                                    idents=[1], number=number, seconds=0.0, last=[],
                                    answer=f"{self.root}/said-{number}")
        delivery = "    try:\n        _o.link"
        self.assertEqual(code.count(delivery), 1)
        code = code.replace(delivery, f"    _t.sleep({late})\n{delivery}")
        return subprocess.Popen([sys.executable, "-c", code])

    def test_a_late_first_process_changes_nothing(self):
        first = self.exchanged(1, "one", late=1.5)
        time.sleep(0.5)
        again, second = self.exchanged(1, "one"), self.exchanged(2, "two", late=1.5)
        for process in (first, again, second):
            self.assertEqual(process.wait(10), 0)
        self.assertEqual([(self.root / f"in-{n}").read_text() for n in (1, 2)], ["one", "two"])
        self.assertEqual(list(self.root.glob("part-*")), [])

    def test_a_driver_is_started_once_however_often_the_desktop_is_told(self):
        code = desk.START.format(folder=str(self.root / "driver-1"), answer=str(self.root / "said"), variables={},
                                 before=["true"], command=["sh", "-c", f"echo started >> {self.root}/starts"])
        for _ in range(3):
            subprocess.run([sys.executable, "-c", code], check=True)
        time.sleep(1)
        self.assertEqual((self.root / "starts").read_text(), "started\n")

    def short_steps(self, quiet="1.0"):
        for name, was, now in (("desk.py", "WAIT_SECONDS = 16.0", "WAIT_SECONDS = 1.0"),
                               ("desk.py", "QUIET_SECONDS = 10.0", f"QUIET_SECONDS = {quiet}"),
                               ("guest.py", "END_SECONDS = 7.0", "END_SECONDS = 1.0")):
            text = (self.root / "entry" / name).read_text()
            self.assertIn(was, text)
            (self.root / "entry" / name).write_text(text.replace(was, now))

    def test_a_driver_started_again_finds_the_one_before_ended(self):
        self.short_steps()
        turn, result = self.run_task("restarts")
        time.sleep(5)
        self.assertEqual((turn.text, result["desktop"]["by_kind"]["start"]), ("again", 1))
        self.assertNotIn("acted", self.driver())

    def test_an_action_the_bridge_left_running_is_ended(self):
        self.short_steps()
        result = self.lost_in("leaves")
        time.sleep(5)
        self.assertEqual(result["desktop"]["by_kind"], {"agent": 1, "end": 1})
        self.assertNotIn("acted", self.driver())

    def test_an_action_is_ended_when_the_bridge_and_its_door_are_gone(self):
        self.short_steps()
        result = self.lost_in("is cut off")
        time.sleep(5)
        self.assertEqual(result["desktop"]["by_kind"], {"agent": 1, "end": 1})
        self.assertNotIn("acted", self.driver())

    def test_an_action_still_running_at_the_last_step_is_ended_in_it(self):
        self.short_steps()
        result = self.run_task("runs out", steps=1)[1]
        time.sleep(5)
        self.assertEqual((result["limit_reached"], result["desktop"]["by_kind"], result["desktop"]["unanswered_calls"]),
                         ("desktop_steps", {"agent": 1}, 0))
        self.assertNotIn("acted", self.driver())

    def test_an_action_is_ended_when_the_last_step_asks_for_a_lost_answer(self):
        self.short_steps(quiet="60.0")
        self.unsaid = [1]
        self.run_task("runs out", steps=2)
        time.sleep(5)
        self.assertNotIn("acted", self.driver())

    def test_an_action_left_running_when_the_turn_is_cut_is_in_the_record(self):
        self.pause = 20
        client = self.client()
        session = self.session(client)
        (self.root / "desk/given").touch()
        with self.assertRaises(acp.Timeout):
            client.prompt(session, "wait", timeout=8)
        self.assertEqual(self.result()["desktop"]["unanswered_calls"], 1)
        self.setUp()
        self.pause = 0
        self.assertEqual(self.run_task("use")[1]["desktop"]["unanswered_calls"], 0)

    def test_the_sign_that_somebody_waits_is_never_torn(self):
        code = desk.EXCHANGE.format(folder=str(self.root), sent="", at=0, idents=[1], number=1, seconds=3.0, last=[],
                                    answer=str(self.root / "said")).replace("> 0.5:", "> 0.0:")
        waiting = subprocess.Popen([sys.executable, "-c", code])
        self.until((self.root / "seen").exists)
        read = 0
        while waiting.poll() is None:
            float((self.root / "seen").read_text())
            read += 1
        self.assertGreater(read, 1000)

    def test_an_answer_to_the_driver_goes_at_once(self):
        self.short_steps()
        self.assertEqual(self.run_task("answers")[0].text, "fine")

    def test_a_step_the_port_counted_and_refused_is_counted(self):
        class Port:
            about, left = {"folder": str(self.root), "steps_left": 2}, 2

            def call(self, tool, arguments, seconds=0):
                if tool == "info":
                    return {"steps_left": self.left}
                self.left -= 1
                raise desk.PortError("the step was not run to its end")

        spent = []
        here = desk.Desk(Port(), "root", lambda event, **fields: None)
        here.given.set()
        here.spent = lambda: spent.append(here.steps)
        for _ in range(2):
            with self.assertRaises(desk.PortError):
                here.run(["true"])
        self.assertEqual((here.steps, here.left, here.kinds, spent), (2, 0, {"run": 2}, [2]))

    def test_ending_a_driver_that_hangs_spares_the_programs_it_opened(self):
        guest = (ENTRY / "guest.py").read_text()
        (self.root / "guest.py").write_text(guest.replace("END_SECONDS = 7.0", "END_SECONDS = 1.0"))
        (self.root / "hung.py").write_text(textwrap.dedent("""
            import subprocess, sys, time
            sleep = [sys.executable, "-c", "import time; time.sleep(60)"]
            worker = subprocess.Popen([*sleep, "computer_use_mcp.runtime"], start_new_session=True)
            helper = subprocess.Popen(["sh", "-c", "sleep 60 & echo $!; wait"], start_new_session=True,
                                      stdout=subprocess.PIPE, text=True)
            print(worker.pid, int(helper.stdout.readline()), flush=True)
            time.sleep(60)
        """))
        folder = self.root / "driver-1"
        code = desk.START.format(folder=str(folder), answer=str(self.root / "said"), variables={}, before=["true"],
                                 command=[sys.executable, str(self.root / "guest.py"), str(folder), "60",
                                          sys.executable, str(self.root / "hung.py")])
        subprocess.run([sys.executable, "-c", code], check=True)
        until = time.monotonic() + 10
        while time.monotonic() < until and not ((folder / "out").exists() and (folder / "out").read_text()):
            time.sleep(0.05)
        worker, program = map(int, (folder / "out").read_text().split())
        self.addCleanup(self.killed, program)
        subprocess.run([sys.executable, str(self.root / "guest.py"), "--end", str(folder)], check=True, timeout=20)
        time.sleep(0.5)
        self.assertEqual((self.alive(worker), self.alive(program), self.alive(int((folder / "pid").read_text()))),
                         (False, True, False))
        self.assertTrue((folder / "ended").exists())

    @staticmethod
    def killed(pid):
        try:
            os.killpg(os.getpgid(pid), signal.SIGKILL)
        except OSError:
            pass

    @staticmethod
    def alive(pid):
        try:
            return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0] != "Z"
        except OSError:
            return False

    def test_a_call_taken_back_is_told_to_the_driver_without_a_next_call(self):
        turn, result = self.run_task("takes back")
        self.assertEqual((turn.text, result["desktop"]["by_kind"]),
                         ("taken back", {"agent": 1, "cancel": 1, "done": 1}))
        self.assertEqual(self.driver()[-1], "notifications/cancelled")

    def test_the_product_is_stopped_once_the_steps_are_used_up(self):
        text = (self.root / "entry/agent.py").read_text()
        (self.root / "entry/agent.py").write_text(text.replace("QUIET_SECONDS = 20.0", "QUIET_SECONDS = 2.0"))
        for words in ("goes on", "is deaf"):
            with self.subTest(words=words):
                shutil.rmtree(self.root / "desk")
                turn, result = self.run_task(words, steps=2)
                self.assertEqual((result["end"], result["ended"], result["limit_reached"], result["desktop"]["steps"]),
                                 ("stopped", words == "goes on", "desktop_steps", 2))

    def test_the_product_is_stopped_when_a_reset_took_the_last_step(self):
        result = self.run_task("resets last", steps=2)[1]
        self.assertEqual((result["end"], result["limit_reached"]), ("stopped", "desktop_steps"))

    def test_a_task_finished_with_its_last_step_reached_no_limit(self):
        turn, result = self.run_task("use", steps=3)
        self.assertEqual((turn.text, result["limit_reached"], result["desktop"]["steps_left"]),
                         ("It said click", None, 0))

    def test_an_action_does_not_outlive_a_client_that_was_cut_off(self):
        self.short_steps()
        client = self.client()
        session = self.session(client)
        (self.root / "desk/given").touch()
        threading.Thread(target=lambda: self.quietly(client, session, "holds"), daemon=True).start()
        self.until(lambda: "computer_use" in self.driver())
        os.kill(client.p.pid, signal.SIGKILL)
        time.sleep(6)
        self.assertEqual(len(list((self.root / "desk/agent/driver-1").glob("stopped-*"))), 1)
        self.assertIn("computer_use", self.driver())
        self.assertNotIn("acted", self.driver())

    def test_a_step_under_way_is_in_the_record(self):
        self.pause = 20
        client = self.client()
        session = self.session(client)
        (self.root / "desk/given").touch()
        with self.assertRaises(acp.Timeout):
            client.prompt(session, "wait", timeout=8)
        self.assertEqual((self.result()["desktop"]["in_flight"], self.result()["desktop"]["steps"]), ("agent", 0))

    def test_a_call_that_may_have_run_says_so_and_the_next_one_runs(self):
        for name, ran in (("lost", 1), ("unsaid", 2)):
            with self.subTest(name=name):
                self.setUp()
                self.lost, self.unsaid = [], []
                setattr(self, name, [2, 3, 4])
                turn, result = self.run_task("use")
                self.assertIn("not known whether it ran", turn.text)
                self.assertEqual((result["end"], result["desktop"]["by_kind"]),
                                 ("done", {"listing": 1, "agent": 1, "wait": 2, "reset": 1, "done": 1}))
                self.assertEqual((self.driver().count("computer_use"), self.driver()[-1]), (ran, "computer_use_reset"))

    def test_no_word_of_the_agents_is_on_a_command_line_in_the_desktop(self):
        self.run_task("use")
        self.assertNotIn("click", (self.root / "desk/codes").read_text())

    def test_a_slow_start_ends_in_time_and_names_its_stage(self):
        text = (self.root / "entry/agent.py").read_text()
        (self.root / "entry/agent.py").write_text(text.replace("START_SECONDS = 170.0", "START_SECONDS = 6.0"))
        self.program("runtime/setup", "sleep 60")
        self.pack({"driver": "same"})
        began = time.monotonic()
        with self.assertRaisesRegex(acp.AgentFailed, "setting up the desktop"):
            self.session(self.client())
        self.assertLess(time.monotonic() - began, 30)
        self.assertEqual(self.result()["started"], False)
        self.assertIn("setting up the desktop", self.result()["why"])

    def test_the_ports_pause_is_one_of_the_differences(self):
        for self.pause, said in ((0, False), (0.5, True)):
            with self.subTest(pause=self.pause):
                self.setUp()
                result = self.run_task("ask")[1]
                self.assertEqual("the time of one driver call" in [a["what"] for a in result["adjustments"]], said)

    def test_a_driver_that_lists_no_tools_opens_no_session(self):
        text = (self.root / "driver.py").read_text()
        (self.root / "driver.py").write_text(text.replace('{"tools": ["listed"]} if', 'sys.exit(3) if'))
        with self.assertRaisesRegex(acp.AgentFailed, "did not list its tools"):
            self.session(self.client())
        self.assertFalse(self.result()["started"])

    def test_a_call_the_product_gave_up_is_not_waited_for(self):
        self.short_steps()
        turn, result = self.run_task("cut")
        self.assertEqual((turn.text, result["desktop"]["by_kind"]), ("cut", {"agent": 1, "reset": 1, "done": 1}))
        events = [json.loads(line) for line in (self.root / "work/openskydive/events.jsonl").read_text().splitlines()]
        self.assertEqual([e["cut"] for e in events if e["event"] == "exchange"], [False, True, False])

    def test_what_fails_before_the_task_opens_no_session_and_says_why(self):
        for changed, runtime, why in (({"OSD_MODEL": "broken"}, "same", "the bridge ended with 4"),
                                      ({}, "other", "the desktop's driver differs"),
                                      ({"OSD_STREAMING": "end-to-end"}, "same", "no live route")):
            with self.subTest(why=why):
                self.setUp()
                self.pack({"driver": runtime})
                with self.assertRaisesRegex(acp.AgentFailed, why):
                    self.session(self.client(**changed))
                self.assertEqual((self.result()["started"], why in self.result()["why"]), (False, True))

    def test_a_relay_elsewhere_is_reached_through_loopback(self):
        server = socket.create_server(("127.0.0.1", 0))
        name = socket.gethostname()
        try:
            socket.getaddrinfo(name, 1)
        except OSError:
            self.skipTest("this machine's own name has no address")
        url = agent.through_loopback(f"http://{name}:{server.getsockname()[1]}/u/v1")
        self.assertRegex(url, r"^http://127\.0\.0\.1:\d+/u/v1$")
        for kept in ("http://127.0.0.1:1/v1", "https://relay.example/v1", "ws://localhost:3/u"):
            self.assertEqual(agent.through_loopback(kept), kept)

    def test_the_way_through_loopback_passes_both_directions(self):
        server = socket.create_server(("127.0.0.1", 0))

        def echo():
            near, _ = server.accept()
            with near:
                near.sendall(near.recv(100).upper())

        threading.Thread(target=echo, daemon=True).start()
        parts = urllib.parse.urlsplit(agent.through_loopback(f"http://127.1:{server.getsockname()[1]}/v1"))
        with socket.create_connection((parts.hostname, parts.port), timeout=10) as client:
            client.sendall(b"hello")
            self.assertEqual(client.recv(100), b"HELLO")

    def test_another_machine_gets_every_file_the_agent_needs(self):
        entry = json.loads((ENTRY / "agent.json").read_text())
        sent = set(payload._entry(ENTRY))
        for version in entry["versions"].values():
            self.assertLessEqual(set(version["install"]["files"]), sent)
        self.assertLessEqual({str(p.relative_to(ENTRY)) for p in ENTRY.rglob("*.py")}, sent)

    def test_the_entry_gives_the_agent_every_setting_it_reads(self):
        read = set(re.findall(r"""given(?:\.get\(|\[)"(OSD_\w+)\"""", (ENTRY / "agent.py").read_text()))
        self.assertGreater(len(read), 5)
        for entry in [d for d in definitions.load("agent", every=True)[0] if d["key"] == "openskydive"]:
            lives = set() if entry["_ref"] == self.LIVE else {"OSD_STREAMING", "OSD_LIVE_REOPEN", "OSD_LIVE_URL"}
            self.assertEqual(read - {*entry["env"], *entry["model"]["env"]}, lives)
            self.assertEqual({f"{{opt_{name}}}" for name in entry["options"]} - set(entry["model"]["env"].values()), set())

    def test_the_entry_offers_the_computer_port_alone(self):
        entry = json.loads((ENTRY / "agent.json").read_text())
        version = entry["versions"][entry["default"]]
        self.assertRegex(version["upstream"]["tested"], r"^[0-9a-f]{40}$")
        self.assertNotIn("agent.computer/v1", version["lacks"]["acp"])


if __name__ == "__main__":
    unittest.main()
