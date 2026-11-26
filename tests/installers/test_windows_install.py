from __future__ import annotations

from contextlib import nullcontext
import ctypes
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("kurumi_windows_launcher", ROOT / "scripts/windows_install_launcher.py")
launcher = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(launcher)
PWSH = os.environ.get("KURUMI_TEST_PWSH") or shutil.which("pwsh")


class WindowsLauncherTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.prefix = Path(self.temporary.name)
        self.revision = "a" * 40
        self.release = self.prefix / "versions" / self.revision
        (self.release / ".venv/Scripts").mkdir(parents=True)
        (self.release / ".venv/Scripts/pythonw.exe").touch()
        (self.release / "harmony_gui.py").touch()
        self.mingw = self.prefix / "msys64/mingw64/bin"
        self.mingw.mkdir(parents=True)
        self.metadata = {
            "version": 1, "revision": self.revision,
            "release": str(self.release), "mingw_bin": str(self.mingw),
        }
        self.save()

    def save(self):
        (self.prefix / "current.json").write_text(json.dumps(self.metadata), encoding="utf-8")

    def test_resolves_active_installation(self):
        self.assertEqual(launcher.load_installation(self.prefix), (self.release, self.mingw))

    def test_rejects_invalid_metadata_and_external_release(self):
        for update in ({"revision": "../escape"}, {"version": 2}, {"release": str(self.prefix)}):
            with self.subTest(update=update):
                original = self.metadata.copy()
                self.metadata.update(update)
                self.save()
                with self.assertRaises(RuntimeError):
                    launcher.load_installation(self.prefix)
                self.metadata = original

    def test_rejects_missing_native_python(self):
        (self.release / ".venv/Scripts/pythonw.exe").unlink()
        with self.assertRaises(RuntimeError):
            launcher.load_installation(self.prefix)

    def test_launches_with_dll_and_venv_paths(self):
        with patch.object(launcher, "installation_lock", return_value=nullcontext()), patch.object(
            launcher.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)
        ) as run:
            self.assertEqual(launcher.launch(self.prefix), 0)
        args, kwargs = run.call_args
        self.assertEqual(args[0], [
            str(self.release / ".venv/Scripts/pythonw.exe"), str(self.release / "harmony_gui.py"),
        ])
        self.assertEqual(kwargs["cwd"], self.release)
        self.assertEqual(kwargs['env']['MSYS2_ROOT'], str(self.mingw.parent.parent))
        self.assertTrue(kwargs["env"]["PATH"].startswith(
            str(self.release / ".venv/Scripts") + os.pathsep + str(self.mingw)
        ))

    def test_gui_failure_points_to_log(self):
        with patch.object(launcher, "installation_lock", return_value=nullcontext()), patch.object(
            launcher.subprocess, "run", return_value=subprocess.CompletedProcess([], 1)
        ):
            with self.assertRaisesRegex(RuntimeError, "Log:"):
                launcher.launch(self.prefix)

    def test_custom_msys_root_reaches_the_qemu_environment(self):
        from harmony.runtime import windows_qemu_environment

        msys = self.mingw.parent.parent
        (msys / 'usr/bin').mkdir(parents=True)
        with patch.dict(os.environ, {'MSYS2_ROOT': str(self.prefix / 'stale-msys')}), patch.object(
            launcher, 'installation_lock', return_value=nullcontext()
        ), patch.object(launcher.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)) as run:
            launcher.launch(self.prefix)
        environment = run.call_args.kwargs['env']
        self.assertEqual(environment['MSYS2_ROOT'], str(msys))
        updated = windows_qemu_environment(environment)
        self.assertTrue(updated['PATH'].startswith(str(self.mingw) + os.pathsep + str(msys / 'usr/bin')))

    def test_pending_transaction_is_recovered_before_launch(self):
        journal = self.prefix / '.install-transaction.json'
        journal.write_text('pending')
        def recover_or_launch(command, **kwargs):
            if '--recover' in command:
                journal.unlink()
            else:
                self.assertFalse(journal.exists())
            return subprocess.CompletedProcess(command, 0)
        with patch.object(launcher, 'installation_lock', return_value=nullcontext()) as lock, patch.object(
            launcher.subprocess, 'run', side_effect=recover_or_launch
        ) as run:
            self.assertEqual(launcher.launch(self.prefix), 0)
        self.assertEqual(lock.call_args_list[0].kwargs, {'exclusive': True})
        self.assertEqual(run.call_count, 2)

    def test_failed_recovery_does_not_launch_gui(self):
        (self.prefix / '.install-transaction.json').write_text('pending')
        with patch.object(launcher, 'installation_lock', return_value=nullcontext()), patch.object(
            launcher.subprocess, 'run', side_effect=subprocess.CalledProcessError(1, 'recover')
        ) as run:
            with self.assertRaises(subprocess.CalledProcessError):
                launcher.launch(self.prefix)
        self.assertEqual(run.call_count, 1)

    def test_native_lock_closes_its_handle(self):
        kernel = Mock()
        kernel.CreateFileW.return_value = 123
        with patch.object(launcher, "os", SimpleNamespace(name="nt")), patch.object(
            launcher.ctypes, "WinDLL", return_value=kernel, create=True
        ):
            with launcher.installation_lock(self.prefix):
                kernel.CloseHandle.assert_not_called()
        kernel.CloseHandle.assert_called_once_with(123)

    def test_native_lock_refuses_exclusive_installer(self):
        kernel = Mock()
        kernel.CreateFileW.return_value = ctypes.c_void_p(-1).value
        with patch.object(launcher, "os", SimpleNamespace(name="nt")), patch.object(
            launcher.ctypes, "WinDLL", return_value=kernel, create=True
        ):
            with self.assertRaises(RuntimeError):
                with launcher.installation_lock(self.prefix):
                    self.fail("An unavailable lock must not allow launch")
        kernel.CloseHandle.assert_not_called()


@unittest.skipUnless(PWSH, "Set KURUMI_TEST_PWSH or install PowerShell to run script tests")
class PowerShellInstallerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.environment = dict(os.environ)
        self.environment.update(
            XDG_DATA_HOME=self.temporary.name,
            XDG_CACHE_HOME=self.temporary.name,
            XDG_CONFIG_HOME=self.temporary.name,
            KURUMI_TEST_SCRIPT=str(ROOT / "install.ps1"),
        )

    def run_pwsh(self, *arguments):
        return subprocess.run(
            [PWSH, "-NoProfile", *arguments], env=self.environment,
            text=True, capture_output=True, timeout=30,
        )

    def test_parser_accepts_installer(self):
        result = self.run_pwsh("-Command", (
            "$tokens=$null; $errors=$null; "
            "[System.Management.Automation.Language.Parser]::ParseFile("
            "$env:KURUMI_TEST_SCRIPT,[ref]$tokens,[ref]$errors)>$null; "
            "if($errors.Count){$errors | Out-String | Write-Error; exit 1}"
        ))
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_dry_run_does_not_create_installation(self):
        destination = Path(self.temporary.name) / "Kurumi"
        result = self.run_pwsh("-File", str(ROOT / "install.ps1"), "-DryRun", "-Prefix", str(destination))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("No Huawei SDK", result.stdout)
        self.assertFalse(destination.exists())

    def test_invalid_parameters_fail_without_installing(self):
        for options in (("-Jobs", "0"), ("-Ref", "../main"), ("-Prefix", "relative"), ("-Prefix", "/tmp/kurumi with spaces")):
            with self.subTest(options=options):
                result = self.run_pwsh("-File", str(ROOT / "install.ps1"), "-DryRun", *options)
                self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
