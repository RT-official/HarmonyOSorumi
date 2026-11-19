from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from io import BytesIO
import logging
from pathlib import Path
import tempfile
import threading
import time
from typing import Any, Callable
from uuid import uuid4

from PIL import Image

from gui.arkui_inspector import ArkUiNode, ArkUiSnapshot
from gui.backend import EmulatorBackend, RuntimeSnapshot
from gui.store import GuiStore, InstanceRecord
from gui.mcp_research import RESEARCH_ACTIONS, WORKSPACE_ACTIONS, ResearchQueries
from gui.harmony_logs import STREAM_COMMANDS
from gui.research_tools import RESEARCH_TOOL_BY_KEY


CAPTURE_ACTIONS = frozenset({'start-logs', 'start-syscalls', 'start-kernel-events', 'control-capture'})
NETWORK_ACTIONS = frozenset({'start-network', 'control-network'})


@dataclass
class GuestOperation:
    id: str
    action: str
    instance_id: str
    state: str = 'Running'
    result: dict[str, Any] = field(default_factory=dict)
    error: str = ''
    image: bytes = b''

    def public(self) -> dict[str, Any]:
        return {'operation_id': self.id, 'action': self.action, 'instance_id': self.instance_id,
                'state': self.state, 'result': self.result, 'error': self.error}


@dataclass(frozen=True)
class LayoutRecord:
    instance_id: str
    runtime: RuntimeSnapshot
    snapshot: ArkUiSnapshot
    expires_at: float


class GuestOperations:
    """Runs one guest operation at a time and retains bounded, GUI-session results."""

    def __init__(self, backend: EmulatorBackend, store: GuiStore, completed: Callable,
                 capture_changed: Callable[[str], None] | None = None):
        self.backend = backend
        self.store = store
        self.completed = completed
        self.capture_changed = capture_changed or (lambda kind: None)
        self._lock = threading.RLock()
        self._jobs: OrderedDict[str, GuestOperation] = OrderedDict()
        self._layouts: OrderedDict[str, LayoutRecord] = OrderedDict()
        self._active = ''
        self._closed = False
        self.research = ResearchQueries(backend)

    @property
    def busy(self) -> bool:
        with self._lock:
            return bool(self._active)

    @property
    def current(self) -> dict[str, Any] | None:
        with self._lock:
            return self._jobs[self._active].public() if self._active else None

    def instance(self, identifier: str) -> InstanceRecord:
        for instance in self.store.instances():
            if instance.id == identifier:
                return instance
        raise ValueError('Instance was not found; list registered instances first')

    def runtime(self, identifier: str) -> tuple[InstanceRecord, RuntimeSnapshot]:
        instance = self.instance(identifier)
        state = self.backend.runtime_snapshot()
        if not state.running or Path(state.config).resolve() != Path(instance.config).resolve():
            raise RuntimeError('The requested instance is not the active device')
        return instance, state

    def submit(self, operation_name: str, identifier: str, **arguments) -> dict[str, Any]:
        action = operation_name
        if action not in {'start', 'stop', 'capture', 'inspect', 'ui-action'} | RESEARCH_ACTIONS | CAPTURE_ACTIONS | NETWORK_ACTIONS:
            raise ValueError('Unknown guest operation')
        instance = self.instance(identifier)
        expected = self.backend.runtime_snapshot()
        if action == 'start':
            if expected.running:
                raise RuntimeError('An instance is already running')
        else:
            _, expected = self.runtime(identifier)
            if action not in {'stop', 'qemu-devices', 'qemu-device', 'snapshots', 'snapshot-info'} and expected.bootstrap != 'Ready':
                raise RuntimeError('Wait for guest preparation before using guest tools')
        if action in RESEARCH_ACTIONS:
            self.research.validate(action, arguments)
        if action in CAPTURE_ACTIONS:
            self._validate_capture(action, arguments)
        if action == 'control-network':
            if arguments.get('action') not in {'status', 'stop'}:
                raise ValueError('Unsupported network capture command')
            session = arguments.get('session_id')
            if not isinstance(session, str) or len(session) != 32 or any(char not in '0123456789abcdef' for char in session):
                raise ValueError('Use the session_id returned by network capture start')
        if action == 'inspect':
            bundle = arguments.get('bundle', '')
            if not isinstance(bundle, str) or len(bundle) > 256 or '\x00' in bundle:
                raise ValueError('Invalid bundle name')
        if action == 'ui-action':
            self._validate_action(arguments)
            self.layout(arguments.get('snapshot_id', ''), identifier)
        return self._enqueue(action, identifier, instance, expected, arguments)

    def submit_workspace(self, action: str, **arguments) -> dict[str, Any]:
        if action not in WORKSPACE_ACTIONS:
            raise ValueError('Unknown workspace query')
        self.research.validate(action, arguments)
        return self._enqueue(action, '', None, None, arguments)

    def _enqueue(self, action: str, identifier: str, instance: InstanceRecord | None,
                 expected: RuntimeSnapshot | None, arguments: dict) -> dict[str, Any]:
        with self._lock:
            if self._closed:
                raise RuntimeError('Guest operations are shutting down')
            if self._active:
                raise RuntimeError('Another MCP guest operation is in progress; poll its operation ID')
            while len(self._jobs) >= 16:
                self._jobs.popitem(last=False)
            operation = GuestOperation(uuid4().hex, action, identifier)
            self._jobs[operation.id] = operation
            self._active = operation.id
        try:
            self.store.add_activity('info', 'MCP workspace operation' if action in WORKSPACE_ACTIONS else 'MCP guest operation', action, identifier)
            threading.Thread(target=self._run, args=(operation, instance, expected, arguments),
                             name=f'mcp-guest-{action}', daemon=True).start()
        except Exception:
            with self._lock:
                self._active = ''
                self._jobs.pop(operation.id, None)
            raise
        return operation.public()

    def operation(self, identifier: str, *, workspace: bool = False) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(identifier)
            if job is None:
                raise ValueError('Unknown or expired operation ID')
            if (job.action in WORKSPACE_ACTIONS) != workspace:
                raise ValueError('Operation scope does not match this tool')
            return job.public()

    def screenshot(self, identifier: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(identifier)
            if job is None or job.action != 'capture' or job.state != 'Succeeded' or not job.image:
                raise ValueError('No completed screenshot exists for this operation')
            return {'data': job.image, 'mime_type': 'image/png'}

    def layout(self, snapshot_id: str, identifier: str) -> LayoutRecord:
        with self._lock:
            record = self._layouts.get(snapshot_id)
        if record is None or record.instance_id != identifier or time.monotonic() >= record.expires_at:
            raise ValueError('UI snapshot expired; inspect the guest UI again')
        self.backend.require_runtime(record.runtime)
        return record

    def nodes(self, snapshot_id: str, identifier: str, offset: int = 0, limit: int = 50, query: str = '') -> dict[str, Any]:
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError('Use a nonnegative offset and a limit between 1 and 100')
        if not isinstance(query, str) or len(query) > 512:
            raise ValueError('Node query must be at most 512 characters')
        record = self.layout(snapshot_id, identifier)
        nodes = [node for node in record.snapshot.nodes if node.matches(query, 'All nodes')]
        rows = []
        for node in nodes[offset:offset + limit]:
            rows.append({'key': node.key, 'parent': node.parent, 'type': node.node_type,
                         'component_id': node.component_id[:256], 'text': node.text[:512],
                         'description': node.description[:512], 'enabled': node.enabled,
                         'visible': node.visible, 'clickable': node.clickable,
                         'editable': node.node_type in {'TextInput', 'TextArea', 'Search'},
                         'bounds': node.bounds.text if node.bounds else None})
        return {'snapshot_id': snapshot_id, 'instance_id': identifier, 'total': len(nodes),
                'nodes': rows, 'next_offset': offset + limit if offset + limit < len(nodes) else None}

    @staticmethod
    def _validate_capture(action: str, arguments: dict[str, Any]) -> None:
        if action == 'start-logs':
            if arguments.get('source', 'Hilog') not in ('All sources', *STREAM_COMMANDS):
                raise ValueError('Unsupported log source')
        elif action in {'start-syscalls', 'start-kernel-events'}:
            key = 'syscalls' if action == 'start-syscalls' else 'kernel-events'
            if arguments.get('category', RESEARCH_TOOL_BY_KEY[key].options[0]) not in RESEARCH_TOOL_BY_KEY[key].options:
                raise ValueError('Unsupported capture category')
            value = arguments.get('process_filter', '')
            if not isinstance(value, str) or len(value) > 256 or any(ord(char) < 32 for char in value):
                raise ValueError('Process filter must be at most 256 characters without control characters')
            if value.strip().isdecimal() and not 1 <= int(value.strip()) <= 2_147_483_647:
                raise ValueError('PID must be a positive integer')
        else:
            if arguments.get('kind') not in {'logs', 'syscalls', 'kernel-events'} or arguments.get('action') not in {'status', 'pause', 'resume', 'stop'}:
                raise ValueError('Unsupported Research capture command')
            session = arguments.get('session_id')
            if not isinstance(session, str) or len(session) != 32 or any(char not in '0123456789abcdef' for char in session):
                raise ValueError('Use the session_id returned by the capture start operation')

    @staticmethod
    def _validate_action(arguments: dict[str, Any]) -> None:
        if arguments.get('action') not in {'click', 'double-click', 'long-click', 'input-text'}:
            raise ValueError('Unsupported ArkUI action')
        text = arguments.get('text', '')
        if not isinstance(text, str) or len(text.encode('utf-8')) > 4096 or '\x00' in text:
            raise ValueError('Input text must be at most 4096 bytes without null characters')
        if arguments['action'] == 'input-text' and not text:
            raise ValueError('Input text is required')

    @staticmethod
    def _fingerprint(node: ArkUiNode) -> tuple:
        return (node.key, node.node_type, node.component_id, node.bundle, node.window_id,
                node.bounds, node.text, node.description, node.enabled, node.visible)

    def _transition(self, action: str, instance: InstanceRecord, expected: RuntimeSnapshot) -> dict[str, Any]:
        completed = threading.Event()
        response = []

        def callback(success, output):
            response.append((success, output))
            completed.set()

        if action == 'start':
            self.backend.start(instance, callback)
        else:
            self.backend.stop(callback, expected_runtime=expected)
        if not completed.wait(180):
            raise RuntimeError('Device command timed out; inspect runtime status before retrying')
        success, output = response[0]
        if not success:
            raise RuntimeError(output or 'Device command failed')
        current = self.backend.runtime_snapshot()
        if action == 'start':
            if not current.running or Path(current.config).resolve() != Path(instance.config).resolve():
                raise RuntimeError('The requested instance did not start')
        elif current.running:
            raise RuntimeError('The device is still running after the stop request')
        with self._lock:
            self._layouts.clear()
        self.research.clear()
        return {'running': current.running, 'bootstrap': current.bootstrap,
                'bootstrap_complete': current.running and current.bootstrap == 'Ready'}

    def _execute(self, job: GuestOperation, instance: InstanceRecord | None, expected: RuntimeSnapshot | None, arguments: dict):
        if job.action in WORKSPACE_ACTIONS:
            result, update = self.research.collect(job.action, '', None, arguments)
            return result, update, b''
        if job.action in {'start', 'stop'}:
            return self._transition(job.action, instance, expected), None, b''
        with self.backend.device_session(expected):
            if job.action in NETWORK_ACTIONS:
                result = self.backend.control_network_capture(
                    'start' if job.action == 'start-network' else arguments['action'], expected,
                    session_id=arguments.get('session_id', ''))
                return result, None, b''
            if job.action in CAPTURE_ACTIONS:
                options = dict(arguments)
                if job.action == 'control-capture':
                    kind, action = options.pop('kind'), options.pop('action')
                else:
                    kind = {'start-logs': 'logs', 'start-syscalls': 'syscalls', 'start-kernel-events': 'kernel-events'}[job.action]
                    action = 'start'
                    if kind == 'kernel-events':
                        options.setdefault('category', 'All events')
                result = self.backend.control_research_capture(
                    kind, action, expected, lambda: self.capture_changed(kind), **options)
                self.capture_changed(kind)
                return result, None, b''
            if job.action in RESEARCH_ACTIONS:
                result, update = self.research.collect(job.action, instance.id, expected, arguments)
                return result, update, b''
            if job.action == 'capture':
                directory = self.backend.root / 'runtime' / 'gui' / 'mcp'
                directory.mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryDirectory(prefix='capture-', dir=directory) as temporary:
                    for attempt in range(3):
                        destination = Path(temporary) / f'screen-{attempt}.png'
                        path = self.backend.input_recording().capture_screen(destination)
                        try:
                            with Image.open(path) as image:
                                if image.width * image.height > 20_000_000:
                                    raise ValueError('Guest screenshot exceeds the pixel limit')
                                image = image.convert('RGB')
                                image.thumbnail((1600, 1600))
                                output = BytesIO()
                                image.save(output, format='PNG', optimize=True)
                                data = output.getvalue()
                                if len(data) > 3 * 1024 * 1024:
                                    raise ValueError('Guest screenshot exceeds the transfer limit')
                                return {'image_id': job.id, 'width': image.width, 'height': image.height,
                                        'mime_type': 'image/png'}, None, data
                        except OSError as error:
                            if attempt == 2:
                                raise RuntimeError('HarmonyOS did not return a valid screenshot after three attempts') from error
                            time.sleep(0.25)
                            self.backend.require_runtime(expected)
            provider = self.backend.arkui_inspector()
            if job.action == 'inspect':
                snapshot = provider.inspect(arguments.get('bundle', ''))
                snapshot_id = uuid4().hex
                with self._lock:
                    while len(self._layouts) >= 4:
                        self._layouts.popitem(last=False)
                    self._layouts[snapshot_id] = LayoutRecord(instance.id, expected, snapshot, time.monotonic() + 60)
                return self.nodes(snapshot_id, instance.id), snapshot, b''
            record = self.layout(arguments['snapshot_id'], instance.id)
            node = next((node for node in record.snapshot.nodes if node.key == arguments.get('node_key')), None)
            if node is None:
                raise ValueError('Node key was not found in the requested UI snapshot')
            try:
                fresh = provider.inspect(record.snapshot.bundle)
                current = next((item for item in fresh.nodes if item.key == node.key), None)
                if current is None or self._fingerprint(current) != self._fingerprint(node):
                    raise RuntimeError('The UI component changed; inspect the guest UI again')
                if not current.enabled or not current.visible:
                    raise ValueError('The UI component is disabled or not visible')
                if arguments['action'] == 'input-text' and current.node_type not in {'TextInput', 'TextArea', 'Search'}:
                    raise ValueError('Text can only be entered into an editable UI component')
                self.backend.require_runtime(expected)
                provider.perform(current, arguments['action'], arguments.get('text', ''))
            finally:
                with self._lock:
                    self._layouts.clear()
            return {'performed': arguments['action'], 'refresh_required': True}, None, b''

    def _run(self, job: GuestOperation, instance: InstanceRecord | None, expected: RuntimeSnapshot | None, arguments: dict):
        snapshot = None
        result, image, error_message = {}, b'', ''
        try:
            result, snapshot, image = self._execute(job, instance, expected, arguments)
        except Exception as error:
            error_message = str(error)[:1000]
            state = 'Failed'
        else:
            state = 'Succeeded'
        finally:
            try:
                self.store.add_activity('success' if state == 'Succeeded' else 'error',
                                        'MCP workspace operation completed' if job.action in WORKSPACE_ACTIONS else 'MCP guest operation completed',
                                        job.action, job.instance_id)
            except (OSError, ValueError):
                logging.getLogger(__name__).warning('MCP operation completed but activity history could not be saved')
            finally:
                with self._lock:
                    job.result, job.image, job.error, job.state = result, image, error_message, state
                    self._active = ''
                    closed = self._closed
                    public = job.public()
                if not closed:
                    self.completed(public, snapshot)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._layouts.clear()
        self.research.clear()
