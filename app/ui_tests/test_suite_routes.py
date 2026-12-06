"""A suite on its pages and from the builder: a group of the Benchmarks page, its own page, the Agent step's grid by the
members chosen, and a Run that starts an ordinary run per member and participant, queued, in the suite's own workspace.
The suite is the fixture's (tests/fixtures/suites), a user entry here: none is bundled."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from nullius import execution, prerequisites
from .test_routes import web


FIXTURE = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "suites"
CHECKS = {"version": 1, "harness": "standard", "name": "smoke-checks", "benchmark": "smoke", "others": ["nop"], "provider": "openai",
          "model": "", "where": "local", "datasets": ["gsm8k.test", "simpleqa.simpleqa"]}


class SuiteRoutes(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack(); self.addCleanup(self.stack.close)
        self.tmp = Path(tempfile.mkdtemp(prefix="nullius-suite-")); self.addCleanup(shutil.rmtree, self.tmp, True)
        shutil.copytree(FIXTURE, self.tmp / "catalogue" / "suites")
        self.stack.enter_context(patch.dict(os.environ, {"HOSTS": "", "RUNS_DIR": str(self.tmp / "runs"), "OPENAI_API_KEY": "sk-0123456789abcdef",
                                                         "NULLIUS_CATALOGUE": str(self.tmp / "catalogue")}))
        self.stack.enter_context(patch.dict(web.app.config, TESTING=True))
        self.stack.enter_context(patch.dict(execution.EXECUTIONS, clear=True))
        self.stack.enter_context(patch.object(prerequisites, "docker_here", lambda fresh=False: None))
        self.stack.enter_context(patch.object(web.shared, "WS_HOME", str(self.tmp / "workspaces")))
        self.stack.enter_context(patch.dict(web.shared.STATE, {"workspace": None, "roots": [], "job_roots": []}))
        self.started = []
        # started, and left waiting: no thread runs anything
        self.stack.enter_context(patch.object(execution.Execution, "start", lambda ex: self.started.append(ex) or ex))
        self.client = web.app.test_client()
        r = self.client.get("/new-run"); self.addCleanup(r.close)
        with self.client.session_transaction() as s:
            self.headers = {"Origin": "http://localhost", "X-CSRF-Token": s["csrf"]}

    def get(self, url):
        r = self.client.get(url); self.addCleanup(r.close)
        return r

    def post(self, url, body):
        r = self.client.post(url, data=json.dumps(body), content_type="application/json", headers=self.headers)
        self.addCleanup(r.close); return r

    def run_it(self, recipe=CHECKS):
        """Review, then Run with what Review showed."""
        digest = self.post("/new-run/runner", {"recipe": recipe}).get_json()["suite"]["digest"]
        return self.post("/run", {"recipe": recipe, "reviewed": digest})

    def test_the_pages_list_the_suite_apart_and_its_members(self):
        page = self.get("/benchmarks").get_data(as_text=True)
        self.assertLess(page.index("<h3>Suites</h3>"), page.index('href="/suites/smoke"'))
        self.assertLess(page.index('href="/suites/smoke"'), page.index("<h3>Benchmarks</h3>"))
        own = self.get("/suites/smoke")
        self.assertEqual(own.status_code, 200)
        self.assertIn('href="/benchmarks/longmemeval"', own.get_data(as_text=True))
        self.assertIn("Its own procedure", own.get_data(as_text=True))
        self.assertEqual(self.get("/suites/nope").status_code, 404)
        # a member is found by its name
        text = own.get_data(as_text=True)
        self.assertRegex(text, r'data-search="[^"]*gsm8k')
        self.assertIn('href="/benchmarks/gsm8k"', text)                     # no version of its own: its page
        self.assertIn("<h3>Suites</h3>", self.get("/new-run/benchmarks").get_data(as_text=True))

    def test_a_task_file_that_is_no_object_leaves_the_benchmarks_reachable(self):
        (self.tmp / "catalogue" / "suites" / "smoke" / "2026-12.json").write_text("[]")
        page = self.get("/benchmarks")
        self.assertEqual(page.status_code, 200)
        self.assertIn('href="/benchmarks/gsm8k"', page.get_data(as_text=True))
        self.assertEqual(self.get("/benchmarks/gsm8k").status_code, 200)

    def test_the_agent_grid_greys_an_agent_by_the_members_chosen_and_says_its_backend(self):
        every = self.get("/new-run/agents?benchmark=smoke").get_data(as_text=True)
        self.assertIn("Cannot run", every)                                   # one that fits no member stays greyed
        # one that fits some is offered, with the members unsupported for it and why
        at = every.index('id="pick-opencode"')
        card = every[at:every.index("</article>", at)]
        self.assertIn("Unsupported: OSWorld1", card)
        self.assertIn("OSWorld1: needs agent.computer/v1", card)
        self.assertNotIn("disabled", every[every.rindex("<article", 0, at):at] + card)
        some = self.get("/new-run/agents?benchmark=smoke&members=gsm8k.test,simpleqa.simpleqa").get_data(as_text=True)
        card = some[some.index('id="pick-digitalmate-0.1.13"') - 2000:some.index('id="pick-digitalmate-0.1.13"') + 3000]
        self.assertIn("container backend", card)
        at = some.index('id="pick-opencode"')
        self.assertNotIn("Cannot run", some[at:some.index("</article>", at)])

    def test_review_reads_only_and_run_queues_ordinary_runs_in_the_suite_s_workspace(self):
        out = self.post("/new-run/runner", {"recipe": CHECKS}).get_json()
        self.assertEqual((out["errors"], len(out["jobs"]), out["suite"]["workspace"]), ([], 2, "suite-smoke-2026-12"))
        self.assertFalse((self.tmp / "catalogue" / "sets").exists())          # Review wrote no task set
        for more, status, said in (({"workspace": "mine"}, 400, "A suite's runs go into its own workspace, suite-smoke-2026-12."),
                                   ({}, 400, 'A suite starts from its Review: send the digest it showed as "reviewed".'),
                                   ({"reviewed": "0" * 64}, 409, "The suite's runs changed since Review: review them again.")):
            r = self.post("/run", {"recipe": CHECKS, **more})
            self.assertEqual((r.status_code, r.get_json()["error"], self.started), (status, said, []))
        r = self.post("/run", {"recipe": CHECKS, "reviewed": out["suite"]["digest"]})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        plans = [ex.plan for ex in self.started]
        queue = plans[0].queue                                                # the launch's own id, in every run of it
        self.assertRegex(queue, r"^smoke-checks-[0-9a-f]{8}$")
        self.assertEqual([(p.name, p.queue, p.queue_runs, p.after, p.keyless, len(p.steps())) for p in plans],
                         [("smoke-checks-gsm8k-nop", queue, ["smoke-checks-gsm8k-nop", "smoke-checks-simpleqa-nop"], "", True, 1),
                          ("smoke-checks-simpleqa-nop", queue, ["smoke-checks-gsm8k-nop", "smoke-checks-simpleqa-nop"], "smoke-checks-gsm8k-nop", False, 1)])
        self.assertEqual(({j["launch"] for p in plans for j in p.jobs}, plans[1].queue_recipe), ({queue}, CHECKS))
        self.assertEqual([p.key_var for p in plans], ["OPENAI_API_KEY"] * 2)
        self.assertIn("--set smoke-2026-12 --set-hash ", plans[0].script)
        self.assertIn(f"--suite smoke@2026-12:{out['suite']['digest']}", plans[1].script)
        self.assertEqual(sorted(os.listdir(self.tmp / "catalogue" / "sets")), ["gsm8k", "gsm8k.lock", "simpleqa", "simpleqa.lock"])
        self.assertEqual(execution.recorded(self.started[1].dir)[1]["after"], "smoke-checks-gsm8k-nop")       # saved with the launch
        # the suite's workspace is the open one, and the Runs page shows the launch by the suite's name
        self.assertEqual((web.shared.STATE["workspace"].name, {ex.workspace for ex in self.started}), ("suite-smoke-2026-12", {"suite-smoke-2026-12"}))
        page = self.get("/runs?view=launch").get_data(as_text=True)
        self.assertIn("<h2>Suite smoke test 2026-12 · 3 tasks</h2>", page)
        self.assertIn("0 runs · 2 checks", page)
        self.assertIn(f'action="/launch/{queue}/stop"', page)                # Stop suite, while a run of it has not ended
        # a name a suite's launch has had is not taken twice, whichever members: their runs would join one launch
        again = self.post("/new-run/runner", {"recipe": dict(CHECKS, datasets=["humaneval.humaneval"])}).get_json()["suite"]["digest"]
        r = self.post("/run", {"recipe": dict(CHECKS, datasets=["humaneval.humaneval"]), "reviewed": again})
        self.assertEqual((r.status_code, r.get_json()["error"], len(self.started)), (409, "smoke-checks is a launch already: give this one another name.", 2))
        # a run's suite mark is its launch's to write: an ordinary recipe that carries one is refused
        r = self.post("/run", {"recipe": dict(plans[0].recipe, name="copied")})
        self.assertEqual((r.status_code, len(self.started)), (400, 2))
        self.assertIn("one run of a suite", r.get_json()["error"])

    def test_a_stopped_suite_shows_its_cancelled_runs_and_runs_the_rest_as_reviewed(self):
        self.assertEqual(self.run_it().status_code, 200)
        first, second = self.started
        first.state = "done"; first._save()
        second.state = "stopped"; second._save()                              # it never had its turn
        page = self.get("/runs?view=launch").get_data(as_text=True)
        self.assertIn("cancelled", page)
        self.assertIn(f'action="/launch/{first.plan.queue}/rest"', page)
        r = self.client.post(f"/launch/{first.plan.queue}/rest", data={"csrf": self.headers["X-CSRF-Token"]}, headers={"Origin": "http://localhost"})
        self.addCleanup(r.close)
        self.assertEqual(r.status_code, 302)
        rest, = self.started[2:]                                              # the one that did not finish, alone
        self.assertEqual((rest.plan.name, rest.plan.after, rest.plan.queue_recipe["only"]), ("smoke-checks-rest-simpleqa-nop", "", [["simpleqa.simpleqa", "nop"]]))
        self.assertNotEqual(rest.plan.queue, first.plan.queue)
        self.assertEqual(rest.plan.recipe["suite"]["hash"], second.plan.recipe["suite"]["hash"])
        # once: not offered, nor started again, while that rest has not ended
        self.assertNotIn("/rest\"", self.get("/runs?view=launch").get_data(as_text=True))
        r = self.client.post(f"/launch/{first.plan.queue}/rest", data={"csrf": self.headers["X-CSRF-Token"]}, headers={"Origin": "http://localhost"})
        self.addCleanup(r.close)
        self.assertEqual(len(self.started), 3)
        # nor when a restart could not read that rest's record: its plan still says whose rest it is
        record = Path(rest.dir) / "run.json"
        kept = record.read_text(); record.write_text("{")
        del execution.EXECUTIONS[rest.id]
        self.assertTrue(web.execute.rest(first.plan.queue)["open"])
        r = self.client.post(f"/launch/{first.plan.queue}/rest", data={"csrf": self.headers["X-CSRF-Token"]}, headers={"Origin": "http://localhost"})
        self.addCleanup(r.close)
        self.assertEqual(len(self.started), 3)
        record.write_text(kept); execution.EXECUTIONS[rest.id] = rest
        # a member whose definition moved since is not run as if reviewed
        rest.state = "failed"; rest._save()
        from nullius.standard.runner import suites
        with patch.object(suites, "pin", lambda b, o=None: "0" * 64):
            r = self.client.post(f"/launch/{rest.plan.queue}/rest", data={"csrf": self.headers["X-CSRF-Token"]}, headers={"Origin": "http://localhost"})
            self.addCleanup(r.close)
        self.assertEqual(len(self.started), 3)

    PARTIAL = dict(CHECKS, name="smoke-some", others=["opencode"], model="gpt-5-mini", datasets=["gsm8k.test", "osworld1.test_all"], unsandboxed=True)

    def test_an_agent_runs_the_members_it_fits_and_the_launch_says_the_unsupported_ones(self):
        out = self.post("/new-run/runner", {"recipe": self.PARTIAL}).get_json()
        self.assertEqual(out["errors"], [])
        self.assertEqual([(x["member"], x["name"], x["tasks"]) for x in out["suite"]["unsupported"]], [("osworld1.test_all", "OpenCode", 1)])
        self.assertEqual(self.post("/run", {"recipe": self.PARTIAL, "reviewed": out["suite"]["digest"]}).status_code, 200)
        run, = self.started                                                   # the member it fits, alone
        self.assertEqual((run.plan.name, [x["member"] for x in run.plan.recipe["suite"]["unsupported"]]), ("smoke-some-gsm8k-opencode", ["osworld1.test_all"]))
        self.assertEqual(sorted(x for x in os.listdir(self.tmp / "catalogue" / "sets") if not x.endswith(".lock")), ["gsm8k"])     # no task set for a member not run
        page = self.get("/runs?view=launch").get_data(as_text=True)
        self.assertIn("<summary>1 task unsupported</summary>", page)
        self.assertIn("<li>OpenCode: OSWorld1: needs agent.computer/v1", page)
        run.plan.recipe["suite"]["unsupported"][0]["tasks"] = "1"                 # a plan restored with a count that is no number
        page = self.get("/runs?view=launch")
        self.assertEqual(page.status_code, 200)
        self.assertIn("<summary>1 member unsupported</summary>", page.get_data(as_text=True))
        run.plan.recipe["suite"]["unsupported"][0]["tasks"] = 1
        # the rest never retries an unsupported member: it has no run
        run.state = "failed"; run._save()
        self.assertEqual(list(web.execute.rest(run.plan.queue)["marks"]), [("gsm8k.test", "opencode")])

    def test_the_rest_is_refused_when_the_unsupported_members_of_a_run_changed(self):
        self.assertEqual(self.run_it().status_code, 200)
        first, second = self.started
        first.state = "failed"; first._save()
        second.state = "stopped"; second._save()
        real = web.execute.standard_recipe.compile

        def changed(recipe, *a, **kw):
            out = real(recipe, *a, **kw)
            if out.get("suite"):
                out["suite"]["unsupported"] = [{"member": "osworld1.test_all", "who": out["runs"][0]["who"], "why": "new"}]
            return out
        with patch.object(web.execute.standard_recipe, "compile", changed):
            r, status = self.rest(first.plan.queue)
        self.assertEqual((status, len(self.started)), (409, 2))
        self.assertIn("no longer what was reviewed: review the suite again in the builder.", r.get_json()["error"])

    def unfit(self, *pairs):
        """``suites.plan``'s fit, with these (agent, benchmark) pairs no longer fitting: the catalogue moved."""
        from nullius.standard.runner import suites
        real = suites.match.fit
        return patch.object(suites.match, "fit", lambda b, o: real(b, o) + (["no longer"] if (o["key"], b["key"]) in pairs else []))

    def rest(self, queue):
        with web.app.test_request_context():
            got = web.execute.rest_of(queue)
        return got if isinstance(got, tuple) else (got, got.status_code)

    def test_a_run_its_agent_lost_the_fit_of_is_refused_as_stale_at_run_and_at_the_rest(self):
        two = dict(self.PARTIAL, datasets=["gsm8k.test", "simpleqa.simpleqa"])
        digest = self.post("/new-run/runner", {"recipe": two}).get_json()["suite"]["digest"]
        with self.unfit(("opencode", "gsm8k"), ("opencode", "simpleqa")):         # it fits none of them now
            r = self.post("/run", {"recipe": two, "reviewed": digest})
        self.assertEqual((r.status_code, self.started), (409, []))
        self.assertIn("The suite's runs changed since Review: review them again.", r.get_json()["error"])
        # the API says it as Run does, before the errors the change caused
        checked = self.api("/runs/check", {"recipe": two}).get_json()["reviewed"]
        with self.unfit(("opencode", "gsm8k"), ("opencode", "simpleqa")):
            r = self.api("/runs", {"recipe": two, "reviewed": checked})
        self.assertEqual((r.status_code, self.started), (409, []), r.get_json())
        self.assertIn("The suite's runs changed since Review: review them again.", r.get_json()["error"])
        self.assertEqual(self.post("/run", {"recipe": two, "reviewed": digest}).status_code, 200)
        first, second = self.started
        first.state = "failed"; first._save()
        second.state = "done"; second._save()
        with self.unfit(("opencode", "gsm8k")):                                   # its only run left no longer runs
            r, status = self.rest(first.plan.queue)
        self.assertEqual((status, len(self.started)), (409, 2))
        self.assertIn("no longer what was reviewed: review the suite again in the builder.", r.get_json()["error"])

    def api(self, path, body):
        from nullius import access
        if not hasattr(self, "token"):
            self.stack.enter_context(patch.dict(os.environ, {"NULLIUS_HOME": str(self.tmp / "home")}))
            self.token, _ = access.create("suite", "run")
        r = self.client.post("/api/v1" + path, data=json.dumps(body), content_type="application/json", headers={"Authorization": "Bearer " + self.token})
        self.addCleanup(r.close); return r

    def test_a_suite_gone_since_review_is_refused_as_stale_by_run_and_the_api(self):
        digest = self.post("/new-run/runner", {"recipe": CHECKS}).get_json()["suite"]["digest"]
        checked = self.api("/runs/check", {"recipe": CHECKS}).get_json()["reviewed"]
        shutil.rmtree(self.tmp / "catalogue" / "suites" / "smoke")
        for r in (self.post("/run", {"recipe": CHECKS, "reviewed": digest}), self.api("/runs", {"recipe": CHECKS, "reviewed": checked})):
            self.assertEqual(r.status_code, 409, r.get_json())
            self.assertIn("The suite reviewed is no longer in the catalogue", r.get_json()["error"])
        self.assertEqual(self.started, [])

    def test_the_rest_runs_the_suite_version_its_launch_ran_never_the_default_now(self):
        self.assertEqual(self.run_it().status_code, 200)
        first, second = self.started
        first.state = "failed"; first._save()
        second.state = "done"; second._save()
        path = self.tmp / "catalogue" / "suites" / "smoke" / "suite.json"
        doc = json.loads(path.read_text())
        doc["versions"]["2027-01"] = doc["versions"]["2026-12"]                      # the same tasks, the default now
        doc["default"] = "2027-01"
        ran = doc["versions"].pop("2026-12")
        path.write_text(json.dumps(doc))
        r, status = self.rest(first.plan.queue)                                    # the version it ran is gone
        self.assertEqual((status, len(self.started)), (409, 2), r.get_json())
        self.assertIn("The suite version this launch ran is no longer here", r.get_json()["error"])
        doc["versions"]["2026-12"] = ran
        path.write_text(json.dumps(doc))
        r, status = self.rest(first.plan.queue)
        self.assertEqual((status, len(self.started)), (200, 3), r.get_json())
        self.assertEqual((self.started[-1].plan.recipe["suite"]["version"], self.started[-1].plan.recipe["suite"]["member"]), ("2026-12", first.plan.recipe["suite"]["member"]))

    def test_a_suite_removed_during_the_submission_is_refused_as_stale_by_run_and_the_api(self):
        import inspect
        gone = lambda: shutil.rmtree(self.tmp / "catalogue" / "suites" / "smoke", ignore_errors=True)
        in_start = lambda: any(f.function == "_start_suite" for f in inspect.stack())
        real_compile, real_check = web.execute.standard_recipe.compile, web.execute.providers_problem

        def compiled_after(recipe, *a, **kw):                   # removed after Run dispatched it, before its compile
            if in_start():
                gone()
            return real_compile(recipe, *a, **kw)

        def checked_after(*a, **kw):                             # removed after the compile, before the task sets are frozen
            if in_start():
                gone()
            return real_check(*a, **kw)
        for point in (patch.object(web.execute.standard_recipe, "compile", compiled_after), patch.object(web.execute, "providers_problem", checked_after)):
            for send in ("run", "api"):
                shutil.rmtree(self.tmp / "catalogue" / "suites", ignore_errors=True)
                shutil.copytree(FIXTURE, self.tmp / "catalogue" / "suites")
                if send == "run":
                    digest = self.post("/new-run/runner", {"recipe": CHECKS}).get_json()["suite"]["digest"]
                    with point:
                        r = self.post("/run", {"recipe": CHECKS, "reviewed": digest})
                else:
                    digest = self.api("/runs/check", {"recipe": CHECKS}).get_json()["reviewed"]
                    with point:
                        r = self.api("/runs", {"recipe": CHECKS, "reviewed": digest})
                self.assertEqual(r.status_code, 409, (send, r.get_json()))
                self.assertIn("The suite reviewed is no longer in the catalogue", r.get_json()["error"])
        self.assertEqual(self.started, [])

    def test_the_rest_keeps_the_backend_reviewed_before_any_error_it_causes(self):
        # no yes to running unsandboxed: the agent left on this machine would be an error of the compile
        both = dict(self.PARTIAL, others=["opencode", "digitalmate@0.1.13"], datasets=["gsm8k.test", "simpleqa.simpleqa"], unsandboxed=False)
        self.assertEqual(self.run_it(both).status_code, 200)
        for ex in self.started:
            ex.state = "failed" if (ex.plan.recipe["suite"]["member"], ex.plan.recipe["suite"]["who"]) == ("gsm8k.test", "opencode") else "done"; ex._save()
        with self.unfit(("digitalmate", "gsm8k")):
            r, status = self.rest(self.started[0].plan.queue)
        self.assertEqual((status, len(self.started)), (409, 4), r.get_json())
        self.assertIn("is no longer what was reviewed", r.get_json()["error"])

    def test_the_rest_keeps_the_backend_reviewed(self):
        both = dict(self.PARTIAL, others=["opencode", "digitalmate@0.1.13"], datasets=["gsm8k.test", "simpleqa.simpleqa"])
        self.assertEqual(self.run_it(both).status_code, 200)
        runs = {(ex.plan.recipe["suite"]["member"], ex.plan.recipe["suite"]["who"]): ex for ex in self.started}
        self.assertEqual({ex.plan.recipe["suite"]["bound"]["backend"] for ex in runs.values()}, {"container"})     # DigitalMate's, for both agents
        for key, ex in runs.items():
            ex.state = "failed" if key == ("gsm8k.test", "opencode") else "done"; ex._save()
        with self.unfit(("digitalmate", "gsm8k")):                               # the agent that needed the container is gone from the member
            r, status = self.rest(self.started[0].plan.queue)
        self.assertEqual((status, len(self.started)), (409, 4), r.get_json())
        self.assertIn("is no longer what was reviewed", r.get_json()["error"])

    def test_the_rest_reads_the_unsupported_members_whatever_their_order_in_the_suite_s_file(self):
        many = dict(self.PARTIAL, datasets=["gsm8k.test", "humaneval.humaneval", "osworld1.test_all"])
        with self.unfit(("opencode", "humaneval")):
            self.assertEqual(self.run_it(many).status_code, 200)
            run, = self.started
            self.assertEqual([x["member"] for x in run.plan.recipe["suite"]["unsupported"]], ["humaneval.humaneval", "osworld1.test_all"])
            run.state = "failed"; run._save()
            tasks = self.tmp / "catalogue" / "suites" / "smoke" / "2026-12.json"
            doc = json.loads(tasks.read_text())
            doc["tasks"].sort(key=lambda t: t["benchmark"] != "osworld1")     # OSWorld1 first: the same list, in another order
            tasks.write_text(json.dumps(doc))
            r, status = self.rest(run.plan.queue)
        self.assertEqual((status, len(self.started)), (200, 2), r.get_data(as_text=True))

    def test_a_copied_launch_says_its_unsupported_members_as_its_jobs_recorded_them(self):
        from types import SimpleNamespace
        from nullius.standard.runner import suites
        s = suites.find("smoke")
        job = lambda agent, **more: SimpleNamespace(identity={"agent": agent}, agent_name=agent, suite=dict(key="smoke", version="2026-12", hash=s["hash"], **more))
        got = web.runs._unsupported_of([job("nop"), job("opencode", unsupported=[{"member": "osworld1.test_all", "why": "needs a desktop"}]),
                                        job("opencode", unsupported=[{"member": "osworld1.test_all", "why": "needs a desktop"}]), job("goose", unsupported="no")])
        self.assertEqual(got, [{"member": "osworld1.test_all", "why": "needs a desktop", "name": "opencode", "tasks": 1}])

    def test_the_rest_of_a_launch_gets_what_is_left_of_its_ceiling(self):
        self.assertEqual(self.run_it().status_code, 200)
        first, second = self.started
        first.plan.queue_recipe["max_usd"] = 10                               # the suite's ceiling, as the launch kept it
        first.state = "done"; first._save()
        second.state = "stopped"; second._save()
        sent = []
        def start(recipe, into, reviewed):
            sent.append(recipe)
            return web.execute.jsonify(ok=True)
        ask = lambda: self.addCleanup(self.client.post(f"/launch/{first.plan.queue}/rest", data={"csrf": self.headers["X-CSRF-Token"]},
                                                       headers={"Origin": "http://localhost"}).close)
        with patch.object(web.execute, "_start_suite", start), patch.object(web.execute, "unpriced", lambda models: []):
            with patch.object(web.execute, "_spent", lambda ex: 4.9 if ex is second else 0.0):
                ask()
            self.assertEqual((sent[0]["max_usd"], sent[0]["rest_of"], sent[0]["only"]),
                             (5.1, {"queue": first.plan.queue, "max_usd": 10.0}, [["simpleqa.simpleqa", "nop"]]))
            with patch.object(web.execute, "_spent", lambda ex: 5.0):         # the ceiling is spent: nothing starts
                ask()
            self.assertEqual(len(sent), 1)
        # a run stopped before its result: what its first ledger holds; a unit begun and no ledger: its whole share
        from nullius.standard.calls import ledger
        second.plan.recipe["max_usd"] = 5
        job = Path(second.dir) / "jobs" / second.plan.jobs[0]["name"]
        (job / ".work" / "ledger").mkdir(parents=True)
        book = ledger.Ledger.create(str(job / ".work" / "ledger" / "ledger.json"), max_usd=5)
        book.settle(book.reserve(4.9)[0], 4.9)
        self.assertEqual(web.execute._spent(second), 4.9)
        shutil.rmtree(job / ".work"); (job / "0001__u0000").mkdir(); (job / "0001__u0000" / "result.json").write_text("{}")
        self.assertEqual(web.execute._spent(second), 5.0)
        # a rest's own rest counts from the first launch's ceiling, and what every launch of it spent
        second.plan.queue_recipe = dict(sent[0])
        self.assertEqual(web.execute.rest(second.plan.queue)["ceiling"], 10.0)

    def test_deleting_an_ended_launch_gives_none_of_its_spending_back(self):
        self.assertEqual(self.run_it().status_code, 200)
        first, second = self.started
        first.plan.queue_recipe["max_usd"] = 10
        first.state = "done"; first._save()
        second.state = "failed"; second._save()
        cost = {second.plan.name: 4.0}
        ask = lambda queue: self.addCleanup(self.client.post(f"/launch/{queue}/rest", data={"csrf": self.headers["X-CSRF-Token"]},
                                                             headers={"Origin": "http://localhost"}).close)
        with patch.object(web.execute, "unpriced", lambda models: []), patch.object(web.execute, "_spent", lambda ex: cost.get(ex.plan.name, 0.0)):
            ask(first.plan.queue)
            one = self.started[2]
            self.assertEqual(one.plan.queue_recipe["max_usd"], 6.0)
            one.state = "failed"; one._save(); cost[one.plan.name] = 1.0
            execution.delete([first.plan.name, second.plan.name], web.shared.WS_HOME)      # the first launch, ended, deleted as any
            self.assertNotIn(second.id, execution.EXECUTIONS)
            ask(one.plan.queue)
            two = self.started[3]
            self.assertEqual(two.plan.queue_recipe["max_usd"], 5.0)           # 10 less the 4 and the 1, not 9
            two.state = "failed"; two._save()
            execution.delete([two.plan.name], web.shared.WS_HOME)            # the last rest gone: what it spent is not known
            ask(one.plan.queue)
            self.assertEqual(len(self.started), 4)

    def test_a_run_deleted_alone_before_the_first_rest_leaves_no_cap_to_give(self):
        self.assertEqual(self.run_it().status_code, 200)
        first, second = self.started
        first.plan.queue_recipe["max_usd"] = 10
        first.state = "done"; first._save()                                   # it spent 4 of the 10
        second.state = "failed"; second._save()
        execution.delete([first.plan.name], web.shared.WS_HOME)               # deleted alone, as the Roots dialog does
        with patch.object(web.execute, "unpriced", lambda models: []), patch.object(web.execute, "_spent", lambda ex: 0.0):
            r = self.client.post(f"/launch/{second.plan.queue}/rest", data={"csrf": self.headers["X-CSRF-Token"]}, headers={"Origin": "http://localhost"})
            self.addCleanup(r.close)
        self.assertEqual(len(self.started), 2)                                # not 10 again for the one that is left

    def test_a_run_held_without_its_plan_is_on_its_launch_and_in_its_rest(self):
        self.assertEqual(self.run_it().status_code, 200)
        first, second = self.started
        first.state = "done"; first._save()
        second.state = "failed"; second._save()
        os.remove(os.path.join(second.dir, "plan.json"))
        execution.EXECUTIONS.clear()                                          # Nullius restarted
        self.assertEqual(execution.restore(), [])
        held = next(e for e in execution.EXECUTIONS.values() if e.lost)
        self.assertEqual((held.plan.name, held.plan.queue, held.state), (second.plan.name, first.plan.queue, "failed"))
        page = self.get("/runs?view=launch").get_data(as_text=True)
        self.assertIn(second.plan.name, page)
        self.assertEqual(list(web.execute.rest(first.plan.queue)["marks"]), [("simpleqa.simpleqa", "nop")])

    def test_stop_is_the_queue_s_and_its_runs_are_not_deleted_while_one_waits(self):
        self.assertEqual(self.run_it().status_code, 200)
        first, second = self.started
        self.assertIn("Stop suite</button>", self.get(f"/job/{second.plan.name}").get_data(as_text=True))
        first.state = "done"                                                 # the first ended, the second waits its turn
        with self.assertRaisesRegex(ValueError, "one of a suite's runs, and some have not ended"):
            execution.deletable([first.plan.name])
        r = self.post(f"/run/{first.id}/stop", {})
        self.assertEqual((r.status_code, second.state), (200, "stopping"))
        self.assertTrue(os.path.exists(os.path.join(first.dir, execution.QUEUE_STOP)))

    def test_a_run_whose_key_is_not_set_starts_nothing(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": ""}):
            r = self.run_it()                                                   # the judged member's check needs its judge's key
        self.assertEqual((r.status_code, self.started), (400, []))
        self.assertIn("OPENAI_API_KEY is not set in Settings", r.get_json()["error"])
        self.assertFalse((self.tmp / "catalogue" / "sets").exists())

    def test_a_suite_named_as_a_benchmark_never_takes_its_place(self):
        shutil.copytree(self.tmp / "catalogue" / "suites" / "smoke", self.tmp / "catalogue" / "suites" / "gsm8k")
        out = self.post("/new-run/runner", {"recipe": dict(CHECKS, benchmark="gsm8k", datasets=["test"])}).get_json()
        self.assertEqual((out["errors"], "suite" in out, out["review"][0][1]), ([], False, "Benchmark"))
        self.assertNotIn('href="/suites/gsm8k"', self.get("/benchmarks").get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
