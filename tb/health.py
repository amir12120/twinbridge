"""Small authenticated health endpoint used between the two entry nodes."""

from __future__ import annotations

import hmac
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from tb import __version__
from tb import config as config_mod
from tb import gate, util


class _Handler(BaseHTTPRequestHandler):
    server_version = "TwinBridge"
    protocol_version = "HTTP/1.0"

    def do_GET(self):  # noqa: N802 - required name
        cfg = self.server.cfg
        path = self.path.split("?", 1)[0]
        if path != "/health":
            self.send_response(404)
            self.end_headers()
            return
        token = self.headers.get("X-TB-Token", "")
        expected = cfg.get("health_token", "")
        if not token or not expected or not hmac.compare_digest(token, expected):
            self.send_response(401)
            self.end_headers()
            return
        body = json.dumps(self.server.snapshot(), separators=(",", ":")).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):  # noqa: A003 - required name
        return


def snapshot(cfg):
    ok, own = gate.own_snapshot(cfg)
    ports = []
    for slot in config_mod.slots(cfg.get("ports", [])):
        if slot["proto"] != "tcp":
            continue
        key = (slot["public"], "tcp")
        tcp_up = bool(own.get(key, {}).get("up"))
        udp_up = bool(own.get((slot["public"], "udp"), {}).get("up"))
        ports.append(
            {
                "public": slot["public"],
                "index": slot["index"],
                "tcp": tcp_up,
                "udp": udp_up,
            }
        )
    return {
        "node": int(cfg.get("node_id", 1)),
        "version": __version__,
        "relay": ok,
        "ports": ports,
        "ts": util.now(),
    }


def start(cfg):
    """Start the health listener in a background thread. Returns the server."""
    port = config_mod.health_port(cfg)
    bind = cfg.get("health_bind") or ("::" if cfg.get("family") == "6" else "0.0.0.0")
    try:
        server = ThreadingHTTPServer((bind, port), _Handler)
    except OSError as exc:
        util.error("health listener failed on %s:%d (%s)" % (bind, port, exc))
        return None
    server.cfg = cfg
    server.daemon_threads = True
    server.snapshot = lambda: snapshot(cfg)
    thread = threading.Thread(target=server.serve_forever, name="tb-health", daemon=True)
    thread.start()
    util.log("health endpoint on %s:%d" % (bind, port))
    return server
