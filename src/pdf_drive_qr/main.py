"""Entry point for PDF Drive QR (native pywebview desktop window or --web preview)."""

from __future__ import annotations

import argparse
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
import secrets
import sys
import tempfile
from typing import Any
from urllib.parse import urlparse

from pdf_drive_qr import __version__
from pdf_drive_qr.services.bridge import AppBridge
from pdf_drive_qr.services.paths import find_credentials_file, ui_assets_dir
from pdf_drive_qr.services.storage import LocalStorage

MAX_HTTP_BODY_BYTES = 1_048_576  # 1 MB cap for --web JSON requests

API_METHODS = {
    "get_bootstrap",
    "dismiss_error",
    "connect_drive",
    "disconnect_drive",
    "list_folders",
    "create_folder",
    "select_folder",
    "pick_pdf",
    "select_pdf_path",
    "clear_pdf",
    "pick_output_dir",
    "update_settings",
    "start_pdf_upload",
    "cancel_active_upload",
    "generate_link_qr",
    "save_current_svg",
    "preview_history_item",
    "delete_history_item",
    "clear_history",
    "copy_link",
    "copy_qr_image",
    "open_qr_file",
    "reveal_qr_file",
    "open_drive_url",
}


def run_self_check() -> int:
    """Verify runtime imports, UI assets, and config status without opening GUI."""
    ui_dir = ui_assets_dir()
    required_ui = ("index.html", "tokens.css", "styles.css", "app.js")
    missing_ui = [name for name in required_ui if not (ui_dir / name).is_file()]
    if missing_ui:
        print(f"FAIL missing UI assets: {', '.join(missing_ui)}", file=sys.stderr)
        return 1
    try:
        import PIL  # noqa: F401
        import qrcode  # noqa: F401
        import webview  # noqa: F401
    except ImportError as exc:
        print(f"FAIL missing dependency: {exc}", file=sys.stderr)
        return 1
    creds = find_credentials_file()
    print(f"PDF Drive QR v{__version__} check OK")
    print(f"UI assets: {ui_dir}")
    print(f"Credentials detected: {'yes' if creds else 'no (will prompt in UI)'}")
    return 0


def make_web_server(
    bridge: AppBridge,
    host: str = "127.0.0.1",
    port: int = 8765,
) -> tuple[ThreadingHTTPServer, str]:
    """Build a hardened loopback HTTP server with Host/Origin/CSRF protection."""
    ui_root = ui_assets_dir().resolve()
    csrf_token = secrets.token_urlsafe(24)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _allowed_hosts(self) -> set[str]:
            actual_port = self.server.server_port
            return {f"127.0.0.1:{actual_port}", f"localhost:{actual_port}"}

        def _valid_local_origin(self) -> bool:
            host_hdr = (self.headers.get("Host") or "").strip().lower()
            if host_hdr not in self._allowed_hosts():
                return False
            origin = (self.headers.get("Origin") or "").strip().lower()
            if origin and origin not in {f"http://{h}" for h in self._allowed_hosts()}:
                return False
            sec_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
            if sec_site and sec_site not in ("same-origin", "none"):
                return False
            return True

        def _send_json(self, status: int, data: Any) -> None:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            if not self._valid_local_origin():
                self.send_error(403)
                return
            parsed = urlparse(self.path)
            rel = parsed.path.lstrip("/") or "index.html"
            if rel == "api/state":
                req_token = (self.headers.get("X-CSRF-Token") or "").strip()
                if not hmac.compare_digest(req_token, csrf_token):
                    self._send_json(403, {"ok": False, "error": "Forbidden"})
                    return
                self._send_json(200, bridge.get_bootstrap())
                return
            try:
                candidate = (ui_root / rel).resolve()
            except OSError:
                self.send_error(404)
                return
            if not candidate.is_relative_to(ui_root) or not candidate.is_file():
                self.send_error(404)
                return
            mime, _ = mimetypes.guess_type(str(candidate))
            if candidate.name == "index.html":
                html_text = candidate.read_text(encoding="utf-8")
                meta = f'<meta name="x-csrf-token" content="{csrf_token}" />'
                body = html_text.replace("</head>", f"  {meta}\n</head>", 1).encode("utf-8")
            else:
                body = candidate.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", f"{mime or 'application/octet-stream'}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:  # noqa: N802
            if not self._valid_local_origin():
                self._send_json(403, {"ok": False, "error": "Forbidden origin"})
                return
            ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if ctype != "application/json":
                self._send_json(415, {"ok": False, "error": "Content-Type must be application/json"})
                return
            req_token = (self.headers.get("X-CSRF-Token") or "").strip()
            if not hmac.compare_digest(req_token, csrf_token):
                self._send_json(403, {"ok": False, "error": "Missing or invalid CSRF token"})
                return

            parsed = urlparse(self.path)
            if not parsed.path.startswith("/api/"):
                self.send_error(404)
                return
            method_name = parsed.path[len("/api/"):]
            if method_name not in API_METHODS:
                self._send_json(404, {"ok": False, "error": f"Unknown API method: {method_name}"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._send_json(400, {"ok": False, "error": "Invalid Content-Length"})
                return
            if length < 0 or length > MAX_HTTP_BODY_BYTES:
                self._send_json(413, {"ok": False, "error": "Request body too large"})
                return
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                args = json.loads(raw.decode("utf-8")) if raw else {}
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(400, {"ok": False, "error": "Invalid JSON body"})
                return
            if not isinstance(args, dict):
                self._send_json(400, {"ok": False, "error": "JSON body must be an object"})
                return

            fn = getattr(bridge, method_name)
            try:
                res = fn(**args)
                self._send_json(200, res)
            except TypeError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": str(exc)})

    server = ThreadingHTTPServer((host, port), Handler)
    return server, csrf_token


def run_web_server(bridge: AppBridge, host: str = "127.0.0.1", port: int = 8765) -> None:
    """Serve the desktop UI over hardened loopback HTTP for preview/testing."""
    server, _ = make_web_server(bridge, host=host, port=port)
    print(f"PDF Drive QR web preview listening at http://{host}:{server.server_port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def run_desktop_app(bridge: AppBridge) -> None:
    """Launch the native macOS/cross-platform pywebview desktop window."""
    import webview
    from webview.dom import DOMEventHandler

    index_file = ui_assets_dir() / "index.html"
    window = webview.create_window(
        title="PDF Drive QR",
        url=index_file.as_uri(),
        js_api=bridge,
        width=1120,
        height=740,
        min_size=(800, 600),
        background_color="#F8FAFC",
        text_select=True,
    )
    bridge._attach_window(window)

    def on_loaded() -> None:
        def handle_drop(event: dict[str, Any]) -> None:
            files = (event.get("dataTransfer") or {}).get("files") or []
            for item in files:
                full_path = item.get("pywebviewFullPath")
                if full_path:
                    res = bridge.select_pdf_path(full_path)
                    if res.get("ok"):
                        window.evaluate_js("window.__onPdfDropped && window.__onPdfDropped();")
                    elif res.get("error"):
                        msg = json.dumps(res["error"], ensure_ascii=False)
                        window.evaluate_js(
                            f"window.__onDropError && window.__onDropError({msg});"
                        )
                    break

        try:
            # stop_propagation=False so window drop listener clears drag-active styling cleanly
            window.dom.document.events.drop += DOMEventHandler(handle_drop, True, False)
        except Exception:
            pass

    window.events.loaded += on_loaded
    webview.start(debug=False)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PDF Drive QR desktop application")
    parser.add_argument("--check", action="store_true", help="Run startup self-check and exit")
    parser.add_argument("--web", action="store_true", help="Serve UI over localhost HTTP instead of native window")
    parser.add_argument("--port", type=int, default=8765, help="Port for --web mode")
    parser.add_argument("--demo", action="store_true", help="Run with isolated offline demo Drive data")
    args = parser.parse_args(argv)

    if args.check:
        return run_self_check()

    if args.demo:
        demo_dir = Path(tempfile.mkdtemp(prefix="pdf_drive_qr_demo_"))
        demo_exports = demo_dir / "qr_exports"
        demo_exports.mkdir(parents=True, exist_ok=True)
        storage = LocalStorage(data_dir=demo_dir)
        storage.update_settings(output_dir=str(demo_exports))
        bridge = AppBridge(storage=storage, demo_mode=True)
    else:
        bridge = AppBridge(demo_mode=False)

    if args.web:
        run_web_server(bridge, port=args.port)
    else:
        run_desktop_app(bridge)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
