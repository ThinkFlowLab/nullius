"""Select CI checks from the complete PR diff; uncertain inputs run every check."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
CHECKS = ('backend', 'routes', 'package', 'docs', 'frontend')
FULL = dict.fromkeys(CHECKS, True) | {'frontend': False}
# These contracts live in the backend suite but read documentation or UI assets.
SUITES = {
    'docs': ('catalog', 'catalogue_docs', 'field_guide', 'cli_contract',
             'leaderboard_labels', 'standard_replay', 'site', 'identity'),
    'frontend': ('icons', 'palette', 'outcome_styles', 'identity',
                 'field_contract', 'standard_driver_hooks', 'computer_merge',
                 'dependency_surface'),
}


def select(paths: list[str]) -> dict[str, bool]:
    if not paths:
        return FULL.copy()
    result = dict.fromkeys(CHECKS, False)
    for path in paths:
        if path in ('README.md',) or path.startswith(('docs/', 'app/site/')):
            result['docs'] = True
            # Dependencies and executable documentation examples get full checks.
            if path.endswith('requirements.txt') or path.startswith('docs/examples/'):
                return FULL.copy()
        elif path.startswith(('app/templates/', 'app/static/')):
            result.update(routes=True, package=True, frontend=True)
            # The website shares the application's fonts and brand tokens.
            if path.startswith(('app/static/fonts/', 'app/static/brand/')) or path == 'app/static/fonts.css':
                result['docs'] = True
        else:
            return FULL.copy()
    return result


def changed_paths(base: str, head: str, root: Path = ROOT) -> list[str]:
    if not all(re.fullmatch(r'[0-9a-f]{40}', ref) for ref in (base, head)):
        raise ValueError('missing or invalid commit SHA')
    # Disable rename detection so both old and new paths contribute to selection.
    out = subprocess.run(
        ['git', 'diff', '--no-renames', '--name-only', '-z', f'{base}...{head}', '--'],
        cwd=root, check=True, capture_output=True,
    ).stdout
    return [os.fsdecode(path) for path in out.split(b'\0') if path]


def selection(event_name: str, event_path: str) -> dict[str, bool]:
    if event_name != 'pull_request':
        return FULL.copy()
    try:
        event = json.loads(Path(event_path).read_text())
        pr = event['pull_request']
        return select(changed_paths(pr['base']['sha'], pr['head']['sha']))
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as error:
        print(f'Cannot determine PR changes; running all checks: {error}', file=sys.stderr)
        return FULL.copy()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', choices=SUITES)
    args = parser.parse_args(argv)
    if args.run:
        # Reuse the runner's profile isolation and per-module process isolation.
        sys.path.insert(0, str(ROOT / 'app'))
        from tests import parallel
        names = [f'tests.test_{name}' for name in SUITES[args.run]]
        return parallel.main([], selected=names)
    checks = selection(os.environ.get('GITHUB_EVENT_NAME', ''), os.environ.get('GITHUB_EVENT_PATH', ''))
    output = ''.join(f'{name}={str(value).lower()}\n' for name, value in checks.items())
    print(output, end='')
    if destination := os.environ.get('GITHUB_OUTPUT'):
        with open(destination, 'a', encoding='utf-8') as stream:
            stream.write(output)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
