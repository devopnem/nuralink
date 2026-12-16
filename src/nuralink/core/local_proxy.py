"""Ephemeral localhost-only HTTP/HTTPS forward proxy for sharing laptop internet over SSH -R.

Allows Alpine `apk` on an offline USB-connected phone to resolve DNS and fetch
HTTP/HTTPS packages through the desktop's internet connection without requiring
root privileges or NAT/iptables configuration on the desktop.
"""

from __future__ import annotations

import http.client
import select
import socket
import socketserver
import threading
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlsplit


_HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "proxy-connection",
    }
)



def detect_local_ip_for(remote_host: str, remote_port: int = 22) -> str:
    """Detect the local interface IP used to reach `remote_host` (e.g. 172.16.42.2 for USB Nura)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect((remote_host, remote_port))
        return str(sock.getsockname()[0])
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


class _ProxyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        # Silence per-request stderr noise
        return

    def _client_allowed(self) -> bool:
        allowed = getattr(self.server, "allowed_clients", None)
        if not allowed:
            return True
        return self.client_address[0] in allowed

    def do_CONNECT(self) -> None:  # noqa: N802
        if not self._client_allowed():
            self.send_error(403, "Forbidden")
            return
        host, _, port_s = self.path.partition(":")
        port = int(port_s) if port_s.isdigit() else 443
        try:
            upstream = socket.create_connection((host, port), timeout=20.0)
        except OSError as exc:
            self.send_error(502, f"Upstream connect failed: {exc}")
            return

        self.send_response(200, "Connection Established")
        self.end_headers()
        self._relay(self.connection, upstream)

    def _relay(self, client_sock: socket.socket, upstream_sock: socket.socket) -> None:
        sockets = [client_sock, upstream_sock]
        try:
            while True:
                readable, _, exceptional = select.select(sockets, [], sockets, 30.0)
                if exceptional or not readable:
                    break
                for sock in readable:
                    data = sock.recv(65536)
                    if not data:
                        return
                    target = upstream_sock if sock is client_sock else client_sock
                    target.sendall(data)
        except OSError:
            pass
        finally:
            try:
                upstream_sock.close()
            except OSError:
                pass

    def _handle_http(self) -> None:
        if not self._client_allowed():
            self.send_error(403, "Forbidden")
            return
        parsed = urlsplit(self.path)
        if not parsed.hostname:
            self.send_error(400, "Absolute proxy URI required")
            return

        scheme = (parsed.scheme or "http").lower()
        port = parsed.port or (443 if scheme == "https" else 80)
        target_path = parsed.path or "/"
        if parsed.query:
            target_path = f"{target_path}?{parsed.query}"

        req_headers: dict[str, str] = {}
        for k, v in self.headers.items():
            if k.lower() not in _HOP_BY_HOP:
                req_headers[k] = v
        req_headers["Connection"] = "close"

        content_len = int(self.headers.get("Content-Length", "0") or "0")
        body = self.rfile.read(content_len) if content_len > 0 else None

        conn_cls = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
        conn = conn_cls(parsed.hostname, port, timeout=30.0)
        try:
            conn.request(self.command, target_path, body=body, headers=req_headers)
            resp = conn.getresponse()
            self.send_response(resp.status, resp.reason)
            has_length = False
            for k, v in resp.getheaders():
                kl = k.lower()
                if kl in _HOP_BY_HOP:
                    continue
                if kl == "content-length":
                    has_length = True
                self.send_header(k, v)
            self.send_header("Connection", "close")
            self.end_headers()

            if self.command != "HEAD":
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                self.wfile.flush()
            self.close_connection = True
            _ = has_length
        except Exception as exc:
            try:
                self.send_error(502, f"Proxy error: {exc}")
            except OSError:
                pass
        finally:
            conn.close()

    def do_GET(self) -> None:  # noqa: N802
        self._handle_http()

    def do_HEAD(self) -> None:  # noqa: N802
        self._handle_http()

    def do_POST(self) -> None:  # noqa: N802
        self._handle_http()


class _ThreadedTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True


class LocalHttpProxy:
    """Context-managed localhost HTTP/HTTPS proxy bound to an ephemeral port."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 0,
        allowed_clients: set[str] | None = None,
    ) -> None:
        self.host = host
        self._requested_port = port
        self._allowed_clients = allowed_clients
        self._server: _ThreadedTCPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        if self._server is None:
            raise RuntimeError("Proxy is not running.")
        return int(self._server.server_address[1])

    def start(self) -> int:
        self._server = _ThreadedTCPServer((self.host, self._requested_port), _ProxyHandler)
        self._server.allowed_clients = self._allowed_clients  # type: ignore[attr-defined]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self.port

    def stop(self) -> None:
        if self._server is not None:
            try:
                self._server.shutdown()
                self._server.server_close()
            except OSError:
                pass
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def __enter__(self) -> "LocalHttpProxy":
        self.start()
        return self

    def __exit__(self, *_exc) -> None:
        self.stop()
