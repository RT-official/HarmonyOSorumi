from __future__ import annotations

import asyncio
import json
import socket
import unittest
from unittest.mock import patch

from gui.mcp_server import McpService


def free_port():
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        return listener.getsockname()[1]


class ServiceValidationTests(unittest.TestCase):
    def test_stopped_without_token_by_default(self):
        service = McpService(lambda *_: {})
        self.assertFalse(service.active)
        self.assertEqual(service.state, 'Stopped')
        self.assertEqual(service.token, '')
        service.stop()
        service.stop()

    def test_missing_dependencies_do_not_start_the_service(self):
        service = McpService(lambda *_: {})
        with patch.object(service, 'available', return_value=False):
            with self.assertRaisesRegex(RuntimeError, 'requirements-mcp.txt'):
                service.start(18765)
        self.assertFalse(service.active)

    def test_invalid_ports_are_rejected(self):
        service = McpService(lambda *_: {})
        with patch.object(service, 'available', return_value=True):
            for port in (80, 0, 65536, True, '8080'):
                with self.subTest(port=port), self.assertRaises(ValueError):
                    service.start(port)

    def test_busy_port_is_not_reused_or_killed(self):
        service = McpService(lambda *_: {})
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            with patch.object(service, 'available', return_value=True):
                with self.assertRaisesRegex(RuntimeError, 'free local port'):
                    service.start(listener.getsockname()[1])
            self.assertGreaterEqual(listener.fileno(), 0)
        self.assertFalse(service.active)

    def test_worker_failure_releases_listener_token_and_permission(self):
        for target in ('gui.mcp_server.threading.Thread', 'gui.mcp_server.threading.Thread.start'):
            with self.subTest(target=target):
                service = McpService(lambda *_: {})
                port, listeners = free_port(), []
                create_socket = socket.socket

                def listener(*args, **kwargs):
                    result = create_socket(*args, **kwargs)
                    listeners.append(result)
                    return result

                try:
                    with patch.object(service, 'available', return_value=True), \
                         patch('gui.mcp_server.socket.socket', side_effect=listener), \
                         patch(target, side_effect=RuntimeError('Cannot start worker')):
                        with self.assertRaisesRegex(RuntimeError, 'Unable to start local MCP worker'):
                            service.start(port, True, True, True)
                    self.assertFalse(service.active)
                    self.assertIsNone(service._thread)
                    self.assertEqual(service.state, 'Failed')
                    self.assertEqual(service.token, '')
                    self.assertFalse(service.bridge.control_enabled)
                    self.assertFalse(service.bridge.guest_enabled)
                    self.assertFalse(service.bridge.workspace_enabled)
                    self.assertTrue(all(item.fileno() == -1 for item in listeners))
                    service.stop()
                    with create_socket() as probe:
                        probe.bind(('127.0.0.1', port))
                finally:
                    for item in listeners:
                        item.close()


@unittest.skipUnless(McpService.available(), 'Install requirements-mcp.txt for MCP protocol tests')
class ProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []

        def handler(action, arguments):
            self.calls.append((action, arguments))
            return {'action': action, 'arguments': arguments}

        self.service = McpService(handler)
        self.port = free_port()
        self.service.start(self.port)
        await self.wait_started()
        self.pumping = True

        async def pump():
            while self.pumping:
                self.service.bridge.drain()
                await asyncio.sleep(0.005)

        self.pump = asyncio.create_task(pump())

    async def wait_started(self):
        for _ in range(300):
            if self.service.state != 'Starting':
                break
            await asyncio.sleep(0.01)
        self.assertEqual(self.service.state, 'Running', self.service.error)

    async def asyncTearDown(self):
        self.pumping = False
        await self.pump
        self.service.stop()
        self.assertFalse(self.service.active)

    def client(self):
        import httpx
        return httpx.AsyncClient(headers={'Authorization': f'Bearer {self.service.token}'})

    async def test_authentication_is_required(self):
        import httpx
        async with httpx.AsyncClient() as client:
            for headers in ({}, {'Authorization': 'Bearer wrong-token'}):
                response = await client.post(self.service.endpoint, json={}, headers=headers)
                self.assertEqual(response.status_code, 401)
                self.assertNotIn(self.service.token, response.text)
        self.assertEqual(self.calls, [])

    async def test_untrusted_hosts_and_origins_are_rejected(self):
        async with self.client() as client:
            for headers in ({'Origin': 'https://untrusted.invalid'}, {'Host': 'untrusted.invalid'}):
                response = await client.post(self.service.endpoint, json={}, headers=headers)
                self.assertIn(response.status_code, (400, 403, 421))
        self.assertEqual(self.calls, [])

    async def test_oversized_request_is_rejected_before_dispatch(self):
        async with self.client() as client:
            response = await client.post(self.service.endpoint, content=b'x' * 65_537,
                                         headers={'Content-Type': 'application/json'})
            self.assertEqual(response.status_code, 413)
        self.assertEqual(self.calls, [])

    async def test_discovery_exposes_only_migrated_tools_and_resources(self):
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        async with self.client() as http:
            async with streamable_http_client(self.service.endpoint, http_client=http) as (read, write, _):
                async with ClientSession(read, write) as client:
                    await client.initialize()
                    tools = await client.list_tools()
                    self.assertEqual({tool.name for tool in tools.tools}, {
                        'manager_get_state', 'manager_list_instances', 'manager_list_research_tools',
                        'manager_navigate', 'manager_select_instance', 'manager_open_research',
                        'manager_close_research', 'manager_set_research_filter',
                        'instance_get_runtime', 'instance_start', 'instance_stop', 'manager_get_operation',
                        'guest_capture_screen', 'guest_get_screenshot', 'guest_inspect_ui',
                        'guest_get_ui_nodes', 'guest_perform_ui_action',
                        'research_list_processes', 'research_get_process_details', 'research_list_applications',
                        'research_get_application_details', 'research_list_files', 'research_get_memory_maps',
                        'research_list_sockets', 'research_list_system_properties', 'research_get_results',
                        'research_get_logs', 'research_get_syscalls', 'research_get_kernel_events',
                        'research_start_logs', 'research_start_syscalls', 'research_start_kernel_events',
                        'research_control_capture',
                        'research_start_network_capture', 'research_control_network_capture', 'research_get_network_packets',
                        'research_list_crashes', 'research_get_crash_report',
                        'research_list_http_flows', 'research_get_http_flow',
                        'research_list_qemu_devices', 'research_get_qemu_device',
                        'research_list_snapshots', 'research_get_snapshot_info',
                        'research_get_recording_state', 'research_get_input_events',
                        'workspace_list_sessions', 'workspace_list_artifacts', 'workspace_read_note',
                        'workspace_get_operation', 'workspace_get_results',
                    })
                    self.assertEqual(len((await client.list_resources()).resources), 3)
                    state = await client.call_tool('manager_get_state', {})
                    self.assertFalse(state.isError)
                    self.assertEqual(state.structuredContent['action'], 'state')
                    resource = await client.read_resource('kurumi://manager/state')
                    self.assertEqual(json.loads(resource.contents[0].text)['action'], 'state')

    async def test_control_requires_permission_and_valid_schema(self):
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        async with self.client() as http:
            async with streamable_http_client(self.service.endpoint, http_client=http) as (read, write, _):
                async with ClientSession(read, write) as client:
                    await client.initialize()
                    self.assertTrue((await client.call_tool('manager_navigate', {'page': 'Research'})).isError)
                    self.assertEqual(self.calls, [])
                    self.service.bridge.control_enabled = True
                    self.assertFalse((await client.call_tool('manager_navigate', {'page': 'Research'})).isError)
                    self.assertEqual(self.calls[-1], ('navigate', {'page': 'Research'}))
                    count = len(self.calls)
                    self.assertTrue((await client.call_tool('manager_navigate', {'page': 'Shell'})).isError)
                    self.assertEqual(len(self.calls), count)
                    self.service.bridge.control_enabled = False
                    self.assertTrue((await client.call_tool('manager_navigate', {'page': 'About'})).isError)

    async def test_restart_after_failure_reuses_port_and_rotates_token(self):
        previous = self.service.token
        self.service.stop()
        with patch('gui.mcp_server.threading.Thread.start', side_effect=RuntimeError('Cannot start worker')):
            with self.assertRaises(RuntimeError):
                self.service.start(self.port, True)
        self.assertEqual(self.service.token, '')
        self.service.start(self.port)
        await self.wait_started()
        self.assertNotEqual(previous, self.service.token)
        self.assertFalse(self.service.bridge.control_enabled)
        import httpx
        async with httpx.AsyncClient() as client:
            response = await client.post(self.service.endpoint, json={}, headers={'Authorization': f'Bearer {previous}'})
            self.assertEqual(response.status_code, 401)

    async def test_guest_permission_is_separate_and_unsafe_actions_are_rejected(self):
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        self.service.bridge.control_enabled = True
        async with self.client() as http:
            async with streamable_http_client(self.service.endpoint, http_client=http) as (read, write, _):
                async with ClientSession(read, write) as client:
                    await client.initialize()
                    self.assertTrue((await client.call_tool('instance_start', {'instance_id': 'test'})).isError)
                    self.assertEqual(self.calls, [])
                    self.service.bridge.control_enabled = False
                    self.service.bridge.guest_enabled = True
                    self.assertFalse((await client.call_tool('instance_start', {'instance_id': 'test'})).isError)
                    self.assertEqual(self.calls[-1], ('start-instance', {'instance_id': 'test'}))
                    count = len(self.calls)
                    invalid = await client.call_tool('guest_perform_ui_action', {
                        'instance_id': 'test', 'snapshot_id': 'snapshot', 'node_key': '0', 'action': 'shell'})
                    self.assertTrue(invalid.isError)
                    self.assertEqual(len(self.calls), count)
                    self.service.bridge.guest_enabled = False
                    self.assertTrue((await client.call_tool('guest_capture_screen', {'instance_id': 'test'})).isError)

    async def test_screenshot_is_returned_as_png_content(self):
        import base64
        from io import BytesIO
        from PIL import Image
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        data = BytesIO()
        Image.new('RGB', (20, 20)).save(data, format='PNG')
        self.service.bridge.handler = lambda *_: {'data': data.getvalue()}
        self.service.bridge.guest_enabled = True
        async with self.client() as http:
            async with streamable_http_client(self.service.endpoint, http_client=http) as (read, write, _):
                async with ClientSession(read, write) as client:
                    await client.initialize()
                    result = await client.call_tool('guest_get_screenshot', {'operation_id': 'capture'})
                    self.assertFalse(result.isError)
                    self.assertEqual(result.content[0].type, 'image')
                    self.assertEqual(result.content[0].mimeType, 'image/png')
                    self.assertEqual(base64.b64decode(result.content[0].data), data.getvalue())

    async def test_research_reads_require_guest_permission_and_valid_views(self):
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        queries = [
            ('research_list_processes', {'instance_id': 'test'}, 'research-processes'),
            ('research_get_process_details', {'instance_id': 'test', 'pid': 1}, 'research-process-details'),
            ('research_list_applications', {'instance_id': 'test'}, 'research-applications'),
            ('research_get_application_details', {'instance_id': 'test', 'bundle': 'test.app'}, 'research-application-details'),
            ('research_list_files', {'instance_id': 'test', 'path': '/'}, 'research-files'),
            ('research_get_memory_maps', {'instance_id': 'test', 'pid': 1}, 'research-memory-maps'),
            ('research_list_sockets', {'instance_id': 'test'}, 'research-sockets'),
            ('research_list_system_properties', {'instance_id': 'test'}, 'research-properties'),
            ('research_get_results', {'instance_id': 'test', 'snapshot_id': 'snapshot'}, 'research-results'),
            ('research_get_logs', {'instance_id': 'test'}, 'research-logs'),
            ('research_get_syscalls', {'instance_id': 'test'}, 'research-syscalls'),
            ('research_get_kernel_events', {'instance_id': 'test'}, 'research-kernel-events'),
        ]
        self.service.bridge.control_enabled = True
        async with self.client() as http:
            async with streamable_http_client(self.service.endpoint, http_client=http) as (read, write, _):
                async with ClientSession(read, write) as client:
                    await client.initialize()
                    discovered = {tool.name: tool for tool in (await client.list_tools()).tools}
                    for name, arguments, action in queries:
                        with self.subTest(tool=name):
                            self.assertTrue(discovered[name].annotations.readOnlyHint)
                            self.assertTrue((await client.call_tool(name, arguments)).isError)
                    self.assertEqual(self.calls, [])
                    self.service.bridge.guest_enabled = True
                    self.service.bridge.control_enabled = False
                    for name, arguments, action in queries:
                        with self.subTest(tool=name):
                            self.assertFalse((await client.call_tool(name, arguments)).isError)
                            self.assertEqual(self.calls[-1][0], action)
                    count = len(self.calls)
                    invalid = await client.call_tool('research_list_sockets', {'instance_id': 'test', 'view': 'QUIC'})
                    self.assertTrue(invalid.isError)
                    self.assertEqual(len(self.calls), count)

    async def test_capture_commands_require_guest_permission_and_mutation_annotations(self):
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        commands = [
            ('research_start_logs', {'instance_id': 'test', 'source': 'Kernel'}, 'start-logs'),
            ('research_start_syscalls', {'instance_id': 'test', 'process_filter': '1', 'category': 'File I/O'}, 'start-syscalls'),
            ('research_start_kernel_events', {'instance_id': 'test', 'category': 'Process'}, 'start-kernel-events'),
            ('research_control_capture', {'instance_id': 'test', 'kind': 'kernel-events',
                                          'session_id': 'a' * 32, 'action': 'pause'}, 'control-capture'),
        ]
        self.service.bridge.control_enabled = True
        async with self.client() as http:
            async with streamable_http_client(self.service.endpoint, http_client=http) as (read, write, _):
                async with ClientSession(read, write) as client:
                    await client.initialize()
                    discovered = {tool.name: tool for tool in (await client.list_tools()).tools}
                    for name, arguments, action in commands:
                        with self.subTest(tool=name):
                            self.assertFalse(discovered[name].annotations.readOnlyHint)
                            self.assertTrue(discovered[name].annotations.destructiveHint)
                            self.assertTrue((await client.call_tool(name, arguments)).isError)
                    self.assertEqual(self.calls, [])
                    self.service.bridge.guest_enabled = True
                    self.service.bridge.control_enabled = False
                    for name, arguments, action in commands:
                        with self.subTest(tool=name):
                            self.assertFalse((await client.call_tool(name, arguments)).isError)
                            self.assertEqual(self.calls[-1][0], action)
                    count = len(self.calls)
                    for name, arguments in (
                        ('research_start_logs', {'instance_id': 'test', 'source': 'Shell'}),
                        ('research_start_syscalls', {'instance_id': 'test', 'category': 'Unknown'}),
                        ('research_control_capture', {'instance_id': 'test', 'kind': 'logs',
                                                       'session_id': 'a' * 32, 'action': 'clear'}),
                    ):
                        with self.subTest(tool=name):
                            self.assertTrue((await client.call_tool(name, arguments)).isError)
                    self.assertEqual(len(self.calls), count)

    async def test_network_tools_require_guest_permission_and_fixed_commands(self):
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        commands = [
            ('research_start_network_capture', {'instance_id': 'test'}, 'start-network'),
            ('research_control_network_capture', {'instance_id': 'test', 'session_id': 'a' * 32,
                                                  'action': 'stop'}, 'control-network'),
            ('research_get_network_packets', {'instance_id': 'test', 'protocol': 'QUIC'}, 'research-packets'),
        ]
        self.service.bridge.control_enabled = True
        async with self.client() as http:
            async with streamable_http_client(self.service.endpoint, http_client=http) as (read, write, _):
                async with ClientSession(read, write) as client:
                    await client.initialize()
                    tools = {tool.name: tool for tool in (await client.list_tools()).tools}
                    self.assertTrue(tools['research_get_network_packets'].annotations.readOnlyHint)
                    self.assertTrue(tools['research_start_network_capture'].annotations.destructiveHint)
                    self.assertTrue(tools['research_control_network_capture'].annotations.destructiveHint)
                    for name, arguments, action in commands:
                        self.assertTrue((await client.call_tool(name, arguments)).isError)
                    self.assertEqual(self.calls, [])
                    self.service.bridge.guest_enabled = True
                    self.service.bridge.control_enabled = False
                    for name, arguments, action in commands:
                        self.assertFalse((await client.call_tool(name, arguments)).isError)
                        self.assertEqual(self.calls[-1][0], action)
                    count = len(self.calls)
                    for name, arguments in (
                        ('research_get_network_packets', {'instance_id': 'test', 'protocol': 'Unknown'}),
                        ('research_control_network_capture', {'instance_id': 'test', 'session_id': 'a' * 32,
                                                              'action': 'pause'}),
                    ):
                        self.assertTrue((await client.call_tool(name, arguments)).isError)
                    self.assertEqual(len(self.calls), count)

    async def test_crash_tools_require_guest_access_and_exclude_arbitrary_paths(self):
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        queries = [
            ('research_list_crashes', {'instance_id': 'test', 'view': 'Kernel'}, 'research-crashes'),
            ('research_get_crash_report', {'instance_id': 'test', 'snapshot_id': 'a' * 32,
                                           'artifact_id': 'b' * 32}, 'research-crash-report'),
        ]
        self.service.bridge.control_enabled = True
        async with self.client() as http:
            async with streamable_http_client(self.service.endpoint, http_client=http) as (read, write, _):
                async with ClientSession(read, write) as client:
                    await client.initialize()
                    tools = {tool.name: tool for tool in (await client.list_tools()).tools}
                    report = tools['research_get_crash_report']
                    self.assertEqual(set(report.inputSchema['properties']), {'instance_id', 'snapshot_id', 'artifact_id'})
                    for name, arguments, action in queries:
                        self.assertTrue(tools[name].annotations.readOnlyHint)
                        self.assertTrue((await client.call_tool(name, arguments)).isError)
                    self.assertEqual(self.calls, [])
                    self.service.bridge.guest_enabled = True
                    self.service.bridge.control_enabled = False
                    for name, arguments, action in queries:
                        self.assertFalse((await client.call_tool(name, arguments)).isError)
                        self.assertEqual(self.calls[-1][0], action)
                    count = len(self.calls)
                    invalid = await client.call_tool('research_get_crash_report', {
                        'instance_id': 'test', 'remote_path': '/etc/passwd'})
                    self.assertTrue(invalid.isError)
                    self.assertEqual(len(self.calls), count)

    async def test_http_reads_require_guest_access_and_keep_previews_opt_in(self):
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        queries = [
            ('research_list_http_flows', {'instance_id': 'test', 'view': 'HTTPS'}, 'research-http-flows'),
            ('research_get_http_flow', {'instance_id': 'test', 'snapshot_id': 'a' * 32,
                                        'flow_id': 'flow-1'}, 'research-http-flow'),
        ]
        self.service.bridge.control_enabled = True
        async with self.client() as http:
            async with streamable_http_client(self.service.endpoint, http_client=http) as (read, write, _):
                async with ClientSession(read, write) as client:
                    await client.initialize()
                    tools = {tool.name: tool for tool in (await client.list_tools()).tools}
                    for name, arguments, action in queries:
                        self.assertTrue(tools[name].annotations.readOnlyHint)
                        self.assertTrue((await client.call_tool(name, arguments)).isError)
                    self.assertEqual(self.calls, [])
                    self.service.bridge.guest_enabled = True
                    self.service.bridge.control_enabled = False
                    for name, arguments, action in queries:
                        self.assertFalse((await client.call_tool(name, arguments)).isError)
                        self.assertEqual(self.calls[-1][0], action)
                    self.assertFalse(self.calls[-1][1]['include_bodies'])
                    self.assertFalse(self.calls[-1][1]['include_sensitive_headers'])
                    arguments = {**queries[1][1], 'include_bodies': True, 'include_sensitive_headers': True}
                    self.assertFalse((await client.call_tool('research_get_http_flow', arguments)).isError)
                    self.assertTrue(self.calls[-1][1]['include_bodies'])
                    self.assertTrue(self.calls[-1][1]['include_sensitive_headers'])
                    count = len(self.calls)
                    invalid = await client.call_tool('research_list_http_flows', {'instance_id': 'test', 'view': 'Start proxy'})
                    self.assertTrue(invalid.isError)
                    self.assertEqual(len(self.calls), count)

    async def test_qemu_tools_require_guest_permission_without_monitor_commands(self):
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        queries = [
            ('research_list_qemu_devices', {'instance_id': 'test', 'view': 'VirtIO'}, 'research-qemu-devices'),
            ('research_get_qemu_device', {'instance_id': 'test', 'snapshot_id': 'a' * 32,
                                          'device_id': 'b' * 32}, 'research-qemu-device'),
        ]
        self.service.bridge.control_enabled = True
        async with self.client() as http:
            async with streamable_http_client(self.service.endpoint, http_client=http) as (read, write, _):
                async with ClientSession(read, write) as client:
                    await client.initialize()
                    tools = {tool.name: tool for tool in (await client.list_tools()).tools}
                    schema = tools['research_get_qemu_device'].inputSchema
                    self.assertEqual(set(schema['properties']), {'instance_id', 'snapshot_id', 'device_id'})
                    for name, arguments, action in queries:
                        self.assertTrue(tools[name].annotations.readOnlyHint)
                        self.assertTrue((await client.call_tool(name, arguments)).isError)
                    self.assertEqual(self.calls, [])
                    self.service.bridge.guest_enabled = True
                    self.service.bridge.control_enabled = False
                    for name, arguments, action in queries:
                        self.assertFalse((await client.call_tool(name, arguments)).isError)
                        self.assertEqual(self.calls[-1][0], action)
                    count = len(self.calls)
                    invalid = await client.call_tool('research_get_qemu_device', {'instance_id': 'test', 'command': 'stop'})
                    self.assertTrue(invalid.isError)
                    self.assertEqual(len(self.calls), count)


    async def test_snapshot_tools_require_guest_permission_and_exclude_mutations(self):
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        queries = [
            ('research_list_snapshots', {'instance_id': 'test', 'view': 'Ready'}, 'research-snapshots'),
            ('research_get_snapshot_info', {'instance_id': 'test', 'snapshot_id': 'a' * 32,
                                            'checkpoint_id': 'b' * 32}, 'research-snapshot-info'),
        ]
        self.service.bridge.control_enabled = True
        async with self.client() as http:
            async with streamable_http_client(self.service.endpoint, http_client=http) as (read, write, _):
                async with ClientSession(read, write) as client:
                    await client.initialize()
                    tools = {tool.name: tool for tool in (await client.list_tools()).tools}
                    self.assertEqual(set(tools['research_get_snapshot_info'].inputSchema['properties']),
                                     {'instance_id', 'snapshot_id', 'checkpoint_id'})
                    self.assertEqual({name for name in tools if 'snapshot' in name},
                                     {'research_list_snapshots', 'research_get_snapshot_info'})
                    for name, arguments, action in queries:
                        self.assertTrue(tools[name].annotations.readOnlyHint)
                        self.assertTrue((await client.call_tool(name, arguments)).isError)
                    self.assertEqual(self.calls, [])
                    self.service.bridge.guest_enabled = True
                    self.service.bridge.control_enabled = False
                    for name, arguments, action in queries:
                        self.assertFalse((await client.call_tool(name, arguments)).isError)
                        self.assertEqual(self.calls[-1][0], action)
                    count = len(self.calls)
                    invalid = await client.call_tool('research_get_snapshot_info',
                                                     {'instance_id': 'test', 'command': 'loadvm checkpoint'})
                    self.assertTrue(invalid.isError)
                    self.assertEqual(len(self.calls), count)


    async def test_recording_queries_require_guest_permission_without_replay_controls(self):
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        queries = [
            ('research_get_recording_state', {'instance_id': 'test'}, 'research-recording-state'),
            ('research_get_input_events', {'instance_id': 'test', 'mode': 'Touch only'}, 'research-input-events'),
        ]
        self.service.bridge.control_enabled = True
        async with self.client() as http:
            async with streamable_http_client(self.service.endpoint, http_client=http) as (read, write, _):
                async with ClientSession(read, write) as client:
                    await client.initialize()
                    tools = {tool.name: tool for tool in (await client.list_tools()).tools}
                    self.assertEqual(set(tools['research_get_recording_state'].inputSchema['properties']), {'instance_id'})
                    self.assertEqual(set(tools['research_get_input_events'].inputSchema['properties']),
                                     {'instance_id', 'query', 'mode'})
                    for name, arguments, action in queries:
                        self.assertTrue(tools[name].annotations.readOnlyHint)
                        self.assertTrue((await client.call_tool(name, arguments)).isError)
                    self.assertEqual(self.calls, [])
                    self.service.bridge.guest_enabled = True
                    self.service.bridge.control_enabled = False
                    for name, arguments, action in queries:
                        self.assertFalse((await client.call_tool(name, arguments)).isError)
                        self.assertEqual(self.calls[-1][0], action)
                    count = len(self.calls)
                    invalid = await client.call_tool('research_get_input_events', {'instance_id': 'test', 'mode': 'Replay'})
                    self.assertTrue(invalid.isError)
                    self.assertEqual(len(self.calls), count)


    async def test_workspace_permission_is_independent_of_guest_access(self):
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        queries = [
            ('workspace_list_sessions', 'workspace-sessions', {}, {'query': ''}),
            ('workspace_list_artifacts', 'workspace-artifacts', {'session_id': 'case-123'}, {'query': '', 'kind': 'All artifacts'}),
            ('workspace_read_note', 'workspace-note', {'session_id': 'case-123', 'artifact_id': 'note-123'}, {}),
            ('workspace_get_operation', 'workspace-operation', {'operation_id': 'operation'}, {}),
            ('workspace_get_results', 'workspace-results', {'snapshot_id': 'snapshot'}, {'section': 'entries', 'offset': 0, 'limit': 50}),
        ]
        async with self.client() as http:
            async with streamable_http_client(self.service.endpoint, http_client=http) as (read, write, _):
                async with ClientSession(read, write) as client:
                    await client.initialize()
                    tools = {tool.name: tool for tool in (await client.list_tools()).tools}
                    self.assertEqual(set(tools['workspace_read_note'].inputSchema['properties']), {'session_id', 'artifact_id'})
                    for name, action, arguments, defaults in queries:
                        with self.subTest(name=name):
                            self.assertTrue(tools[name].annotations.readOnlyHint)
                            self.service.bridge.guest_enabled = True
                            self.service.bridge.workspace_enabled = False
                            count = len(self.calls)
                            self.assertTrue((await client.call_tool(name, arguments)).isError)
                            self.assertEqual(len(self.calls), count)
                            self.service.bridge.guest_enabled = False
                            self.service.bridge.workspace_enabled = True
                            self.assertFalse((await client.call_tool(name, arguments)).isError)
                            self.assertEqual(self.calls[-1], (action, {**arguments, **defaults}))
                    self.service.bridge.workspace_enabled = False
                    self.assertTrue((await client.call_tool('workspace_get_results', {'snapshot_id': 'snapshot'})).isError)
                    self.service.bridge.workspace_enabled = True
                    self.assertTrue((await client.call_tool('research_list_processes', {'instance_id': 'test'})).isError)


if __name__ == '__main__':
    unittest.main()
