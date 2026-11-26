from __future__ import annotations

import importlib.util
import ast
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'scripts' / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(ROOT / 'scripts'))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.pop(0)
    return module


class OverlayRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.module = load('apply_qemu_overlay')
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.worktree, self.overlay = self.root / 'work', self.root / 'overlay'
        self.worktree.mkdir()
        self.overlay.mkdir()
        self.git('init', '-q')
        (self.worktree / 'original.c').write_text('original\n')
        self.git('add', '.')
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'base')
        self.revision = self.git('rev-parse', 'HEAD')
        self.entries = [{'source': name, 'destination': name} for name in ('original.c', 'added.c')]
        for entry in self.entries:
            (self.overlay / entry['source']).write_text('overlay\n')
            (self.worktree / entry['destination']).write_text('overlay\n')
        self.enterContext(patch.object(self.module, 'WORKTREE_PATH', self.worktree))
        self.enterContext(patch.object(self.module, 'OVERLAY_PATH', self.overlay))
        self.enterContext(patch.object(self.module, 'registered_worktrees', return_value={self.module.normalize_path(self.worktree)}))

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.worktree), *args], text=True).strip()

    def test_identical_applied_overlay_is_reusable(self):
        self.assertTrue(self.module.validate_worktree(self.revision, self.entries))

    def test_setup_does_not_reapply_an_identical_overlay(self):
        manifest = {'qemu': {'commit': self.revision}, 'files': self.entries}
        with patch.object(self.module, 'validate_qemu_overlay', return_value=0), patch.object(
            self.module, 'load_manifest', return_value=manifest
        ), patch.object(self.module, 'copy_files') as copy:
            self.assertEqual(self.module.main(), 0)
            copy.assert_not_called()

    def test_modified_known_file_and_unrelated_changes_are_rejected(self):
        for name in ('original.c', 'unexpected.c'):
            with self.subTest(name=name):
                path = self.worktree / name
                path.write_text('user changes\n')
                with self.assertRaises(self.module.OverlayApplyError):
                    self.module.validate_worktree(self.revision, self.entries)
                if name == 'original.c':
                    path.write_text('overlay\n')
                else:
                    path.unlink()

    def test_missing_overlay_file_and_wrong_revision_are_rejected(self):
        with self.assertRaises(self.module.OverlayApplyError):
            self.module.validate_worktree('0' * 40, self.entries)
        (self.worktree / 'added.c').unlink()
        with self.assertRaises(self.module.OverlayApplyError):
            self.module.validate_worktree(self.revision, self.entries)

    @unittest.skipIf(os.name == 'nt', 'POSIX mode and symlink checks')
    def test_symlinks_and_executable_mode_changes_are_rejected(self):
        path = self.worktree / 'original.c'
        path.chmod(0o755)
        with self.assertRaises(self.module.OverlayApplyError):
            self.module.validate_worktree(self.revision, self.entries)
        path.unlink()
        path.symlink_to(self.overlay / 'original.c')
        with self.assertRaises(self.module.OverlayApplyError):
            self.module.validate_worktree(self.revision, self.entries)



if __name__ == '__main__':
    unittest.main()
