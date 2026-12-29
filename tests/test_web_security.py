"""Security tests for --web loopback server (traversal, CSRF, Origin, Content-Type, body size).

Drives the real ``make_web_server`` BaseHTTPRequestHandler over an in-memory
duplex buffer so tests run hermetically without needing outbound TCP sockets.
"""

from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
from typing import Any

from pdf_drive_qr.main import make_web_server
from pdf_drive_qr.services.bridge import AppBridge, DemoDriveClient
from pdf_drive_qr.services.storage import LocalStorage


class _FakeSocket:
    def __init__(self, raw_request: bytes) -> None:
        self._rfile = BytesIO(raw_request)
        self._wfile = BytesIO()

    def makefile(self, mode: str, *_args: Any, **_kwargs: Any) -> BytesIO:
        return self._rfile if "r" in mode else self._wfile

    def sendall(self, data: bytes) -> None:
        self._wfile.write(data)

    def close(self) -> None:
        pass


def _dispatch(server: Any, method: str, path: str, headers: dict[str, str], body: bytes = b"") -> tuple[int, str]:
    hdrs = dict(headers)
    if body and "Content-Length" not in hdrs:
        hdrs["Content-Length"] = str(len(body))
    lines = [f"{method} {path} HTTP/1.1"] + [f"{k}: {v}" for k, v in hdrs.items()]
    raw = ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8") + body
    sock = _FakeSocket(raw)
    server.RequestHandlerClass(sock, ("127.0.0.1", 55555), server)
    response_bytes = sock._wfile.getvalue()
    head, _, resp_body = response_bytes.partition(b"\r\n\r\n")
    status_line = head.split(b"\r\n", 1)[0].decode("ascii")
    status_code = int(status_line.split(" ", 2)[1])
    return status_code, resp_body.decode("utf-8", errors="replace")


def test_web_server_blocks_csrf_bad_origin_bad_ctype_and_traversal(tmp_path: Path) -> None:
    storage = LocalStorage(data_dir=tmp_path)
    storage.update_settings(output_dir=str(tmp_path / "exports"))
    bridge = AppBridge(storage=storage, drive=DemoDriveClient(), demo_mode=True)
    server, token = make_web_server(bridge, host="127.0.0.1", port=0)
    port = server.server_port
    host_hdr = f"127.0.0.1:{port}"
    try:
        # 1. Index injects CSRF meta tag
        status, body = _dispatch(server, "GET", "/", {"Host": host_hdr})
        assert status == 200
        assert f'content="{token}"' in body

        # 2. Traversal outside ui/ returns 404
        status, _ = _dispatch(server, "GET", "/../main.py", {"Host": host_hdr})
        assert status == 404

        # 3. POST without CSRF token returns 403
        status, _ = _dispatch(
            server,
            "POST",
            "/api/get_bootstrap",
            {"Host": host_hdr, "Content-Type": "application/json"},
            b"{}",
        )
        assert status == 403

        # 4. POST with cross-origin Origin returns 403 even with valid token
        status, _ = _dispatch(
            server,
            "POST",
            "/api/get_bootstrap",
            {
                "Host": host_hdr,
                "Origin": "https://evil.example",
                "Content-Type": "application/json",
                "X-CSRF-Token": token,
            },
            b"{}",
        )
        assert status == 403

        # 5. POST with text/plain Content-Type returns 415
        status, _ = _dispatch(
            server,
            "POST",
            "/api/get_bootstrap",
            {
                "Host": host_hdr,
                "Content-Type": "text/plain",
                "X-CSRF-Token": token,
            },
            b"{}",
        )
        assert status == 415

        # 6. Oversized Content-Length returns 413
        status, _ = _dispatch(
            server,
            "POST",
            "/api/get_bootstrap",
            {
                "Host": host_hdr,
                "Content-Type": "application/json",
                "X-CSRF-Token": token,
                "Content-Length": "99999999",
            },
            b"",
        )
        assert status == 413

        # 7. Legitimate same-origin JSON POST with CSRF token succeeds (200)
        status, body = _dispatch(
            server,
            "POST",
            "/api/get_bootstrap",
            {
                "Host": host_hdr,
                "Origin": f"http://{host_hdr}",
                "Content-Type": "application/json",
                "X-CSRF-Token": token,
            },
            b"{}",
        )
        assert status == 200
        data = json.loads(body)
        assert "state_seq" in data
    finally:
        server.server_close()
