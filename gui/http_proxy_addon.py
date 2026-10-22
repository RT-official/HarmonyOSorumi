from __future__ import annotations

import base64
import json
import os
import threading
from pathlib import Path

from mitmproxy import http


BODY_LIMIT = 512 * 1024
OUTPUT = Path(os.environ["HARMONY_PROXY_EVENTS"])
LOCK = threading.Lock()


def _body(content: bytes | None) -> tuple[str, bool]:
    value = content or b""
    truncated = len(value) > BODY_LIMIT
    return base64.b64encode(value[:BODY_LIMIT]).decode("ascii"), truncated


def _headers(headers: http.Headers | None) -> list[list[str]]:
    if headers is None:
        return []
    return [[key, value] for key, value in headers.items(multi=True)]


def _write(flow: http.HTTPFlow, error: str = "") -> None:
    request = flow.request
    response = flow.response
    request_body, request_truncated = _body(request.raw_content)
    response_body, response_truncated = _body(response.raw_content if response is not None else b"")
    record = {
        "id": flow.id,
        "started": request.timestamp_start,
        "completed": response.timestamp_end if response is not None else None,
        "method": request.method,
        "scheme": request.scheme,
        "host": request.pretty_host,
        "port": request.port,
        "path": request.path,
        "url": request.pretty_url,
        "http_version": request.http_version,
        "status": response.status_code if response is not None else 0,
        "reason": response.reason if response is not None else "",
        "request_headers": _headers(request.headers),
        "response_headers": _headers(response.headers if response is not None else None),
        "request_body": request_body,
        "response_body": response_body,
        "request_size": len(request.raw_content or b""),
        "response_size": len(response.raw_content or b"") if response is not None else 0,
        "request_truncated": request_truncated,
        "response_truncated": response_truncated,
        "client": list(flow.client_conn.peername or ()),
        "server": list(flow.server_conn.peername or ()),
        "error": error,
    }
    encoded = json.dumps(record, ensure_ascii=True, separators=(",", ":"))
    with LOCK:
        OUTPUT.parent.mkdir(parents=True, exist_ok=True)
        with OUTPUT.open("a", encoding="utf-8") as output:
            output.write(encoded)
            output.write("\n")


def response(flow: http.HTTPFlow) -> None:
    _write(flow)


def error(flow: http.HTTPFlow) -> None:
    _write(flow, str(flow.error or "Proxy request failed"))
