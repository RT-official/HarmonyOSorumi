from __future__ import annotations

import importlib.util
import secrets
import socket
import sys
import threading
from typing import Any, Callable, Literal

from gui.mcp_control import CommandBridge


class LocalAccess:
    def __init__(self, app, token: str):
        self.app = app
        self.authorization = f'Bearer {token}'.encode('ascii')

    async def __call__(self, scope, receive, send):
        if scope['type'] == 'http':
            headers = dict(scope.get('headers', []))
            if not secrets.compare_digest(headers.get(b'authorization', b''), self.authorization):
                await send({'type': 'http.response.start', 'status': 401,
                            'headers': [(b'content-type', b'application/json'), (b'cache-control', b'no-store')]})
                await send({'type': 'http.response.body', 'body': b'{"error":"unauthorized"}'})
                return
        await self.app(scope, receive, send)


def create_mcp_app(bridge: CommandBridge, token: str, port: int):
    from mcp.server.fastmcp import FastMCP
    from mcp.server.transport_security import TransportSecuritySettings
    from mcp.types import ToolAnnotations

    server = FastMCP(
        'HarmonyOS Kurumi',
        instructions='Control the running Kurumi manager. List instance IDs and Research tools first. '
                     'GUI control must be enabled locally. Close a Research dialog before navigating. '
                     'This server does not expose shell commands or instance deletion.',
        host='127.0.0.1', port=port, stateless_http=True, json_response=True, log_level='WARNING',
        max_request_body_size=65_536,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[f'127.0.0.1:{port}', f'localhost:{port}'],
            allowed_origins=[f'http://127.0.0.1:{port}', f'http://localhost:{port}'],
        ),
    )
    read = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
    control = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)

    @server.tool(annotations=read)
    async def manager_get_state() -> dict[str, Any]:
        """Read the visible page, selection, open dialog and cached runtime status."""
        return await bridge.request('state')

    @server.tool(annotations=read)
    async def manager_list_instances() -> dict[str, Any]:
        """List registered instances and their IDs without starting or changing them."""
        return await bridge.request('instances')

    @server.tool(annotations=read)
    async def manager_list_research_tools() -> dict[str, Any]:
        """List available Research keys, categories and supported filter options."""
        return await bridge.request('research-tools')

    @server.tool(annotations=control)
    async def manager_navigate(page: Literal['Overview', 'Instances', 'Images', 'Downloads', 'Activity', 'Research', 'Settings', 'About']) -> dict[str, Any]:
        """Navigate the manager window. Requires local GUI control permission."""
        return await bridge.request('navigate', {'page': page})

    @server.tool(annotations=control)
    async def manager_select_instance(instance_id: str) -> dict[str, Any]:
        """Show the details of a registered instance in the manager window."""
        return await bridge.request('select-instance', {'instance_id': instance_id})

    @server.tool(annotations=control)
    async def manager_open_research(instance_id: str, tool: str) -> dict[str, Any]:
        """Open a Research dialog for an explicit registered instance and tool key."""
        return await bridge.request('open-research', {'instance_id': instance_id, 'tool': tool})

    @server.tool(annotations=control)
    async def manager_close_research() -> dict[str, Any]:
        """Request closure of the Research dialog on the next rendered frame."""
        return await bridge.request('close-research')

    @server.tool(annotations=control)
    async def manager_set_research_filter(query: str = '', option: int = 0) -> dict[str, Any]:
        """Filter the current supported Research view using the listed option index."""
        return await bridge.request('filter-research', {'query': query, 'option': option})

    @server.resource('kurumi://manager/state')
    async def manager_state() -> dict[str, Any]:
        """Current manager state."""
        return await bridge.request('state')

    @server.resource('kurumi://manager/instances')
    async def manager_instances() -> dict[str, Any]:
        """Registered guest instances."""
        return await bridge.request('instances')

    @server.resource('kurumi://research/tools')
    async def research_tools() -> dict[str, Any]:
        """Research tools available in the current build."""
        return await bridge.request('research-tools')

    return LocalAccess(server.streamable_http_app(), token)


class McpService:
    def __init__(self, handler: Callable[[str, dict[str, Any]], dict[str, Any]]):
        self.handler = handler
        self.bridge = CommandBridge(handler)
        self.port = 18765
        self.token = ''
        self.error = ''
        self._thread: threading.Thread | None = None
        self._server = None
        self._stop = threading.Event()

    @staticmethod
    def available() -> bool:
        return importlib.util.find_spec('mcp') is not None and importlib.util.find_spec('uvicorn') is not None

    @property
    def active(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def state(self) -> str:
        if self.active:
            return 'Running' if self._server is not None and self._server.started else 'Starting'
        return 'Failed' if self.error else 'Stopped'

    @property
    def endpoint(self) -> str:
        return f'http://127.0.0.1:{self.port}/mcp'

    def start(self, port: int, allow_control: bool = False) -> None:
        if self.active:
            raise RuntimeError('Local MCP is already running')
        if not self.available():
            raise RuntimeError('Install requirements-mcp.txt in the GUI environment to enable MCP')
        if type(port) is not int or not 1024 <= port <= 65535:
            raise ValueError('MCP port must be between 1024 and 65535')
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if sys.platform != 'win32':
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(('127.0.0.1', port))
            listener.listen(32)
            listener.setblocking(False)
        except OSError:
            listener.close()
            raise RuntimeError(f'Cannot listen on MCP port {port}; choose a free local port') from None
        self.port = port
        self.token = secrets.token_urlsafe(32)
        self.error = ''
        self._server = None
        self._stop.clear()
        self.bridge = CommandBridge(self.handler)
        self.bridge.control_enabled = allow_control
        self.bridge.enable()

        def run():
            try:
                import uvicorn
                app = create_mcp_app(self.bridge, self.token, self.port)
                config = uvicorn.Config(app, host='127.0.0.1', port=self.port, loop='asyncio',
                                        http='h11', ws='none', lifespan='on', access_log=False,
                                        log_level='error', server_header=False, limit_concurrency=16,
                                        timeout_keep_alive=2, timeout_graceful_shutdown=1)
                self._server = uvicorn.Server(config)
                if not self._stop.is_set():
                    self._server.run(sockets=[listener])
            except (Exception, SystemExit) as error:
                self.error = f'Unable to run local MCP: {error}'
            finally:
                self.bridge.close()
                listener.close()
                self.token = ''

        try:
            self._thread = threading.Thread(target=run, name='kurumi-mcp', daemon=True)
            self._thread.start()
        except Exception:
            self._thread = None
            self._stop.set()
            self.bridge.close()
            listener.close()
            self.token = ''
            self.error = 'Unable to start local MCP worker'
            raise RuntimeError(self.error) from None

    def stop(self) -> None:
        self.bridge.close()
        self._stop.set()
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=3.0)
        if self.active:
            raise RuntimeError('Local MCP is still stopping')
        self.token = ''
