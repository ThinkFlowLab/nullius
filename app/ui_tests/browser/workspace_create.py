"""Workspace creation opens a name-only dialog from both entry points."""
import os
from pathlib import Path
import sys
import unittest
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from playwright.sync_api import sync_playwright
from ui_tests import test_empty_workspace


class WorkspaceCreate(unittest.TestCase):
    def test_create_and_cancel_from_both_entry_points(self):
        fixture = test_empty_workspace.EmptyWorkspace()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        with sync_playwright() as pw:
            options = {"executable_path": os.environ["NULLIUS_TEST_CHROMIUM"]} if os.environ.get("NULLIUS_TEST_CHROMIUM") else {}
            browser = pw.chromium.launch(**options)
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))

            def route(r):
                url = urlsplit(r.request.url)
                if url.hostname != "localhost":
                    r.abort()
                    return
                response = fixture.client.open(
                    url.path + ("?" + url.query if url.query else ""),
                    method=r.request.method, data=r.request.post_data, follow_redirects=True,
                    content_type=r.request.headers.get("content-type"))
                try:
                    headers = dict(response.headers)
                    headers.pop("Content-Length", None)
                    r.fulfill(status=response.status_code, headers=headers, body=response.get_data())
                finally:
                    response.close()

            page.route("**/*", route)
            page.add_init_script("localStorage.setItem('nullius-onboarding', JSON.stringify({asked:true,dismissed:true}))")
            page.set_default_timeout(5000)
            page.goto("http://localhost/workspaces")
            dialog = page.locator('#workspace-create')
            for width, theme in ((1280, 'light'), (390, 'dark')):
                page.set_viewport_size({"width": width, "height": 800})
                page.evaluate("theme => document.documentElement.dataset.theme = theme", theme)
                page.locator('main [data-workspace-new]').click()
                self.assertTrue(dialog.is_visible())
                self.assertEqual(dialog.locator('input:not([type=hidden])').count(), 1)
                self.assertTrue(dialog.locator('[name=name]').evaluate('e => e === document.activeElement'))
                styles = dialog.locator('.workspace-create-actions button').evaluate_all("""buttons => buttons.map(button => {
                    const style = getComputedStyle(button), box = button.getBoundingClientRect();
                    return [style.fontFamily, style.fontSize, style.fontWeight, box.width, box.height];
                })""")
                self.assertEqual(styles[0], styles[1])
                box = dialog.bounding_box()
                self.assertLessEqual(box['width'], 360)
                self.assertGreaterEqual(box['x'], 0)
                self.assertLessEqual(box['x'] + box['width'], width)
                dialog.get_by_role('button', name='Cancel', exact=True).click()
                self.assertFalse(dialog.is_visible())
                page.locator('main [data-workspace-new]').click()
                dialog.locator('[name=name]').click()
                self.assertTrue(dialog.is_visible())
                page.mouse.click(5, 5)
                self.assertFalse(dialog.is_visible())
            page.set_viewport_size({"width": 1280, "height": 800})
            page.locator('#ws-btn').click()
            page.locator('#ws-pop [data-workspace-new]').click()
            page.keyboard.press('Escape')
            self.assertFalse(dialog.is_visible())
            page.wait_for_function("document.activeElement === document.getElementById('ws-btn')")
            page.locator('#ws-btn').click()
            page.locator('#ws-pop [data-workspace-new]').click()
            dialog.locator('[name=name]').fill('My workspace')
            dialog.get_by_role('button', name='Create', exact=True).click()
            page.wait_for_url('**/workspaces/create')
            self.assertEqual(fixture.client.get('/runs').status_code, 200)
            from ui_tests.test_routes import web
            self.assertEqual(web.shared.STATE['workspace'].label, 'My workspace')
            self.assertEqual(web.shared.STATE['workspace'].roots, [])
            self.assertEqual(errors, [])
            browser.close()


if __name__ == '__main__':
    unittest.main()
