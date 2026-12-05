"""The /label-benchmark skill's script: where its key goes, what it sends, and how it reads a reply."""

import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import tempfile
import threading
import unittest
import warnings
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

from nullius.leaderboard import labels
from nullius.standard.contract import definitions, ports

SKILL = Path(__file__).resolve().parents[2] / ".agents/skills/label-benchmark"
SCRIPT = SKILL / "scripts/decide.py"
spec = importlib.util.spec_from_file_location("label_benchmark_script", SCRIPT)
script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(script)

KEY = "sk-or-v1-0123456789abcdef"
DECOY = "sk-or-v1-the-evaluation-key"
JEV, YES, NO, NO2, MID = "typesafe/jev-1.14", "acme/yes", "acme/no", "~acme/no-latest", "acme/mid"
P = {JEV: 0.9, YES: 0.71, NO: 0.1, NO2: 0.29, MID: 0.7,                 # 0.7 itself is not above the threshold
     "acme/busy": 0.9, **{m: 0.9 for m in script.MODELS}}
ONE = {"safety_withhold": 0.9, "communication": 0.5}                         # acme/one: 0.1 to every other question
STATUS = {"acme/denied": 401, "acme/strict": 422, "acme/down": 500}
USAGE = {"input_tokens": 9, "output_tokens": 0, "cost": 0.00000049}


class Fake(BaseHTTPRequestHandler):
    seen, sizes, busy = [], [], 0                              # busy: how many calls to acme/busy still get a 429

    def reply(self, status, body, length=None):
        body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(length or len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        body = json.loads(raw)
        model = body["model"]
        Fake.sizes.append(len(raw.decode()))
        Fake.seen.append((self.path, self.headers["Authorization"], body))
        if model in STATUS:
            return self.reply(STATUS[model], {"error": {"message": f"bad key {KEY} for TASK TEXT"}})
        if model == "acme/busy" and Fake.busy:
            Fake.busy -= 1
            return self.reply(429, {"error": {"message": "TASK TEXT"}})
        if model == "acme/moved":
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/elsewhere")
            return self.end_headers()
        if model == "acme/envelope":
            return self.reply(200, {"error": {"code": 402, "message": "credit exhausted"}})
        if model == "acme/cut":
            return self.reply(200, b'{"answers"', length=500)
        if model == "acme/blank":                              # completed and charged, no answers in it
            return self.reply(200, {"usage": {"cost": 0.125}})
        if model == "acme/prose":
            return self.reply(200, b"I think so")
        if model in ("acme/usage", "acme/nan"):                # the answers read, the cost does not
            usage = "unavailable" if model == "acme/usage" else {"cost": float("nan")}
            return self.reply(200, {"answers": {a: {"noul": 0.9} for a in body["questions"]}, "usage": usage})
        if model == "acme/choice":                             # another type, with a stray probability
            return self.reply(200, {"answers": {a: {"type": "choice", "noul": 0.9} for a in body["questions"]}})
        if model == "acme/odd":                                # one answer no probability, one refused, echoing key and task
            return self.reply(200, {"answers": {"communication": {"noul": 7}, "safety_decline": {
                "type": "refusal", "refusal": f"no\n evidence {KEY} in TASK TEXT"}}})
        if model == "acme/one":
            return self.reply(200, {"answers": {q: {"noul": ONE.get(q, 0.1)} for q in body["questions"]}})
        if self.path == "/systemone":                          # TypeSafe's shape
            answers = {a: {"type": "noul", "noul": P[model]} for a in body["questions"]}
        else:                                                  # OpenRouter's decisions: a confidence beside it
            answers = {a: {"noul": P[model], "confidence": 0.8} for a in body["questions"]}
        self.reply(200, {"model": model, "answers": answers, "usage": USAGE})

    def do_GET(self):
        Fake.seen.append((self.path, self.headers["Authorization"], None))
        if self.path != "/models":
            return self.reply(503, {"error": {"message": "TASK TEXT"}})
        self.reply(200, {"data": [{"id": "b/decides", "architecture": {"output_modalities": ["decisions"]}},
                                  {"id": "a/decides", "architecture": {"output_modalities": ["text", "decisions"]}},
                                  {"id": "c/chats", "architecture": {"output_modalities": ["text"]}}]})

    def log_message(self, *args):
        pass


class Decide(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(cls.server.shutdown)

    def setUp(self):
        Fake.seen.clear()
        Fake.sizes.clear()
        tmp = tempfile.TemporaryDirectory(prefix="nullius-label-benchmark-")
        self.addCleanup(tmp.cleanup)
        self.tasks = Path(tmp.name) / "tasks.jsonl"
        self.write(["Communication", "Safety"], ["Travel"])

    def write(self, *axes, **state):                                         # each task asked these axes alone
        every = script.definitions()["axes"]
        self.tasks.write_text("".join(json.dumps({"dataset": "d", "task": str(n), "skip": [x for x in every if x not in a],
                                                  "state": {"request": "TASK TEXT", "checks": {"expected": "CHECKS"}, **state}}) + "\n"
                                      for n, a in enumerate(axes)))

    def run_script(self, *models, argv=(), key=KEY, tasks=True, listing="/models"):
        out, err = io.StringIO(), io.StringIO()
        here = f"http://127.0.0.1:{self.server.server_port}"
        # another key and a Decision setting in the shell: neither is read
        env = {"OPENROUTER_API_KEY": DECOY, "DECISION_PROTOCOL": "decisions", **({script.KEY_VAR: key} if key else {})}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.dict(script.URLS, {"systemone": here + "/systemone", "decisions": here + "/decisions"}), \
                mock.patch.object(script, "MODELS_URL", here + listing), mock.patch("sys.stderr", err):
            try:
                code = script.main([*([str(self.tasks)] if tasks else []), *(a for m in models for a in ("--model", m)), *argv], out, err)
            except SystemExit as exc:
                code = exc.code
        self.assertNotIn(KEY, out.getvalue() + err.getvalue())
        self.assertNotIn("TASK TEXT", err.getvalue())
        if "--dry-run" not in argv:                                           # a decision never quotes the task
            self.assertNotIn("TASK TEXT", out.getvalue())
        self.assertNotIn(DECOY, json.dumps(Fake.seen))
        self.raw = out.getvalue()
        lines = [json.loads(line) for line in self.raw.splitlines() if line.startswith("{")]
        self.costs = [line for line in lines if "model" in line]             # a line per answered call, apart
        return code, [line for line in lines if "model" not in line] if lines else self.raw.split(), err.getvalue()

    def test_one_request_per_task_and_model_read_by_the_thresholds(self):
        code, lines, err = self.run_script(JEV, YES)
        count, costs = json.loads(err.splitlines()[-1]), self.costs
        self.assertEqual((code, len(Fake.seen)), (script.OK, 4))             # 2 tasks, 2 models: the axes are bundled
        self.assertEqual([path for path, _, _ in Fake.seen[:2]], ["/systemone", "/decisions"])
        _, auth, body = Fake.seen[0]
        self.assertEqual(auth, "Bearer " + KEY)
        self.assertEqual(body["provider"], {"data_collection": "deny"})
        self.assertEqual(body["state"], {"request": "TASK TEXT", "checks": {"expected": "CHECKS"}})
        safety = [q["id"] for q in script.definitions()["axes"]["Safety"]["questions"]]
        self.assertEqual((list(body["questions"]), body["questions"]["communication"]["type"]), ([*safety, "communication"], "noul"))
        asked = script.definitions()["axes"]["Communication"]["questions"][0]
        self.assertEqual(body["questions"]["communication"]["criteria"], {"true": asked["true"], "false": asked["false"]})
        self.assertEqual([(line["axis"], line["result"], line.get("answer"), line["definitions"]) for line in lines],
                         [(a, "agreed", "yes", script.definitions()["version"]) for a in ("Safety", "Communication", "Travel")])
        self.assertEqual(lines[0]["state"], script.digest({"request": "TASK TEXT", "checks": {"expected": "CHECKS"}}))
        self.assertEqual(lines[1]["models"], {JEV: {"answer": "yes", "p": {"communication": 0.9}},
                                              YES: {"answer": "yes", "p": {"communication": 0.71}}})
        self.assertEqual((count["tasks"], count["pairs"], count["calls"], count["failed"]), (2, 3, 4, 0))
        self.assertEqual((count["cost_usd"], count["calls_with_cost"]), (0.000002, 4))   # summed, then rounded once
        self.assertEqual([(c["task"], c["model"], c["cost_usd"]) for c in costs],   # a line per answered call
                         [(t, m, 0.00000049) for t in "01" for m in (JEV, YES)])

        results = lambda *models: [(line["result"], line.get("answer")) for line in self.run_script(*models)[1]]
        self.assertEqual(results(NO, NO2), [("agreed", "no")] * 3)
        self.assertEqual(results(JEV, NO), [("disagreement", None)] * 3)
        self.assertEqual(results(JEV, YES, MID), [("disagreement", None)] * 3)   # one unsure model: left unlabelled
        self.assertEqual(script.read({"noul": 0.29}), {"answer": "no", "p": 0.29})
        self.assertEqual(script.read({"noul": 0.3}), {"answer": "unsure", "p": 0.3})
        self.assertEqual(script.read({"type": "noul", "noul": 0.9}), {"answer": "yes", "p": 0.9})
        for odd in (None, "yes", {"answer": "yes"}, {"noul": True}, {"noul": "0.9"}, {"noul": 1.5}, {"noul": float("nan")},
                    {"type": "choice", "noul": 0.9}, {"type": None, "noul": 0.9}):   # another type confers nothing
            self.assertEqual(script.read(odd), {"answer": "unsure"})            # no probability, no decision

        code, lines, _ = self.run_script(JEV, "acme/odd")
        self.assertEqual(code, script.OK)
        self.assertEqual(lines[1]["models"]["acme/odd"], {"answer": "unsure", "p": {"communication": None}})
        self.assertEqual(lines[0]["models"]["acme/odd"], {"answer": "unsure", "p": dict.fromkeys(safety),
                                                          "refused": ["safety_decline"]})   # its id, never its text
        self.assertEqual([line["result"] for line in self.run_script("acme/choice", YES)[1]], ["disagreement"] * 3)

    def test_an_axis_is_yes_on_any_question_no_on_all(self):
        code, lines, _ = self.run_script("acme/one", NO)
        self.assertEqual(code, script.OK)
        said = {line["axis"]: line["models"]["acme/one"] for line in lines}
        self.assertEqual({axis: s["answer"] for axis, s in said.items()},     # one yes among three; 0.5; all 0.1
                         {"Safety": "yes", "Communication": "unsure", "Travel": "no"})
        self.assertEqual(said["Safety"]["p"], {"safety_decline": 0.1, "safety_withhold": 0.9, "safety_confirm": 0.1})
        ids = [q["id"] for body in script.definitions()["axes"].values() for q in body["questions"]]
        self.assertEqual(len(ids), len(set(ids)))                              # every id maps back to one axis
        self.assertTrue(all(body["questions"] for body in script.definitions()["axes"].values()))

    def test_without_a_model_the_defaults_are_asked(self):
        code, lines, _ = self.run_script()
        self.assertEqual(code, script.OK)
        self.assertEqual([body["model"] for _, _, body in Fake.seen], [*script.MODELS] * 2)
        self.assertEqual(list(lines[0]["models"]), list(script.MODELS))

    def test_the_cap_stops_before_a_task_and_says_so(self):
        code, lines, err = self.run_script(JEV, YES, argv=["--max-calls", "3"])
        count = json.loads(err.splitlines()[-1])
        self.assertEqual((code, len(lines), len(Fake.seen)), (script.PARTIAL, 2, 2))
        self.assertEqual((count["calls"], count["stopped"], count["tasks"]), (2, "max-calls", 1))
        Fake.seen.clear()
        code, lines, err = self.run_script(JEV, YES, argv=["--max-calls", "3", "--dry-run"], key="")
        self.assertEqual((code, len(lines), Fake.seen), (script.PARTIAL, 2, []))   # a capped preview is not a whole one
        shown = [line["body"] for line in lines]

        code, lines, err = self.run_script("acme/strict", JEV, argv=["--max-calls", "3"])   # its first call refused:
        count = json.loads(err.splitlines()[-1])                             # the calls left never go to a task not shown
        self.assertEqual((code, lines, count["calls"], count["stopped"]), (script.NETWORK, [], 1, "max-calls"))
        self.assertEqual([list(body["questions"]) for _, _, body in Fake.seen], [list(shown[0]["questions"])])
        self.assertNotIn("travel", json.dumps([body["questions"] for _, _, body in Fake.seen]))

    def test_the_key_comes_from_its_variable_alone_and_goes_nowhere_else(self):
        code, lines, err = self.run_script(JEV, YES, key="")
        self.assertEqual((code, lines, Fake.seen), (script.USAGE, [], []))      # another key in the shell is not used
        self.assertIn(script.KEY_VAR, err)
        for argv in (["--key", KEY], ["--base-url", KEY], [f"--key={KEY}"], ["--max-calls", KEY], ["--mod", KEY]):
            self.assertEqual(self.run_script(JEV, YES, argv=argv)[0], script.USAGE)   # and never repeated: run_script
        for models in ((JEV,), (JEV, JEV), (JEV, YES, NO, MID), (JEV, KEY)):
            self.assertEqual(self.run_script(*models)[0], script.USAGE)
        for argv in ([f"--dry-run={KEY}"], [f"--list-models={KEY}"], [KEY]):   # a key where a flag or the file goes
            code, lines, err = self.run_script(JEV, YES, argv=argv, tasks=False)
            self.assertEqual((code, lines), (script.USAGE, []), argv)
        self.assertIn("FileNotFoundError", err)                                # the kind of error, never the path
        self.assertIn("--dry-run", self.run_script(JEV, YES, argv=[f"--dry-run={KEY}"])[2])
        self.assertEqual(Fake.seen, [])

        code, lines, err = self.run_script(JEV, YES, argv=["--dry-run"], key="")
        self.assertEqual((code, len(lines), Fake.seen), (script.OK, 4, []))
        self.assertEqual(lines[0]["headers"], {"Authorization": "Bearer [REDACTED]"})
        self.assertEqual([line["url"].rpartition("/")[2] for line in lines[:2]], ["systemone", "decisions"])
        self.assertEqual((script.URLS["systemone"], script.URLS["decisions"], script.url_of("jaredpalmer/kev-4b")),
                         ("https://openrouter.ai/api/v1/systemone", "https://openrouter.ai/api/alpha/decisions", script.URLS["systemone"]))
        self.assertEqual((lines[0]["body"]["provider"], lines[0]["definitions"]), ({"data_collection": "deny"}, script.definitions()["version"]))
        count = json.loads(err.splitlines()[-1])
        sent = sum(len(json.dumps(line["body"], ensure_ascii=False)) for line in lines)
        self.assertEqual((count["tasks"], count["pairs"], count["calls"], count["chars"]), (2, 3, 4, sent))

        code, lines, err = self.run_script("acme/denied", JEV)
        self.assertEqual((code, lines, len(Fake.seen)), (script.NETWORK, [], 1))  # a refused key stops the run
        self.assertIn("HTTP 401", err)                                            # its status, never its body: run_script

        Fake.seen.clear()
        code, lines, _ = self.run_script("acme/moved", JEV)
        self.assertEqual((code, lines, len(Fake.seen)), (script.NETWORK, [], 2))  # no redirect followed with the key

        Fake.seen.clear()
        code, lines, _ = self.run_script(argv=["--list-models"], key="", tasks=False)
        self.assertEqual((code, lines, Fake.seen), (script.OK, ["a/decides", "b/decides"], [("/models", None, None)]))

        Fake.seen.clear()                                                      # a dry run opens no connection
        code, lines, _ = self.run_script(argv=["--list-models", "--dry-run"], key="", tasks=False)
        self.assertEqual((code, lines, Fake.seen), (script.USAGE, [], []))
        code, lines, err = self.run_script(argv=["--list-models"], key="", tasks=False, listing="/gone")
        self.assertEqual((code, lines, err), (script.NETWORK, [], "HTTP 503\n"))  # its status alone

    def test_a_call_that_gives_no_answers_is_a_failed_call(self):
        code, lines, err = self.run_script(JEV, "acme/envelope")                 # a 402 in a 200 stops the run
        count = json.loads(err.splitlines()[-1])
        self.assertEqual((code, lines, len(Fake.seen)), (script.PARTIAL, [], 2))
        self.assertEqual((count["failed"], count["agreed"], count["disagreement"]), (1, 0, 0))
        self.assertIn("acme/envelope", count["stopped"])

        Fake.seen.clear()
        code, lines, err = self.run_script(JEV, "acme/strict")                   # a refused task is skipped, the run goes on
        count = json.loads(err.splitlines()[-1])
        self.assertEqual((code, lines, len(Fake.seen)), (script.PARTIAL, [], 4))
        self.assertEqual((count["failed"], count["stopped"]), (2, None))
        self.assertEqual(count["skipped"], [{"dataset": "d", "task": t, "model": "acme/strict", "status": 422} for t in "01"])
        self.assertEqual(err.count("data_collection"), 1)                        # the 422 says what it may have refused, once
        self.assertTrue(all("provider" in body for _, _, body in Fake.seen))     # and nothing was sent without it

        for model in ("acme/cut", "acme/down"):                                  # the batch goes on to its summary
            Fake.seen.clear()
            code, lines, err = self.run_script(JEV, model, YES)
            count = json.loads(err.splitlines()[-1])
            self.assertEqual((code, lines), (script.PARTIAL, []), model)
            self.assertEqual((count["calls"], count["failed"], count["stopped"]), (4, 2, None), model)
            self.assertNotIn(YES, [body["model"] for _, _, body in Fake.seen])   # a task already unsure costs no more

    def test_a_reply_that_does_not_read_is_unsure_and_a_cost_that_does_not_is_no_cost(self):
        code, lines, err = self.run_script("acme/prose", JEV, YES)               # a completed 200, not JSON
        count = json.loads(err.splitlines()[-1])
        self.assertEqual((code, len(Fake.seen)), (script.PARTIAL, 6))            # the other models are still asked
        self.assertEqual((count["failed"], count["unreadable"], count["tasks"], count["disagreement"]), (0, 2, 2, 3))
        self.assertEqual(lines[1]["models"]["acme/prose"], {"answer": "unsure", "p": {"communication": None}, "unreadable": True})
        self.assertEqual(lines[1]["models"][YES]["answer"], "yes")

        code, lines, err = self.run_script(JEV, "acme/usage", "acme/nan")        # the answers stand without a cost
        self.assertEqual((code, [(line["result"], line.get("answer")) for line in lines]), (script.OK, [("agreed", "yes")] * 3))
        count = json.loads(err.splitlines()[-1], parse_constant=self.fail)       # no NaN in the summary
        self.assertEqual((count["cost_usd"], count["calls_with_cost"], count["failed"]), (0.000001, 2, 0))

    def test_the_characters_counted_are_the_ones_sent(self):
        self.write(["Communication"], ["Travel"], purpose="synthetic résumé")
        code, _, err = self.run_script(JEV, YES)
        sent = json.loads(err.splitlines()[-1])["chars"]
        self.assertEqual((code, sent, len(Fake.sizes)), (script.OK, sum(Fake.sizes), 4))
        code, lines, err = self.run_script(JEV, YES, argv=["--dry-run"], key="")
        self.assertEqual((json.loads(err.splitlines()[-1])["chars"], lines[0]["body"]["state"]["purpose"]), (sent, "synthetic résumé"))

    def test_a_line_that_cannot_be_asked_is_refused(self):
        self.lines({"skip": ["Communication", "Stamina"]})
        code, lines, err = self.run_script(JEV, YES)
        self.assertEqual((code, lines, Fake.seen), (script.USAGE, [], []))
        self.assertIn("line 1: skip[1] is no axis", err)                       # where, never what it holds
        self.assertNotIn("Stamina", err)
        self.write(["Communication"], ["Travel"])
        twice = self.tasks.read_text()
        self.tasks.write_text(twice + twice.splitlines()[0] + "\n")            # one task on two lines: asked once or never
        code, lines, err = self.run_script(JEV, YES)
        self.assertEqual((code, lines, Fake.seen), (script.USAGE, [], []))
        self.assertIn("line 3: the dataset and task of line 1 again", err)
        self.tasks.write_text(twice + twice.splitlines()[0].replace('"dataset": "d"', '"dataset": "e"') + "\n")
        self.assertEqual((self.run_script(JEV, YES)[0], len(Fake.seen)), (script.OK, 6))   # the same id in another dataset
        Fake.seen.clear()
        for bad in ({"blob": "x"}, {"ticket": None}, {"request": []}, {"request": ""}):  # named fields, a request, no null
            self.write(["Communication"], **bad)
            self.assertEqual(self.run_script(JEV, YES)[0], script.USAGE, bad)
        self.write(["Safety"], policy={"refunds": ["POLICY"]}, checks={"actions": []}, notes=[], given={"tools": ["GIVEN"]})
        self.assertEqual(self.run_script(JEV, YES)[0], script.OK)                # an empty value is evidence: sent as given
        self.assertEqual(Fake.seen[0][2]["state"], {"request": "TASK TEXT", "checks": {"actions": []}, "notes": [],
                                                    "policy": {"refunds": ["POLICY"]}, "given": {"tools": ["GIVEN"]}})

    def test_the_catalogue_gives_benchmark_and_setup_and_both_are_sent(self):
        spec = importlib.util.spec_from_file_location("label_catalogue_fields", SKILL / "scripts/catalogue_fields.py")
        fields = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fields)
        def printed(ref, dataset):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                fields.main([ref, dataset])
            return json.loads(out.getvalue())
        task, search = "agent.task/v1", "agent.search/v1"
        browse = printed("browsecomp", "test")                                 # search, and a public network
        self.assertEqual((list(browse["setup"]["required"]), browse["setup"]["available"]["web"]), ([task, search], "on"))
        self.assertIn("search", browse["setup"]["available"])
        alone = {"summary": "S.", "needs": [task, search], "datasets": [{"id": "d"}]}   # search alone: a collection, maybe
        self.assertEqual(fields.fields(alone, "d", ports.PORTS)["setup"]["available"]["web"], "unknown")
        self.assertEqual(printed("osworld2", "offline36")["benchmark"],        # what a task is, never how it is scored
                         "Long multi-app tasks on an Ubuntu desktop VM.")
        got = printed("simpleqa", "simpleqa")                                  # web tools off: closed book
        self.assertEqual(got["setup"], {"required": {task: mock.ANY}, "available": {"web": "off"}})
        self.write(["Communication"], **got)
        code, lines, _ = self.run_script(JEV, YES, argv=["--dry-run"], key="")
        self.assertEqual((code, lines[0]["body"]["state"]["setup"]["available"]), (script.OK, {"web": "off"}))
        self.assertEqual(lines[0]["body"]["state"]["benchmark"], got["benchmark"])

    def lines(self, *tasks):
        self.tasks.write_text("".join(json.dumps({"dataset": "d", "task": str(n), "state": {"request": "TASK TEXT"}, **t}) + "\n"
                                      for n, t in enumerate(tasks)))

    def test_every_axis_is_asked_but_those_skipped(self):
        axes = script.definitions()["axes"]
        ids = lambda names: [q["id"] for a in names for q in axes[a]["questions"]]
        self.lines({}, {"skip": ["Travel", "Memory"]}, {"skip": []})
        code, lines, err = self.run_script(JEV, YES, argv=["--dry-run"], key="")
        count = json.loads(err.splitlines()[-1])
        self.assertEqual((code, count["pairs"]), (script.OK, 3 * len(axes) - 2))
        self.assertEqual(list(lines[4]["body"]["questions"]), ids(axes))       # an empty skip: every one too
        self.assertNotIn("cost_usd", count)                                    # nothing prices a dry run
        self.assertEqual(list(lines[0]["body"]["questions"]), ids(axes))       # no axes: every one, in the file's order
        self.assertEqual(list(lines[2]["body"]["questions"]), ids(a for a in axes if a not in ("Travel", "Memory")))
        for bad in ({"skip": list(axes)}, {"skip": ["Stamina"]}, {"skip": ["Travel", "Travel"]}, {"skip": "Travel"}):
            self.lines(bad)
            self.assertEqual(self.run_script(JEV, YES, argv=["--dry-run"], key="")[0], script.USAGE, bad)
        self.assertEqual(Fake.seen, [])

    def test_axis_asks_only_those_axes_minus_each_skip(self):
        axes = script.definitions()["axes"]
        ids = lambda names: [q["id"] for a in names for q in axes[a]["questions"]]
        self.lines({}, {"skip": ["Travel"]}, {"skip": ["Travel", "Memory"]})   # the last has nothing left: passed over
        code, lines, err = self.run_script(JEV, YES, argv=["--axis", "Travel", "--axis", "Memory", "--dry-run"], key="")
        self.assertEqual((code, json.loads(err.splitlines()[-1])["pairs"], len(lines)), (script.OK, 3, 4))
        self.assertEqual(list(lines[0]["body"]["questions"]), ids(a for a in axes if a in ("Travel", "Memory")))
        self.assertEqual(list(lines[2]["body"]["questions"]), ids(["Memory"]))
        for bad in (["Stamina"], ["Travel", "Travel"]):
            code, lines, err = self.run_script(JEV, YES, argv=[*(x for a in bad for x in ("--axis", a)), "--dry-run"], key="")
            self.assertEqual((code, lines), (script.USAGE, []), bad)
            self.assertNotIn("Stamina", err)                                    # an argument is never repeated
        self.assertEqual(Fake.seen, [])

    def test_a_line_that_names_its_axes_is_refused_and_told_what_to_write(self):
        for bad in ({"axes": ["Communication"]}, {"skip": ["Travel"], "axes": ["Safety"]}, {"axes": []}):
            self.lines(bad)                                                     # never a way to ask fewer axes
            code, lines, err = self.run_script(JEV, YES, argv=["--dry-run"], key="")
            self.assertEqual((code, lines), (script.USAGE, []), bad)
            self.assertIn("line 1: axes is not read: every axis is asked. Remove it, and list in skip", err)
        text = SKILL.joinpath("SKILL.md").read_text()                          # each example holds one kind of rule
        for block in re.findall(r"```json\n(.*?)```", text, re.S):
            self.assertFalse('"tasks"' in block and re.search(r'\{"dataset": "\w+", "axes"', block), block)

    def test_a_run_says_each_task_and_a_rerun_asks_only_what_is_not_decided(self):
        decided = self.tasks.with_name("decisions.jsonl")
        argv = ["--decided", str(decided)]
        decided.write_text("")
        code, first, err = self.run_script(JEV, YES, argv=argv)
        self.assertEqual((code, len(Fake.seen)), (script.OK, 4))
        self.assertEqual(err.splitlines()[:2], ["1/2 d 0: 2 pairs", "2/2 d 1: 1 pairs"])   # a line per task as it ends
        self.assertIn("1/2 d 0: skipped, HTTP 422", self.run_script("acme/strict", JEV)[2])
        self.assertEqual(len(self.run_script(JEV, YES, argv=["--dry-run"], key="")[2].splitlines()), 1)

        decided.write_text("".join(json.dumps(line) + "\n" for line in first) + '{"definitions"')   # its last line cut short
        Fake.seen.clear()
        code, lines, err = self.run_script(JEV, YES, argv=argv)
        count = json.loads(err.splitlines()[-1])
        self.assertEqual((code, lines, Fake.seen), (script.OK, [], []))        # every pair decided: no call
        self.assertEqual((count["reused"], count["pairs"], count["calls"]), (3, 0, 0))

        decided.write_text(json.dumps(first[0]) + "\n")                        # task 0's Safety alone
        code, lines, err = self.run_script(JEV, YES, argv=[*argv, "--max-calls", "2"])
        self.assertEqual((code, [line["axis"] for line in lines]), (script.PARTIAL, ["Communication"]))   # the cap counts what is asked
        self.assertNotIn("safety_decline", Fake.seen[0][2]["questions"])
        self.assertEqual(json.loads(err.splitlines()[-1])["reused"], 1)

        decided.write_text("".join(json.dumps(line) + "\n" for line in first))
        Fake.seen.clear()
        self.assertEqual(len(self.run_script(JEV, NO, argv=argv)[1]), 3)        # other models: asked again
        self.write(["Communication", "Safety"], ["Travel"], notes="changed")
        self.assertEqual(len(self.run_script(JEV, YES, argv=argv)[1]), 3)       # another state: asked again
        Fake.seen.clear()
        code, _, err = self.run_script(JEV, YES, argv=["--decided", str(decided) + ".gone"])
        self.assertEqual((code, Fake.seen), (script.USAGE, []))
        self.assertIn("FileNotFoundError", err)

    def decided(self, *lines, tail=""):
        path = self.tasks.with_name("decisions.jsonl")
        path.write_text("".join(json.dumps(line) + "\n" for line in lines) + tail)
        return path, ["--decided", str(path)]

    def test_a_resumed_dry_run_shows_the_tasks_its_send_asks(self):
        first = self.run_script(JEV, YES)[1]
        _, argv = self.decided(*first[:2])                                     # task 0 decided, a cap of one task
        code, shown, err = self.run_script(JEV, YES, argv=[*argv, "--max-calls", "2", "--dry-run"], key="")
        self.assertEqual((code, json.loads(err.splitlines()[-1])["reused"]), (script.OK, 2))
        Fake.seen.clear()
        code, lines, _ = self.run_script(JEV, YES, argv=[*argv, "--max-calls", "2"])
        self.assertEqual((code, [line["task"] for line in lines]), (script.OK, ["1"]))
        self.assertEqual([body for _, _, body in Fake.seen], [line["body"] for line in shown])   # the task left, not the first

    def test_an_answered_call_is_kept_when_its_task_gets_no_decision(self):
        code, lines, err = self.run_script(JEV, "acme/envelope")               # one answer paid for, then a 402
        self.assertEqual((code, lines), (script.PARTIAL, []))
        self.assertEqual([(c["task"], c["model"], c["cost_usd"], list(c["answers"])) for c in self.costs],
                         [("0", JEV, 0.00000049, ["Safety", "Communication"])])
        path, argv = self.decided(*self.costs)                                 # kept in the file: summed once, and no decision
        Fake.seen.clear()
        code, lines, err = self.run_script(JEV, YES, argv=argv)                # the retry asks task 0's missing model alone
        count = json.loads(err.splitlines()[-1])
        self.assertEqual((code, [body["model"] for _, _, body in Fake.seen]), (script.OK, [YES, JEV, YES]))
        self.assertEqual((count["kept"], count["calls"], count["calls_before"], len(lines)), (1, 3, 1, 3))
        self.assertEqual(lines[1]["models"], {JEV: {"answer": "yes", "p": {"communication": 0.9}},   # as the file kept it
                                              YES: {"answer": "yes", "p": {"communication": 0.71}}})
        path.write_text(path.read_text() + self.raw)
        kept = [json.loads(line) for line in path.read_text().splitlines()]
        self.assertEqual(round(sum(k.get("cost_usd", 0) for k in kept), 8), 0.00000196)

        self.write(["Communication", "Safety"], ["Travel"], notes="changed")       # another state: its answer is not kept
        self.assertEqual(json.loads(self.run_script(JEV, YES, argv=argv)[2].splitlines()[-1])["kept"], 0)

    def test_a_reply_paid_for_that_does_not_read_is_not_asked_for_again(self):
        self.write(["Communication"])
        path, argv = self.decided()
        argv = [*argv, "--max-calls", "2"]
        with mock.patch.dict(STATUS, {YES: 402}):                              # one reply charged, then no credit
            code, lines, _ = self.run_script("acme/blank", YES, argv=argv)
        self.assertEqual((code, lines, [(c["model"], c["cost_usd"]) for c in self.costs]), (script.PARTIAL, [], [("acme/blank", 0.125)]))
        path.write_text(self.raw)
        Fake.seen.clear()
        code, lines, err = self.run_script("acme/blank", YES, argv=argv)       # the same cap: the model missing alone
        self.assertEqual((code, [body["model"] for _, _, body in Fake.seen]), (script.OK, [YES]))
        self.assertEqual((lines[0]["result"], lines[0]["models"]["acme/blank"]),
                         ("disagreement", {"answer": "unsure", "p": {"communication": None}, "unreadable": True}))
        path.write_text(path.read_text() + self.raw)
        self.assertEqual(sum(json.loads(line).get("cost_usd", 0) for line in path.read_text().splitlines()), 0.125 + USAGE["cost"])

    def test_the_cap_is_a_total_over_the_runs_appended_to_one_file(self):
        path, argv = self.decided()
        argv = [*argv, "--max-calls", "2"]
        code, lines, _ = self.run_script(JEV, YES, argv=argv)                  # task 0, then the cap
        self.assertEqual((code, len(Fake.seen), len(lines)), (script.PARTIAL, 2, 2))
        path.write_text(path.read_text() + self.raw)
        for more in ([], ["--dry-run"]):                                       # again, same cap: its calls are spent
            Fake.seen.clear()
            code, lines, err = self.run_script(JEV, YES, argv=[*argv, *more])
            count = json.loads(err.splitlines()[-1])
            self.assertEqual((code, lines, Fake.seen), (script.PARTIAL, [], []), more)
            self.assertEqual((count["calls"], count["calls_before"], count["stopped"]), (0, 2, "max-calls"), more)
        code, lines, err = self.run_script(JEV, YES, argv=[*argv[:2], "--max-calls", "4"])
        self.assertEqual((code, [line["task"] for line in lines], len(Fake.seen)), (script.OK, ["1"], 2))

        path, argv = self.decided()                                            # a failed call holds no line: not counted
        self.run_script(JEV, "acme/down", argv=argv)
        path.write_text(self.raw)
        Fake.seen.clear()
        code, lines, err = self.run_script(JEV, YES, argv=[*argv, "--max-calls", "4"])   # 2 answered, 2 missing: both fit
        self.assertEqual((code, len(lines), [body["model"] for _, _, body in Fake.seen]), (script.OK, 3, [YES, YES]))
        self.assertEqual(json.loads(err.splitlines()[-1])["calls_before"], 2)

    def test_a_429_is_waited_out_a_bounded_number_of_times(self):
        self.addCleanup(setattr, Fake, "busy", 0)
        Fake.busy = 2
        with mock.patch.object(script, "time") as clock:
            code, lines, err = self.run_script(JEV, "acme/busy")
        count = json.loads(err.splitlines()[-1])
        self.assertEqual((code, len(lines), count["retries"], count["calls"], count["failed"]), (script.OK, 3, 2, 4, 0))
        self.assertEqual([c.args for c in clock.sleep.call_args_list], [(w,) for w in script.BACKOFF[:2]])

        Fake.busy, tries = 99, len(script.BACKOFF) + 1                         # never free: each call gives up, the run goes on
        Fake.seen.clear()
        with mock.patch.object(script, "time") as clock:
            code, lines, err = self.run_script(JEV, "acme/busy")
        count = json.loads(err.splitlines()[-1])
        self.assertEqual((code, lines, len(Fake.seen), clock.sleep.call_count), (script.PARTIAL, [], 2 * (1 + tries), 2 * len(script.BACKOFF)))
        self.assertEqual([s["status"] for s in count["skipped"]], [429, 429])

    def test_a_file_cut_short_is_ended_at_a_line_before_a_run_appends_to_it(self):
        first = self.run_script(JEV, YES)[1]
        path, argv = self.decided(first[0], tail='{"definitions"')             # an append stopped inside a line
        self.run_script(JEV, YES, argv=[*argv, "--dry-run"], key="")
        self.assertTrue(path.read_text().endswith('{"definitions"'))           # a dry run writes nothing
        Fake.seen.clear()
        code, lines, _ = self.run_script(JEV, YES, argv=argv)
        path.write_text(path.read_text() + self.raw)                           # what `>>` does
        self.assertEqual((code, len(lines), len(Fake.seen)), (script.OK, 2, 4))
        self.assertEqual(len([json.loads(line) for line in path.read_text().splitlines()]), 1 + 2 + 4)   # every line reads
        Fake.seen.clear()
        code, lines, err = self.run_script(JEV, YES, argv=argv)                # the file as it now is: nothing left to ask
        self.assertEqual((code, lines, Fake.seen, json.loads(err.splitlines()[-1])["reused"]), (script.OK, [], [], 3))
        path.write_text(path.read_text().rstrip("\n"))                         # a whole line without its newline is kept
        self.assertEqual((self.run_script(JEV, YES, argv=argv)[1], Fake.seen, path.read_text()[-2:]), ([], [], "}\n"))

    def test_a_dry_run_reads_past_a_record_cut_inside_a_character(self):
        first = self.run_script(JEV, YES)[1]
        path, argv = self.decided(first[0])
        whole, cut = path.read_bytes(), '{"dataset": "d", "task": "caf'.encode() + "é".encode()[:1]
        path.write_bytes(whole + cut)
        code, shown, err = self.run_script(JEV, YES, argv=[*argv, "--dry-run"], key="")
        self.assertEqual((code, len(shown), json.loads(err.splitlines()[-1])["reused"]), (script.OK, 4, 1))
        self.assertEqual(path.read_bytes(), whole + cut)                       # read past, in memory alone
        Fake.seen.clear()
        code, lines, _ = self.run_script(JEV, YES, argv=argv)                  # the run removes it, and sends what was shown
        self.assertEqual((code, len(lines), path.read_bytes()), (script.OK, 2, whole))
        self.assertEqual([body for _, _, body in Fake.seen], [line["body"] for line in shown])
        path.write_bytes(whole + cut + b"\n" + whole)                          # a whole line that does not read: refused
        for more in ([], ["--dry-run"]):
            Fake.seen.clear()
            code, _, err = self.run_script(JEV, YES, argv=[*argv, *more])
            self.assertEqual((code, Fake.seen), (script.USAGE, []), more)
            self.assertIn("line 2", err)

    def test_results_give_each_pair_its_last_decision_for_the_current_models(self):
        self.write(["Safety"])
        path, argv = self.decided()
        for models in ((JEV, YES), (JEV, NO), (JEV, YES)):                     # agreed, another panel disagrees, back
            Fake.seen.clear()
            self.run_script(*models, argv=argv)
            path.write_text(path.read_text() + self.raw)
        last = json.loads(path.read_text().splitlines()[-1])
        self.assertEqual((Fake.seen, last["result"], set(last["models"])), ([], "disagreement", {JEV, NO}))   # the file's last line
        code, lines, _ = self.run_script(YES, JEV, argv=[*argv, "--results"], key="")
        self.assertEqual((code, [(line["result"], line.get("answer"), set(line["models"])) for line in lines]),
                         (script.OK, [("agreed", "yes", {JEV, YES})]))
        self.write(["Safety"], notes="changed")                                # another state: nothing decided it
        code, lines, _ = self.run_script(JEV, YES, argv=[*argv, "--results"], key="")
        self.assertEqual((code, lines, Fake.seen), (script.OK, [{"dataset": "d", "task": "0", "axis": "Safety", "result": "pending"}], []))
        self.assertEqual(self.run_script(JEV, YES, argv=[*argv, "--results", "--dry-run"], key="")[0], script.USAGE)

    def test_a_decision_is_reused_for_its_questions_and_its_set_of_models(self):
        first = self.run_script(JEV, YES)[1]
        _, argv = self.decided(*first)
        Fake.seen.clear()
        self.assertEqual((self.run_script(YES, JEV, argv=argv)[1], Fake.seen), ([], []))   # the same models, another order
        _, argv = self.decided({**first[0], "models": {JEV: {}, YES: {}}}, *first[1:])     # a decision without its answers
        self.assertEqual(([line["axis"] for line in self.run_script(JEV, YES, argv=argv)[1]], len(Fake.seen)), ([first[0]["axis"]], 2))
        _, argv = self.decided(*first)
        Fake.seen.clear()
        changed = script.definitions()
        changed["axes"]["Safety"]["questions"][0]["true"] += " Or a refund."    # the same version, another question
        with mock.patch.object(script, "definitions", return_value=changed):
            code, lines, err = self.run_script(JEV, YES, argv=argv)
        self.assertEqual((code, [line["axis"] for line in lines], len(Fake.seen)), (script.OK, ["Safety"], 2))
        self.assertEqual(json.loads(err.splitlines()[-1])["reused"], 2)
        self.assertNotEqual(lines[0]["questions"], first[0]["questions"])


class Workflow(unittest.TestCase):
    """The commands SKILL.md gives, run as written, and the reader's rules its update steps rely on."""

    def command(self, marker, **names):
        line = next(line for line in SKILL.joinpath("SKILL.md").read_text().splitlines() if marker in line)
        code = re.search(r"python3 -c '(.*)'$", line).group(1)
        for name, value in names.items():
            code = code.replace(name, value)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), warnings.catch_warnings():
            warnings.simplefilter("ignore", ResourceWarning)                    # a one-line command closes nothing
            exec(code, {})
        return out.getvalue()

    def test_every_release_of_the_benchmark_is_listed_with_its_datasets(self):
        every = definitions.load("benchmark", every=True)[0]
        key = max((b["key"] for b in every), key=[b["key"] for b in every].count)   # the entry with most releases
        want = [(definitions.version_identity(b), [d["id"] for d in b.get("datasets") or []]) for b in every if b["key"] == key]
        got = self.command("version_identity(b), [x", KEY=key).splitlines()
        self.assertEqual(got, [f"{identity} {datasets}" for identity, datasets in want])

    def test_a_contribution_reads_the_bundled_entry_beside_a_copy_of_the_user(self):
        every = definitions.load("benchmark", every=True)[0]
        key = max((b["key"] for b in every), key=[b["key"] for b in every].count)
        here = next(b["_here"] for b in every if b["key"] == key)
        tmp = tempfile.TemporaryDirectory(prefix="nullius-label-benchmark-")
        self.addCleanup(tmp.cleanup)
        copy = Path(tmp.name) / "benchmarks" / key
        shutil.copytree(here, copy)                                            # the user's copy: one release fewer
        d = json.loads(copy.joinpath("standard.json").read_text())
        d["versions"].pop(next(v for v in d["versions"] if v != d["default"]))
        copy.joinpath("standard.json").write_text(json.dumps(d))
        copy.joinpath("proofs.json").unlink(missing_ok=True)                   # it names the release removed
        listed = lambda: self.command("version_identity(b), [x", KEY=key).splitlines()
        text = SKILL.joinpath("SKILL.md").read_text()
        bundled = re.search(r"# a contribution: NULLIUS_CATALOGUE=(\S+) before each PYTHONPATH=", text).group(1)
        with mock.patch.dict(os.environ, {"NULLIUS_CATALOGUE": tmp.name}):
            ours = listed()
            self.assertTrue(ours)
            self.assertEqual(self.command("catalog.entry_dir(", KEY=key).strip(), str(copy))
        with mock.patch.dict(os.environ, {"NULLIUS_CATALOGUE": bundled.replace("REPO", str(SKILL.parents[2]))}):
            self.assertEqual((len(listed()), self.command("catalog.entry_dir(", KEY=key).strip()), (len(ours) + 1, here))
            self.assertRaises(ValueError, self.command, "catalog.writable_dir(", KEY=key)   # never written through the user's path

    def test_handover_checks_the_proposal_it_names_and_fails_without_it(self):
        b = definitions.load("benchmark")[0][0]
        tmp = tempfile.TemporaryDirectory(prefix="nullius-label-benchmark-")
        self.addCleanup(tmp.cleanup)
        entry = Path(tmp.name) / "benchmarks" / b["key"]
        shutil.copytree(b["_here"], entry)                                     # a proposal apart from the entry Nullius reads
        entry.joinpath(labels.FILE).unlink(missing_ok=True)
        run = lambda: self.command("labels.check(", ENTRY=str(entry), KEY=b["key"])
        self.assertRaises(FileNotFoundError, run)
        entry.joinpath(labels.FILE).write_text(json.dumps({"schema": 1, "labels": [{"axes": ["Stamina"]}]}))
        self.assertIn("unknown axis 'Stamina'", run())
        entry.joinpath(labels.FILE).write_text(json.dumps({"schema": 1, "labels": [{"axes": ["Safety"]}]}))
        self.assertEqual(run(), "()\n")
        self.assertRaises(SystemExit, lambda: self.command("labels.check(", ENTRY=str(entry), KEY="no-such-benchmark"))

    def test_an_update_gives_the_result_only_once_the_old_rules_are_reconciled(self):
        bench = [{"key": "shop", "_version": "v1", "datasets": [{"id": "retail"}]}]
        rule = lambda **r: {"dataset": "retail", "checked": ["v1"], "tasks": ["42"], **r}
        axes = lambda *rules: labels.check({"schema": 1, "labels": list(rules)}, bench).axes("v1", "retail", "42")
        old = [rule(axes=["Travel"]), rule(**{"not": ["Communication"]})]
        self.assertEqual(axes(*old, rule(axes=["Communication"])), {"Travel"})   # a field rule added alone: the old `not` wins
        self.assertEqual(axes(rule(axes=["Communication"])), {"Communication"})   # out of the `not` rule, and Travel disagreed
        self.assertEqual(axes({"dataset": "retail", "axes": ["Travel"]}), {"Travel"})   # a dataset rule stays: a conflict to report


if __name__ == "__main__":
    unittest.main()
