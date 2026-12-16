"""Unit tests for LocalHttpProxy (HTTP GET + CONNECT tunneling) and SSH -R APK tunneling."""

from __future__ import annotations

import http.client
import io
import socket
import socketserver
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from nuralink.core.local_proxy import LocalHttpProxy  # noqa: E402
from nuralink.core.models import ConnectionProfile  # noqa: E402
from nuralink.core.remote_bridge import RemoteBridge  # noqa: E402
from nuralink.core.ssh_client import SSHClient  # noqa: E402


class _DummyUpstreamHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return

    def do_GET(self) -> None:  # noqa: N802
        body = b"APKINDEX-OK"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class _DummyPopen:
    """Minimal Popen double capturing the ssh argv for reverse_forward verification."""

    def __init__(self, cmd, **kwargs) -> None:
        self.cmd = list(cmd)
        self.stdin = io.StringIO()
        self.stdout = io.StringIO("OK: upgraded 2 packages\n")
        self.stderr = io.StringIO("")
        self._done = True

    def poll(self):
        return 0

    def wait(self, timeout=None):
        return 0

    def terminate(self):
        pass


class TestLocalHttpProxy(unittest.TestCase):
    def test_http_get_through_proxy(self) -> None:
        upstream = socketserver.TCPServer(("127.0.0.1", 0), _DummyUpstreamHandler)
        up_port = upstream.server_address[1]
        t = threading.Thread(target=upstream.serve_forever, daemon=True)
        t.start()
        try:
            with LocalHttpProxy() as proxy:
                conn = http.client.HTTPConnection("127.0.0.1", proxy.port, timeout=5)
                conn.request("GET", f"http://127.0.0.1:{up_port}/main/aarch64/APKINDEX.tar.gz")
                resp = conn.getresponse()
                data = resp.read()
                conn.close()
                self.assertEqual(resp.status, 200)
                self.assertEqual(data, b"APKINDEX-OK")
        finally:
            upstream.shutdown()
            upstream.server_close()

    def test_connect_tunnel_through_proxy(self) -> None:
        # Echo server on localhost
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        echo_port = srv.getsockname()[1]

        def _echo() -> None:
            cli, _ = srv.accept()
            data = cli.recv(1024)
            cli.sendall(b"ECHO:" + data)
            cli.close()

        t = threading.Thread(target=_echo, daemon=True)
        t.start()
        try:
            with LocalHttpProxy() as proxy:
                s = socket.create_connection(("127.0.0.1", proxy.port), timeout=5)
                s.sendall(f"CONNECT 127.0.0.1:{echo_port} HTTP/1.1\r\nHost: 127.0.0.1:{echo_port}\r\n\r\n".encode())
                hdr = s.recv(1024)
                self.assertIn(b"200 Connection Established", hdr)
                s.sendall(b"ping")
                reply = s.recv(1024)
                s.close()
                self.assertEqual(reply, b"ECHO:ping")
        finally:
            srv.close()

    def test_apk_upgrade_uses_reverse_forward_and_proxy_env(self) -> None:
        captured: list[list[str]] = []

        def _popen(cmd, **kwargs):
            p = _DummyPopen(cmd, **kwargs)
            captured.append(p.cmd)
            return p

        prof = ConnectionProfile(id="usb", name="USB", host="172.16.42.1", user="user")
        ssh = SSHClient(prof, popen_factory=_popen)
        bridge = RemoteBridge(ssh)
        lines: list[str] = []

        rc = bridge.apk_upgrade_packages_streaming(
            "secret-pw",
            ["postmarketos-base"],
            on_line=lambda ln, _err: lines.append(ln),
            use_laptop_net=True,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(len(captured), 1)
        cmd = captured[0]
        self.assertNotIn("-R", cmd)
        self.assertIn("http_proxy=http://", cmd[-1])
        self.assertIn("https_proxy=http://", cmd[-1])
        self.assertIn("apk add --upgrade postmarketos-base", cmd[-1])


if __name__ == "__main__":
    unittest.main()
