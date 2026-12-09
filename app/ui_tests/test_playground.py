"""The Playground's writes (``web/playground.py``): a task added, edited and deleted through the tasks store, refused
from another host or without the form's token, and what the page saves is what ``nullius standard task show``
prints, a task the command adds with the same fields getting the same id. A user catalogue of its own; no network."""
from __future__ import annotations

import io
import json
import os
import shutil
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

    def save(self, **over):
        form = dict({"benchmark": KEY, "name": "notes", "title": "Read notes", "instruction": "Read the notes.\r\nSay done.",
                     "verifier": "command", "command": "test -f notes/a.txt", "data_name": ["notes"], "data_path": [str(self.notes)],
                     "software": "dockerfile", "dockerfile": "RUN true\r\n"}, **over)
        return self.post("/playground/save", form)

    def show(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), patch.object(cli.settings, "load"):
            code = cli.main(["task", "show", KEY, *args])
        self.assertEqual(code, 0, err.getvalue())
        return out.getvalue()

    def test_a_task_saved_on_the_page_is_the_one_the_command_shows(self):
        r = self.save()
        self.assertEqual(r.status_code, 302, r.get_data(as_text=True))
        self.assertIn("/playground?benchmark=my-tasks&task=notes", r.headers["Location"])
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
        self.assertIn("workdir: with its own image", html)
        self.assertIn("Read the notes.", html)
        self.assertEqual(store.benchmarks(), [])

    def test_a_delete_removes_the_task_and_the_last_the_benchmark(self):
        self.assertEqual(self.save().status_code, 302)
        self.assertEqual(self.save(name="other", data_path=[""]).status_code, 302)
        r = self.post("/playground/delete", {"benchmark": KEY, "was": "notes"})
        self.assertEqual((r.status_code, [t["name"] for t in store.read(KEY)["tasks"]]), (302, ["other"]))
        r = self.post("/playground/delete", {"benchmark": KEY, "was": "other"})
        self.assertEqual((r.status_code, store.benchmarks()), (302, []))
        self.assertEqual(self.post("/playground/delete", {"benchmark": KEY, "was": "other"}).status_code, 404)

    def test_a_custom_benchmark_s_page_says_only_what_it_knows(self):
        self.assertEqual(self.save().status_code, 302)
        html = self.get(f"/benchmarks/{KEY}").get_data(as_text=True)
        self.assertEqual(html.count(">Custom</span>"), 1)                      # its origin, not its category again
        for said in ("fetches the repository", "Run control checks", ">Proofs<"):
            self.assertNotIn(said, html)

    def test_a_write_from_another_host_or_without_the_token_is_refused(self):
        token = self.token()
        form = {"benchmark": KEY, "name": "hello", "instruction": "Say hello", "verifier": "none", "software": "base", "csrf": token}
        for url in ("/playground/save", "/playground/delete"):
            r = self.client.post(url, data=form, environ_base={"REMOTE_ADDR": "10.0.0.2"}); self.addCleanup(r.close)
            self.assertEqual(r.status_code, 403, url)
            r = self.client.post(url, data={k: v for k, v in form.items() if k != "csrf"}); self.addCleanup(r.close)
            self.assertEqual(r.status_code, 403, url)
        self.assertEqual(store.benchmarks(), [])
        html = self.get("/playground", environ_base={"REMOTE_ADDR": "10.0.0.2"}).get_data(as_text=True)
        self.assertIn('aria-disabled="true" title="Tasks are saved from a browser on the application host only."', html)


if __name__ == "__main__":
    unittest.main()
