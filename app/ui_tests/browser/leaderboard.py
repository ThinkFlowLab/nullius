"""Real Chromium interactions against Flask routes and the shipped Leaderboard scripts.

Run with the test-only requirements in this directory. No server or benchmark is started.
"""
from contextlib import ExitStack
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from playwright.sync_api import sync_playwright, expect
from ui_tests.test_routes import web
from tests.test_comparison import job, trial
from nullius.leaderboard import labels, service
from nullius.standard.contract import definitions


class LeaderboardBrowser(unittest.TestCase):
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
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        home = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.stack.enter_context(patch.dict(os.environ, NULLIUS_HOME=home))
        self.stack.enter_context(patch.dict(web.shared.STATE, workspace=None, roots=[], job_roots=[], label=""))
        self.stack.enter_context(patch.dict(web.app.config, TESTING=True))
        self.jobs = [self.run_of("codex", 2, 2), self.run_of("goose", 1, 2)]
        self.stack.enter_context(patch.object(web.shared, "_load_jobs", return_value=self.jobs))
        # GAIA's tasks are Retrieval and Communication: no entry ships labels
        self.stack.enter_context(patch.object(labels, "load", lambda benchmarks: {
            key: labels.check({"schema": 1, "labels": [{"axes": ["Retrieval", "Communication"]}] if key == "gaia" else []},
                              [b for b in benchmarks if b["key"] == key]) for key in {b["key"] for b in benchmarks}}))
        self.client = web.app.test_client()
        self.context = self.browser.new_context(viewport={"width": 1280, "height": 900})
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.page.set_default_timeout(5000)
        self.errors, self.asked = [], []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.route("**/*", self.route)

    def run_of(self, agent, passed, tasks, name=None, first=0, **fields):
        """A finished GAIA run: ``passed`` of its ``tasks`` resolved, each recorded under its unit, from ``first`` on."""
        own = {"benchmark": "gaia", "benchmark_version": definitions.version_identity(definitions.get("benchmark", "gaia"))}
        name = name or agent
        r = job([trial(f"gaia/{i}", "resolved" if i < first + passed else "agent_error", unit=str(i), trial_name=f"{name}-{i}", **own, **fields)
                 for i in range(first, first + tasks)], dataset="gaia-validation", agent=agent, job_id=name)
        r.identity = dict(own, agent=agent, agent_version=definitions.get("agent", agent)["_version"])
        return r

    def route(self, route):
        request = route.request
        url = urlsplit(request.url)
        if url.hostname != "localhost":
            route.abort()
            return
        self.answer(route)

    def answer(self, route):
        request = route.request
        url = urlsplit(request.url)
        self.asked.append(url.path)
        response = self.client.open(url.path + ("?" + url.query if url.query else ""), method=request.method,
                                    data=request.post_data, headers=dict(request.headers))
        try:
            body=response.get_data()
            mutation=os.environ.get('NULLIUS_BROWSER_MUTATION')
            changes={
                'keyboard': ('/static/leaderboard/board.js', "if(e.key==='Enter'||e.key===' ')", 'if(false)'),
                'escape': ('/static/leaderboard/board.js', 'if(target&&!returningFocus)', 'if(target)'),
                'morph': ('/static/leaderboard/motion.js', 'if(!keys.length||reduced.matches)', 'if(true)'),
            }
            if mutation in changes and url.path==changes[mutation][0]:
                _,before,after=changes[mutation]
                assert before.encode() in body
                body=body.replace(before.encode(),after.encode())
            headers=dict(response.headers)
            headers.pop('Content-Length',None)
            route.fulfill(status=response.status_code, headers=headers, body=body)
        finally:
            response.close()

    def open(self, path):
        self.page.goto("http://localhost" + path)
        self.page.wait_for_load_state("networkidle")
        self.page.evaluate("document.querySelector('[data-a=\"no\"]')?.click()")

    def choose(self, selector, index):
        button=self.page.locator(selector).first.locator('xpath=following-sibling::button[1]')
        button.scroll_into_view_if_needed()
        self.page.evaluate('()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))')
        button.click()
        self.page.locator(f'.ui-select-menu [data-index="{index}"]').click()

    def test_a_cohort_a_filter_asked_stays_while_its_scores_are_drawn(self):
        self.jobs[:] = [self.run_of("codex", 2, 2), self.run_of("goose", 1, 2, first=2)]     # no task shared: nobody is ranked
        self.open("/leaderboard")
        self.page.locator('[data-tools-btn="filter"]').click()
        self.page.locator('[data-filter-menu="status"] [data-value="ranked"]').uncheck()   # Not ranked, No run
        del self.asked[:]
        self.page.locator('#leaderboard-table-tools [data-search]').fill("Codex")
        # alone, Codex is ranked, so the filter leaves it out: the cohort asked stays, and is asked once
        expect(self.page.locator('[data-empty="leaderboard-table"]')).to_be_visible()
        self.page.wait_for_timeout(1000)
        self.assertEqual((self.asked.count("/api/leaderboard"), self.page.url.count("row=")), (1, 1))
        self.assertFalse(self.errors)

    def test_clear_filters_asks_for_every_row_again(self):
        self.open("/leaderboard")
        goose = self.page.locator('tbody tr', has_text="Goose").locator('[data-col="overall"]')
        expect(goose).to_contain_text("50.0%")
        self.page.locator('#leaderboard-table-tools [data-search]').fill("Codex")
        expect(self.page).to_have_url(re.compile("row="))
        self.page.locator('[data-set="unchecked"][value="include"]').click()
        expect(self.page).to_have_url(re.compile("unchecked=include.*row=|row=.*unchecked=include"))
        self.page.wait_for_load_state("networkidle")
        self.page.locator('[data-tools-btn="filter"]').click()
        self.page.locator('#leaderboard-table-tools [data-clear]').click()
        expect(self.page).not_to_have_url(re.compile("row="))
        expect(goose).to_contain_text("50.0%")
        self.assertFalse(self.errors)

    def test_a_restored_search_keeps_the_rank_the_address_scored(self):
        # the field holds "Goose" before the table is set up, as a restored form value does
        self.page.add_init_script("""new MutationObserver((_, seen) => { const box = document.querySelector('#leaderboard-table-tools [data-search]');
            if (box) { box.value = 'Goose'; seen.disconnect(); } }).observe(document, {childList: true, subtree: true});""")
        self.open("/leaderboard")
        goose = self.page.locator('tbody tr', has_text="Goose")
        expect(goose.locator('[data-col="rank"]')).to_have_text("2")
        expect(self.page.locator('#lb-card')).to_contain_text("rank 2 of 2")
        self.assertEqual((self.asked.count("/api/leaderboard"), self.page.url.count("row=")), (0, 0))
        self.assertFalse(self.errors)

    def test_no_run_alone_is_an_empty_cohort_and_no_match_hides_the_chosen_agent(self):
        self.open("/leaderboard")
        self.page.locator('[data-tools-btn="filter"]').click()
        for status in ("ranked", "not-ranked"):
            self.page.locator(f'[data-filter-menu="status"] [data-value="{status}"]').uncheck()
        expect(self.page).to_have_url(re.compile(r"row=(&|$)"))
        expect(self.page.locator('th[data-col="Retrieval"]')).to_contain_text("0 shared")
        # scored on no task, every row is Not ranked: ticking it again asks for every row
        self.page.locator('[data-filter-menu="status"] [data-value="not-ranked"]').check()
        expect(self.page).not_to_have_url(re.compile("row="))
        card = self.page.locator('#lb-card')
        expect(card).to_be_visible()
        self.page.locator('#leaderboard-table-tools [data-search]').fill("nobody")
        expect(self.page.locator('[data-empty="leaderboard-table"]')).to_be_visible()
        expect(card).to_be_hidden()
        self.page.locator('#leaderboard-table-tools [data-search]').fill("Goose")
        expect(card).to_be_visible()
        expect(card).to_contain_text("Goose")
        self.assertFalse(self.errors)

    def test_the_family_shown_stays_through_a_change_of_the_selection(self):
        self.open("/leaderboard")
        self.page.locator('[data-family="domains"]').click()
        self.page.get_by_role("button", name="Axes").click()
        self.page.locator('[data-choose="hide_axis"][value="Travel"]').uncheck()
        expect(self.page).to_have_url(re.compile("hide_axis=Travel"))
        self.page.wait_for_load_state("networkidle")
        expect(self.page.locator('[data-family="domains"]')).to_have_attribute("aria-pressed", "true")
        expect(self.page.locator('th[data-col="Shopping"]')).to_be_visible()
        self.assertFalse(self.errors)

    def test_escape_from_evidence_link_dismisses_and_returns_focus(self):
        self.open("/leaderboard")
        cell = self.page.locator('tbody tr [data-axis="Retrieval"]').first
        cell.focus()
        link = self.page.locator('#lb-evidence a').first
        expect(link).to_be_visible()
        self.page.keyboard.press("Enter")                              # Enter on a score goes into its card
        expect(link).to_be_focused()
        self.page.keyboard.press("Escape")
        expect(self.page.locator('#lb-evidence')).to_be_hidden()
        expect(cell).to_be_focused()
        # Returning normally to the trigger still opens it.
        self.page.locator('[data-family="capabilities"]').focus()
        cell.focus()
        expect(self.page.locator('#lb-evidence')).to_be_visible()
        self.assertFalse(self.errors)

    def test_the_card_closes_on_escape_or_a_focus_elsewhere_and_follows_its_score(self):
        self.open("/leaderboard")
        evidence = self.page.locator('#lb-evidence')
        cell = self.page.locator('tbody tr [data-axis="Retrieval"]').first
        search = self.page.locator('#leaderboard-table-tools [data-search]')
        cell.hover()
        expect(evidence).to_be_visible()
        search.focus()                                                 # focus on something else closes the card
        expect(evidence).to_be_hidden()
        self.page.keyboard.press("Escape")                             # and Escape there moves no focus
        expect(search).to_be_focused()
        cell.click()                                                   # kept open by a click, closed by Escape
        self.page.keyboard.press("Escape")
        expect(evidence).to_be_hidden()
        self.page.locator('tbody tr [data-axis="Communication"]').first.hover()
        expect(evidence).to_be_visible()                               # a later hover opens it again
        cell.click()
        gap = ("document.getElementById('lb-evidence').getBoundingClientRect().top"
               " - document.querySelector('tbody tr [data-axis=\"Retrieval\"]').getBoundingClientRect().bottom")
        before = self.page.evaluate(gap)
        self.page.mouse.wheel(0, 60)
        self.page.wait_for_timeout(200)
        self.assertEqual(self.page.evaluate(gap), before)              # the card follows its score
        self.page.mouse.wheel(0, 3000)
        expect(evidence).to_be_hidden()                                # and closes once the score is out of sight
        self.page.mouse.wheel(0, -3000)
        cell.click()
        self.page.evaluate("document.querySelector('[data-family=\"domains\"]').click()")
        expect(evidence).to_be_hidden()                                # a card for a column that left goes with it
        self.page.evaluate("document.querySelector('[data-family=\"capabilities\"]').click()")
        self.page.set_viewport_size({"width": 820, "height": 900})
        cell = self.page.locator('tbody tr [data-axis="Retrieval"]').first
        cell.click()
        expect(evidence).to_be_visible()
        self.page.locator('#leaderboard-board .table-wrap').evaluate("w=>{w.scrollLeft=220}")
        expect(evidence).to_be_hidden()                                # its score went behind the pinned columns
        self.assertFalse(self.errors)

    def test_a_family_switch_drops_a_sort_that_leaves_and_menus_list_the_shown_columns(self):
        self.open('/leaderboard')
        names = self.page.locator('tbody tr:visible [data-name]')
        head = self.page.locator('th[data-col="Communication"]')
        head.click()
        self.assertLessEqual(head.evaluate("th=>th.scrollWidth-th.clientWidth"), 0)   # a sorted name and its arrow are whole
        head.click()                                                   # ascending: Goose before Codex
        expect(names.first).to_have_text('Goose')
        self.page.locator('[data-family="domains"]').click()
        expect(self.page.locator('th[data-sorted]')).to_have_count(0)
        expect(names.first).to_have_text('Codex')                      # no domain is labelled here: the names' order
        self.page.locator('[data-tools-btn="sort"]').click()
        listed = [t.strip() for t in self.page.locator('[data-tools="sort"] fieldset').first.locator('label:visible').all_inner_texts()]
        # the columns the table shows, and columns only: a domain with no shared task keeps its column
        self.assertEqual(listed, ['Default', '#', 'Agent', 'Overall', 'Mean score', 'pass^3', 'Travel', 'Dining', 'Shopping', 'Money', 'Health', 'Home', 'Work',
                                  'Steps', 'Time', 'Tool calls', 'Cost'])
        # Default is the shown family's ranking, whatever the page first came in
        self.page.locator('[data-tools="sort"] input[value="agent"]').check()
        self.page.locator('[data-tools="sort"] input[data-sort-dir][value="desc"]').check()
        expect(names.first).not_to_have_text('Codex')
        self.page.locator('[data-tools="sort"] input[data-sort-col][value=""]').check()
        expect(names.first).to_have_text('Codex')
        self.assertFalse(self.errors)

    def test_an_empty_axis_says_0_shared_and_every_task_is_never_ranked(self):
        self.open('/leaderboard')
        memory = self.page.locator('th[data-col="Memory"]')
        expect(memory).to_have_text(re.compile(r'Memory\s*0 shared'))        # no shared task: its column stays, with no rate
        first = self.page.locator('tbody tr:visible').first
        expect(first.locator('td[data-col="Memory"]')).to_have_text('0 shared')
        expect(first.locator('td[data-col="Memory"] [data-axis]')).to_have_count(0)
        expect(self.page.locator('th[data-col="Retrieval"]')).to_have_text(re.compile(r'Retrieval\s*2 shared'))
        self.assertEqual([t.strip() for t in self.page.locator('tbody tr:visible [data-col="rank"]').all_inner_texts()][:2], ["1", "2"])
        expect(self.page.locator('#lb-card')).to_contain_text('Best against the field')
        # every task: each row over its own tasks, so no N in a head, no rank, no medal and nothing against the field
        self.page.locator('[data-set="tasks"][value="every"]').click()
        self.page.wait_for_load_state("networkidle")
        self.assertIn("tasks=every", self.page.url)
        expect(self.page.locator('th[data-col="Retrieval"]')).to_have_text('Retrieval')
        self.assertEqual({t.strip() for t in self.page.locator('tbody tr:visible [data-col="rank"]').all_inner_texts()}, {""})
        expect(self.page.locator('tbody tr:visible').first.locator('td[data-col="Retrieval"]')).to_contain_text('2 tasks')
        expect(self.page.locator('#lb-card .lb-figure .muted')).to_have_text('not comparable')
        expect(self.page.locator('#lb-card')).not_to_contain_text('against the field')
        self.assertFalse(self.errors)

    def test_the_selection_and_the_unchecked_mode_are_in_the_address(self):
        self.open('/leaderboard')
        self.assertIn("unchecked=omit", self.page.url)                    # the default, written without a second request
        self.page.locator('[data-measure="mean_score"]').click()
        self.assertIn("measure=mean_score", self.page.url)
        self.page.locator('#leaderboard-table-tools').get_by_role("button", name="Axes", exact=True).click()
        self.page.locator('[data-choose="hide_axis"][value="Retrieval"]').uncheck()
        self.page.wait_for_load_state("networkidle")
        self.assertIn("hide_axis=Retrieval", self.page.url)
        expect(self.page.locator('th[data-col="Retrieval"]')).to_have_count(0)
        expect(self.page.locator('th[data-col="Communication"]')).to_be_visible()
        self.page.locator('[data-set="unchecked"][value="include"]').click()
        self.page.wait_for_load_state("networkidle")
        self.assertIn("unchecked=include", self.page.url)
        self.assertIn("hide_axis=Retrieval", self.page.url)               # one choice keeps the others
        self.assertIn("measure=mean_score", self.page.url)
        expect(self.page.locator('[data-measure="mean_score"]')).to_have_attribute("aria-pressed", "true")
        expect(self.page.locator('[data-measure-name]').first).to_have_text("Mean score")
        expect(self.page.locator('[data-set="unchecked"][value="include"]')).to_have_attribute("aria-pressed", "true")
        self.assertFalse(self.errors)

    def test_pickers_name_twins_apart_and_measures_round_as_they_read(self):
        runs = []
        for name, agent, model, backend, passed, seconds, cost in (("a", "codex", "gpt-a", "", 2, 119.6, .004), ("b", "codex", "gpt-b", "", 1, 40, 1),
                                                                    ("d", "codex", "gpt-a", "docker", 0, 40, 1), ("g", "goose", "", "", 1, 40, 1)):
            r = self.run_of(agent, passed, 2, name, dur_agent=seconds, cost_usd=cost)
            if model:
                r.identity["model"] = model
            if backend:
                r.identity["backend"] = backend
            runs.append(r)
        self.jobs[:] = runs
        self.open('/leaderboard')
        options = self.page.locator('[data-agent-select]').first.locator('option').all_inner_texts()
        self.assertEqual(len(options), len(set(options)))               # no two rows read the same
        self.assertEqual([o for o in options if o.startswith('Codex')], ['Codex gpt-a', 'Codex gpt-b', 'Codex gpt-a docker'])   # whatever differs
        first = self.page.locator('tbody tr:visible').first
        self.assertEqual((first.locator('[data-col="time"]').inner_text(), first.locator('[data-col="cost"]').inner_text()), ('2m 00s', '$0.0040'))
        versus = self.page.locator('[data-vs-select]').first.locator('option').all_inner_texts()
        self.assertNotIn('Codex gpt-a', versus)                         # the chosen agent is not its own comparison
        self.assertIn('Codex gpt-b', versus)
        search = self.page.locator('#leaderboard-table-tools [data-search]')
        search.fill('gpt-b')                                            # a row is found by what its name shows
        expect(self.page.locator('tbody tr:visible')).to_have_count(1)
        search.fill('')
        dot = self.page.locator('[data-chart="strips-capabilities"] i[data-select]:not(.lb-me)').first
        chosen = dot.get_attribute('aria-label')
        dot.focus()
        self.page.keyboard.press('Enter')                               # a strip's dot answers the keyboard
        expect(self.page.locator('[data-chart="strips-capabilities"] i.lb-me').first).to_have_attribute('aria-label', chosen)
        expect(self.page.locator('[data-chart="strips-capabilities"] i.lb-me').first).to_be_focused()   # and keeps the focus
        # choosing a row that has no score shows that row in the pickers too
        self.page.locator('tbody tr', has_text='DigitalMate').locator('.lb-agent').click()
        expect(self.page.locator('#lb-card h2')).to_have_text('DigitalMate')
        expect(self.page.locator('[data-agent-select]').first.locator('xpath=following-sibling::button[1]')).to_have_text('DigitalMate')
        # a filter that leaves no scored agent: the card follows the board, to an agent still on it
        self.page.locator('tbody tr:visible').first.locator('.lb-agent').click()
        self.page.evaluate("document.querySelectorAll('[data-filter-menu=\"status\"] input').forEach(box=>{if(box.dataset.value!=='no-run'){box.checked=false;box.dispatchEvent(new Event('change',{bubbles:true}));}})")
        shown = self.page.locator('tbody tr:visible [data-name]').first.inner_text()
        expect(self.page.locator('#lb-card h2')).to_have_text(shown)
        expect(self.page.locator('#lb-card .lb-figure .muted')).to_have_text('not ranked')
        self.assertFalse(self.errors)

    def test_logo_keyboard_selection_keeps_node_focus_and_morphs_radar(self):
        self.open("/leaderboard")
        self.page.locator('[data-chart="radars-capabilities"]').scroll_into_view_if_needed()
        self.page.wait_for_timeout(700)  # settle the first visibility animation
        self.page.evaluate("window.oldRadar=document.querySelector('[data-chart=\"radars-capabilities\"] svg')")
        point = self.page.locator('#lb-scatter g[data-select][aria-label="Goose"]')
        point.focus()
        self.page.evaluate("window.oldPoint=document.activeElement")
        self.page.keyboard.press("Enter")
        expect(self.page.locator('#lb-card h2')).to_have_text('Goose')
        self.assertTrue(self.page.evaluate("oldPoint.isConnected && document.activeElement===oldPoint && oldRadar===document.querySelector('[data-chart=\"radars-capabilities\"] svg')"))
        self.assertGreater(self.page.evaluate("document.querySelector('[data-chart=\"radars-capabilities\"]').getAnimations({subtree:true}).length"), 0)
        self.assertFalse(self.errors)

    def test_a_phone_scrolls_the_table_not_the_page(self):
        for width in (360, 390):
            self.page.set_viewport_size({"width": width, "height": 900})
            self.open('/leaderboard')
            wrap = self.page.locator('.table-wrap').first
            self.assertGreater(wrap.evaluate("w=>w.scrollWidth-w.clientWidth"), 0)
            self.assertEqual(self.page.evaluate("document.documentElement.scrollWidth-document.documentElement.clientWidth"), 0)
            # Overall is whole before any sideways scroll, and no name is cut
            self.assertLessEqual(self.page.locator('tbody td[data-col="overall"]').first.evaluate("o=>o.getBoundingClientRect().right-o.closest('.table-wrap').getBoundingClientRect().right"), .5, width)
            self.assertEqual(self.page.locator('.lb-who b').evaluate_all("n=>n.filter(b=>b.scrollWidth>b.clientWidth+1).length"), 0, width)
        # the Agent header's sort arrow sits in its header, unpinned as it is
        head = self.page.locator('th[data-col="agent"]')
        head.click()
        self.assertLess(head.evaluate("th=>parseFloat(getComputedStyle(th,'::after').top)"), head.evaluate("th=>th.offsetHeight"))
        # only # stays pinned: Agent scrolls away with the scores
        self.assertEqual([self.page.locator(f'tbody td[data-col="{col}"]').first.evaluate("c=>getComputedStyle(c).position") for col in ("rank", "agent")], ["sticky", "relative"])
        self.assertFalse(self.errors)

    def test_an_agent_chosen_outside_the_table_brings_its_row_s_page(self):
        agents = [r["agent"] for r in service.document([])["rows"]][:6]
        runs = [self.run_of(agent, passed, 10) for agent, passed in zip(agents, (10, 9, 8, 7, 6, 5))]
        self.jobs[:] = runs
        self.open('/leaderboard')
        self.choose('[data-pager="leaderboard-table"] [data-per]', 0)       # five rows a page: the sixth agent is on the second
        note = self.page.locator('[data-pager="leaderboard-table"] [data-note]')
        expect(note).to_have_text('1–5 of 9')
        sixth = self.page.locator('tbody tr[data-sort-group="0"]').nth(5)
        expect(sixth).to_be_hidden()
        key = sixth.get_attribute('data-key')
        self.page.evaluate("key=>{const s=document.querySelector('[data-agent-select]');s.value=key;s.dispatchEvent(new Event('change'));}", key)
        expect(note).to_have_text('6–9 of 9')                              # the table turned to its page
        expect(sixth).to_be_visible()
        expect(sixth).to_have_class(re.compile(r'\blb-sel\b'))
        self.assertFalse(self.errors)

    def test_medals_for_the_first_four_ranks_then_plain_numbers(self):
        agents = [r["agent"] for r in service.document([])["rows"]][:6]
        runs = [self.run_of(agent, passed, 10) for agent, passed in zip(agents, (9, 9, 8, 7, 6, 5))]    # a tie for 1st, then 3, 4, 5, 6
        self.jobs[:] = runs
        self.open('/leaderboard')
        ranked = self.page.locator('tbody tr[data-sort-group="0"]')
        expect(ranked).to_have_count(6)
        cells = ranked.locator('[data-col="rank"]')
        self.assertEqual([t.strip() for t in cells.all_inner_texts()], ["1", "1", "3", "4", "5", "6"])
        medals = cells.locator('.lb-medal')
        self.assertEqual(medals.evaluate_all("e=>e.map(m=>m.getAttribute('aria-label'))"),
                         ["Rank 1, gold", "Rank 1, gold", "Rank 3, bronze", "Rank 4, chocolate"])
        self.assertEqual(self.page.get_by_role('img', name='Rank 4, chocolate').count(), 1)
        self.assertFalse(self.errors)


if __name__ == '__main__':
    unittest.main()
