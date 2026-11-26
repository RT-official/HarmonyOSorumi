from __future__ import annotations

import importlib.util
import json
import copy
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location('installation_transactions', ROOT / 'scripts/publish_installation.py')
support = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(support)


class TransactionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.journal = self.root / '.install-transaction.json'
        self.entries = []
        for name in ('launcher', 'command', 'shortcut', 'current.json'):
            source, destination = self.root / ('new-' + name), self.root / name
            source.write_text('new ' + name)
            destination.write_text('old ' + name)
            self.entries.append((source, destination))

    def child(self, body):
        code = ("import os,sys,json\nfrom pathlib import Path\n"
                "sys.path.insert(0,sys.argv[1])\nimport publish_installation as support\n"
                f"entries=[(Path(a),Path(b)) for a,b in {[(str(a),str(b)) for a,b in self.entries]!r}]\n"
                f"journal=Path({str(self.journal)!r})\n" + body)
        return subprocess.run([sys.executable, '-c', code, str(ROOT / 'scripts')], check=False, capture_output=True, text=True, timeout=30)

    def interrupted_publish(self, step):
        result = self.child(
            "replace=os.replace\ncount=0\n"
            "def interrupt(source,destination):\n"
            "    global count\n    replace(source,destination)\n"
            "    if Path(destination) in [b for a,b in entries]:\n"
            f"        count+=1\n        if count=={step}:\n            os._exit(91)\n"
            "support.os.replace=interrupt\nsupport.publish(entries,journal)\n")
        self.assertEqual(result.returncode, 91, result.stderr)

    def assert_old(self):
        for _, destination in self.entries:
            self.assertEqual(destination.read_text(), 'old ' + destination.name)
        self.assertFalse(self.journal.exists())

    def test_forced_exit_after_each_replacement_recovers_previous_installation(self):
        for step in range(1, 5):
            with self.subTest(step=step):
                self.interrupted_publish(step)
                support.recover(self.journal)
                self.assert_old()
                support.recover(self.journal)
                self.assertEqual(list(self.root.glob('.kurumi-publish-*')), [])

    def test_recovery_can_itself_be_interrupted_and_repeated(self):
        self.interrupted_publish(3)
        result = self.child(
            "replace=os.replace\ndef interrupt(source,destination):\n"
            "    replace(source,destination)\n    os._exit(92)\n"
            "support.os.replace=interrupt\nsupport.recover(journal)\n")
        self.assertEqual(result.returncode, 92, result.stderr)
        self.assertTrue(self.journal.exists())
        support.recover(self.journal)
        self.assert_old()

    def test_durable_commit_is_preserved_after_process_exit(self):
        result = self.child(
            "write=support.atomic_write\ndef interrupt(path,content):\n"
            "    write(path,content)\n"
            "    if path==journal and json.loads(content)['state']=='committed':\n        os._exit(93)\n"
            "support.atomic_write=interrupt\nsupport.publish(entries,journal)\n")
        self.assertEqual(result.returncode, 93, result.stderr)
        support.recover(self.journal)
        for source, destination in self.entries:
            self.assertEqual(source.read_bytes(), destination.read_bytes())
        self.assertFalse(self.journal.exists())

    def test_first_install_recovery_removes_partial_entry_points(self):
        for _, destination in self.entries:
            destination.unlink()
        self.interrupted_publish(2)
        support.recover(self.journal)
        self.assertTrue(all(not destination.exists() for _, destination in self.entries))

    def test_failed_recovery_preserves_journal_and_backups(self):
        self.interrupted_publish(2)
        with patch.object(support.os, 'replace', side_effect=PermissionError('Locked destination')):
            with self.assertRaises(PermissionError):
                support.recover(self.journal)
        self.assertTrue(self.journal.exists())
        support.recover(self.journal)
        self.assert_old()

    def test_invalid_journal_does_not_modify_targets(self):
        self.interrupted_publish(1)
        data = json.loads(self.journal.read_text())
        data['entries'][0]['backup'] = str(self.root / 'not-a-transaction-backup')
        self.journal.write_text(json.dumps(data))
        before = [destination.read_bytes() for _, destination in self.entries]
        with self.assertRaises(RuntimeError):
            support.recover(self.journal)
        self.assertEqual(before, [destination.read_bytes() for _, destination in self.entries])

    def test_atomic_marker_preserves_previous_content_on_write_failure(self):
        marker = self.root / '.kurumi-build-complete'
        marker.write_bytes(b'old marker')
        with patch.object(support.os, 'replace', side_effect=OSError('Disk failure')):
            with self.assertRaises(OSError):
                support.atomic_write(marker, b'new marker')
        self.assertEqual(marker.read_bytes(), b'old marker')
        self.assertEqual(list(self.root.glob('.kurumi-write-*')), [])
        support.atomic_write(marker, b'new marker')
        self.assertEqual(marker.read_bytes(), b'new marker')

    def assert_invalid_preserves_transaction(self, data):
        self.journal.write_text(json.dumps(data))
        files = {path: (('link', str(path.readlink())) if path.is_symlink() else ('file', path.read_bytes()))
                 for path in self.root.iterdir() if path.is_file() or path.is_symlink()}
        with patch.object(support.os, 'replace') as replace, patch.object(Path, 'unlink') as unlink:
            with self.assertRaises(RuntimeError):
                support.recover(self.journal)
            replace.assert_not_called()
            unlink.assert_not_called()
        for path, content in files.items():
            actual = ('link', str(path.readlink())) if path.is_symlink() else ('file', path.read_bytes())
            self.assertEqual(actual, content)

    def test_missing_required_fields_are_rejected_before_recovery(self):
        self.interrupted_publish(2)
        original = json.loads(self.journal.read_text())
        for key in ('destination', 'prepared', 'backup'):
            with self.subTest(key=key):
                data = copy.deepcopy(original)
                # This entry is restored first; losing backup must not mean null.
                del data['entries'][1][key]
                self.assert_invalid_preserves_transaction(data)
        self.journal.write_text(json.dumps(original))
        support.recover(self.journal)
        self.assert_old()

    def test_overlapping_paths_are_rejected_before_recovery(self):
        self.interrupted_publish(2)
        original = json.loads(self.journal.read_text())
        for kind in ('same_entry', 'shared_backup', 'shared_prepared', 'destination_alias', 'journal_alias'):
            with self.subTest(kind=kind):
                data = copy.deepcopy(original)
                first, second = data['entries'][:2]
                if kind == 'same_entry':
                    first['backup'] = first['prepared']
                elif kind == 'shared_backup':
                    second['backup'] = first['backup']
                elif kind == 'shared_prepared':
                    second['prepared'] = first['prepared']
                elif kind == 'destination_alias':
                    second['destination'] = first['backup']
                else:
                    first['destination'] = str(self.journal)
                self.assert_invalid_preserves_transaction(data)

    def test_invalid_types_and_paths_are_rejected_before_recovery(self):
        self.interrupted_publish(2)
        original = json.loads(self.journal.read_text())
        for value in (False, 1, [], {}, '', 'relative', str(self.root / 'child/../file'), 'bad\0path'):
            with self.subTest(value=value):
                data = copy.deepcopy(original)
                data['entries'][0]['backup'] = value
                self.assert_invalid_preserves_transaction(data)
        for value in (True, '1', 2):
            data = copy.deepcopy(original)
            data['version'] = value
            self.assert_invalid_preserves_transaction(data)

    def test_all_backups_are_checked_before_restoring_any_entry(self):
        self.interrupted_publish(3)
        original = json.loads(self.journal.read_text())
        Path(original['entries'][0]['backup']).unlink()
        self.assert_invalid_preserves_transaction(original)

    @unittest.skipIf(os.name == 'nt', 'POSIX installation symlinks')
    def test_recovery_restores_a_directory_symlink(self):
        old, new = self.root / 'old-release', self.root / 'new-release'
        old.mkdir()
        new.mkdir()
        source, destination = self.entries[-1]
        source.unlink()
        destination.unlink()
        source.symlink_to(new, target_is_directory=True)
        destination.symlink_to(old, target_is_directory=True)
        self.interrupted_publish(4)
        support.recover(self.journal)
        self.assertTrue(destination.is_symlink())
        self.assertEqual(destination.readlink(), old)

    def test_committed_cleanup_error_does_not_roll_back_valid_installation(self):
        recover = support.recover
        def fail_committed(journal):
            if journal.exists() and json.loads(journal.read_text())['state'] == 'committed':
                raise PermissionError('Journal cleanup is locked')
            recover(journal)
        with patch.object(support, 'recover', side_effect=fail_committed), self.assertLogs(support.__name__, level='WARNING'):
            support.publish(self.entries, self.journal)
        for source, destination in self.entries:
            self.assertEqual(source.read_bytes(), destination.read_bytes())
        support.recover(self.journal)
        self.assertFalse(self.journal.exists())


if __name__ == '__main__':
    unittest.main()
