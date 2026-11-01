from __future__ import annotations

import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from harmony.paths import ProjectPaths
from harmony.runtime import start_device_toolbar
from harmony.state import RuntimeState


class DeviceToolbarRuntimeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.paths = ProjectPaths(root=root)
        self.paths.logs.mkdir()
        self.state = RuntimeState(1234, root / "device.json", 8712, 9712)
        self.stack.enter_context(patch("harmony.runtime.sys.platform", "linux"))
        self.stack.enter_context(patch.dict("os.environ", {"DISPLAY": ":99"}))
        self.which = self.stack.enter_context(patch("harmony.runtime.shutil.which", return_value="/usr/bin/wmctrl"))
        self.find_spec = self.stack.enter_context(patch("harmony.runtime.importlib.util.find_spec", return_value=object()))
        self.spawn = self.stack.enter_context(patch("harmony.runtime.subprocess.Popen"))

    def test_launches_the_toolbar_with_the_instance_endpoint(self) -> None:
        start_device_toolbar(self.paths, self.state)
        args, kwargs = self.spawn.call_args
        self.assertEqual(args[0][1:], [
            "-m", "gui.device_toolbar", "--pid", "1234", "--port", "8712",
        ])
        self.assertEqual(kwargs["cwd"], self.paths.root)
        self.assertTrue(kwargs["start_new_session"])
        self.assertTrue(kwargs["close_fds"])

    def test_does_not_launch_on_other_platforms(self) -> None:
        for platform in ("win32", "darwin"):
            with self.subTest(platform=platform), patch("harmony.runtime.sys.platform", platform):
                start_device_toolbar(self.paths, self.state)
        self.spawn.assert_not_called()

    def test_does_not_launch_without_a_display(self) -> None:
        with patch.dict("os.environ", {"DISPLAY": ""}):
            start_device_toolbar(self.paths, self.state)
        self.spawn.assert_not_called()

    def test_does_not_launch_without_wmctrl(self) -> None:
        self.which.return_value = None
        start_device_toolbar(self.paths, self.state)
        self.spawn.assert_not_called()

    def test_does_not_launch_without_gui_dependencies(self) -> None:
        self.find_spec.return_value = None
        start_device_toolbar(self.paths, self.state)
        self.spawn.assert_not_called()

    def test_optional_toolbar_failure_does_not_abort_the_guest(self) -> None:
        self.spawn.side_effect = OSError("No executable")
        with patch("harmony.runtime.sys.stderr") as stderr:
            start_device_toolbar(self.paths, self.state)
        self.assertTrue(stderr.write.called)


if __name__ == "__main__":
    unittest.main()
