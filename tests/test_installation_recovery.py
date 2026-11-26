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


class HealthTests(unittest.TestCase):
    def setUp(self):
        self.module = load('validate_installation')
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.ffmpeg = self.root / 'tools/ffmpeg.exe'
        self.which = self.enterContext(patch.object(self.module.shutil, 'which', return_value=str(self.ffmpeg)))
        self.files = ('.venv/bin/python', 'workspace/qemu-7.1/build/qemu-system-x86_64',
                      'workspace/qemu-7.1/build/qemu-img', 'hdc/bin/linux/hdc',
                      'assets/browser/KurumiBrowser.hap')
        for name in self.files:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'artifact')

    @unittest.skipIf(os.name == 'nt', 'Linux artifact layout')
    def test_checks_binaries_python_dependencies_and_ffmpeg(self):
        with patch.object(self.module.subprocess, 'run') as run:
            self.module.validate(self.root, self.root / 'mingw/bin')
        self.assertEqual(run.call_count, 5)
        self.assertEqual(run.call_args.args[0], [str(self.ffmpeg), '-version'])
        self.which.assert_called_once_with('ffmpeg', path=run.call_args.kwargs['env']['PATH'])
        self.assertTrue(all(call.kwargs['timeout'] > 0 for call in run.call_args_list))
        self.assertTrue(run.call_args.kwargs['env']['PATH'].startswith(str(self.root / 'mingw/bin')))

    @unittest.skipIf(os.name == 'nt', 'Linux artifact layout')
    def test_missing_ffmpeg_rejects_validation_before_running_commands(self):
        self.which.return_value = None
        with patch.object(self.module.subprocess, 'run') as run:
            with self.assertRaisesRegex(RuntimeError, 'FFmpeg'):
                self.module.validate(self.root)
            run.assert_not_called()

    @unittest.skipIf(os.name == 'nt', 'Linux artifact layout')
    def test_missing_or_empty_artifacts_fail_before_running_commands(self):
        for name in self.files:
            path = self.root / name
            for empty in (False, True):
                with self.subTest(name=name, empty=empty):
                    if empty:
                        path.write_bytes(b'')
                    else:
                        path.unlink()
                    with patch.object(self.module.subprocess, 'run') as run:
                        with self.assertRaisesRegex(RuntimeError, 'artifact'):
                            self.module.validate(self.root)
                        run.assert_not_called()
                    path.write_bytes(b'artifact')

    @unittest.skipIf(os.name == 'nt', 'Linux artifact layout')
    def test_failed_command_and_timeout_reject_reuse(self):
        for error in (subprocess.CalledProcessError(1, 'check'), subprocess.TimeoutExpired('check', 30), FileNotFoundError('ffmpeg')):
            with self.subTest(error=type(error).__name__):
                with patch.object(self.module.subprocess, 'run', side_effect=error):
                    with self.assertRaises(type(error)):
                        self.module.validate(self.root)

    def test_windows_requires_hdc_runtime_dlls(self):
        for name in ('.venv/Scripts/python.exe', '.venv/Scripts/pythonw.exe', 'workspace/qemu-7.1/build/qemu-system-x86_64.exe',
                     'workspace/qemu-7.1/build/qemu-img.exe', 'hdc/bin/windows/hdc.exe'):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'Windows executable')
        runtime = self.root / 'hdc/bin/windows/libcrypto.dll'
        with patch.object(self.module, 'os', SimpleNamespace(name='nt', environ=os.environ, path=os.path)), patch.dict(
            sys.modules, {'hdc.build': SimpleNamespace(WINDOWS_RUNTIME_LIBRARIES=('libcrypto.dll',))}
        ), patch.object(self.module.subprocess, 'run') as run:
            before = sys.path.copy()
            try:
                with self.assertRaisesRegex(RuntimeError, 'libcrypto.dll'):
                    self.module.validate(self.root)
                run.assert_not_called()
                runtime.write_bytes(b'DLL')
                self.module.validate(self.root)
                self.assertEqual(run.call_count, 5)
                self.which.assert_called_once_with('ffmpeg.exe', path=run.call_args.kwargs['env']['PATH'])
                self.assertEqual(run.call_args.args[0], [str(self.ffmpeg), '-version'])
            finally:
                sys.path[:] = before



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
