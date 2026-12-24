import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from playwright.sync_api import sync_playwright
from ui_tests.test_routes import web
from nullius import prices

LIVE = "openskydive@16a17a4"
SHORT = {"input": 0.75, "output": 4.5}


class AgentModesBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        options = {"executable_path": os.environ["NULLIUS_TEST_CHROMIUM"]} if os.environ.get("NULLIUS_TEST_CHROMIUM") else {}
        cls.browser = cls.playwright.chromium.launch(**options)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def page(self, row=None, **keys):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        env = patch.dict(os.environ, {"OPENROUTER_API_KEY": "sk-or-test-0123456789", "NULLIUS_HOME": home.name, **keys})
        env.start()
        self.addCleanup(env.stop)
        if row:
            prices.set_own("gemini-4-live", row)
        web.execute._PRICED.update(at=float("-inf"))
        client = web.app.test_client()
        context = self.browser.new_context(reduced_motion="reduce", viewport={"width": 1400, "height": 1000})
        self.addCleanup(context.close)
        page = context.new_page()

        def route(r):
            u = urlsplit(r.request.url)
            if u.hostname != "localhost":
                return r.abort()
            headers = {k: v for k, v in r.request.headers.items() if k != "content-length"}
            response = client.open(u.path + ("?" + u.query if u.query else ""), method=r.request.method, headers=headers,
                                   data=r.request.post_data_buffer)
            try:
                given = dict(response.headers)
                given.pop("Content-Length", None)
                r.fulfill(status=response.status_code, headers=given, body=response.get_data())
            finally:
                response.close()
        page.route("**/*", route)
        page.add_init_script("localStorage.setItem('nullius-onboarding', JSON.stringify({asked:true,dismissed:true}))")
        page.set_default_timeout(8000)
        self.errors = []
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        page.goto(f"http://localhost/new-run?standard=osworld1&other={LIVE}")
        page.wait_for_selector("button.nb-step")
        return page

    def go(self, page, step):
        page.locator("button.nb-step", has_text=step).first.click()
        page.wait_for_timeout(300)

    def mode(self, page, value):
        self.go(page, "Setup")
        page.evaluate("v => { const s = document.querySelector('[data-std-option=streaming]'); s.value = v;"
                      " s.dispatchEvent(new Event('change', {bubbles: true})); }", value)
        self.go(page, "Model")

    def chosen(self, page):
        return page.locator("select[data-field=provider]").input_value(), page.get_by_placeholder("Search or enter a model ID").input_value()

    def name(self, page, model):
        field = page.get_by_placeholder("Search or enter a model ID")
        field.fill(model)
        field.press("Tab")
        page.wait_for_timeout(300)

    def test_a_mode_moves_to_the_provider_that_serves_it_and_drops_the_other_ones_model(self):
        page = self.page(GOOGLE_API_KEY="google-test-0123456789")
        self.go(page, "Model")
        self.name(page, "vendor/m")
        self.assertEqual(self.chosen(page), ("openrouter", "vendor/m"))
        self.mode(page, "end-to-end")
        self.assertEqual(self.chosen(page), ("google", ""))
        self.name(page, "gemini-4-live")
        self.mode(page, "cascaded")
        self.assertEqual(self.chosen(page), ("openrouter", ""))
        self.assertEqual(self.errors, [])

    def test_a_mode_shows_only_the_settings_it_takes(self):
        page = self.page(GOOGLE_API_KEY="google-test-0123456789")
        shown = lambda: sorted(page.evaluate("[...document.querySelectorAll('[data-std-option]')].map(e => e.dataset.stdOption)"))
        self.go(page, "Setup")
        self.assertEqual(shown(), ["agent", "model_settings", "reasoning_effort", "streaming"])
        page.evaluate("() => { const s = document.querySelector('[data-std-option=agent]'); s.value = 'classic';"
                      " s.dispatchEvent(new Event('change', {bubbles: true})); }")
        self.mode(page, "end-to-end")
        self.go(page, "Setup")
        self.assertEqual(shown(), ["live_reopen_at", "streaming"])
        self.go(page, "Review")
        self.assertNotIn("works only with", page.locator("body").inner_text())
        self.mode(page, "cascaded")
        self.go(page, "Setup")
        self.assertEqual(page.locator("[data-std-option=agent]").input_value(), "jiuwen")
        self.assertEqual(self.errors, [])

    def test_a_saved_setting_its_mode_refuses_can_still_be_changed(self):
        page = self.page(GOOGLE_API_KEY="google-test-0123456789")
        self.mode(page, "end-to-end")
        draft = page.evaluate("key => { for (let i = 0; i < localStorage.length; i++) { const k = localStorage.key(i), v = localStorage.getItem(k);"
                              " if (v && v.includes('end-to-end')) { localStorage.setItem(k, v.replace('\"streaming\":\"end-to-end\"', '\"streaming\":\"end-to-end\",\"agent\":\"classic\"'));"
                              " return localStorage.getItem(k).includes('classic'); } } return null; }", LIVE)
        self.assertTrue(draft)
        page.goto("http://localhost/new-run")
        page.wait_for_selector("button.nb-step")
        self.go(page, "Setup")
        self.assertEqual(page.locator("[data-std-option=agent]").input_value(), "classic")

    def test_a_cap_asks_for_the_prices_of_pictures_and_sound_before_the_run(self):
        for row, said in ((SHORT, True), ({**SHORT, **dict.fromkeys(prices.LIVE, 1.0)}, False)):
            with self.subTest(row=row):
                page = self.page(row, GOOGLE_API_KEY="google-test-0123456789")
                self.mode(page, "end-to-end")
                self.name(page, "gemini-4-live")
                self.go(page, "Limits")
                page.locator("[data-field=max_usd]").first.fill("5")
                page.locator("[data-field=max_usd]").first.press("Tab")
                page.wait_for_timeout(800)
                self.go(page, "Review")
                shots = os.environ.get("SHOTS")
                if shots:
                    page.screenshot(path=os.path.join(shots, f"cap-{said}.png"), full_page=True)
                self.assertEqual("needs the prices of pictures and sound for gemini-4-live" in page.locator("body").inner_text(), said)
                self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
