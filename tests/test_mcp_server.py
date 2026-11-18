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
                            service.start(port, True)
                    self.assertFalse(service.active)
                    self.assertIsNone(service._thread)
                    self.assertEqual(service.state, 'Failed')
                    self.assertEqual(service.token, '')
                    self.assertFalse(service.bridge.control_enabled)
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


if __name__ == '__main__':
    unittest.main()
