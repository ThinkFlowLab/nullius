"""Build the documentation of main and of each release, side by side.

Each version is built by its own tree's build.py and checked by its own
check.py, with the packages of its own requirements.txt. A
release is the newest patch tag of a minor version (v0.3.1 is "Release 0.3");
release candidates are left out. The newest release is the default: the
docs root and the unversioned page addresses of earlier sites redirect to it.
Trees from before the version picker get its configuration from this one.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
TAG = re.compile(r'^v(\d+)\.(\d+)\.(\d+)$')


def releases(tags: list[str]) -> list[tuple[str, str]]:
    """(version, tag) of each minor version's newest patch, newest first."""
    newest: dict[tuple[int, int], tuple[int, str]] = {}
    for tag in tags:
        match = TAG.match(tag)
        if match:
            major, minor, patch = map(int, match.groups())
            if newest.get((major, minor), (-1, ''))[0] < patch:
                newest[(major, minor)] = (patch, tag)
    return [(f'{major}.{minor}', newest[(major, minor)][1])
            for major, minor in sorted(newest, reverse=True)]


def versions_json(versions: list[str]) -> list[dict]:
    """The version picker's list: main, then releases newest first."""
    return ([{'version': 'main', 'title': 'main', 'aliases': []}]
            + [{'version': version, 'title': f'Release {version}', 'aliases': ['latest'] if i == 0 else []}
               for i, version in enumerate(versions)])


def redirects(path: str, latest: str, pages: list[str]) -> str:
    """The host's _redirects: the root and each unversioned page go to the newest release."""
    base = f'/{path}/' if path else '/'
    lines = [f'/ {base} 302'] if path else []
    lines.append(f'{base} {base}{latest}/ 302')
    lines += [f'{base}{page} {base}{latest}/{page} 302' for page in pages]
    return '\n'.join(lines) + '\n'


def pages(site: Path) -> list[str]:
    """The pretty address of each page of a built site, its root left out."""
    return sorted(str(index.parent.relative_to(site)) + '/'
                  for index in site.rglob('index.html') if index.parent != site)


def prepare(tree: Path) -> None:
    """Build a release leniently (it can no longer be fixed: v0.2.0 left two pages
    out of its navigation), and give one from before the version picker the
    picker, the banner and their style."""
    config = tree / 'app/site/mkdocs.yml'
    text = re.sub(r'^strict: true$', 'strict: false', config.read_text(), flags=re.M)
    if 'provider: mike' not in text:
        ours = re.search(r'^  version:\n(?:    .*\n)+', (HERE / 'mkdocs.yml').read_text(), re.M).group(0)
        text = re.sub(r'^extra:\n', lambda m: m.group(0) + ours, text, count=1, flags=re.M)
    config.write_text(text)
    page = tree / 'app/site/overrides/main.html'
    text = page.read_text()
    if '{% block outdated %}' not in text:
        ours = re.search(r'{% block outdated %}.*?{% endblock %}\n', (HERE / 'overrides/main.html').read_text(),
                         re.S).group(0)
        page.write_text(text + ours)
    style = tree / 'app/site/assets/site.css'
    text = style.read_text()
    if '/* Versions' not in text:
        ours = re.search(r'\n/\* Versions.*', (HERE / 'assets/site.css').read_text(), re.S).group(0)
        style.write_text(text + ours)


def packages(tree: Path, cache: Path) -> Path:
    """A folder holding the tree's site requirements, shared by equal files."""
    requirements = tree / 'app/site/requirements.txt'
    target = cache / hashlib.sha256(requirements.read_bytes()).hexdigest()[:16]
    if not target.is_dir():
        # pip where Python has it, as on the host; uv otherwise
        pip = ([sys.executable, '-m', 'pip', 'install'] if importlib.util.find_spec('pip')
               else ['uv', 'pip', 'install', '--python', sys.executable] if shutil.which('uv') else None)
        if pip is None:
            raise SystemExit('Neither pip nor uv is available to install the site requirements.')
        partial = target.with_name(target.name + '.partial')
        shutil.rmtree(partial, ignore_errors=True)
        subprocess.run([*pip, '--quiet', '--target', str(partial), '-r', str(requirements)], check=True)
        partial.rename(target)
    return target


def build(tree: Path, url: str, out: Path, cache: Path) -> None:
    env = {**os.environ, 'PYTHONPATH': str(packages(tree, cache))}
    subprocess.run([sys.executable, 'app/site/build.py', '--output', str(out), '--site-url', url],
                   cwd=tree, env=env, check=True)
    subprocess.run([sys.executable, 'app/site/check.py', str(out), '--site-url', url],
                   cwd=tree, env=env, check=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--site-url', default=os.environ.get('SITE_URL', 'http://localhost/'))
    parser.add_argument('--output', type=Path, default=HERE / 'deploy')
    parser.add_argument('--cache', type=Path, default=HERE / '.packages')
    args = parser.parse_args()
    site_url = args.site_url.rstrip('/') + '/'
    path = re.sub(r'^[a-z]+://[^/]+', '', site_url).strip('/')
    tags = subprocess.run(['git', 'tag', '--list', 'v*'], cwd=ROOT, check=True,
                          capture_output=True, text=True).stdout.split()
    found = releases(tags)
    if not found:
        raise SystemExit('No release tag: fetch the tags (git fetch --tags origin), then build again.')
    shutil.rmtree(args.output, ignore_errors=True)
    docs = args.output / path
    build(ROOT, site_url + 'main/', docs / 'main', args.cache)
    with tempfile.TemporaryDirectory(prefix='nullius-release-') as temp:
        for version, tag in found:
            tree = Path(temp) / tag
            tree.mkdir()
            archive = subprocess.run(['git', 'archive', tag], cwd=ROOT, check=True, capture_output=True).stdout
            subprocess.run(['tar', '-x', '-C', str(tree)], input=archive, check=True)
            prepare(tree)
            build(tree, f'{site_url}{version}/', docs / version, args.cache)
    latest = found[0][0]
    (docs / 'versions.json').write_text(json.dumps(versions_json([v for v, _ in found]), indent=1) + '\n')
    shutil.copy2(docs / latest / '404.html', docs / '404.html')
    (args.output / '_redirects').write_text(redirects(path, latest, pages(docs / latest)))
    print(f'Laid out main and {", ".join(f"Release {v}" for v, _ in found)} in {docs}')


if __name__ == '__main__':
    main()
