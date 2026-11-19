from __future__ import annotations

import asyncio
from concurrent.futures import Future
from dataclasses import dataclass
import queue
from pathlib import Path
import threading
import time
from typing import Any, Callable

from gui.research_tools import RESEARCH_TOOL_BY_KEY, RESEARCH_TOOLS
from gui.mcp_guest import GuestOperations


READ_ACTIONS = frozenset({'state', 'instances', 'research-tools'})
CONTROL_ACTIONS = frozenset({'navigate', 'select-instance', 'open-research', 'close-research', 'filter-research'})
GUEST_ACTIONS = frozenset({'runtime', 'start-instance', 'stop-instance', 'capture-screen',
                           'inspect-ui', 'ui-action', 'ui-nodes', 'get-operation', 'get-screenshot',
                           'research-processes', 'research-process-details', 'research-applications',
                           'research-application-details', 'research-files', 'research-results',
                           'research-memory-maps', 'research-sockets', 'research-properties',
                           'research-logs', 'research-syscalls', 'research-kernel-events',
                           'start-logs', 'start-syscalls', 'start-kernel-events', 'control-capture',
                           'research-packets', 'start-network', 'control-network', 'research-crashes', 'research-crash-report',
                           'research-http-flows', 'research-http-flow', 'research-qemu-devices', 'research-qemu-device',
                           'research-snapshots', 'research-snapshot-info', 'research-recording-state', 'research-input-events'})
WORKSPACE_COMMANDS = frozenset({'workspace-sessions', 'workspace-artifacts', 'workspace-note',
                                'workspace-results', 'workspace-operation'})


@dataclass
class PendingCommand:
    action: str
    arguments: dict[str, Any]
    result: Future
    deadline: float


class CommandBridge:
    """Delivers bounded requests to the GUI thread without running ImGui remotely."""

    def __init__(self, handler: Callable[[str, dict[str, Any]], dict[str, Any]], timeout: float = 5.0):
        self.handler = handler
        self.timeout = timeout
        self.control_enabled = False
        self.guest_enabled = False
        self.workspace_enabled = False
        self._active = False
        self._queue: queue.Queue[PendingCommand] = queue.Queue(maxsize=64)
        self._lock = threading.Lock()
        self.owner = threading.get_ident()

    def enable(self) -> None:
        with self._lock:
            self._active = True

    async def request(self, action: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        if action not in READ_ACTIONS | CONTROL_ACTIONS | GUEST_ACTIONS | WORKSPACE_COMMANDS:
            raise ValueError('Unknown manager action')
        result: Future = Future()
        command = PendingCommand(action, dict(arguments or {}), result, time.monotonic() + self.timeout)
        with self._lock:
            if not self._active:
                raise RuntimeError('Local MCP is disabled')
            try:
                self._queue.put_nowait(command)
            except queue.Full:
                raise RuntimeError('The manager command queue is full') from None
        try:
            return await asyncio.wait_for(asyncio.wrap_future(result), self.timeout)
        except TimeoutError:
            result.cancel()
            raise RuntimeError('The GUI did not process the request before its deadline') from None

    def drain(self, limit: int = 4) -> None:
        if threading.get_ident() != self.owner:
            raise RuntimeError('Manager commands must run on the GUI thread')
        for _ in range(limit):
            try:
                command = self._queue.get_nowait()
            except queue.Empty:
                break
            if not command.result.set_running_or_notify_cancel():
                continue
            try:
                if not self._active or time.monotonic() >= command.deadline:
                    raise RuntimeError('Manager request expired or MCP was disabled')
                if command.action in CONTROL_ACTIONS and not self.control_enabled:
                    raise PermissionError('GUI control is disabled in Settings')
                if command.action in GUEST_ACTIONS and not self.guest_enabled:
                    raise PermissionError('Guest access is disabled in Settings')
                if command.action in WORKSPACE_COMMANDS and not self.workspace_enabled:
                    raise PermissionError('Workspace access is disabled in Settings')
                value = self.handler(command.action, command.arguments)
            except Exception as error:
                command.result.set_exception(error)
            else:
                command.result.set_result(value)

    def close(self) -> None:
        with self._lock:
            self._active = False
            self.control_enabled = False
            self.guest_enabled = False
            self.workspace_enabled = False
            while True:
                try:
                    command = self._queue.get_nowait()
                except queue.Empty:
                    break
                if command.result.set_running_or_notify_cancel():
                    command.result.set_exception(RuntimeError('Local MCP was stopped'))


class ManagerControl:
    FILTERS = {
        'processes': '_filter_processes', 'applications': '_filter_applications',
        'filesystem': '_filter_filesystem', 'memory': '_filter_memory_regions',
        'crashes': '_filter_crashes', 'qemu-devices': '_filter_qemu_devices',
        'properties': '_filter_system_properties', 'arkui': '_filter_arkui',
        'snapshots': '_filter_snapshots', 'recording': '_filter_input_events',
        'workspace': '_filter_workspace_artifacts', 'network': '_filter_network_sockets',
        'http-proxy': '_filter_http_proxy',
    }

    def __init__(self, app: Any):
        self.app = app
        self.guest = GuestOperations(app.backend, app.store,
                                     lambda result, snapshot: app.events.put(('mcp-operation', (result, snapshot))),
                                     lambda kind: setattr(app, {'logs': 'harmony_logs_dirty', 'syscalls': 'syscall_trace_dirty',
                                                              'kernel-events': 'kernel_events_dirty'}[kind], True))

    def state(self) -> dict[str, Any]:
        app = self.app
        instances = app.instances
        selected = instances[app.research_target] if 0 <= app.research_target < len(instances) else None
        research = app.modal_payload[0] if app.modal_name == 'Research Tool' else None
        active = next((item for item in instances if app._is_active(item)), None)
        return {
            'page': app.page,
            'selected_instance_id': selected.id if selected else None,
            'detail_instance_id': app.detail_instance_id or None,
            'dialog': app.modal_name,
            'research_tool': research.key if research else None,
            'research_filter': app.research_filter if research else '',
            'research_option': (app.http_proxy_protocol if research.key == 'http-proxy' else app.research_option) if research else 0,
            'close_pending': app.mcp_close_pending,
            'guest_operation_busy': self.guest.busy,
            'runtime': {
                'running': app.status_snapshot.running,
                'instance_id': active.id if active else None,
                'bootstrap': app.status_snapshot.bootstrap,
                'hdc': app.tool_status.get('hdc', 'Unknown'),
                'source': 'GUI status snapshot',
            },
        }

    def handle(self, action: str, arguments: dict[str, Any]) -> dict[str, Any]:
        app = self.app
        if action in WORKSPACE_COMMANDS:
            if action == 'workspace-operation':
                return self.guest.operation(arguments.get('operation_id', ''), workspace=True)
            if action == 'workspace-results':
                return self.guest.research.page(arguments.get('snapshot_id', ''), '', arguments.get('section', 'entries'),
                                                arguments.get('offset', 0), arguments.get('limit', 50), workspace=True)
            return self.guest.submit_workspace(action, **arguments)
        if action in GUEST_ACTIONS:
            return self._guest_command(action, arguments)
        if action == 'state':
            return self.state()
        if action == 'instances':
            return {'instances': [
                {'id': item.id, 'name': item.name, 'version': item.version,
                 'architecture': item.architecture, 'resolution': item.resolution,
                 'running': app._is_active(item)} for item in app.instances
            ]}
        if action == 'research-tools':
            return {'tools': [
                {'key': spec.key, 'title': spec.title, 'category': spec.category,
                 'options': list(spec.options), 'filter_supported': spec.key in self.FILTERS}
                for spec in RESEARCH_TOOLS
            ]}
        if action not in CONTROL_ACTIONS:
            raise ValueError('Unknown manager action')
        if action in {'navigate', 'select-instance', 'open-research'} and app.modal_name is not None:
            raise RuntimeError('Close the current dialog before changing the manager view')
        if action == 'navigate':
            page = arguments.get('page')
            if page not in {name for name, _ in app.NAVIGATION}:
                raise ValueError('Unknown manager page')
            app.page = page
            app.search = ''
            app.detail_instance_id = ''
        elif action == 'select-instance':
            index = self._instance_index(arguments.get('instance_id'))
            app.research_target = index
            app.page = 'Instances'
            app.detail_instance_id = app.instances[index].id
            app.search = ''
        elif action == 'open-research':
            index = self._instance_index(arguments.get('instance_id'))
            key = arguments.get('tool')
            if key not in RESEARCH_TOOL_BY_KEY:
                raise ValueError('Unknown Research tool')
            app.research_target = index
            app.research_category = RESEARCH_TOOL_BY_KEY[key].category
            app.page = 'Research'
            app.detail_instance_id = ''
            app.search = ''
            app._open_research_tool(key, app.instances[index])
        elif action == 'close-research':
            self._research()
            if app.input_recording.state in {'Starting', 'Running', 'Stopping'} or app.screen_recording.state in {'Starting', 'Recording', 'Stopping'}:
                raise RuntimeError('Stop input and screen recording before closing the tool remotely')
            app.mcp_close_pending = True
        elif action == 'filter-research':
            spec = self._research()
            method = self.FILTERS.get(spec.key)
            if method is None or (spec.key == 'network' and app.network_view != 0):
                raise ValueError('Remote filtering is not supported for the current view')
            query = arguments.get('query', '')
            option = arguments.get('option', 0)
            if not isinstance(query, str) or len(query) > 512:
                raise ValueError('Filter text must be at most 512 characters')
            if type(option) is not int or not 0 <= option < len(spec.options):
                raise ValueError('Invalid filter option')
            app.research_filter = query
            app.research_option = option
            if spec.key == 'http-proxy':
                app.http_proxy_protocol = option
            getattr(app, method)(spec)
        app.store.add_activity('info', 'MCP manager action', action)
        return self.state()

    def _guest_command(self, action: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if action == 'get-operation':
            return self.guest.operation(arguments.get('operation_id', ''))
        if action == 'get-screenshot':
            return self.guest.screenshot(arguments.get('operation_id', ''))
        identifier = arguments.get('instance_id', '')
        if action == 'research-results':
            return self.guest.research.page(arguments.get('snapshot_id', ''), identifier,
                                            arguments.get('section', 'entries'), arguments.get('offset', 0),
                                            arguments.get('limit', 50))
        if action == 'runtime':
            instance = self.guest.instance(identifier)
            current = self.app.backend.runtime_snapshot()
            active = current.running and Path(current.config).resolve() == Path(instance.config).resolve()
            return {'instance_id': identifier, 'running': active,
                    'bootstrap': current.bootstrap if active else 'Stopped',
                    'hdc': self.app.tool_status.get('hdc', 'Unknown') if active else 'Unavailable',
                    'hdc_source': 'GUI status snapshot',
                    'operation_busy': self.guest.busy or self.app.backend.device_busy}
        if action == 'ui-nodes':
            return self.guest.nodes(arguments.get('snapshot_id', ''), identifier,
                                    arguments.get('offset', 0), arguments.get('limit', 50), arguments.get('query', ''))
        operations = {'start-instance': 'start', 'stop-instance': 'stop', 'capture-screen': 'capture',
                      'inspect-ui': 'inspect', 'ui-action': 'ui-action',
                      'research-processes': 'processes', 'research-process-details': 'process-details',
                      'research-applications': 'applications', 'research-application-details': 'application-details',
                      'research-files': 'files', 'research-memory-maps': 'memory-maps',
                      'research-sockets': 'sockets', 'research-properties': 'properties',
                      'research-logs': 'logs', 'research-syscalls': 'syscalls', 'research-kernel-events': 'kernel-events',
                      'start-logs': 'start-logs', 'start-syscalls': 'start-syscalls',
                      'start-kernel-events': 'start-kernel-events', 'control-capture': 'control-capture',
                      'research-packets': 'packets', 'start-network': 'start-network', 'control-network': 'control-network',
                      'research-crashes': 'crashes', 'research-crash-report': 'crash-report',
                      'research-http-flows': 'http-flows', 'research-http-flow': 'http-flow',
                      'research-qemu-devices': 'qemu-devices', 'research-qemu-device': 'qemu-device',
                      'research-snapshots': 'snapshots', 'research-snapshot-info': 'snapshot-info',
                      'research-recording-state': 'recording-state', 'research-input-events': 'input-events'}
        options = {key: value for key, value in arguments.items() if key != 'instance_id'}
        return self.guest.submit(operations[action], identifier, **options)

    def _instance_index(self, identifier: Any) -> int:
        for index, instance in enumerate(self.app.instances):
            if instance.id == identifier:
                return index
        raise ValueError('Instance was not found; list instances before selecting one')

    def _research(self):
        if self.app.modal_name != 'Research Tool' or not self.app.modal_payload:
            raise RuntimeError('No Research tool is open')
        return self.app.modal_payload[0]
