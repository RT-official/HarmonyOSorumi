from __future__ import annotations

import csv
import re
import shlex
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Iterable

from harmony.hdc import HdcCommandError, open_hdc_shell, receive_hdc_file


MAX_DUMP_SIZE = 256 * 1024 * 1024
MAP_LINE = re.compile(

    r"^(?P<start>[0-9a-fA-F]+)-(?P<end>[0-9a-fA-F]+)\s+"
    r"(?P<permissions>[rwxps-]{4})\s+"
    r"(?P<offset>[0-9a-fA-F]+)\s+"
    r"(?P<device>\S+)\s+"
    r"(?P<inode>\d+)"
    r"(?:\s+(?P<path>.*))?$"

)


@dataclass(frozen=True, slots=True)
class GuestProcess:
    pid: int
    user: str
    name: str

    def label(self) -> str:
        return f"{self.name}  [{self.pid}]  {self.user}"


@dataclass(frozen=True, slots=True)
class MemoryRegion:
    start: int
    end: int
    permissions: str
    offset: int
    device: str
    inode: int
    path: str

    @property
    def size(self) -> int:
        return self.end - self.start

    @property
    def readable(self) -> bool:
        return self.permissions.startswith("r")

    @property
    def writable(self) -> bool:
        return len(self.permissions) > 1 and self.permissions[1] == "w"

    @property
    def executable(self) -> bool:
        return len(self.permissions) > 2 and self.permissions[2] == "x"

    @property
    def module(self) -> str:

        if not self.path:
            return "[anonymous]"

        if self.path.startswith("["):
            return self.path

        return PurePosixPath(self.path).name or self.path

    def matches(self, permissions: str) -> bool:

        return (

            permissions == "All mappings"
            or permissions == "Readable" and self.readable
            or permissions == "Writable" and self.writable
            or permissions == "Executable" and self.executable

        )


@dataclass(frozen=True, slots=True)
class MemoryMapSnapshot:
    process: GuestProcess
    regions: tuple[MemoryRegion, ...]

    @property
    def mapped_bytes(self) -> int:
        return sum(region.size for region in self.regions)

    @property
    def readable_bytes(self) -> int:
        return sum(region.size for region in self.regions if region.readable)


class MemoryInspectorProvider:
    """Consulta mapas e extrai regiões do guest sem manter estado no kernel."""

    def __init__(self, binary: Path, port: int, max_dump_size: int = MAX_DUMP_SIZE) -> None:
        self.binary = binary
        self.port = port
        self.max_dump_size = max(4096, max_dump_size)

    def processes(self) -> tuple[GuestProcess, ...]:

        result = open_hdc_shell(

            self.binary,
            self.port,
            ["ps -A -o PID,USER,NAME"],

        )

        processes: list[GuestProcess] = []
        for line in result.stdout.splitlines():

            columns = line.strip().split(None, 2)
            if len(columns) != 3 or not columns[0].isdecimal():
                continue

            processes.append(GuestProcess(int(columns[0]), columns[1], columns[2]))

        return tuple(sorted(processes, key=lambda process: (process.name.casefold(), process.pid)))

    def resolve_process(self, query: str, processes: Iterable[GuestProcess] | None = None) -> GuestProcess:

        value = query.strip()
        if not value:
            raise ValueError("Select a process before loading memory maps")

        available = tuple(processes) if processes is not None else self.processes()
        if value.isdecimal():
            pid = int(value)
            for process in available:
                if process.pid == pid:
                    return process

            raise ValueError(f"Process {pid} is not running")

        normalized = value.casefold()
        exact = [process for process in available if process.name.casefold() == normalized]
        matches = exact or [process for process in available if normalized in process.name.casefold()]
        if not matches:
            raise ValueError(f"No process matches '{value}'")

        if len(matches) > 1:
            choices = ", ".join(f"{process.name} [{process.pid}]" for process in matches[:5])
            raise ValueError(f"Process name is ambiguous: {choices}")

        return matches[0]

    def load_maps(self, process: GuestProcess) -> MemoryMapSnapshot:

        result = open_hdc_shell(

            self.binary,
            self.port,
            [f"cat /proc/{process.pid}/maps"],

        )

        regions: list[MemoryRegion] = []
        invalid = 0
        for line in result.stdout.splitlines():

            match = MAP_LINE.match(line.strip())
            if match is None:
                if line.strip():
                    invalid += 1
                continue

            start = int(match.group("start"), 16)
            end = int(match.group("end"), 16)
            if end <= start:
                invalid += 1
                continue

            regions.append(

                MemoryRegion(

                    start=start,
                    end=end,
                    permissions=match.group("permissions"),
                    offset=int(match.group("offset"), 16),
                    device=match.group("device"),
                    inode=int(match.group("inode")),
                    path=(match.group("path") or "").strip(),

                )

            )

        if not regions:
            raise RuntimeError(f"No memory maps were returned for process {process.pid}")

        if invalid:
            raise RuntimeError(f"Unable to parse {invalid} memory map entries for process {process.pid}")

        return MemoryMapSnapshot(process, tuple(regions))

    def dump_region(self, process: GuestProcess, region: MemoryRegion, destination: Path) -> Path:

        if not region.readable:
            raise ValueError("The selected memory region is not readable")

        if region.size > self.max_dump_size:
            raise ValueError(

                f"The selected region exceeds the {self.max_dump_size // (1024 * 1024)} MiB dump limit"

            )

        destination = destination.expanduser().resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        remote = f"/data/local/tmp/harmony-memory-{process.pid}-{region.start:x}-{time.time_ns()}.bin"
        command = (

            f"dd if=/proc/{process.pid}/mem of={shlex.quote(remote)} "
            f"iflag=skip_bytes,count_bytes skip={region.start} count={region.size} status=none && "
            f"chmod 0644 {shlex.quote(remote)}"

        )

        try:

            open_hdc_shell(self.binary, self.port, [command])
            receive_hdc_file(self.binary, self.port, remote, destination)

        except HdcCommandError:
            destination.unlink(missing_ok=True)
            raise
        finally:
            try:

                open_hdc_shell(self.binary, self.port, [f"rm -f {shlex.quote(remote)}"])

            except HdcCommandError:
                pass

        try:

            size = destination.stat().st_size

        except OSError as error:
            raise RuntimeError(f"The memory dump was not received: {error}") from error

        if size != region.size:
            destination.unlink(missing_ok=True)
            raise RuntimeError(f"Incomplete memory dump: expected {region.size} bytes, received {size}")

        return destination

    @staticmethod
    def export_maps(destination: Path, snapshot: MemoryMapSnapshot) -> Path:

        destination = destination.expanduser().resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("w", newline="", encoding="utf-8") as output:

            writer = csv.writer(output)
            writer.writerow(("pid", "process", "start", "end", "permissions", "size", "offset", "device", "inode", "path"))
            for region in snapshot.regions:
                writer.writerow(
                
                    (
                    
                        snapshot.process.pid,
                        snapshot.process.name,
                        f"0x{region.start:x}",
                        f"0x{region.end:x}",
                        region.permissions,
                        region.size,
                        f"0x{region.offset:x}",
                        region.device,
                        region.inode,
                        region.path,
                        
                    )
                    
                )

        return destination
