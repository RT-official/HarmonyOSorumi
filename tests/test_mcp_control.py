from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from gui.backend import EmulatorBackend, RuntimeSnapshot
from gui.imgui_app import HarmonyEmulatorApp
from gui.mcp_control import CommandBridge, CONTROL_ACTIONS, GUEST_ACTIONS, WORKSPACE_COMMANDS, ManagerControl
from gui.research_tools import RESEARCH_TOOL_BY_KEY
from gui.store import GuiStore, InstanceRecord
from imgui_bundle import imgui


class BridgeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.handler = Mock(return_value={'ok': True})
        self.bridge = CommandBridge(self.handler, timeout=0.1)

    async def asyncTearDown(self):
        self.bridge.close()

    async def request(self, action, arguments=None):
        task = asyncio.create_task(self.bridge.request(action, arguments))
        await asyncio.sleep(0)
        self.bridge.drain()
        return await task

    async def test_disabled_by_default(self):
        with self.assertRaisesRegex(RuntimeError, 'disabled'):
            await self.bridge.request('state')
        self.handler.assert_not_called()

    async def test_reads_run_on_the_owner_thread(self):
        self.bridge.enable()
        self.handler.side_effect = lambda *_: {'thread': threading.get_ident()}
        self.assertEqual(await self.request('state'), {'thread': threading.get_ident()})

    async def test_all_control_actions_require_local_permission(self):
        self.bridge.enable()
        for action in sorted(CONTROL_ACTIONS):
            with self.subTest(action=action), self.assertRaises(PermissionError):
                await self.request(action)
        self.handler.assert_not_called()

    async def test_revocation_rejects_queued_control(self):
        self.bridge.enable()
        self.bridge.control_enabled = True
        task = asyncio.create_task(self.bridge.request('navigate', {'page': 'About'}))
        await asyncio.sleep(0)
        self.bridge.control_enabled = False
        self.bridge.drain()
        with self.assertRaises(PermissionError):
            await task
        self.handler.assert_not_called()

    async def test_guest_access_is_independent_and_applies_to_all_guest_actions(self):
        self.bridge.enable()
        self.bridge.control_enabled = True
        for action in sorted(GUEST_ACTIONS):
            with self.subTest(action=action), self.assertRaises(PermissionError):
                await self.request(action)
        self.handler.assert_not_called()
        self.bridge.control_enabled = False
        self.bridge.guest_enabled = True
        self.assertEqual(await self.request('runtime'), {'ok': True})

    async def test_revocation_rejects_queued_guest_requests(self):
        self.bridge.enable()
        self.bridge.guest_enabled = True
        task = asyncio.create_task(self.bridge.request('ui-action', {}))
        await asyncio.sleep(0)
        self.bridge.guest_enabled = False
        self.bridge.drain()
        with self.assertRaisesRegex(PermissionError, 'Guest access'):
            await task
        self.handler.assert_not_called()

    async def test_expired_requests_never_execute(self):
        self.bridge.enable()
        with self.assertRaisesRegex(RuntimeError, 'deadline'):
            await self.bridge.request('state')
        self.bridge.drain()
        self.handler.assert_not_called()

    async def test_every_protected_action_requires_its_own_permission(self):
        self.bridge.enable()
        groups = {'control_enabled': CONTROL_ACTIONS, 'guest_enabled': GUEST_ACTIONS,
                  'workspace_enabled': WORKSPACE_COMMANDS}
        for permission, actions in groups.items():
            for action in sorted(actions):
                with self.subTest(permission=permission, action=action):
                    self.handler.reset_mock()
                    for name in groups:
                        setattr(self.bridge, name, name != permission)
                    with self.assertRaises(PermissionError):
                        await self.request(action)
                    self.handler.assert_not_called()
                    for name in groups:
                        setattr(self.bridge, name, name == permission)
                    self.assertEqual(await self.request(action), {'ok': True})
                    self.handler.assert_called_once_with(action, {})

    async def test_queued_workspace_action_is_rejected_after_revocation(self):
        self.bridge.enable()
        self.bridge.workspace_enabled = True
        task = asyncio.create_task(self.bridge.request('workspace-note', {}))
        await asyncio.sleep(0)
        self.bridge.workspace_enabled = False
        self.bridge.drain()
        with self.assertRaisesRegex(PermissionError, 'Workspace access'):
            await task
        self.handler.assert_not_called()

    async def test_close_resets_permissions_before_reopening(self):
        self.bridge.enable()
        self.bridge.control_enabled = self.bridge.guest_enabled = self.bridge.workspace_enabled = True
        self.bridge.close()
        self.bridge.enable()
        for action in ('navigate', 'ui-action', 'workspace-note'):
            with self.subTest(action=action), self.assertRaises(PermissionError):
                await self.request(action)
        self.handler.assert_not_called()

    async def test_cancelled_requests_never_execute(self):
        self.bridge.enable()
        task = asyncio.create_task(self.bridge.request('state'))
        await asyncio.sleep(0)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.bridge.drain()
        self.handler.assert_not_called()

    async def test_stop_rejects_pending_requests_and_resets_permission(self):
        self.bridge.enable()
        self.bridge.control_enabled = True
        self.bridge.guest_enabled = True
        self.bridge.workspace_enabled = True
        task = asyncio.create_task(self.bridge.request('state'))
        await asyncio.sleep(0)
        self.bridge.close()
        with self.assertRaisesRegex(RuntimeError, 'stopped'):
            await task
        self.assertFalse(self.bridge.control_enabled)
        self.assertFalse(self.bridge.guest_enabled)
        self.assertFalse(self.bridge.workspace_enabled)

    async def test_handler_failure_does_not_break_subsequent_requests(self):
        self.bridge.enable()
        self.handler.side_effect = [ValueError('bad selection'), {'ok': True}]
        with self.assertRaises(ValueError):
            await self.request('state')
        self.assertEqual(await self.request('state'), {'ok': True})

    async def test_unknown_actions_are_rejected_before_queueing(self):
        self.bridge.enable()
        for action in ('shell', 'workspace-write-note'):
            with self.subTest(action=action), self.assertRaises(ValueError):
                await self.bridge.request(action)

    async def test_queue_is_bounded(self):
        self.bridge.timeout = 1
        self.bridge.enable()
        tasks = [asyncio.create_task(self.bridge.request('state')) for _ in range(64)]
        await asyncio.sleep(0)
        with self.assertRaisesRegex(RuntimeError, 'full'):
            await self.bridge.request('state')
        self.bridge.close()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def test_draining_from_another_thread_is_rejected(self):
        with self.assertRaisesRegex(RuntimeError, 'GUI thread'):
            await asyncio.to_thread(self.bridge.drain)


class ManagerControlTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        store = GuiStore(root)
        backend = EmulatorBackend(root, store)
        with patch('gui.imgui_app.GuiStore', return_value=store), \
             patch('gui.imgui_app.EmulatorBackend', return_value=backend), \
             patch.object(HarmonyEmulatorApp, '_reload_data'), \
             patch.object(HarmonyEmulatorApp, '_request_status'):
            self.app = HarmonyEmulatorApp()
        self.app.root = root
        self.app.instances = [InstanceRecord('device', 'Test device', str(root / 'device.ini'))]
        self.control = self.app.mcp_controller

    def test_queries_exclude_local_config_paths(self):
        instances = self.control.handle('instances', {})['instances']
        self.assertEqual(instances[0]['id'], 'device')
        self.assertNotIn('config', instances[0])
        self.assertEqual(len(self.control.handle('research-tools', {})['tools']), 17)

    def test_navigation_and_selection_follow_registered_instances(self):
        self.app.search = 'stale'
        self.assertEqual(self.control.handle('navigate', {'page': 'Research'})['page'], 'Research')
        self.assertEqual(self.app.search, '')
        self.assertEqual(self.control.handle('select-instance', {'instance_id': 'device'})['detail_instance_id'], 'device')
        with self.assertRaises(ValueError):
            self.control.handle('select-instance', {'instance_id': 'unknown'})

    def test_opening_research_uses_the_normal_gui_callback(self):
        self.app._open_research_tool = Mock()
        self.control.handle('open-research', {'instance_id': 'device', 'tool': 'memory'})
        self.app._open_research_tool.assert_called_once_with('memory', self.app.instances[0])

    def test_unrelated_dialogs_are_not_dismissed(self):
        self.app.modal_name = 'Delete Instance'
        for action, arguments in (('navigate', {'page': 'About'}), ('close-research', {})):
            with self.subTest(action=action), self.assertRaises(RuntimeError):
                self.control.handle(action, arguments)
        self.assertEqual(self.app.modal_name, 'Delete Instance')

    def test_filter_uses_the_same_callback_and_validates_limits(self):
        self.app.modal_name = 'Research Tool'
        self.app.modal_payload = (RESEARCH_TOOL_BY_KEY['processes'], self.app.instances[0])
        self.app._filter_processes = Mock()
        self.control.handle('filter-research', {'query': 'hdc', 'option': 1})
        self.app._filter_processes.assert_called_once_with(RESEARCH_TOOL_BY_KEY['processes'])
        for arguments in ({'query': 'x' * 513}, {'option': -1}, {'option': True}):
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                self.control.handle('filter-research', arguments)

    def test_proxy_filter_updates_its_dedicated_selector(self):
        self.app.modal_name = 'Research Tool'
        self.app.modal_payload = (RESEARCH_TOOL_BY_KEY['http-proxy'], self.app.instances[0])
        state = self.control.handle('filter-research', {'query': 'example', 'option': 2})
        self.assertEqual(self.app.http_proxy_protocol, 2)
        self.assertEqual(state['research_option'], 2)

    def test_defaults_are_off_and_runtime_is_a_gui_snapshot(self):
        self.assertFalse(self.app.mcp.active)
        self.assertFalse(self.app.mcp_allow_control)
        self.assertFalse(self.app.mcp_allow_guest)
        self.app.status_snapshot = RuntimeSnapshot(True, config=self.app.instances[0].config)
        state = self.control.state()['runtime']
        self.assertEqual(state['instance_id'], 'device')
        self.assertEqual(state['source'], 'GUI status snapshot')

    def test_settings_and_deferred_popup_close_render_without_crashing(self):
        imgui.create_context()
        try:
            io = imgui.get_io()
            io.display_size = (1400, 900)
            io.delta_time = 1 / 60
            io.set_ini_filename('')
            io.backend_flags |= imgui.BackendFlags_.renderer_has_textures
            self.app.mcp_error = 'Install requirements-mcp.txt in the GUI environment to enable MCP'
            imgui.new_frame()
            imgui.begin('Settings')
            self.app._render_mcp_settings()
            imgui.end()
            self.app.modal_name = 'Research Tool'
            self.app.modal_payload = (RESEARCH_TOOL_BY_KEY['processes'], self.app.instances[0])
            self.assertTrue(self.control.handle('close-research', {})['close_pending'])
            imgui.open_popup('Research Tool')
            self.assertFalse(self.app._begin_modal('Research Tool', (800, 600)))
            imgui.render()
            self.assertIsNone(self.app.modal_name)
        finally:
            imgui.destroy_context()

    def test_active_recording_prevents_remote_close(self):
        self.app.modal_name = 'Research Tool'
        self.app.modal_payload = (RESEARCH_TOOL_BY_KEY['recording'], self.app.instances[0])
        self.app.input_recording = Mock(state='Running')
        with self.assertRaisesRegex(RuntimeError, 'Stop input'):
            self.control.handle('close-research', {})
        self.assertFalse(self.app.mcp_close_pending)


if __name__ == '__main__':
    unittest.main()
