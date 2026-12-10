from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest

from harmony.runtime import runtime_transition


class RuntimeTransitionTests(unittest.TestCase):
    def test_runtime_lock_excludes_another_process_and_then_releases(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        state_file = Path(directory) / 'state.json'
        paths = SimpleNamespace(state_file=state_file)
        code = (
            'from pathlib import Path; from types import SimpleNamespace; import sys\n'
            'from harmony.runtime import runtime_transition, RuntimePreparationError\n'
            'try:\n'
            '    with runtime_transition(SimpleNamespace(state_file=Path(sys.argv[1]))):\n'
            '        pass\n'
            'except RuntimePreparationError as error:\n'
            '    sys.exit(str(error))\n'
        )
        command = [sys.executable, '-c', code, str(state_file)]
        with runtime_transition(paths):
            blocked = subprocess.run(command, capture_output=True, text=True, timeout=10)
        self.assertNotEqual(blocked.returncode, 0)
        self.assertIn('another operation may be in progress', blocked.stderr)
        subprocess.run(command, check=True, timeout=10)
