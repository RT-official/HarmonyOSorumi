from __future__ import annotations

import csv
import ipaddress
import os
import re
import shutil
import struct
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from harmony.hdc import open_hdc_shell
from gui.qemu_devices import QmpClient


FIELD_SEPARATOR = "\x1f"
RECORD_SEPARATOR = "\x1e"
FILE_MARKER = "__HARMONY_NET_FILE__"
PROCESS_MARKER = "P"
DESCRIPTOR_MARKER = "__HARMONY_NET_DESCRIPTORS__"
MAX_SOCKETS = 50_000
MAX_PACKETS = 20_000
CAPTURE_OBJECT_ID = "harmony-network-capture"
SOCKET_DESCRIPTOR = re.compile(r"/proc/(?P<pid>\d+)/fd/\d+\s+->\s+socket:\[(?P<inode>\d+)]$")

COLLECT_COMMAND = r'''
for process in /proc/[0-9]*; do
    test -r "$process/status" || continue
    pid=${process##*/}
    name=
    uid=0
    while IFS=: read -r key value; do
        value=${value#${value%%[![:space:]]*}}
        case "$key" in
            Name) name=$value ;;
            Uid) uid=${value%%[[:space:]]*} ;;
        esac
    done < "$process/status"
    printf 'P\037%s\037%s\037%s\036' "$pid" "$uid" "$name"
done
printf '__HARMONY_NET_DESCRIPTORS__\037'
ls -l /proc/[0-9]*/fd/[0-9]* 2>/dev/null
printf '\036'
for table in tcp tcp6 udp udp6 unix; do
    path=/proc/net/$table
    test -r "$path" || continue
    printf '__HARMONY_NET_FILE__\037%s\037' "$table"
    cat "$path"
    printf '\036'
done
exit 0
'''.strip()

TCP_STATES = {
    "01": "Established",
    "02": "Syn sent",
    "03": "Syn received",
    "04": "Fin wait 1",
    "05": "Fin wait 2",
    "06": "Time wait",
    "07": "Closed",
    "08": "Close wait",
    "09": "Last ack",
    "0A": "Listening",
    "0B": "Closing",
    "0C": "New syn received",
}


@dataclass(frozen=True, slots=True)
class SocketOwner:
    pid: int
    uid: int
    process: str


@dataclass(frozen=True, slots=True)
class NetworkSocket:
    protocol: str
    local: str
    remote: str
    pid: int
    uid: int
    process: str
    state: str
    tx_queue: int
    rx_queue: int
    inode: int

    @property
    def queued_bytes(self) -> int:
        return self.tx_queue + self.rx_queue

    def matches(self, query: str, protocol: str) -> bool:
        if protocol != "All protocols" and self.protocol != protocol:
            return False
        value = query.strip().casefold()
        if not value:
            return True
        fields = (
            self.protocol,
            self.local,
            self.remote,
            str(self.pid),
            str(self.uid),
            self.process,
            self.state,
            str(self.inode),
        )
        return any(value in field.casefold() for field in fields)


@dataclass(frozen=True, slots=True)
class NetworkSnapshot:
    sockets: tuple[NetworkSocket, ...]
    tcp: int
    udp: int
    unix: int
    owned: int
    captured_at: str


@dataclass(frozen=True, slots=True)
class NetworkPacket:
    number: int
    timestamp: str
    protocol: str
    source: str
    destination: str
    length: int
    info: str
    payload: bytes

    def matches(self, query: str, protocol: str,) -> bool:
        if protocol != "All protocols" and self.protocol != protocol:
            return False
        value = query.strip().casefold()
        if not value:
            return True
        fields = (str(self.number), self.timestamp, self.protocol, self.source, self.destination, self.info)
        return any(value in field.casefold() for field in fields)


@dataclass(frozen=True, slots=True)
class PacketSnapshot:
    packets: tuple[NetworkPacket, ...]
    total: int
    dropped: int
    capture_path: str


class NetworkMonitorProvider:
    def __init__(self, binary: Path, port: int, qmp_port: int = 9711, capture_directory: Path | None = None,) -> None:
        self.binary = binary
        self.port = port
        self.qmp_port = qmp_port
        self.capture_directory = (capture_directory or Path.cwd() / "runtime" / "captures").resolve()
        self.capture_path: Path | None = None
        self.capturing = False

    def load(self,) -> NetworkSnapshot:
        result = open_hdc_shell(self.binary, self.port, [COLLECT_COMMAND])
        return self.parse(result.stdout)

    def start_capture(self,) -> Path:
        if self.capturing:
            raise RuntimeError("A network capture is already running")
        self.capture_directory.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S-%f")
        destination = self.capture_directory / f"network-{stamp}.pcap"
        destination.unlink(missing_ok=True)
        with QmpClient(self.qmp_port) as qmp:
            qmp.execute(
                "object-add",
                {
                    "qom-type": "filter-dump",
                    "id": CAPTURE_OBJECT_ID,
                    "netdev": "net0",
                    "file": str(destination),
                },
            )
        self.capture_path = destination
        self.capturing = True
        return destination

    def stop_capture(self,) -> Path | None:
        if not self.capturing:
            return self.capture_path
        with QmpClient(self.qmp_port) as qmp:
            qmp.execute("object-del", {"id": CAPTURE_OBJECT_ID})
        self.capturing = False
        return self.capture_path

    def packets(self, *, max_bytes: int | None = None) -> PacketSnapshot:
        if self.capture_path is None or not self.capture_path.is_file():
            return PacketSnapshot((), 0, 0, "")
        packets, total = self._read_pcap(self.capture_path, max_bytes=max_bytes)
        return PacketSnapshot(tuple(packets), total, max(0, total - len(packets)), str(self.capture_path))

    @staticmethod
    def _read_pcap(path: Path, *, max_bytes: int | None = None) -> tuple[list[NetworkPacket], int]:
        packets: list[NetworkPacket] = []
        total = 0
        with path.open("rb") as capture:
            limit = os.fstat(capture.fileno()).st_size
            if max_bytes is not None and limit > max_bytes:
                raise RuntimeError('PCAP exceeds the MCP analysis limit; use the GUI to export and analyze it')
            header = capture.read(24)
            if len(header) < 24:
                return packets, total
            magic = header[:4]
            if magic == b"\xd4\xc3\xb2\xa1":
                byte_order, divisor = "<", 1_000_000
            elif magic == b"\xa1\xb2\xc3\xd4":
                byte_order, divisor = ">", 1_000_000
            elif magic == b"\x4d\x3c\xb2\xa1":
                byte_order, divisor = "<", 1_000_000_000
            elif magic == b"\xa1\xb2\x3c\x4d":
                byte_order, divisor = ">", 1_000_000_000
            else:
                raise RuntimeError("The QEMU capture returned an unsupported PCAP header")
            while capture.tell() + 16 <= limit:
                record = capture.read(16)
                if len(record) < 16:
                    break
                seconds, fraction, included, original = struct.unpack(f"{byte_order}IIII", record)
                if included > limit - capture.tell():
                    break
                frame = capture.read(included)
                if len(frame) < included:
                    break
                total += 1
                packet = NetworkMonitorProvider._decode_packet(total, seconds + fraction / divisor, original, frame)
                if packet is not None:
                    packets.append(packet)
                    if len(packets) > MAX_PACKETS:
                        packets.pop(0)
        return packets, total

    @staticmethod
    def _decode_packet(number: int, captured_at: float, original_length: int, frame: bytes,) -> NetworkPacket | None:
        if len(frame) < 14:
            return None
        offset = 14
        ether_type = struct.unpack("!H", frame[12:14])[0]
        if ether_type == 0x8100 and len(frame) >= 18:
            ether_type = struct.unpack("!H", frame[16:18])[0]
            offset = 18
        protocol = f"EtherType 0x{ether_type:04x}"
        source = NetworkMonitorProvider._mac(frame[6:12])
        destination = NetworkMonitorProvider._mac(frame[0:6])
        info = "Ethernet frame"
        payload = frame[offset:]

        if ether_type == 0x0806 and len(frame) >= offset + 28:
            protocol = "ARP"
            operation = struct.unpack("!H", frame[offset + 6:offset + 8])[0]
            source = str(ipaddress.IPv4Address(frame[offset + 14:offset + 18]))
            destination = str(ipaddress.IPv4Address(frame[offset + 24:offset + 28]))
            info = "Request" if operation == 1 else "Reply" if operation == 2 else f"Operation {operation}"
            payload = frame[offset + 28:]
        elif ether_type == 0x0800 and len(frame) >= offset + 20:
            ihl = (frame[offset] & 0x0F) * 4
            total_length = struct.unpack("!H", frame[offset + 2:offset + 4])[0]
            source = str(ipaddress.IPv4Address(frame[offset + 12:offset + 16]))
            destination = str(ipaddress.IPv4Address(frame[offset + 16:offset + 20]))
            protocol, source, destination, info, payload = NetworkMonitorProvider._decode_transport(
                frame[offset + 9], source, destination, frame[offset + ihl:offset + total_length]
            )
        elif ether_type == 0x86DD and len(frame) >= offset + 40:
            source = str(ipaddress.IPv6Address(frame[offset + 8:offset + 24]))
            destination = str(ipaddress.IPv6Address(frame[offset + 24:offset + 40]))
            protocol, source, destination, info, payload = NetworkMonitorProvider._decode_transport(
                frame[offset + 6], source, destination, frame[offset + 40:]
            )

        timestamp = datetime.fromtimestamp(captured_at).astimezone().strftime("%H:%M:%S.%f")[:-3]
        return NetworkPacket(number, timestamp, protocol, source, destination, original_length, info, payload[:4096])

    @staticmethod
    def _decode_transport(number: int, source: str, destination: str, segment: bytes,) -> tuple[str, str, str, str, bytes]:
        if number == 6 and len(segment) >= 20:
            source_port, destination_port = struct.unpack("!HH", segment[:4])
            header_length = (segment[12] >> 4) * 4
            flags = segment[13]
            labels = tuple(name for bit, name in ((0x02, "SYN"), (0x10, "ACK"), (0x01, "FIN"), (0x04, "RST"), (0x08, "PSH"), (0x20, "URG")) if flags & bit)
            payload = segment[header_length:]
            info = f"{source_port} -> {destination_port}  [{', '.join(labels) or 'NONE'}]  {len(payload)} bytes"
            protocol = "TCP"
            if len(payload) >= 5 and payload[0] in {20, 21, 22, 23} and payload[1] == 3:
                protocol = "TLS"
                info = NetworkMonitorProvider._tls_info(payload, source_port, destination_port)
            return protocol, f"{source}:{source_port}", f"{destination}:{destination_port}", info, payload
        if number == 17 and len(segment) >= 8:
            source_port, destination_port, length = struct.unpack("!HHH", segment[:6])
            payload = segment[8:max(8, length)]
            protocol = "QUIC" if 443 in {source_port, destination_port} and payload else "UDP"
            info = f"{source_port} -> {destination_port}  {len(payload)} bytes"
            if protocol == "QUIC":
                info = f"{NetworkMonitorProvider._quic_type(payload)}  |  {info}"
            return protocol, f"{source}:{source_port}", f"{destination}:{destination_port}", info, payload
        if number in {1, 58} and len(segment) >= 2:
            protocol = "ICMP" if number == 1 else "ICMPv6"
            return protocol, source, destination, f"Type {segment[0]}, code {segment[1]}", segment[4:]
        return f"IP/{number}", source, destination, f"IP protocol {number}", segment

    @staticmethod
    def _tls_info(payload: bytes, source_port: int, destination_port: int,) -> str:
        names = {20: "Change Cipher Spec", 21: "Alert", 22: "Handshake", 23: "Application Data"}
        record = names.get(payload[0], f"Record {payload[0]}")
        detail = record
        if payload[0] == 22 and len(payload) >= 6:
            handshake = {1: "Client Hello", 2: "Server Hello", 4: "New Session Ticket", 8: "Encrypted Extensions", 11: "Certificate", 13: "Certificate Request", 15: "Certificate Verify", 20: "Finished"}.get(payload[5], f"Handshake {payload[5]}")
            detail = handshake
            if payload[5] == 1:
                server_name = NetworkMonitorProvider._client_hello_server_name(payload)
                if server_name:
                    detail = f"{detail}  |  SNI {server_name}"
        return f"{source_port} -> {destination_port}  |  TLS {detail}  |  {len(payload)} bytes"

    @staticmethod
    def _client_hello_server_name(payload: bytes,) -> str:
        try:
            position = 43
            session_length = payload[position]
            position += 1 + session_length
            cipher_length = int.from_bytes(payload[position:position + 2], "big")
            position += 2 + cipher_length
            compression_length = payload[position]
            position += 1 + compression_length
            extensions_length = int.from_bytes(payload[position:position + 2], "big")
            position += 2
            end = min(len(payload), position + extensions_length)
            while position + 4 <= end:
                extension_type = int.from_bytes(payload[position:position + 2], "big")
                extension_length = int.from_bytes(payload[position + 2:position + 4], "big")
                position += 4
                extension = payload[position:position + extension_length]
                position += extension_length
                if extension_type == 0 and len(extension) >= 5:
                    name_length = int.from_bytes(extension[3:5], "big")
                    return extension[5:5 + name_length].decode("ascii", errors="replace")
        except (IndexError, UnicodeError):
            return ""
        return ""

    @staticmethod
    def _quic_type(payload: bytes,) -> str:
        if not payload:
            return "QUIC"
        if payload[0] & 0x80 == 0:
            return "QUIC Short Header"
        return ("QUIC Initial", "QUIC 0-RTT", "QUIC Handshake", "QUIC Retry")[(payload[0] >> 4) & 0x03]

    @staticmethod
    def _mac(value: bytes,) -> str:
        return ":".join(f"{byte:02x}" for byte in value)

    @staticmethod
    def export_packets_csv(destination: Path, snapshot: PacketSnapshot,) -> Path:
        destination = destination.expanduser().resolve()
        if destination.suffix.casefold() != ".csv":
            destination = destination.with_suffix(".csv")
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("w", newline="", encoding="utf-8") as output:
            writer = csv.writer(output)
            writer.writerow(("number", "timestamp", "protocol", "source", "destination", "length", "info"))
            for packet in snapshot.packets:
                writer.writerow((packet.number, packet.timestamp, packet.protocol, packet.source, packet.destination, packet.length, packet.info))
        return destination

    @staticmethod
    def save_capture(source: Path, destination: Path,) -> Path:
        source = source.expanduser().resolve()
        if not source.is_file():
            raise RuntimeError("No packet capture is available")
        destination = destination.expanduser().resolve()
        if destination.suffix.casefold() != ".pcap":
            destination = destination.with_suffix(".pcap")
        if source == destination:
            return destination
        destination.parent.mkdir(parents=True, exist_ok=True)
        if source.stat().st_size < 24:
            raise RuntimeError("The packet capture does not contain a complete PCAP header")
        temporary = destination.with_suffix(destination.suffix + ".part")
        shutil.copyfile(source, temporary)
        temporary.replace(destination)
        return destination

    @staticmethod
    def parse(output: str,) -> NetworkSnapshot:
        records = [record for record in output.split(RECORD_SEPARATOR) if record]
        processes: dict[int, SocketOwner] = {}
        owners: dict[int, SocketOwner] = {}
        tables: dict[str, str] = {}

        for record in records:
            columns = record.split(FIELD_SEPARATOR)

            if len(columns) == 4 and columns[0] == PROCESS_MARKER:
                _marker, pid, uid, process = columns

                if pid.isdecimal() and uid.isdecimal():
                    processes[int(pid)] = SocketOwner(int(pid), int(uid), process)

                continue

            if len(columns) >= 2 and columns[0] == DESCRIPTOR_MARKER:
                descriptors = FIELD_SEPARATOR.join(columns[1:])

                for line in descriptors.splitlines():
                    match = SOCKET_DESCRIPTOR.search(line)

                    if match is None:
                        continue

                    pid = int(match.group("pid"))
                    owner = processes.get(pid)

                    if owner is not None:
                        owners.setdefault(int(match.group("inode")), owner)

                continue

            if len(columns) >= 3 and columns[0] == FILE_MARKER:
                tables[columns[1]] = FIELD_SEPARATOR.join(columns[2:])

        sockets: list[NetworkSocket] = []

        for table in ("tcp", "tcp6", "udp", "udp6"):
            sockets.extend(NetworkMonitorProvider._parse_inet(table, tables.get(table, ""), owners))

        sockets.extend(NetworkMonitorProvider._parse_unix(tables.get("unix", ""), owners))

        if len(sockets) > MAX_SOCKETS:
            raise RuntimeError(f"Guest socket limit reached: {MAX_SOCKETS:,}")

        sockets.sort(key=lambda item: (item.protocol, item.process.casefold(), item.pid, item.local, item.remote))
        tcp = sum(socket.protocol == "TCP" for socket in sockets)
        udp = sum(socket.protocol == "UDP" for socket in sockets)
        unix = sum(socket.protocol == "UNIX" for socket in sockets)
        owned = sum(socket.pid > 0 for socket in sockets)

        return NetworkSnapshot(
            tuple(sockets),
            tcp,
            udp,
            unix,
            owned,
            datetime.now().astimezone().isoformat(timespec="seconds"),
        )

    @staticmethod
    def _parse_inet(table: str, content: str, owners: dict[int, SocketOwner],) -> list[NetworkSocket]:
        protocol = "TCP" if table.startswith("tcp") else "UDP"
        ipv6 = table.endswith("6")
        sockets: list[NetworkSocket] = []

        for line in content.splitlines()[1:]:
            columns = line.split()

            if len(columns) < 10:
                continue

            try:
                local = NetworkMonitorProvider._endpoint(columns[1], ipv6)
                remote = NetworkMonitorProvider._endpoint(columns[2], ipv6)
                state = TCP_STATES.get(columns[3].upper(), columns[3]) if protocol == "TCP" else "Unconnected"
                tx_value, rx_value = columns[4].split(":", 1)
                uid = int(columns[7])
                inode = int(columns[9])
                tx_queue = int(tx_value, 16)
                rx_queue = int(rx_value, 16)
            except (ValueError, IndexError):
                continue

            owner = owners.get(inode, SocketOwner(0, uid, ""))
            sockets.append(
                NetworkSocket(
                    protocol,
                    local,
                    remote,
                    owner.pid,
                    owner.uid,
                    owner.process,
                    state,
                    tx_queue,
                    rx_queue,
                    inode,
                )
            )

        return sockets

    @staticmethod
    def _parse_unix(content: str, owners: dict[int, SocketOwner],) -> list[NetworkSocket]:
        sockets: list[NetworkSocket] = []

        for line in content.splitlines()[1:]:
            columns = line.split()

            if len(columns) < 7:
                continue

            try:
                state_code = columns[5]
                inode = int(columns[6])
            except (ValueError, IndexError):
                continue

            owner = owners.get(inode, SocketOwner(0, 0, ""))
            path = columns[7] if len(columns) > 7 else "(anonymous)"
            state = {"01": "Unconnected", "02": "Connecting", "03": "Connected", "04": "Disconnecting"}.get(state_code, state_code)
            sockets.append(NetworkSocket("UNIX", path, "-", owner.pid, owner.uid, owner.process, state, 0, 0, inode))

        return sockets

    @staticmethod
    def _endpoint(value: str, ipv6: bool,) -> str:
        address_value, port_value = value.split(":", 1)
        raw = bytes.fromhex(address_value)

        if ipv6:
            address_bytes = b"".join(raw[index:index + 4][::-1] for index in range(0, 16, 4))
            address = str(ipaddress.IPv6Address(address_bytes))
            return f"[{address}]:{int(port_value, 16)}"

        address = str(ipaddress.IPv4Address(raw[::-1]))
        return f"{address}:{int(port_value, 16)}"

    @staticmethod
    def export_csv(destination: Path, snapshot: NetworkSnapshot,) -> Path:
        destination = destination.expanduser().resolve()

        if destination.suffix.casefold() != ".csv":
            destination = destination.with_suffix(".csv")

        destination.parent.mkdir(parents=True, exist_ok=True)

        with destination.open("w", newline="", encoding="utf-8") as output:
            writer = csv.writer(output)
            writer.writerow(("protocol", "local", "remote", "pid", "uid", "process", "state", "tx_queue", "rx_queue", "inode"))

            for socket in snapshot.sockets:
                writer.writerow((socket.protocol, socket.local, socket.remote, socket.pid, socket.uid, socket.process, socket.state, socket.tx_queue, socket.rx_queue, socket.inode))

        return destination
