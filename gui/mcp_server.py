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
    from mcp.server.fastmcp import FastMCP, Image
    from mcp.server.transport_security import TransportSecuritySettings
    from mcp.types import ToolAnnotations

    server = FastMCP(
        'HarmonyOS Kurumi',
        instructions='Control the running Kurumi manager. List instance IDs and Research tools first. '
                     'GUI control must be enabled locally. Close a Research dialog before navigating. '
                     'Guest access requires a separate local permission. Guest commands return operation IDs; '
                     'poll them before using results. UI snapshots expire and are invalidated after actions. '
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
    destructive = ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=True)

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

    @server.tool(annotations=read)
    async def instance_get_runtime(instance_id: str) -> dict[str, Any]:
        """Read instance runtime and the GUI's HDC indicator. Requires local guest access."""
        return await bridge.request('runtime', {'instance_id': instance_id})

    @server.tool(annotations=control)
    async def instance_start(instance_id: str) -> dict[str, Any]:
        """Start a registered instance asynchronously. Poll the operation, then inspect guest readiness separately."""
        return await bridge.request('start-instance', {'instance_id': instance_id})

    @server.tool(annotations=destructive)
    async def instance_stop(instance_id: str) -> dict[str, Any]:
        """Stop exactly the requested active instance. Unsaved guest state may be lost. Poll the operation ID."""
        return await bridge.request('stop-instance', {'instance_id': instance_id})

    @server.tool(annotations=read)
    async def manager_get_operation(operation_id: str) -> dict[str, Any]:
        """Poll a guest operation until Succeeded or Failed. Requires local guest access."""
        return await bridge.request('get-operation', {'operation_id': operation_id})

    @server.tool(annotations=control)
    async def guest_capture_screen(instance_id: str) -> dict[str, Any]:
        """Capture the guest display asynchronously. After success use guest_get_screenshot."""
        return await bridge.request('capture-screen', {'instance_id': instance_id})

    @server.tool(annotations=read, structured_output=False)
    async def guest_get_screenshot(operation_id: str) -> Any:
        """Return the PNG from a completed capture operation; host file paths are not accepted."""
        result = await bridge.request('get-screenshot', {'operation_id': operation_id})
        return Image(data=result['data'], format='png')

    @server.tool(annotations=control)
    async def guest_inspect_ui(instance_id: str, bundle: str = '') -> dict[str, Any]:
        """Inspect ArkUI asynchronously. Success returns a snapshot ID and the first page of nodes."""
        return await bridge.request('inspect-ui', {'instance_id': instance_id, 'bundle': bundle})

    @server.tool(annotations=read)
    async def guest_get_ui_nodes(instance_id: str, snapshot_id: str, offset: int = 0, limit: int = 50, query: str = '') -> dict[str, Any]:
        """Read up to 100 nodes from a recent UI snapshot, filtered by text or component identity."""
        return await bridge.request('ui-nodes', {'instance_id': instance_id, 'snapshot_id': snapshot_id,
                                               'offset': offset, 'limit': limit, 'query': query})

    @server.tool(annotations=destructive)
    async def guest_perform_ui_action(instance_id: str, snapshot_id: str, node_key: str,
                                     action: Literal['click', 'double-click', 'long-click', 'input-text'], text: str = '') -> dict[str, Any]:
        """Act on a verified recent ArkUI node. This can change guest or website state. Inspect again afterwards."""
        return await bridge.request('ui-action', {'instance_id': instance_id, 'snapshot_id': snapshot_id,
                                                'node_key': node_key, 'action': action, 'text': text})

    @server.tool(annotations=read)
    async def research_list_processes(instance_id: str, query: str = '',
                                      view: Literal['All states', 'Running', 'Sleeping', 'Stopped', 'Zombie'] = 'All states') -> dict[str, Any]:
        """Collect processes asynchronously. Poll the operation for a bounded page and snapshot ID."""
        return await bridge.request('research-processes', {'instance_id': instance_id, 'query': query, 'view': view})

    @server.tool(annotations=read)
    async def research_get_process_details(instance_id: str, pid: int) -> dict[str, Any]:
        """Read a current guest PID asynchronously, including paginated threads and descriptors."""
        return await bridge.request('research-process-details', {'instance_id': instance_id, 'pid': pid})

    @server.tool(annotations=read)
    async def research_list_applications(instance_id: str, query: str = '',
                                         view: Literal['All applications', 'Running', 'Stopped', 'System', 'User', 'Disabled'] = 'All applications') -> dict[str, Any]:
        """Collect installed bundle metadata asynchronously using the Application Manager provider."""
        return await bridge.request('research-applications', {'instance_id': instance_id, 'query': query, 'view': view})

    @server.tool(annotations=read)
    async def research_get_application_details(instance_id: str, bundle: str) -> dict[str, Any]:
        """Read a bundle's normalized metadata, abilities, modules and permissions asynchronously."""
        return await bridge.request('research-application-details', {'instance_id': instance_id, 'bundle': bundle})

    @server.tool(annotations=read)
    async def research_list_files(instance_id: str, path: str = '/', query: str = '',
                                  view: Literal['All entries', 'Files', 'Directories', 'Links'] = 'All entries') -> dict[str, Any]:
        """List a guest POSIX directory asynchronously. Does not read file contents or host paths."""
        return await bridge.request('research-files', {'instance_id': instance_id, 'path': path, 'query': query, 'view': view})

    @server.tool(annotations=read)
    async def research_get_memory_maps(instance_id: str, pid: int, query: str = '',
                                        view: Literal['All mappings', 'Readable', 'Writable', 'Executable'] = 'All mappings') -> dict[str, Any]:
        """Read a current PID's mapping metadata asynchronously. Addresses are hex strings; no memory contents."""
        return await bridge.request('research-memory-maps', {'instance_id': instance_id, 'pid': pid, 'query': query, 'view': view})

    @server.tool(annotations=read)
    async def research_list_sockets(instance_id: str, query: str = '',
                                     view: Literal['All protocols', 'TCP', 'UDP', 'UNIX'] = 'All protocols') -> dict[str, Any]:
        """Collect guest socket metadata and observed owners asynchronously. Does not capture packets."""
        return await bridge.request('research-sockets', {'instance_id': instance_id, 'query': query, 'view': view})

    @server.tool(annotations=read)
    async def research_list_system_properties(instance_id: str, query: str = '',
                                               view: Literal['All namespaces', 'System', 'Services', 'Mounts', 'Security'] = 'All namespaces') -> dict[str, Any]:
        """Read guest properties and their sources asynchronously, without changing parameters or services."""
        return await bridge.request('research-properties', {'instance_id': instance_id, 'query': query, 'view': view})

    @server.tool(annotations=read)
    async def research_get_results(instance_id: str, snapshot_id: str, section: str = 'entries',
                                   offset: int = 0, limit: int = 50) -> dict[str, Any]:
        """Read a bounded page from a recent Research result for the same guest runtime."""
        return await bridge.request('research-results', {'instance_id': instance_id, 'snapshot_id': snapshot_id,
                                                      'section': section, 'offset': offset, 'limit': limit})

    @server.tool(annotations=read)
    async def research_get_logs(instance_id: str, query: str = '',
                                 source: Literal['All sources', 'Hilog', 'Kernel', 'Services'] = 'All sources',
                                 level: Literal['All levels', 'DEBUG', 'INFO', 'WARN', 'ERROR', 'FATAL'] = 'All levels') -> dict[str, Any]:
        """Snapshot buffered logs asynchronously. Start a stream in the GUI or through MCP first; reading never changes capture state."""
        return await bridge.request('research-logs', {'instance_id': instance_id, 'query': query, 'source': source, 'level': level})

    @server.tool(annotations=read)
    async def research_get_syscalls(instance_id: str, query: str = '', pid: int | None = None,
                                     category: Literal['All syscalls', 'File I/O', 'Process', 'Memory', 'Network'] = 'All syscalls') -> dict[str, Any]:
        """Snapshot buffered syscall events asynchronously, including decoded arguments. Start tracing in the GUI or through MCP first."""
        return await bridge.request('research-syscalls', {'instance_id': instance_id, 'query': query, 'pid': pid, 'category': category})

    @server.tool(annotations=read)
    async def research_get_kernel_events(instance_id: str, query: str = '',
                                            category: Literal['All events', 'Process', 'Memory', 'IPC', 'Driver'] = 'All events') -> dict[str, Any]:
        """Read buffered kernel tracepoints asynchronously. Start in the GUI or through MCP first; this query does not change tracing."""
        return await bridge.request('research-kernel-events', {'instance_id': instance_id, 'query': query, 'category': category})

    @server.tool(annotations=destructive)
    async def research_start_logs(instance_id: str,
                                  source: Literal['Hilog', 'Kernel', 'Services', 'All sources'] = 'Hilog') -> dict[str, Any]:
        """Start an MCP-owned log session asynchronously. Active sessions are never replaced. Poll operation then session state."""
        return await bridge.request('start-logs', {'instance_id': instance_id, 'source': source})

    @server.tool(annotations=destructive)
    async def research_start_syscalls(instance_id: str, process_filter: str = '',
                                      category: Literal['All syscalls', 'File I/O', 'Process', 'Memory', 'Network'] = 'All syscalls') -> dict[str, Any]:
        """Start MCP-owned tracefs collection asynchronously. Changes guest tracing state and can affect performance."""
        return await bridge.request('start-syscalls', {'instance_id': instance_id, 'process_filter': process_filter, 'category': category})

    @server.tool(annotations=destructive)
    async def research_start_kernel_events(instance_id: str, process_filter: str = '',
                                           category: Literal['All events', 'Process', 'Memory', 'IPC', 'Driver'] = 'All events') -> dict[str, Any]:
        """Start selected kernel tracepoints in a separate tracefs instance. Changes tracing state and adds overhead."""
        return await bridge.request('start-kernel-events', {'instance_id': instance_id, 'process_filter': process_filter, 'category': category})

    @server.tool(annotations=destructive)
    async def research_control_capture(instance_id: str, kind: Literal['logs', 'syscalls', 'kernel-events'], session_id: str,
                                        action: Literal['status', 'pause', 'resume', 'stop'] = 'status') -> dict[str, Any]:
        """Control an MCP-owned session. Use the exact session ID from start; GUI-owned and replaced sessions are rejected."""
        return await bridge.request('control-capture', {'instance_id': instance_id, 'kind': kind,
                                                      'session_id': session_id, 'action': action})

    @server.tool(annotations=destructive)
    async def research_start_network_capture(instance_id: str) -> dict[str, Any]:
        """Start an MCP-owned QEMU capture asynchronously. Writes a PCAP under the managed runtime directory."""
        return await bridge.request('start-network', {'instance_id': instance_id})

    @server.tool(annotations=destructive)
    async def research_control_network_capture(instance_id: str, session_id: str,
                                               action: Literal['status', 'stop'] = 'status') -> dict[str, Any]:
        """Inspect or stop the exact MCP-owned network session. Replaced and GUI-owned captures are rejected."""
        return await bridge.request('control-network', {'instance_id': instance_id, 'session_id': session_id, 'action': action})

    @server.tool(annotations=read)
    async def research_get_network_packets(instance_id: str, query: str = '',
                                          protocol: Literal['All protocols', 'TLS', 'QUIC', 'TCP', 'UDP', 'ICMP', 'ICMPv6', 'ARP'] = 'All protocols') -> dict[str, Any]:
        """Snapshot packet metadata asynchronously. No payload or PCAP transfer; captures over 64 MiB require GUI export."""
        return await bridge.request('research-packets', {'instance_id': instance_id, 'query': query, 'protocol': protocol})

    @server.tool(annotations=read)
    async def research_list_crashes(instance_id: str, query: str = '',
                                    view: Literal['All artifacts', 'Tombstone', 'Kernel', 'Application'] = 'All artifacts') -> dict[str, Any]:
        """Scan supported guest crash directories asynchronously. Use returned snapshot/artifact IDs to request a report."""
        return await bridge.request('research-crashes', {'instance_id': instance_id, 'query': query, 'view': view})

    @server.tool(annotations=read)
    async def research_get_crash_report(instance_id: str, snapshot_id: str, artifact_id: str) -> dict[str, Any]:
        """Read a bounded crash preview from a recent listing asynchronously. Arbitrary paths and host exports are not accepted."""
        return await bridge.request('research-crash-report', {'instance_id': instance_id, 'snapshot_id': snapshot_id, 'artifact_id': artifact_id})

    @server.tool(annotations=read)
    async def research_list_http_flows(instance_id: str, query: str = '',
                                      view: Literal['All traffic', 'HTTP', 'HTTPS'] = 'All traffic') -> dict[str, Any]:
        """Read existing proxy flow metadata asynchronously. Does not start the proxy or expose headers and bodies."""
        return await bridge.request('research-http-flows', {'instance_id': instance_id, 'query': query, 'view': view})

    @server.tool(annotations=read)
    async def research_get_http_flow(instance_id: str, snapshot_id: str, flow_id: str,
                                     include_bodies: bool = False, include_sensitive_headers: bool = False) -> dict[str, Any]:
        """Read listed flow details asynchronously. Bodies are opt-in; sensitive headers are redacted by default. Traffic can contain secrets."""
        return await bridge.request('research-http-flow', {'instance_id': instance_id, 'snapshot_id': snapshot_id,
                                                         'flow_id': flow_id, 'include_bodies': include_bodies,
                                                         'include_sensitive_headers': include_sensitive_headers})

    @server.tool(annotations=read)
    async def research_list_qemu_devices(instance_id: str, query: str = '',
                                         view: Literal['All buses', 'VirtIO', 'PCI', 'Platform'] = 'All buses') -> dict[str, Any]:
        """Read QEMU device observations asynchronously. Uses fixed queries, no guest shell or arbitrary monitor commands."""
        return await bridge.request('research-qemu-devices', {'instance_id': instance_id, 'query': query, 'view': view})

    @server.tool(annotations=read)
    async def research_get_qemu_device(instance_id: str, snapshot_id: str, device_id: str) -> dict[str, Any]:
        """Read cached device details from a recent inventory. Does not issue new QMP commands or alter devices."""
        return await bridge.request('research-qemu-device', {'instance_id': instance_id, 'snapshot_id': snapshot_id, 'device_id': device_id})

    @server.tool(annotations=read)
    async def research_list_snapshots(instance_id: str, query: str = '',
                                      view: Literal['All snapshots', 'Ready', 'Creating', 'Invalid'] = 'All snapshots') -> dict[str, Any]:
        """List QEMU checkpoints asynchronously through a fixed info query. Does not create, restore or delete snapshots."""
        return await bridge.request('research-snapshots', {'instance_id': instance_id, 'query': query, 'view': view})

    @server.tool(annotations=read)
    async def research_get_snapshot_info(instance_id: str, snapshot_id: str, checkpoint_id: str) -> dict[str, Any]:
        """Read bounded metadata from a recent checkpoint inventory. Does not inspect guest memory or change VM state."""
        return await bridge.request('research-snapshot-info', {'instance_id': instance_id, 'snapshot_id': snapshot_id, 'checkpoint_id': checkpoint_id})

    @server.tool(annotations=read)
    async def research_get_recording_state(instance_id: str) -> dict[str, Any]:
        """Read input/screen recording state asynchronously, excluding host file paths. Stale-runtime recordings are unavailable."""
        return await bridge.request('research-recording-state', {'instance_id': instance_id})

    @server.tool(annotations=read)
    async def research_get_input_events(instance_id: str, query: str = '',
                                       mode: Literal['Touch and keyboard', 'Touch only', 'Keyboard only'] = 'Touch and keyboard') -> dict[str, Any]:
        """Snapshot normalized recorded input asynchronously. Excludes raw data and does not replay or inject events."""
        return await bridge.request('research-input-events', {'instance_id': instance_id, 'query': query, 'mode': mode})

    @server.tool(annotations=read)
    async def workspace_list_sessions(query: str = '') -> dict[str, Any]:
        """List local Research Workspace sessions asynchronously. Requires local workspace permission, not a running guest."""
        return await bridge.request('workspace-sessions', {'query': query})

    @server.tool(annotations=read)
    async def workspace_list_artifacts(session_id: str, query: str = '',
                                      kind: Literal['All artifacts', 'Logs', 'Dumps', 'Captures', 'Screenshots', 'Notes'] = 'All artifacts') -> dict[str, Any]:
        """List registered artifact metadata asynchronously, excluding host source and storage paths."""
        return await bridge.request('workspace-artifacts', {'session_id': session_id, 'query': query, 'kind': kind})

    @server.tool(annotations=read)
    async def workspace_read_note(session_id: str, artifact_id: str) -> dict[str, Any]:
        """Read an indexed UTF-8 Notes artifact up to 256 KiB after size/hash verification. No arbitrary file paths."""
        return await bridge.request('workspace-note', {'session_id': session_id, 'artifact_id': artifact_id})

    @server.tool(annotations=read)
    async def workspace_get_operation(operation_id: str) -> dict[str, Any]:
        """Poll a local workspace operation. Guest operation IDs are not accepted."""
        return await bridge.request('workspace-operation', {'operation_id': operation_id})

    @server.tool(annotations=read)
    async def workspace_get_results(snapshot_id: str, section: Literal['entries', 'text'] = 'entries',
                                    offset: int = 0, limit: int = 50) -> dict[str, Any]:
        """Read a page of local workspace results. Requires workspace permission; guest snapshots are not accepted."""
        return await bridge.request('workspace-results', {'snapshot_id': snapshot_id, 'section': section, 'offset': offset, 'limit': limit})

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

    def start(self, port: int, allow_control: bool = False, allow_guest: bool = False, allow_workspace: bool = False) -> None:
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
        self.bridge.guest_enabled = allow_guest
        self.bridge.workspace_enabled = allow_workspace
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
