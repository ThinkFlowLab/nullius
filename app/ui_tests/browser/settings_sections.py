"""Settings categories chosen in a narrow window, through Chromium and the Flask routes.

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
from playwright.sync_api import sync_playwright, expect
from ui_tests import test_settings_page


class SettingsSectionsBrowser(unittest.TestCase):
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
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        env = patch.dict(os.environ, NULLIUS_HOME=self.home.name)
        env.start()
        self.addCleanup(env.stop)
        self.fixture = test_settings_page.SettingsPage()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def settings(self, width):
        context = self.browser.new_context(viewport={'width': width, 'height': 900}, reduced_motion='reduce')
        self.addCleanup(context.close)
        page = context.new_page()
        def route(r):
            u = urlsplit(r.request.url)
            if u.hostname != 'localhost':
                r.abort()
                return
            response = self.fixture.client.open(u.path + ('?' + u.query if u.query else ''), method=r.request.method,
                data=r.request.post_data, headers=dict(r.request.headers))
            try:
                headers = dict(response.headers)
                headers.pop('Content-Length', None)
                r.fulfill(status=response.status_code, headers=headers, body=response.get_data())
            finally:
                response.close()
        page.route('**/*', route)
        page.add_init_script("localStorage.setItem('nullius-onboarding', JSON.stringify({asked:true,dismissed:true}))")
        page.set_default_timeout(5000)
        page.goto('http://localhost/settings')
        return page

    def test_a_chosen_category_s_heading_is_in_the_window_and_a_wide_page_stays(self):
        for width in (390, 820, 1000, 1280):
            for key in ('click', 'Enter'):
                page = self.settings(width)
                for section in ('hosts', 'storage'):        # Local data is long enough to reach the top bar at 390
                    with self.subTest(width=width, key=key, section=section):
                        link = page.locator('.st-index [data-section="%s"]' % section)
                        link.scroll_into_view_if_needed()
                        before = page.evaluate('scrollY')
                        if key == 'click':
                            link.click()
                        else:
                            link.focus()
                            page.keyboard.press('Enter')
                        expect(link).to_have_attribute('aria-current', 'page')
                        # inside the window, and drawn over everything else there: the index and the top bar included
                        self.assertTrue(page.evaluate("""(id) => {
                          const h = document.getElementById(id), r = h.getBoundingClientRect();
                          return r.top >= 0 && r.bottom <= innerHeight && h.contains(document.elementFromPoint(r.left + 4, (r.top + r.bottom) / 2));
                        }""", section + '-h'))
                        if width == 1280:
                            self.assertEqual(page.evaluate('scrollY'), before)


if __name__ == "__main__":
    unittest.main()
