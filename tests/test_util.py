"""Unit tests for the shared helpers."""

from __future__ import annotations

import json
import socket
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from tb import util


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        body = b"hello"
        if self.path == "/json":
            body = json.dumps({"ok": True}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        return


class HttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), _Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_http_get(self):
        status, body = util.http_get("127.0.0.1", self.port, "/")
        self.assertEqual(status, 200)
        self.assertEqual(body, "hello")

    def test_http_json(self):
        status, data = util.http_json("127.0.0.1", self.port, "/json")
        self.assertEqual(status, 200)
        self.assertEqual(data, {"ok": True})

    def test_dead_port(self):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        self.assertFalse(util.port_open("127.0.0.1", port, timeout=0.2))
        status, _body = util.http_get("127.0.0.1", port, "/", timeout=0.2)
        self.assertEqual(status, 0)


class HelperTests(unittest.TestCase):
    def test_ip_version(self):
        self.assertEqual(util.ip_version("192.0.2.1"), 4)
        self.assertEqual(util.ip_version("2001:db8::1"), 6)
        self.assertEqual(util.ip_version("[2001:db8::1]"), 6)
        self.assertIsNone(util.ip_version("example.com"))
        self.assertIsNone(util.ip_version(""))

    def test_rand_hex(self):
        self.assertEqual(len(util.rand_hex(8)), 16)
        self.assertNotEqual(util.rand_hex(8), util.rand_hex(8))

    def test_write_and_read_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.json"
            util.write_json(path, {"a": 1})
            self.assertEqual(util.read_json(path), {"a": 1})
            self.assertEqual(util.read_json(path.parent / "missing.json"), {})

    def test_write_text_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.txt"
            util.write_text(path, "data", 0o600)
            self.assertEqual(path.read_text(encoding="utf-8"), "data")

    def test_tail(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "log.txt"
            util.write_text(path, "a\nb\nc\n", 0o600)
            self.assertEqual(util.tail(path, 2), "b\nc")
            self.assertEqual(util.tail(Path(tmp) / "none.txt", 2), "")

    def test_run_missing_command(self):
        result = util.run(["definitely-not-a-real-command-1234"])
        self.assertEqual(result.returncode, 127)

    def test_run_exit_code(self):
        result = util.run(["sh", "-c", "exit 3"])
        self.assertEqual(result.returncode, 3)


if __name__ == "__main__":
    unittest.main()
