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
        page.goto('http://localhost/settings?embedded=1')
        return page

    def test_custom_provider_is_saved_only_with_done(self):
        page = self.settings(1280)
        page.locator('[data-provider-add]').click()
        page.locator('[data-provider-select="custom:new"]').click()
        page.locator('#endpoint-name').fill('Example')
        page.locator('#endpoint-url').fill('https://example.test/v1')
        page.locator('#endpoint-key').fill('synthetic-provider-key')
        page.locator('[data-provider-card="custom:new"] summary').click()
        page.locator('#endpoint-protocol-chat').fill('https://example.test/custom/chat')
        page.locator('#providers-h').click()
        page.evaluate('() => window.nulliusSettings.flush()')
        self.assertNotIn('synthetic-provider-key', self.fixture.file() or '')
        page.locator('[data-provider-card="custom:new"] [data-provider-done]').click()
        card = page.locator('[data-provider-card]').filter(has=page.locator('h3', has_text='Example'))
        expect(card).to_be_visible()
        self.assertIn('synthetic-provider-key', self.fixture.file())
        self.assertIn('https://example.test/custom/chat', self.fixture.file())
        card.locator('[data-provider-edit]').click()
        card.locator('summary').click()
        expect(card.locator('[name="value:MODEL_EXAMPLE.endpoints.chat"]')).to_have_value('https://example.test/custom/chat')
        card.locator('[data-replace]').click()
        key = card.locator('input[type="password"]:visible')
        key.fill('synthetic-replacement-key')
        page.locator('#providers-h').click()
        page.evaluate('() => window.nulliusSettings.flush()')
        self.assertNotIn('synthetic-replacement-key', self.fixture.file())
        self.assertIn('synthetic-provider-key', self.fixture.file())
        card.locator('[data-provider-done]').click()
        expect(card.locator('[data-provider-edit]')).to_be_visible()
        self.assertIn('synthetic-replacement-key', self.fixture.file())

    def test_preset_and_custom_key_drafts_wait_for_their_save_buttons(self):
        page = self.settings(1280)
        page.locator('[data-provider-add]').click()
        page.locator('[data-provider-select="openai"]').click()
        card = page.locator('[data-provider-card="openai"]')
        card.locator('input[type="password"]:visible').fill('synthetic-preset-key')
        page.locator('#providers-h').click()
        page.evaluate('() => window.nulliusSettings.flush()')
        self.assertNotIn('synthetic-preset-key', self.fixture.file() or '')
        card.locator('[data-provider-done]').click()
        expect(card.locator('[data-provider-edit]')).to_be_visible()
        self.assertIn('synthetic-preset-key', self.fixture.file())
        page.locator('[data-section="custom-keys"]').click()
        page.locator('[data-key-add]').click()
        page.locator('#agent-key-name').fill('EXAMPLE_KEY')
        page.locator('#agent-key-value').fill('synthetic-agent-key')
        page.locator('#custom-keys-h').click()
        page.evaluate('() => window.nulliusSettings.flush()')
        self.assertNotIn('synthetic-agent-key', self.fixture.file())
        page.locator('[data-key-new-save]').click()
        agent = page.locator('[data-key-card="agent-EXAMPLE_KEY"]')
        expect(agent).to_be_visible()
        self.assertIn('synthetic-agent-key', self.fixture.file())
        agent.locator('[data-key-edit]').click()
        agent.locator('input[type="password"]').fill('synthetic-agent-replacement')
        page.locator('#custom-keys-h').click()
        page.evaluate('() => window.nulliusSettings.flush()')
        self.assertNotIn('synthetic-agent-replacement', self.fixture.file())
        agent.locator('[data-key-edit]').click()
        expect(agent.locator('[data-key-edit]')).to_have_attribute('aria-expanded', 'false')
        self.assertIn('synthetic-agent-replacement', self.fixture.file())

    def test_custom_keys_search_opens_matching_groups(self):
        page = self.settings(390)
        page.get_by_role('combobox', name='Settings section', exact=True).click()
        page.get_by_role('option', name='Custom keys', exact=True).click()
        groups = page.locator('.st-key-group')
        self.assertGreater(groups.count(), 0)
        expect(groups.first).not_to_have_attribute('open', '')
        name = groups.first.locator('h3').first.text_content()
        page.locator('[data-key-search]').fill(name)
        expect(groups.first).to_have_attribute('open', '')
        expect(groups.first.locator('[data-key-card]').first).to_be_visible()
        page.locator('[data-key-search]').fill('no-such-key-xyz')
        expect(page.locator('[data-key-no-results]')).to_be_visible()
        page.locator('[data-key-search]').fill('')
        expect(page.locator('[data-key-no-results]')).to_be_hidden()
        groups.first.locator('summary').click()
        expect(groups.first).not_to_have_attribute('open', '')
        group_id = groups.first.get_attribute('id')
        page.evaluate('(id) => { location.hash = id; }', group_id)
        expect(groups.first).to_have_attribute('open', '')

    def test_a_chosen_category_s_heading_is_in_the_window_and_a_wide_page_stays(self):
        for width in (320, 390, 760, 820, 1000, 1280):
            for key in ('click', 'Enter'):
                page = self.settings(width)
                for section in ('hosts', 'storage'):        # Local data is long enough to reach the top bar at 390
                    with self.subTest(width=width, key=key, section=section):
                        link = page.locator('.st-index [data-section="%s"]' % section)
                        before = page.evaluate('scrollY')
                        if width <= 760:
                            picker = page.get_by_role('combobox', name='Settings section', exact=True)
                            picker.click()
                            if key == 'click':
                                page.get_by_role('option', name=link.text_content().strip(), exact=True).click()
                            else:
                                page.keyboard.press('h' if section == 'hosts' else 'l')
                                page.keyboard.press('Enter')
                            self.assertLess(page.locator('.st-index').bounding_box()['height'], 140)
                        elif key == 'click':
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

    def test_compact_search_and_hash_keep_the_section_picker_in_sync(self):
        page = self.settings(390)
        picker = page.get_by_role('combobox', name='Settings section', exact=True)
        search = page.get_by_role('searchbox', name='Search settings', exact=True)
        search.fill('ssh')
        picker.click()
        expect(page.get_by_role('option')).to_have_count(1)
        page.get_by_role('option', name='Hosts', exact=True).click()
        expect(page.locator('#hosts')).to_be_visible()
        expect(picker).to_have_text('Hosts')
        search.fill('no-matching-setting')
        expect(picker).to_be_disabled()
        expect(page.locator('.st-search-empty')).to_be_visible()
        search.fill('')
        expect(picker).to_be_enabled()
        page.evaluate("location.hash = 'prices'")
        expect(picker).to_have_text('Model prices')
        search.fill('credentials')
        search.press('Enter')
        expect(page.locator('#custom-keys')).to_be_visible()
        expect(picker).to_be_focused()


if __name__ == "__main__":
    unittest.main()
