"""Run the label workflow's shell against a fake GitHub API, without a token."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

WORKFLOW = Path(__file__).resolve().parents[2] / '.github/workflows/pr-labels.yml'
MANAGED = ['merge conflict', 'ci failing', 'stacked', 'needs review']


def script(name):
    step = WORKFLOW.read_text().split(f'      - name: {name}\n', 1)[1].split('      - name:', 1)[0]
    return textwrap.dedent(step.split('        run: |\n', 1)[1])


FAKE_GH = r'''
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
data = json.loads(Path(os.environ['FAKE_DATA']).read_text())
with open(os.environ['FAKE_CALLS'], 'a') as log:
    log.write(json.dumps(args) + '\n')
if args[:2] == ['label', 'create']:
    pass
elif args[:2] == ['pr', 'list']:
    print(json.dumps(data.get('open', [])))
elif args[:2] == ['api', 'graphql']:
    print(json.dumps({'data': {'repository': {'pullRequests': {'nodes': []}}}}))
elif args[0] == 'api':
    endpoint = next(a for a in args if a.startswith('repos/'))
    if '-X' in args or 'labels[]=' in ' '.join(args):
        pass
    elif endpoint.endswith('/issues'):
        if data.get('fail_list') and 'labels=merge conflict' in args:
            sys.exit(1)
        assert '--paginate' in args
        for page in data.get('pages', []):
            print(json.dumps(page))
    else:
        print(json.dumps(data['issues'][endpoint.rsplit('/', 1)[1]]))
else:
    raise AssertionError(args)
'''


@unittest.skipUnless(shutil.which('jq'), 'workflow tests need jq')
class Labels(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        gh = self.root / 'gh'
        gh.write_text(f'#!{sys.executable}\n' + FAKE_GH)
        gh.chmod(0o755)

    def run_step(self, name, data, event='pull_request_target', number='725', expected=0):
        fixtures, calls = self.root / 'data.json', self.root / 'calls.jsonl'
        fixtures.write_text(json.dumps(data))
        calls.write_text('')
        env = dict(os.environ, PATH=str(self.root) + os.pathsep + os.environ['PATH'],
                   GH_TOKEN='fixture', GH_REPO='example/repo', PR_NUMBER=number,
                   GITHUB_EVENT_NAME=event, FAKE_DATA=str(fixtures), FAKE_CALLS=str(calls))
        result = subprocess.run(['bash', '-c', script(name)], env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, expected, result.stderr)
        return [json.loads(line) for line in calls.read_text().splitlines()]

    @staticmethod
    def issue(number=725, state='closed', labels=MANAGED, pr=True):
        return dict(number=number, state=state, labels=[{'name': name} for name in labels],
                    **({'pull_request': {}} if pr else {}))

    def test_closed_and_merged_prs_lose_only_managed_labels(self):
        for merged in (False, True):
            issue = self.issue(labels=MANAGED + ['bug', 'P2'])
            issue['pull_request']['merged_at'] = '2026-12-02' if merged else None
            calls = self.run_step('clean closed PR labels', {'issues': {'725': issue}})
            deleted = [a[a.index('DELETE') + 1] for a in calls if 'DELETE' in a]
            self.assertEqual(set(deleted), {'repos/example/repo/issues/725/labels/' + name.replace(' ', '%20') for name in MANAGED})

    def test_reopened_pr_or_regular_issue_is_not_cleaned(self):
        for issue in (self.issue(state='open'), self.issue(pr=False), self.issue(labels=['bug'])):
            calls = self.run_step('clean closed PR labels', {'issues': {'725': issue}})
            self.assertFalse(any('DELETE' in a for a in calls))

    def test_manual_cleanup_paginates_deduplicates_and_preserves_issues(self):
        first, second, issue = self.issue(), self.issue(726), self.issue(727, pr=False)
        data = {'pages': [[first, issue], [second, first]], 'issues': {'725': first, '726': second}}
        calls = self.run_step('clean closed PR labels', data, event='workflow_dispatch', number='')
        deletes = [a for a in calls if 'DELETE' in a]
        self.assertEqual(len(deletes), 8)
        self.assertFalse(any('/727' in ' '.join(a) for a in calls))

    def test_failed_inventory_read_stops_cleanup(self):
        calls = self.run_step('clean closed PR labels', {'fail_list': True},
                              event='workflow_dispatch', number='', expected=1)
        self.assertFalse(any('DELETE' in a for a in calls))

    def test_reopening_recomputes_needs_review(self):
        pr = dict(number=725, labels=[], isDraft=False, mergeable='MERGEABLE',
                  baseRefName='main', headRefOid='abc', statusCheckRollup=[
                      dict(workflowName='tests', name='tests', conclusion='SUCCESS', startedAt='2026-12-02')])
        calls = self.run_step('label', {'open': [pr]})
        self.assertTrue(any('labels[]=needs review' in a for a in calls))

    def test_closure_and_reopen_events_reach_the_workflow(self):
        events = re.search(r'pull_request_target:\n\s+types: \[([^]]+)\]', WORKFLOW.read_text())[1]
        self.assertTrue({'closed', 'reopened'} <= {event.strip() for event in events.split(',')})


if __name__ == '__main__':
    unittest.main()
