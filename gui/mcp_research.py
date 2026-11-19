from __future__ import annotations

from collections import OrderedDict
import base64
import hashlib
import os
import re
import stat
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import datetime, timezone
import json
import threading
import time
from pathlib import PurePosixPath
from typing import Any
from uuid import uuid4

from gui.application_manager import BUNDLE_PATTERN
from gui.backend import EmulatorBackend, RuntimeSnapshot
from gui.filesystem_explorer import normalize_remote_path
from gui.research_tools import RESEARCH_TOOL_BY_KEY
from gui.harmony_logs import LEVEL_CODES, STREAM_COMMANDS
from gui.syscall_trace import syscall_in_category
from gui.crash_analyzer import CrashArtifact, CRASH_ROOTS, MAX_ARTIFACTS, MAX_PREVIEW_BYTES
from gui.qemu_devices import MAX_DEVICE_DETAILS
from gui.research_workspace import ARTIFACT_TYPES


RESEARCH_ACTIONS = frozenset({'processes', 'process-details', 'applications', 'application-details',
                              'files', 'memory-maps', 'sockets', 'properties', 'logs', 'syscalls', 'kernel-events', 'packets',
                              'crashes', 'crash-report', 'http-flows', 'http-flow', 'qemu-devices', 'qemu-device',
                              'snapshots', 'snapshot-info', 'recording-state', 'input-events'})
WORKSPACE_ACTIONS = frozenset({'workspace-sessions', 'workspace-artifacts', 'workspace-note'})
MAX_PAGE_BYTES = 65_536
MAX_EVENT_ROWS = 10_000
PACKET_PROTOCOLS = ('All protocols', 'TLS', 'QUIC', 'TCP', 'UDP', 'ICMP', 'ICMPv6', 'ARP')
HTTP_BODY_LIMIT = 65_536
SENSITIVE_HEADERS = frozenset({'authorization', 'proxy-authorization', 'cookie', 'set-cookie',
                               'x-api-key', 'api-key', 'x-auth-token', 'x-csrf-token'})


@dataclass(frozen=True)
class ResearchUpdate:
    kind: str
    snapshot: Any


@dataclass(frozen=True)
class ResearchRecord:
    instance_id: str
    runtime: RuntimeSnapshot | None
    kind: str
    sections: dict[str, tuple[dict[str, Any], ...]]
    metadata: dict[str, Any]
    expires_at: float
    artifacts: dict[str, CrashArtifact] = field(default_factory=dict)
    flow_ids: frozenset[str] = frozenset()
    proxy_session: str = ''
    device_details: dict[str, tuple[dict, str]] = field(default_factory=dict)
    checkpoints: dict[str, dict] = field(default_factory=dict)


def bounded_row(values: dict[str, Any]) -> dict[str, Any]:
    result = {}
    truncated = []
    for key, value in values.items():
        if isinstance(value, str) and len(value) > 512:
            result[key] = value[:512]
            truncated.append(key)
        else:
            result[key] = value
    if truncated:
        result['truncated_fields'] = truncated
    return result


class ResearchQueries:
    def __init__(self, backend: EmulatorBackend):
        self.backend = backend
        self._records: OrderedDict[str, ResearchRecord] = OrderedDict()
        self._lock = threading.Lock()

    @staticmethod
    def validate(action: str, arguments: dict[str, Any]) -> None:
        if action not in RESEARCH_ACTIONS | WORKSPACE_ACTIONS:
            raise ValueError('Unknown Research query')
        query = arguments.get('query', '')
        if not isinstance(query, str) or len(query) > 512 or '\x00' in query:
            raise ValueError('Research query must be at most 512 characters without null characters')
        if action in {'processes', 'applications', 'files', 'memory-maps', 'sockets', 'properties', 'crashes', 'http-flows', 'qemu-devices', 'snapshots'}:
            key = {'files': 'filesystem', 'memory-maps': 'memory', 'sockets': 'network', 'http-flows': 'http-proxy'}.get(action, action)
            default = RESEARCH_TOOL_BY_KEY[key].options[0]
            if arguments.get('view', default) not in RESEARCH_TOOL_BY_KEY[key].options:
                raise ValueError('Unsupported Research view')
        if action == 'files':
            path = arguments.get('path', '/')
            if not isinstance(path, str) or not path.strip() or len(path) > 4096:
                raise ValueError('Guest path must be a nonempty absolute POSIX path of at most 4096 characters')
            normalize_remote_path(path)
        if action in {'process-details', 'memory-maps'}:
            pid = arguments.get('pid')
            if type(pid) is not int or not 1 <= pid <= 2_147_483_647:
                raise ValueError('PID must be a positive integer')
        if action == 'application-details':
            bundle = arguments.get('bundle', '')
            if not isinstance(bundle, str) or not 1 <= len(bundle) <= 256 or BUNDLE_PATTERN.fullmatch(bundle) is None:
                raise ValueError('Invalid application bundle')
        if action == 'logs':
            if arguments.get('source', 'All sources') not in ('All sources', *STREAM_COMMANDS):
                raise ValueError('Unsupported log source')
            if arguments.get('level', 'All levels') not in ('All levels', *LEVEL_CODES):
                raise ValueError('Unsupported log level')
        if action == 'syscalls':
            if arguments.get('category', 'All syscalls') not in RESEARCH_TOOL_BY_KEY['syscalls'].options:
                raise ValueError('Unsupported syscall category')
            pid = arguments.get('pid')
            if pid is not None and (type(pid) is not int or not 1 <= pid <= 2_147_483_647):
                raise ValueError('PID must be null or a positive integer')
        if action == 'kernel-events' and arguments.get('category', 'All events') not in RESEARCH_TOOL_BY_KEY['kernel-events'].options:
            raise ValueError('Unsupported kernel event category')
        if action == 'packets' and arguments.get('protocol', 'All protocols') not in PACKET_PROTOCOLS:
            raise ValueError('Unsupported packet protocol')
        if action == 'crash-report':
            for key in ('snapshot_id', 'artifact_id'):
                value = arguments.get(key)
                if not isinstance(value, str) or len(value) != 32 or any(char not in '0123456789abcdef' for char in value):
                    raise ValueError('Use snapshot_id and artifact_id from a recent crash listing')
        if action == 'http-flow':
            snapshot_id = arguments.get('snapshot_id')
            flow_id = arguments.get('flow_id')
            if not isinstance(snapshot_id, str) or len(snapshot_id) != 32 or any(char not in '0123456789abcdef' for char in snapshot_id):
                raise ValueError('Use snapshot_id from a recent HTTP flow listing')
            if not isinstance(flow_id, str) or not 1 <= len(flow_id) <= 256 or any(ord(char) < 32 for char in flow_id):
                raise ValueError('Use flow_id from the selected flow listing')
            for key in ('include_bodies', 'include_sensitive_headers'):
                if type(arguments.get(key, False)) is not bool:
                    raise ValueError(f'{key} must be a boolean')
        if action == 'qemu-device':
            for key in ('snapshot_id', 'device_id'):
                value = arguments.get(key)
                if not isinstance(value, str) or len(value) != 32 or any(char not in '0123456789abcdef' for char in value):
                    raise ValueError('Use snapshot_id and device_id from a recent QEMU inventory')
        if action == 'snapshot-info':
            for key in ('snapshot_id', 'checkpoint_id'):
                value = arguments.get(key)
                if not isinstance(value, str) or len(value) != 32 or any(char not in '0123456789abcdef' for char in value):
                    raise ValueError('Use snapshot_id and checkpoint_id from a recent snapshot inventory')
        if action == 'input-events' and arguments.get('mode', 'Touch and keyboard') not in RESEARCH_TOOL_BY_KEY['recording'].options:
            raise ValueError('Unsupported input event mode')
        if action in {'workspace-artifacts', 'workspace-note'}:
            keys = ('session_id', 'artifact_id') if action == 'workspace-note' else ('session_id',)
            for key in keys:
                value = arguments.get(key)
                if not isinstance(value, str) or re.fullmatch(r'[a-z0-9_-]{1,512}', value) is None:
                    raise ValueError('Use IDs from the registered Research Workspace')
        if action == 'workspace-artifacts' and arguments.get('kind', 'All artifacts') not in ('All artifacts', *ARTIFACT_TYPES):
            raise ValueError('Unsupported workspace artifact type')

    def _workspace(self, action: str, arguments: dict) -> tuple[dict, dict]:
        snapshot = self.backend.research_workspace()
        if len(snapshot.sessions) > 10_000 or len(snapshot.artifacts) > 10_000:
            raise RuntimeError('Workspace index exceeds the MCP limit of 10,000 sessions/artifacts')
        query = arguments.get('query', '')
        metadata = {'scope': 'Local Research Workspace; read-only, no guest connection required'}
        if action == 'workspace-sessions':
            rows = tuple(bounded_row(asdict(item)) for item in snapshot.sessions if item.matches(query))
            metadata['source_total'] = len(snapshot.sessions)
            return {'entries': rows}, metadata
        session = next((item for item in snapshot.sessions if item.id == arguments['session_id']), None)
        if session is None:
            raise ValueError('Workspace session was not found; list sessions again')
        metadata['session_id'] = session.id
        artifacts = tuple(item for item in snapshot.artifacts if item.session_id == session.id)
        if action == 'workspace-artifacts':
            kind = arguments.get('kind', 'All artifacts')
            rows = tuple(bounded_row({key: value for key, value in asdict(item).items() if key not in {'source', 'path'}})
                         for item in artifacts if item.matches(query, kind))
            metadata.update(kind=kind, source_total=len(artifacts))
            return {'entries': rows}, metadata
        artifact = next((item for item in artifacts if item.id == arguments['artifact_id']), None)
        if artifact is None or artifact.kind != 'Notes':
            raise ValueError('A registered Notes artifact from this session is required')
        relative = PurePosixPath(artifact.path)
        if (relative.is_absolute() or '..' in relative.parts or '\\' in artifact.path
            or relative.parts[:2] != ('sessions', session.id) or relative.suffix.casefold() not in {'.md', '.txt'}):
            raise ValueError('Note path is outside its workspace session')
        path = self.backend.research_artifact_path(artifact)
        directory = self.backend.research_session_directory(session).resolve()
        if not path.is_relative_to(directory):
            raise ValueError('Note path is outside its workspace session')
        limit = 256 * 1024
        flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_NOFOLLOW', 0)
        try:
            descriptor = os.open(path, flags)
        except OSError:
            raise ValueError('Workspace note file is unavailable; review it through the GUI') from None
        with os.fdopen(descriptor, 'rb') as source:
            before = os.fstat(source.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_size > limit:
                raise ValueError('Workspace notes must be regular files no larger than 256 KiB')
            content = source.read(limit + 1)
            after = os.fstat(source.fileno())
        if (len(content) > limit or len(content) != artifact.size or hashlib.sha256(content).hexdigest() != artifact.sha256
            or (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns)):
            raise RuntimeError('Note no longer matches its indexed size/hash; review it through the GUI')
        try:
            text = content.decode('utf-8')
        except UnicodeError:
            raise ValueError('Workspace note is not valid UTF-8 text') from None
        metadata.update(artifact_id=artifact.id, name=artifact.name[:512], size=len(content), sha256=artifact.sha256,
                        integrity_verified=True, encoding='utf-8', offset_basis='Unicode characters, not file byte offsets')
        return {'text': tuple({'offset': offset, 'text': text[offset:offset + 512]}
                              for offset in range(0, len(text), 512))}, metadata

    @staticmethod
    def _http_metadata(flow) -> dict:
        return bounded_row({
            'flow_id': flow.id, 'started': flow.started, 'completed': flow.completed, 'method': flow.method,
            'scheme': flow.scheme, 'host': flow.host, 'port': flow.port, 'path': flow.path, 'url': flow.url,
            'http_version': flow.http_version, 'status': flow.status, 'reason': flow.reason,
            'duration_ms': flow.duration_ms, 'content_type': flow.content_type,
            'request_size': flow.request_size, 'response_size': flow.response_size,
            'request_truncated': flow.request_truncated, 'response_truncated': flow.response_truncated,
            'client': flow.client, 'server': flow.server, 'error': flow.error,
        })

    @staticmethod
    def _http_body(body: bytes, headers, provider_truncated: bool, included: bool) -> tuple[tuple[dict, ...], dict]:
        metadata = {'included': included, 'provider_retained_bytes': len(body),
                    'provider_truncated': provider_truncated, 'limit_bytes': HTTP_BODY_LIMIT}
        if not included:
            return (), metadata
        preview = body[:HTTP_BODY_LIMIT]
        content_encoding = next((value for key, value in headers if key.casefold() == 'content-encoding'), '')
        try:
            if content_encoding and content_encoding.strip().casefold() != 'identity':
                raise UnicodeError('Encoded HTTP body')
            text = preview.decode('utf-8')
            encoding = 'utf-8'
        except UnicodeError:
            text = base64.b64encode(preview).decode('ascii')
            encoding = 'base64'
        metadata.update(encoding=encoding, content_encoding=content_encoding[:512], preview_bytes=len(preview),
                        preview_truncated=provider_truncated or len(body) > HTTP_BODY_LIMIT,
                        offset_basis='Characters in returned text, not original body byte offsets')
        return tuple({'offset': offset, 'text': text[offset:offset + 512]} for offset in range(0, len(text), 512)), metadata

    @staticmethod
    def _validate_artifact(artifact: CrashArtifact) -> None:
        path = artifact.remote_path
        if (not isinstance(path, str) or len(path) > 4096 or any(ord(char) < 32 for char in path)
            or any(part in {'.', '..'} for part in path.split('/'))
            or not any(PurePosixPath(root) in PurePosixPath(path).parents for root in CRASH_ROOTS)):
            raise ValueError('Crash artifact is outside the supported guest directories')

    def collect(self, action: str, identifier: str, expected: RuntimeSnapshot | None, arguments: dict[str, Any]):
        self.validate(action, arguments)
        query = arguments.get('query', '')
        metadata: dict[str, Any] = {'query': query}
        artifacts = {}
        flow_ids, proxy_session = frozenset(), ''
        device_details = {}
        checkpoints = {}
        if action in WORKSPACE_ACTIONS:
            if expected is not None or identifier:
                raise ValueError('Workspace queries use local scope, not a guest instance')
            sections, workspace_metadata = self._workspace(action, arguments)
            metadata.update(workspace_metadata)
            snapshot = None
        elif action == 'recording-state':
            rows = []
            for kind, getter in (('input', self.backend.input_recording_snapshot), ('screen', self.backend.screen_recording_snapshot)):
                try:
                    state = getter(expected_runtime=expected)
                except RuntimeError as error:
                    self.backend.require_runtime(expected)
                    rows.append(bounded_row({'kind': kind, 'available': False, 'state': 'Unavailable', 'error': str(error)}))
                    continue
                row = {'kind': kind, 'available': True, 'state': state.state, 'error': state.error}
                if kind == 'input':
                    row.update(retained_events=len(state.events),
                               active_elapsed_seconds=state.elapsed if state.state in {'Starting', 'Running', 'Stopping'} else None)
                else:
                    row.update(duration_seconds=state.elapsed, frames=state.frames, fps=state.fps, size=state.size)
                rows.append(bounded_row(row))
            sections = {'entries': tuple(rows)}
            metadata.update(scope='Read-only provider state; no recording, replay or file transfer is started')
            snapshot = None
        elif action == 'input-events':
            snapshot = self.backend.input_recording_snapshot(expected_runtime=expected)
            mode = arguments.get('mode', 'Touch and keyboard')
            matches = [item for item in snapshot.events if item.matches(query, mode)]
            sections = {'entries': tuple(bounded_row({
                'sequence': item.sequence, 'kind': item.kind, 'action': item.action,
                'start_x': item.start_x, 'start_y': item.start_y, 'end_x': item.end_x, 'end_y': item.end_y,
                'duration_ms': item.duration_ms, 'state': item.state,
            }) for item in matches[-MAX_EVENT_ROWS:])}
            metadata.update(mode=mode, state=snapshot.state, error=snapshot.error[:512],
                            retained=len(snapshot.events), matched=len(matches),
                            window_omitted=max(0, len(matches) - MAX_EVENT_ROWS), loss_statistics_available=False,
                            order='Provider sequence order within the latest matching window',
                            persistence='The provider reads recorded events after uiRecord stops; an empty active buffer is not proof of no input',
                            scope='Normalized input events only; raw recording data and replay commands are excluded')
        elif action == 'snapshots':
            snapshot = self.backend.snapshot_provider(identifier, require_hdc=False).snapshots(timeout=5.0)
            if len(snapshot) > 1000:
                raise RuntimeError('Snapshot inventory exceeds the MCP limit of 1,000 entries')
            view = arguments.get('view', 'All snapshots')
            rows = []
            for item in snapshot:
                if item.matches(query, view):
                    checkpoint_id = uuid4().hex
                    values = asdict(item)
                    description = item.description.encode('utf-8')
                    values['description'] = description[:65_536].decode('utf-8', errors='ignore')
                    values['description_truncated'] = len(description) > 65_536
                    checkpoints[checkpoint_id] = values
                    rows.append({'checkpoint_id': checkpoint_id, **bounded_row(asdict(item))})
            sections = {'entries': tuple(rows)}
            metadata.update(view=view, source_total=len(snapshot), query_timeout_seconds=5,
                            scope='QEMU snapshot inventory; Ready is a provider label, not an integrity or restore validation',
                            size_format='Provider formatted size, not a parsed byte count', clock_basis='QEMU-reported VM clock')
        elif action == 'snapshot-info':
            record = self.record(arguments['snapshot_id'], identifier)
            values = record.checkpoints.get(arguments['checkpoint_id']) if record.kind == 'snapshots' else None
            if values is None:
                raise ValueError('Checkpoint was not found in this inventory; list snapshots again')
            description = values['description']
            metadata.update(bounded_row({key: value for key, value in values.items() if key != 'description'}))
            metadata.update(observed_at=record.metadata['captured_at'], description_utf8_bytes=len(description.encode('utf-8')),
                            scope='Cached checkpoint metadata; no QMP mutation or successful-restore guarantee',
                            offset_basis='Unicode characters in description, not byte offsets')
            sections = {'text': tuple({'offset': offset, 'text': description[offset:offset + 512]}
                                     for offset in range(0, len(description), 512))}
            snapshot = None
        elif action == 'qemu-devices':
            snapshot = self.backend.inspect_qemu_devices()
            if len(snapshot.devices) > 256:
                raise RuntimeError('QEMU inventory exceeds the MCP limit of 256 devices')
            view = arguments.get('view', 'All buses')
            rows = []
            for device in snapshot.devices:
                if device.matches(query, view):
                    device_id = uuid4().hex
                    values = bounded_row({key: value for key, value in asdict(device).items() if key != 'details'})
                    preview = device.details.encode('utf-8')
                    details = preview[:MAX_DEVICE_DETAILS].decode('utf-8', errors='ignore')
                    detail_metadata = {**values, 'mcp_preview_truncated': len(preview) > MAX_DEVICE_DETAILS,
                                       'provider_truncation_marker': device.details.endswith('[Device tree preview truncated]'),
                                       'preview_utf8_bytes': len(details.encode('utf-8')), 'preview_limit_bytes': MAX_DEVICE_DETAILS}
                    device_details[device_id] = (detail_metadata, details)
                    rows.append({'device_id': device_id, **values})
            sections = {'entries': tuple(rows)}
            metadata.update(view=view, source_total=len(snapshot.devices), status=snapshot.status, version=snapshot.version,
                            scope='Read-only QEMU observations; queue, IRQ and activity fields retain provider semantics')
        elif action == 'qemu-device':
            record = self.record(arguments['snapshot_id'], identifier)
            entry = record.device_details.get(arguments['device_id']) if record.kind == 'qemu-devices' else None
            if entry is None:
                raise ValueError('Device was not found in this inventory; collect QEMU devices again')
            values, details = entry
            metadata.update(values)
            metadata.update(inventory_snapshot_id=arguments['snapshot_id'],
                            observed_at=record.metadata['captured_at'],
                            scope='Details from the original inventory, not a fresh QMP query',
                            offset_basis='Unicode characters in preview, not byte offsets')
            sections = {'text': tuple({'offset': offset, 'text': details[offset:offset + 512]}
                                     for offset in range(0, len(details), 512))}
            snapshot = None
        elif action == 'http-flows':
            snapshot = self.backend.http_proxy_snapshot(expected_runtime=expected)
            view = arguments.get('view', 'All traffic')
            flows = tuple(flow for flow in snapshot.flows if flow.matches(query, view))
            sections = {'entries': tuple(self._http_metadata(flow) for flow in flows)}
            flow_ids, proxy_session = frozenset(flow.id for flow in flows), snapshot.session_path
            metadata.update(view=view, source_total=len(snapshot.flows), running=snapshot.running,
                            guest_routed=snapshot.guest_routed, error=snapshot.error[:512],
                            bytes_sent=snapshot.bytes_sent, bytes_received=snapshot.bytes_received,
                            timestamp_basis='Provider Unix time seconds', order='Newest to oldest',
                            scope='Observed proxy flows, not all guest traffic; list excludes headers and bodies')
        elif action == 'http-flow':
            record = self.record(arguments['snapshot_id'], identifier)
            if record.kind != 'http-flows' or arguments['flow_id'] not in record.flow_ids:
                raise ValueError('Flow was not found in this listing; collect HTTP flows again')
            snapshot = self.backend.http_proxy_snapshot(expected_runtime=expected)
            if snapshot.session_path != record.proxy_session:
                raise RuntimeError('HTTP proxy session changed; collect flows again')
            flow = next((item for item in snapshot.flows if item.id == arguments['flow_id']), None)
            if flow is None:
                raise ValueError('Flow was cleared or evicted; collect HTTP flows again')
            metadata.update(self._http_metadata(flow))
            include_sensitive = arguments.get('include_sensitive_headers', False)
            include_bodies = arguments.get('include_bodies', False)
            sections = {}
            metadata['sensitive_headers_included'] = include_sensitive
            for side in ('request', 'response'):
                headers = getattr(flow, f'{side}_headers')
                sections[f'{side}_headers'] = tuple(bounded_row({
                    'name': name, 'value': value if include_sensitive or name.casefold() not in SENSITIVE_HEADERS else '[redacted]',
                    'redacted': not include_sensitive and name.casefold() in SENSITIVE_HEADERS,
                }) for name, value in headers[:256])
                metadata[f'{side}_headers_omitted'] = max(0, len(headers) - 256)
                sections[f'{side}_body'], metadata[f'{side}_body'] = self._http_body(
                    getattr(flow, f'{side}_body'), headers, getattr(flow, f'{side}_truncated'), include_bodies)
            metadata['scope'] = 'Read-only flow detail; bodies and URLs may contain secrets even when sensitive headers are redacted'
        elif action == 'crashes':
            snapshot = self.backend.crash_analyzer().scan()
            if len(snapshot.artifacts) > MAX_ARTIFACTS:
                raise RuntimeError('Crash index exceeded the provider limit')
            view = arguments.get('view', 'All artifacts')
            rows = []
            for artifact in snapshot.artifacts:
                self._validate_artifact(artifact)
                if artifact.matches(query, view):
                    artifact_id = uuid4().hex
                    artifacts[artifact_id] = artifact
                    rows.append({'artifact_id': artifact_id, **bounded_row(asdict(artifact))})
            sections = {'entries': tuple(rows)}
            metadata.update(view=view, source_total=len(snapshot.artifacts), scan_limit=MAX_ARTIFACTS,
                            scanned_roots=list(snapshot.scanned_roots), modified_basis='Unix time seconds')
        elif action == 'crash-report':
            record = self.record(arguments['snapshot_id'], identifier)
            artifact = record.artifacts.get(arguments['artifact_id']) if record.kind == 'crashes' else None
            if artifact is None:
                raise ValueError('Artifact was not found in this crash listing; scan again')
            self._validate_artifact(artifact)
            provider = self.backend.crash_analyzer()
            current = next((item for item in provider.scan().artifacts if item.remote_path == artifact.remote_path), None)
            if current is None or (current.modified, current.size) != (artifact.modified, artifact.size):
                raise RuntimeError('Crash artifact changed or disappeared; scan again before reading it')
            report = provider.load_report(current)
            if (report.artifact.remote_path, report.artifact.modified, report.artifact.size) != (
                artifact.remote_path, artifact.modified, artifact.size
            ):
                raise RuntimeError('Crash report did not match the selected artifact')
            preview = report.text.encode('utf-8')
            text = preview[:MAX_PREVIEW_BYTES].decode('utf-8', errors='ignore')
            sections = {'text': tuple({'offset': offset, 'text': text[offset:offset + 512]}
                                      for offset in range(0, len(text), 512))}
            metadata.update(artifact=bounded_row(asdict(report.artifact)),
                            preview_truncated=report.truncated or len(preview) > MAX_PREVIEW_BYTES,
                            preview_utf8_bytes=len(text.encode('utf-8')), preview_limit_bytes=MAX_PREVIEW_BYTES,
                            text_format='UTF-8 decoded provider preview; NUL characters removed by provider',
                            offset_basis='Unicode characters in preview, not file byte offsets',
                            verification='Path, size and modification time rechecked before reading; not a content hash')
            snapshot = report
        elif action == 'packets':
            snapshot = self.backend.network_packets(expected_runtime=expected)
            protocol = arguments.get('protocol', 'All protocols')
            matches = [item for item in snapshot.packets if item.matches(query, protocol)]
            sections = {'entries': tuple(bounded_row({
                'number': item.number, 'timestamp': item.timestamp, 'protocol': item.protocol,
                'source': item.source, 'destination': item.destination, 'length': item.length, 'info': item.info,
            }) for item in matches[-MAX_EVENT_ROWS:])}
            metadata.update(protocol=protocol, source_total=snapshot.total, retained=len(snapshot.packets),
                            provider_omitted=snapshot.dropped, matched=len(matches),
                            window_omitted=max(0, len(matches) - MAX_EVENT_ROWS),
                            capturing=self.backend.network_capture_active,
                            scope='Packet metadata only; payload and host capture path are excluded',
                            timestamp_basis='Provider host-local time of day, not a Unix timestamp',
                            order='Oldest to newest within the latest matching window')
        elif action == 'logs':
            snapshot = self.backend.harmony_log_snapshot(expected_runtime=expected)
            source = arguments.get('source', 'All sources')
            level = arguments.get('level', 'All levels')
            matches = [item for item in snapshot.events if item.matches(query, source, level)]
            sections = {'entries': tuple(bounded_row(asdict(item)) for item in matches[-MAX_EVENT_ROWS:])}
            metadata.update(source=source, level=level, sources=list(snapshot.sources),
                            timestamp_basis='Provider text: hilog guest calendar time or kernel uptime')
        elif action == 'syscalls':
            snapshot = self.backend.syscall_trace_snapshot(expected_runtime=expected)
            category = arguments.get('category', 'All syscalls')
            pid = arguments.get('pid')
            value = query.strip().casefold()
            matches = []
            for event in snapshot.events:
                item = replace(event, pathnames=list(event.pathnames), details=dict(event.details))
                if (pid is not None and item.pid != pid) or not syscall_in_category(item.name, category):
                    continue
                decoded = item.arguments_text()
                result = item.result_text()
                if value and not any(value in str(field).casefold() for field in (
                    item.process, item.pid, item.tid, item.name, item.number, decoded, result,
                )):
                    continue
                matches.append(bounded_row({
                    'timestamp': item.timestamp, 'process': item.process, 'pid': item.pid, 'tid': item.tid,
                    'cpu': item.cpu, 'number': item.number, 'name': item.name,
                    'arguments': decoded, 'raw_arguments': [hex(argument) for argument in item.arguments],
                    'result': str(item.result) if item.result is not None else None,
                    'decoded_result': result, 'duration_us': item.duration_us,
                    'pending': item.result is None,
                }))
            sections = {'entries': tuple(matches[-MAX_EVENT_ROWS:])}
            metadata.update(category=category, pid=pid, timestamp_basis='Guest trace clock seconds, not Unix time')
        elif action == 'kernel-events':
            snapshot = self.backend.kernel_event_snapshot(expected_runtime=expected)
            category = arguments.get('category', 'All events')
            matches = [item for item in snapshot.events if item.matches(query, category)]
            sections = {'entries': tuple(bounded_row(asdict(item)) for item in matches[-MAX_EVENT_ROWS:])}
            metadata.update(category=category, enabled_events=list(snapshot.enabled_events),
                            timestamp_basis='Guest trace clock seconds, not Unix time')
        elif action == 'processes':
            snapshot = self.backend.process_explorer().load()
            view = arguments.get('view', 'All states')
            rows = [bounded_row({**asdict(item), 'state_name': item.state_name})
                    for item in snapshot.processes if item.matches(query, view)]
            sections = {'entries': tuple(rows)}
            metadata.update(view=view, source_total=len(snapshot.processes), cpu_basis='Lifetime average from /proc')
        elif action == 'applications':
            snapshot = self.backend.application_manager().load()
            view = arguments.get('view', 'All applications')
            sections = {'entries': tuple(bounded_row(asdict(item)) for item in snapshot.applications if item.matches(query, view))}
            metadata.update(view=view, source_total=len(snapshot.applications))
        elif action == 'files':
            snapshot = self.backend.filesystem().list_directory(normalize_remote_path(arguments.get('path', '/')))
            view = arguments.get('view', 'All entries')
            sections = {'entries': tuple(bounded_row({**asdict(item), 'type_name': item.type_name})
                                         for item in snapshot.entries if item.matches(query, view))}
            metadata.update(view=view, path=snapshot.path, source_total=len(snapshot.entries))
        elif action == 'memory-maps':
            provider = self.backend.memory_inspector()
            selected = provider.resolve_process(str(arguments['pid']), provider.processes())
            snapshot = provider.load_maps(selected)
            current = provider.resolve_process(str(selected.pid), provider.processes())
            if snapshot.process != selected or current != selected:
                raise RuntimeError('The process changed during inspection; refresh and query it again')
            view = arguments.get('view', 'All mappings')
            value = query.strip().casefold()
            sections = {'entries': tuple(bounded_row({
                'start': hex(item.start), 'end': hex(item.end), 'offset': hex(item.offset),
                'size': item.size, 'permissions': item.permissions, 'device': item.device,
                'inode': item.inode, 'path': item.path, 'module': item.module,
            }) for item in snapshot.regions if item.matches(view)
                and (not value or value in item.path.casefold() or value in item.module.casefold()))}
            metadata.update(process=bounded_row(asdict(selected)), view=view, source_total=len(snapshot.regions),
                            mapped_bytes=snapshot.mapped_bytes, readable_bytes=snapshot.readable_bytes,
                            address_format='Hexadecimal strings; no memory contents are read')
        elif action == 'sockets':
            snapshot = self.backend.network_monitor().load()
            view = arguments.get('view', 'All protocols')
            sections = {'entries': tuple(bounded_row(asdict(item)) for item in snapshot.sockets if item.matches(query, view))}
            metadata.update(view=view, source_total=len(snapshot.sockets), tcp=snapshot.tcp, udp=snapshot.udp,
                            unix=snapshot.unix, owned=snapshot.owned,
                            scope='Socket metadata; not packet capture or connection history')
        elif action == 'properties':
            snapshot = self.backend.load_system_properties()
            view = arguments.get('view', 'All namespaces')
            sections = {'entries': tuple(bounded_row(asdict(item)) for item in snapshot.properties if item.matches(query, view))}
            metadata.update(view=view, source_total=len(snapshot.properties), sources=list(snapshot.sources))
        elif action == 'process-details':
            provider = self.backend.process_explorer()
            processes = provider.load().processes
            selected = next((item for item in processes if item.pid == arguments['pid']), None)
            if selected is None:
                raise ValueError('Process was not found in the active guest')
            snapshot = provider.details(selected)
            if snapshot.pid != selected.pid or snapshot.name != selected.name or snapshot.command != selected.command:
                raise RuntimeError('The process changed during inspection; refresh and query it again')
            metadata.update(bounded_row({field.name: getattr(snapshot, field.name) for field in fields(snapshot)
                                         if field.name not in {'threads', 'descriptors'}}))
            sections = {'threads': tuple(bounded_row({**asdict(item), 'state_name': item.state_name}) for item in snapshot.threads),
                        'descriptors': tuple(bounded_row(asdict(item)) for item in snapshot.descriptors)}
        else:
            provider = self.backend.application_manager()
            applications = provider.load().applications
            selected = next((item for item in applications if item.bundle == arguments['bundle']), None)
            if selected is None:
                raise ValueError('Application was not found in the active guest')
            snapshot = provider.details(selected)
            if snapshot.application.bundle != selected.bundle:
                raise RuntimeError('Bundle metadata did not match the requested application')
            metadata['application'] = bounded_row(asdict(snapshot.application))
            metadata.update(bounded_row({field.name: getattr(snapshot, field.name) for field in fields(snapshot)
                                         if field.name not in {'application', 'modules', 'abilities', 'permissions', 'raw'}}))
            sections = {
                'abilities': tuple(bounded_row(asdict(item)) for item in snapshot.abilities),
                'modules': tuple(bounded_row({'name': item.name, 'main_ability': item.main_ability,
                                              'hap_path': item.hap_path, 'module_type': item.module_type,
                                              'ability_count': len(item.abilities)}) for item in snapshot.modules),
                'permissions': tuple(bounded_row({'name': item}) for item in snapshot.permissions),
            }
        if action in {'logs', 'syscalls', 'kernel-events'}:
            metadata.update(bounded_row({
                'state': snapshot.state, 'error': snapshot.error, 'received': snapshot.received,
                'provider_dropped': snapshot.dropped, 'source_total': len(snapshot.events),
                'matched': len(matches), 'window_omitted': max(0, len(matches) - MAX_EVENT_ROWS),
                'order': 'Oldest to newest within the latest matching window',
                'scope': 'Buffered observations only; no capture is started or changed',
            }))
        if any(len(rows) > 10_000 for rows in sections.values()):
            raise RuntimeError('Research result exceeded the entry limit')
        metadata['captured_at'] = datetime.now(timezone.utc).isoformat()
        record_id = uuid4().hex
        record = ResearchRecord(identifier, expected, action, sections, metadata, time.monotonic() + 120,
                                artifacts=artifacts, flow_ids=flow_ids, proxy_session=proxy_session,
                                device_details=device_details, checkpoints=checkpoints)
        with self._lock:
            while len(self._records) >= 6:
                self._records.popitem(last=False)
            self._records[record_id] = record
        update = None if action in WORKSPACE_ACTIONS | {'logs', 'syscalls', 'kernel-events', 'packets', 'http-flows', 'http-flow', 'qemu-device', 'snapshot-info', 'recording-state', 'input-events'} else ResearchUpdate(action, snapshot)
        return self.page(record_id, identifier, next(iter(sections)), workspace=action in WORKSPACE_ACTIONS), update

    def record(self, record_id: str, identifier: str, *, workspace: bool = False) -> ResearchRecord:
        with self._lock:
            record = self._records.get(record_id)
        if record is None or record.instance_id != identifier or time.monotonic() >= record.expires_at:
            raise ValueError('Research result expired; collect a new snapshot')
        if (record.runtime is None) != workspace:
            raise ValueError('Result scope does not match this tool')
        if record.runtime is not None:
            self.backend.require_runtime(record.runtime)
        return record

    def page(self, record_id: str, identifier: str, section: str = 'entries', offset: int = 0, limit: int = 50,
             *, workspace: bool = False) -> dict[str, Any]:
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError('Use a nonnegative offset and a limit between 1 and 100')
        record = self.record(record_id, identifier, workspace=workspace)
        if section not in record.sections:
            raise ValueError('Unknown result section; use a section listed in available_sections')
        rows = record.sections[section]
        result = {'snapshot_id': record_id, 'instance_id': identifier, 'kind': record.kind,
                  'section': section, 'available_sections': list(record.sections),
                  'metadata': record.metadata, 'total': len(rows), 'entries': [], 'next_offset': None}
        size = len(json.dumps(result, ensure_ascii=False).encode('utf-8')) + 32
        if size > MAX_PAGE_BYTES:
            raise RuntimeError('Research metadata exceeded the page limit')
        for row in rows[offset:offset + limit]:
            row_size = len(json.dumps(row, ensure_ascii=False).encode('utf-8')) + 2
            if size + row_size > MAX_PAGE_BYTES:
                if not result['entries']:
                    raise RuntimeError('Research entry exceeded the page limit')
                break
            result['entries'].append(row)
            size += row_size
        next_offset = offset + len(result['entries'])
        result['next_offset'] = next_offset if next_offset < len(rows) else None
        return result

    def clear(self) -> None:
        with self._lock:
            self._records.clear()
