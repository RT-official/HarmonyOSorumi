from __future__ import annotations

import csv
import re
import shlex
from uuid import uuid4
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path, PurePosixPath

from harmony.hdc import open_hdc_shell, receive_hdc_file


# O FaultLogger mantém relatórios permanentes e temporários em diretórios
# distintos. O pstore preserva falhas do kernel mesmo após uma reinicialização.
CRASH_ROOTS = (

    "/data/log/faultlog/faultlogger",
    "/data/log/faultlog/temp",
    "/sys/fs/pstore",

)

MAX_ARTIFACTS = 1000
MAX_PREVIEW_BYTES = 256 * 1024

FIELD_PATTERNS = {

    "process": re.compile(

        r"^(?:Module name|Process name|ProcessName|Bundle name)\s*:\s*(.+)$",
        re.IGNORECASE | re.MULTILINE,

    ),

    "pid": re.compile(
        
        r"^(?:Pid|PID)\s*:\s*(\d+)",
        re.IGNORECASE | re.MULTILINE
        
    ),

    "thread": re.compile(

        r"^(?:Tid|Thread id|Thread name|Fault thread)\s*:\s*(.+)$",
        re.IGNORECASE | re.MULTILINE,

    ),

    "signal": re.compile(
    
        r"\b(SIG[A-Z0-9]+)\b"
        
    ),

}


@dataclass(frozen=True, slots=True)
class CrashArtifact:
    remote_path: str
    name: str
    kind: str
    modified: int
    size: int
    process: str = "Unknown"
    pid: int | None = None
    signal: str = "Unknown"
    thread: str = "Unknown"

    @property
    def timestamp(self,) -> str:

        try:

            return datetime.fromtimestamp(self.modified).astimezone().strftime("%Y-%m-%d %H:%M:%S")

        except (OSError, OverflowError, ValueError):

            return str(self.modified)

    def matches(self, query: str, kind: str,) -> bool:

        if kind != "All artifacts" and self.kind != kind:
            return False

        value = query.strip().casefold()

        if not value:
            return True

        fields = (self.name, self.process, self.signal, self.thread, str(self.pid or ""))

        return any(value in field.casefold() for field in fields)


@dataclass(frozen=True, slots=True)
class CrashSnapshot:
    artifacts: tuple[CrashArtifact, ...]
    scanned_roots: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CrashReport:
    artifact: CrashArtifact
    text: str
    truncated: bool


class CrashAnalyzerProvider:
    """Coleta relatórios do FaultLogger e falhas persistentes do kernel."""

    def __init__(self, binary: Path, port: int,) -> None:

        self.binary = binary
        self.port = port

    def scan(self,) -> CrashSnapshot:

        roots = " ".join(shlex.quote(root) for root in CRASH_ROOTS)
        command = (

            f"for root in {roots}; do "
            "test -d \"$root\" || continue; "
            "find \"$root\" -maxdepth 2 -type f 2>/dev/null; "
            "done | while IFS= read -r file; do "
            "modified=$(stat -c %Y \"$file\" 2>/dev/null) || continue; "
            "size=$(stat -c %s \"$file\" 2>/dev/null) || continue; "
            "printf '%s\\t%s\\t%s\\n' \"$modified\" \"$size\" \"$file\"; "
            f"done | sort -nr | head -n {MAX_ARTIFACTS}"

        )

        result = open_hdc_shell(self.binary, self.port, [command])
        artifacts: list[CrashArtifact] = []
        roots_found: set[str] = set()

        for line in result.stdout.splitlines():

            columns = line.split("\t", 2)

            if len(columns) != 3:
                continue

            modified, size, remote_path = columns

            if not modified.isdecimal() or not size.isdecimal() or not remote_path.startswith("/"):
                continue

            root = next((root for root in CRASH_ROOTS if remote_path.startswith(f"{root}/")), "")

            if not root:
                continue

            roots_found.add(root)
            artifacts.append(self._artifact(remote_path, int(modified), int(size)))

        artifacts.sort(key=lambda artifact: (artifact.modified, artifact.remote_path), reverse=True)

        return CrashSnapshot(

            tuple(artifacts),
            tuple(root for root in CRASH_ROOTS if root in roots_found),

        )

    def load_report(self, artifact: CrashArtifact,) -> CrashReport:

        marker = f"\n__HARMONY_CRASH_PREVIEW_{uuid4().hex}__\n"
        command = f"head -c {MAX_PREVIEW_BYTES} {shlex.quote(artifact.remote_path)} && printf '\\n%s\\n' {marker.strip()}"
        result = open_hdc_shell(self.binary, self.port, [command], success_marker=marker)
        text = result.stdout.removesuffix(marker).replace("\x00", "")
        enriched = replace(

            artifact,
            process=self._field(text, "process", artifact.process),
            pid=self._pid(text, artifact.pid),
            signal=self._field(text, "signal", artifact.signal),
            thread=self._field(text, "thread", artifact.thread),

        )

        return CrashReport(enriched, text, artifact.size > MAX_PREVIEW_BYTES)

    def receive_artifact(self, artifact: CrashArtifact, destination: Path,) -> Path:

        destination = destination.expanduser().resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)

        receive_hdc_file(self.binary, self.port, artifact.remote_path, destination)

        if not destination.is_file():
            raise RuntimeError("The crash artifact was not received")

        if destination.stat().st_size != artifact.size:
            destination.unlink(missing_ok=True)
            raise RuntimeError("The received crash artifact is incomplete")

        return destination

    @staticmethod
    def export_index(destination: Path, snapshot: CrashSnapshot,) -> Path:

        destination = destination.expanduser().resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)

        with destination.open("w", newline="", encoding="utf-8") as output:

            writer = csv.writer(output)
            writer.writerow(

                ("time", "type", "process", "pid", "signal", "thread", "size", "artifact", "remote_path")

            )

            for artifact in snapshot.artifacts:

                writer.writerow(

                    (

                        artifact.timestamp,
                        artifact.kind,
                        artifact.process,
                        artifact.pid or "",
                        artifact.signal,
                        artifact.thread,
                        artifact.size,
                        artifact.name,
                        artifact.remote_path,

                    )

                )

        return destination

    @classmethod
    def _artifact(cls, remote_path: str, modified: int, size: int,) -> CrashArtifact:

        name = PurePosixPath(remote_path).name
        kind = cls._kind(remote_path, name)
        process = cls._process_from_name(name)
        pid = cls._pid_from_name(name)
        signal_match = FIELD_PATTERNS["signal"].search(name.upper())

        return CrashArtifact(

            remote_path=remote_path,
            name=name,
            kind=kind,
            modified=modified,
            size=size,
            process=process,
            pid=pid,
            signal=signal_match.group(1) if signal_match else "Unknown",

        )

    @staticmethod
    def _kind(remote_path: str, name: str,) -> str:

        normalized = name.casefold()

        if remote_path.startswith("/sys/fs/pstore/") or "ramoops" in normalized or "panic" in normalized:
            return "Kernel"

        if normalized.startswith(("cppcrash", "nativecrash", "tombstone")):
            return "Tombstone"

        return "Application"

    @staticmethod
    def _process_from_name(name: str,) -> str:

        stem = CrashAnalyzerProvider._artifact_stem(name)
        parts = stem.split("-")

        if len(parts) >= 4 and parts[-1].isdecimal() and parts[-2].isdecimal():

            process = "-".join(parts[1:-2])

            if process and not process.isdecimal():
                return process

        candidates = re.split(r"[-_]", stem)

        for candidate in candidates:

            if "." in candidate and any(character.isalpha() for character in candidate):
                return candidate

        return "Unknown"

    @staticmethod
    def _pid_from_name(name: str,) -> int | None:

        stem = CrashAnalyzerProvider._artifact_stem(name)
        parts = stem.split("-")

        if len(parts) == 3 and parts[1].isdecimal() and parts[2].isdecimal():
            return int(parts[1])

        match = re.search(r"(?:^|[-_])pid[-_]?(\d{2,8})(?:[-_.]|$)", name, re.IGNORECASE)

        return int(match.group(1)) if match else None

    @staticmethod
    def _artifact_stem(name: str,) -> str:

        suffix = PurePosixPath(name).suffix.casefold()

        return name[:-len(suffix)] if suffix in {".json", ".log", ".txt"} else name

    @staticmethod
    def _field(text: str, field: str, default: str,) -> str:

        match = FIELD_PATTERNS[field].search(text)

        return match.group(1).strip() if match else default

    @staticmethod
    def _pid(text: str, default: int | None,) -> int | None:

        match = FIELD_PATTERNS["pid"].search(text)

        return int(match.group(1)) if match else default
