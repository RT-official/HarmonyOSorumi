from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import psutil

from gui.store import GuiStore, InstanceRecord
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
    bootstrap: str = "Stopped"
    cpu_percent: float = 0.0
    memory_bytes: int = 0
    uptime_seconds: int = 0


class EmulatorBackend:
    """Executa operações do gerenciador sem acoplar a interface ao QEMU."""

    def __init__(self, root: Path, store: GuiStore,) -> None:

        self.root = root.resolve()
        self.paths = ProjectPaths(self.root)
        self.store = store
        self.python = sys.executable

        self._processes: dict[int, psutil.Process] = {}
        self._hdc_status = "Ready"
        self._hdc_status_checked_at = 0.0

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

            if process is None:

                process = psutil.Process(state.pid)
                self._processes[state.pid] = process

            memory_bytes = process.memory_info().rss
            uptime_seconds = max(0, int(time.time() - process.create_time()))
            cpu_percent = process.cpu_percent(interval=None)

        except psutil.Error:

            return RuntimeSnapshot(False)

        return RuntimeSnapshot(

            running=True,
            pid=state.pid,
            config=str(state.config_path),
            hdc_port=state.hdc_port,
            bootstrap="Preparing" if bootstrap_process_is_running(state) else "Ready",
            cpu_percent=cpu_percent,
            memory_bytes=memory_bytes,
            uptime_seconds=uptime_seconds,

        )

    def run_cli(self, arguments: list[str], callback: OutputCallback,) -> None:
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
                    timeout=None,
                    check=False,

                )
                callback(result.returncode == 0, result.stdout.strip())

            except OSError as error:

                callback(False, str(error))

        threading.Thread(target=worker, daemon=True).start()

    def start(self, instance: InstanceRecord, callback: OutputCallback,) -> None:

        self.store.add_activity(

            "info",
            "Instance start requested",
            instance.name,
            instance.id,

        )

        def completed(success: bool, output: str,) -> None:

            if success:

                self.store.mark_started(instance.id)
                self.store.add_activity("success", "Instance started", output, instance.id)

            else:

                self.store.add_activity("error", "Instance failed to start", output, instance.id)

            callback(success, output)

        self.run_cli(

            ["start", instance.config, "--hdc-port", str(instance.hdc_port)],
            completed,

        )

    def stop(self, callback: OutputCallback,) -> None:

        def completed(success: bool, output: str,) -> None:

            self.store.add_activity(

                "success" if success else "error",
                "Instance stopped" if success else "Stop failed",
                output,

            )
            callback(success, output)

        self.run_cli(["stop"], completed)

    def validate(self, instance: InstanceRecord, callback: OutputCallback,) -> None:

        self.run_cli(["validate", instance.config], callback)

    def wake(self, callback: OutputCallback,) -> None:

        self.run_cli(["wake"], callback)

    def open_browser(self, callback: OutputCallback,) -> None:

        self.run_cli(["browser"], callback)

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
