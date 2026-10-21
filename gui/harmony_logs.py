from __future__ import annotations

import csv
import os
import re
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

from harmony.hdc import connect_hdc, hdc_target


HILOG_LINE = re.compile(
    r"^(?P<timestamp>\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d+)\s+"
    r"(?P<pid>\d+)\s+(?P<tid>\d+)\s+(?P<level>[DIWEF])\s+"
    r"(?P<domain>[A-Za-z0-9]+)/(?P<tag>[^:]+):\s?(?P<message>.*)$"
)
KERNEL_TIME = re.compile(r"^\[(?P<timestamp>[^]]+)]\s*(?P<detail>.*)$")
KERNEL_FIELD = re.compile(r"^\[(?P<value>[^]]+)](?P<detail>.*)$")
KERNEL_PID = re.compile(r"^pid=(?P<pid>\d+)$")
LEVEL_NAMES = {"D": "DEBUG", "I": "INFO", "W": "WARN", "E": "ERROR", "F": "FATAL"}
LEVEL_CODES = {value: key for key, value in LEVEL_NAMES.items()}
STREAM_COMMANDS = {
    "Hilog": "hilog -t app,only_prerelease",
    "Services": "hilog -t core,init",
    "Kernel": "dmesg -w",
}


@dataclass(frozen=True, slots=True)
class HarmonyLogEvent:
    timestamp: str
    source: str
    level: str
    pid: int
    tid: int
    domain: str
    tag: str
    message: str

    def matches(self, query: str, source: str, level: str) -> bool:
        if source != "All sources" and self.source != source:
            return False
        if level != "All levels" and self.level != level:
            return False
        value = query.strip().casefold()
        if not value:
            return True
        fields = (
            self.timestamp,
            self.source,
            self.level,
            str(self.pid),
            str(self.tid),
            self.domain,
            self.tag,
            self.message,
        )
        return any(value in field.casefold() for field in fields)


@dataclass(frozen=True, slots=True)
class HarmonyLogSnapshot:
    state: str
    events: tuple[HarmonyLogEvent, ...]
    received: int
    dropped: int
    sources: tuple[str, ...]
    error: str


class HarmonyLogParser:
    @staticmethod
    def parse(source: str, line: str) -> HarmonyLogEvent | None:
        value = line.strip()
        if not value or value.startswith("[") and "Connect" in value:
            return None
        if source == "Kernel":
            return HarmonyLogParser._kernel(value)
        match = HILOG_LINE.match(value)
        if match is None:
            return None
        return HarmonyLogEvent(
            match.group("timestamp"),
            source,
            LEVEL_NAMES[match.group("level")],
            int(match.group("pid")),
            int(match.group("tid")),
            match.group("domain"),
            match.group("tag").strip(),
            match.group("message").strip(),
        )

    @staticmethod
    def _kernel(line: str) -> HarmonyLogEvent | None:
        match = KERNEL_TIME.match(line)
        if match is None:
            return None
        timestamp = match.group("timestamp")
        detail = match.group("detail").strip()
        fields: list[str] = []
        while True:
            field = KERNEL_FIELD.match(detail)
            if field is None:
                break
            fields.append(field.group("value"))
            detail = field.group("detail").strip()
        pid = 0
        level = "INFO"
        tag = "Kernel"
        domain = "kmsg"
        for field in fields:
            pid_match = KERNEL_PID.match(field)
            if pid_match is not None:
                pid = int(pid_match.group("pid"))
            elif field in LEVEL_CODES:
                level = field
            elif tag == "Kernel":
                tag = field
            else:
                domain = field
        return HarmonyLogEvent(timestamp, "Kernel", level, pid, pid, domain, tag, detail)


class HarmonyLogProvider:
    def __init__(
        self,
        binary: Path,
        port: int,
        capacity: int = 20_000,
        on_change: Callable[[], None] | None = None,
    ) -> None:
        self.binary = binary
        self.port = port
        self.capacity = max(100, capacity)
        self.on_change = on_change
        self._events: deque[HarmonyLogEvent] = deque(maxlen=self.capacity)
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._pause = threading.Event()
        self._worker: threading.Thread | None = None
        self._streams: list[subprocess.Popen[str]] = []
        self._state = "Stopped"
        self._error = ""
        self._received = 0
        self._dropped = 0
        self._sources: tuple[str, ...] = ()
        self._last_notification = 0.0

    def start(self, source: str = "All sources") -> None:
        sources = tuple(STREAM_COMMANDS) if source == "All sources" else (source,)
        if any(item not in STREAM_COMMANDS for item in sources):
            raise ValueError(f"Unknown HarmonyOS log source: {source}")
        with self._lock:
            if self._state not in {"Stopped", "Failed"}:
                raise RuntimeError("A HarmonyOS log stream is already active")
            self._state = "Starting"
            self._error = ""
            self._sources = sources
            self._stop.clear()
            self._pause.clear()
            self._worker = threading.Thread(target=self._run, name="harmony-log-stream", daemon=True)
            self._worker.start()
        self._notify(force=True)

    def pause(self) -> None:
        self._pause.set()
        with self._lock:
            if self._state == "Running":
                self._state = "Paused"
        self._notify(force=True)

    def resume(self) -> None:
        self._pause.clear()
        with self._lock:
            if self._state == "Paused":
                self._state = "Running"
        self._notify(force=True)

    def stop(self) -> None:
        with self._lock:
            if self._state == "Stopped":
                return
            self._state = "Stopping"
            streams = tuple(self._streams)
        self._stop.set()
        for stream in streams:
            self._terminate(stream)
        worker = self._worker
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=4)
        with self._lock:
            self._streams.clear()
            self._worker = None
            self._state = "Stopped"
        self._notify(force=True)

    def clear(self) -> None:
        with self._lock:
            self._events.clear()
            self._received = 0
            self._dropped = 0
        self._notify(force=True)

    def snapshot(self) -> HarmonyLogSnapshot:
        with self._lock:
            return HarmonyLogSnapshot(
                self._state,
                tuple(self._events),
                self._received,
                self._dropped,
                self._sources,
                self._error,
            )

    @staticmethod
    def export_csv(destination: Path, events: Iterable[HarmonyLogEvent]) -> Path:
        destination = destination.expanduser().resolve()
        if destination.suffix.casefold() != ".csv":
            destination = destination.with_suffix(".csv")
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("w", newline="", encoding="utf-8") as output:
            writer = csv.writer(output)
            writer.writerow(("timestamp", "source", "level", "pid", "tid", "domain", "tag", "message"))
            for event in events:
                writer.writerow((event.timestamp, event.source, event.level, event.pid, event.tid, event.domain, event.tag, event.message))
        return destination

    def _run(self) -> None:
        readers: list[threading.Thread] = []
        try:
            connect_hdc(self.binary, self.port)
            creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            for source in self._sources:
                stream = subprocess.Popen(
                    [str(self.binary), "-t", hdc_target(self.port), "shell", STREAM_COMMANDS[source]],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    creationflags=creation_flags,
                )
                self._streams.append(stream)
                reader = threading.Thread(target=self._read, args=(source, stream), name=f"harmony-log-{source.casefold()}", daemon=True)
                readers.append(reader)
                reader.start()
            with self._lock:
                self._state = "Running"
            self._notify(force=True)
            while not self._stop.wait(0.2):
                failed = next((stream for stream in self._streams if stream.poll() not in {None, 0}), None)
                if failed is not None:
                    raise RuntimeError(f"HDC log stream stopped with exit code {failed.returncode}")
        except Exception as error:
            if not self._stop.is_set():
                with self._lock:
                    self._state = "Failed"
                    self._error = str(error)
                self._notify(force=True)
        finally:
            for stream in tuple(self._streams):
                self._terminate(stream)
            for reader in readers:
                reader.join(timeout=1)
            with self._lock:
                self._streams.clear()
                if self._state not in {"Failed", "Stopped"}:
                    self._state = "Stopped"
            self._notify(force=True)

    def _read(self, source: str, stream: subprocess.Popen[str]) -> None:
        assert stream.stdout is not None
        for line in stream.stdout:
            if self._stop.is_set():
                break
            event = HarmonyLogParser.parse(source, line)
            if event is None or self._pause.is_set():
                continue
            with self._lock:
                if len(self._events) == self.capacity:
                    self._dropped += 1
                self._events.append(event)
                self._received += 1
            self._notify()

    @staticmethod
    def _terminate(stream: subprocess.Popen[str]) -> None:
        if stream.poll() is not None:
            return
        stream.terminate()
        try:
            stream.wait(timeout=1)
        except subprocess.TimeoutExpired:
            stream.kill()
            stream.wait(timeout=1)

    def _notify(self, force: bool = False) -> None:
        callback = self.on_change
        now = time.monotonic()
        if callback is None or not force and now - self._last_notification < 0.05:
            return
        self._last_notification = now
        callback()
