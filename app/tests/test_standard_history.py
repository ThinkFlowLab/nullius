"""agent.history/v1: a Module benchmark that also takes an agent (``agent_needs``), its matching, and the runner's
history path - each message its own turn with its fields in ``_meta.nullius``, then a session that keeps the
first one's memory, where the question is asked - against the fake ACP agent. LongMemEval's own plan for an
agent is read from its driver against a fake upstream."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from http.server import ThreadingHTTPServer
import threading

from nullius.standard.contract import definitions, match, ports
from nullius.standard.pages import recipe
from nullius.standard.requirements import install
from nullius.standard.runner import job, run

from tests.test_standard_run import ROOT, Echo
from tests.test_longmemeval_setups import BENCH, DRIVER, _fake_upstream

HISTORY_DRIVER = '''from nullius.standard.protocols.jsonl import serve
PLAN = {"messages": [{"text": "I moved to Lyon.", "date": "2023/05/20 (Sat) 09:00", "reply": "Nice city."},
                     {"text": "Weather is fine.", "date": "2023/05/21 (Sun) 10:00"}],
        "question": {"text": "Where do I live?", "date": "2023/06/01 (Thu) 08:00"}}
def setup(unit, dir, participant=None):
    return {"history": PLAN} if participant == "agent" else {"memory": {"add": [], "recall": []}}
serve({"units": lambda dataset: {"units": ["q1"]}, "setup": setup,
       "score": lambda unit, dir, transcript, answer, **_: {"reward": 1.0, "passed": True,
                 "detail": {"answer": answer, "transcript": transcript}}})
'''


def bench(here, **kw):
    return dict(definitions.get("benchmark", "fakebench", ROOT), _here=here, family="module", needs=["cap.memory/v1"],
                agent_needs=["agent.history/v1"], driver={"command": ["python3", "{here}/driver.py"], "participant": True}, **kw)


def agent(keeps=True, restores=False):
    o = definitions.get("agent", "fake", ROOT)
    proven = dict(o.get("proven") or {}, **{"agent.history/v1": {"passed": "2/2"}})
    return dict(o, offers=list(o.get("offers") or []) + ["agent.history/v1"], proven=proven,
                env={"FAKE_KEEPS_MEMORY": "1" if keeps else "0", "FAKE_RESTORES_MEMORY": "1" if restores else "0"})


def cli_only():
    """The fake agent through a CLI alone: one prompt a run, no session to keep, so no agent.history/v1."""
    o = definitions.get("agent", "fake", ROOT)
    return definitions.by_way(dict(o, start=dict(o["start"], command=["fake", "{prompt}"])), "cli")


class Port(unittest.TestCase):
    def test_the_port_is_an_agents_with_its_kit(self):
        self.assertEqual(ports.family("agent.history/v1"), "agent")
        kit = definitions.kit("agent.history/v1")
        self.assertEqual(kit["needs"], ["agent.history/v1"])
        self.assertEqual(definitions.problems(kit, "benchmark"), [])

    def test_agent_needs_only_on_a_module_benchmark_and_only_agent_ports(self):
        b = definitions.get("benchmark", "fakebench", ROOT)
        said = " ".join(definitions.problems(dict(b, agent_needs=["agent.history/v1"]), "benchmark"))
        self.assertIn("agent_needs: only a Module benchmark", said)
        m = dict(b, family="module", needs=["cap.memory/v1"])
        self.assertEqual([p for p in definitions.problems(dict(m, agent_needs=["agent.history/v1"]), "benchmark")
                          if "agent_needs" in p], [])
        said = " ".join(definitions.problems(dict(m, agent_needs=["cap.memory/v1"]), "benchmark"))
        self.assertIn("agent_needs: cap.memory/v1 is a port of the module family", said)


class Matching(unittest.TestCase):
    def test_longmemeval_takes_a_memory_and_an_agent_over_acp_and_refuses_a_cli(self):
        self.assertEqual(BENCH["agent_needs"], ["agent.history/v1"])
        self.assertEqual(BENCH["needs"], ["cap.memory/v1"])
        self.assertEqual(match.fit(BENCH, agent()), [])
        plain = definitions.get("agent", "fake", ROOT)                     # over ACP: offered, its kit score refuses nothing
        self.assertEqual(match.fit(BENCH, plain), [])
        self.assertIn("agent.history/v1", " ".join(match.fit(BENCH, cli_only())))
        memory = {"_kind": "module", "key": "m", "label": "M", "kind": "memory", "offers": ["cap.memory/v1"],
                  "proven": {"cap.memory/v1": {"passed": "2/2"}}}
        self.assertEqual(match.fit(BENCH, memory), [])

    def test_an_agent_benchmark_without_agent_needs_still_refuses_a_module_and_the_reverse(self):
        b = dict(BENCH)
        b.pop("agent_needs")
        self.assertIn("takes a Module", " ".join(match.fit(b, agent())))

    def test_the_table_lists_agents_for_such_a_benchmark(self):
        t = match.table([BENCH], [agent()], [])
        self.assertEqual(t["longmemeval"]["fake"], [])


class Recipe(unittest.TestCase):
    def defs(self, keeps=True):
        bundled = {k: definitions.load(k)[0] for k in ("benchmark", "agent", "module")}
        o = dict(agent(), _ref="fake", key="fake") if keeps else dict(cli_only(), _ref="fake", key="fake")
        return dict(bundled, agent=bundled["agent"] + [o])

    def compiled(self, defs):
        return recipe.compile({"version": 1, "harness": "standard", "name": "lme-0101-120000", "title": "t", "benchmark": "longmemeval",
                               "dataset": "longmemeval_s", "other": "fake", "provider": "openai", "model": "gpt-5-mini", "limit": 2,
                               "concurrency": 1, "unsandboxed": True, "where": "local"}, defs)

    def test_an_agent_over_acp_is_a_plan_on_longmemeval(self):
        out = self.compiled(self.defs())
        self.assertEqual(out["errors"], [])
        self.assertIn("run longmemeval fake ", out["script"])
        self.assertIn("--unsandboxed", out["script"])                   # an agent on this machine runs as you, as anywhere
        self.assertIn("Setup", [row[1] for row in out["review"]])

    def test_an_agent_through_its_cli_is_refused_with_why(self):
        said = " ".join(e["message"] if isinstance(e, dict) and "message" in e else str(e) for e in self.compiled(self.defs(keeps=False))["errors"])
        self.assertIn("agent.history/v1", said)


class Runner(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.up = ThreadingHTTPServer(("127.0.0.1", 0), Echo)
        threading.Thread(target=cls.up.serve_forever, daemon=True).start()
        cls.env = {"MODEL_API_URL": f"http://127.0.0.1:{cls.up.server_address[1]}/v1", "MODEL_API_KEY": "sk-real"}

    @classmethod
    def tearDownClass(cls):
        cls.up.shutdown()

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self._home = install.HOME
        install.HOME = os.path.join(self.tmp, "home")
        self.addCleanup(setattr, install, "HOME", self._home)
        self.here = os.path.join(self.tmp, "b")
        os.makedirs(self.here)
        with open(os.path.join(self.here, "driver.py"), "w") as f:
            f.write(HISTORY_DRIVER)

    def go(self, o):
        job_dir = run.run(bench(self.here), o, model="m-1", provider="custom", jobs_root=self.tmp, concurrency=1,
                          env=self.env, say=lambda s: None, unsandboxed=True)
        trial = os.path.join(job_dir, [t for t in os.listdir(job_dir) if t.startswith("q1__")][0])
        return job_dir, trial

    def test_history_then_a_session_that_keeps_it_then_the_question(self):
        job_dir, trial = self.go(agent())
        with open(os.path.join(trial, "verifier", "score.json")) as f:
            detail = json.load(f)["detail"]
        said = json.loads(detail["answer"])
        # each message went with its own fields, and the new session began with what the first was told
        self.assertEqual(said["told"], [{"history": {"text": "I moved to Lyon.", "date": "2023/05/20 (Sat) 09:00", "reply": "Nice city."}},
                                        {"history": {"text": "Weather is fine.", "date": "2023/05/21 (Sun) 10:00"}}])
        self.assertEqual(said["question"], {"text": "Where do I live?", "date": "2023/06/01 (Thu) 08:00"})
        self.assertEqual(said["text"], "Date: 2023/06/01 (Thu) 08:00\nWhere do I live?")
        users = [t for t in detail["transcript"] if t["role"] == "user"]
        self.assertEqual([t.get("history") for t in users], ["history", "history", "question"])
        self.assertEqual(users[0]["text"], "Date: 2023/05/20 (Sat) 09:00\nUser: I moved to Lyon.\nAssistant: Nice city.")
        with open(os.path.join(job_dir, "config.json")) as f:
            std = json.load(f)["standard"]
        self.assertEqual(std["agent_env"]["FAKE_KEEPS_MEMORY"], "1")
        self.assertNotIn("sk-real", json.dumps(std))

    def test_an_agent_that_cannot_keep_memory_is_refused_not_run_forgetful(self):
        job_dir, trial = self.go(agent(keeps=False))
        with open(os.path.join(trial, "result.json")) as f:
            res = json.load(f)
        self.assertEqual(res["exception_info"]["exception_type"], "AgentSetupError")
        self.assertIn("keepMemory", res["exception_info"]["exception_message"])


MANY_DRIVER = '''from nullius.standard.protocols.jsonl import serve
PLAN = {"messages": [{"text": "Ana: I moved to Lyon.", "date": "1:56 pm on 8 May, 2023"}],
        "questions": [{"id": "c:0", "text": "Where does Ana live?", "date": "1:56 pm on 8 May, 2023"},
                      {"id": "c:1", "text": "fail this one", "date": "1:56 pm on 8 May, 2023"},
                      {"id": "c:2", "text": "What did Ana move to?", "date": "1:56 pm on 8 May, 2023"}]}
def setup(unit, dir, participant=None):
    return {"history": PLAN} if participant == "agent" else {"memory": {"add": [], "recall": []}}
serve({"units": lambda dataset: {"units": ["q1"]}, "setup": setup,
       "score": lambda unit, dir, transcript, answer, **_: {"reward": 1.0, "passed": True,
                 "detail": {"answer": answer, "transcript": transcript}}})
'''


class ManyQuestions(Runner):
    def setUp(self):
        super().setUp()
        with open(os.path.join(self.here, "driver.py"), "w") as f:
            f.write(MANY_DRIVER)

    def test_history_once_then_each_question_in_its_own_session_that_keeps_it(self):
        job_dir, trial = self.go(agent())
        with open(os.path.join(trial, "verifier", "score.json")) as f:
            detail = json.load(f)["detail"]
        said = json.loads(detail["answer"])
        self.assertEqual(list(said), ["c:0", "c:1", "c:2"])
        for i in ("c:0", "c:2"):                 # each new session began with the history, and only the history
            got = json.loads(said[i])
            self.assertEqual(got["told"], [{"history": {"text": "Ana: I moved to Lyon.", "date": "1:56 pm on 8 May, 2023"}}])
            self.assertNotIn("id", got["question"])
        self.assertEqual(json.loads(said["c:2"])["question"]["text"], "What did Ana move to?")
        # a failed question is its own error; the next is still asked
        self.assertEqual(said["c:1"], {"error": "AgentFailed: " + said["c:1"]["error"].split("AgentFailed: ", 1)[1]})
        users = [t for t in detail["transcript"] if t["role"] == "user"]
        self.assertEqual([t.get("history") for t in users], ["history", "question", "question", "question"])
        self.assertEqual([t.get("id") for t in users[1:]], ["c:0", "c:1", "c:2"])

    # the base class's tests ask the plan of one question; this class's driver has several
    test_history_then_a_session_that_keeps_it_then_the_question = None
    test_an_agent_that_cannot_keep_memory_is_refused_not_run_forgetful = None


class RestoredQuestions(Runner):
    """``restore_memory``: each question's session asks for the memory as the history left it."""
    def setUp(self):
        super().setUp()
        with open(os.path.join(self.here, "driver.py"), "w") as f:
            f.write(MANY_DRIVER.replace('"questions": [', '"restore_memory": True, "questions": ['))

    def test_each_question_session_is_opened_with_restore(self):
        job_dir, trial = self.go(agent(restores=True))
        with open(os.path.join(trial, "verifier", "score.json")) as f:
            said = json.loads(json.load(f)["detail"]["answer"])
        for i in ("c:0", "c:2"):
            self.assertTrue(json.loads(said[i]).get("restored"))

    def test_an_agent_that_cannot_restore_is_refused_not_run_contaminated(self):
        job_dir, trial = self.go(agent(restores=False))
        with open(os.path.join(trial, "result.json")) as f:
            res = json.load(f)
        self.assertEqual(res["exception_info"]["exception_type"], "AgentSetupError")
        self.assertIn("restoreMemory", res["exception_info"]["exception_message"])

    test_history_then_a_session_that_keeps_it_then_the_question = None
    test_an_agent_that_cannot_keep_memory_is_refused_not_run_forgetful = None


class AgentEnv(unittest.TestCase):
    def test_option_slots_filled_other_slots_kept_values_redacted(self):
        o = {"_kind": "agent", "options": {"effort": {"values": ["none", "low"], "default": "none"}},
             "model": {"env": {"API_KEY": "{key}", "EFFORT": "{opt_effort}"}},
             "env": {"TZ": "UTC", "TOKEN": "sk-abcdefghijklmnopqrstuvwxyz0123456789"}}
        got = job._agent_env(o, {"effort": "low"})["agent_env"]
        self.assertEqual(got["API_KEY"], "{key}")
        self.assertEqual(got["EFFORT"], "low")
        self.assertEqual(got["TZ"], "UTC")
        self.assertNotIn("abcdefghijklmnop", got["TOKEN"])
        self.assertEqual(job._agent_env({"_kind": "control"}, {}), {})


class LongMemEvalPlan(unittest.TestCase):
    def test_setup_for_an_agent_is_the_plain_history_and_the_dated_question(self):
        q = {"question_id": "q1", "question_type": "multi-session", "question": "Where do I live?", "answer": "Lyon",
             "question_date": "2023/06/01 (Thu) 08:00", "haystack_session_ids": ["s1", "s2"],
             "haystack_dates": ["2023/05/20 (Sat) 09:00", "2023/05/21 (Sun) 10:00"],
             "haystack_sessions": [[{"role": "user", "content": "I moved to Lyon."}, {"role": "assistant", "content": "Nice."},
                                    {"role": "user", "content": "  "}, {"role": "assistant", "content": "?"}],
                                   [{"role": "user", "content": "Rain today."}]]}
        with tempfile.TemporaryDirectory() as t:
            up, ws, data = os.path.join(t, "up"), os.path.join(t, "ws"), os.path.join(t, "data.json")
            os.makedirs(ws)
            _fake_upstream(up)
            with open(data, "w") as f:
                json.dump([q], f)
            env = dict(os.environ, NULLIUS_UPSTREAM=up, NULLIUS_DATASET=data)
            reqs = [{"op": "setup", "unit": "q1", "dir": ws, "participant": "agent"},
                    {"op": "setup", "unit": "q1", "dir": ws, "participant": "capability"}]
            out = subprocess.run([sys.executable, DRIVER], input="".join(json.dumps(r) + "\n" for r in reqs),
                                 capture_output=True, text=True, env=env, timeout=60)
        agent_plan, memory_plan = [json.loads(ln) for ln in out.stdout.splitlines()]
        self.assertEqual(agent_plan["history"], {
            "messages": [{"text": "I moved to Lyon.", "date": "2023/05/20 (Sat) 09:00", "reply": "Nice."},
                         {"text": "Rain today.", "date": "2023/05/21 (Sun) 10:00"}],
            "question": {"text": "Where do I live?", "date": "2023/06/01 (Thu) 08:00"}})
        self.assertGreater(agent_plan["agent_seconds"], 0)
        self.assertEqual([s["id"] for s in memory_plan["memory"]["add"]], ["s1", "s2"])
        self.assertEqual(memory_plan["memory"]["recall"], [{"id": "q1", "question": "Where do I live?", "date": "2023/06/01 (Thu) 08:00"}])


if __name__ == "__main__":
    unittest.main()
