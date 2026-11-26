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

ROOT = Path(__file__).resolve().parents[2]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'scripts' / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(ROOT / 'scripts'))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.pop(0)
    return module


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.module = load('publish_installation')
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.replacements = []
        for name in ('launcher.py', 'kurumi.cmd', 'Kurumi.lnk', 'current.json'):
            source, destination = self.root / 'staged' / name, self.root / 'installed' / name
            source.parent.mkdir(exist_ok=True)
            source.write_bytes(b'new ' + name.encode())
            self.replacements.append((source, destination))

    def populate(self):
        for _, destination in self.replacements:
            destination.parent.mkdir(exist_ok=True)
            destination.write_bytes(b'old ' + destination.name.encode())

    def test_publication_replaces_all_entry_points_and_metadata(self):
        self.populate()
        self.module.publish(self.replacements)
        for source, destination in self.replacements:
            self.assertEqual(source.read_bytes(), destination.read_bytes())
        self.assertEqual(list(self.root.rglob('.kurumi-publish-*')), [])

    def test_failure_at_each_publication_step_restores_previous_installation(self):
        replace = os.replace
        for failure_index in range(4):
            with self.subTest(step=failure_index):
                self.populate()
                failed = False
                def fail_once(source, destination):
                    nonlocal failed
                    if destination == self.replacements[failure_index][1] and not failed:
                        failed = True
                        raise OSError('Publication failed')
                    return replace(source, destination)
                with patch.object(self.module.os, 'replace', side_effect=fail_once):
                    with self.assertRaisesRegex(OSError, 'Publication failed'):
                        self.module.publish(self.replacements)
                for _, destination in self.replacements:
                    self.assertEqual(destination.read_bytes(), b'old ' + destination.name.encode())
                self.assertEqual(list(self.root.rglob('.kurumi-publish-*')), [])

    def test_failed_first_install_leaves_no_entry_points(self):
        replace = os.replace
        def fail_metadata(source, destination):
            if destination.name == 'current.json':
                raise OSError('Metadata failed')
            return replace(source, destination)
        with patch.object(self.module.os, 'replace', side_effect=fail_metadata):
            with self.assertRaises(OSError):
                self.module.publish(self.replacements)
        self.assertTrue(all(not destination.exists() for _, destination in self.replacements))
        self.assertEqual(list(self.root.rglob('.kurumi-publish-*')), [])

    def test_missing_staged_file_does_not_modify_installation(self):
        self.populate()
        self.replacements[-1][0].unlink()
        with self.assertRaises(OSError):
            self.module.publish(self.replacements)
        for _, destination in self.replacements:
            self.assertEqual(destination.read_bytes(), b'old ' + destination.name.encode())
        self.assertEqual(list(self.root.rglob('.kurumi-publish-*')), [])

    def test_failed_rollback_keeps_recovery_copy(self):
        self.populate()
        replace = os.replace
        count = 0
        def fail(source, destination):
            nonlocal count
            count += 1
            if count > 1:
                raise OSError('Filesystem unavailable')
            return replace(source, destination)
        with patch.object(self.module.os, 'replace', side_effect=fail):
            with self.assertRaisesRegex(RuntimeError, 'backup:'):
                self.module.publish(self.replacements)
        backups = list(self.root.rglob('.kurumi-publish-*'))
        self.assertTrue(any(path.read_bytes() == b'old launcher.py' for path in backups))

    def test_cli_preserves_previous_metadata_on_update(self):
        self.populate()
        staged, installed = self.root / 'staged', self.root / 'installed'
        args = ['publish', '--prefix', str(installed), '--staging', str(staged),
                '--shortcut', str(installed / 'Kurumi.lnk')]
        with patch.object(sys, 'argv', args):
            self.module.main()
        self.assertEqual((installed / 'previous.json').read_bytes(), b'old current.json')
        self.assertEqual((installed / 'current.json').read_bytes(), b'new current.json')

    def test_cleanup_failure_warns_without_failing_completed_publication(self):
        self.populate()
        unlink = Path.unlink
        def locked_backup(path, *args, **kwargs):
            if path.name.startswith('.kurumi-publish-') and path.is_file() and path.read_bytes().startswith(b'old '):
                raise PermissionError('Backup is locked')
            return unlink(path, *args, **kwargs)
        with patch.object(Path, 'unlink', locked_backup), self.assertLogs(self.module.__name__, level='WARNING') as logs:
            self.module.publish(self.replacements)
        self.assertIn('Backup is locked', '\n'.join(logs.output))
        for source, destination in self.replacements:
            self.assertEqual(destination.read_bytes(), source.read_bytes())

    def test_cleanup_failure_does_not_mask_publication_failure(self):
        self.populate()
        with patch.object(self.module.os, 'replace', side_effect=OSError('Original publication failure')), patch.object(
            Path, 'unlink', side_effect=PermissionError('Cleanup failure')
        ), self.assertLogs(self.module.__name__, level='WARNING'):
            with self.assertRaisesRegex(OSError, 'Original publication failure'):
                self.module.publish(self.replacements)

    @unittest.skipIf(os.name == 'nt', 'POSIX installation symlinks')
    def test_linux_publication_restores_files_and_symlinks_at_every_failure(self):
        old_release, new_release = self.root / 'old', self.root / 'new'
        old_release.mkdir()
        new_release.mkdir()
        staged, installed = self.root / 'linux-staged', self.root / 'linux-installed'
        staged.mkdir()
        installed.mkdir()
        (staged / 'launcher').write_bytes(b'new launcher')
        (staged / 'launcher').chmod(0o755)
        (staged / 'kurumi.desktop').write_bytes(b'new desktop')
        (staged / 'kurumi').symlink_to(installed / 'launcher')
        (staged / 'current').symlink_to(new_release, target_is_directory=True)
        entries = [(staged / name, installed / name) for name in ('launcher', 'kurumi', 'kurumi.desktop', 'current')]
        replace = os.replace
        for failed_index in range(4):
            (installed / 'launcher').write_bytes(b'old launcher')
            (installed / 'launcher').chmod(0o755)
            (installed / 'kurumi.desktop').write_bytes(b'old desktop')
            for name, target in (('kurumi', installed / 'launcher'), ('current', old_release)):
                path = installed / name
                path.unlink(missing_ok=True)
                path.symlink_to(target, target_is_directory=name == 'current')
            failed = False
            def fail_once(source, destination):
                nonlocal failed
                if destination == entries[failed_index][1] and not failed:
                    failed = True
                    raise OSError('Linux publication failure')
                return replace(source, destination)
            with self.subTest(step=failed_index), patch.object(self.module.os, 'replace', side_effect=fail_once):
                with self.assertRaises(OSError):
                    self.module.publish(entries)
            self.assertEqual((installed / 'launcher').read_bytes(), b'old launcher')
            self.assertEqual((installed / 'launcher').stat().st_mode & 0o777, 0o755)
            self.assertEqual((installed / 'kurumi.desktop').read_bytes(), b'old desktop')
            self.assertEqual((installed / 'current').readlink(), old_release)
            self.assertEqual((installed / 'kurumi').readlink(), installed / 'launcher')
        args = ['publish', '--platform', 'linux', '--prefix', str(installed), '--staging', str(staged),
                '--bin', str(installed), '--desktop', str(installed / 'kurumi.desktop')]
        with patch.object(sys, 'argv', args):
            self.module.main()
        self.assertEqual((installed / 'current').readlink(), new_release)
        self.assertEqual((installed / 'launcher').read_bytes(), b'new launcher')
        self.assertEqual((installed / 'launcher').stat().st_mode & 0o777, 0o755)
        self.assertEqual(list(installed.glob('.kurumi-publish-*')), [])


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


@unittest.skipIf(os.name == 'nt', 'Linux procfs')
class ProcessGuardTests(unittest.TestCase):
    def test_process_scan_uses_no_old_venv_and_blocks_only_managed_qemu(self):
        script = (ROOT / 'install.sh').read_text().split("<<'PY'\n", 1)[1].split('\nPY\n', 1)[0]
        tree = ast.parse(script)
        definitions = ast.Module(body=[node for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom, ast.FunctionDef))], type_ignores=[])
        namespace = {}
        exec(compile(definitions, 'install-process-guard', 'exec'), namespace)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            prefix, proc = root / 'installation', root / 'proc'
            proc.mkdir()
            for pid, executable in ((1, root / 'other/qemu-system-x86_64'), (2, prefix / 'python'),
                                    (3, prefix / 'versions/old/qemu-system-x86_64 (deleted)')):
                entry = proc / str(pid)
                entry.mkdir()
                (entry / 'exe').symlink_to(executable)
            with self.assertRaisesRegex(SystemExit, 'Stop managed'):
                namespace['require_idle_installation'](prefix, proc)
            (proc / '3/exe').unlink()
            namespace['require_idle_installation'](prefix, proc)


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
