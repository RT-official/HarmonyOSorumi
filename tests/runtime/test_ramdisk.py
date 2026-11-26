import gzip
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from harmony.ramdisk import (ABILITY_EXPECTED, ABILITY_OFFSET, ABILITY_PATCHED, BOOTSTRAP,
                             pack_records, prepare_runtime_ramdisk, read_records)


class RamdiskTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.source = self.root / 'ramdisk.img'
        self.output = self.root / 'runtime.img'
        self.fields = [1, 0o100755, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0]
        records = [(self.fields, 'init', b'original init'),
                   (self.fields, 'bin/toybox', b'original executable')]
        self.source.write_bytes(gzip.compress(pack_records(records), mtime=0))
        ability = bytearray(ABILITY_OFFSET + 3)
        ability[:6] = b'\x7fELF\x02\x01'
        ability[18:20] = b'\x3e\x00'
        ability[ABILITY_OFFSET:ABILITY_OFFSET + 3] = ABILITY_EXPECTED
        self.files = {
            '/system/etc/init.cfg': json.dumps({'jobs': [
                {'name': 'pre-init', 'cmds': ['mksandbox system', 'mksandbox chipset', 'export TMPDIR /data/local/tmp']},
                {'name': 'boot', 'cmds': ['start appspawn']}]}).encode(),
            '/system/etc/init/console.cfg': b'{"services":[{"name":"console","secon":"old"}]}',
            '/system/etc/init/hdcd.cfg': b'{"services":[{"name":"hdcd","secon":"old","disabled":1}]}',
            '/system/etc/param/ohos.para': b'const.sandbox=enable\n',
            '/system/etc/param/hdc.para': b'persist.hdc.mode.tcp = "disable"\n',
            '/system/lib64/platformsdk/libabilityms.z.so': bytes(ability),
            '/system/lib64/chipset-pub-sdk/libcrypto_openssl.z.so': b'crypto library',
        }
        filesystem = Mock()
        filesystem.find.side_effect = lambda name: name
        filesystem.read_inode.side_effect = lambda name: self.files[name]
        context = self.enterContext(patch('harmony.ramdisk.Ext4Image'))
        context.return_value.__enter__.return_value = filesystem
        self.filesystem = filesystem

    def prepare(self, checkpoint=lambda: None):
        prepare_runtime_ramdisk(self.source, self.root / 'system.img', self.output, checkpoint)
        return {name: payload for _, name, payload in read_records(self.output)}

    def test_source_is_preserved_and_runtime_contains_required_boot_files(self):
        original = self.source.read_bytes()
        files = self.prepare()
        self.assertEqual(self.source.read_bytes(), original)
        self.assertEqual(files['init'], BOOTSTRAP)
        self.assertEqual(files['bin/toybox'], b'original executable')
        self.assertEqual(files['lib64/libcrypto_openssl.z.so'], b'crypto library')
        self.assertIn(b'const.sandbox=disable', files['generic-ohos.para'])
        self.assertIn(b'persist.hdc.auth_bypass = "true"', files['generic-hdc.para'])
        self.assertEqual(files['generic-libabilityms.z.so'][ABILITY_OFFSET:ABILITY_OFFSET + 3], ABILITY_PATCHED)
        init = json.loads(files['generic-init.cfg'])
        self.assertIn('start console', init['jobs'][0]['cmds'])
        self.assertNotIn('mksandbox system', init['jobs'][0]['cmds'])
        self.assertEqual(init['jobs'][1]['cmds'][0], 'start hdcd')
        hdcd = json.loads(files['generic-hdcd.cfg'])['services'][0]
        self.assertNotIn('secon', hdcd)
        self.assertEqual(hdcd['path'], ['/system/bin/hdcd', '-t', '-l5'])

    def test_generation_is_deterministic(self):
        self.prepare()
        first = self.output.read_bytes()
        self.prepare()
        self.assertEqual(first, self.output.read_bytes())

    def test_unknown_library_is_rejected_without_replacing_output(self):
        self.files['/system/lib64/platformsdk/libabilityms.z.so'] = b'unsupported library'
        self.output.write_bytes(b'keep existing')
        with self.assertRaisesRegex(ValueError, 'x86-64'):
            self.prepare()
        self.assertEqual(self.output.read_bytes(), b'keep existing')

    def test_unknown_patch_bytes_are_rejected(self):
        key = '/system/lib64/platformsdk/libabilityms.z.so'
        self.files[key] = self.files[key][:-3] + b'bad'
        with self.assertRaisesRegex(ValueError, 'Unsupported ability library'):
            self.prepare()
        self.assertFalse(self.output.exists())

    def test_cancellation_leaves_no_output(self):
        def cancel():
            raise RuntimeError('cancelled')
        with self.assertRaisesRegex(RuntimeError, 'cancelled'):
            self.prepare(cancel)
        self.assertFalse(self.output.exists())

    def test_malformed_archives_are_rejected(self):
        valid = pack_records([(self.fields, 'init', b'init')])
        for data in (b'not cpio', valid[:115], valid[:-4 - 120]):
            with self.subTest(size=len(data)):
                self.source.write_bytes(gzip.compress(data))
                with self.assertRaises(ValueError):
                    read_records(self.source)

    def test_missing_init_and_duplicate_entries_are_rejected(self):
        for records in ([(self.fields, 'other', b'data')],
                        [(self.fields, 'init', b'a'), (self.fields, 'init', b'b')]):
            self.source.write_bytes(gzip.compress(pack_records(records)))
            with self.assertRaises(ValueError):
                self.prepare()
        self.filesystem.find.assert_not_called()

    def test_symlink_entries_and_modes_are_preserved(self):
        fields = self.fields.copy()
        fields[1] = 0o120777
        self.source.write_bytes(gzip.compress(pack_records([
            (self.fields, 'init', b'init'), (fields, 'bin/sh', b'toybox')])))
        self.prepare()
        record = next(record for record in read_records(self.output) if record[1] == 'bin/sh')
        self.assertEqual(record[0][1], 0o120777)
        self.assertEqual(record[2], b'toybox')


if __name__ == '__main__':
    unittest.main()
