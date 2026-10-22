from __future__ import annotations

import base64
import csv
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from gui.http_proxy_guest import GuestProxyRouter


MAX_FLOWS = 10_000
CA_COMMON_NAME = "Kurumi Tokisaki Harmony OS Next Emulator Project"
CA_ORGANIZATION = "Keowu Github - HarmonyOS(https://github.com/keowu/HarmonyOS)"
ROOT_CA_COMMON_NAME = "Keowu CA"


@dataclass(frozen=True, slots=True)
class HttpFlow:
    id: str
    started: float
    completed: float | None
    method: str
    scheme: str
    host: str
    port: int
    path: str
    url: str
    http_version: str
    status: int
    reason: str
    request_headers: tuple[tuple[str, str], ...]
    response_headers: tuple[tuple[str, str], ...]
    request_body: bytes
    response_body: bytes
    request_size: int
    response_size: int
    request_truncated: bool
    response_truncated: bool
    client: str
    server: str
    error: str

    @property
    def duration_ms(self) -> float:
        if self.completed is None:
            return 0.0
        return max(0.0, (self.completed - self.started) * 1000.0)

    @property
    def content_type(self) -> str:
        for key, value in self.response_headers:
            if key.casefold() == "content-type":
                return value.split(";", 1)[0].strip()
        return ""

    def matches(self, query: str, protocol: str) -> bool:
        if protocol != "All traffic" and self.scheme.upper() != protocol:
            return False
        value = query.strip().casefold()
        if not value:
            return True
        fields = (self.method, self.host, self.path, self.url, str(self.status), self.content_type, self.error)
        return any(value in field.casefold() for field in fields)


@dataclass(frozen=True, slots=True)
class HttpProxySnapshot:
    running: bool
    listen_host: str
    listen_port: int
    guest_endpoint: str
    flows: tuple[HttpFlow, ...]
    total: int
    bytes_sent: int
    bytes_received: int
    certificate: str
    session_path: str
    guest_routed: bool
    error: str


class HttpProxyProvider:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.runtime = self.root / "runtime" / "proxy"
        self.confdir = self.runtime / "mitmproxy"
        self.addon = self.root / "gui" / "http_proxy_addon.py"
        environment_binary = Path(sys.executable).with_name("mitmdump")
        project_binary = self.root / ".venv" / "bin" / "mitmdump"
        executable = shutil.which("mitmdump")
        if environment_binary.is_file():
            self.binary = environment_binary
        elif project_binary.is_file():
            self.binary = project_binary
        elif executable:
            self.binary = Path(executable)
        else:
            self.binary = environment_binary
        self.events_path = self.runtime / "sessions" / "pending" / "flows.jsonl"
        self.stream_path = self.runtime / "sessions" / "pending" / "flows.mitm"
        self.log_path = self.runtime / "mitmproxy.log"
        self.process: subprocess.Popen[str] | None = None
        self.listen_host = "0.0.0.0"
        self.listen_port = 8080
        self._flows: dict[str, HttpFlow] = {}
        self._read_offset = 0
        self._partial = ""
        self._error = ""
        self._lock = threading.Lock()
        self._log: Any = None
        self._guest: GuestProxyRouter | None = None
        self._guest_routed = False

    def _new_session(self) -> None:
        stamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S-%f")
        directory = self.runtime / "sessions" / stamp
        self.events_path = directory / "flows.jsonl"
        self.stream_path = directory / "flows.mitm"
        self._flows.clear()
        self._read_offset = 0
        self._partial = ""

    @property
    def certificate(self) -> Path:
        return self.confdir / "mitmproxy-ca-cert.pem"

    @property
    def root_certificate(self) -> Path:
        return self.confdir / "mitmproxy-root-ca-cert.pem"

    def _ensure_certificate_authority(self) -> None:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.hazmat.primitives.serialization import pkcs12
        from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
        from mitmproxy.certs import DEFAULT_DHPARAM

        authority = self.confdir / "mitmproxy-ca.pem"
        if authority.is_file() and self.certificate.is_file() and self.root_certificate.is_file():
            try:
                certificates = x509.load_pem_x509_certificates(authority.read_bytes())
                distributed = x509.load_pem_x509_certificate(self.certificate.read_bytes())
                root = x509.load_pem_x509_certificate(self.root_certificate.read_bytes())
                common_name = certificates[0].subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value
                distributed_name = distributed.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value
                root_name = root.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value
                if common_name == CA_COMMON_NAME and distributed_name == CA_COMMON_NAME and root_name == ROOT_CA_COMMON_NAME:
                    return
            except (IndexError, TypeError, ValueError):
                pass

        # A raiz identifica o emissor do projeto. A intermediária fica exposta ao
        # usuário e assina somente os certificados temporários criados pelo proxy.
        now = datetime.now(timezone.utc)
        expires = now + timedelta(days=36_500)
        organization = x509.NameAttribute(NameOID.ORGANIZATION_NAME, CA_ORGANIZATION)
        root_name = x509.Name([
            x509.NameAttribute(NameOID.COMMON_NAME, ROOT_CA_COMMON_NAME),
            organization,
        ])
        authority_name = x509.Name([
            x509.NameAttribute(NameOID.COMMON_NAME, CA_COMMON_NAME),
            organization,
        ])
        root_key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        authority_key = rsa.generate_private_key(public_exponent=65537, key_size=3072)

        root = (
            x509.CertificateBuilder()
            .serial_number(x509.random_serial_number())
            .subject_name(root_name)
            .issuer_name(root_name)
            .public_key(root_key.public_key())
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(expires)
            .add_extension(x509.BasicConstraints(ca=True, path_length=1), critical=True)
            .add_extension(
                x509.KeyUsage(False, False, False, False, False, True, True, False, False),
                critical=True,
            )
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(root_key.public_key()), critical=False)
            .sign(root_key, hashes.SHA256())
        )
        authority_certificate = (
            x509.CertificateBuilder()
            .serial_number(x509.random_serial_number())
            .subject_name(authority_name)
            .issuer_name(root_name)
            .public_key(authority_key.public_key())
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(expires)
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(
                x509.KeyUsage(False, False, False, False, False, True, True, False, False),
                critical=True,
            )
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(
                x509.SubjectKeyIdentifier.from_public_key(authority_key.public_key()),
                critical=False,
            )
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(root_key.public_key()), critical=False)
            .sign(root_key, hashes.SHA256())
        )

        private_key = authority_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
        authority_pem = authority_certificate.public_bytes(serialization.Encoding.PEM)
        root_pem = root.public_bytes(serialization.Encoding.PEM)
        authority.write_bytes(private_key + authority_pem + root_pem)
        authority.chmod(0o600)
        (self.confdir / "mitmproxy-ca.p12").write_bytes(
            pkcs12.serialize_key_and_certificates(
                CA_COMMON_NAME.encode("utf-8"), authority_key, authority_certificate, [root],
                serialization.NoEncryption(),
            )
        )
        self.certificate.write_bytes(authority_pem)
        self.root_certificate.write_bytes(root_pem)
        (self.confdir / "mitmproxy-ca-cert.cer").write_bytes(authority_pem)
        (self.confdir / "mitmproxy-ca-cert.p12").write_bytes(
            pkcs12.serialize_key_and_certificates(
                CA_COMMON_NAME.encode("utf-8"), None, authority_certificate, [root],
                serialization.NoEncryption(),
            )
        )
        (self.confdir / "mitmproxy-dhparam.pem").write_bytes(DEFAULT_DHPARAM)

    def start(self, port: int = 8080, hdc_binary: Path | None = None, hdc_port: int | None = None) -> HttpProxySnapshot:
        if self.running:
            return self.snapshot()
        if not self.binary.is_file():
            raise RuntimeError(f"mitmdump was not found: {self.binary}")
        if not self.addon.is_file():
            raise RuntimeError(f"HTTP proxy addon was not found: {self.addon}")
        if not 1024 <= port <= 65535:
            raise ValueError("Proxy port must be between 1024 and 65535; use 8080 unless it is already occupied")
        if hdc_binary is None or hdc_port is None:
            raise RuntimeError("Start the HarmonyOS instance before enabling the HTTP proxy")

        self._ensure_port_available(port)

        self.runtime.mkdir(parents=True, exist_ok=True)
        self.confdir.mkdir(parents=True, exist_ok=True)
        self._ensure_certificate_authority()
        self._new_session()
        self.events_path.parent.mkdir(parents=True, exist_ok=True)
        self.listen_port = port
        self._error = ""
        environment = os.environ.copy()
        environment["HARMONY_PROXY_EVENTS"] = str(self.events_path)
        self._log = self.log_path.open("a", encoding="utf-8")
        command = [
            str(self.binary),
            "--quiet",
            "--listen-host", self.listen_host,
            "--listen-port", str(port),
            "--set", f"confdir={self.confdir}",
            "--set", "block_global=false",
            "--set", "http2=true",
            "--save-stream-file", str(self.stream_path),
            "--scripts", str(self.addon),
        ]
        try:
            self.process = subprocess.Popen(
                command,
                cwd=self.root,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=self._log,
                stderr=subprocess.STDOUT,
                text=True,
                start_new_session=os.name != "nt",
            )
            self._wait_until_ready()
            self._guest = GuestProxyRouter(self.root, hdc_binary, hdc_port)

            if self._guest.active:
                self._guest.restore()

            self._guest.apply("10.0.2.2", port)
            self._guest_routed = True
        except Exception:
            self.stop()
            raise
        return self.snapshot()

    @staticmethod
    def _ensure_port_available(port: int) -> None:
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind(("0.0.0.0", port))
        except OSError as error:
            raise RuntimeError(f"Port {port} is already in use; stop the existing proxy or choose another port") from error
        finally:
            probe.close()

    def _wait_until_ready(self) -> None:
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            if self.process is None:
                break
            result = self.process.poll()
            if result is not None:
                message = self._read_log_tail()
                raise RuntimeError(message or f"mitmdump exited with status {result}")
            try:
                with socket.create_connection(("127.0.0.1", self.listen_port), timeout=0.2):
                    return
            except OSError:
                time.sleep(0.1)
        raise RuntimeError(f"HTTP proxy did not start on port {self.listen_port}")

    def stop(self) -> HttpProxySnapshot:
        guest = self._guest
        restore_error: Exception | None = None

        if guest is not None and (self._guest_routed or guest.active):
            try:
                guest.restore()
            except Exception as error:
                restore_error = error

        self._guest_routed = False
        self._guest = None
        process = self.process
        self.process = None
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=4.0)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=2.0)
        if self._log is not None:
            self._log.close()
            self._log = None

        snapshot = self.snapshot()

        if restore_error is not None:
            raise RuntimeError(f"Unable to restore the HarmonyOS proxy settings: {restore_error}") from restore_error

        return snapshot

    @property
    def running(self) -> bool:
        if self.process is None:
            return False
        if self.process.poll() is None:
            return True
        self._error = self._read_log_tail() or f"mitmdump exited with status {self.process.returncode}"
        self.process = None
        if self._log is not None:
            self._log.close()
            self._log = None
        return False

    def snapshot(self) -> HttpProxySnapshot:
        with self._lock:
            self._read_events()
            flows = tuple(sorted(self._flows.values(), key=lambda flow: flow.started, reverse=True))
            running = self.running
            return HttpProxySnapshot(
                running,
                self.listen_host,
                self.listen_port,
                f"10.0.2.2:{self.listen_port}",
                flows,
                len(flows),
                sum(flow.request_size for flow in flows),
                sum(flow.response_size for flow in flows),
                str(self.certificate) if self.certificate.is_file() else "",
                str(self.stream_path) if self.stream_path.is_file() else "",
                self._guest_routed,
                self._error,
            )

    def _read_events(self) -> None:
        if not self.events_path.is_file():
            return
        size = self.events_path.stat().st_size
        if size < self._read_offset:
            self._read_offset = 0
            self._partial = ""
            self._flows.clear()
        with self.events_path.open("r", encoding="utf-8", errors="replace") as source:
            source.seek(self._read_offset)
            content = self._partial + source.read()
            self._read_offset = source.tell()
        lines = content.splitlines(keepends=True)
        self._partial = ""
        if lines and not lines[-1].endswith(("\n", "\r")):
            self._partial = lines.pop()
        for line in lines:
            try:
                flow = self._decode_flow(json.loads(line))
            except (ValueError, TypeError, KeyError, json.JSONDecodeError):
                continue
            self._flows[flow.id] = flow
        while len(self._flows) > MAX_FLOWS:
            oldest = min(self._flows.values(), key=lambda flow: flow.started)
            self._flows.pop(oldest.id, None)

    @staticmethod
    def _decode_flow(record: dict[str, Any]) -> HttpFlow:
        def endpoint(value: Any) -> str:
            if not isinstance(value, list) or not value:
                return ""
            return ":".join(str(part) for part in value)

        def headers(value: Any) -> tuple[tuple[str, str], ...]:
            if not isinstance(value, list):
                return ()
            return tuple((str(item[0]), str(item[1])) for item in value if isinstance(item, list) and len(item) == 2)

        return HttpFlow(
            id=str(record["id"]),
            started=float(record["started"]),
            completed=float(record["completed"]) if record.get("completed") is not None else None,
            method=str(record.get("method", "")),
            scheme=str(record.get("scheme", "")),
            host=str(record.get("host", "")),
            port=int(record.get("port", 0)),
            path=str(record.get("path", "")),
            url=str(record.get("url", "")),
            http_version=str(record.get("http_version", "")),
            status=int(record.get("status", 0)),
            reason=str(record.get("reason", "")),
            request_headers=headers(record.get("request_headers")),
            response_headers=headers(record.get("response_headers")),
            request_body=base64.b64decode(record.get("request_body", ""), validate=False),
            response_body=base64.b64decode(record.get("response_body", ""), validate=False),
            request_size=int(record.get("request_size", 0)),
            response_size=int(record.get("response_size", 0)),
            request_truncated=bool(record.get("request_truncated", False)),
            response_truncated=bool(record.get("response_truncated", False)),
            client=endpoint(record.get("client")),
            server=endpoint(record.get("server")),
            error=str(record.get("error", "")),
        )

    def clear(self) -> HttpProxySnapshot:
        with self._lock:
            self._flows.clear()
            self._read_offset = 0
            self._partial = ""
            self.events_path.unlink(missing_ok=True)
        return self.snapshot()

    def save_certificate(self, destination: Path) -> Path:
        if not self.certificate.is_file():
            raise RuntimeError("Start the HTTP proxy once to generate its CA certificate")
        destination = destination.expanduser().resolve()
        if destination.suffix.casefold() not in (".pem", ".crt", ".cer"):
            destination = destination.with_suffix(".pem")
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(self.certificate, destination)
        return destination

    def open_guest_certificate_installer(self) -> str:
        if not self.running or self._guest is None or not self._guest_routed:
            raise RuntimeError("Start the HTTP proxy before installing its CA certificate")
        return self._guest.open_certificate_installer(self.certificate)

    @staticmethod
    def export_csv(destination: Path, flows: tuple[HttpFlow, ...]) -> Path:
        destination = destination.expanduser().resolve().with_suffix(".csv")
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("w", newline="", encoding="utf-8") as output:
            writer = csv.writer(output)
            writer.writerow(("time", "method", "scheme", "host", "path", "status", "content_type", "request_bytes", "response_bytes", "duration_ms", "url", "error"))
            for flow in flows:
                writer.writerow((datetime.fromtimestamp(flow.started).astimezone().isoformat(), flow.method, flow.scheme, flow.host, flow.path, flow.status, flow.content_type, flow.request_size, flow.response_size, f"{flow.duration_ms:.2f}", flow.url, flow.error))
        return destination

    @staticmethod
    def export_har(destination: Path, flows: tuple[HttpFlow, ...]) -> Path:
        destination = destination.expanduser().resolve().with_suffix(".har")
        destination.parent.mkdir(parents=True, exist_ok=True)
        entries = []
        for flow in flows:
            entries.append({
                "startedDateTime": datetime.fromtimestamp(flow.started).astimezone().isoformat(),
                "time": flow.duration_ms,
                "request": {
                    "method": flow.method,
                    "url": flow.url,
                    "httpVersion": flow.http_version,
                    "headers": [{"name": key, "value": value} for key, value in flow.request_headers],
                    "queryString": [],
                    "cookies": [],
                    "headersSize": -1,
                    "bodySize": flow.request_size,
                    "postData": {"mimeType": HttpProxyProvider._header(flow.request_headers, "content-type"), "text": HttpProxyProvider.body_text(flow.request_body)},
                },
                "response": {
                    "status": flow.status,
                    "statusText": flow.reason,
                    "httpVersion": flow.http_version,
                    "headers": [{"name": key, "value": value} for key, value in flow.response_headers],
                    "cookies": [],
                    "content": {"size": flow.response_size, "mimeType": flow.content_type, "text": HttpProxyProvider.body_text(flow.response_body)},
                    "redirectURL": HttpProxyProvider._header(flow.response_headers, "location"),
                    "headersSize": -1,
                    "bodySize": flow.response_size,
                },
                "cache": {},
                "timings": {"send": 0, "wait": flow.duration_ms, "receive": 0},
                "serverIPAddress": flow.server.rsplit(":", 1)[0] if flow.server else "",
                "comment": flow.error,
            })
        content = {"log": {"version": "1.2", "creator": {"name": "HarmonyOS Emulator Manager", "version": "1"}, "entries": entries}}
        destination.write_text(json.dumps(content, indent=2, ensure_ascii=False), encoding="utf-8")
        return destination

    @staticmethod
    def _header(headers: tuple[tuple[str, str], ...], name: str) -> str:
        return next((value for key, value in headers if key.casefold() == name.casefold()), "")

    @staticmethod
    def body_text(body: bytes) -> str:
        if not body:
            return ""
        try:
            return body.decode("utf-8")
        except UnicodeDecodeError:
            return base64.b64encode(body).decode("ascii")

    def _read_log_tail(self) -> str:
        try:
            lines = self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            return lines[-1] if lines else ""
        except OSError:
            return ""

    def shutdown(self) -> None:
        self.stop()
