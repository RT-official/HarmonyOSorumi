from __future__ import annotations

import csv
import os
import re
import subprocess
import threading
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

from harmony.hdc import connect_hdc, hdc_target, open_hdc_shell


TRACE_INSTANCE = "harmony-kernel-events"
TRACE_ROOT = f"/sys/kernel/tracing/instances/{TRACE_INSTANCE}"

# A seleção evita tracepoints de frequência extrema, como alocação de cada
# página, mas preserva eventos úteis para pesquisa de runtime e drivers.
CATEGORY_EVENTS = {

    "Process": (

        "sched/sched_process_exec",
        "sched/sched_process_fork",
        "sched/sched_process_exit",
        "sched/sched_migrate_task",
        "signal/signal_generate",
        "signal/signal_deliver",
        "task/task_rename",

    ),
    "Memory": (

        "vmscan/mm_vmscan_direct_reclaim_begin",
        "vmscan/mm_vmscan_direct_reclaim_end",
        "vmscan/mm_vmscan_kswapd_wake",
        "vmscan/mm_vmscan_kswapd_sleep",
        "compaction/mm_compaction_begin",
        "compaction/mm_compaction_end",
        "oom/mark_victim",
        "oom/oom_score_adj_update",
        "mmap/vm_unmapped_area",

    ),
    "IPC": (

        "binder/binder_transaction",
        "binder/binder_transaction_received",
        "binder/binder_transaction_failed_buffer_release",
        "binder/binder_transaction_fd_send",
        "binder/binder_transaction_fd_recv",
        "binder/binder_wait_for_work",

    ),
    "Driver": (

        "irq/irq_handler_entry",
        "irq/irq_handler_exit",
        "block/block_rq_issue",
        "block/block_rq_complete",
        "dma_fence/dma_fence_wait_start",
        "dma_fence/dma_fence_wait_end",
        "drm/drm_vblank_event",
        "virtio_gpu/virtio_gpu_cmd_queue",
        "virtio_gpu/virtio_gpu_cmd_response",

    ),

}

EVENT_CATEGORIES = {

    event.rsplit("/", 1)[1]: category
    for category, events in CATEGORY_EVENTS.items()
    for event in events

}

TRACE_LINE = re.compile(

    r"^\s*(?P<task>.+)-(?P<tid>\d+)\s+"
    r"(?:\(\s*(?P<tgid>\d+)\)\s+)?"
    r"\[(?P<cpu>\d+)\]\s+\S+\s+"
    r"(?P<timestamp>\d+\.\d+):\s+"
    r"(?P<event>[A-Za-z0-9_]+):\s*(?P<detail>.*)$"

)


@dataclass(frozen=True, slots=True)
class KernelEvent:
    timestamp: float
    process: str
    pid: int
    tid: int
    cpu: int
    category: str
    name: str
    detail: str

    def matches(self, query: str, category: str) -> bool:

        if category != "All events" and self.category != category:
            return False

        value = query.strip().casefold()
        if not value:
            return True

        fields = (self.process, str(self.pid), str(self.tid), self.category, self.name, self.detail)
        return any(value in field.casefold() for field in fields)


@dataclass(frozen=True, slots=True)
class KernelEventSnapshot:
    state: str
    events: tuple[KernelEvent, ...]
    received: int
    dropped: int
    enabled_events: tuple[str, ...]
    error: str


class KernelEventParser:
    @staticmethod
    def parse(line: str) -> KernelEvent | None:

        match = TRACE_LINE.match(line)
        if match is None:
            return None

        name = match.group("event")
        category = EVENT_CATEGORIES.get(name)
        if category is None:
            return None

        tid = int(match.group("tid"))
        return KernelEvent(

            timestamp=float(match.group("timestamp")),
            process=match.group("task").strip(),
            pid=int(match.group("tgid") or tid),
            tid=tid,
            cpu=int(match.group("cpu")),
            category=category,
            name=name,
            detail=match.group("detail").strip(),

        )


class KernelEventProvider:
    """Mantém a captura em uma instância tracefs separada do syscall tracing."""

    def __init__(self, binary: Path, port: int, capacity: int = 20_000, on_change: Callable[[], None] | None = None,) -> None:
        self.binary = binary
        self.port = port
        self.capacity = max(100, capacity)
        self.on_change = on_change
        self._events: deque[KernelEvent] = deque(maxlen=self.capacity)
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._pause = threading.Event()
        self._worker: threading.Thread | None = None
        self._stream: subprocess.Popen[str] | None = None
        self._state = "Stopped"
        self._error = ""
        self._received = 0
        self._dropped = 0
        self._category = "All events"
        self._process_filter = ""
        self._filter_pids: tuple[int, ...] = ()
        self._enabled_events: tuple[str, ...] = ()

    def start(self, process_filter: str = "", category: str = "All events") -> None:

        if category != "All events" and category not in CATEGORY_EVENTS:
            raise ValueError(f"Unknown kernel event category: {category}")

        with self._lock:

            if self._state not in {"Stopped", "Failed"}:
                raise RuntimeError("A kernel event monitoring session is already active")

            self._state = "Starting"
            self._error = ""
            self._category = category
            self._process_filter = process_filter.strip()
            self._filter_pids = ()
            self._enabled_events = ()
            self._stop.clear()
            self._pause.clear()
            self._worker = threading.Thread(target=self._run, name="harmony-kernel-events", daemon=True)
            self._worker.start()

        self._notify()

    def pause(self) -> None:

        self._pause.set()

        with self._lock:
            if self._state == "Running":
                self._state = "Paused"

        self._notify()

    def resume(self) -> None:

        self._pause.clear()

        with self._lock:
            if self._state == "Paused":
                self._state = "Running"

        self._notify()

    def stop(self) -> None:

        with self._lock:
            if self._state == "Stopped":
                return

            self._state = "Stopping"
            stream = self._stream

        self._stop.set()

        if stream is not None:
            self._terminate_stream(stream)

        worker = self._worker
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=3)

        self._cleanup_tracefs()

        with self._lock:
            self._stream = None
            self._worker = None
            self._state = "Stopped"

        self._notify()

    def clear(self) -> None:

        with self._lock:
            self._events.clear()
            self._received = 0
            self._dropped = 0

        self._notify()

    def snapshot(self) -> KernelEventSnapshot:

        with self._lock:
            return KernelEventSnapshot(

                self._state,
                tuple(self._events),
                self._received,
                self._dropped,
                self._enabled_events,
                self._error,

            )

    def export_csv(self, destination: Path, events: Iterable[KernelEvent] | None = None) -> Path:

        rows = tuple(events) if events is not None else self.snapshot().events
        destination = destination.expanduser().resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("w", newline="", encoding="utf-8") as output:

            writer = csv.writer(output)
            writer.writerow(("timestamp", "cpu", "process", "pid", "tid", "category", "event", "detail"))
            for event in rows:
                writer.writerow(

                    (

                        f"{event.timestamp:.6f}",
                        event.cpu,
                        event.process,
                        event.pid,
                        event.tid,
                        event.category,
                        event.name,
                        event.detail,

                    )

                )

        return destination

    def _run(self) -> None:

        try:

            connect_hdc(self.binary, self.port)
            self._filter_pids = self._resolve_filter_pids()
            enabled = self._prepare_tracefs(self._filter_pids)
            with self._lock:
                self._enabled_events = enabled

            creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            stream = subprocess.Popen(

                [str(self.binary), "-t", hdc_target(self.port), "shell", f"cat {TRACE_ROOT}/trace_pipe"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=creation_flags,

            )

            with self._lock:
                self._stream = stream
                self._state = "Running"

            self._notify()

            assert stream.stdout is not None

            for line in stream.stdout:

                if self._stop.is_set():
                    break

                if self._pause.is_set():
                    continue

                event = KernelEventParser.parse(line)
                if event is None or not self._matches(event):
                    continue

                with self._lock:
                    if len(self._events) == self.capacity:
                        self._dropped += 1

                    self._events.append(event)

                    self._received += 1

                self._notify()

            if not self._stop.is_set() and stream.poll() not in {None, 0}:
                raise RuntimeError(f"HDC kernel event stream stopped with exit code {stream.returncode}")

        except Exception as error:

            if not self._stop.is_set():
                with self._lock:
                    self._state = "Failed"
                    self._error = str(error)

                self._notify()

        finally:

            self._cleanup_tracefs()

            with self._lock:
                self._stream = None
                if self._state not in {"Failed", "Stopped"}:
                    self._state = "Stopped"

            self._notify()

    def _resolve_filter_pids(self) -> tuple[int, ...]:

        value = self._process_filter.strip()
        if not value or not value.isdecimal():
            return ()

        # set_event_pid trabalha com tarefas. Por isso o processo informado
        # precisa ser expandido para os TIDs existentes no início da captura.
        pid = int(value)
        result = open_hdc_shell(

            self.binary,
            self.port,
            [f"ls /proc/{pid}/task 2>/dev/null || true"],

        )

        threads = tuple(int(item) for item in result.stdout.split() if item.isdecimal())
        return threads or (pid,)

    def _prepare_tracefs(self, pids: tuple[int, ...]) -> tuple[str, ...]:

        selected = (

            tuple(event for events in CATEGORY_EVENTS.values() for event in events)
            if self._category == "All events"
            else CATEGORY_EVENTS[self._category]

        )

        pid_filter = ""
        if pids:
            pid_filter = f"printf '%s' '{' '.join(str(pid) for pid in pids)}' > {TRACE_ROOT}/set_event_pid;"

        event_list = " ".join(selected)
        command = (

            f"mkdir -p {TRACE_ROOT}; "
            f"echo 0 > {TRACE_ROOT}/tracing_on; "
            f"echo 0 > {TRACE_ROOT}/events/enable; "
            f"echo > {TRACE_ROOT}/trace; "
            f"echo > {TRACE_ROOT}/set_event_pid; "
            f"{pid_filter} "
            f"echo 1 > {TRACE_ROOT}/options/record-tgid; "
            f"for event in {event_list}; do "
            f"if [ -e {TRACE_ROOT}/events/$event/enable ]; then "
            f"echo 1 > {TRACE_ROOT}/events/$event/enable; printf '%s\\n' \"$event\"; "
            "fi; done; "
            f"echo 1 > {TRACE_ROOT}/tracing_on"

        )

        result = open_hdc_shell(self.binary, self.port, [command])
        enabled = tuple(line.strip() for line in result.stdout.splitlines() if "/" in line)
        if not enabled:
            self._cleanup_tracefs()
            raise RuntimeError("No supported kernel tracepoints are available")

        return enabled

    def _cleanup_tracefs(self) -> None:
        try:

            command = (

                f"if [ -d {TRACE_ROOT} ]; then "
                f"echo 0 > {TRACE_ROOT}/tracing_on; "
                f"echo 0 > {TRACE_ROOT}/events/enable; "
                f"echo > {TRACE_ROOT}/set_event_pid; "
                f"rmdir {TRACE_ROOT} 2>/dev/null || true; fi"

            )

            open_hdc_shell(self.binary, self.port, [command])

        except Exception:
            pass

    def _matches(self, event: KernelEvent) -> bool:

        value = self._process_filter.casefold()
        return (

            not value
            or event.pid in self._filter_pids
            or event.tid in self._filter_pids
            or value in {str(event.pid), str(event.tid)}
            or value in event.process.casefold()

        )

    @staticmethod
    def _terminate_stream(stream: subprocess.Popen[str]) -> None:

        if stream.poll() is not None:
            return

        stream.terminate()

        try:

            stream.wait(timeout=1)

        except subprocess.TimeoutExpired:

            stream.kill()
            stream.wait(timeout=1)

    def _notify(self) -> None:

        if self.on_change is not None:
            self.on_change()
