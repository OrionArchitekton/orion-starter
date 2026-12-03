"""Distribution checks operate on the complete versioned profile."""
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]


class PackagingTests(unittest.TestCase):
    def test_readme_walkthrough_reads_only_through_the_leased_endpoint(self):
        readme = (ROOT / 'README.md').read_text()
        batch = [line for line in readme.splitlines() if line.startswith('agent-browser ') and ' batch ' in line]
        self.assertEqual(len(batch), 1)
        self.assertIn('--cdp "$DEMO_ENDPOINT"', batch[0], 'a respawned client must reattach to the lease')
        record = next(b for b in re.findall(r"<<'PY'\n(.*?)\nPY", readme, re.S) if 'starter-walkthrough' in b)
        connect = [line for line in readme.splitlines() if line.startswith('agent-browser ') and ' connect ' in line]
        self.assertEqual(len(connect), 1)
        self.assertIn('> "$DEMO_ROOT/connect.json"', connect[0], 'the record step needs the lease launch hash')
        lease_hash, local_hash = 1311768467294899695, 8526465839113454081
        good = {'launched': False, 'reused': True, 'effectiveLaunch': {'launchHash': lease_hash}}
        reattached = {'launched': True, 'reused': False, 'effectiveLaunch': {'launchHash': lease_hash}}
        local = {'launched': True, 'reused': False, 'effectiveLaunch': {'launchHash': local_hash}}
        def items(*lifecycles):
            values = [{'title': 'Example Domain', 'url': 'https://example.com/'},
                      {'title': 'Example Domain'}, {'url': 'https://example.com/'}]
            commands = [['open', 'https://example.com/'], ['get', 'title'], ['get', 'url']]
            out = []
            for command, value, lifecycle in zip(commands, values, lifecycles):
                result = dict(value)
                if lifecycle is not None:
                    result['lifecycle'] = lifecycle
                out.append({'command': command, 'success': True, 'error': None, 'result': result})
            return out
        cases = [('clean', items(good, good, good), True, None),
                 ('cdp_reattach', items(reattached, good, good), True, None),
                 ('self_launched', items(local, local, local), False, 'launch_hash_mismatch'),
                 ('foreign_hash', items(good, dict(good, effectiveLaunch={'launchHash': local_hash}), good), False, 'launch_hash_mismatch'),
                 ('missing_lifecycle', items(None, good, good), False, 'missing_launch_hash'),
                 ('missing_connect_lifecycle', items(good, good, good), False, 'missing_launch_hash'),
                 ('both_missing_lifecycle', items(None, None, None), False, 'missing_launch_hash')]
        for name, read, accepted, reason in cases:
            for optimize in ((), ('-OO',)):
                with self.subTest(case=name, optimize=optimize), tempfile.TemporaryDirectory(prefix='walkthrough-') as tmp:
                    root = Path(tmp)
                    (root / 'examples').symlink_to(ROOT / 'examples', target_is_directory=True)
                    (root / '.venv/bin').mkdir(parents=True)
                    pm = root / '.venv/bin/orion-pm'
                    pm_called = root / 'pm-called'
                    pm.write_text(f'#!/bin/sh\n: > "{pm_called}"\nexit 9\n')
                    pm.chmod(0o700)
                    connect_data = (
                        {'launched': True}
                        if name in ('missing_connect_lifecycle', 'both_missing_lifecycle')
                        else {'launched': True, 'lifecycle': reattached}
                    )
                    for file, value in {'claim.json': {'ok': True, 'data': {'claim': {'holder': 'agent-a'}}},
                                        'release.json': {'ok': True, 'data': {'stop': 'clean'}},
                                        'status.json': {'code': 'BROWSER_DOWN', 'data': {'state': 'down', 'holder': None}},
                                        'connect.json': {'success': True, 'error': None, 'data': connect_data},
                                        'read.json': read}.items():
                        (root / file).write_text(json.dumps(value))
                    env = {'DEMO_ROOT': str(root), 'PATH': '/usr/bin:/bin'}
                    if optimize:
                        env['PYTHONOPTIMIZE'] = '1'
                    p = subprocess.run([sys.executable, *optimize, '-c', record], cwd=root, capture_output=True, text=True,
                                       env=env, timeout=30)
                    self.assertEqual((root / 'evidence.json').exists(), accepted, p.stdout + p.stderr)
                    if not accepted:
                        self.assertNotEqual(p.returncode, 0)
                        self.assertIn(reason, p.stderr)
                        self.assertFalse(pm_called.exists(), 'PM completion must not be reached on invalid observation')

    def test_readme_install_recipes_pin_optional_native_binary_and_archive_scope(self):
        root_readme = (ROOT / 'README.md').read_text()
        cont_readme = (ROOT / 'profiles/continuity/README.md').read_text()
        for label, text in (('README.md', root_readme), ('profiles/continuity/README.md', cont_readme)):
            with self.subTest(doc=label):
                self.assertIn('npm ci --prefix driver --ignore-scripts --include=optional', text)
                self.assertIn('test -s driver/node_modules/@agent-browser/cli-linux-x64-gnu/bin/agent-browser', text)
                self.assertIn('0.25.4', text)
                self.assertIn('0.45.0', text)
        pyclaim = next(b for b in re.findall(r"<<'PYCLAIM'\n(.*?)\nPYCLAIM", root_readme, re.S))
        with tempfile.TemporaryDirectory(prefix='walkthrough-claim-') as tmp:
            root = Path(tmp)
            (root / 'claim.json').write_text(json.dumps({'ok': False, 'api_version': 1, 'data': {'task': {'id': 'browser-demo', 'status': 'todo'}, 'claim': {'state': 'down', 'holder': None, 'generation': '', 'store_id': ''}}}))
            p = subprocess.run([sys.executable, '-OO', '-c', pyclaim], cwd=root, capture_output=True, text=True,
                               env={'DEMO_ROOT': str(root), 'PYTHONOPTIMIZE': '1', 'PATH': '/usr/bin:/bin'}, timeout=30)
            self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertIn('bad_claim_envelope', p.stderr)

    def test_evidence_profile_is_validated_under_optimized_python(self):
        with tempfile.TemporaryDirectory(prefix='evidence-package-') as tmp:
            target = Path(tmp) / 'source'
            shutil.copytree(ROOT, target, ignore=shutil.ignore_patterns('.git', '.private', '.venv', '__pycache__'))
            def check():
                return subprocess.run([sys.executable, '-OO', str(target / 'scripts/check_profile.py')], capture_output=True)
            self.assertEqual(check().returncode, 0)
            with (target / 'profiles/development-evidence/requirements.lock').open('a') as f:
                f.write('\n# altered\n')
            self.assertNotEqual(check().returncode, 0, 'third profile lock is not validated')
            shutil.copyfile(ROOT / 'profiles/development-evidence/requirements.lock', target / 'profiles/development-evidence/requirements.lock')
            for name in ('profiles/development-evidence/run.py', 'profiles/development-evidence/results_io.py',
                         'profiles/development-evidence/installer.lock', 'profiles/development-evidence/THIRD_PARTY_NOTICES.md'):
                original = (target / name).read_bytes()
                (target / name).write_bytes(original + b'\nchanged bytes\n')
                self.assertNotEqual(check().returncode, 0, name)
                (target / name).write_bytes(original)
            profile_path = target / 'profiles/development-evidence/manifest.json'
            original = profile_path.read_bytes()
            for field, value in [('components', []), ('version', '0.2.0-rc.1'), ('notices', []),
                                 ('contracts', {'pm_api': True, 'pm_store': 1, 'handoff_interface': 1, 'handoff_store': 1,
                                                'handoff_record': 1, 'results_reference': 1, 'worktree_report_interface': 1})]:
                invalid = json.loads(original)
                invalid[field] = value
                profile_path.write_text(json.dumps(invalid))
                root_manifest = json.loads((ROOT / 'manifest.json').read_bytes())
                root_manifest['optional_profiles']['development-evidence']['sha256'] = hashlib.sha256(profile_path.read_bytes()).hexdigest()
                (target / 'manifest.json').write_text(json.dumps(root_manifest))
                self.assertNotEqual(check().returncode, 0, field)
            profile_path.write_bytes(original)
            shutil.copyfile(ROOT / 'manifest.json', target / 'manifest.json')

    def test_continuity_lock_is_checked_and_tampering_is_refused(self):
        self.assertTrue((ROOT / 'profiles/continuity/manifest.json').is_file(), 'continuity profile not packaged')
        with tempfile.TemporaryDirectory(prefix='starter-package-test-') as tmp:
            target = Path(tmp)
            for path in ['manifest.json', 'LICENSE', 'bootstrap-requirements.txt', 'requirements.lock',
                         'driver/package-lock.json', 'examples', 'profiles', 'scripts/check_profile.py']:
                source = ROOT / path
                (target / path).parent.mkdir(parents=True, exist_ok=True)
                if source.is_dir():
                    shutil.copytree(source, target / path, ignore=shutil.ignore_patterns('__pycache__'))
                else:
                    shutil.copyfile(source, target / path)
            def check(*options):
                return subprocess.run([sys.executable, *options, str(target / 'scripts/check_profile.py')],
                                      capture_output=True, text=True)
            self.assertEqual(check().returncode, 0)
            self.assertEqual(check('-O').returncode, 0)
            lock = target / 'profiles/continuity/requirements.lock'
            original_lock = lock.read_bytes()
            with (target / 'profiles/continuity/requirements.lock').open('a') as f:
                f.write('\n# tampered after review\n')
            for options in ((), ('-O',), ('-OO',)):
                with self.subTest(tampered='lock', options=options):
                    self.assertNotEqual(check(*options).returncode, 0)
            lock.write_bytes(original_lock)
            outside = target.parent / (target.name + '-outside-license')
            outside.write_text('MIT License\n')
            self.addCleanup(outside.unlink)
            (target / 'LICENSE').unlink()
            (target / 'LICENSE').symlink_to(outside)
            with self.subTest(tampered='selected symlink', options=('-O',)):
                self.assertNotEqual(check('-O').returncode, 0)
            (target / 'LICENSE').unlink()
            shutil.copyfile(ROOT / 'LICENSE', target / 'LICENSE')
            (target / 'LICENSE').write_text((ROOT / 'LICENSE').read_text() + '\nAdditional restrictive terms.\n')
            for options in ((), ('-O',), ('-OO',)):
                with self.subTest(tampered='license content', options=options):
                    self.assertNotEqual(check(*options).returncode, 0)
            shutil.copyfile(ROOT / 'LICENSE', target / 'LICENSE')
            invalid = json.loads((target / 'manifest.json').read_text())
            invalid['schema_version'] = 99
            (target / 'manifest.json').write_text(json.dumps(invalid))
            with self.subTest(tampered='contract', options=('-O',)):
                self.assertNotEqual(check('-O').returncode, 0)
            manifest = json.loads((ROOT / 'profiles/continuity/manifest.json').read_text())
            self.assertEqual(manifest['handoff_contract'], {'interface_version': 1, 'store_version': 1, 'record_version': 1})

    def test_builder_is_deterministic_and_refuses_unreviewed_files(self):
        builder = ROOT / 'scripts/build_candidate.py'
        self.assertTrue(builder.is_file(), 'deterministic archive builder not implemented')
        with tempfile.TemporaryDirectory(prefix='starter-build-test-') as tmp:
            target = Path(tmp) / 'source'
            target.mkdir()
            for name in ['.gitignore', '.github', 'LICENSE', 'README.md', 'RUNBOOK.md', 'bootstrap-requirements.txt',
                         'manifest.json', 'requirements.in', 'requirements.lock', 'validation.json', 'validation',
                         'driver/package.json', 'driver/package-lock.json', 'examples', 'profiles', 'scripts',
                         'tests', 'specs', 'docs']:
                source = ROOT / name
                (target / name).parent.mkdir(parents=True, exist_ok=True)
                if source.is_dir():
                    shutil.copytree(source, target / name, ignore=shutil.ignore_patterns('__pycache__'))
                else:
                    shutil.copyfile(source, target / name)
            def git(*args):
                return subprocess.run(['git', *args], cwd=target, capture_output=True, check=True)
            git('init', '-q')
            git('add', '.')
            git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid', 'commit', '-qm', 'Fixture')
            def build(name, source='HEAD'):
                return subprocess.run([sys.executable, str(target / 'scripts/build_candidate.py'), '--source', source, '--output',
                                       str(Path(tmp) / name)], capture_output=True, text=True)
            a, b = build('a.zip'), build('b.zip')
            self.assertEqual(a.returncode, 0, a.stdout + a.stderr)
            self.assertEqual(b.returncode, 0, b.stdout + b.stderr)
            self.assertEqual((Path(tmp) / 'a.zip').read_bytes(), (Path(tmp) / 'b.zip').read_bytes())
            with zipfile.ZipFile(Path(tmp) / 'a.zip') as archive:
                self.assertTrue(all(not p.startswith('/') and '..' not in Path(p).parts
                                    and '.private' not in Path(p).parts and '.git' not in Path(p).parts
                                    for p in archive.namelist()))
                self.assertIn('orion-starter-0.3.0-rc.1/profiles/development-evidence/run.py', archive.namelist())
                self.assertEqual(json.loads(archive.read('orion-starter-0.3.0-rc.1/profiles/development-evidence/manifest.json'))['profile'], 'development-evidence')
            originals = {name: (target / name).read_bytes() for name in
                         ['manifest.json', 'profiles/continuity/manifest.json', 'LICENSE']}
            cases = [('manifest.json', 'schema_version', 99),
                     ('manifest.json', 'distribution', 'unapproved-distribution'),
                     ('manifest.json', 'pm_contract', {'api_version': 99, 'store_format': 1}),
                     ('profiles/continuity/manifest.json', 'handoff_contract', {'interface_version': 99}),
                     ('profiles/continuity/manifest.json', 'components', []),
                     ('LICENSE', None, None)]
            for index, (name, field, value) in enumerate(cases):
                with self.subTest(selected_commit_tampering=name, field=field):
                    if field:
                        invalid = json.loads(originals[name])
                        invalid[field] = value
                        (target / name).write_text(json.dumps(invalid))
                    else:
                        (target / name).write_bytes(originals[name] + b'\nAdditional restrictive terms.\n')
                    if name == 'profiles/continuity/manifest.json':
                        root = json.loads(originals['manifest.json'])
                        root['optional_profiles']['continuity']['sha256'] = hashlib.sha256((target / name).read_bytes()).hexdigest()
                        (target / 'manifest.json').write_text(json.dumps(root))
                    git('add', *originals)
                    git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid', 'commit', '-qm', 'Invalid selected profile')
                    selected = git('rev-parse', 'HEAD').stdout.decode().strip()
                    for original_name, raw in originals.items():
                        (target / original_name).write_bytes(raw)
                    output = f'invalid-{index}.zip'
                    refused = build(output, source=selected)
                    self.assertNotEqual(refused.returncode, 0, refused.stdout + refused.stderr)
                    self.assertFalse((Path(tmp) / output).exists(), 'Invalid selected commit created an archive')
            git('add', *originals)
            git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid', 'commit', '-qm', 'Restore valid profiles')
            (target / 'unreviewed.txt').write_text('synthetic unreviewed member')
            git('add', 'unreviewed.txt')
            git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid', 'commit', '-qm', 'Unexpected member')
            self.assertNotEqual(build('c.zip').returncode, 0)
            git('rm', 'unreviewed.txt')
            (target / 'README.md').unlink()
            (target / 'README.md').symlink_to('LICENSE')
            git('add', 'README.md')
            git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid', 'commit', '-qm', 'Symlink member')
            self.assertNotEqual(build('d.zip').returncode, 0)


if __name__ == '__main__':
    unittest.main()
