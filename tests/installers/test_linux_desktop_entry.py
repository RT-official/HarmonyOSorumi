from __future__ import annotations

from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = (ROOT / 'install.sh').read_text()
DESKTOP_WRITER = SCRIPT.split('"$prefix/current/gui/assets/harmony-emulator.png" <<\'PY\'\n', 1)[1].split('\nPY\n', 1)[0]


class DesktopEntryTests(unittest.TestCase):
    def write_entry(self, command, desktop, icon='/tmp/kurumi/current/gui/assets/harmony-emulator.png'):
        return subprocess.run([sys.executable, '-', str(command), str(desktop), str(icon)], input=DESKTOP_WRITER,
                              text=True, capture_output=True, timeout=10)

    def test_line_breaks_are_rejected_without_creating_entry(self):
        with tempfile.TemporaryDirectory() as directory:
            desktop = Path(directory) / 'kurumi.desktop'
            for command in ('/tmp/bin\nname/kurumi', '/tmp/bin\rname/kurumi'):
                result = self.write_entry(command, desktop)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(desktop.exists())

    def test_exec_value_escapes_both_desktop_entry_layers(self):
        with tempfile.TemporaryDirectory() as directory:
            desktop = Path(directory) / 'kurumi.desktop'
            result = self.write_entry('/tmp/a"b$c`d\\e%f/kurumi', desktop)
            self.assertEqual(result.returncode, 0, result.stderr)
            line = next(line for line in desktop.read_text().splitlines() if line.startswith('Exec='))
            self.assertEqual(line, 'Exec=/bin/bash -- "/tmp/a\\\\"b\\\\$c\\\\`d\\\\\\\\e%%f/kurumi"')

    def test_entry_matches_emulator_window_and_uses_the_project_icon(self):
        with tempfile.TemporaryDirectory() as directory:
            desktop = Path(directory) / 'kurumi.desktop'
            result = self.write_entry('/tmp/bin/kurumi', desktop, r'/tmp/back\slash/logo.png')
            self.assertEqual(result.returncode, 0, result.stderr)
            lines = desktop.read_text().splitlines()
            self.assertIn(r'Icon=/tmp/back\\slash/logo.png', lines)
            self.assertIn('StartupWMClass=kurumi', lines)

    @unittest.skipUnless(sys.platform.startswith('linux') and Path('/usr/bin/python3').is_file(), 'Linux desktop integration')
    def test_gio_launches_paths_with_special_characters(self):
        probe = subprocess.run(['/usr/bin/python3', '-c', 'from gi.repository import Gio'], capture_output=True, timeout=10)
        if probe.returncode:
            self.skipTest('System Python GIO bindings are unavailable')
        launch = '''
from pathlib import Path
import sys
import time
from gi.repository import Gio
app = Gio.DesktopAppInfo.new_from_filename(sys.argv[1])
assert app is not None
app.launch([], None)
marker = Path(sys.argv[2])
deadline = time.monotonic() + 5
while not marker.exists() and time.monotonic() < deadline:
    time.sleep(0.01)
assert marker.read_text() == 'launched'
'''
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for index, name in enumerate(('plain', 'with spaces', 'dollar$', 'quote"', 'back`tick',
                                          'back\\slash', 'percent%U', 'all "$`\\% together', 'acentua\u00e7\u00e3o')):
                with self.subTest(name=name):
                    parent = root / name
                    parent.mkdir()
                    marker = root / f'launched-{index}'
                    command = parent / 'kurumi'
                    command.write_text('#!/bin/sh\nprintf launched > ' + shlex.quote(str(marker)) + '\n')
                    command.chmod(0o755)
                    desktop = root / 'kurumi.desktop'
                    result = self.write_entry(command, desktop)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    result = subprocess.run(['/usr/bin/python3', '-c', launch, str(desktop), str(marker)],
                                            text=True, capture_output=True, timeout=10)
                    self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
