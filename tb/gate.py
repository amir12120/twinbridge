"""Kernel-level weighted gate: health probes, decisions and nftables rules."""

from __future__ import annotations

import time

from tb import config as config_mod
from tb import render, tune, util


class Stability:
    """Debounce raw probes so one lost packet does not move traffic."""

    def __init__(self, max_failures=3, recover_successes=2):
        self.max_failures = max(1, int(max_failures))
        self.recover_successes = max(1, int(recover_successes))
        self.state = {}

    def update(self, key, up):
        item = self.state.setdefault(key, {"up": True, "fail": 0, "ok": 0})
        if up:
            item["fail"] = 0
            item["ok"] += 1
            if item["ok"] >= self.recover_successes:
                item["up"] = True
        else:
            item["ok"] = 0
            item["fail"] += 1
            if item["fail"] >= self.max_failures:
                item["up"] = False
        return item["up"]

    def is_up(self, key):
        return self.state.get(key, {}).get("up", True)

    def as_dict(self):
        return {("%d/%s" % key): dict(value) for key, value in self.state.items()}


def own_snapshot(cfg):
    """Read the local frps API and return (ok, {(public, proto): {up, index}})."""
    credential = ("twinbridge", cfg.get("api_password", ""))
    online = set()
    reachable = False
    for proto in ("tcp", "udp"):
        status, data = util.http_json(
            "127.0.0.1",
            config_mod.api_port(cfg),
            "/api/proxy/" + proto,
            timeout=1.5,
            auth=credential,
        )
        if status == 200 and isinstance(data, dict):
            reachable = True
            for item in data.get("proxies", []):
                if str(item.get("status", "")).lower() == "online":
                    online.add(str(item.get("name", "")))
    result = {}
    for slot in config_mod.slots(cfg.get("ports", [])):
        name = config_mod.proxy_name(slot["public"], slot["proto"], cfg.get("node_id", 1))
        result[(slot["public"], slot["proto"])] = {
            "up": name in online,
            "index": slot["index"],
        }
    return reachable, result


def peer_snapshot(cfg, timeout=2.0):
    """Ask the peer entry node for its per-port tunnel status."""
    peer_cfg = cfg.get("peer") or {}
    candidates = []
    for value in (peer_cfg.get("addr", ""), peer_cfg.get("addr4", ""), peer_cfg.get("addr6", "")):
        if value and value not in candidates:
            candidates.append(value)
    if not candidates:
        return False, {}
    status = 0
    data = None
    for addr in candidates:
        status, data = util.http_json(
            addr,
            config_mod.health_port(cfg),
            "/health",
            timeout=timeout,
            headers={"X-TB-Token": cfg.get("health_token", "")},
        )
        if status == 200 and isinstance(data, dict):
            break
    if status != 200 or not isinstance(data, dict):
        return False, {}
    result = {}
    for item in data.get("ports", []):
        try:
            public = int(item["public"])
            index = int(item.get("index", 0))
        except (KeyError, TypeError, ValueError):
            continue
        result[(public, "tcp")] = {"up": bool(item.get("tcp")), "index": index}
        result[(public, "udp")] = {"up": bool(item.get("udp")), "index": index + 1}
    return True, result


def decide(cfg, own, peer, stability, percent=None):
    """Combine both paths into one decision per slot."""
    if percent is None:
        percent = config_mod.split_percent(cfg)
    node_id = int(cfg.get("node_id", 1))
    peer_node = config_mod.peer_id(node_id)
    has_peer = bool((cfg.get("peer") or {}).get("addr"))
    out = {}
    for slot in config_mod.slots(cfg.get("ports", [])):
        key = (slot["public"], slot["proto"])
        own_up = stability.update(("own",) + key, bool(own.get(key, {}).get("up")))
        if has_peer:
            peer_up = stability.update(("peer",) + key, bool(peer.get(key, {}).get("up")))
        else:
            peer_up = False
        peer_index = peer.get(key, {}).get("index", slot["index"])
        out[key] = {
            "own": own_up,
            "peer": peer_up,
            "percent": int(percent),
            "own_port": config_mod.tunnel_port(node_id, slot["index"]),
            "peer_port": config_mod.tunnel_port(peer_node, peer_index),
        }
    return out


def local_addrs():
    """Local IPv4 and IPv6 addresses used as the own-path DNAT target."""
    return {4: util.route_source("4"), 6: util.route_source("6")}


_MTU_CACHE = {"ts": 0.0, "value": 0}


def local_mss():
    """Safe IPv4 MSS for the entry interface. Cached for one minute."""
    now = time.time()
    if _MTU_CACHE["value"] and now - _MTU_CACHE["ts"] < 60:
        return _MTU_CACHE["value"]
    iface = tune.default_iface()
    mtu = tune.iface_mtu(iface) if iface else 0
    value = max(536, min(1460, (mtu or 1500) - 40))
    _MTU_CACHE.update({"ts": now, "value": value})
    return value


def ruleset(cfg, decisions, mss=True, own_addrs=None, mss_value=None):
    return render.gate_ruleset(
        cfg, decisions, mss=mss, own_addrs=own_addrs, mss_value=mss_value
    )


def apply(cfg, decisions, dry_run=False, own_addrs=None, mss_value=None):
    """Load the ruleset with nft. Returns (ok, message).

    The MSS clamp needs kernel conntrack support. Some kernels and
    containers reject it, so the core rules are applied again without it.
    """
    addrs = local_addrs() if own_addrs is None else own_addrs
    size = local_mss() if mss_value is None else int(mss_value)
    message = ""
    for use_mss in (True, False):
        text = ruleset(cfg, decisions, mss=use_mss, own_addrs=addrs, mss_value=size)
        path = util.RUN / "gate.nft"
        util.write_text(path, text, 0o600)
        if dry_run:
            result = util.run(["nft", "-c", "-f", str(path)], timeout=20)
            if result.returncode == 0:
                return True, "check passed"
            message = (result.stderr or "").strip()
            continue
        util.run(["nft", "add", "table", "inet", "twinbridge"], timeout=10)
        result = util.run(["nft", "-f", str(path)], timeout=20)
        if result.returncode == 0:
            if not use_mss:
                return True, "applied without the MSS clamp (kernel refused it)"
            return True, "applied"
        message = (result.stderr or result.stdout or "").strip()
        if not use_mss:
            break
    return False, message


def flush_conntrack(cfg):
    """Drop UDP flows that point at a path that just changed state."""
    conntrack = util.which("conntrack")
    if not conntrack:
        return
    for slot in config_mod.slots(cfg.get("ports", [])):
        if slot["proto"] != "udp":
            continue
        util.run(
            [conntrack, "-D", "-p", "udp", "--dport", str(slot["public"])],
            timeout=5,
        )


def remove_table():
    util.run(["nft", "delete", "table", "inet", "twinbridge"], timeout=10)


def wait_for_apply(cfg, decisions, attempts=3):
    for attempt in range(attempts):
        ok, message = apply(cfg, decisions)
        if ok:
            return True, message
        util.warn("gate apply failed (attempt %d): %s" % (attempt + 1, message))
        time.sleep(1)
    return False, "gate apply failed"
