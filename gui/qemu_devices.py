from __future__ import annotations

import json
import re
import socket
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from harmony.qemu import QMP_HOST


QMP_TIMEOUT_SECONDS = 3.0
MAX_DEVICE_DETAILS = 32 * 1024


@dataclass(frozen=True, slots=True)
class QemuDevice:
    """Representa um dispositivo observado na árvore interna do QEMU."""

    name: str
    bus: str
    state: str
    queues: str
    irqs: str
    activity: str
    address: str
    details: str

    def matches(self, query: str, bus: str,) -> bool:

        if bus != "All buses" and self.bus != bus:

            return False

        value = query.strip().casefold()

        if not value:

            return True

        fields = f"{self.name} {self.address} {self.details}"

        return value in fields.casefold()


@dataclass(frozen=True, slots=True)
class QemuDeviceSnapshot:
    """Agrupa os dispositivos retornados por uma única consulta QMP."""

    status: str
    version: str
    devices: tuple[QemuDevice, ...]


class QmpClient:
    """Implementa o transporte JSON limitado às consultas do inspector."""

    def __init__(

        self,
        port: int,
        host: str = QMP_HOST,
        timeout: float = QMP_TIMEOUT_SECONDS,

    ) -> None:

        self.host = host
        self.port = port
        self.timeout = timeout
        self._sequence = 0

    def __enter__(self,) -> QmpClient:

        try:

            self._socket = socket.create_connection(

                (self.host, self.port),
                self.timeout,

            )
            self._socket.settimeout(self.timeout)
            self._stream = self._socket.makefile("rwb", buffering=0)
            greeting = self._read_message()

            if "QMP" not in greeting:

                raise RuntimeError("QEMU did not return a valid QMP greeting")

            self.greeting = greeting["QMP"]
            self.execute("qmp_capabilities")

            return self

        except (OSError, TimeoutError, json.JSONDecodeError, RuntimeError) as error:

            self.close()

            raise RuntimeError(

                f"Unable to connect to QEMU QMP at {self.host}:{self.port}: {error}"

            ) from error

    def __exit__(self, *_args: object,) -> None:

        self.close()

    def close(self,) -> None:

        stream = getattr(self, "_stream", None)
        connection = getattr(self, "_socket", None)

        if stream is not None:

            stream.close()
            self._stream = None

        if connection is not None:

            connection.close()
            self._socket = None

    def execute(self, command: str, arguments: dict[str, Any] | None = None,) -> Any:
        """Envia um comando e ignora eventos até encontrar o identificador esperado."""

        self._sequence += 1
        request: dict[str, Any] = {

            "execute": command,
            "id": self._sequence,

        }

        if arguments:

            request["arguments"] = arguments

        payload = json.dumps(request, separators=(",", ":"))
        self._stream.write(f"{payload}\n".encode("utf-8"))

        while True:

            response = self._read_message()

            if response.get("id") != self._sequence:

                continue

            if "error" in response:

                description = response["error"].get("desc", "Unknown QMP error")

                raise RuntimeError(f"QMP command {command} failed: {description}")

            return response.get("return")

    def hmp(self, command: str,) -> str:
        """Executa uma consulta textual pelo monitor compatível do QMP."""

        result = self.execute(

            "human-monitor-command",
            {"command-line": command},

        )

        return result if isinstance(result, str) else ""

    def _read_message(self,) -> dict[str, Any]:

        line = self._stream.readline()

        if not line:

            raise RuntimeError("QEMU closed the QMP connection")

        message = json.loads(line.decode("utf-8"))

        if not isinstance(message, dict):

            raise RuntimeError("QEMU returned an invalid QMP message")

        return message


class QemuDeviceProvider:
    """Combina a topologia PCI com filas, interrupções e atividade do QEMU."""

    IRQ_PATTERN = re.compile(r"^\s*(\d+):\s*(\d+)\s*$", re.MULTILINE)
    BLOCK_PATTERN = re.compile(r"^(\S+):\s+(.+)$", re.MULTILINE)
    STAT_PATTERN = re.compile(r"(\w+)=([^\s]+)")

    def __init__(self, port: int,) -> None:

        self.port = port

    def inspect(self,) -> QemuDeviceSnapshot:

        with QmpClient(self.port) as qmp:

            status = qmp.execute("query-status")
            pci_buses = qmp.execute("query-pci")

            # O QMP do QEMU 7.1 não possui respostas estruturadas equivalentes
            # para estas três informações mantidas pelo monitor compatível.
            qtree = qmp.hmp("info qtree")
            irq_counts = self._irq_counts(qmp.hmp("info irq"))
            block_stats = self._block_stats(qmp.hmp("info blockstats"))
            version = self._version(qmp.greeting)

        devices: list[QemuDevice] = []

        for pci_bus in pci_buses if isinstance(pci_buses, list) else ():

            bus_number = int(pci_bus.get("bus", 0))

            for data in pci_bus.get("devices", ()):

                devices.append(

                    self._device(

                        data,
                        bus_number,
                        qtree,
                        irq_counts,
                        block_stats,
                        status,

                    )

                )

        devices.sort(

            key=lambda device: (

                device.bus != "VirtIO",
                device.address,
                device.name,

            )

        )
        runtime_status = (

            str(status.get("status", "unknown")).capitalize()
            if isinstance(status, dict)
            else "Unknown"

        )

        return QemuDeviceSnapshot(runtime_status, version, tuple(devices))

    @staticmethod
    def export_snapshot(destination: Path, snapshot: QemuDeviceSnapshot,) -> Path:

        destination = destination.expanduser().resolve()

        if destination.suffix.casefold() != ".json":

            destination = destination.with_suffix(".json")

        destination.parent.mkdir(parents=True, exist_ok=True)
        content = {

            "status": snapshot.status,
            "version": snapshot.version,
            "devices": [asdict(device) for device in snapshot.devices],

        }
        destination.write_text(json.dumps(content, indent=2), encoding="utf-8")

        return destination

    def _device(
        self,
        data: dict[str, Any],
        bus_number: int,
        qtree: str,
        irq_counts: dict[int, int],
        block_stats: dict[str, dict[str, int]],
        status: Any,
    ) -> QemuDevice:

        slot = int(data.get("slot", 0))
        function = int(data.get("function", 0))
        address = f"{bus_number:02x}:{slot:02x}.{function}"
        block = self._qtree_block(qtree, slot, function)
        identity = data.get("id", {})
        vendor = int(identity.get("vendor", 0))
        device_id = int(identity.get("device", 0))
        class_info = data.get("class_info", {})
        description = str(class_info.get("desc", "PCI device"))
        drive = (

            self._property(block, "drive")
            if vendor == 0x1AF4 and device_id == 0x1001
            else ""

        )
        name = self._device_name(vendor, device_id, description, drive)
        bus = self._bus(vendor, description)
        queues = self._queues(block)
        irq = data.get("irq")
        irqs = (

            "-"
            if irq is None
            else f"{irq} ({irq_counts.get(int(irq), 0):,})"

        )
        activity = (

            self._activity(block_stats.get(drive, {}))
            if drive
            else self._generic_activity(name, status)

        )
        details = json.dumps(data, indent=2, sort_keys=True)

        if block:

            details = f"{details}\n\nQEMU device tree\n{block.strip()}"

        if len(details) > MAX_DEVICE_DETAILS:

            details = f"{details[:MAX_DEVICE_DETAILS]}\n\n[Device tree preview truncated]"

        device_state = (

            "Online"
            if isinstance(status, dict) and status.get("running")
            else "Paused"

        )

        return QemuDevice(

            name,
            bus,
            device_state,
            queues,
            irqs,
            activity,
            address,
            details,

        )

    @staticmethod
    def _device_name(vendor: int, device_id: int, description: str, drive: str,) -> str:

        if vendor == 0x1AF4 and device_id == 0x1060:

            return "Teleport Express"

        if vendor == 0x1AF4 and device_id == 0x1001:

            return f"VirtIO Block ({drive})" if drive else "VirtIO Block"

        if vendor == 0x8086 and device_id == 0x100E:

            return "Intel E1000 Network"

        return description

    @staticmethod
    def _bus(vendor: int, description: str,) -> str:

        if vendor == 0x1AF4 and "SCSI controller" in description:

            return "VirtIO"

        if "bridge" in description.casefold():

            return "Platform"

        return "PCI"

    @classmethod
    def _qtree_block(cls, qtree: str, slot: int, function: int,) -> str:
        """Relaciona o endereço PCI estruturado ao trecho correspondente do qtree."""

        address = f"addr = {slot:02x}.{function}"
        lines = qtree.splitlines()

        for index, line in enumerate(lines):

            if address not in line:

                continue

            start = index

            while start >= 0 and "dev:" not in lines[start]:

                start -= 1

            if start < 0:

                return ""

            indentation = len(lines[start]) - len(lines[start].lstrip())
            end = start + 1

            while end < len(lines):

                current = lines[end]
                current_indent = len(current) - len(current.lstrip())

                if "dev:" in current and current_indent <= indentation:

                    break

                end += 1

            return "\n".join(lines[start:end])

        return ""

    @staticmethod
    def _property(block: str, name: str,) -> str:

        match = re.search(

            rf"^\s*{re.escape(name)}\s*=\s*\"?([^\"\r\n]+)",
            block,
            re.MULTILINE,

        )

        return match.group(1).strip() if match else ""

    @classmethod
    def _queues(cls, block: str,) -> str:

        count = cls._property(block, "num-queues")
        size = cls._property(block, "queue-size")

        if count and size:

            return f"{count.split()[0]} x {size.split()[0]}"

        return count.split()[0] if count else "-"

    @classmethod
    def _irq_counts(cls, text: str,) -> dict[int, int]:

        counts: dict[int, int] = {}

        for irq, count in cls.IRQ_PATTERN.findall(text):

            counts.setdefault(int(irq), int(count))

        return counts

    @classmethod
    def _block_stats(cls, text: str,) -> dict[str, dict[str, int]]:

        result: dict[str, dict[str, int]] = {}

        for drive, values in cls.BLOCK_PATTERN.findall(text):

            stats: dict[str, int] = {}

            for key, value in cls.STAT_PATTERN.findall(values):

                if value.isdecimal():

                    stats[key] = int(value)

            result[drive] = stats

        return result

    @classmethod
    def _activity(cls, stats: dict[str, int],) -> str:

        reads = cls._format_bytes(stats.get("rd_bytes", 0))
        writes = cls._format_bytes(stats.get("wr_bytes", 0))

        return f"R {reads} / W {writes}"

    @staticmethod
    def _generic_activity(name: str, status: Any,) -> str:

        if "Network" in name:

            return "Connected"

        if name == "Teleport Express":

            return "Active"

        if isinstance(status, dict) and status.get("running"):

            return "Idle"

        return "-"

    @staticmethod
    def _format_bytes(value: int,) -> str:

        amount = float(value)

        for unit in ("B", "KB", "MB", "GB", "TB"):

            if amount < 1024.0 or unit == "TB":

                return (

                    f"{amount:.0f} {unit}"
                    if unit == "B"
                    else f"{amount:.1f} {unit}"

                )

            amount /= 1024.0

        return f"{value} B"

    @staticmethod
    def _version(greeting: Any,) -> str:

        try:

            version = greeting["version"]
            qemu = version["qemu"]
            package = version.get("package", "")
            base = f"{qemu['major']}.{qemu['minor']}.{qemu['micro']}"

            return f"{base} {package}".strip()

        except (KeyError, TypeError):

            return "Unknown"
