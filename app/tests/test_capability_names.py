"""A vocabulary change must not lose user entries or their existing proofs."""
import copy
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from nullius.standard import cli
from nullius.catalogue import storage
from nullius.standard.contract import definitions, match, names, ports, proofs
from nullius.standard.runner import payload
from .test_standard_definitions import BENCH, MODULE


class Compatibility(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.user = self.root / 'user'
        self.bundle = self.root / 'bundle'
        self.enterContext(patch.dict(os.environ, {'NULLIUS_HOME': str(self.root / 'profile'),
                                                 'NULLIUS_CATALOGUE': str(self.user)}))
        self.enterContext(patch.object(definitions, 'CATALOGUE', str(self.bundle)))

    def write(self, base, group, name, value):
        folder = base / group / value['key']
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(json.dumps(value))
        return folder

    def legacy(self):
        value = copy.deepcopy(MODULE)
        value['schema'] = 'nullius.feature/v1'
        value['start']['command'][-1] = '{here}/feature.py'
        value['offers'] = ['feature.memory/v1']
        value['proven'] = {'feature.memory/v1': value['proven']['cap.memory/v1']}
        folder = self.write(self.user, 'features', 'feature.json', value)
        (folder / 'feature.py').write_text('print("unchanged wrapper")\n')
        return folder, value

    def test_old_entry_and_proof_are_read_without_rewriting_files(self):
        folder, old = self.legacy()
        before = (folder / 'feature.json').read_bytes()
        got = definitions.get('module', 'mem')
        self.assertEqual(got['_kind'], 'module')
        self.assertEqual(got['offers'], ['cap.memory/v1'])
        self.assertEqual(got['proven']['cap.memory/v1'], old['proven']['feature.memory/v1'])
        self.assertEqual(got['start']['command'][-1], '{here}/feature.py')
        self.assertEqual(definitions.get('feature', 'mem'), got)
        self.assertEqual(definitions.get('capability', 'mem'), got)
        self.assertEqual((folder / 'feature.json').read_bytes(), before)
        bench = dict(BENCH, family='feature', needs=['feature.memory/v1'])
        self.write(self.user, 'benchmarks', 'standard.json', bench)
        self.assertEqual(match.fit(definitions.get('benchmark', 'toy'), got), [])
        definitions.save(got)
        self.assertIsNotNone(definitions.get('module', 'mem'))
        self.assertEqual((folder / 'feature.py').read_text(), 'print("unchanged wrapper")\n')

    def test_user_legacy_folder_overrides_bundle_but_canonical_user_folder_wins(self):
        self.write(self.bundle, 'modules', 'capability.json', MODULE)
        folder, _ = self.legacy()
        self.assertEqual(definitions.get('module', 'mem')['_here'], str(folder))
        earlier = self.write(self.user, 'capabilities', 'capability.json', dict(MODULE, label='Earlier'))
        self.assertEqual(definitions.get('module', 'mem')['_here'], str(earlier))
        canonical = self.write(self.user, 'modules', 'capability.json', dict(MODULE, label='New'))
        self.assertEqual(definitions.get('module', 'mem')['label'], 'New')
        (canonical / 'capability.json').unlink()
        self.assertIsNone(definitions.get('module', 'mem'))
        self.assertTrue(definitions.load('module')[1])

    def test_a_capabilities_entry_its_proofs_and_its_benchmark_are_read_and_proved_in_place(self):
        value = dict({k: v for k, v in MODULE.items() if k not in proofs.FIELDS}, upstream={'version': '1', 'license': 'unknown'})
        folder = self.write(self.user, 'capabilities', 'capability.json', value)
        evidence = {'schema': proofs.SCHEMA, 'kind': 'capability', 'key': 'mem',
                    'versions': {'1': {'offers': MODULE['offers'], 'proven': MODULE['proven']}}}
        (folder / proofs.FILE).write_text(json.dumps(evidence))
        before = (folder / 'capability.json').read_bytes()
        got = definitions.get('capability', 'mem')
        self.assertEqual((got['_kind'], got['_here'], got['proven']), ('module', str(folder), MODULE['proven']))
        self.write(self.user, 'benchmarks', 'standard.json', dict(BENCH, family='capability', needs=['cap.memory/v1'], upstream={'version': '1', 'license': 'unknown'}))
        bench = definitions.get('benchmark', 'toy')
        self.assertEqual((bench['family'], match.fit(bench, got)), ('module', []))
        definitions.save(got)
        self.assertEqual(json.loads((folder / proofs.FILE).read_text())['kind'], 'capability')      # as an earlier Nullius reads it
        self.assertEqual((folder / 'capability.json').read_bytes(), before)
        self.assertFalse((self.user / 'modules').exists())
        with redirect_stdout(io.StringIO()):
            cli.main(['new', 'version', 'mem', '2'])
            cli.main(['new', 'version', 'toy', '2'])
        self.assertIn('2', json.loads((folder / 'capability.json').read_text())['versions'])      # edited where it is
        self.assertFalse((self.user / 'modules').exists())
        self.assertEqual(json.loads((self.user / 'benchmarks' / 'toy' / 'standard.json').read_text())['family'], 'capability')
        self.write(self.bundle, 'modules', 'capability.json', MODULE)
        storage.use_bundled('modules', 'mem', str(self.bundle))
        self.assertEqual(definitions.get('module', 'mem')['_here'], str(self.bundle / 'modules' / 'mem'))

    def test_cli_new_module_and_legacy_aliases_create_canonical_definitions(self):
        for word, key in [('module', 'new-memory'), ('capability', 'earlier-spelling'), ('feature', 'old-spelling')]:
            with redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(['new', word, key]), 0)
                self.assertEqual(cli.main(['new', 'benchmark', 'for-' + key, '--family', word, '--port', 'cap.memory/v1']), 0)
            self.assertEqual(json.loads((self.user / 'benchmarks' / ('for-' + key) / 'standard.json').read_text())['family'], 'capability')
            folder = self.user / 'modules' / key
            self.assertTrue((folder / 'capability.json').is_file())
            self.assertTrue((folder / 'capability.py').is_file())
        self.assertEqual(ports.family('cap.memory/v1'), 'module')
        self.legacy()
        with redirect_stderr(io.StringIO()) as err, redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(['new', 'module', 'mem']), 2)
        self.assertIn('feature.json exists already', err.getvalue())
        self.assertEqual(names.port('feature.memory/v1'), 'cap.memory/v1')
        self.assertIsNotNone(definitions.kit('feature.memory/v1'))

    def test_snapshot_carries_legacy_wrapper_and_definition(self):
        self.legacy()
        _, snapshot = payload.build(str(self.root / 'cache'), catalogue=str(self.user))
        root = Path(snapshot) / 'app' / 'nullius' / 'catalogue'
        got = definitions.get('module', 'mem', root=str(root))
        self.assertIsNotNone(got)
        self.assertEqual(got['offers'], ['cap.memory/v1'])
        self.assertTrue((Path(got['_here']) / 'feature.py').is_file())
        earlier = self.write(self.user, 'capabilities', 'capability.json', dict(MODULE, key='earlier'))
        (earlier / 'capability.py').write_text('print("unchanged wrapper")\n')
        _, snapshot = payload.build(str(self.root / 'cache2'), catalogue=str(self.user))
        got = definitions.get('module', 'earlier', root=str(Path(snapshot) / 'app' / 'nullius' / 'catalogue'))
        self.assertTrue((Path(got['_here']) / 'capability.py').is_file())

    def test_snapshot_leaves_out_code_no_definition_names_in_an_earlier_package_folder(self):
        package = self.root / 'package'
        for name in ('__init__.py', 'standard/cli.py', 'catalogue/capabilities/mem/capability.py', 'catalogue/capabilities/mem/unlisted_notes.py'):
            (package / name).parent.mkdir(parents=True, exist_ok=True)
            (package / name).write_text('')
        (package / 'catalogue/capabilities/mem/capability.json').write_text(json.dumps(MODULE))
        _, snapshot = payload.build(str(self.root / 'cache3'), package=str(package), catalogue=str(self.root / 'none'))
        carried = sorted(p.relative_to(snapshot).as_posix() for p in Path(snapshot).rglob('*.py') if 'catalogue' in p.parts)
        self.assertEqual(carried, ['app/nullius/catalogue/modules/mem/capability.py'])

    def test_versioned_proofs_and_options_are_preserved(self):
        value = {'schema': 'nullius.feature/v1', 'versions': {'1': {'proven': {'feature.memory/v1': {'passed': '3/3'}}}},
                 'options': {'flavour': {'default': 'feature'}}}
        got = names.definition(value)
        self.assertIn('cap.memory/v1', got['versions']['1']['proven'])
        self.assertEqual(got['options'], value['options'])


class Backend(unittest.TestCase):
    """``docker``, the container backend's earlier name, is read as ``container``."""

    def test_docker_reads_as_container_and_other_values_are_kept(self):
        self.assertEqual([names.backend(v) for v in ("docker", "container", "local", "vm", None)],
                         ["container", "container", "local", "vm", None])

    def test_the_cli_takes_either_name_and_refuses_another(self):
        seen = []
        with patch.object(cli, "cmd_run", side_effect=lambda a: seen.append(a.backend)), \
             patch.object(cli, "_exit_on_term"), patch.object(cli.progress, "ECHO"):
            for value in ("container", "docker"):
                cli.main(["run", "fakebench", "fake", "--from-run", "--backend", value])
            with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
                cli.main(["run", "fakebench", "fake", "--from-run", "--backend", "vm"])
        self.assertEqual(seen, ["container", "container"])
