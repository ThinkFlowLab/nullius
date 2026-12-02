"""Settings price tiers through Chromium, Flask, persisted prices and a real HTTP relay.

Run with app/ui_tests/browser/requirements.txt and app/requirements.txt.
The upstream is a local fixture: no paid model calls or credentials.
"""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from playwright.sync_api import sync_playwright, expect
from ui_tests import test_settings_page
from tests.test_standard_relay import CHAT, Upstream
from nullius import prices
from nullius.standard.calls import ledger, relay


class PriceTiersBrowser(unittest.TestCase):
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
        self.upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        threading.Thread(target=self.upstream.serve_forever, daemon=True).start()
        self.addCleanup(self.upstream.server_close)
        self.addCleanup(self.upstream.shutdown)

    def check_call(self, prompt, input_rate, output_rate):
        """The saved form's row prices a reply and settles the shared ledger."""
        with tempfile.TemporaryDirectory(dir=self.home.name) as folder:
            led = ledger.Ledger.create(str(Path(folder, "ledger.json")), 10)
            r = relay.Relay("http://127.0.0.1:" + str(self.upstream.server_port) + "/v1",
                            "test-key", str(Path(folder, "relay")), prices=prices.table(),
                            ledger=led.path).start()
            try:
                usage = {"prompt_tokens": prompt, "completion_tokens": 2}
                body = {"model": "browser-model", "max_tokens": 2,
                        "messages": [{"role": "user", "content": "x" * (prompt * 3)}]}
                with patch.dict(CHAT, usage=usage):
                    req = Request(r.url("unit") + "/chat/completions",
                                  data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
                    with urlopen(req, timeout=5) as response:
                        self.assertEqual(response.status, 200)
                        response.read()
                # Stop waits for the handler to finish recording and settling.
            finally:
                r.stop()
            expected = (prompt * input_rate + 2 * output_rate) / 1e6
            self.assertAlmostEqual(r.calls("unit")[-1]["cost_usd"], expected)
            self.assertAlmostEqual(led.state()["spent_usd"], expected)
            self.assertEqual(led.state()["unsettled_usd"], 0)

    def test_add_edit_remove_tiers_price_calls_at_the_saved_rates(self):
        for width, theme in ((1280, 'light'), (390, 'dark')):
            context = self.browser.new_context(viewport={'width': width, 'height': 900})
            page = context.new_page()
            errors = []
            page.on('pageerror', lambda e: errors.append(str(e)))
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
            page.add_init_script("localStorage.setItem('theme', '" + theme + "')")
            page.add_init_script("localStorage.setItem('nullius-onboarding', JSON.stringify({asked:true,dismissed:true}))")
            page.set_default_timeout(5000)
            page.goto('http://localhost/settings?embedded=1#prices')
            page.locator('#price-model').fill('browser-model')
            page.locator('#price-input').fill('1')
            page.locator('#price-output').fill('2')
            page.get_by_role('button', name='Add tier', exact=True).click()
            tier = page.locator('[data-price-tier]')
            tier.get_by_label('Above prompt tokens').fill('100000')
            tier.get_by_label('Input', exact=True).fill('5')
            tier.get_by_label('Output', exact=True).fill('10')
            page.locator('[data-own-add]').get_by_role('button', name='Save', exact=True).click()
            expect(page.locator('[data-own-rows]')).to_contain_text('over 100000 tokens')
            self.assertEqual(prices.table()['browser-model']['above'][0]['input'], 5)
            self.check_call(100000, 1, 2)
            self.check_call(100001, 5, 10)
            page.get_by_role('button', name='Edit the price of browser-model', exact=True).click()
            expect(tier.get_by_label('Above prompt tokens')).to_have_value('100000')
            tier.get_by_label('Input', exact=True).fill('6')
            page.locator('[data-own-add]').get_by_role('button', name='Save', exact=True).click()
            expect(page.locator('[data-own-rows]')).to_contain_text('Input 6')
            self.check_call(100001, 6, 10)
            page.get_by_role('button', name='Edit the price of browser-model', exact=True).click()
            page.get_by_role('button', name='Remove tier', exact=True).click()
            page.locator('[data-own-add]').get_by_role('button', name='Save', exact=True).click()
            expect(page.locator('[data-own-rows]')).not_to_contain_text('over 100000')
            self.assertNotIn('above', prices.table()['browser-model'])
            self.check_call(100001, 1, 2)
            assert not errors, errors
            assert page.locator('#prices').evaluate('(e) => e.scrollWidth <= e.clientWidth'), 'overflow'
            context.close()


if __name__ == "__main__":
    unittest.main()
