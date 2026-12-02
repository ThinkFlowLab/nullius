"""Wrapped outcome labels keep their judge lanes aligned as the board resizes.

Run with app/ui_tests/browser/requirements.txt and app/requirements.txt.
"""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from playwright.sync_api import sync_playwright
from ui_tests import test_reconcile_routes


class OutcomeWrapping(unittest.TestCase):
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
        env = patch.dict(os.environ, NULLIUS_HOME=home.name)
        env.start()
        self.addCleanup(env.stop)
        self.fixture = test_reconcile_routes.ReconcilePage()
        self.fixture.setUp()
        self.fixture.seed()
        self.addCleanup(self.fixture.doCleanups)
        context = self.browser.new_context(viewport={"width": 1280, "height": 900})
        self.addCleanup(context.close)
        self.page = context.new_page()
        self.errors = []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))

        def route(r):
            u = urlsplit(r.request.url)
            if u.hostname != "localhost":
                r.abort()
                return
            response = self.fixture.client.get(u.path + ("?" + u.query if u.query else ""))
            try:
                headers = dict(response.headers)
                headers.pop("Content-Length", None)
                r.fulfill(status=response.status_code, headers=headers, body=response.get_data())
            finally:
                response.close()
        self.page.route("**/*", route)
        self.page.add_init_script("localStorage.setItem('nullius-onboarding', JSON.stringify({asked:true,dismissed:true}))")
        self.page.set_default_timeout(5000)

    def test_long_outcome_keeps_each_lane_aligned_after_resizing(self):
        page = self.page
        page.goto("http://localhost/job/r-agent")
        page.evaluate("document.fonts.ready")
        self.assertGreater(page.locator(".lanes > .lr").count(), 1)
        page.locator(".run-outcome-filters .lg > span").first.evaluate(
            "e => e.textContent = 'AnUnbrokenOutcomeName'.repeat(8)")
        for width in (1280, 900, 390, 1280):
            with self.subTest(width=width):
                page.set_viewport_size({"width": width, "height": 900})
                page.wait_for_function("""() => [...document.querySelectorAll('.run-outcome-filters .lg')].every(row => {
                    const lane = document.querySelector('.lanes > .lr[data-o="' + row.dataset.o + '"]');
                    return lane && Math.abs(row.getBoundingClientRect().height - lane.getBoundingClientRect().height) < 1;
                })""")
                rows = page.locator(".run-outcome-filters .lg").evaluate_all("""es => es.map(row => {
                    const text = row.querySelector('span'), rect = row.getBoundingClientRect();
                    const lane = document.querySelector('.lanes > .lr[data-o="' + row.dataset.o + '"]').getBoundingClientRect();
                    return {top: rect.top, bottom: rect.bottom, laneTop: lane.top,
                            clipped: text.scrollWidth > text.clientWidth + 1 || text.scrollHeight > text.clientHeight + 1};
                })""")
                self.assertFalse(any(row["clipped"] for row in rows), rows)
                for prior, row in zip(rows, rows[1:]):
                    self.assertGreaterEqual(row["top"], prior["bottom"] - 1)
                    self.assertAlmostEqual(row["top"] - rows[0]["top"], row["laneTop"] - rows[0]["laneTop"], delta=1)
        self.assertFalse(self.errors, self.errors)


if __name__ == "__main__":
    unittest.main()
