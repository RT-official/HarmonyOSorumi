from __future__ import annotations

import ast
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


class InstallerTests(unittest.TestCase):
    def run_installer(self, *arguments: str, piped: bool = False):
        if piped:
            return subprocess.run(
                ["bash", "-s", "--", *arguments], input=(ROOT / "install.sh").read_text(),
                text=True, capture_output=True,
            )
        return subprocess.run(
            ["bash", str(ROOT / "install.sh"), *arguments],
            text=True, capture_output=True,
        )

    def test_bash_syntax(self):
        subprocess.run(["bash", "-n", str(ROOT / "install.sh")], check=True)

    def test_help_does_not_install(self):
        result = self.run_installer("--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("--dry-run", result.stdout)

    def test_dry_run_preserves_destination(self):
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "kurumi"
            result = self.run_installer("--dry-run", "--prefix", str(destination), "--jobs", "2")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Distribution: Ubuntu 24.04", result.stdout)
            self.assertIn("Build jobs: 2", result.stdout)
            self.assertFalse(destination.exists())

    def test_fedora_dry_run_uses_supported_python_for_newer_system_python(self):
        script = (ROOT / "install.sh").read_text().replace(
            "    . /etc/os-release\n",
            '    ID=fedora\n    VERSION_ID=42\n    PRETTY_NAME="Fedora Linux 42"\n',
        )
        with tempfile.TemporaryDirectory() as directory:
            fake_python = Path(directory) / "python3"
            fake_python.write_text("#!/bin/sh\nprintf '3.15.2\\n'\n")
            fake_python.chmod(0o755)
            environment = dict(os.environ, PATH=directory + os.pathsep + os.environ["PATH"])
            result = subprocess.run(
                ["bash", "-s", "--", "--dry-run"], input=script, env=environment,
                text=True, capture_output=True,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Distribution: Fedora 42", result.stdout)
        self.assertIn("Python: python3.14", result.stdout)

    def test_supported_python_selection(self):
        definitions = (ROOT / "install.sh").read_text().rsplit('main "$@"', 1)[0]
        result = subprocess.run(
            ["bash"], input=definitions + """
select_supported_python 3.14.2
select_supported_python 3.15.2
select_supported_python 3.12.9
""", text=True, capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["3.14", "3.14", "3.12"])

    def test_fedora_installs_selected_python_development_headers(self):
        script = (ROOT / "install.sh").read_text()
        self.assertIn('"$python_package" "$python_devel_package"', script)
        self.assertIn('python_devel_package="${python_package}-devel"', script)

    def test_native_python_build_headers_are_requested(self):
        script = (ROOT / "install.sh").read_text()
        self.assertIn("python3 python3-dev python3-venv", script)
        self.assertIn("python3 python3-devel python3-pip", script)

    def test_piped_dry_run(self):
        result = self.run_installer("--dry-run", "--jobs", "1", piped=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("No Huawei SDK", result.stdout)

    def test_invalid_arguments(self):
        for arguments in (
            ("--unknown",), ("--jobs",), ("--ref", "--dry-run"),
            ("--jobs", "0"), ("--jobs", "-1"), ("--jobs", "1;touch /tmp/bad"),
            ("--prefix", "/"), ("--prefix", "relative"),
            ("--prefix", "/tmp/kurumi with spaces"), ("--prefix", "/tmp/kurumi:build"),
            ("--prefix", "/tmp/line\nbreak"), ("--ref", "../main"),
            ("--ref", "-main"),
        ):
            with self.subTest(arguments=arguments):
                result = self.run_installer(*arguments, "--dry-run")
                self.assertNotEqual(result.returncode, 0)

    def test_embedded_python_syntax(self):
        script = (ROOT / "install.sh").read_text()
        for block in script.split("<<'PY'\n")[1:]:
            ast.parse(block.split("\nPY\n", 1)[0])

    def test_package_detection_respects_architecture_and_status(self):
        definitions = (ROOT / "install.sh").read_text().rsplit('main "$@"', 1)[0]
        cases = (
            ("amd64 install ok installed\ni386 install ok installed\n", 0, True),
            ("i386 install ok installed\namd64 install ok installed\n", 0, True),
            ("all install ok installed\n", 0, True),
            ("amd64 install ok installed\n", 0, True),
            ("i386 install ok installed\n", 0, False),
            ("amd64 deinstall ok config-files\ni386 install ok installed\n", 0, False),
            ("amd64 install ok unpacked\n", 0, False),
            ("", 1, False),
            ("amd64 install ok installed\n", 1, False),
        )
        with tempfile.TemporaryDirectory() as directory:
            query = Path(directory) / "dpkg-query"
            query.write_text(
                '#!/bin/sh\nprintf "%s" "$KURUMI_TEST_DPKG_OUTPUT"\n'
                'exit "$KURUMI_TEST_DPKG_STATUS"\n'
            )
            query.chmod(0o755)
            for output, status, expected in cases:
                with self.subTest(output=output, status=status):
                    environment = dict(
                        os.environ, PATH=directory + os.pathsep + os.environ["PATH"],
                        KURUMI_TEST_DPKG_OUTPUT=output, KURUMI_TEST_DPKG_STATUS=str(status),
                    )
                    result = subprocess.run(
                        ["bash"], input=definitions + "\npackage_installed fixture\n",
                        env=environment, text=True, capture_output=True,
                    )
                    self.assertEqual(result.returncode == 0, expected, result.stderr)

    def test_rpm_package_detection(self):
        definitions = (ROOT / "install.sh").read_text().rsplit('main "$@"', 1)[0]
        with tempfile.TemporaryDirectory() as directory:
            rpm = Path(directory) / "rpm"
            rpm.write_text('#!/bin/sh\nexit "$KURUMI_TEST_RPM_STATUS"\n')
            rpm.chmod(0o755)
            for status, expected in ((0, True), (1, False)):
                with self.subTest(status=status):
                    environment = dict(
                        os.environ,
                        PATH=directory + os.pathsep + os.environ["PATH"],
                        KURUMI_TEST_RPM_STATUS=str(status),
                    )
                    result = subprocess.run(
                        ["bash"], input=definitions + "\npackage_format=rpm; package_installed fixture\n",
                        env=environment, text=True, capture_output=True,
                    )
                    self.assertEqual(result.returncode == 0, expected, result.stderr)


    def test_install_and_repeat_without_network_or_compilation(self):
        import shutil
        import textwrap

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            repository = base / "fixture"
            repository.mkdir()
            required = (
                "harmony_gui.py", "requirements-gui.txt", "scripts/setup_qemu_worktree.py",
                "scripts/build_qemu.py", "scripts/validate_installation.py", "scripts/publish_installation.py", "hdc/build.py", "assets/browser/KurumiBrowser.hap",
            )
            for relative in required:
                path = repository / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text((ROOT / relative).read_text() if relative == 'scripts/publish_installation.py' else "fixture\n")
            git = shutil.which("git")
            subprocess.run([git, "init", "-q", str(repository)], check=True)
            subprocess.run([git, "-C", str(repository), "add", "."], check=True)
            subprocess.run([
                git, "-C", str(repository), "-c", "user.name=Test", "-c",
                "user.email=test@example.invalid", "commit", "-qm", "fixture",
            ], check=True)
            subprocess.run([git, "-C", str(repository), "branch", "-M", "main"], check=True)
            tools = base / "tools"
            tools.mkdir()
            scripts = {
                "psutil.py": "def process_iter(*args, **kwargs):\n    return []\n",
                "id": "#!/bin/sh\necho 1000\n",
                "dpkg-query": "#!/bin/sh\nprintf 'amd64 install ok installed\\ni386 install ok installed\\n'\n",
                "git": (
                    "#!/usr/bin/python3\nimport os,sys\n"
                    "args=sys.argv[1:]\n"
                    f"args=[{str(repository)!r} if x=='https://github.com/RT-official/HarmonyOSorumi.git' else x for x in args]\n"
                    "if 'get-url' in args:\n print('https://github.com/RT-official/HarmonyOSorumi.git'); sys.exit(0)\n"
                    f"os.execv({git!r},[{git!r},*args])\n"
                ),
            }
            python_stub = textwrap.dedent("""\
                import os
                from pathlib import Path
                import sys
                args = sys.argv[1:]
                if args[:2] == ["-m", "venv"]:
                    target = Path(args[2]) / "bin/python"
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(Path(__file__).read_text())
                    target.chmod(0o755)
                elif args[:2] == ["-m", "pip"]:
                    pass
                elif args and args[0] in ("scripts/setup_qemu_worktree.py", "scripts/build_qemu.py", "hdc/build.py"):
                    for name in ("workspace/qemu-7.1/build/qemu-system-x86_64",
                                 "workspace/qemu-7.1/build/qemu-img", "hdc/bin/linux/hdc"):
                        path = Path(name)
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_text("#!/bin/sh\\necho fixture-version\\n")
                        path.chmod(0o755)
                elif args and (args[0] == "-c" or args[0].endswith("scripts/validate_installation.py")):
                    if args[0].endswith("scripts/validate_installation.py") and os.environ.get("KURUMI_TEST_UNHEALTHY"):
                        sys.exit(1)
                else:
                    os.execv(REAL_PYTHON, [REAL_PYTHON, *args])
                """).replace("REAL_PYTHON", repr(sys.executable))
            scripts["python3"] = "#!/usr/bin/python3\n" + python_stub
            for name, content in scripts.items():
                path = tools / name
                path.write_text(content)
                path.chmod(0o755)
            prefix = base / "install"
            global_config = base / 'gitconfig'
            global_config.write_text('[core]\n\tautocrlf = true\n')
            environment = dict(os.environ, PATH=str(tools) + os.pathsep + os.environ["PATH"],
                               GIT_CONFIG_GLOBAL=str(global_config),
                               PYTHONPATH=str(tools),
                               XDG_DATA_HOME=str(base / "share"),
                               XDG_BIN_HOME=str(base / "bin"))
            command = ["bash", str(ROOT / "install.sh"), "--prefix", str(prefix), "--jobs", "1"]
            for _ in range(2):
                result = subprocess.run(command, env=environment, text=True, capture_output=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                if _ == 1:
                    self.assertIn("without rebuilding", result.stdout)
                marker = prefix / "data/runtime/instance-marker"
                if marker.exists():
                    self.assertEqual(marker.read_text(), "preserved")
                marker.write_text("preserved")
            self.assertTrue((prefix / "current/runtime").is_symlink())
            self.assertTrue((base / "bin/kurumi").is_symlink())
            self.assertTrue((base / "share/applications/kurumi.desktop").is_file())
            self.assertEqual(len(list((prefix / "versions").iterdir())), 1)
            self.assertNotIn(b'\r\n', (prefix / 'current/scripts/publish_installation.py').read_bytes())
            self.assertEqual(global_config.read_text(), '[core]\n\tautocrlf = true\n')
            result = subprocess.run(command, env=dict(environment, KURUMI_TEST_UNHEALTHY="1"), text=True, capture_output=True, timeout=30)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Refusing to rebuild an active version", result.stdout + result.stderr)
            self.assertEqual(marker.read_text(), "preserved")

            # Installing a new revision must not depend on the old interpreter.
            (repository / 'harmony_gui.py').write_text('new revision\n')
            subprocess.run([git, '-C', str(repository), 'add', '.'], check=True)
            subprocess.run([git, '-C', str(repository), '-c', 'user.name=Test', '-c',
                            'user.email=test@example.invalid', 'commit', '-qm', 'update'], check=True)
            (prefix / 'current/.venv/bin/python').unlink()
            result = subprocess.run(command, env=environment, text=True, capture_output=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(len(list((prefix / 'versions').iterdir())), 2)
            self.assertEqual(marker.read_text(), 'preserved')
            complete = prefix / "current/.kurumi-build-complete"
            interpreter = prefix / "current/.venv/bin/python"
            original_interpreter = interpreter.read_bytes()
            for content in (None, '', 'partial'):
                if content is None:
                    complete.unlink()
                else:
                    complete.write_text(content)
                result = subprocess.run(command, env=environment, text=True, capture_output=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn('without rebuilding', result.stdout)
                self.assertEqual(interpreter.read_bytes(), original_interpreter)
                self.assertEqual(complete.read_text().strip(), (prefix / 'current').resolve().name)
            (prefix / "current/harmony_gui.py").write_text("user changes\n")
            result = subprocess.run(command, env=environment, text=True, capture_output=True, timeout=30)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("local changes", result.stdout + result.stderr)
            self.assertEqual(marker.read_text(), "preserved")



if __name__ == "__main__":
    unittest.main()
