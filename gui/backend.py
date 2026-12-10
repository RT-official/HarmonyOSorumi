from __future__ import annotations

import logging
import os
import socket
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable
from uuid import uuid4

import psutil

from gui.application_manager import ApplicationDetails, ApplicationEntry, ApplicationManagerProvider, ApplicationSnapshot
from gui.arkui_inspector import ArkUiInspectorProvider, ArkUiNode, ArkUiSnapshot
from gui.crash_analyzer import CrashAnalyzerProvider, CrashArtifact, CrashReport, CrashSnapshot
from gui.filesystem_explorer import FileSystemEntry, FileSystemProvider, FileSystemSnapshot
from gui.harmony_logs import HarmonyLogEvent, HarmonyLogProvider, HarmonyLogSnapshot
from gui.http_proxy import HttpFlow, HttpProxyProvider, HttpProxySnapshot
from gui.input_recording import InputEvent, InputRecordingProvider, RecordingSnapshot
from gui.image_downloads import ImageDownloader
from gui.kernel_events import KernelEvent, KernelEventProvider, KernelEventSnapshot
from gui.memory_inspector import GuestProcess, MemoryInspectorProvider, MemoryMapSnapshot, MemoryRegion
from gui.network_monitor import NetworkMonitorProvider, NetworkSnapshot, PacketSnapshot
from gui.process_explorer import ProcessDetails, ProcessEntry, ProcessExplorerProvider, ProcessSnapshot
from gui.provisioning import ProvisioningProfile, ProvisioningProvider, ProvisioningResult, ProvisioningStore
from gui.qemu_devices import QemuDeviceProvider, QemuDeviceSnapshot
from gui.research_workspace import ResearchArtifact, ResearchSession, ResearchWorkspace, ResearchWorkspaceSnapshot
from gui.screen_recording import ScreenRecordingProvider, ScreenRecordingSnapshot
from gui.snapshots import SnapshotEntry, SnapshotProvider
from gui.store import GuiStore, InstanceRecord
from gui.syscall_trace import SyscallEvent, TraceSnapshot, TracefsProvider
from gui.system_properties import SystemPropertyProvider, SystemPropertySnapshot
from harmony.hdc import hdc_target
from harmony.paths import ProjectPaths
from harmony.qemu import HDC_HOST
from harmony.runtime import bootstrap_process_is_running, load_active_runtime_state
from harmony.state import RuntimeStateError


HDC_SERVER_PORT = 8710
OutputCallback = Callable[[bool, str], None]


@dataclass(slots=True)
class RuntimeSnapshot:
    """Reúne o estado necessário para atualizar os indicadores da interface."""

    running: bool
    pid: int | None = None
    config: str = ""
    hdc_port: int = 8711
    qmp_port: int = 9711
    bootstrap: str = "Stopped"
    cpu_percent: float = 0.0
    memory_bytes: int = 0
    uptime_seconds: int = 0
    process_started_at: float = 0.0


class EmulatorBackend:
    """Executa operações do gerenciador sem acoplar a interface ao QEMU."""

    def __init__(self, root: Path, store: GuiStore,) -> None:

        self.root = root.resolve()
        self.paths = ProjectPaths(self.root)
        self.store = store
        self.image_downloader = ImageDownloader(self.root, store)
        self.python = sys.executable

        self._processes: dict[int, psutil.Process] = {}
        self._hdc_status = "Ready"
        self._hdc_status_checked_at = 0.0
        self._diagnostics_cache: dict[str, str] | None = None
        self._diagnostics_lock = threading.Lock()
        self._device_lock = threading.Lock()
        self._capture_lock = threading.RLock()
        self._network_lock = threading.RLock()
        self._mcp_network_capture = None
        self._network_monitor_runtime: RuntimeSnapshot | None = None
        self._mcp_captures: dict[str, tuple[str, RuntimeSnapshot, object]] = {}
        self._application_manager: ApplicationManagerProvider | None = None
        self._arkui_inspector: ArkUiInspectorProvider | None = None
        self._crash_analyzer: CrashAnalyzerProvider | None = None
        self._filesystem: FileSystemProvider | None = None
        self._harmony_logs: HarmonyLogProvider | None = None
        self._http_proxy = HttpProxyProvider(self.root)
        self._http_proxy_runtime: RuntimeSnapshot | None = None
        self._input_recording: InputRecordingProvider | None = None
        self._input_recording_runtime: RuntimeSnapshot | None = None
        self._kernel_events: KernelEventProvider | None = None
        self._memory_inspector: MemoryInspectorProvider | None = None
        self._network_monitor: NetworkMonitorProvider | None = None
        self._process_explorer: ProcessExplorerProvider | None = None
        self._provisioning_store = ProvisioningStore(self.root)
        self._qemu_devices: QemuDeviceProvider | None = None
        self._research_workspace = ResearchWorkspace(self.root)
        self._screen_recording = ScreenRecordingProvider(self.root)
        self._screen_recording_runtime: RuntimeSnapshot | None = None
        self._syscall_trace: TracefsProvider | None = None
        self._harmony_logs_runtime: RuntimeSnapshot | None = None
        self._syscall_trace_runtime: RuntimeSnapshot | None = None
        self._kernel_events_runtime: RuntimeSnapshot | None = None
        self._system_properties: SystemPropertyProvider | None = None

    @property
    def qemu_binary(self,) -> Path:

        return self.paths.qemu_binary

    @property
    def hdc_binary(self,) -> Path:

        return self.paths.hdc_binary

    def tool_status(self,) -> dict[str, str]:

        return {

            "qemu": "Ready" if self.qemu_binary.is_file() else "Missing",
            "hdc": self.hdc_status(),
            "accelerator": self.detect_accelerator(),

        }

    @staticmethod
    def hdc_server_is_running(timeout: float = 0.2,) -> bool:
        """Sonda o servidor local sem iniciar um novo processo HDC."""

        try:

            with socket.create_connection((HDC_HOST, HDC_SERVER_PORT), timeout=timeout):

                return True

        except OSError:

            return False

    def hdc_status(self,) -> str:

        if not self.hdc_binary.is_file():

            return "Missing"

        snapshot = self.runtime_snapshot()

        if not snapshot.running:

            return "Ready"

        now = time.monotonic()

        if now - self._hdc_status_checked_at < 2:

            return self._hdc_status

        self._hdc_status_checked_at = now

        if not self.hdc_server_is_running():

            self._hdc_status = "Starting"

            return self._hdc_status

        try:

            result = subprocess.run(

                [str(self.hdc_binary), "list", "targets"],
                text=True,
                encoding="utf-8",
                errors="replace",
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=2,
                check=False,

            )
            targets = {line.strip() for line in result.stdout.splitlines()}
            self._hdc_status = (

                "Connected"
                if hdc_target(snapshot.hdc_port) in targets
                else "Waiting"

            )

        except (OSError, subprocess.TimeoutExpired):

            self._hdc_status = "Unavailable"

        return self._hdc_status

    @staticmethod
    def detect_accelerator() -> str:

        if os.name == "nt":

            return "WHPX/TCG"

        kvm = Path("/dev/kvm")

        return "KVM" if kvm.exists() and os.access(kvm, os.R_OK | os.W_OK) else "TCG"

    def runtime_snapshot(self,) -> RuntimeSnapshot:

        try:

            state = load_active_runtime_state(self.paths)

        except (OSError, RuntimeStateError):

            return RuntimeSnapshot(False)

        if state is None:

            return RuntimeSnapshot(False)

        try:

            process = self._processes.get(state.pid)

            if process is None or not process.is_running():

                process = psutil.Process(state.pid)
                self._processes[state.pid] = process

            memory_bytes = process.memory_info().rss
            uptime_seconds = max(0, int(time.time() - process.create_time()))
            cpu_percent = process.cpu_percent(interval=None)
            process_started_at = process.create_time()

        except psutil.Error:

            return RuntimeSnapshot(False)

        return RuntimeSnapshot(

            running=True,
            pid=state.pid,
            config=str(state.config_path),
            hdc_port=state.hdc_port,
            qmp_port=state.qmp_port,
            bootstrap="Preparing" if bootstrap_process_is_running(state) else "Ready",
            cpu_percent=cpu_percent,
            memory_bytes=memory_bytes,
            uptime_seconds=uptime_seconds,
            process_started_at=process_started_at,

        )

    def run_cli(self, arguments: list[str], callback: OutputCallback, *, timeout: float | None = None) -> None:
        """Executa a CLI em segundo plano e devolve sua saída à fila da GUI."""

        def worker() -> None:

            try:

                result = subprocess.run(

                    [self.python, "-m", "harmony", *arguments],
                    cwd=self.root,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    timeout=timeout,
                    check=False,

                )
                callback(result.returncode == 0, result.stdout.strip())

            except (OSError, subprocess.TimeoutExpired) as error:

                callback(False, str(error))

        threading.Thread(target=worker, daemon=True).start()

    def start(self, instance: InstanceRecord, callback: OutputCallback,) -> None:

        self._device_transition(lambda completed: self._start(instance, completed), callback)

    def stop(self, callback: OutputCallback, *, expected_runtime: RuntimeSnapshot | None = None) -> None:

        self._device_transition(lambda completed: self._stop(completed, expected_runtime), callback)

    @contextmanager
    def device_access(self):

        if not self._device_lock.acquire(blocking=False):
            raise RuntimeError('Another device operation is in progress')
        try:
            yield
        finally:
            self._device_lock.release()

    @property
    def device_busy(self) -> bool:

        return self._device_lock.locked()

    def _device_transition(self, operation, callback: OutputCallback) -> None:

        if not self._device_lock.acquire(blocking=False):
            raise RuntimeError('Another device operation is in progress')
        finished = threading.Event()
        completion_lock = threading.Lock()

        def completed(success: bool, output: str) -> None:
            with completion_lock:
                if finished.is_set():
                    return
                finished.set()
                self._device_lock.release()
            callback(success, output)

        try:
            operation(completed)
        except Exception:
            with completion_lock:
                if not finished.is_set():
                    finished.set()
                    self._device_lock.release()
            raise

    @staticmethod
    def runtime_identity(snapshot: RuntimeSnapshot) -> tuple:

        return (str(Path(snapshot.config).resolve()), snapshot.pid, snapshot.process_started_at, snapshot.hdc_port)

    def require_runtime(self, expected: RuntimeSnapshot) -> RuntimeSnapshot:

        current = self.runtime_snapshot()
        if not current.running or self.runtime_identity(current) != self.runtime_identity(expected):
            raise RuntimeError('The active device changed; refresh its status before continuing')
        return current

    @contextmanager
    def device_session(self, expected: RuntimeSnapshot):

        with self.device_access():
            self.require_runtime(expected)
            yield
            self.require_runtime(expected)

    def _start(self, instance: InstanceRecord, callback: OutputCallback,) -> None:

        if self.runtime_snapshot().running:
            raise RuntimeError('An instance is already running')

        try:
            self.store.add_activity("info", "Instance start requested", instance.name, instance.id)
        except (OSError, ValueError):
            logging.getLogger(__name__).warning("Could not save instance start request", exc_info=True)

        def completed(success: bool, output: str,) -> None:

            try:
                if success:
                    self.store.mark_started(instance.id)
                    self.store.add_activity('success', 'Instance started', output, instance.id)
                else:
                    self.store.add_activity('error', 'Instance failed to start', output, instance.id)
            except (OSError, ValueError) as error:
                callback(success, f'{output}\n[!] Unable to update instance records: {error}'.strip())
            else:
                callback(success, output)

        self.run_cli(

            [

                "start",
                instance.config,
                "--hdc-port",
                str(instance.hdc_port),
                "--cpus",
                str(instance.cpus),
                "--memory-mib",
                str(instance.memory_mib),
                "--accelerator",
                instance.accelerator.casefold(),

            ],
            completed,
            timeout=120.0,

        )

    def _stop(self, callback: OutputCallback, expected_runtime: RuntimeSnapshot | None = None) -> None:

        if expected_runtime is not None:
            self.require_runtime(expected_runtime)

        self._application_manager = None
        self._arkui_inspector = None
        self._crash_analyzer = None
        self._filesystem = None
        self._memory_inspector = None
        self._process_explorer = None
        self._qemu_devices = None
        self._system_properties = None
        cleanup_errors = []
        for method in (
            "stop_harmony_logs", "stop_http_proxy", "stop_network_capture",
            "stop_input_recording", "stop_screen_recording", "stop_kernel_events",
            "stop_syscall_trace",
        ):
            try:
                getattr(self, method)()
            except Exception as error:
                cleanup_errors.append(f"{method}: {error}")
        self._network_monitor = None

        def completed(success: bool, output: str,) -> None:

            try:
                self.store.add_activity('success' if success else 'error',
                                        'Instance stopped' if success else 'Stop failed', output)
            except (OSError, ValueError) as error:
                cleanup_errors.append(f"Unable to update activity records: {error}")
            callback(success, "\n".join([output, *(f"[!] {error}" for error in cleanup_errors)]).strip())

        self.run_cli(["stop"], completed, timeout=120.0)

    def validate(self, instance: InstanceRecord, callback: OutputCallback,) -> None:

        self.run_cli(["validate", instance.config], callback)

    def wake(self, callback: OutputCallback,) -> None:

        self.run_cli(["wake"], callback)

    def open_browser(self, callback: OutputCallback,) -> None:

        self.run_cli(["browser"], callback)

    def shell(self, command: str, callback: OutputCallback,) -> None:

        self.run_cli(["shell", command], callback)

    def filesystem(self,) -> FileSystemProvider:
        """Relaciona o navegador à porta HDC pertencente à instância ativa."""

        snapshot = self.runtime_snapshot()

        if not snapshot.running:

            raise RuntimeError("Start the HarmonyOS instance before browsing its file system")

        if not self.hdc_binary.is_file():

            raise RuntimeError(f"HDC client was not found: {self.hdc_binary}")

        if self._filesystem is None or self._filesystem.port != snapshot.hdc_port:

            self._filesystem = FileSystemProvider(

                self.hdc_binary,
                snapshot.hdc_port,

            )

        return self._filesystem

    def load_filesystem(self, path: str,) -> FileSystemSnapshot:

        return self.filesystem().list_directory(path)

    def receive_filesystem_entry(self, entry: FileSystemEntry, destination: Path,) -> Path:

        return self.filesystem().receive(entry, destination)

    @staticmethod
    def export_filesystem(destination: Path, snapshot: FileSystemSnapshot,) -> Path:

        return FileSystemProvider.export_csv(destination, snapshot)

    def network_monitor(self,) -> NetworkMonitorProvider:

        with self._network_lock:
            return self._get_network_monitor()

    def _get_network_monitor(self,) -> NetworkMonitorProvider:

        snapshot = self.runtime_snapshot()

        if not snapshot.running:

            raise RuntimeError("Start the HarmonyOS instance before inspecting network sockets")

        if not self.hdc_binary.is_file():

            raise RuntimeError(f"HDC client was not found: {self.hdc_binary}")

        if self._network_monitor is None or self._network_monitor.port != snapshot.hdc_port:

            self._network_monitor = NetworkMonitorProvider(

                self.hdc_binary,
                snapshot.hdc_port,
                snapshot.qmp_port,
                self.root / "runtime" / "captures",

            )
            self._network_monitor_runtime = snapshot

        return self._network_monitor

    def load_network_sockets(self,) -> NetworkSnapshot:

        return self.network_monitor().load()

    @staticmethod
    def export_network_sockets(destination: Path, snapshot: NetworkSnapshot,) -> Path:

        return NetworkMonitorProvider.export_csv(destination, snapshot)

    def start_network_capture(self,) -> Path:

        with self._network_lock:
            path = self.network_monitor().start_capture()
            self._network_monitor_runtime = self.runtime_snapshot()
            return path

    def stop_network_capture(self,) -> Path | None:

        with self._network_lock:
            if self._network_monitor is None:
                return None
            return self._network_monitor.stop_capture()

    @property
    def network_capture_active(self) -> bool:

        provider = self._network_monitor
        return provider is not None and provider.capturing

    def network_packets(self, *, expected_runtime: RuntimeSnapshot | None = None) -> PacketSnapshot:

        if expected_runtime is not None:
            self.require_runtime(expected_runtime)
            if self._network_monitor is not None and (
                self._network_monitor_runtime is None
                or self.runtime_identity(self._network_monitor_runtime) != self.runtime_identity(expected_runtime)
            ):
                raise RuntimeError('The network capture belongs to another runtime; start a new capture')

        if self._network_monitor is None:

            return PacketSnapshot((), 0, 0, "")

        if expected_runtime is not None:
            return self._network_monitor.packets(max_bytes=64 * 1024 * 1024)
        return self._network_monitor.packets()

    def control_network_capture(self, action: str, expected: RuntimeSnapshot, *, session_id: str = '') -> dict:

        if action not in {'start', 'status', 'stop'}:
            raise ValueError('Unsupported network capture command')
        if not self._network_lock.acquire(blocking=False):
            raise RuntimeError('Another network capture operation is in progress')
        try:
            self.require_runtime(expected)
            if action == 'start':
                provider = self.network_monitor()
                if provider.capturing:
                    raise RuntimeError('A network capture is already active; stop it through its owner first')
                path = provider.start_capture()
                self._network_monitor_runtime = expected
                session_id = uuid4().hex
                self._mcp_network_capture = (session_id, expected, provider, path)
            else:
                owner = self._mcp_network_capture
                provider = self._network_monitor
                if owner is None or owner[0] != session_id or owner[2] is not provider or owner[3] != provider.capture_path:
                    raise ValueError('Network session is not owned by MCP or has been replaced')
                if self.runtime_identity(owner[1]) != self.runtime_identity(expected):
                    raise RuntimeError('Network session belongs to another runtime')
                if action == 'stop' and provider.capturing:
                    provider.stop_capture()
            self.require_runtime(expected)
            return {'kind': 'network', 'session_id': session_id,
                    'state': 'Running' if provider.capturing else 'Stopped',
                    'state_source': 'Provider state, not an independent QMP health check'}
        finally:
            self._network_lock.release()

    @staticmethod
    def export_network_packets(destination: Path, snapshot: PacketSnapshot,) -> Path:

        return NetworkMonitorProvider.export_packets_csv(destination, snapshot)

    @staticmethod
    def save_network_capture(source: Path, destination: Path,) -> Path:

        return NetworkMonitorProvider.save_capture(source, destination)

    def process_explorer(self,) -> ProcessExplorerProvider:
        """Relaciona a inspeção de processos à porta HDC da instância ativa."""

        snapshot = self.runtime_snapshot()

        if not snapshot.running:

            raise RuntimeError("Start the HarmonyOS instance before inspecting processes")

        if not self.hdc_binary.is_file():

            raise RuntimeError(f"HDC client was not found: {self.hdc_binary}")

        if self._process_explorer is None or self._process_explorer.port != snapshot.hdc_port:

            self._process_explorer = ProcessExplorerProvider(

                self.hdc_binary,
                snapshot.hdc_port,

            )

        return self._process_explorer

    def load_processes(self,) -> ProcessSnapshot:

        return self.process_explorer().load()

    def load_process_details(self, process: ProcessEntry,) -> ProcessDetails:

        return self.process_explorer().details(process)

    @staticmethod
    def export_processes(destination: Path, snapshot: ProcessSnapshot,) -> Path:

        return ProcessExplorerProvider.export_csv(destination, snapshot)

    def start_harmony_logs(self, source: str, on_change: Callable[[], None],) -> None:

        with self.capture_access():
            self._start_harmony_logs(source, on_change)

    @contextmanager
    def capture_access(self):

        if not self._capture_lock.acquire(blocking=False):
            raise RuntimeError('Another capture operation is in progress')
        try:
            yield
        finally:
            self._capture_lock.release()

    def control_research_capture(self, kind: str, action: str, expected: RuntimeSnapshot,
                                 on_change: Callable[[], None], *, session_id: str = '',
                                 source: str = 'Hilog', process_filter: str = '', category: str = 'All syscalls') -> dict:

        if kind not in {'logs', 'syscalls', 'kernel-events'} or action not in {'start', 'status', 'pause', 'resume', 'stop'}:
            raise ValueError('Unsupported Research capture command')
        with self.capture_access():
            self.require_runtime(expected)
            attribute = {'logs': '_harmony_logs', 'syscalls': '_syscall_trace', 'kernel-events': '_kernel_events'}[kind]
            provider = getattr(self, attribute)
            if action == 'start':
                if provider is not None and provider.snapshot().state not in {'Stopped', 'Failed'}:
                    raise RuntimeError('A capture is already active; stop it through its owner before starting another')
                if kind == 'logs':
                    self._start_harmony_logs(source, on_change)
                elif kind == 'syscalls':
                    self._start_syscall_trace(process_filter, category, on_change)
                else:
                    self._start_kernel_events(process_filter, category, on_change)
                provider = getattr(self, attribute)
                session_id = uuid4().hex
                self._mcp_captures[kind] = (session_id, expected, provider)
            else:
                owner = self._mcp_captures.get(kind)
                if owner is None or owner[0] != session_id or owner[2] is not provider:
                    raise ValueError('Capture session is not owned by MCP or has been replaced; do not retry with another session')
                if self.runtime_identity(owner[1]) != self.runtime_identity(expected):
                    raise RuntimeError('Capture session belongs to another runtime')
                state = provider.snapshot().state
                if action == 'pause' and state != 'Running':
                    raise RuntimeError('Only a running capture can be paused')
                if action == 'resume' and state != 'Paused':
                    raise RuntimeError('Only a paused capture can be resumed')
                if action != 'status' and not (action == 'stop' and state == 'Stopped'):
                    getattr(provider, action)()
            snapshot = provider.snapshot()
            self.require_runtime(expected)
            return {'kind': kind, 'session_id': session_id, 'state': snapshot.state,
                    'received': snapshot.received, 'provider_dropped': snapshot.dropped,
                    'error': snapshot.error[:1000]}

    def _start_harmony_logs(self, source: str, on_change: Callable[[], None],) -> None:

        snapshot = self.runtime_snapshot()

        if not snapshot.running:

            raise RuntimeError("Start the HarmonyOS instance before streaming logs")

        if not self.hdc_binary.is_file():

            raise RuntimeError(f"HDC client was not found: {self.hdc_binary}")

        if self._harmony_logs is not None:

            self._harmony_logs.stop()

        self._harmony_logs = HarmonyLogProvider(

            self.hdc_binary,
            snapshot.hdc_port,
            on_change=on_change,

        )
        self._harmony_logs_runtime = snapshot
        self._harmony_logs.start(source)

    def harmony_log_snapshot(self, *, expected_runtime: RuntimeSnapshot | None = None) -> HarmonyLogSnapshot:

        if expected_runtime is not None:
            self.require_runtime(expected_runtime)
            if self._harmony_logs is not None and (
                self._harmony_logs_runtime is None
                or self.runtime_identity(self._harmony_logs_runtime) != self.runtime_identity(expected_runtime)
            ):
                raise RuntimeError('The log buffer belongs to another runtime; start a stream for the current instance')

        if self._harmony_logs is None:

            return HarmonyLogSnapshot("Stopped", (), 0, 0, (), "")

        return self._harmony_logs.snapshot()

    def pause_harmony_logs(self,) -> None:

        if self._harmony_logs is not None:

            self._harmony_logs.pause()

    def resume_harmony_logs(self,) -> None:

        if self._harmony_logs is not None:

            self._harmony_logs.resume()

    def stop_harmony_logs(self,) -> None:

        if self._harmony_logs is not None:

            self._harmony_logs.stop()

    def clear_harmony_logs(self,) -> None:

        if self._harmony_logs is not None:

            self._harmony_logs.clear()

    @staticmethod
    def export_harmony_logs(destination: Path, events: list[HarmonyLogEvent],) -> Path:

        return HarmonyLogProvider.export_csv(destination, events)

    def http_proxy_snapshot(self, *, expected_runtime: RuntimeSnapshot | None = None) -> HttpProxySnapshot:

        if expected_runtime is not None:
            self.require_runtime(expected_runtime)
        snapshot = self._http_proxy.snapshot()
        if expected_runtime is not None and (snapshot.running or snapshot.flows) and (
            self._http_proxy_runtime is None
            or self.runtime_identity(self._http_proxy_runtime) != self.runtime_identity(expected_runtime)
        ):
            raise RuntimeError('HTTP flows belong to another runtime; start a new proxy session through the GUI')
        return snapshot

    def start_http_proxy(self, port: int,) -> HttpProxySnapshot:

        snapshot = self.runtime_snapshot()

        if not snapshot.running:

            raise RuntimeError("Start the HarmonyOS instance before enabling the HTTP proxy")

        if not self.hdc_binary.is_file():

            raise RuntimeError(f"HDC client was not found: {self.hdc_binary}")

        if self._http_proxy.running and (
            self._http_proxy_runtime is None
            or self.runtime_identity(self._http_proxy_runtime) != self.runtime_identity(snapshot)
        ):
            raise RuntimeError('Stop the previous proxy session before routing another runtime')
        result = self._http_proxy.start(port, self.hdc_binary, snapshot.hdc_port)
        self._http_proxy_runtime = snapshot
        return result

    def stop_http_proxy(self,) -> HttpProxySnapshot:

        return self._http_proxy.stop()

    def clear_http_proxy(self,) -> HttpProxySnapshot:

        return self._http_proxy.clear()

    @staticmethod
    def export_http_proxy_csv(destination: Path, flows: tuple[HttpFlow, ...],) -> Path:

        return HttpProxyProvider.export_csv(destination, flows)

    @staticmethod
    def export_http_proxy_har(destination: Path, flows: tuple[HttpFlow, ...],) -> Path:

        return HttpProxyProvider.export_har(destination, flows)

    def save_http_proxy_certificate(self, destination: Path,) -> Path:

        return self._http_proxy.save_certificate(destination)

    def open_http_proxy_certificate_installer(self,) -> str:

        return self._http_proxy.open_guest_certificate_installer()

    def application_manager(self,) -> ApplicationManagerProvider:
        """Relaciona o gerenciador de bundles à porta HDC da instância ativa."""

        snapshot = self.runtime_snapshot()

        if not snapshot.running:

            raise RuntimeError("Start the HarmonyOS instance before managing applications")

        if not self.hdc_binary.is_file():

            raise RuntimeError(f"HDC client was not found: {self.hdc_binary}")

        if self._application_manager is None or self._application_manager.port != snapshot.hdc_port:

            self._application_manager = ApplicationManagerProvider(

                self.hdc_binary,
                snapshot.hdc_port,

            )

        return self._application_manager

    def load_applications(self,) -> ApplicationSnapshot:

        return self.application_manager().load()

    def load_application_details(self, application: ApplicationEntry,) -> ApplicationDetails:

        return self.application_manager().details(application)

    def start_application(self, details: ApplicationDetails,) -> None:

        self.application_manager().start(details)

    def stop_application(self, application: ApplicationEntry,) -> None:

        self.application_manager().force_stop(application)

    def set_application_enabled(self, application: ApplicationEntry, enabled: bool,) -> None:

        self.application_manager().set_enabled(application, enabled)

    def install_application(self, package: Path,) -> None:

        self.application_manager().install(package)

    def uninstall_application(self, application: ApplicationEntry, keep_data: bool = False,) -> None:

        self.application_manager().uninstall(application, keep_data)

    @staticmethod
    def export_applications(destination: Path, snapshot: ApplicationSnapshot,) -> Path:

        return ApplicationManagerProvider.export_csv(destination, snapshot)

    def memory_inspector(self,) -> MemoryInspectorProvider:

        snapshot = self.runtime_snapshot()

        if not snapshot.running:

            raise RuntimeError("Start the HarmonyOS instance before inspecting memory")

        if not self.hdc_binary.is_file():

            raise RuntimeError(f"HDC client was not found: {self.hdc_binary}")

        if self._memory_inspector is None or self._memory_inspector.port != snapshot.hdc_port:

            self._memory_inspector = MemoryInspectorProvider(self.hdc_binary, snapshot.hdc_port)

        return self._memory_inspector

    def memory_processes(self,) -> tuple[GuestProcess, ...]:

        return self.memory_inspector().processes()

    def load_memory_maps(self, query: str, processes: tuple[GuestProcess, ...],) -> MemoryMapSnapshot:

        provider = self.memory_inspector()
        process = provider.resolve_process(query, processes)

        return provider.load_maps(process)

    def dump_memory_region(self, snapshot: MemoryMapSnapshot, region: MemoryRegion, destination: Path,) -> Path:

        return self.memory_inspector().dump_region(snapshot.process, region, destination)

    @staticmethod
    def export_memory_maps(destination: Path, snapshot: MemoryMapSnapshot,) -> Path:

        return MemoryInspectorProvider.export_maps(destination, snapshot)

    def inspect_qemu_devices(self,) -> QemuDeviceSnapshot:

        snapshot = self.runtime_snapshot()

        if not snapshot.running:

            raise RuntimeError("Start the HarmonyOS instance before inspecting QEMU devices")

        if self._qemu_devices is None or self._qemu_devices.port != snapshot.qmp_port:

            self._qemu_devices = QemuDeviceProvider(snapshot.qmp_port)

        return self._qemu_devices.inspect()

    @staticmethod
    def export_qemu_devices(destination: Path, snapshot: QemuDeviceSnapshot,) -> Path:

        return QemuDeviceProvider.export_snapshot(destination, snapshot)

    def load_system_properties(self,) -> SystemPropertySnapshot:

        snapshot = self.runtime_snapshot()

        if not snapshot.running:

            raise RuntimeError("Start the HarmonyOS instance before loading system properties")

        if not self.hdc_binary.is_file():

            raise RuntimeError(f"HDC client was not found: {self.hdc_binary}")

        if self._system_properties is None or self._system_properties.port != snapshot.hdc_port:

            self._system_properties = SystemPropertyProvider(

                self.hdc_binary,
                snapshot.hdc_port,

            )

        return self._system_properties.load()

    @staticmethod
    def export_system_properties(destination: Path, snapshot: SystemPropertySnapshot,) -> Path:

        return SystemPropertyProvider.export_csv(destination, snapshot)

    def arkui_inspector(self,) -> ArkUiInspectorProvider:
        """Relaciona o inspector ao endpoint HDC pertencente à instância ativa."""

        snapshot = self.runtime_snapshot()

        if not snapshot.running:
            raise RuntimeError("Start the HarmonyOS instance before inspecting ArkUI")

        if not self.hdc_binary.is_file():
            raise RuntimeError(f"HDC client was not found: {self.hdc_binary}")

        if self._arkui_inspector is None or self._arkui_inspector.port != snapshot.hdc_port:

            self._arkui_inspector = ArkUiInspectorProvider(

                self.hdc_binary,
                snapshot.hdc_port,

            )

        return self._arkui_inspector

    def inspect_arkui(self, bundle: str = "", include_fonts: bool = False, separate_windows: bool = False,) -> ArkUiSnapshot:

        with self.device_access():
            return self.arkui_inspector().inspect(bundle, include_fonts, separate_windows)

    def perform_arkui_action(self, node: ArkUiNode, action: str, text: str = "",) -> None:

        with self.device_access():
            self.arkui_inspector().perform(node, action, text)

    def set_arkui_property(self, node: ArkUiNode, name: str, value: str,) -> None:

        with self.device_access():
            self.arkui_inspector().set_property(node, name, value)

    def capture_arkui_node(self, node: ArkUiNode, destination: Path,) -> Path:

        with self.device_access():
            return self.arkui_inspector().capture(node, destination)

    @staticmethod
    def export_arkui(destination: Path, snapshot: ArkUiSnapshot,) -> Path:

        return ArkUiInspectorProvider.export_json(destination, snapshot)

    def input_recording(self, on_change: Callable[[], None] | None = None,) -> InputRecordingProvider:
        """Relaciona o gravador ao endpoint HDC pertencente à instância ativa."""

        snapshot = self.runtime_snapshot()

        if not snapshot.running:

            raise RuntimeError("Start the HarmonyOS instance before recording input")

        if not self.hdc_binary.is_file():

            raise RuntimeError(f"HDC client was not found: {self.hdc_binary}")

        if self._input_recording is None or self._input_recording.port != snapshot.hdc_port:

            self._input_recording = InputRecordingProvider(

                self.hdc_binary,
                snapshot.hdc_port,
                on_change=on_change,

            )

        elif on_change is not None:

            self._input_recording.on_change = on_change

        return self._input_recording

    def start_input_recording(self, on_change: Callable[[], None],) -> None:

        expected = self.runtime_snapshot()
        self.input_recording(on_change).start()
        self._input_recording_runtime = expected

    def input_recording_snapshot(self, *, expected_runtime: RuntimeSnapshot | None = None) -> RecordingSnapshot:

        if expected_runtime is not None:
            self.require_runtime(expected_runtime)

        if self._input_recording is None:

            return RecordingSnapshot("Stopped", (), 0.0, "")

        snapshot = self._input_recording.snapshot()
        if expected_runtime is not None and (snapshot.events or snapshot.started_at or snapshot.state != 'Stopped') and (
            self._input_recording_runtime is None
            or self.runtime_identity(self._input_recording_runtime) != self.runtime_identity(expected_runtime)
        ):
            raise RuntimeError('Input recording belongs to another runtime; start a new recording through the GUI')
        return snapshot

    def stop_input_recording(self,) -> None:

        if self._input_recording is not None:

            self._input_recording.stop()

    def clear_input_recording(self,) -> None:

        if self._input_recording is not None:

            self._input_recording.clear()

    def replay_input_events(self, events: list[InputEvent],) -> int:

        with self.device_access():
            return self.input_recording().replay(events)

    def capture_screen(self, destination: Path,) -> Path:

        with self.device_access():
            return self.input_recording().capture_screen(destination)

    @staticmethod
    def export_input_recording(destination: Path, events: list[InputEvent],) -> Path:

        return InputRecordingProvider.export_json(destination, events)

    def start_screen_recording(self, on_change: Callable[[], None], fps: int = 30,) -> Path:
        """Inicia a captura da janela pertencente ao QEMU ativo."""

        snapshot = self.runtime_snapshot()

        if not snapshot.running or snapshot.pid is None:
            raise RuntimeError("Start the HarmonyOS instance before recording its display")

        self._screen_recording.on_change = on_change

        path = self._screen_recording.start(snapshot.pid, fps)
        self._screen_recording_runtime = snapshot
        return path

    def screen_recording_snapshot(self, *, expected_runtime: RuntimeSnapshot | None = None) -> ScreenRecordingSnapshot:

        if expected_runtime is not None:
            self.require_runtime(expected_runtime)
        snapshot = self._screen_recording.snapshot()
        if expected_runtime is not None and (snapshot.path is not None or snapshot.started_at or snapshot.state != 'Stopped') and (
            self._screen_recording_runtime is None
            or self.runtime_identity(self._screen_recording_runtime) != self.runtime_identity(expected_runtime)
        ):
            raise RuntimeError('Screen recording belongs to another runtime; start a new recording through the GUI')
        return snapshot

    def stop_screen_recording(self,) -> Path | None:

        return self._screen_recording.stop()

    def export_screen_recording(self, destination: Path,) -> Path:

        return self._screen_recording.export(destination)

    def snapshots(self, instance_id: str,) -> tuple[SnapshotEntry, ...]:

        return self.snapshot_provider(instance_id).snapshots()

    def create_snapshot(self, instance_id: str, name: str, description: str,) -> SnapshotEntry:

        with self.device_access():
            return self.snapshot_provider(instance_id).create(name, description)

    def restore_snapshot(self, instance_id: str, snapshot: SnapshotEntry,) -> None:

        with self.device_access():
            self.snapshot_provider(instance_id).restore(snapshot)

    def delete_snapshot(self, instance_id: str, snapshot: SnapshotEntry,) -> None:

        with self.device_access():
            self.snapshot_provider(instance_id).delete(snapshot)

    def snapshot_provider(self, instance_id: str, *, require_hdc: bool = True) -> SnapshotProvider:

        snapshot = self.runtime_snapshot()

        if not snapshot.running:

            raise RuntimeError("Start the HarmonyOS instance before managing snapshots")

        if require_hdc and not self.hdc_binary.is_file():

            raise RuntimeError(f"HDC client was not found: {self.hdc_binary}")

        return SnapshotProvider(

            self.root,
            instance_id,
            snapshot.qmp_port,
            self.hdc_binary,
            snapshot.hdc_port,
            Path(snapshot.config),

        )

    def provisioning_profiles(self,) -> list[ProvisioningProfile]:

        return self._provisioning_store.profiles()

    def save_provisioning_profile(self, profile: ProvisioningProfile,) -> ProvisioningProfile:

        return self._provisioning_store.upsert(profile)

    def delete_provisioning_profile(self, identifier: str,) -> None:

        self._provisioning_store.delete(identifier)

    def apply_provisioning_profile(
        self,
        profile: ProvisioningProfile,
        progress: Callable[[str], None] | None = None,
    ) -> ProvisioningResult:

        with self.device_access():
            return self._apply_provisioning_profile(profile, progress)

    def _apply_provisioning_profile(
        self,
        profile: ProvisioningProfile,
        progress: Callable[[str], None] | None = None,
    ) -> ProvisioningResult:

        snapshot = self.runtime_snapshot()

        if not snapshot.running:

            raise RuntimeError("Start the HarmonyOS instance before applying a provisioning profile")

        provider = ProvisioningProvider(self.root, self.hdc_binary, snapshot.hdc_port)
        result = provider.apply(profile, progress)
        profile.last_applied = datetime.now().astimezone().isoformat(timespec="seconds")
        self._provisioning_store.upsert(profile)

        return result

    def research_workspace(self,) -> ResearchWorkspaceSnapshot:
        """Carrega sessões e artefatos sem depender do runtime do guest."""

        return self._research_workspace.snapshot()

    def create_research_session(self, name: str, description: str, tags: str, instance_id: str,) -> ResearchSession:

        return self._research_workspace.create_session(

            name,
            description,
            tags,
            instance_id,

        )

    def delete_research_session(self, session: ResearchSession,) -> None:

        self._research_workspace.delete_session(session)

    def import_research_artifact(self, session: ResearchSession, source: Path, kind: str, tags: str,) -> ResearchArtifact:

        return self._research_workspace.import_artifact(

            session,
            source,
            kind,
            tags,

        )

    def add_research_note(self, session: ResearchSession, title: str, content: str, tags: str,) -> ResearchArtifact:

        return self._research_workspace.add_note(

            session,
            title,
            content,
            tags,

        )

    def delete_research_artifact(self, artifact: ResearchArtifact,) -> None:

        self._research_workspace.delete_artifact(artifact)

    def research_artifact_path(self, artifact: ResearchArtifact,) -> Path:

        return self._research_workspace.artifact_path(artifact)

    def research_session_directory(self, session: ResearchSession,) -> Path:

        return self._research_workspace.session_directory(session)

    def export_research_manifest(self, session: ResearchSession, destination: Path,) -> Path:

        return self._research_workspace.export_manifest(session, destination)

    def crash_analyzer(self,) -> CrashAnalyzerProvider:

        snapshot = self.runtime_snapshot()

        if not snapshot.running:

            raise RuntimeError("Start the HarmonyOS instance before scanning crash artifacts")

        if not self.hdc_binary.is_file():

            raise RuntimeError(f"HDC client was not found: {self.hdc_binary}")

        if self._crash_analyzer is None or self._crash_analyzer.port != snapshot.hdc_port:

            self._crash_analyzer = CrashAnalyzerProvider(self.hdc_binary, snapshot.hdc_port)

        return self._crash_analyzer

    def scan_crashes(self,) -> CrashSnapshot:

        return self.crash_analyzer().scan()

    def load_crash_report(self, artifact: CrashArtifact,) -> CrashReport:

        return self.crash_analyzer().load_report(artifact)

    def receive_crash_artifact(self, artifact: CrashArtifact, destination: Path,) -> Path:

        return self.crash_analyzer().receive_artifact(artifact, destination)

    @staticmethod
    def export_crash_index(destination: Path, snapshot: CrashSnapshot,) -> Path:

        return CrashAnalyzerProvider.export_index(destination, snapshot)

    def start_kernel_events(self, process_filter: str, category: str, on_change: Callable[[], None],) -> None:

        with self.capture_access():
            self._start_kernel_events(process_filter, category, on_change)

    def _start_kernel_events(self, process_filter: str, category: str, on_change: Callable[[], None],) -> None:

        snapshot = self.runtime_snapshot()

        if not snapshot.running:

            raise RuntimeError("Start the HarmonyOS instance before monitoring kernel events")

        if not self.hdc_binary.is_file():

            raise RuntimeError(f"HDC client was not found: {self.hdc_binary}")

        if self._kernel_events is not None:

            state = self._kernel_events.snapshot().state

            if state not in {"Stopped", "Failed"}:

                raise RuntimeError("A kernel event monitoring session is already active")

            self._kernel_events.stop()

        self._kernel_events = KernelEventProvider(

            self.hdc_binary,
            snapshot.hdc_port,
            on_change=on_change,

        )
        self._kernel_events_runtime = snapshot
        self._kernel_events.start(process_filter, category)

    def kernel_event_snapshot(self, *, expected_runtime: RuntimeSnapshot | None = None) -> KernelEventSnapshot:

        if expected_runtime is not None:
            self.require_runtime(expected_runtime)
            if self._kernel_events is not None and (
                self._kernel_events_runtime is None
                or self.runtime_identity(self._kernel_events_runtime) != self.runtime_identity(expected_runtime)
            ):
                raise RuntimeError('The kernel event buffer belongs to another runtime; start a new monitor')

        if self._kernel_events is None:

            return KernelEventSnapshot("Stopped", (), 0, 0, (), "")

        return self._kernel_events.snapshot()

    def pause_kernel_events(self,) -> None:

        if self._kernel_events is not None:

            self._kernel_events.pause()

    def resume_kernel_events(self,) -> None:

        if self._kernel_events is not None:

            self._kernel_events.resume()

    def stop_kernel_events(self,) -> None:

        if self._kernel_events is not None:

            self._kernel_events.stop()

    def clear_kernel_events(self,) -> None:

        if self._kernel_events is not None:

            self._kernel_events.clear()

    def export_kernel_events(self, destination: Path, events: list[KernelEvent],) -> Path:

        if self._kernel_events is None:

            raise RuntimeError("No kernel event monitoring session is available")

        return self._kernel_events.export_csv(destination, events)

    def start_syscall_trace(self, process_filter: str, category: str, on_change: Callable[[], None],) -> None:

        with self.capture_access():
            self._start_syscall_trace(process_filter, category, on_change)

    def _start_syscall_trace(self, process_filter: str, category: str, on_change: Callable[[], None],) -> None:

        snapshot = self.runtime_snapshot()

        if not snapshot.running:

            raise RuntimeError("Start the HarmonyOS instance before tracing syscalls")

        if not self.hdc_binary.is_file():

            raise RuntimeError(f"HDC client was not found: {self.hdc_binary}")

        if self._syscall_trace is not None:

            state = self._syscall_trace.snapshot().state

            if state not in {"Stopped", "Failed"}:

                raise RuntimeError("A syscall tracing session is already active")

            self._syscall_trace.stop()

        self._syscall_trace = TracefsProvider(

            self.hdc_binary,
            snapshot.hdc_port,
            on_change=on_change,

        )
        self._syscall_trace_runtime = snapshot
        self._syscall_trace.start(process_filter, category)

    def syscall_trace_snapshot(self, *, expected_runtime: RuntimeSnapshot | None = None) -> TraceSnapshot:

        if expected_runtime is not None:
            self.require_runtime(expected_runtime)
            if self._syscall_trace is not None and (
                self._syscall_trace_runtime is None
                or self.runtime_identity(self._syscall_trace_runtime) != self.runtime_identity(expected_runtime)
            ):
                raise RuntimeError('The syscall buffer belongs to another runtime; start a trace for the current instance')

        if self._syscall_trace is None:

            return TraceSnapshot("Stopped", (), 0, 0, "")

        return self._syscall_trace.snapshot()

    def pause_syscall_trace(self,) -> None:

        if self._syscall_trace is not None:

            self._syscall_trace.pause()

    def resume_syscall_trace(self,) -> None:

        if self._syscall_trace is not None:

            self._syscall_trace.resume()

    def stop_syscall_trace(self,) -> None:

        if self._syscall_trace is not None:

            self._syscall_trace.stop()

    def clear_syscall_trace(self,) -> None:

        if self._syscall_trace is not None:

            self._syscall_trace.clear()

    def export_syscall_trace(self, destination: Path, events: list[SyscallEvent],) -> None:

        if self._syscall_trace is None:

            raise RuntimeError("No syscall tracing session is available")

        self._syscall_trace.export_csv(destination, events)

    def shutdown(self,) -> None:

        self.image_downloader.pause_all()

        # A interface ainda deve fechar caso o guest desapareça antes da restauração da rede.
        try:

            self.stop_http_proxy()

        except Exception:

            pass

        self.stop_network_capture()
        self.stop_harmony_logs()
        self.stop_input_recording()

        try:
            self.stop_screen_recording()
        except RuntimeError:
            pass

        self.stop_kernel_events()
        self.stop_syscall_trace()

    def diagnostics(self,) -> dict[str, str]:
        """Coleta versões externas uma única vez durante a execução da interface."""

        with self._diagnostics_lock:

            if self._diagnostics_cache is None:

                values = self.store.diagnostic_data()
                values.update(

                    {

                        "QEMU": (

                            self._version([str(self.qemu_binary), "--version"])
                            if self.qemu_binary.is_file()
                            else "Not built"

                        ),
                        "HDC": (

                            self._version([str(self.hdc_binary), "-v"])
                            if self.hdc_binary.is_file()
                            else "Not built"

                        ),
                        "Accelerator": self.detect_accelerator(),

                    }

                )
                self._diagnostics_cache = values

            return dict(self._diagnostics_cache)

    @staticmethod
    def _version(command: list[str],) -> str:

        try:

            result = subprocess.run(

                command,
                text=True,
                encoding="utf-8",
                errors="replace",
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=5,
                check=False,

            )
            output = result.stdout.strip()

            return output.splitlines()[0] if output else "Unknown"

        except (OSError, subprocess.TimeoutExpired):

            return "Unavailable"

    @staticmethod
    def disk_usage(paths: list[Path],) -> int:
        """Soma arquivos únicos para não contar uma mesma imagem mais de uma vez."""

        total = 0
        resolved_paths: set[Path] = set()

        for path in paths:

            try:

                resolved = path.resolve()

                if resolved in resolved_paths or not resolved.is_file():

                    continue

                total += resolved.stat().st_size
                resolved_paths.add(resolved)

            except OSError:

                continue

        return total
