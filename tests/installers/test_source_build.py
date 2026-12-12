from __future__ import annotations

import importlib.util
import subprocess
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]


def load_builder(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.pop(0)
    return module


class BuildTests(unittest.TestCase):
    def test_hdc_clone_uses_public_mirrors_without_prompting(self):
        builder = load_builder('kurumi_public_hdc', 'hdc/build.py')
        relative = 'developtools/hdc'
        urls = builder.REPOSITORIES[relative]
        failed = subprocess.CalledProcessError(128, ['git', 'clone'])
        with tempfile.TemporaryDirectory() as directory, patch.object(
            builder, 'SOURCE_ROOT', Path(directory)
        ), patch.dict(os.environ, {'GIT_TERMINAL_PROMPT': '1', 'GIT_ASKPASS': 'ask-user'}), patch.object(
            builder.subprocess, 'run', side_effect=[failed, None]
        ) as run:
            builder.clone_repository(relative, urls, False)

        self.assertEqual(run.call_count, 2)
        for call, host in zip(run.call_args_list, ('github.com', 'gitee.com')):
            self.assertIn(f'https://{host}/openharmony/developtools_hdc.git', call.args[0])
            self.assertIn('credential.helper=', call.args[0])
            self.assertEqual(call.kwargs['env']['GIT_TERMINAL_PROMPT'], '0')
            self.assertEqual(call.kwargs['env']['GIT_ASKPASS'], '')
            self.assertEqual(call.kwargs['env']['SSH_ASKPASS'], '')

    def test_hdc_accepts_only_pinned_release_revisions(self):
        builder = load_builder('kurumi_pinned_hdc', 'hdc/build.py')
        with patch.object(builder, 'require_program'), patch.object(builder, 'clone_repository'), patch.object(
            builder, 'output'
        ) as revision:
            for commit in builder.HDC_COMMITS:
                revision.return_value = commit
                builder.prepare_sources()
            revision.return_value = '0' * 40
            with self.assertRaisesRegex(builder.HdcBuildError, 'unexpected HDC revision'):
                builder.prepare_sources()

    def test_qemu_and_hdc_checkouts_keep_lf_under_user_autocrlf(self):
        qemu = load_builder('kurumi_lf_qemu', 'scripts/prepare_qemu_worktree.py')
        hdc = load_builder('kurumi_lf_hdc', 'hdc/build.py')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / 'gitconfig'
            config.write_text('[core]\n\tautocrlf = true\n')
            repository = root / 'repository'
            repository.mkdir()
            environment = dict(os.environ, GIT_CONFIG_GLOBAL=str(config))
            def git(*arguments):
                return subprocess.run(['git', '-c', 'core.autocrlf=false', '-C', str(repository), *arguments],
                                      env=environment, check=True, capture_output=True, text=True)
            git('init', '-q')
            payload = b'first line\nsecond line\n'
            (repository / 'source.c').write_bytes(payload)
            git('add', '.')
            git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'fixture')
            git('tag', hdc.HDC_TAG)
            revision = git('rev-parse', 'HEAD').stdout.strip()
            worktree = root / 'worktree'
            with patch.dict(os.environ, environment), patch.object(qemu, 'QEMU_PATH', repository):
                qemu.run_git('worktree', 'add', '--detach', str(worktree), revision)
            self.assertEqual((worktree / 'source.c').read_bytes(), payload)
            with patch.dict(os.environ, environment), patch.object(hdc, 'SOURCE_ROOT', root / 'hdc'):
                hdc.clone_repository('client', (str(repository), str(repository)), False)
            self.assertEqual((root / 'hdc/client/source.c').read_bytes(), payload)
            self.assertEqual(config.read_text(), '[core]\n\tautocrlf = true\n')

    def test_qemu_builds_both_executables_with_the_requested_jobs(self):
        builder = load_builder("kurumi_qemu_builder", "scripts/build_qemu.py")
        with tempfile.TemporaryDirectory() as directory:
            for name in ("qemu-system-x86_64", "qemu-img"):
                executable = Path(directory) / name
                executable.touch()
                executable.chmod(0o755)
            with patch.object(builder, "BUILD_PATH", Path(directory)), patch.object(
                builder, "configure_qemu_build", return_value=0
            ), patch.object(builder.shutil, "which", return_value="/usr/bin/ninja"), patch.object(
                builder.subprocess, "run"
            ) as run, patch.dict(os.environ, {"KURUMI_BUILD_JOBS": "2"}):
                self.assertEqual(builder.main(), 0)
                self.assertEqual(run.call_args.args[0], [
                    "/usr/bin/ninja", "-j", "2", "qemu-system-x86_64", "qemu-img",
                ])

    def test_qemu_rejects_invalid_jobs_before_configuring(self):
        builder = load_builder("kurumi_invalid_builder", "scripts/build_qemu.py")
        with patch.dict(os.environ, {"KURUMI_BUILD_JOBS": "0"}), patch.object(
            builder, "configure_qemu_build"
        ) as configure:
            self.assertEqual(builder.main(), 1)
            configure.assert_not_called()

    def test_hdc_rejects_invalid_jobs_before_running_commands(self):
        builder = load_builder("kurumi_hdc_builder", "hdc/build.py")
        with patch.dict(os.environ, {"KURUMI_BUILD_JOBS": "bad"}), patch.object(
            builder.subprocess, "run"
        ) as run:
            with self.assertRaises(builder.HdcBuildError):
                builder.run(["make"])
            run.assert_not_called()


class ConfigureTests(unittest.TestCase):
    def test_reconfigures_old_build_and_reuses_matching_signature(self):
        import json
        module = load_builder("kurumi_configure_test", "scripts/configure_qemu_build.py")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            configure = root / "configure"
            configure.touch()
            build = root / "build"
            build.mkdir()
            (build / "build.ninja").touch()
            signature = build / "kurumi-configure.json"
            def configure_run(*args, **kwargs):
                (build / "build.ninja").touch()
            with patch.object(module, "CONFIGURE_PATH", configure), patch.object(
                module, "BUILD_PATH", build
            ), patch.object(module, "validate_applied_overlay"), patch.object(
                module, "validate_build_dependencies", return_value=0
            ), patch.object(module.subprocess, "run", side_effect=configure_run) as run:
                self.assertEqual(module.main(), 0)
                run.assert_called_once()
                self.assertIn("--enable-tools", json.loads(signature.read_text()))
                run.reset_mock()
                self.assertEqual(module.main(), 0)
                run.assert_not_called()
                signature.write_text('["--disable-tools"]')
                self.assertEqual(module.main(), 0)
                run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
