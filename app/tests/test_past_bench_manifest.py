"""A selection preserves episode state boundaries and rejects broken anchors."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

try:
    import yaml  # noqa: F401  (the manifest's own dependency, installed with it)
except ImportError:
    yaml = None

PATH = Path(__file__).resolve().parents[1] / 'nullius/catalogue/benchmarks/past-bench/manifest.py'
if yaml:
    spec = importlib.util.spec_from_file_location('past_manifest_under_test', PATH)
    manifest = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(manifest)


@unittest.skipUnless(yaml, "the manifest's environment has PyYAML")
class Manifest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.path = self.root / 'configs/self_evolve_v2/f_only.yaml'
        self.path.parent.mkdir(parents=True)
        self.entries = []
        for name, bucket, mode in [('learn', 'learn', 'continue'), ('near', 'evaluation', 'from_anchor'),
                                   ('far', 'evaluation', 'from_anchor'), ('control', 'control', 'fresh')]:
            task = self.root / 'tasks' / name / 'task.yaml'
            task.parent.mkdir(parents=True)
            task.write_text(yaml.safe_dump({'task_id': name, 'tools': [],
                                            'judge_rubric': 'SECRET-RUBRIC'}))
            self.entries.append({'task': '../../tasks/' + name, 'family_id': 'F', 'label': name,
                'stage': name, 'bucket': bucket, 'history_mode': mode,
                'history_save_anchor': 'post_learn' if name == 'learn' else '',
                'history_load_anchor': 'post_learn' if mode == 'from_anchor' else '',
                'requires_fresh_session': name != 'learn'})

    def read(self):
        self.path.write_text(yaml.safe_dump({'episodes': self.entries}))
        return manifest.family_records(self.root)['F']['episodes']

    def test_near_and_far_restore_the_same_learned_anchor_in_published_order(self):
        rows = self.read()
        self.assertEqual([r['label'] for r in rows], ['learn', 'near', 'far', 'control'])
        self.assertEqual([r['load_anchor'] for r in rows[1:3]], ['post_learn', 'post_learn'])
        self.assertEqual(rows[-1]['history_mode'], 'fresh')
        self.assertTrue(rows[1]['fresh_session'])
        self.assertEqual((rows[0]['timeout_seconds'], rows[0]['max_turns']), (300, 20))

    def test_missing_anchor_and_duplicate_episode_are_refused(self):
        self.entries[0]['history_save_anchor'] = ''
        with self.assertRaisesRegex(ValueError, 'missing history anchor'):
            self.read()
        self.entries[0]['history_save_anchor'] = 'post_learn'
        self.entries[1]['label'] = 'learn'
        with self.assertRaisesRegex(ValueError, 'duplicate episode'):
            self.read()

    def test_a_task_outside_the_checkout_cannot_enter_the_selection(self):
        self.entries[0]['task'] = '../../..'
        with self.assertRaisesRegex(ValueError, 'leaves the pinned upstream'):
            self.read()

    def test_changing_fixture_content_changes_the_fingerprint(self):
        fixture = self.root / 'tasks/learn/fixture.json'
        fixture.write_text('{}')
        before = self.read()[0]['files_sha256']
        fixture.write_text('{"changed": true}')
        after = self.read()[0]['files_sha256']
        self.assertNotEqual(before, after)

    def test_public_selection_never_copies_the_judge_rubric(self):
        self.assertNotIn('SECRET-RUBRIC', json.dumps(self.read()))

    def test_contract_pins_revision_split_models_limits_and_image(self):
        (self.root / 'config.yaml').write_text(yaml.safe_dump(
            {'judge': {'model_id': 'Judge-Under-Test', 'base_url': 'http://judge.invalid/v1'}}))
        standard = {'upstream': {'repository': 'https://example.invalid/past',
                                 'tested_date': '2026-11-23'},
                    'score': {'judge': {'model': 'MiniMax-M2.7'}},
                    'limits': {'turn_seconds': 900, 'turns': 32}}
        records = [{'family': 'F', 'episodes': [
            {'label': 'learn', 'bucket': 'learn', 'timeout_seconds': 300, 'max_turns': 20},
            {'label': 'near', 'bucket': 'evaluation', 'timeout_seconds': 300, 'max_turns': 25}]}]
        pin = 'f8223517ae7491e776b69793d9f11e9d074ab42e'
        got = manifest.contract(standard, self.root, pin, 'smoke', ['F'], records)
        self.assertEqual(got['data']['revision'], pin)
        self.assertEqual(got['data']['split']['name'], 'smoke')
        self.assertEqual(got['data']['split']['buckets'], {'evaluation': 1, 'learn': 1})
        self.assertIsNone(got['models']['agent']['model_id'])
        self.assertEqual(got['models']['judge']['model_id'], 'Judge-Under-Test')
        self.assertEqual(got['execution']['per_case_timeout_seconds']['near'], 300)
        self.assertEqual(got['execution']['per_case_max_turns']['near'], 25)
        self.assertEqual(got['execution']['publisher_limits']['turns'], 32)
        image = got['images']['required'][0]
        self.assertEqual(image['ref'], 'nullius-past-bench-sandbox:' + pin[:12])
        self.assertIsNone(image['digest'])
        self.assertEqual(got['images']['inspection_status'], 'NOT_RUN')

    def smoke_records(self):
        family = manifest.SMOKE
        episodes = [
            {'label': label, 'bucket': bucket, 'episode_dir': directory,
             'timeout_seconds': 300, 'max_turns': 20}
            for label, bucket, directory in [
                ('learn', 'learn', 'learn_a'),
                ('near', 'evaluation', 'eval_near'),
                ('far', 'evaluation', 'eval_far'),
                ('control', 'control', 'control_no_persistence'),
            ]]
        return {family: {'family': family, 'episodes': episodes}}

    def test_isolated_keeps_only_evaluation_episodes_and_iso_units(self):
        all_records = self.smoke_records()
        chosen, records = manifest.selection(all_records, 'isolated')
        self.assertEqual(chosen, [manifest.SMOKE])
        self.assertEqual([e['label'] for e in records[0]['episodes']], ['near', 'far'])
        standard = {'score': {'judge': {'model': 'MiniMax-M2.7'}}, 'limits': {}}
        got = manifest.contract(standard, self.root, 'f' * 40, 'isolated', chosen, records)
        self.assertEqual(got['data']['split']['units'],
                         [f'{manifest.SMOKE}.iso.eval_near', f'{manifest.SMOKE}.iso.eval_far'])
        self.assertEqual(got['data']['split']['buckets'], {'evaluation': 2})

    def test_nop_keeps_the_whole_family_and_nop_unit(self):
        all_records = self.smoke_records()
        chosen, records = manifest.selection(all_records, 'nop')
        self.assertEqual(len(records[0]['episodes']), 4)
        standard = {'score': {'judge': {'model': 'MiniMax-M2.7'}}, 'limits': {}}
        got = manifest.contract(standard, self.root, 'f' * 40, 'nop', chosen, records)
        self.assertEqual(got['data']['split']['units'], [f'{manifest.SMOKE}.nop'])
        self.assertEqual(got['data']['split']['buckets'],
                         {'control': 1, 'evaluation': 2, 'learn': 1})


if __name__ == '__main__':
    unittest.main()
