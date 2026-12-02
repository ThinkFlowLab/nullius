"""A task checkbox selects its attempts and reflects partial selections."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from playwright.sync_api import sync_playwright, expect
from ui_tests import test_rerun_page


class AttemptSelection(unittest.TestCase):
    def test_group_selection_tracks_children_without_opening_the_group(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, NULLIUS_HOME=home), \
                patch.object(test_rerun_page, 'UNITS', ['repeat', 'repeat', 'single']):
            fixture = test_rerun_page.RerunPage()
            fixture.setUp()
            self.addCleanup(fixture.doCleanups)
            job = fixture.run_of()
            fixture.open(job.parent)
            with sync_playwright() as pw:
                options = {'executable_path': os.environ['NULLIUS_TEST_CHROMIUM']} if os.environ.get('NULLIUS_TEST_CHROMIUM') else {}
                browser = pw.chromium.launch(**options)
                try:
                    page = browser.new_page(reduced_motion='reduce')
                    errors = []
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    def route(r):
                        url = urlsplit(r.request.url)
                        if url.hostname != 'localhost':
                            r.abort()
                            return
                        response = fixture.client.get(url.path + ('?' + url.query if url.query else ''))
                        try:
                            headers = dict(response.headers)
                            headers.pop('Content-Length', None)
                            r.fulfill(status=response.status_code, headers=headers, body=response.get_data())
                        finally:
                            response.close()
                    page.route('**/*', route)
                    page.add_init_script("localStorage.setItem('nullius-onboarding', JSON.stringify({asked:true,dismissed:true}))")
                    page.goto('http://localhost/job/r1?view=results')
                    group = page.locator('.pick-group')
                    children = page.locator('.in-group .pick-row')
                    expect(group).to_have_count(1)
                    expect(children).to_have_count(2)
                    group.check()
                    self.assertEqual(children.evaluate_all('(xs) => xs.map(x => x.checked)'), [True, True])
                    expect(page.locator('.group-toggle')).to_have_attribute('aria-expanded', 'false')
                    expect(page.locator('#pick-count')).to_have_text('2 chosen')
                    group.uncheck()
                    self.assertEqual(children.evaluate_all('(xs) => xs.map(x => x.checked)'), [False, False])
                    page.locator('.group-toggle').click()
                    children.first.check()
                    self.assertTrue(group.evaluate('(x) => x.indeterminate'))
                    children.last.check()
                    expect(group).to_be_checked()
                    self.assertFalse(group.evaluate('(x) => x.indeterminate'))
                    group.uncheck()
                    expect(page.locator('#pick-count')).to_have_text('0 chosen')
                    page.locator('#pick-shown').click()
                    expect(group).to_be_checked()
                    self.assertFalse(errors, errors)
                finally:
                    browser.close()



if __name__ == '__main__':
    unittest.main()
