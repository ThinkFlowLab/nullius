"""The Playground's writes and reads (``web/playground.py``): the tasks the tree holds saved whole through the tasks store,
as ``nullius standard task`` saves a folder, refused from another host or without the form's token; a saved file read
only inside its task's folder; the example opened on an empty page. A user catalogue of its own; no network."""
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
from nullius.standard.contract import definitions
from nullius.standard.tasks import store
from .test_routes import Elements, web

KEY = "my-tasks"
NOTES = {"instruction.md": "Read the notes.\nSay done.\n", "task.json": '{"title": "Read notes"}\n',
         "verify.sh": "test -f notes.txt\n", "Dockerfile": "RUN true\n", "data/notes.txt": "hello\n"}


def tree(files: dict, new: bool = True) -> dict:
    """A task as the page sends it: each file its text, or kept (None)."""
    return {"new": new, "files": {p: {"keep": True} if t is None else {"text": t} for p, t in files.items()}}


class Playground(unittest.TestCase):
    def setUp(self):
        stack = ExitStack(); self.addCleanup(stack.close)
        self.tmp = tempfile.mkdtemp(prefix="nullius-playground-"); self.addCleanup(shutil.rmtree, self.tmp, True)
        stack.enter_context(patch.dict(os.environ, NULLIUS_HOME=os.path.join(self.tmp, "home"),
                                       NULLIUS_CATALOGUE=os.path.join(self.tmp, "catalogue")))
        stack.enter_context(patch.dict(web.app.config, TESTING=True))
        self.client = web.app.test_client()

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

    def save(self, tasks: dict, key=KEY, **uploads):
        """The page's Save: the tasks it changed, whole, and the parts uploaded."""
        r = self.post("/playground", {"benchmark": key, "tree": json.dumps(tasks), **{k: (io.BytesIO(v), k) for k, v in uploads.items()}},
                      content_type="multipart/form-data", headers={"Accept": "application/json"})
        return r.status_code, r.get_json()

    def show(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), patch.object(cli.settings, "load"):
            code = cli.main(["task", *args])
        self.assertEqual(code, 0, err.getvalue())
        return out.getvalue()

    def page(self, url):
        """The page's own data, and the run stages' (None without them)."""
        html = self.get(url).get_data(as_text=True)
        data = {k: json.loads(m.group(1)) if (m := re.search(rf'<script id="{k}" type="application/json">(.*?)</script>', html, re.S)) else None
                for k in ("pg-page", "pg-schema")}
        return html, data["pg-page"], data["pg-schema"]

    def test_the_tree_saved_on_the_page_is_the_folder_the_command_adds(self):
        code, j = self.save({"notes": tree(NOTES)}, u0=b"\x00\xff")
        self.assertEqual((code, j["ok"]), (200, True), j)
        saved = json.loads(self.show("show", KEY, "notes", "--json"))
        self.assertEqual(j["tasks"], {"notes": saved["id"]})
        self.assertEqual(j["title"], store.title(KEY))
        self.assertEqual((saved["title"], saved["verifier"], saved["environment"]), ("Read notes", "command", "dockerfile"))
        # the same folder through the command: the same digest
        folder = Path(self.tmp, "given", "twin")
        for p, t in NOTES.items():
            (folder / p).parent.mkdir(parents=True, exist_ok=True); (folder / p).write_text(t)
        self.show("add", KEY, str(folder))
        twin = json.loads(self.show("show", KEY, "twin", "--json"))["id"]
        self.assertEqual(twin.split("-", 1)[1], saved["id"].split("-", 1)[1])
        # an upload, a file kept, a file removed: the task replaced whole
        code, j = self.save({"notes": {"new": False, "files": {"instruction.md": {"keep": True}, "verify.sh": {"keep": True},
                                                                 "data/notes.txt": {"keep": True}, "data/blob.bin": {"upload": "u0"}}}}, u0=b"\x00\xff")
        self.assertTrue(j["ok"], j)
        _, page, data = self.page(f"/playground?benchmark={KEY}")
        notes = next(t for t in page["tasks"] if t["name"] == "notes")
        self.assertEqual(sorted((f["path"], f["bytes"]) for f in notes["files"]),
                         [("data/blob.bin", 2), ("data/notes.txt", 6), ("instruction.md", 26), ("verify.sh", 18)])
        self.assertEqual(data["playground"], {"key": KEY, "tasks": [{"name": t["name"], "id": t["id"]} for t in store.read(KEY)["tasks"]]})
        self.assertEqual(page["example"], {})                                   # tasks of one's own: no example

    def test_a_saved_file_is_read_inside_its_task_and_nowhere_else(self):
        self.assertTrue(self.save({"notes": tree(NOTES)}, u0=b"")[1]["ok"])
        read = lambda task, path: self.get("/playground/file?" + "&".join(f"{k}={v}" for k, v in (("benchmark", KEY), ("task", task), ("path", path))))
        self.assertEqual(read("notes", "data/notes.txt").get_json(), {"ok": True, "text": "hello\n"})
        entry = Path(definitions.entry_dir("benchmark", KEY))
        (entry / "tasks" / "notes" / "data" / "blob.bin").write_bytes(b"\xff\xfe")
        self.assertEqual(read("notes", "data/blob.bin").get_json(), {"ok": True, "bytes": 2})
        os.symlink(entry / "standard.json", entry / "tasks" / "notes" / "data" / "link")
        for task, path in (("notes", "../../standard.json"), ("notes", "/etc/passwd"), ("notes", "data/link"), ("other", "instruction.md"), ("notes", "data")):
            r = read(task, path)
            self.assertEqual((r.status_code, r.get_json()["ok"]), (404, False), (task, path))

    def test_a_refused_save_writes_nothing_and_says_each_line_by_what_it_is_about(self):
        code, j = self.save({"notes": tree(dict(NOTES, **{"answer.txt": "done", "x.txt": ""}))})
        self.assertEqual((code, j["ok"]), (200, False))
        self.assertIn("notes: answer.txt and verify.sh: one verifier at most; keep one", j["lines"])
        self.assertIn("notes/x.txt: not a file of a task; move it into data/, or remove it", j["lines"])
        self.assertEqual(store.benchmarks(), [])
        self.assertEqual(self.save({"notes": tree({"../x": "a"})})[1]["lines"], ["notes/../x: not a path in a task's folder"])
        self.assertEqual(self.save({"notes": tree({"instruction.md": None})})[1]["lines"], ["notes/instruction.md: not saved yet; give its content"])
        self.assertEqual(self.save({"notes": tree({"instruction.md": "x"})}, key="Bad")[1]["lines"],
                         ["key: lower case letters, digits and dashes, starting with a letter, at most 40"])
        with patch.object(store, "SAVE_BYTES", 2 ** 20):
            code, j = self.save({"notes": tree({"instruction.md": "x" * 2 ** 20})})
        self.assertEqual(j, {"ok": False, "lines": ["Save: at most 1 MB at once; add a larger task with nullius standard task add."]})
        self.assertEqual(self.save({"notes": "x"}), (400, {"ok": False, "lines": ["Save: the page sent what it could not read; reload it and try again."]}))
        self.assertEqual(store.benchmarks(), [])
        self.assertTrue(self.save({"notes": tree(NOTES)})[1]["ok"])
        self.assertEqual(self.save({"notes": tree(NOTES)})[1]["lines"], ["notes: my-tasks has a task notes already; edit it"])

    def test_an_empty_playground_opens_on_the_example_unsaved(self):
        html, page, data = self.page("/playground")
        self.assertIsNone(data)                                           # no benchmark yet: its first save makes it
        example = {name: {str(p.relative_to(Path(store.EXAMPLE, name))): p.read_text() for p in Path(store.EXAMPLE, name).rglob("*") if p.is_file()}
                   for name in os.listdir(store.EXAMPLE)}
        self.assertEqual(page["example"], example)
        self.assertEqual(sorted(example), ["boxed", "hello", "notes"])
        self.assertEqual(self.page("/playground?new=")[1]["example"], example)          # New benchmark: the same start
        self.assertTrue(self.save({n: tree(f) for n, f in example.items()})[1]["ok"])
        self.assertEqual({t["name"]: t["verifier"] for t in store.read(KEY)["tasks"]}, {"boxed": "command", "hello": "answer", "notes": "rubric"})

    def test_a_benchmark_not_there_opens_the_playground_and_says_so(self):
        self.assertTrue(self.save({"notes": tree(NOTES)})[1]["ok"])
        r = self.get("/playground?benchmark=nope")
        self.assertEqual(r.status_code, 404)
        self.assertIn("No tasks of yours named nope.", r.get_data(as_text=True))
        self.assertEqual(self.get(f"/playground?benchmark={KEY}", headers={"Accept": "application/json"}).get_json(),
                         {"tasks": [{"name": "notes", "id": store.read(KEY)["tasks"][0]["id"]}]})
        self.assertEqual(self.get("/playground?benchmark=nope", headers={"Accept": "application/json"}).get_json(), {"tasks": []})

    def test_a_delete_removes_the_task_and_the_last_the_benchmark(self):
        self.assertTrue(self.save({"notes": tree(NOTES), "other": tree({"instruction.md": "Other."})})[1]["ok"])
        r = self.post("/playground/delete", {"benchmark": KEY, "was": "notes"})
        self.assertEqual((r.status_code, [t["name"] for t in store.read(KEY)["tasks"]]), (302, ["other"]))
        r = self.post("/playground/delete", {"benchmark": KEY, "was": "other"})
        self.assertEqual((r.status_code, store.benchmarks()), (302, []))
        self.assertEqual(self.post("/playground/delete", {"benchmark": KEY, "was": "other"}).status_code, 302)

    def test_a_custom_benchmark_s_page_says_only_what_it_knows(self):
        self.assertTrue(self.save({"notes": tree(NOTES)})[1]["ok"])
        html = self.get(f"/benchmarks/{KEY}").get_data(as_text=True)
        self.assertEqual(html.count(">Custom</span>"), 1)                      # its origin, not its category again
        for said in ("fetches the repository", "Run control checks", ">Proofs<"):
            self.assertNotIn(said, html)

    def test_the_run_stages_get_the_builders_data_and_the_ticks_run_by_name(self):
        """playground.js under Node, with the core and the page's own data: ticks to units, the draft packed and read."""
        self.assertTrue(self.save({"notes": tree(NOTES), "two": tree({"instruction.md": "Two."})})[1]["ok"])
        _, _, data = self.page(f"/playground?benchmark={KEY}")
        with web.app.test_request_context(environ_base={"REMOTE_ADDR": "127.0.0.1"}):
            builder = web.builder._builder_data(benchmarks={KEY})
        self.assertEqual(sorted(k for k in data if k != "playground"), sorted(builder))
        self.assertEqual(data["standard"], builder["standard"])
        setup = self.get(f"/playground?benchmark={KEY}&setup", headers={"Accept": "application/json"}).get_json()
        self.assertEqual(setup["playground"], data["playground"])
        self.assertEqual(setup["standard"], data["standard"])
        node = shutil.which("node")
        if not node:
            self.skipTest("Node is required for the page's script")
        tasks, static = data["playground"]["tasks"], Path(__file__).resolve().parents[1] / "static"
        program = (f"const C=require({json.dumps(str(static / 'builder/command-builder-core.js'))})({json.dumps(data)}),"
                   f"P=require({json.dumps(str(static / 'playground/playground.js'))}),tasks={json.dumps(tasks)},KEY={json.dumps(KEY)};"
                   "const kept=P.ticksOf(tasks,{two:false,gone:true}),before=P.idsOf(tasks,kept);"
                   # the page loaded again after a save that gave notes a new id, and a new task, which comes ticked
                   "const now=[{name:'notes',id:'notes-new'},{name:'two',id:'two-1'},{name:'three',id:'three-1'}];"
                   "const ticks=P.ticksOf(now,kept),r=Object.assign(C.createStandard(KEY),{model:'echo-1',concurrency:2,units:{[KEY]:P.idsOf(now,ticks)}});"
                   "const tree={three:{saved:false,files:{'instruction.md':{text:'x'}}}};"
                   "const back=P.unpack(C,P.pack(C,r,{ticks,tree}));"
                   "const builder=JSON.parse(C.packDraft({recipe:r,step:8,tab:'select',saved:''}));"
                   "const example={hello:{'instruction.md':'Say hello'}},sample={name:'hello',example:true,saved:false,"
                   "files:{'instruction.md':{text:'Say hello',edited:true}}},mine={name:'mine'};"
                   "const save=list=>P.toSave(list,example).map(t=>t.name);"
                   "const samples=[save([sample]),save([sample,mine]),save([{...sample,files:{}},mine]),"
                   "P.draftOf([sample],()=>true).tree.hello.example];"
                   "process.stdout.write(JSON.stringify({before,ticks,samples,page:back.page,back:[back.recipe.units,back.recipe.model,back.recipe.concurrency],"
                   "none:P.unpack(C,null),builder:'page' in builder,other:P.unpack(C,JSON.stringify({version:1,recipe:{version:1,harness:'other'}})),"
                   "json:[P.taskJson({workdir:'/w',title:'T',x:1}),P.taskJson({})],"
                   "about:['notes/data/a.txt: no','notes: no','key: no','gone/x: no'].map(l=>P.about(l,['notes'])),"
                   "order:P.ordered(['z.txt','Dockerfile','instruction.md','rubric.md','a.txt'],['instruction.md','task.json','answer.txt','verify.sh','rubric.md','Dockerfile']),"
                   # a saved file replaced by an upload, a new upload, an edit: the saved one kept by its path, the new one lost
                   "draft:P.draftOf([{name:'notes',saved:true,files:{'data/a.bin':{saved:true,upload:{},edited:true},'data/b.bin':{upload:{},edited:true},"
                   "'instruction.md':{saved:true,text:'y',edited:true},'rubric.md':{saved:true}}},{name:'same',saved:true,files:{'instruction.md':{saved:true}}}],t=>t.name!=='same')}));")
        out = json.loads(subprocess.run([node, "-"], input=program, capture_output=True, text=True, check=True).stdout)
        self.assertEqual(out["before"], [tasks[0]["id"]])                               # two unticked, a name gone dropped
        self.assertEqual(out["ticks"], {"notes": True, "two": False, "three": True})
        self.assertEqual(out["samples"], [["hello"], ["mine"], ["hello", "mine"], True])
        self.assertEqual(out["back"], [{KEY: ["notes-new", "three-1"]}, "echo-1", 2])
        self.assertEqual(out["page"]["tree"], {"three": {"saved": False, "files": {"instruction.md": {"text": "x"}}}})
        self.assertEqual(out["none"], {"recipe": None, "page": {}})
        self.assertFalse(out["builder"])                                                  # the builder's draft is as it was
        self.assertEqual(out["other"], {"recipe": None, "page": {}})
        self.assertEqual(out["json"], ['{"title": "T", "workdir": "/w", "x": 1}\n', None])
        self.assertEqual(out["about"], [["notes", "data/a.txt"], ["notes", ""], None, None])
        self.assertEqual(out["order"], ["instruction.md", "rubric.md", "Dockerfile", "a.txt", "z.txt"])
        self.assertEqual(out["draft"], {"tree": {"notes": {"saved": True, "files": {"data/a.bin": {"keep": 1}, "instruction.md": {"text": "y"},
                                                                                   "rubric.md": {"keep": 1}}}}, "unkept": True})

    def test_the_selects_change_the_recipe_and_a_judged_task_asks_its_judge(self):
        """recipe/stages.js under Node, with the page's data: an agent picked leaves it alone chosen; a place sets the
        machine and how it runs there; Local processes asks its yes beside it. A benchmark judged by a model with no
        judge of its own shows the Judge's cells, a model to name, on the page and in the builder."""
        node = shutil.which("node")
        if not node:
            self.skipTest("Node is required for the page's script")
        self.assertTrue(self.save({"notes": tree({"instruction.md": "List them.", "rubric.md": "All three."})})[1]["ok"])
        _, _, data = self.page(f"/playground?benchmark={KEY}")
        static = Path(__file__).resolve().parents[1] / "static"
        program = (f"global.window={{NulliusServingProviders:{{subscribe(){{}}}}}};const schema={json.dumps(data)},C=require({json.dumps(str(static / 'builder/command-builder-core.js'))})(schema),"
                   f"r=C.createStandard({json.dumps(KEY)}),stages=require({json.dumps(str(static / 'recipe/stages.js'))})({{schema,C,r:()=>r,changed:()=>{{}}}});"
                   "const pick=(attr,value)=>stages.on({type:'change',target:{dataset:{[attr]:''},value}}),out={};"
                   "const agents=[...stages.agentPick(r).matchAll(/<option value=\"([^\"]+)\">/g)].map(m=>m[1]).slice(0,2);"
                   "pick('stdAgent',agents[0]);pick('stdAgent',agents[1]);out.chosen=[agents[1],C.chosenOf(r)];"
                   "pick('stdPlace','container:local');r.network='offline';out.container=[r.backend,r.where,r.network,stages.wherePick(r).includes('data-std-unsandboxed')];"
                   "pick('stdPlace','local:local');out.local=[r.backend,r.where,'network' in r,stages.wherePick(r).includes('data-std-unsandboxed')];"
                   "pick('stdPlace','boat:local');out.boat=[r.backend,r.where];"
                   "r.provider='openai';out.judge=[stages.model(r,'judge'),stages.model(r,'')];"
                   "process.stdout.write(JSON.stringify(out));")
        got = subprocess.run([node, "-"], input=program, capture_output=True, text=True)
        self.assertEqual(got.returncode, 0, got.stderr)
        out = json.loads(got.stdout)
        self.assertEqual(out["chosen"][1], [out["chosen"][0]])
        self.assertEqual(out["container"], ["container", "local", "offline", False])
        self.assertEqual(out["local"], ["local", "local", False, True])
        self.assertEqual(out["boat"], ["boat", "local"])
        cells, step = out["judge"]
        self.assertIn('aria-label="Provider, judge"', cells)
        self.assertIn('data-role-line="judge"', step)

    def test_a_job_and_the_page_of_ones_own_benchmark_link_back_to_the_playground(self):
        from nullius.runs import parse
        from tests.test_parse import BENCH, standard_job
        self.assertTrue(self.save({"notes": tree(NOTES)})[1]["ok"])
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
        form = {"benchmark": KEY, "tree": json.dumps({"hello": tree({"instruction.md": "Say hello"})}), "was": "hello", "csrf": token}
        for url in ("/playground", "/playground/delete"):
            r = self.client.post(url, data=form, environ_base={"REMOTE_ADDR": "10.0.0.2"}); self.addCleanup(r.close)
            self.assertEqual(r.status_code, 403, url)
            r = self.client.post(url, data={k: v for k, v in form.items() if k != "csrf"}); self.addCleanup(r.close)
            self.assertEqual(r.status_code, 403, url)
        self.assertEqual(store.benchmarks(), [])
        self.assertTrue(self.save({"notes": tree(NOTES)})[1]["ok"])
        r = self.get(f"/playground?benchmark={KEY}", environ_base={"REMOTE_ADDR": "10.0.0.2"})
        html = r.get_data(as_text=True)
        self.assertIn("Open this page on the application host to save tasks.", html)
        for writes in ("New benchmark", "New task", "Upload files", ">Save<", "Yes, delete"):     # to read, nothing that writes
            self.assertNotIn(writes, html)
        editor = next(attrs for tag, attrs in Elements(html).elements if tag == "textarea" and attrs.get("id") == "pg-editor")
        self.assertIn("readonly", editor)
        html = self.get("/playground?new=", environ_base={"REMOTE_ADDR": "10.0.0.2"}).get_data(as_text=True)
        self.assertNotIn('id="pg-key"', html)                                 # no new benchmark away from the host
        self.assertIn(f'<span class="muted mono pg-grow">{KEY}</span>', html)
        self.assertEqual(self.page("/playground")[1]["example"], {})          # nothing to save it with


if __name__ == "__main__":
    unittest.main()
