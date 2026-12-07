"""The website publishes existing sources and works under a project URL prefix."""
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SITE = Path(__file__).resolve().parents[1] / 'site'


def module(name):
    spec = importlib.util.spec_from_file_location('website_' + name, SITE / (name + '.py'))
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


class Website(unittest.TestCase):
    def test_staging_preserves_authored_docs(self):
        build = module('build')
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / 'content'
            build.stage(out)
            for original in (build.ROOT / 'docs').rglob('*'):
                if original.is_file():
                    self.assertEqual(original.read_bytes(),
                                     (out / original.relative_to(build.ROOT / 'docs')).read_bytes())
            self.assertFalse((out / 'index.md').exists())   # the README is the front page
            start = (out / 'getting-started.md').read_text()
            self.assertIn('uv run --no-project --with-requirements app/requirements.txt app/app.py', start)
            self.assertIn('off by default', start)
            self.assertFalse((out / 'assets/fonts/README.md').exists())
            self.assertTrue((out / 'assets/fonts/dmsans-OFL.txt').exists())
            self.assertEqual((out / 'assets/LICENSE').read_bytes(), (build.ROOT / 'LICENSE').read_bytes())
            self.assertTrue((out / 'assets/brand/favicon.svg').is_file())
            self.assertTrue((out / 'assets/fonts/DMSans-Regular.woff2').is_file())

    def test_links_and_search_work_at_root_and_under_a_prefix(self):
        check = module('check').check
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'docs').mkdir()
            (root / 'search').mkdir()
            (root / 'index.html').write_text('<a href="docs/#section">Docs</a>')
            (root / 'docs/index.html').write_text('<h1 id="section">Docs</h1><a href="../">Home</a>')
            index = root / 'search/search_index.json'
            index.write_text(json.dumps({'docs': [{'location': 'docs/#section'}]}))
            for base in ('https://example.com/', 'https://example.com/nullius/'):
                self.assertEqual(check(root, base), [])
            (root / 'docs/index.html').write_text('<img src="missing.png"><a href="/#section">Wrong root</a>')
            errors = check(root, 'https://example.com/nullius/')
            self.assertTrue(any('missing target: missing.png' in e for e in errors))
            self.assertTrue(any('missing anchor: docs/#section' in e for e in errors))
            self.assertTrue(any('link escapes site base' in e for e in errors))

    def test_declared_landing_page_can_leave_the_docs_prefix(self):
        check = module('check').check
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'search').mkdir()
            (root / 'search/search_index.json').write_text(json.dumps({'docs': [{'location': ''}]}))
            (root / 'index.html').write_text(
                '<link rel="home" href="https://example.com/nullius/">'
                '<a href="https://example.com/nullius/">Home</a>'
                '<a href="https://example.com/unexpected/">Wrong</a>')
            self.assertEqual(check(root, 'https://example.com/nullius/docs/'),
                             ['index.html: link escapes site base: https://example.com/unexpected/'])

    def test_edit_links_target_original_sources(self):
        from types import SimpleNamespace
        hook = module('hooks').on_page_context
        for generated, original in [('README.md', 'docs/README.md'),
                                     ('getting-started.md', 'docs/getting-started.md'),
                                     ('cli/run.md', 'docs/cli/run.md')]:
            page = SimpleNamespace(file=SimpleNamespace(src_uri=generated))
            hook({}, page, {'repo_url': 'https://github.com/thinkflowlab/nullius'}, None)
            self.assertEqual(page.edit_url, 'https://github.com/thinkflowlab/nullius/edit/main/' + original)

    def test_figures_are_what_the_script_draws(self):
        diagrams = module('diagrams')
        self.assertEqual(diagrams.stale(), [])
        for slug, svg in diagrams.render().items():
            self.assertIn(f'aria-labelledby="{slug}-title {slug}-desc"', svg)
            self.assertIn(f'<title id="{slug}-title">', svg)

    def test_figures_are_inlined_so_they_follow_the_scheme(self):
        from types import SimpleNamespace
        hook = module('hooks').on_page_content
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'diagrams').mkdir(parents=True)
            (root / 'diagrams/flow.svg').write_text('<svg class="dg"><title id="flow-title">Flow</title></svg>\n')
            page = SimpleNamespace(file=SimpleNamespace(abs_src_path=str(root / 'settings/page.md'), src_uri='settings/page.md'))
            html = hook('<h1>Page</h1><p><img alt="Flow" src="../diagrams/flow.svg" /></p><p>after</p>',
                        page, {'docs_dir': str(root)}, None)
            self.assertEqual(html, '<h1>Page</h1><figure class="diagram"><svg class="dg">'
                                   '<title id="flow-title">Flow</title></svg></figure><p>after</p>')

    def test_the_nav_lists_every_page_and_only_pages_that_exist(self):
        # The build is strict: an omitted page or a missing target aborts it on the host.
        import re
        nav = (SITE / 'mkdocs.yml').read_text().split('\nnav:\n', 1)[1]
        listed = re.findall(r'^\s*-\s+(?:[^\n]*?:\s+)?([\w./-]+\.md)\s*$', nav, re.MULTILINE)
        docs = SITE.parents[1] / 'docs'
        config = module('hooks').on_config({'docs_dir': str(docs), 'nav': listed})

        def pages(item):
            if isinstance(item, dict):
                return [p for v in item.values() for p in pages(v)]
            if isinstance(item, list):
                return [p for v in item for p in pages(v)]
            return [item]

        listed = set(pages(config['nav']))
        authored = {p.relative_to(docs).as_posix() for p in docs.rglob('*.md')}
        self.assertEqual(sorted(authored - listed), [], 'pages missing from the nav in app/site/mkdocs.yml')
        self.assertEqual(sorted(listed - authored), [], 'nav entries without a page under docs/')

    def test_each_modules_page_keeps_its_earlier_capabilities_address(self):
        with tempfile.TemporaryDirectory() as directory:
            site = Path(directory)
            for page in ('modules/supported', 'modules/supported/mem0', 'modules/add-manually', 'modules/add-with-assistant'):
                (site / page).mkdir(parents=True)
                (site / page / 'index.html').write_text('<h1>page</h1>')
            module('hooks').on_post_build({'site_dir': str(site)})
            for page, to in (('supported', '../../modules/supported/'), ('supported/mem0', '../../../modules/supported/mem0/'),
                             ('add-manually', '../../modules/add-manually/'), ('add-with-assistant', '../../modules/add-with-assistant/')):
                old = site / 'capabilities' / page / 'index.html'
                self.assertIn(f'content="0; url={to}"', old.read_text())
                self.assertTrue((old.parent / to / 'index.html').is_file())
            # with scripts, the query and section come along, a renamed section under its new id
            if not shutil.which('node'):
                self.skipTest('Node is required to run the redirect')
            for page, search, hash, to in (
                    ('supported/mem0', '?tag=a%2Bb&tag=two+words', '#versions',
                     '../../../modules/supported/mem0/?tag=a%2Bb&tag=two+words#versions'),
                    ('supported', '', '#available-capabilities', '../../modules/supported/#available-modules'),
                    ('supported', '', '#available%2Dcapabilities', '../../modules/supported/#available-modules'),
                    ('supported', '', '#%E0%A4%A', '../../modules/supported/#%E0%A4%A')):
                script = (site / 'capabilities' / page / 'index.html').read_text().split('<script>')[1].split('</script>')[0]
                went = subprocess.run(['node', '-e', 'const l={search:process.argv[1],hash:process.argv[2],replace(u){console.log(u)}};'
                                       'new Function("location",process.argv[3])(l)', search, hash, script],
                                      capture_output=True, text=True, check=True).stdout.strip()
                self.assertEqual(went, to)

    def test_a_folder_of_generated_pages_is_a_section_under_its_readme(self):
        hook = module('hooks').on_config
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'docs/things/supported').mkdir(parents=True)
            (root / 'docs/things/supported/README.md').write_text('# Supported things\n')
            (root / 'docs/things/supported/zeta.md').write_text('<!-- generated by x -->\n\n# Zeta\n')
            (root / 'docs/things/supported/tau.md').write_text('<!-- generated by x -->\n\n# τ³-thing\n')
            (root / 'docs/settings').mkdir()
            (root / 'docs/settings/README.md').write_text('# Overview\n')
            (root / 'docs/settings/keys.md').write_text('# Keys\n')           # written by hand: listed by hand
            nav = [{'Things': [{'Supported things': 'docs/things/supported/README.md'}, {'Add': 'docs/things/add.md'}]},
                   {'Settings': [{'Overview': 'docs/settings/README.md'}, {'Keys': 'docs/settings/keys.md'}]}]
            config = hook({'docs_dir': str(root), 'nav': nav})
            self.assertEqual(config['nav'][0], {'Things': [{'Supported things': ['docs/things/supported/README.md',
                                                            {'τ³-thing': 'docs/things/supported/tau.md'}, {'Zeta': 'docs/things/supported/zeta.md'}]},
                                                           {'Add': 'docs/things/add.md'}]})
            self.assertEqual(config['nav'][1], nav[1])

    def test_a_raw_link_to_a_sibling_page_is_rewritten_as_markdown_s_would_be(self):
        from types import SimpleNamespace
        hook = module('hooks').on_page_content
        with tempfile.TemporaryDirectory() as directory:
            config = {'docs_dir': directory}
            index = SimpleNamespace(file=SimpleNamespace(abs_src_path=directory + '/docs/x/README.md', src_uri='docs/x/README.md'))
            page = SimpleNamespace(file=SimpleNamespace(abs_src_path=directory + '/docs/x/a.md', src_uri='docs/x/a.md'))
            self.assertEqual(hook('<a href="gsm8k.md">G</a> <a href="https://e.com/x.md">E</a>', index, config, None),
                             '<a href="gsm8k/">G</a> <a href="https://e.com/x.md">E</a>')
            self.assertEqual(hook('<a href="gsm8k.md">G</a>', page, config, None), '<a href="../gsm8k/">G</a>')
            self.assertEqual(hook('<a href="../../b/supported/gsm8k.md">G</a>', index, config, None), '<a href="../../b/supported/gsm8k/">G</a>')
            self.assertEqual(hook('<a href="../../b/supported/gsm8k.md">G</a>', page, config, None), '<a href="../../../b/supported/gsm8k/">G</a>')

    def test_each_minor_release_is_one_version_and_the_newest_is_the_default(self):
        versions = module('versions')
        found = versions.releases(['v0.1.0', 'v0.1.1', 'v0.2.0rc1', 'v0.2.0', 'v0.10.0', 'v0.9.3', 'nightly'])
        self.assertEqual(found, [('0.10', 'v0.10.0'), ('0.9', 'v0.9.3'), ('0.2', 'v0.2.0'), ('0.1', 'v0.1.1')])
        listed = versions.versions_json(['0.10', '0.9'])
        self.assertEqual([(v['title'], v['aliases']) for v in listed],
                         [('main', []), ('Release 0.10', ['latest']), ('Release 0.9', [])])
        self.assertEqual(versions.redirects('nullius/docs', '0.10', ['concepts/']).splitlines(),
                         ['/ /nullius/docs/ 302', '/nullius/docs/ /nullius/docs/0.10/ 302',
                          '/nullius/docs/concepts/ /nullius/docs/0.10/concepts/ 302'])
        self.assertEqual(versions.redirects('', '0.10', []).splitlines(), ['/ /0.10/ 302'])

    def test_a_release_from_before_the_picker_gets_it_and_builds_leniently(self):
        versions = module('versions')
        with tempfile.TemporaryDirectory() as directory:
            tree = Path(directory)
            (tree / 'app/site/overrides').mkdir(parents=True)
            (tree / 'app/site/assets').mkdir()
            (tree / 'app/site/mkdocs.yml').write_text('strict: true\nextra:\n  generator: false\nnav: []\n')
            (tree / 'app/site/overrides/main.html').write_text('{% extends "base.html" %}\n')
            (tree / 'app/site/assets/site.css').write_text('a { color: red; }\n')
            for _ in range(2):   # and only once
                versions.prepare(tree)
            config = (tree / 'app/site/mkdocs.yml').read_text()
            self.assertTrue(config.startswith('strict: false\nextra:\n  version:\n    provider: mike\n    default: latest\n'))
            self.assertEqual((tree / 'app/site/overrides/main.html').read_text().count('{% block outdated %}'), 1)
            self.assertEqual((tree / 'app/site/assets/site.css').read_text().count('/* Versions'), 1)

    def test_a_built_release_moves_to_another_address_once(self):
        versions = module('versions')
        with tempfile.TemporaryDirectory() as directory:
            site = Path(directory)
            (site / '404.html').write_text('<a href="https://a.org/docs/0.3/x/">x</a><link href="/docs/0.3/s.css">')
            (site / 'sitemap.xml').write_text('<loc>https://a.org/docs/0.3/</loc>')
            versions.relocate(site, 'https://a.org/docs/0.3/', 'https://b.org/nullius/docs/0.3/')
            self.assertEqual((site / '404.html').read_text(),
                             '<a href="https://b.org/nullius/docs/0.3/x/">x</a><link href="/nullius/docs/0.3/s.css">')
            import gzip
            self.assertEqual(gzip.decompress((site / 'sitemap.xml.gz').read_bytes()),
                             b'<loc>https://b.org/nullius/docs/0.3/</loc>')
