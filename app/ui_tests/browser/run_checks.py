"""Run control checks on a benchmark's page, through Chromium and the Flask routes: the judge's provider the form
sends as the dataset chosen changes.

Run with app/ui_tests/browser/requirements.txt and app/requirements.txt.
"""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from playwright.sync_api import sync_playwright
from ui_tests.test_routes import web
from nullius.standard.pages import recipe

KEYS = {"OPENAI_API_KEY": "sk-test-0123456789", "OPENROUTER_API_KEY": "sk-or-test-0123456789", "ANTHROPIC_API_KEY": "sk-ant-test-0123456789"}


class RunChecksBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        options = {"executable_path": os.environ["NULLIUS_TEST_CHROMIUM"]} if os.environ.get("NULLIUS_TEST_CHROMIUM") else {}
        cls.browser = cls.playwright.chromium.launch(**options)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        env = patch.dict(os.environ, dict(KEYS, NULLIUS_HOME=home.name))
        env.start()
        self.addCleanup(env.stop)
        self.client = web.app.test_client()
        self.sent = []

    def page(self, messages=(), retired=()):
        """Claw-Eval's page, Run control checks open; ``messages``: the datasets whose judge speaks messages;
        ``retired``: those whose judge no control calls."""
        real = recipe.page_of
        def page_of(key):
            data = real(key)
            for d in data["datasets"]:
                d["judge_apis"] = ["messages"] if d["id"] in messages else ["chat"]
                d["control_judged"] = d["id"] not in retired
            return data
        p = patch.object(recipe, "page_of", page_of)
        p.start()
        self.addCleanup(p.stop)
        context = self.browser.new_context(reduced_motion="reduce")
        self.addCleanup(context.close)
        page = context.new_page()
        def route(r):
            u = urlsplit(r.request.url)
            if u.hostname != "localhost":
                return r.abort()
            if r.request.method == "POST" and u.path.endswith("/prove"):
                self.sent.append({k: v[0] for k, v in parse_qs(r.request.post_data or "").items()})
                return r.fulfill(status=200, body="")
            response = self.client.open(u.path + ("?" + u.query if u.query else ""), method=r.request.method)
            try:
                headers = dict(response.headers)
                headers.pop("Content-Length", None)
                r.fulfill(status=response.status_code, headers=headers, body=response.get_data())
            finally:
                response.close()
        page.route("**/*", route)
        page.add_init_script("localStorage.setItem('nullius-onboarding', JSON.stringify({asked:true,dismissed:true}))")
        page.set_default_timeout(5000)
        page.goto("http://localhost/benchmarks/claw-eval")
        page.locator("details.std-check summary").first.click()
        return page

    @staticmethod
    def choose(page, name, value):
        page.evaluate("([n, v]) => { const s = document.querySelector(`.std-check select[name=${n}]:enabled`); s.value = v;"
                      " s.dispatchEvent(new Event('change', {bubbles: true})); }", [name, value])

    def submit(self, page):
        page.locator(".std-check button[type=submit]:enabled").first.click()
        page.wait_for_timeout(200)

    def test_the_provider_chosen_goes_on_with_the_dataset_its_judge_can_use(self):
        page = self.page()
        self.choose(page, "provider", "openai")
        page.locator(".std-check input[name=judge_model]").fill("gpt-x")
        self.choose(page, "dataset", "general")
        self.submit(page)
        self.assertEqual([(s.get("dataset"), s.get("provider"), s.get("judge_model")) for s in self.sent], [("general", "openai", "gpt-x")])

    def test_a_provider_the_new_datasets_judge_cannot_use_is_never_sent(self):
        page = self.page(messages=("multi_turn",))
        self.choose(page, "dataset", "general")
        self.choose(page, "provider", "openai")
        self.choose(page, "dataset", "multi_turn")
        self.submit(page)
        self.assertEqual(self.sent, [])                    # no provider chosen for it: the form waits
        self.choose(page, "provider", "anthropic")
        self.submit(page)
        self.assertEqual([(s.get("dataset"), s.get("provider")) for s in self.sent], [("multi_turn", "anthropic")])

    def test_the_provider_chosen_is_kept_through_a_dataset_that_offers_none(self):
        """OpenAI chosen on General: through All (none fits both judges) to Multi-turn, nothing is sent until a provider
        is chosen there; through Multi-turn (blank) to Multimodal, OpenAI again."""
        for path, want in ((("", "multi_turn"), []), (("multi_turn", "multimodal"), [("multimodal", "openai", "gpt-x")])):
            with self.subTest(path=path):
                self.sent = []
                page = self.page(messages=("multi_turn",))
                self.choose(page, "dataset", "general")
                self.choose(page, "provider", "openai")
                page.locator(".std-check input[name=judge_model]").fill("gpt-x")
                for dataset in path:
                    self.choose(page, "dataset", dataset)
                if page.locator(".std-check button[type=submit]:enabled").count():
                    self.submit(page)
                self.assertEqual([(s.get("dataset"), s.get("provider"), s.get("judge_model")) for s in self.sent], want)

    def test_a_dataset_whose_judge_is_retired_is_sent_without_a_provider(self):
        """Anthropic chosen on Multi-turn serves no judge of General: General, retired, is sent without one."""
        page = self.page(messages=("multi_turn",), retired=("general",))
        self.choose(page, "dataset", "multi_turn")
        self.choose(page, "provider", "anthropic")
        self.choose(page, "dataset", "general")
        self.submit(page)
        self.assertEqual([(s.get("dataset"), s.get("provider")) for s in self.sent], [("general", None)])


if __name__ == "__main__":
    unittest.main()
