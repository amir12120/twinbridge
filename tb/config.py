"""Configuration model, port parsing, tunnel port math and join strings."""

from __future__ import annotations

import base64
import json
from pathlib import Path

from tb import __version__, util

PORTS_BASE = {1: 20000, 2: 21000}
PORT_BAND = 1000
MAX_PORTS = 400
DEFAULT_TUNNEL_PORT = 7100
HEALTH_PORT = 7099
FRPS_API_PORT = 7500
FRPC_API_PORT = 7400
PROTOCOLS = ("tcp", "kcp", "quic", "websocket", "wss")
FAMILIES = ("4", "6", "auto")
ROLES = ("entry", "relay")
JOIN_PREFIX = "tb://"


class ConfigError(Exception):
    pass


def defaults():
    return {
        "version": 1,
        "role": None,
        "node_id": 1,
        "advertise": "",
        "advertise6": "",
        "api_port": 0,
        "health_port": 0,
        "bind_addr": "",
        "tunnel_port": DEFAULT_TUNNEL_PORT,
        "protocol": "tcp",
        "family": "auto",
        "ports": [],
        "split": {"self_percent": 60},
        "failover": {"interval": 3, "max_failures": 3, "recover_successes": 2},
        "peer": {"addr": "", "addr4": "", "addr6": "", "port": DEFAULT_TUNNEL_PORT},
        "health_bind": "",
        "nodes": [],
        "token": "",
        "health_token": "",
        "api_password": "",
        "udp_packet_size": 1400,
        "tuning": {
            "enabled": True,
            "bbr": True,
            "mtu_auto": True,
            "interval_min": 60,
            "probe_target": "",
            "mtu_min": 1280,
            "mtu_max": 1500,
        },
        "created_at": "",
        "updated_at": "",
    }


def _merge(base, extra):
    out = dict(base)
    for key, value in (extra or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            merged = dict(out[key])
            merged.update(value)
            out[key] = merged
        else:
            out[key] = value
    return out


def load(path=None):
    path = Path(path) if path else util.CONFIG_FILE
    data = util.read_json(path, {})
    if not data:
        return defaults()
    return _merge(defaults(), data)


def save(cfg, path=None):
    path = Path(path) if path else util.CONFIG_FILE
    cfg = dict(cfg)
    cfg["updated_at"] = util.now()
    if not cfg.get("created_at"):
        cfg["created_at"] = cfg["updated_at"]
    util.ensure_dirs()
    util.write_json(path, cfg, 0o600)
    return cfg


def _port_number(value, label):
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        raise ConfigError("%s is not a number: %r" % (label, value))
    if number < 1 or number > 65535:
        raise ConfigError("%s is out of range 1-65535: %d" % (label, number))
    return number


def parse_ports(text):
    """Parse '443, 8443, 2053:12053' into public/local pairs."""
    if isinstance(text, (list, tuple)):
        chunks = [str(item) for item in text]
    else:
        chunks = str(text or "").replace(" ", "").replace("\n", "").split(",")
    ports = []
    seen = set()
    for chunk in chunks:
        if not chunk:
            continue
        if ":" in chunk:
            public_text, local_text = chunk.split(":", 1)
        else:
            public_text = local_text = chunk
        public = _port_number(public_text, "public port")
        local = _port_number(local_text, "local port")
        if public in seen:
            raise ConfigError("port %d is listed twice" % public)
        seen.add(public)
        ports.append({"public": public, "local": local})
    if not ports:
        raise ConfigError("Give at least one port, for example: 443,8443")
    if len(ports) > MAX_PORTS:
        raise ConfigError("Too many ports. The limit is %d." % MAX_PORTS)
    ports.sort(key=lambda item: item["public"])
    return ports


def format_ports(ports):
    parts = []
    for item in ports:
        if int(item["local"]) == int(item["public"]):
            parts.append(str(item["public"]))
        else:
            parts.append("%d:%d" % (item["public"], item["local"]))
    return ",".join(parts)


def slots(ports):
    """One TCP and one UDP tunnel slot per public port."""
    out = []
    for position, item in enumerate(ports):
        out.append(
            {
                "public": int(item["public"]),
                "local": int(item["local"]),
                "proto": "tcp",
                "index": 2 * position,
            }
        )
        out.append(
            {
                "public": int(item["public"]),
                "local": int(item["local"]),
                "proto": "udp",
                "index": 2 * position + 1,
            }
        )
    return out


def proxy_name(public, proto, node_id):
    return "tb-%d-%s-n%d" % (int(public), proto, int(node_id))


def set_peer(cfg, addr=None, addr6=None, port=None):
    """Store the peer entry address (IPv4 and/or IPv6)."""
    cfg = dict(cfg)
    peer = dict(cfg.get("peer") or {})
    if addr is not None:
        value = str(addr).strip().strip("[]")
        version = util.ip_version(value)
        if value and version is None:
            raise ConfigError("peer address is not a valid IP address: %s" % value)
        peer["addr"] = value
        peer["addr4"] = value if version == 4 else ""
        peer["addr6"] = value if version == 6 else ""
    if addr6 is not None:
        value = str(addr6).strip().strip("[]")
        if value and util.ip_version(value) != 6:
            raise ConfigError("peer IPv6 address is not valid: %s" % value)
        peer["addr6"] = value
        if not peer.get("addr"):
            peer["addr"] = value
    if port:
        peer["port"] = int(port)
    cfg["peer"] = peer
    return cfg


def tunnel_port(node_id, index):
    node_id = int(node_id)
    if node_id not in PORTS_BASE:
        raise ConfigError("node id must be 1 or 2")
    return PORTS_BASE[node_id] + int(index)


def peer_id(node_id):
    return 2 if int(node_id) == 1 else 1


def api_port(cfg):
    try:
        value = int(cfg.get("api_port") or 0)
    except (TypeError, ValueError):
        value = 0
    return value or FRPS_API_PORT


def health_port(cfg):
    try:
        value = int(cfg.get("health_port") or 0)
    except (TypeError, ValueError):
        value = 0
    return value or HEALTH_PORT


def peer_base(node_id):
    return PORTS_BASE[peer_id(node_id)]


def validate(cfg):
    """Return a list of human-readable problems."""
    problems = []
    role = cfg.get("role")
    if role not in ROLES:
        problems.append("role must be entry or relay")
    if int(cfg.get("node_id", 0)) not in (1, 2):
        problems.append("node id must be 1 or 2")
    port = int(cfg.get("tunnel_port", 0))
    if port < 1 or port > 65535:
        problems.append("tunnel port is out of range")
    if cfg.get("protocol") not in PROTOCOLS:
        problems.append("protocol must be one of %s" % ", ".join(PROTOCOLS))
    if cfg.get("family") not in FAMILIES:
        problems.append("family must be 4, 6 or auto")
    try:
        ports = cfg.get("ports") or []
        if not ports:
            problems.append("no ports configured")
        if len(ports) > MAX_PORTS:
            problems.append("too many ports")
        public_values = [int(item["public"]) for item in ports]
        if len(set(public_values)) != len(public_values):
            problems.append("duplicate public ports")
        hidden = set([port, health_port(cfg), api_port(cfg)])
        low = PORTS_BASE[1]
        high = PORTS_BASE[2] + PORT_BAND - 1
        for value in public_values:
            if value in hidden:
                problems.append("port %d is used by TwinBridge itself" % value)
            if low <= value <= high:
                problems.append(
                    "port %d is inside the internal tunnel range %d-%d" % (value, low, high)
                )
    except (TypeError, ValueError, KeyError):
        problems.append("ports are malformed")
    percent = int(cfg.get("split", {}).get("self_percent", 0))
    if percent < 0 or percent > 100:
        problems.append("split percentage must be 0-100")
    return problems


def make_join(cfg, advertise="", cert_text="", advertise6=None):
    if not cert_text:
        cert_text = util.read_text(util.TLS_DIR / "server.crt")
    if not cert_text:
        raise ConfigError("the TLS certificate is missing. Run setup again.")
    if advertise6 is None:
        advertise6 = cfg.get("advertise6", "")
    addr4 = advertise or cfg.get("advertise", "")
    node_id = int(cfg["node_id"])
    if not addr4 and not advertise6:
        raise ConfigError("no public address is known for this node")
    payload = {
        "v": 1,
        "kind": "twinbridge",
        "node": node_id,
        "addr": addr4 or advertise6,
        "addr4": addr4,
        "addr6": advertise6,
        "port": int(cfg["tunnel_port"]),
        "protocol": cfg.get("protocol", "tcp"),
        "family": cfg.get("family", "auto"),
        "token": cfg["token"],
        "cert": cert_text,
        "ports": [int(item["public"]) for item in cfg.get("ports", [])],
        "udp_packet_size": int(cfg.get("udp_packet_size", 1400)),
        "built": __version__,
        "created": util.now(),
    }
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return JOIN_PREFIX + base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def read_join(text):
    raw = str(text or "").strip()
    if raw.startswith(JOIN_PREFIX):
        raw = raw[len(JOIN_PREFIX) :]
    raw = raw.strip().strip("\"'")
    if not raw:
        raise ConfigError("the join string is empty")
    padding = "=" * (-len(raw) % 4)
    try:
        data = json.loads(base64.urlsafe_b64decode(raw + padding).decode("utf-8"))
    except (ValueError, TypeError):
        raise ConfigError("the join string is not valid. Copy it again from the entry server.")
    if data.get("kind") != "twinbridge" or int(data.get("v", 0)) != 1:
        raise ConfigError("the join string has an unknown format")
    if int(data.get("node", 0)) not in (1, 2):
        raise ConfigError("the join string has an unknown node id")
    if not (data.get("addr4") or data.get("addr6") or data.get("addr")):
        raise ConfigError("the join string has no server address")
    if not data.get("token") or not data.get("cert"):
        raise ConfigError("the join string is incomplete")
    if not data.get("ports"):
        raise ConfigError("the join string has no ports")
    return data


def node_addr(node):
    """Return the address of an entry node for its selected address family."""
    raw = str(node.get("family") or "")
    chosen = raw in ("4", "6")
    family = raw if chosen else "4"
    addr = node.get("addr4") if family == "4" else node.get("addr6")
    if not addr and not chosen:
        guessed = str(util.ip_version(node.get("addr") or "") or "")
        if guessed in ("4", "6"):
            family = guessed
            addr = node.get("addr")
    if not addr:
        raise ConfigError(
            "entry node %s has no IPv%s address. Join it again with that address."
            % (node.get("id", "?"), family)
        )
    return addr


def set_node_family(cfg, node_id, family):
    family = str(family)
    if family not in ("4", "6"):
        raise ConfigError("the address family must be 4 or 6")
    node = node_by_id(cfg, node_id)
    if not node:
        raise ConfigError("node %s is not configured" % node_id)
    addr = node.get("addr4") if family == "4" else node.get("addr6")
    if not addr:
        raise ConfigError("node %s has no IPv%s address in its join string" % (node_id, family))
    node["family"] = family
    node["addr"] = addr
    return cfg


def add_node(cfg, join_data, local_ports=None, family=None):
    """Merge a join string into the relay configuration."""
    node_id = int(join_data["node"])
    ports = parse_ports(local_ports) if local_ports else [
        {"public": int(value), "local": int(value)} for value in join_data["ports"]
    ]
    public_values = sorted(int(value) for value in join_data["ports"])
    if sorted(item["public"] for item in ports) != public_values:
        raise ConfigError(
            "the relay ports must match the entry ports: %s"
            % ",".join(str(value) for value in public_values)
        )
    cert_path = util.TLS_DIR / ("node-%d.pem" % node_id)
    util.write_text(cert_path, join_data["cert"], 0o600)
    addr4 = str(join_data.get("addr4") or "")
    addr6 = str(join_data.get("addr6") or "")
    if not addr4 and not addr6:
        raise ConfigError("the join string has no server address")
    if family is None:
        # Node 2 uses IPv6 by default when it has a public IPv6 address.
        family = "6" if (node_id == 2 and addr6) else ("4" if addr4 else "6")
    family = str(family)
    if family not in ("4", "6"):
        raise ConfigError("the address family must be 4 or 6")
    if not (addr4 if family == "4" else addr6):
        raise ConfigError("the entry node has no IPv%s address" % family)
    node = {
        "id": node_id,
        "addr": join_data.get("addr") or (addr4 or addr6),
        "addr4": addr4,
        "addr6": addr6,
        "family": family,
        "port": int(join_data["port"]),
        "protocol": join_data.get("protocol", "tcp"),
        "entry_family": join_data.get("family", "auto"),
        "token": join_data["token"],
        "cert": str(cert_path),
        "udp_packet_size": int(join_data.get("udp_packet_size", 1400)),
        "ports": public_values,
        "joined_at": util.now(),
    }
    others = [item for item in cfg.get("nodes", []) if int(item["id"]) != node_id]
    others.append(node)
    others.sort(key=lambda item: int(item["id"]))
    cfg["nodes"] = others
    cfg["ports"] = ports
    return cfg


def node_by_id(cfg, node_id):
    for item in cfg.get("nodes", []):
        if int(item["id"]) == int(node_id):
            return item
    return None


def entry_ports(cfg):
    return cfg.get("ports") or []


def split_percent(cfg):
    try:
        value = int(cfg.get("split", {}).get("self_percent", 60))
    except (TypeError, ValueError):
        value = 60
    return max(0, min(100, value))
