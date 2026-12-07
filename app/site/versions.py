"""Lay out the documentation of main beside each release's, built once.

A release is a minor version, built from its newest patch tag ("Release 0.3"
from v0.3.1); release candidates are left out. `release TAG` builds one with
its own tree's build.py, check.py and requirements.txt into the folder of the
built releases (the docs-releases branch), never replacing a newer patch.
`site` builds main only and lays it out beside those releases, moved to the
site's address when they were built for another. The newest
release is the default: the docs root and the unversioned page addresses of
earlier sites redirect to it. A tree from before the version picker gets its
configuration from this one.
"""
from __future__ import annotations

import argparse
import gzip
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


def minor(tag: str) -> str:
    match = TAG.match(tag)
    if not match:
        raise SystemExit(f'{tag} is not a release tag (vMAJOR.MINOR.PATCH).')
    return '.'.join(match.groups()[:2])


def release(tag: str, site_url: str, into: Path, cache: Path) -> None:
    """Build one release into its minor version's folder, recording its tag and address."""
    version = minor(tag)
    record = into / 'releases.json'
    built = json.loads(record.read_text()) if record.is_file() else {}
    if version in built and releases([built[version]['tag'], tag])[0][1] != tag:
        raise SystemExit(f'Release {version} already holds {built[version]["tag"]}, newer than {tag}.')
    with tempfile.TemporaryDirectory(prefix='nullius-release-') as temp:
        tree = Path(temp)
        archive = subprocess.run(['git', 'archive', tag], cwd=ROOT, check=True, capture_output=True).stdout
        subprocess.run(['tar', '-x', '-C', str(tree)], input=archive, check=True)
        prepare(tree)
        shutil.rmtree(into / version, ignore_errors=True)
        build(tree, f'{site_url}{version}/', into / version, cache)
    built[version] = {'tag': tag, 'url': f'{site_url}{version}/'}
    record.write_text(json.dumps(dict(sorted(built.items())), indent=1) + '\n')
    print(f'Built Release {version} from {tag} in {into / version}')


def relocate(site: Path, old: str, new: str) -> None:
    """Move a built site from one address to another: its absolute URLs and paths."""
    if old == new:
        return
    path = lambda url: '/' + re.sub(r'^[a-z]+://[^/]+', '', url).lstrip('/')
    swaps = {old: new, path(old): path(new)}
    pattern = re.compile('|'.join(re.escape(k) for k in sorted(swaps, key=len, reverse=True)))
    for file in site.rglob('*'):
        if file.suffix in ('.html', '.xml', '.json', '.js', '.css', '.txt'):
            text = file.read_text()
            moved = pattern.sub(lambda m: swaps[m.group(0)], text)
            if moved != text:
                file.write_text(moved)
    sitemap = site / 'sitemap.xml'
    if sitemap.is_file():
        (site / 'sitemap.xml.gz').write_bytes(gzip.compress(sitemap.read_bytes(), mtime=0))


def site(site_url: str, output: Path, built: Path, cache: Path) -> None:
    """Build main and lay it out beside the built releases, under the URL's path."""
    record = built / 'releases.json'
    built_for = json.loads(record.read_text()) if record.is_file() else {}
    found = releases([entry['tag'] for entry in built_for.values()])
    if not found:
        raise SystemExit(f'No built release in {built}: fetch the docs-releases branch (app/site/README.md).')
    path = re.sub(r'^[a-z]+://[^/]+', '', site_url).strip('/')
    shutil.rmtree(output, ignore_errors=True)
    docs = output / path
    build(ROOT, site_url + 'main/', docs / 'main', cache)
    for version, _ in found:
        shutil.copytree(built / version, docs / version)
        relocate(docs / version, built_for[version]['url'], f'{site_url}{version}/')
        subprocess.run([sys.executable, str(HERE / 'check.py'), str(docs / version),
                        '--site-url', f'{site_url}{version}/'], check=True)
    latest = found[0][0]
    (docs / 'versions.json').write_text(json.dumps(versions_json([v for v, _ in found]), indent=1) + '\n')
    shutil.copy2(docs / latest / '404.html', docs / '404.html')
    (output / '_redirects').write_text(redirects(path, latest, pages(docs / latest)))
    print(f'Laid out main and {", ".join(f"Release {v}" for v, _ in found)} in {docs}')


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--site-url', default=os.environ.get('SITE_URL', 'http://localhost/'))
    parser.add_argument('--cache', type=Path, default=HERE / '.packages', help='installed site requirements')
    commands = parser.add_subparsers(dest='command', required=True)
    one = commands.add_parser('release', help='build one release into the folder of built releases')
    one.add_argument('tag')
    one.add_argument('--into', type=Path, required=True, help='the built releases (a docs-releases checkout)')
    whole = commands.add_parser('site', help='build main and lay it out beside the built releases')
    whole.add_argument('--releases', type=Path, required=True, help='the built releases')
    whole.add_argument('--output', type=Path, default=HERE / 'deploy')
    args = parser.parse_args()
    site_url = args.site_url.rstrip('/') + '/'
    if args.command == 'release':
        release(args.tag, site_url, args.into.resolve(), args.cache.resolve())
    else:
        site(site_url, args.output.resolve(), args.releases.resolve(), args.cache.resolve())


if __name__ == '__main__':
    main()
