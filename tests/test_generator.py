import hashlib
import json
import plistlib
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from scripts import generate_repo as g


def ipa(path, version='1.0', build='1', icon=True, name='Example'):
    main = 'Payload/Example.app/'
    info = {'CFBundleDisplayName': name, 'CFBundleIdentifier': 'com.example.app',
            'CFBundleShortVersionString': version, 'CFBundleVersion': build,
            'CFBundleExecutable': 'Example', 'MinimumOSVersion': '15.0',
            'CFBundleIcons': {'CFBundlePrimaryIcon': {'CFBundleIconFiles': ['AppIcon60x60']}},
            'NSCameraUsageDescription': 'Scan a document.'}
    with zipfile.ZipFile(path, 'w') as z:
        z.writestr(main + 'Info.plist', plistlib.dumps(info, fmt=plistlib.FMT_BINARY))
        z.writestr(main + 'Example', b'fake executable for mocked inspection')
        z.writestr(main + 'PlugIns/Test.appex/Info.plist', plistlib.dumps({'CFBundleExecutable': 'Test'}))
        z.writestr(main + 'PlugIns/Test.appex/Test', b'fake extension')
        if icon:
            z.writestr(main + 'AppIcon60x60@2x.png', g.placeholder('actual-icon-fixture'))
            z.writestr(main + 'unrelated.png', g.placeholder('wrong'))


class GeneratorTests(unittest.TestCase):
    def test_png_and_plist(self):
        with tempfile.TemporaryDirectory() as d:
            temp = Path(d)
            path = temp / 'app.ipa'
            ipa(path)
            with patch.object(g, 'signed_entitlements', side_effect=[{'main-key'}, {'extension-key'}]):
                data = g.inspect_ipa(path, temp)
            self.assertEqual(data['name'], 'Example')
            self.assertEqual(data['version']['buildVersion'], '1')
            self.assertEqual(data['entitlements'], {'main-key', 'extension-key'})
            self.assertEqual(data['privacy']['NSCameraUsageDescription'], 'Scan a document.')
            self.assertEqual(data['icon'], g.placeholder('actual-icon-fixture'))
            self.assertEqual(g.png_details(data['icon']), (128, 128, False))

    def test_full_generation(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            inputs = root / 'inputs'
            inputs.mkdir()
            old, new, dup = (inputs / f'{i}.ipa' for i in (1, 2, 3))
            ipa(old)
            ipa(new, '2.0', '2', icon=False, name='New Example')
            ipa(dup, '2.0', '2')
            files = {1: old, 2: new, 3: dup}
            releases = [{'id': 1, 'published_at': '2025-01-01T00:00:00Z', 'tag_name': 'v1'},
                        {'id': 2, 'published_at': '2025-02-01T00:00:00Z', 'tag_name': 'v2'},
                        {'id': 3, 'draft': True, 'published_at': '2025-03-01T00:00:00Z', 'tag_name': 'draft'}]
            def asset(i):
                return {'id': i, 'name': f'{i}.ipa', 'state': 'uploaded', 'size': files[i].stat().st_size,
                        'browser_download_url': f'https://github.com/o/r/releases/download/v{i}/{i}.ipa'}
            def pages(path, token):
                if path.endswith('/releases'):
                    return iter(releases)
                if path.endswith('/2/assets'):
                    return iter([asset(2), asset(3)])
                if path.endswith('/1/assets'):
                    return iter([asset(1)])
                raise AssertionError('Draft must not be fetched')
            def download(repository, a, token, path):
                data = files[a['id']].read_bytes()
                path.write_bytes(data)
                return hashlib.sha256(data).hexdigest()
            (root / 'icons').mkdir()
            (root / 'icons' / 'stale.png').write_bytes(b'old')
            with patch.object(g, 'pages', pages), patch.object(g, 'download', download), patch.object(g, 'signed_entitlements', return_value={'test-key'}):
                result = g.generate('o/r', 'fake-token', root)
                before = (root / 'repo.json').read_bytes()
                g.generate('o/r', 'fake-token', root)
            self.assertEqual(before, (root / 'repo.json').read_bytes())
            self.assertEqual(result, json.loads(before))
            self.assertEqual(len(result['apps']), 1)
            app = result['apps'][0]
            self.assertEqual([v['version'] for v in app['versions']], ['2.0', '1.0'])
            self.assertEqual(app['size'], new.stat().st_size)
            self.assertEqual(app['versionDate'], '2025-02-01T00:00:00Z')
            self.assertEqual(app['iconURL'], 'https://raw.githubusercontent.com/o/r/main/icons/com.example.app.png')
            self.assertEqual((root / 'icons/com.example.app.png').read_bytes(), g.placeholder('actual-icon-fixture'))
            self.assertFalse((root / 'icons/stale.png').exists())

    def test_pagination(self):
        import io
        with patch.object(g, 'request', side_effect=[io.BytesIO(json.dumps(list(range(100))).encode()), io.BytesIO(b'[100]')]) as request:
            self.assertEqual(list(g.pages('/test', 'token')), list(range(101)))
            self.assertIn('page=2', request.call_args.args[0])

    def test_missing_icon(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            p = root / 'sample.ipa'
            ipa(p, icon=False)
            with patch.object(g, 'signed_entitlements', return_value=set()):
                self.assertIsNone(g.inspect_ipa(p, root)['icon'])

    def test_codesign_output(self):
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            path = root / 'app.ipa'
            ipa(path)
            with zipfile.ZipFile(path) as z, patch.object(g.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, plistlib.dumps({'test-key': True}), b'')):
                result = g.signed_entitlements(z, 'Payload/Example.app', {'CFBundleExecutable': 'Example'}, root)
            self.assertEqual(result, {'test-key'})


if __name__ == '__main__':
    unittest.main()
