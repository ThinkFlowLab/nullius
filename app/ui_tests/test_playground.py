"""The Playground's writes (``web/playground.py``): a task added, edited and deleted through the tasks store, refused
from another host or without the form's token, and what the page saves is what ``nullius standard task show``
prints, a task the command adds with the same fields getting the same id. A user catalogue of its own; no network."""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from nullius.standard import cli
from nullius.standard.tasks import store
from .test_routes import web

KEY = "my-tasks"


class Playground(unittest.TestCase):
    def setUp(self):
        stack = ExitStack(); self.addCleanup(stack.close)
        self.tmp = tempfile.mkdtemp(prefix="nullius-playground-"); self.addCleanup(shutil.rmtree, self.tmp, True)
        stack.enter_context(patch.dict(os.environ, NULLIUS_HOME=os.path.join(self.tmp, "home"),
                                       NULLIUS_CATALOGUE=os.path.join(self.tmp, "catalogue")))
        stack.enter_context(patch.dict(web.app.config, TESTING=True))
        self.client = web.app.test_client()
        self.notes = Path(self.tmp, "given", "notes")
        (self.notes / "sub").mkdir(parents=True)
        (self.notes / "a.txt").write_text("hello\n")
        (self.notes / "sub" / "b.txt").write_text("b\n")

    def get(self, url, **kw):
        r = self.client.get(url, **kw); self.addCleanup(r.close)
        return r

    def token(self):
        self.assertEqual(self.get("/playground").status_code, 200)
        with self.client.session_transaction() as s:
            return s["csrf"]

    def post(self, url, data, token=True, **kw):
        data = dict(data, csrf=self.token()) if token else data
        r = self.client.post(url, data=data, **kw); self.addCleanup(r.close)
        return r

    def save(self, url="/playground", headers=None, **over):
        form = dict({"benchmark": KEY, "name": "notes", "title": "Read notes", "instruction": "Read the notes.\r\nSay done.",
                     "verifier": "command", "command": "test -f notes/a.txt", "data_name": ["notes"], "data_path": [str(self.notes)],
                     "software": "dockerfile", "dockerfile": "RUN true\r\n"}, **over)
        return self.post(url, form, headers=headers or {})

    def show(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), patch.object(cli.settings, "load"):
            code = cli.main(["task", "show", KEY, *args])
        self.assertEqual(code, 0, err.getvalue())
        return out.getvalue()

    def test_a_task_saved_on_the_page_is_the_one_the_command_shows(self):
        r = self.save()
        self.assertEqual(r.status_code, 302, r.get_data(as_text=True))
        self.assertIn("/playground?benchmark=my-tasks&task=notes#pg-form", r.headers["Location"])
        shown = json.loads(self.show("notes", "--json"))
        self.assertEqual({k: shown[k] for k in ("name", "title", "instruction", "verifier", "data", "workdir", "sizes")},
                         {"name": "notes", "title": "Read notes", "instruction": "Read the notes.\nSay done.",
                          "verifier": {"command": "test -f notes/a.txt"}, "data": ["notes"], "workdir": None,
                          "sizes": {"notes": {"files": 2, "bytes": 8}}})
        self.assertEqual(store.form(KEY, "notes")["environment"], {"dockerfile": "RUN true\n"})
        self.assertIn(shown["id"], self.show())
        page = self.get("/playground?benchmark=my-tasks&task=notes").get_data(as_text=True)
        self.assertIn(shown["id"], page)
        self.assertIn("2 files, 8 bytes", page)
        self.assertIn('action="/playground?benchmark=my-tasks&amp;task=notes#pg-form"', page)
        self.assertIn('aria-current="page">notes</a>', page)                        # the tab of the task in the form
        self.assertIn('action="/playground?new=#pg-form"', self.get("/playground?new=").get_data(as_text=True))
        layer = Path(self.tmp, "layer.Dockerfile"); layer.write_text("RUN true\n")
        out = io.StringIO()
        with redirect_stdout(out), patch.object(cli.settings, "load"):
            code = cli.main(["task", "add", KEY, "twin", "--title", "Read notes", "--instruction", "Read the notes.\nSay done.",
                             "--command", "test -f notes/a.txt", "--data", "notes", "--dockerfile", str(layer)])
        self.assertEqual(code, 0)
        twin = json.loads(self.show("twin", "--json"))["id"]
        self.assertEqual(twin.split("-", 1)[1], shown["id"].split("-", 1)[1])            # the same content, the same digest

    def test_an_edit_saves_through_the_store_and_keeps_the_data_folder_it_names(self):
        self.assertEqual(self.save().status_code, 302)
        first = store.read(KEY)["tasks"][0]["id"]
        r = self.save(was="notes", verifier="answer", answer="done", command="", data_path=[""], software="base", dockerfile="")
        self.assertEqual(r.status_code, 302, r.get_data(as_text=True))
        task = store.form(KEY, "notes")
        self.assertEqual((task["verifier"], task["data"], task["environment"]), ({"answer": "done"}, ["notes"], None))
        self.assertNotEqual(store.read(KEY)["tasks"][0]["id"], first)
        r = self.save(was="notes", name="renamed")                        # the name comes from the task edited
        self.assertEqual(r.status_code, 302)
        self.assertEqual([t["name"] for t in store.read(KEY)["tasks"]], ["notes"])

    def test_a_refused_save_writes_nothing_and_keeps_what_was_typed(self):
        r = self.save(software="image", image="nope", dockerfile="")
        self.assertEqual(r.status_code, 400)
        html = r.get_data(as_text=True)
        self.assertIn("data-pg-unsaved", html)                                    # its form holds what was typed
        self.assertIn("Working directory: with its own image", html)              # in the form's words, a toast each
        self.assertIn("Read the notes.", html)
        self.assertEqual(store.benchmarks(), [])
        # a path not from the host's root is refused, and two rows of one name come back as typed
        r = self.save(data_name=["notes", "notes"], data_path=["relative/notes", str(self.notes)])
        html = r.get_data(as_text=True)
        self.assertEqual(r.status_code, 400)
        self.assertIn("Data folder notes: give the folder&#39;s whole path on the application host", html)
        self.assertIn('value="relative/notes"', html)
        self.assertIn(f'value="{self.notes}"', html)
        # the refused page's own links are the Playground's, not the save's
        self.assertEqual(self.save().status_code, 302)
        r = self.save("/playground?benchmark=my-tasks", name="notes", data_path=[""])        # the form's action
        self.assertIn('href="/playground?benchmark=my-tasks&amp;task=notes#pg-form"', r.get_data(as_text=True))

    def test_a_benchmark_or_a_task_not_there_opens_the_playground_and_says_so(self):
        self.assertEqual(self.save().status_code, 302)
        for url, said in (("/playground?benchmark=nope", "No tasks of yours named nope."),
                          ("/playground?benchmark=my-tasks&task=nope", "My-tasks has no task nope.")):
            r = self.get(url)
            self.assertEqual(r.status_code, 404, url)
            self.assertIn(said, r.get_data(as_text=True))

    def test_a_delete_removes_the_task_and_the_last_the_benchmark(self):
        self.assertEqual(self.save().status_code, 302)
        self.assertEqual(self.save(name="other", data_path=[""]).status_code, 302)
        r = self.post("/playground/delete", {"benchmark": KEY, "was": "notes"})
        self.assertEqual((r.status_code, [t["name"] for t in store.read(KEY)["tasks"]]), (302, ["other"]))
        r = self.post("/playground/delete", {"benchmark": KEY, "was": "other"})
        self.assertEqual((r.status_code, store.benchmarks()), (302, []))
        r = self.post("/playground/delete", {"benchmark": KEY, "was": "other"})
        self.assertEqual(r.status_code, 404)
        self.assertNotIn("data-pg-unsaved", r.get_data(as_text=True))           # an empty form: nothing typed to keep

    def test_a_custom_benchmark_s_page_says_only_what_it_knows(self):
        self.assertEqual(self.save().status_code, 302)
        html = self.get(f"/benchmarks/{KEY}").get_data(as_text=True)
        self.assertEqual(html.count(">Custom</span>"), 1)                      # its origin, not its category again
        for said in ("fetches the repository", "Run control checks", ">Proofs<"):
            self.assertNotIn(said, html)

    def schema(self, url):
        """The page and the run stages' data it carries (None without them)."""
        page = self.get(url).get_data(as_text=True)
        found = re.search(r'<script id="pg-schema" type="application/json">(.*?)</script>', page, re.S)
        return page, json.loads(found.group(1)) if found else None

    def test_the_run_stages_get_the_builders_data_for_the_benchmark_and_its_tasks_by_name(self):
        page, data = self.schema("/playground")
        self.assertIsNone(data)                                        # no benchmark yet: its first save makes it
        self.assertNotIn("data-check", page)
        self.assertEqual(self.save().status_code, 302)
        self.assertEqual(self.save(name="two", instruction="Two.", data_name=[], data_path=[]).status_code, 302)
        page, data = self.schema(f"/playground?benchmark={KEY}")
        tasks = [{"name": t["name"], "id": t["id"]} for t in store.read(KEY)["tasks"]]
        self.assertEqual(data.pop("playground"), {"key": KEY, "tasks": tasks})
        with web.app.test_request_context(environ_base={"REMOTE_ADDR": "127.0.0.1"}):
            builder = web.builder._builder_data(benchmarks={KEY})
        self.assertEqual(sorted(data), sorted(builder))
        self.assertEqual(data["standard"], builder["standard"])
        self.assertIn(KEY, [b["key"] for b in data["standard"]["benchmarks"]])
        for t in tasks:                                                # a tick each, on its tab, by name
            self.assertIn(f'data-check value="{t["name"]}"', page)

    def test_the_ticks_run_by_name_after_ids_change_and_the_draft_keeps_them_with_the_choices(self):
        """playground.js under Node, with the core and the page's own data: ticks to units, the draft packed and read."""
        node = shutil.which("node")
        if not node:
            self.skipTest("Node is required for the page's script")
        self.assertEqual(self.save().status_code, 302)
        self.assertEqual(self.save(name="two", instruction="Two.", data_name=[], data_path=[]).status_code, 302)
        _, data = self.schema(f"/playground?benchmark={KEY}")
        tasks, static = data["playground"]["tasks"], Path(__file__).resolve().parents[1] / "static"
        program = (f"const C=require({json.dumps(str(static / 'builder/command-builder-core.js'))})({json.dumps(data)}),"
                   f"P=require({json.dumps(str(static / 'playground/playground.js'))}),tasks={json.dumps(tasks)},KEY={json.dumps(KEY)};"
                   "const kept=P.ticksOf(tasks,{two:false,gone:true}),before=P.idsOf(tasks,kept);"
                   # the page loaded again after a save that gave notes a new id and two another (a folder they share),
                   # and a new task, which comes ticked
                   "const now=[{name:'notes',id:'notes-new'},{name:'two',id:'two-new'},{name:'three',id:'three-1'}];"
                   "const ticks=P.ticksOf(now,kept),r=Object.assign(C.createStandard(KEY),{model:'echo-1',concurrency:2,units:{[KEY]:P.idsOf(now,ticks)}});"
                   "const back=P.unpack(C,P.pack(C,r,{ticks,form:{was:'notes',fields:[['instruction','typed']]}}));"
                   "const builder=JSON.parse(C.packDraft({recipe:r,step:8,tab:'select',saved:''}));"
                   "process.stdout.write(JSON.stringify({before,now,ticks,page:back.page,back:[back.recipe.units,back.recipe.model,back.recipe.concurrency,back.recipe.others],"
                   "others:r.others,bare:P.unpack(C,P.pack(C,null,{form:{was:'',fields:[]}})),none:P.unpack(C,null),builder:'page' in builder,"
                   # a draft of another shape under the same key: no page of its own, a form that is not one
                   "other:P.unpack(C,JSON.stringify({version:1,recipe:{version:1,harness:'other'}})),"
                   "forms:[{was:'',fields:'x'},{fields:[]},{was:'a',fields:[['n',1]]},{was:'a',fields:[['n','v']]}].map(P.formOf)}));")
        out = json.loads(subprocess.run([node, "-"], input=program, capture_output=True, text=True, check=True).stdout)
        self.assertEqual(out["before"], [tasks[0]["id"]])                               # two unticked, a name gone dropped
        self.assertEqual(out["now"], [{"name": "notes", "id": "notes-new"}, {"name": "two", "id": "two-new"}, {"name": "three", "id": "three-1"}])
        self.assertEqual(out["ticks"], {"notes": True, "two": False, "three": True})
        self.assertEqual(out["back"], [{KEY: ["notes-new", "three-1"]}, "echo-1", 2, out["others"]])
        self.assertEqual(out["page"], {"ticks": out["ticks"], "form": {"was": "notes", "fields": [["instruction", "typed"]]}})
        self.assertEqual(out["bare"], {"recipe": None, "page": {"form": {"was": "", "fields": []}}})   # no stages yet: the form alone
        self.assertEqual(out["none"], {"recipe": None, "page": {}})
        self.assertFalse(out["builder"])                                                  # the builder's draft is as it was
        self.assertEqual(out["other"], {"recipe": None, "page": {}})
        self.assertEqual(out["forms"], [None, None, None, {"was": "a", "fields": [["n", "v"]]}])
        self.assertEqual(out["others"], [])                       # one's own tasks: nobody runs them until chosen

    def test_the_agent_and_where_selects_change_the_recipe_as_the_cards_do(self):
        """recipe/stages.js under Node, with the page's data: an agent picked leaves it alone chosen; a place sets the
        machine and how it runs there, a network tier a container's alone; Local processes asks its yes beside it."""
        node = shutil.which("node")
        if not node:
            self.skipTest("Node is required for the page's script")
        self.assertEqual(self.save().status_code, 302)
        _, data = self.schema(f"/playground?benchmark={KEY}")
        static = Path(__file__).resolve().parents[1] / "static"
        program = (f"const schema={json.dumps(data)},C=require({json.dumps(str(static / 'builder/command-builder-core.js'))})(schema),"
                   f"r=C.createStandard({json.dumps(KEY)}),stages=require({json.dumps(str(static / 'recipe/stages.js'))})({{schema,C,r:()=>r,changed:()=>{{}}}});"
                   "const pick=(attr,value)=>stages.on({type:'change',target:{dataset:{[attr]:''},value}}),out={};"
                   "const agents=[...stages.agentPick(r).matchAll(/<option value=\"([^\"]+)\">/g)].map(m=>m[1]).slice(0,2);"
                   "pick('stdAgent',agents[0]);pick('stdAgent',agents[1]);out.chosen=[agents[1],C.chosenOf(r)];"
                   "pick('stdPlace','container:local');r.network='offline';out.container=[r.backend,r.where,r.network,stages.wherePick(r).includes('data-std-unsandboxed')];"
                   "pick('stdPlace','local:local');out.local=[r.backend,r.where,'network' in r,stages.wherePick(r).includes('data-std-unsandboxed')];"
                   "pick('stdPlace','boat:local');out.boat=[r.backend,r.where];"
                   "process.stdout.write(JSON.stringify(out));")
        out = json.loads(subprocess.run([node, "-"], input=program, capture_output=True, text=True, check=True).stdout)
        self.assertEqual(out["chosen"][1], [out["chosen"][0]])
        self.assertEqual(out["container"], ["container", "local", "offline", False])
        self.assertEqual(out["local"], ["local", "local", False, True])
        self.assertEqual(out["boat"], ["boat", "local"])

    def test_run_saves_by_the_same_address_and_reads_its_json_answer(self):
        r = self.save(headers={"Accept": "application/json"})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        notes = store.read(KEY)["tasks"][0]["id"]
        self.assertEqual(r.get_json(), {"ok": True, "task": {"name": "notes", "id": notes}, "changed": {}})
        self.assertEqual(self.save(name="other", data_path=[""], headers={"Accept": "application/json"}).status_code, 200)
        (self.notes / "a.txt").write_text("changed\n")                  # the folder the two share, taken in again
        r = self.save(was="notes", headers={"Accept": "application/json"})
        ids = {t["name"]: t["id"] for t in store.read(KEY)["tasks"]}
        self.assertEqual(r.get_json(), {"ok": True, "task": {"name": "notes", "id": ids["notes"]}, "changed": {"other": ids["other"]}})
        # the tasks now, as Run asks them before it lists their ids
        r = self.get(f"/playground?benchmark={KEY}", headers={"Accept": "application/json"})
        self.assertEqual(r.get_json(), {"tasks": [{"name": "notes", "id": ids["notes"]}, {"name": "other", "id": ids["other"]}]})
        self.assertEqual(self.get("/playground?benchmark=nope", headers={"Accept": "application/json"}).get_json(), {"tasks": []})
        r = self.save(was="notes", data_path=["relative/notes"], headers={"Accept": "application/json"})
        self.assertEqual((r.status_code, r.get_json()), (200, {"ok": False, "lines": [
            "Data folder notes: give the folder's whole path on the application host, from / or ~"]}))
        self.assertEqual({t["name"]: t["id"] for t in store.read(KEY)["tasks"]}, ids)
        self.assertNotIn("Saved the task", self.get(f"/playground?benchmark={KEY}").get_data(as_text=True))   # nothing flashed for later

    def test_a_job_and_the_page_of_ones_own_benchmark_link_back_to_the_playground(self):
        from nullius.runs import parse
        from tests.test_parse import BENCH, standard_job
        self.assertEqual(self.save().status_code, 302)
        jobs = [parse.parse_job(standard_job(self.tmp, "mine", [1.0], bench=dict(BENCH, key=KEY, _ref=KEY, _version=""))),
                parse.parse_job(standard_job(self.tmp, "theirs", [1.0]))]
        link = f'href="/playground?benchmark={KEY}">Playground</a>'
        with patch.object(web.shared, "_jobs_for_request", return_value=jobs):
            self.assertIn(link, self.get("/job/mine").get_data(as_text=True))
            self.assertNotIn(">Playground</a>", self.get("/job/theirs").get_data(as_text=True))
        self.assertIn(link, self.get(f"/benchmarks/{KEY}").get_data(as_text=True))
        self.assertNotIn(">Playground</a>", self.get("/benchmarks/gaia").get_data(as_text=True))

    def test_a_write_from_another_host_or_without_the_token_is_refused(self):
        token = self.token()
        form = {"benchmark": KEY, "name": "hello", "instruction": "Say hello", "verifier": "none", "software": "base", "csrf": token}
        for url in ("/playground", "/playground/delete"):
            r = self.client.post(url, data=form, environ_base={"REMOTE_ADDR": "10.0.0.2"}); self.addCleanup(r.close)
            self.assertEqual(r.status_code, 403, url)
            r = self.client.post(url, data={k: v for k, v in form.items() if k != "csrf"}); self.addCleanup(r.close)
            self.assertEqual(r.status_code, 403, url)
        self.assertEqual(store.benchmarks(), [])
        self.assertEqual(self.save().status_code, 302)
        html = self.get("/playground?benchmark=my-tasks&task=notes", environ_base={"REMOTE_ADDR": "10.0.0.2"}).get_data(as_text=True)
        self.assertIn("Open this page on the application host to save tasks.", html)
        for writes in ("New benchmark", "New task", "Add a data folder", ">Save<", "Yes, delete"):     # to read, nothing that writes
            self.assertNotIn(writes, html)
        self.assertIn('name="instruction" aria-label="Task instruction" placeholder="Task instruction" spellcheck="false" required disabled', html)


if __name__ == "__main__":
    unittest.main()
