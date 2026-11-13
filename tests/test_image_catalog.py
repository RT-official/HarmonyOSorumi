from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import urllib.request
import zipfile

from gui.image_catalog import ReleaseSource, SafeRedirect, load_catalog


ROOT = Path(__file__).resolve().parents[1]


class Response(io.BytesIO):
    def __init__(self, data, status=200, headers=None):
        super().__init__(data)
        self.status = status
        self.headers = headers or {}


class ImageCatalogTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        archive = io.BytesIO()
        self.files = {f'phone/{name}': name.encode() for name in
                      ('bzImage', 'ramdisk.img', 'system.img', 'vendor.img', 'sys_prod.img', 'userdata.img')}
        with zipfile.ZipFile(archive, 'w') as package:
            for name, data in self.files.items():
                package.writestr(name, data)
        self.archive = archive.getvalue()
        self.parts = [self.archive[:len(self.archive) // 2], self.archive[len(self.archive) // 2:]]
        prefix = 'https://github.com/example/images/releases/download/images-v1/'
        self.document = {'schema_version': 1, 'images': [{
            'id': 'sample-image', 'name': 'Huawei_Phone', 'display_name': 'HarmonyOS test',
            'api': 18, 'architecture': 'x86_64', 'available': True,
            'release': {'repository': 'example/images', 'tag': 'images-v1'},
            'package': {'name': 'sample.zip', 'format': 'zip', 'assembly': 'concat',
                        'size': len(self.archive), 'sha256': hashlib.sha256(self.archive).hexdigest(),
                        'unpacked_size': sum(map(len, self.files.values()))},
            'parts': [{'order': i, 'name': f'sample.zip.part{i:03}', 'size': len(data),
                       'sha256': hashlib.sha256(data).hexdigest(), 'url': prefix + f'sample.zip.part{i:03}'}
                      for i, data in enumerate(self.parts, 1)],
            'layout': dict(zip(('kernel', 'source_ramdisk', 'system', 'vendor', 'sys_prod', 'userdata'), self.files)),
        }]}
        self.save_catalog()

    def save_catalog(self):
        (self.root / 'downloads.json').write_text(json.dumps(self.document))

    def entry(self):
        self.save_catalog()
        return load_catalog(self.root)[0]

    def test_catalog_uses_only_json_entries(self):
        self.assertEqual([i.identifier for i in load_catalog(self.root)], ['sample-image'])

    def test_repository_catalog_contains_only_real_versions(self):
        self.assertEqual({(i.api, i.architecture) for i in load_catalog(ROOT)}, {(18, 'x86_64'), (17, 'arm64')})

    def test_missing_or_invalid_json_has_no_fallback_catalog(self):
        (self.root / 'downloads.json').unlink()
        with self.assertRaisesRegex(ValueError, 'downloads.json'):
            load_catalog(self.root)
        (self.root / 'downloads.json').write_text('{broken')
        with self.assertRaises(ValueError):
            load_catalog(self.root)

    def test_invalid_metadata_is_rejected(self):
        entry = self.document['images'][0]
        cases = [
            (entry, 'id', '../escape'), (entry['package'], 'size', 1),
            (entry['package'], 'sha256', 'bad'), (entry['layout'], 'system', '../escape'),
            (entry['layout'], 'system', 'C:/escape'), (entry['layout'], 'system', 'phone/NUL.img'),
            (entry['parts'][0], 'url', 'https://other.example/payload'),
            (entry['parts'][0], 'order', 2), (entry['parts'][0], 'size', True),
        ]
        for mapping, key, invalid in cases:
            original = mapping[key]
            with self.subTest(key=key, invalid=invalid):
                mapping[key] = invalid
                self.save_catalog()
                with self.assertRaises(ValueError):
                    load_catalog(self.root)
                mapping[key] = original

    def test_redirect_drops_credentials_on_another_host(self):
        request = urllib.request.Request('https://api.github.com/repos/example/images/releases/assets/1',
                                         headers={'Authorization': 'Bearer secret'})
        redirected = SafeRedirect().redirect_request(request, None, 302, '', {}, 'https://release-assets.githubusercontent.com/asset')
        self.assertIsNone(redirected.get_header('Authorization'))
        with self.assertRaises(ValueError):
            SafeRedirect().redirect_request(request, None, 302, '', {}, 'http://insecure.example/asset')

    def test_private_release_uses_asset_api_and_matches_catalog(self):
        entry = self.entry()
        part = entry.parts[0]
        metadata = {'assets': [{'id': 123, 'name': part.name, 'size': part.size, 'browser_download_url': part.url}]}
        with patch.dict(os.environ, {'GH_TOKEN': 'secret'}):
            source = ReleaseSource()
        calls = []
        def request(url, headers):
            calls.append((url, headers))
            return Response(json.dumps(metadata).encode() if 'tags/' in url else self.parts[0])
        with patch.object(source, 'request', side_effect=request):
            with source.open(entry, part) as response:
                self.assertEqual(response.read(), self.parts[0])
        self.assertTrue(calls[1][0].endswith('/releases/assets/123'))
        self.assertEqual(calls[1][1]['Authorization'], 'Bearer secret')
        self.assertEqual(calls[1][1]['Accept'], 'application/octet-stream')

    def test_private_release_rejects_wrong_asset_size(self):
        entry = self.entry()
        part = entry.parts[0]
        with patch.dict(os.environ, {'GH_TOKEN': 'secret'}):
            source = ReleaseSource()
        metadata = {'assets': [{'id': 123, 'name': part.name, 'size': 1, 'browser_download_url': part.url}]}
        with patch.object(source, 'request', return_value=Response(json.dumps(metadata).encode())):
            with self.assertRaisesRegex(ValueError, 'does not match'):
                source.open(entry, part)

    def test_public_release_uses_only_configured_url(self):
        entry = self.entry()
        with patch.dict(os.environ, {}, clear=True):
            source = ReleaseSource()
        with patch.object(source, 'request', return_value=Response(self.parts[0])) as request:
            source.open(entry, entry.parts[0]).close()
        self.assertEqual(request.call_args.args[0], entry.parts[0].url)
        self.assertNotIn('Authorization', request.call_args.args[1])


if __name__ == '__main__':
    unittest.main()
