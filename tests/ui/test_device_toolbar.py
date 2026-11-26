from __future__ import annotations

import queue
import subprocess
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from gui.device_toolbar import DeviceToolbar


class DeviceToolbarTests(unittest.TestCase):
    def setUp(self) -> None:
        self.toolbar = DeviceToolbar.__new__(DeviceToolbar)
        self.toolbar.stop = threading.Event()
        self.toolbar.port = 8712
        self.toolbar.binary = Path("hdc")
        self.toolbar.shell = Mock()

    def test_power_suspends_an_active_screen(self) -> None:
        self.toolbar.shell.side_effect = [
            "ScreenPowerState: 0", "SuspendDevice is called", "ScreenPowerState: 3",
        ]
        self.assertEqual(self.toolbar.toggle_power(), "Screen off")
        self.assertEqual(self.toolbar.shell.call_args_list[1].args, ("power-shell suspend",))

    def test_power_wakes_a_suspended_screen(self) -> None:
        self.toolbar.shell.side_effect = [
            "ScreenPowerState: 3", "WakeupDevice is called", "ScreenPowerState: 0",
        ]
        self.assertEqual(self.toolbar.toggle_power(), "Screen on")
        self.assertEqual(self.toolbar.shell.call_args_list[1].args, ("power-shell wakeup",))

    def test_power_rejects_unknown_screen_state(self) -> None:
        for output in ("", "ScreenPowerState: 2"):
            with self.subTest(output=output):
                self.toolbar.shell.return_value = output
                with self.assertRaises(RuntimeError):
                    self.toolbar.toggle_power()

    def test_power_does_not_report_success_without_state_change(self) -> None:
        self.toolbar.shell.return_value = "ScreenPowerState: 0"
        self.toolbar.stop.set()
        with self.assertRaisesRegex(RuntimeError, "did not change"):
            self.toolbar.toggle_power()

    def test_recent_apps_uses_current_display_dimensions(self) -> None:
        for width, height in ((1344, 2772), (1920, 1080)):
            with self.subTest(width=width, height=height):
                self.toolbar.shell.side_effect = [
                    f"[DISPLAY INFO]\nWidth: {width}\nHeight: {height}", "ok",
                ]
                self.toolbar.recent_apps()
                self.toolbar.shell.assert_called_with(
                    f"uinput -T -m {width // 2} {height - 12} "
                    f"{width // 2} {height // 2} -k 700 500"
                )

    def test_recent_apps_rejects_missing_or_invalid_dimensions(self) -> None:
        for output in ("", "[DISPLAY INFO]\nWidth: 0\nHeight: 0"):
            with self.subTest(output=output):
                self.toolbar.shell.return_value = output
                with self.assertRaises(RuntimeError):
                    self.toolbar.recent_apps()

    def test_shell_detects_guest_errors_with_zero_exit_code(self) -> None:
        for output in ("[Fail] no target", "/bin/sh: uinput: not found", "permission denied"):
            with self.subTest(output=output), patch(
                "gui.device_toolbar.run_hdc",
                return_value=subprocess.CompletedProcess([], 0, output, ""),
            ):
                with self.assertRaises(RuntimeError):
                    DeviceToolbar.shell(self.toolbar, "uinput")

    def test_commands_are_disabled_while_busy_or_disconnected(self) -> None:
        self.toolbar.executor = Mock()
        for connected, busy in ((False, False), (True, True)):
            self.toolbar.connected = connected
            self.toolbar.busy = busy
            self.toolbar.command("Power", operation=self.toolbar.toggle_power)
        self.toolbar.executor.submit.assert_not_called()

    def test_worker_reports_failure_without_losing_the_result(self) -> None:
        self.toolbar.connected = True
        self.toolbar.busy = False
        self.toolbar.results = queue.Queue()
        self.toolbar.executor = ThreadPoolExecutor(max_workers=1)
        operation = Mock(side_effect=RuntimeError("Device unavailable"))
        try:
            self.toolbar.command("Power", operation=operation)
        finally:
            self.toolbar.executor.shutdown(wait=True)
        self.assertEqual(self.toolbar.results.get_nowait(), ("done", "Device unavailable"))


if __name__ == "__main__":
    unittest.main()
