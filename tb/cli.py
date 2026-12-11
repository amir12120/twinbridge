"""Command line interface. `amir` with no arguments opens the interactive menu."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from tb import __version__
from tb import config as config_mod
from tb import gate, render, service, tlsgen, tune, util

REPO = "amir12120/twinbridge"
API = "https://api.github.com/repos/" + REPO
PORT_NOTE = "TCP and UDP are tunneled for every port."


# ------------------------------------------------------------------ input
def ask(text, default=""):
    suffix = " [%s]" % default if default else ""
    try:
        value = input("%s%s: " % (text, suffix)).strip()
    except EOFError:
        print()
        util.die(
            "No input is available. Open a terminal, or use the command options. "
            "See: sudo amir setup --help"
        )
    except KeyboardInterrupt:
        print()
        raise SystemExit(1)
    return value or default


def ask_int(text, default):
    while True:
        raw = ask(text, str(default))
        try:
            return int(raw)
        except ValueError:
            print("  Please enter a number.")


def ask_choice(text, choices, default):
    while True:
        raw = ask("%s (%s)" % (text, "/".join(choices)), default).lower()
        if raw in choices:
            return raw
        print("  Choose one of: %s" % ", ".join(choices))


def ask_bool(text, default=True):
    raw = ask("%s (y/n)" % text, "y" if default else "n").lower()
    return raw.startswith("y")


# ---------------------------------------------------------------- helpers
def detect_addr(family="4"):
    flag = "-6" if str(family) == "6" else "-4"
    target = "2606:4700:4700::1111" if flag == "-6" else "1.1.1.1"
    result = util.run(["ip", flag, "route", "get", target], timeout=5)
    match = re.search(r"src (\S+)", result.stdout or "")
    return match.group(1) if match else ""


def load_cfg(required=True):
    cfg = config_mod.load()
    if required and not cfg.get("role"):
        util.die("TwinBridge is not configured yet. Run: sudo amir setup")
    return cfg


def reload(cfg, restart=True, quiet=False):
    problems = config_mod.validate(cfg)
    if problems:
        util.die("configuration problem: %s" % "; ".join(problems))
    config_mod.save(cfg)
    if cfg.get("role") == "entry":
        render.write_entry(cfg)
    elif cfg.get("role") == "relay":
        render.write_relay(cfg)
    if restart and service.available():
        service.restart()
        if not quiet:
            print("Service restarted.")
    return cfg


def header(cfg):
    role = cfg.get("role") or "not configured"
    if role == "entry":
        peer = (cfg.get("peer") or {}).get("addr") or "none"
        detail = "entry node %s | tunnel %s/%s | split %s%% / peer %s" % (
            cfg.get("node_id"),
            cfg.get("protocol"),
            cfg.get("tunnel_port"),
            config_mod.split_percent(cfg),
            peer,
        )
    elif role == "relay":
        detail = "relay (panel side) | %d entry node(s)" % len(cfg.get("nodes", []))
    else:
        detail = "run setup first"
    print("=" * 68)
    print(" TwinBridge %s - dual path reverse tunnel for frp" % __version__)
    print(" %s" % detail)
    print(" ports: %s" % (config_mod.format_ports(cfg.get("ports", [])) or "-"))
    print("=" * 68)


def _hostport(addr, port):
    text = str(addr)
    if ":" in text and not text.startswith("["):
        return "[%s]:%d" % (text, int(port))
    return "%s:%d" % (text, int(port))


def _node_summary(data):
    return "node %d at %s (%s, ipv%s)" % (
        int(data["node"]),
        _hostport(data.get("addr") or data.get("addr4") or data.get("addr6"), data["port"]),
        data.get("protocol", "tcp"),
        data.get("family", "auto"),
    )


def _write_join_file(text):
    try:
        util.write_text(util.ETC / "join.txt", text + "\n", 0o600)
    except OSError:
        pass


# ------------------------------------------------------------------ setup
def _setup_entry(cfg, args, interactive):
    cfg["role"] = "entry"
    node_id = args.node_id
    if not node_id:
        node_id = ask_int("Node id (1 or 2)", int(cfg.get("node_id", 1))) if interactive else int(cfg.get("node_id", 1))
    if int(node_id) not in (1, 2):
        util.die("Node id must be 1 or 2.")
    cfg["node_id"] = int(node_id)
    if args.tunnel_port:
        cfg["tunnel_port"] = int(args.tunnel_port)
    elif interactive:
        cfg["tunnel_port"] = ask_int("Tunnel port (frps control port)", int(cfg.get("tunnel_port", 7100)))
    if args.protocol:
        cfg["protocol"] = args.protocol
    elif interactive:
        cfg["protocol"] = ask_choice("Tunnel protocol", config_mod.PROTOCOLS, cfg.get("protocol", "tcp"))
    if args.family:
        cfg["family"] = str(args.family)
    elif interactive:
        cfg["family"] = ask_choice("Address family", config_mod.FAMILIES, cfg.get("family", "auto"))

    ports_text = args.ports
    if not ports_text and interactive:
        default_ports = config_mod.format_ports(cfg.get("ports", []))
        ports_text = ask("Public ports to tunnel, comma separated (443,8443)", default_ports)
    if not ports_text:
        util.die("Give the ports to tunnel with --ports, for example: --ports 443,8443")
    try:
        cfg["ports"] = config_mod.parse_ports(ports_text)
    except config_mod.ConfigError as exc:
        util.die(str(exc))

    peer = args.peer
    if peer is None and interactive:
        peer = ask("Peer entry IP (the other Iran server, empty to skip)", (cfg.get("peer") or {}).get("addr", ""))
    if peer is not None:
        cfg = config_mod.set_peer(cfg, addr=peer, addr6=args.peer6)
    elif args.peer6:
        cfg = config_mod.set_peer(cfg, addr6=args.peer6)

    cfg["bind_addr"] = args.bind_addr or cfg.get("bind_addr", "")
    advertise = args.advertise or cfg.get("advertise", "")
    if not advertise:
        advertise = detect_addr("4")
        if interactive and advertise:
            advertise = ask("Public IPv4 address of this server (empty to skip)", advertise)
    advertise6 = args.advertise6 or cfg.get("advertise6", "")
    if not advertise6:
        detected6 = detect_addr("6")
        if interactive:
            advertise6 = ask("Public IPv6 address of this server (empty to skip)", detected6)
        else:
            advertise6 = detected6
    if not advertise and not advertise6:
        util.die("I cannot detect a public address. Add --advertise <IPv4> or --advertise6 <IPv6>.")
    cfg["advertise"] = advertise
    cfg["advertise6"] = advertise6

    if args.split is not None:
        cfg["split"]["self_percent"] = int(args.split)
    elif interactive:
        cfg["split"]["self_percent"] = ask_int(
            "Share of traffic through this node when both paths are up (%)",
            int(cfg.get("split", {}).get("self_percent", 60)),
        )

    if getattr(args, "api_port", None):
        cfg["api_port"] = int(args.api_port)
    if getattr(args, "health_port", None):
        cfg["health_port"] = int(args.health_port)

    if not cfg.get("token"):
        cfg["token"] = util.rand_hex(24)
    if not cfg.get("health_token"):
        cfg["health_token"] = util.rand_hex(24)
    if not cfg.get("api_password"):
        cfg["api_password"] = util.rand_hex(12)
    try:
        tlsgen.ensure()
    except RuntimeError as exc:
        util.die(str(exc))

    problems = config_mod.validate(cfg)
    if problems:
        util.die("; ".join(problems))
    cfg = config_mod.save(cfg)
    render.write_entry(cfg)
    join_text = config_mod.make_join(cfg, advertise, advertise6=advertise6)
    _write_join_file(join_text)

    peer_addr = (cfg.get("peer") or {}).get("addr", "")
    print("")
    print("Entry node is configured.")
    family_label = "v4+v6" if cfg.get("family") == "auto" else "v%s only" % cfg.get("family")
    print("  tunnel port : %d/%s (public %s)" % (int(cfg["tunnel_port"]), cfg.get("protocol"), family_label))
    print("  addresses   : %s%s" % (advertise or "-", (" and " + advertise6) if advertise6 else ""))
    print("  public ports: %s  (%s)" % (config_mod.format_ports(cfg["ports"]), PORT_NOTE))
    if peer_addr:
        print("  split       : %d%% this node / %d%% peer %s" % (config_mod.split_percent(cfg), 100 - config_mod.split_percent(cfg), peer_addr))
    else:
        print("  split       : single path (no peer yet)")
    print("")
    print("Join string for the foreign server:")
    print(join_text)
    print("")
    print("Run `sudo amir join '<string>'` on the foreign server.")
    if not args.no_service:
        service.install()
    return 0


def _setup_relay(cfg, args, interactive):
    cfg["role"] = "relay"
    if not cfg.get("api_password"):
        cfg["api_password"] = util.rand_hex(12)
    joins = []
    if args.node1:
        joins.append(args.node1)
    if args.node2:
        joins.append(args.node2)
    if interactive:
        if not args.node1:
            text = ask("Join string of entry node 1 (empty to skip)", "")
            if text:
                joins.append(text)
        if not args.node2 and joins:
            text = ask("Join string of entry node 2 (empty to skip)", "")
            if text:
                joins.append(text)
    for text in joins:
        try:
            data = config_mod.read_join(text)
            cfg = config_mod.add_node(cfg, data, args.ports, getattr(args, "family", None))
            node = config_mod.node_by_id(cfg, data["node"])
            print(
                "  added node %d at %s (tunnel ipv%s)"
                % (
                    int(node["id"]),
                    _hostport(config_mod.node_addr(node), node["port"]),
                    node.get("family", "4"),
                )
            )
        except config_mod.ConfigError as exc:
            util.die(str(exc))
    problems = config_mod.validate(cfg) if cfg.get("ports") else []
    if problems:
        util.die("; ".join(problems))
    cfg = config_mod.save(cfg)
    render.write_relay(cfg)
    if cfg.get("nodes"):
        print("")
        print("Relay is configured with %d entry node(s)." % len(cfg["nodes"]))
        print("  panel ports: %s  (%s)" % (config_mod.format_ports(cfg["ports"]), PORT_NOTE))
    else:
        print("")
        print("Relay is configured. Add entry nodes later with:")
        print("  sudo amir join 'tb://...'")
    if not args.no_service:
        service.install()
    return 0


def cmd_setup(args):
    if not args.no_service and not util.is_root():
        util.die("Run setup with sudo.")
    util.ensure_dirs()
    cfg = config_mod.load()
    role = args.role or cfg.get("role")
    interactive = not args.role
    if not role:
        if not sys.stdin.isatty():
            util.die(
                "No terminal for the questions. Add the options, for example: "
                "sudo amir setup --role entry --node-id 1 --ports 443 --advertise 203.0.113.9"
            )
        print("TwinBridge %s setup" % __version__)
        print("Which server is this?")
        print("  1) Entry node (Iran server that users connect to)")
        print("  2) Relay (foreign server that runs the panel and frp clients)")
        while True:
            choice = ask("Select", "1")
            if choice in ("1", "entry"):
                role = "entry"
                break
            if choice in ("2", "relay"):
                role = "relay"
                break
    if role == "entry":
        return _setup_entry(cfg, args, interactive)
    return _setup_relay(cfg, args, interactive)


# ---------------------------------------------------------------- commands
def collect_status(cfg):
    info = {
        "version": __version__,
        "role": cfg.get("role"),
        "node_id": cfg.get("node_id"),
        "service": service.status(),
        "ports": [],
        "nodes": [],
    }
    if cfg.get("role") == "entry":
        info["tunnel"] = {"port": cfg.get("tunnel_port"), "protocol": cfg.get("protocol"), "family": cfg.get("family")}
        info["split"] = config_mod.split_percent(cfg)
        api_ok, own = gate.own_snapshot(cfg)
        peer_ok, peer = gate.peer_snapshot(cfg)
        info["frps_api"] = api_ok
        info["peer"] = {"addr": (cfg.get("peer") or {}).get("addr", ""), "reachable": peer_ok}
        for slot in config_mod.slots(cfg.get("ports", [])):
            key = (slot["public"], slot["proto"])
            info["ports"].append(
                {
                    "public": slot["public"],
                    "proto": slot["proto"],
                    "own": bool(own.get(key, {}).get("up")),
                    "peer": bool(peer.get(key, {}).get("up")) if peer_ok else False,
                }
            )
    else:
        for node in cfg.get("nodes", []):
            status, data = util.http_json(
                "127.0.0.1",
                config_mod.FRPC_API_PORT + int(node["id"]),
                "/api/status",
                timeout=1.5,
                auth=("twinbridge", cfg.get("api_password", "")),
            )
            proxies = 0
            if status == 200 and isinstance(data, dict):
                for proto in ("tcp", "udp"):
                    proxies += len(data.get(proto) or [])
            info["nodes"].append(
                {
                    "id": int(node["id"]),
                    "addr": node["addr"],
                    "port": int(node["port"]),
                    "online": status == 200,
                    "proxies": proxies,
                }
            )
        for slot in config_mod.slots(cfg.get("ports", [])):
            info["ports"].append(
                {
                    "public": slot["public"],
                    "proto": slot["proto"],
                    "local": slot["local"],
                }
            )
    return info


def cmd_status(args):
    cfg = load_cfg()
    info = collect_status(cfg)
    if getattr(args, "json", False):
        print(json.dumps(info, indent=2))
        return 0
    header(cfg)
    svc = info["service"]
    print("service: %s (%s)" % (svc.get("state"), "enabled" if svc.get("enabled") else "disabled"))
    if cfg.get("role") == "entry":
        print("frps api: %s" % ("ok" if info.get("frps_api") else "unreachable"))
        peer = info.get("peer", {})
        print("peer %s: %s" % (peer.get("addr") or "-", "up" if peer.get("reachable") else "down"))
        print("")
        print(" port  proto  own path  peer path  split")
        for item in info["ports"]:
            print(
                " %-5d %-5s %-9s %-10s %d%%"
                % (
                    item["public"],
                    item["proto"],
                    "up" if item["own"] else "down",
                    "up" if item["peer"] else "down",
                    info.get("split", 0),
                )
            )
    else:
        if not info["nodes"]:
            print("No entry nodes yet. Add one with: sudo amir join 'tb://...'")
        for node in info["nodes"]:
            print(
                " node %d %s  client=%s  proxies=%d"
                % (
                    node["id"],
                    _hostport(node["addr"], node["port"]),
                    "online" if node["online"] else "offline",
                    node["proxies"],
                )
            )
    return 0


def cmd_ports(args):
    cfg = load_cfg()
    text = args.ports
    if not text:
        if not sys.stdin.isatty():
            util.die("Give the ports, for example: amir ports 443,8443")
        text = ask("Public ports to tunnel, comma separated (PUB or PUB:LOCAL)", config_mod.format_ports(cfg.get("ports", [])))
    try:
        ports = config_mod.parse_ports(text)
    except config_mod.ConfigError as exc:
        util.die(str(exc))
    cfg["ports"] = ports
    reload(cfg)
    print("Ports set to: %s  (%s)" % (config_mod.format_ports(ports), PORT_NOTE))
    if cfg.get("role") == "relay":
        print("The entry nodes must tunnel the same ports. Run `sudo amir ports '%s'` there too." % config_mod.format_ports(ports))
    return 0


def cmd_split(args):
    cfg = load_cfg()
    if cfg.get("role") != "entry":
        util.die("The split is set on the entry node (Iran server).")
    value = args.percent
    if value is None:
        value = ask_int("Share of traffic through this node (%)", config_mod.split_percent(cfg))
    if int(value) < 0 or int(value) > 100:
        util.die("The percentage must be 0-100.")
    cfg["split"]["self_percent"] = int(value)
    reload(cfg)
    peer = (cfg.get("peer") or {}).get("addr")
    if peer:
        print("Split: %d%% this node / %d%% peer %s" % (int(value), 100 - int(value), peer))
    else:
        print("Split set to %d%%. No peer is configured, so all traffic uses this node." % int(value))
    return 0


def cmd_failover(args):
    cfg = load_cfg()
    if args.interval is not None:
        cfg["failover"]["interval"] = max(1, int(args.interval))
    if args.max_failures is not None:
        cfg["failover"]["max_failures"] = max(1, int(args.max_failures))
    if args.recover is not None:
        cfg["failover"]["recover_successes"] = max(1, int(args.recover))
    if args.interval is None and args.max_failures is None and args.recover is None:
        if not sys.stdin.isatty():
            util.die("Give --interval and --max-failures.")
        cfg["failover"]["interval"] = ask_int("Probe interval (seconds)", int(cfg["failover"].get("interval", 3)))
        cfg["failover"]["max_failures"] = ask_int("Failed probes before a path is marked down", int(cfg["failover"].get("max_failures", 3)))
    reload(cfg)
    worst = int(cfg["failover"]["interval"]) * int(cfg["failover"]["max_failures"])
    print("Failover: probe every %ss, %s failures, worst case %ss (limit 30s)." % (cfg["failover"]["interval"], cfg["failover"]["max_failures"], worst))
    return 0


def cmd_tunnel(args):
    cfg = load_cfg()
    changed = False
    if args.port is not None:
        if int(args.port) < 1 or int(args.port) > 65535:
            util.die("The tunnel port must be 1-65535.")
        cfg["tunnel_port"] = int(args.port)
        changed = True
    if args.protocol:
        if args.protocol not in config_mod.PROTOCOLS:
            util.die("Protocol must be one of: %s" % ", ".join(config_mod.PROTOCOLS))
        cfg["protocol"] = args.protocol
        changed = True
    if args.family:
        if str(args.family) not in config_mod.FAMILIES:
            util.die("Family must be 4, 6 or auto.")
        cfg["family"] = str(args.family)
        changed = True
    if args.bind_addr is not None and cfg.get("role") == "entry":
        cfg["bind_addr"] = args.bind_addr
        changed = True
    if args.advertise is not None and cfg.get("role") == "entry":
        cfg["advertise"] = args.advertise
        changed = True
    if args.peer is not None and cfg.get("role") == "entry":
        try:
            cfg = config_mod.set_peer(cfg, addr=args.peer, addr6=args.peer6)
        except config_mod.ConfigError as exc:
            util.die(str(exc))
        changed = True
    if not changed:
        if not sys.stdin.isatty():
            util.die("Give --port, --protocol, --family or --peer.")
        cfg["tunnel_port"] = ask_int("Tunnel port", int(cfg["tunnel_port"]))
        cfg["protocol"] = ask_choice("Tunnel protocol", config_mod.PROTOCOLS, cfg.get("protocol", "tcp"))
        cfg["family"] = ask_choice("Address family", config_mod.FAMILIES, cfg.get("family", "auto"))
    reload(cfg)
    print("Tunnel: %d/%s (ipv%s)" % (int(cfg["tunnel_port"]), cfg.get("protocol"), cfg.get("family")))
    if cfg.get("role") == "relay":
        print("The entry node must use the same tunnel port. Run `sudo amir tunnel --port %d` there and join again." % int(cfg["tunnel_port"]))
    return 0


def cmd_tune(args):
    cfg = load_cfg()
    tuning = cfg["tuning"]
    if args.disable:
        tuning["enabled"] = False
        reload(cfg)
        print("Hourly tuning is off.")
        return 0
    if args.enable:
        tuning["enabled"] = True
        reload(cfg)
        print("Hourly tuning is on.")
        return 0
    if args.interval is not None:
        tuning["interval_min"] = max(5, int(args.interval))
        reload(cfg)
    if args.bbr is not None:
        tuning["bbr"] = bool(args.bbr)
        reload(cfg)
    if args.mtu_auto is not None:
        tuning["mtu_auto"] = bool(args.mtu_auto)
        reload(cfg)
    if args.now or args.show:
        if args.now:
            util.require_root()
            report = tune.apply(cfg)
            print(tune.summary(report))
        else:
            print(tune.summary(tune.last_report() or {"ts": "-"}))
        return 0
    print(
        "Tuning: %s, every %s minutes, bbr=%s, mtu_auto=%s"
        % (
            "on" if tuning.get("enabled", True) else "off",
            tuning.get("interval_min", 60),
            tuning.get("bbr", True),
            tuning.get("mtu_auto", True),
        )
    )
    return 0


def cmd_join_string(args):
    cfg = load_cfg()
    if cfg.get("role") != "entry":
        util.die("Join strings come from the entry node (Iran server).")
    advertise = args.advertise or cfg.get("advertise", "") or detect_addr(cfg.get("family", "auto"))
    if not advertise:
        util.die("No public address is known. Use --advertise <IP>.")
    text = config_mod.make_join(cfg, advertise, advertise6=args.advertise6 or cfg.get("advertise6", ""))
    _write_join_file(text)
    print(text)
    return 0


def cmd_join(args):
    if not util.is_root():
        util.die("Run this with sudo.")
    cfg = load_cfg(required=False)
    if cfg.get("role") != "relay":
        util.die("Run join on the relay (foreign) server.")
    text = args.join_string
    if not text or text == "-":
        text = sys.stdin.read()
    try:
        data = config_mod.read_join(text)
        cfg = config_mod.add_node(cfg, data, args.ports, args.family)
    except config_mod.ConfigError as exc:
        util.die(str(exc))
    reload(cfg)
    node = config_mod.node_by_id(cfg, data["node"])
    print(
        "Added node %d at %s (tunnel ipv%s)"
        % (
            int(node["id"]),
            _hostport(config_mod.node_addr(node), node["port"]),
            node.get("family", "4"),
        )
    )
    print("Ports: %s" % config_mod.format_ports(cfg["ports"]))
    return 0


def cmd_nodes(args):
    cfg = load_cfg()
    if cfg.get("role") != "relay":
        util.die("Nodes are listed on the relay (foreign) server.")
    if args.remove is not None:
        node = config_mod.node_by_id(cfg, args.remove)
        if not node:
            util.die("Node %s is not configured." % args.remove)
        cfg["nodes"] = [item for item in cfg["nodes"] if int(item["id"]) != int(args.remove)]
        for path in (
            util.TLS_DIR / ("node-%d.pem" % int(args.remove)),
            util.ETC / ("frpc-n%d.toml" % int(args.remove)),
        ):
            try:
                path.unlink()
            except OSError:
                pass
        reload(cfg)
        print("Node %s removed." % args.remove)
        return 0
    if not cfg.get("nodes"):
        print("No entry nodes yet. Add one with: sudo amir join 'tb://...'")
        return 0
    for node in cfg["nodes"]:
        try:
            target = config_mod.node_addr(node)
        except config_mod.ConfigError as exc:
            target = "(%s)" % exc
        print(
            "node %d  %s  %s  tunnel=ipv%s  joined %s"
            % (
                int(node["id"]),
                _hostport(target, node["port"]),
                node.get("protocol", "tcp"),
                node.get("family", "4"),
                node.get("joined_at", "-"),
            )
        )
    return 0


def cmd_node_family(args):
    cfg = load_cfg()
    if cfg.get("role") != "relay":
        util.die("The tunnel address family is set on the relay (foreign) server.")
    node_id = args.node_id
    family = args.family
    if node_id is None:
        if not sys.stdin.isatty():
            util.die("Give the node id, for example: amir node-family 2 6")
        node_id = ask_int("Node id", int(cfg["nodes"][0]["id"]) if cfg.get("nodes") else 1)
    if not family:
        family = ask_choice("Tunnel address family for this node", ("4", "6"), "4")
    try:
        cfg = config_mod.set_node_family(cfg, node_id, family)
    except config_mod.ConfigError as exc:
        util.die(str(exc))
    reload(cfg)
    node = config_mod.node_by_id(cfg, node_id)
    print("Node %d now uses IPv%s (%s) for its tunnel." % (int(node_id), family, config_mod.node_addr(node)))
    return 0


def cmd_restart(args):
    cfg = load_cfg()
    if not service.available():
        util.die("systemd is not available on this host.")
    service.restart()
    print("Service restarted.")
    return 0


def cmd_stop(args):
    if service.stop():
        print("Service stopped.")
    return 0


def cmd_start(args):
    cfg = load_cfg()
    if service.start():
        print("Service started (%s)." % cfg.get("role"))
    return 0


def cmd_enable(args):
    load_cfg()
    if not service.available():
        util.die("systemd is not available on this host.")
    if service.enable():
        print("Service will start at boot.")
    return 0


def cmd_disable(args):
    load_cfg()
    if not service.available():
        util.die("systemd is not available on this host.")
    if service.disable():
        print("Service will not start at boot.")
    return 0


def cmd_logs(args):
    cfg = load_cfg(required=False)
    names = ["daemon.log"]
    if cfg.get("role") == "entry":
        names.extend(["frps.log", "frps-console.log"])
    else:
        for node in cfg.get("nodes", []):
            names.extend(["frpc-n%d.log" % int(node["id"]), "frpc-n%d-console.log" % int(node["id"])])
    files = [str(util.LOGS / name) for name in names if (util.LOGS / name).exists()]
    if not files:
        print("No logs yet in %s" % util.LOGS)
        return 0
    if args.follow:
        tail = util.which("tail")
        if not tail:
            util.die("tail is not available on this host.")
        return os.spawnlp(os.P_WAIT, tail, "tail", "-n", str(args.lines), "-f", *files)
    for path in files:
        print("==> %s <==" % path)
        print(util.tail(path, args.lines))
    return 0


def cmd_backup(args):
    cfg = load_cfg()
    target = Path(args.path) if args.path else Path("/root") / ("twinbridge-backup-%s.tar.gz" % time.strftime("%Y%m%d-%H%M%S"))
    target.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(str(target), "w:gz") as archive:
        for folder in (util.ETC,):
            if folder.exists():
                archive.add(str(folder), arcname="twinbridge")
        if util.STATE.exists():
            archive.add(str(util.STATE), arcname="state")
    os.chmod(str(target), 0o600)
    print("Backup written to %s" % target)
    return 0


def cmd_restore(args):
    util.require_root()
    source = Path(args.path)
    if not source.is_file():
        util.die("Backup file not found: %s" % source)
    with tempfile.TemporaryDirectory() as tmp:
        try:
            with tarfile.open(str(source), "r:gz") as archive:
                archive.extractall(tmp)
        except (tarfile.TarError, OSError, EOFError):
            util.die("This file is not a valid TwinBridge backup: %s" % source)
        restored = Path(tmp) / "twinbridge" / "config.json"
        if not restored.is_file():
            util.die("This file does not contain a TwinBridge configuration.")
        cfg = config_mod.load(restored)
        if not cfg.get("role"):
            util.die("The backup has no role. It is not a valid TwinBridge backup.")
        config_mod.save(cfg)
        for item in (Path(tmp) / "twinbridge").iterdir():
            if item.is_file() and item.name != "config.json":
                shutil.copy2(str(item), str(util.ETC / item.name))
        tls_folder = Path(tmp) / "twinbridge" / "tls"
        if tls_folder.is_dir():
            shutil.copytree(str(tls_folder), str(util.TLS_DIR), dirs_exist_ok=True)
    reload(cfg)
    print("Configuration restored and service restarted.")
    return 0


def _download(url, path):
    request = urllib.request.Request(url, headers={"User-Agent": "twinbridge/%s" % __version__})
    with urllib.request.urlopen(request, timeout=60) as response, open(str(path), "wb") as handle:
        shutil.copyfileobj(response, handle)


def cmd_update(args):
    util.require_root()
    tag = ""
    try:
        request = urllib.request.Request(API + "/releases/latest", headers={"User-Agent": "twinbridge"})
        with urllib.request.urlopen(request, timeout=20) as response:
            tag = json.load(response).get("tag_name", "")
    except (urllib.error.URLError, ValueError, OSError) as exc:
        util.die("Cannot reach GitHub: %s" % exc)
    if not tag:
        util.die("No release found.")
    if tag.lstrip("v") == __version__ and not args.force:
        print("Already on the latest version (%s)." % tag)
        return 0
    version = tag.lstrip("v")
    url = "https://github.com/%s/releases/download/%s/twinbridge-%s.tar.gz" % (REPO, tag, version)
    with tempfile.TemporaryDirectory() as tmp:
        archive_path = Path(tmp) / "update.tar.gz"
        try:
            _download(url, archive_path)
        except (urllib.error.URLError, OSError) as exc:
            util.die("Download failed: %s" % exc)
        with tarfile.open(str(archive_path), "r:gz") as archive:
            archive.extractall(Path(tmp) / "src")
        root = Path(tmp) / "src"
        if not (root / "tb" / "cli.py").is_file():
            roots = [item for item in root.iterdir() if (item / "tb" / "cli.py").is_file()]
            if len(roots) != 1:
                util.die("The release bundle is not valid.")
            root = roots[0]
        shutil.copytree(str(root / "tb"), str(util.OPT / "tb"), dirs_exist_ok=True)
        for name in ("install.sh", "VERSION", "README.md"):
            if (root / name).is_file():
                shutil.copy2(str(root / name), str(util.OPT / name))
    cfg = load_cfg()
    if service.available():
        # Rewrite the unit too, so an update also gets new sandbox settings.
        service.install()
    else:
        reload(cfg)
    print("Updated to %s. Service restarted." % tag)
    return 0


def cmd_uninstall(args):
    util.require_root()
    cfg = config_mod.load()
    if not args.yes:
        print("This removes TwinBridge, its services, rules and configuration.")
        if not ask_bool("Continue", False):
            print("Cancelled.")
            return 0
    gate.remove_table()
    removed = service.uninstall()
    print("TwinBridge removed.")
    for path in removed:
        print("  removed %s" % path)
    return 0


def cmd_render(args):
    cfg = load_cfg()
    if args.what == "gate":
        decisions = {}
        for slot in config_mod.slots(cfg.get("ports", [])):
            decisions[(slot["public"], slot["proto"])] = {
                "own": True,
                "peer": bool((cfg.get("peer") or {}).get("addr")),
                "percent": config_mod.split_percent(cfg),
                "own_port": config_mod.tunnel_port(cfg.get("node_id", 1), slot["index"]),
                "peer_port": config_mod.tunnel_port(config_mod.peer_id(cfg.get("node_id", 1)), slot["index"]),
            }
        print(
            render.gate_ruleset(
                cfg,
                decisions,
                own_addrs=gate.local_addrs(),
                mss_value=gate.local_mss(),
            )
        )
    elif args.what == "frps":
        print(render.frps_config(cfg))
    elif args.what == "sysctl":
        print(render.sysctl_profile(cfg))
    elif args.what == "frpc":
        if not cfg.get("nodes"):
            util.die("No nodes configured.")
        print(render.frpc_config(cfg, cfg["nodes"][0]))
    return 0


def cmd_daemon(args):
    from tb import daemon

    daemon.run()
    return 0


# ------------------------------------------------------------------- menu
def _menu_tunnel(cfg):
    print("")
    port = ask_int("Tunnel port", int(cfg.get("tunnel_port", 7100)))
    protocol = ask_choice("Tunnel protocol", config_mod.PROTOCOLS, cfg.get("protocol", "tcp"))
    family = ask_choice("Address family", config_mod.FAMILIES, cfg.get("family", "auto"))
    cfg["tunnel_port"] = int(port)
    cfg["protocol"] = protocol
    cfg["family"] = family
    if cfg.get("role") == "entry":
        cfg["bind_addr"] = ask("Bind address (empty = automatic)", cfg.get("bind_addr", ""))
    reload(cfg)
    print("Tunnel: %d/%s (ipv%s)" % (port, protocol, family))


def _menu_ports(cfg):
    text = ask("Public ports, comma separated (PUB or PUB:LOCAL)", config_mod.format_ports(cfg.get("ports", [])))
    try:
        cfg["ports"] = config_mod.parse_ports(text)
    except config_mod.ConfigError as exc:
        print("  %s" % exc)
        return
    reload(cfg)
    print("Ports: %s" % config_mod.format_ports(cfg.get("ports", [])))


def menu():
    if not util.is_root():
        print("TwinBridge needs root for most actions. Start the menu with: sudo amir")
    while True:
        cfg = config_mod.load()
        print("")
        header(cfg)
        items = [("1", "Show status and path health", lambda: cmd_status(argparse.Namespace(json=False)))]
        items.append(("2", "Edit the tunnel (port, protocol, address family)", lambda: _menu_tunnel(cfg)))
        items.append(("3", "Change the tunneled ports", lambda: _menu_ports(cfg)))
        if cfg.get("role") == "entry":
            items.append(("4", "Set the traffic split percentage", lambda: cmd_split(argparse.Namespace(percent=None))))
            items.append(("5", "Failover timing", lambda: cmd_failover(argparse.Namespace(interval=None, max_failures=None, recover=None))))
        else:
            items.append(("4", "Add or update an entry node (join string)", lambda: cmd_join(argparse.Namespace(join_string=None, ports=None, family=None))))
            items.append(("5", "Set IPv4 or IPv6 for a node tunnel", lambda: cmd_node_family(argparse.Namespace(node_id=None, family=None))))
        items.append(("6", "MTU and network tuning", lambda: _menu_tune(cfg)))
        if cfg.get("role") == "entry":
            items.append(("7", "Show the join string", lambda: cmd_join_string(argparse.Namespace(advertise=None))))
        else:
            items.append(("7", "List entry nodes", lambda: cmd_nodes(argparse.Namespace(remove=None))))
        items.append(("8", "Start or stop the tunnel service", lambda: _menu_service(cfg)))
        items.append(("9", "Show logs", lambda: cmd_logs(argparse.Namespace(follow=False, lines=40))))
        items.append(("10", "Backup or restore the configuration", lambda: _menu_backup(cfg)))
        items.append(("11", "Update from GitHub", lambda: cmd_update(argparse.Namespace(force=False))))
        items.append(("12", "Uninstall TwinBridge", lambda: cmd_uninstall(argparse.Namespace(yes=False))))
        for key, label, _action in items:
            print("  %s) %s" % (key, label))
        print("  0) Exit")
        choice = ask("Select", "0")
        if choice in ("0", "q", "exit"):
            return 0
        for key, _label, action in items:
            if choice == key:
                try:
                    action()
                except SystemExit:
                    pass
                except config_mod.ConfigError as exc:
                    print("  %s" % exc)
                break
        else:
            print("  Unknown option.")


def _menu_service(cfg):
    print("")
    print("Service is %s." % service.status().get("state"))
    choice = ask_choice("Action", ("start", "stop", "restart", "boot", "noboot"), "start")
    if choice == "start":
        cmd_start(None)
    elif choice == "stop":
        cmd_stop(None)
    elif choice == "restart":
        cmd_restart(None)
    elif choice == "boot":
        cmd_enable(None)
    else:
        cmd_disable(None)


def _menu_tune(cfg):
    print("")
    tuning = cfg["tuning"]
    print("Tuning is %s, every %s minutes, bbr=%s, mtu_auto=%s, probe=%s" % (
        "on" if tuning.get("enabled", True) else "off",
        tuning.get("interval_min", 60),
        tuning.get("bbr", True),
        tuning.get("mtu_auto", True),
        tuning.get("probe_target") or (cfg.get("peer") or {}).get("addr") or "-",
    ))
    choice = ask_choice("Action", ("now", "show", "on", "off", "interval"), "now")
    if choice == "now":
        cmd_tune(argparse.Namespace(now=True, show=False, enable=False, disable=False, interval=None, bbr=None, mtu_auto=None))
    elif choice == "show":
        cmd_tune(argparse.Namespace(now=False, show=True, enable=False, disable=False, interval=None, bbr=None, mtu_auto=None))
    elif choice == "on":
        cmd_tune(argparse.Namespace(now=False, show=False, enable=True, disable=False, interval=None, bbr=None, mtu_auto=None))
    elif choice == "off":
        cmd_tune(argparse.Namespace(now=False, show=False, enable=False, disable=True, interval=None, bbr=None, mtu_auto=None))
    else:
        value = ask_int("Minutes between tuning runs", int(tuning.get("interval_min", 60)))
        cmd_tune(argparse.Namespace(now=False, show=False, enable=False, disable=False, interval=value, bbr=None, mtu_auto=None))


def _menu_backup(cfg):
    print("")
    choice = ask_choice("Action", ("backup", "restore"), "backup")
    if choice == "backup":
        cmd_backup(argparse.Namespace(path=None))
    else:
        path = ask("Backup file", "")
        if path:
            cmd_restore(argparse.Namespace(path=path))


# ------------------------------------------------------------------ parser
def build_parser():
    parser = argparse.ArgumentParser(
        prog="amir",
        description="TwinBridge %s - dual path reverse tunnel for frp" % __version__,
    )
    parser.add_argument("--version", action="version", version="TwinBridge %s" % __version__)
    sub = parser.add_subparsers(dest="command")

    setup = sub.add_parser("setup", help="configure this server")
    setup.add_argument("--role", choices=("entry", "relay"))
    setup.add_argument("--node-id", type=int)
    setup.add_argument("--tunnel-port", type=int)
    setup.add_argument("--protocol", choices=config_mod.PROTOCOLS)
    setup.add_argument("--family", choices=config_mod.FAMILIES)
    setup.add_argument("--ports")
    setup.add_argument("--peer")
    setup.add_argument("--peer6")
    setup.add_argument("--advertise")
    setup.add_argument("--advertise6")
    setup.add_argument("--bind-addr")
    setup.add_argument("--split", type=int)
    setup.add_argument("--node1")
    setup.add_argument("--node2")
    setup.add_argument("--no-service", action="store_true", help="do not touch systemd")
    setup.add_argument("--api-port", dest="api_port", type=int, help=argparse.SUPPRESS)
    setup.add_argument("--health-port", dest="health_port", type=int, help=argparse.SUPPRESS)
    setup.set_defaults(func=cmd_setup)

    status = sub.add_parser("status", help="show health and configuration")
    status.add_argument("--json", action="store_true")
    status.set_defaults(func=cmd_status)

    ports = sub.add_parser("ports", help="set the tunneled ports")
    ports.add_argument("ports", nargs="?")
    ports.set_defaults(func=cmd_ports)

    split = sub.add_parser("split", help="set the traffic split percentage")
    split.add_argument("percent", nargs="?", type=int)
    split.set_defaults(func=cmd_split)

    failover = sub.add_parser("failover", help="set failover timing")
    failover.add_argument("--interval", type=int)
    failover.add_argument("--max-failures", type=int, dest="max_failures")
    failover.add_argument("--recover", type=int)
    failover.set_defaults(func=cmd_failover)

    tunnel = sub.add_parser("tunnel", help="change the tunnel port, protocol or family")
    tunnel.add_argument("--port", type=int)
    tunnel.add_argument("--protocol", choices=config_mod.PROTOCOLS)
    tunnel.add_argument("--family", choices=config_mod.FAMILIES)
    tunnel.add_argument("--bind-addr", dest="bind_addr")
    tunnel.add_argument("--advertise")
    tunnel.add_argument("--peer")
    tunnel.add_argument("--peer6")
    tunnel.set_defaults(func=cmd_tunnel)

    tune_cmd = sub.add_parser("tune", help="network and MTU tuning")
    tune_cmd.add_argument("--now", action="store_true")
    tune_cmd.add_argument("--show", action="store_true")
    tune_cmd.add_argument("--enable", action="store_true")
    tune_cmd.add_argument("--disable", action="store_true")
    tune_cmd.add_argument("--interval", type=int)
    tune_cmd.add_argument("--bbr", type=lambda value: value.lower() in ("1", "yes", "on", "true"))
    tune_cmd.add_argument("--mtu-auto", dest="mtu_auto", type=lambda value: value.lower() in ("1", "yes", "on", "true"))
    tune_cmd.set_defaults(func=cmd_tune)

    join_string = sub.add_parser("join-string", help="print the join string for the foreign server")
    join_string.add_argument("--advertise")
    join_string.add_argument("--advertise6")
    join_string.set_defaults(func=cmd_join_string)

    join = sub.add_parser("join", help="add an entry node from a join string")
    join.add_argument("join_string", nargs="?")
    join.add_argument("--ports")
    join.add_argument("--family", choices=("4", "6"), help="tunnel address family for this node")
    join.set_defaults(func=cmd_join)

    nodes = sub.add_parser("nodes", help="list or remove entry nodes")
    nodes.add_argument("--remove", type=int)
    nodes.set_defaults(func=cmd_nodes)

    node_family = sub.add_parser("node-family", help="choose IPv4 or IPv6 for one node tunnel")
    node_family.add_argument("node_id", nargs="?", type=int)
    node_family.add_argument("family", nargs="?", choices=("4", "6"))
    node_family.set_defaults(func=cmd_node_family)

    for name, func, text in (
        ("restart", cmd_restart, "restart the service"),
        ("stop", cmd_stop, "stop the service and the tunnel"),
        ("start", cmd_start, "start the service and the tunnel"),
        ("enable", cmd_enable, "start the service at boot"),
        ("disable", cmd_disable, "do not start the service at boot"),
    ):
        item = sub.add_parser(name, help=text)
        item.set_defaults(func=func)

    logs = sub.add_parser("logs", help="show the tunnel logs")
    logs.add_argument("-n", "--lines", type=int, default=40)
    logs.add_argument("-f", "--follow", action="store_true")
    logs.set_defaults(func=cmd_logs)

    backup = sub.add_parser("backup", help="write a configuration backup")
    backup.add_argument("path", nargs="?")
    backup.set_defaults(func=cmd_backup)

    restore = sub.add_parser("restore", help="restore a configuration backup")
    restore.add_argument("path")
    restore.set_defaults(func=cmd_restore)

    update = sub.add_parser("update", help="update from GitHub")
    update.add_argument("--force", action="store_true")
    update.set_defaults(func=cmd_update)

    uninstall = sub.add_parser("uninstall", help="remove TwinBridge completely")
    uninstall.add_argument("--yes", action="store_true")
    uninstall.set_defaults(func=cmd_uninstall)

    render_cmd = sub.add_parser("render", help="print a generated file")
    render_cmd.add_argument("what", choices=("gate", "frps", "frpc", "sysctl"))
    render_cmd.set_defaults(func=cmd_render)

    daemon = sub.add_parser("daemon")
    daemon.set_defaults(func=cmd_daemon)

    return parser


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        return menu()
    parser = build_parser()
    args = parser.parse_args(argv)
    if not hasattr(args, "func"):
        parser.print_help()
        return 0
    result = args.func(args)
    return result if isinstance(result, int) else 0
