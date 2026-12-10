"""Render frp configuration files, the nftables gate and the sysctl profile."""

from __future__ import annotations

from tb import config as config_mod
from tb import util


def _q(value):
    text = str(value).replace("\\", "\\\\").replace('"', '\\"')
    return '"%s"' % text


def _bind_addr(cfg):
    if cfg.get("bind_addr"):
        return cfg["bind_addr"]
    family = cfg.get("family", "auto")
    if family == "4":
        return "0.0.0.0"
    return "::"


def frps_config(cfg):
    """Configuration for the frp server on an Iran entry node."""
    port = int(cfg["tunnel_port"])
    tls_cert = str(util.TLS_DIR / "server.crt")
    tls_key = str(util.TLS_DIR / "server.key")
    lines = [
        "# TwinBridge entry node (frps). Generated file - use: sudo amir",
        "bindAddr = %s" % _q(_bind_addr(cfg)),
        "bindPort = %d" % port,
        "proxyBindAddr = %s" % _q(_bind_addr(cfg)),
        "allowPorts = [{ start = %d, end = %d }]"
        % (
            config_mod.PORTS_BASE[1],
            config_mod.PORTS_BASE[2] + config_mod.PORT_BAND - 1,
        ),
        "udpPacketSize = %d" % int(cfg.get("udp_packet_size", 1400)),
        "",
        "# One listener per transport. KCP and QUIC both need the UDP port, so",
        "# only the selected protocol opens a second listener.",
    ]
    protocol = cfg.get("protocol", "tcp")
    if protocol == "kcp":
        lines.append("kcpBindPort = %d" % port)
    elif protocol == "quic":
        lines.append("quicBindPort = %d" % port)
    lines.extend(
        [
            "",
        "transport.tcpMux = true",
        "transport.tcpMuxKeepaliveInterval = 10",
        "transport.tcpKeepalive = 30",
        "transport.maxPoolCount = 20",
        "transport.heartbeatTimeout = 60",
        "transport.tls.force = true",
        "transport.tls.certFile = %s" % _q(tls_cert),
        "transport.tls.keyFile = %s" % _q(tls_key),
        "",
        "auth.method = %s" % _q("token"),
        "auth.token = %s" % _q(cfg["token"]),
        "",
        'webServer.addr = "127.0.0.1"',
        "webServer.port = %d" % config_mod.api_port(cfg),
        'webServer.user = "twinbridge"',
        "webServer.password = %s" % _q(cfg.get("api_password", "")),
        "",
            "log.to = %s" % _q(str(util.LOGS / "frps.log")),
            'log.level = "info"',
            "log.maxDays = 7",
            "",
        ]
    )
    return "\n".join(lines)


def frpc_config(cfg, node):
    """Configuration for one frp client on the relay (foreign) server."""
    node_id = int(node["id"])
    port = int(node["port"])
    lines = [
        "# TwinBridge relay client for entry node %d. Generated file - use: sudo amir" % node_id,
        "serverAddr = %s" % _q(config_mod.node_addr(node)),
        "serverPort = %d" % port,
        "loginFailExit = false",
        "udpPacketSize = %d" % int(node.get("udp_packet_size", 1400)),
        "",
        "transport.protocol = %s" % _q(node.get("protocol", "tcp")),
        "transport.dialServerTimeout = 10",
        "transport.tcpMux = true",
        "transport.tcpMuxKeepaliveInterval = 10",
        # Send heartbeats.  When the client is silent the server closes the
        # control connection after heartbeatTimeout and every tunnel breaks.
        "transport.heartbeatInterval = 10",
        "transport.heartbeatTimeout = 30",
        "transport.tls.enable = true",
        "transport.tls.certFile = %s" % _q(node["cert"]),
        'transport.tls.serverName = "twinbridge"',
        "",
        'auth.method = "token"',
        "auth.token = %s" % _q(node["token"]),
        "",
        'webServer.addr = "127.0.0.1"',
        "webServer.port = %d" % (config_mod.FRPC_API_PORT + node_id),
        'webServer.user = "twinbridge"',
        "webServer.password = %s" % _q(cfg.get("api_password", "")),
        "",
        "log.to = %s" % _q(str(util.LOGS / ("frpc-n%d.log" % node_id))),
        'log.level = "info"',
        "log.maxDays = 7",
        "",
    ]
    for slot in config_mod.slots(cfg.get("ports", [])):
        remote = config_mod.tunnel_port(node_id, slot["index"])
        lines.extend(
            [
                "[[proxies]]",
                "name = %s" % _q(config_mod.proxy_name(slot["public"], slot["proto"], node_id)),
                "type = %s" % _q(slot["proto"]),
                'localIP = "127.0.0.1"',
                "localPort = %d" % slot["local"],
                "remotePort = %d" % remote,
                "transport.useEncryption = true",
                "transport.useCompression = false",
            ]
        )
        if slot["proto"] == "tcp":
            lines.extend(
                [
                    'healthCheck.type = "tcp"',
                    "healthCheck.intervalSeconds = 10",
                    "healthCheck.timeoutSeconds = 3",
                    "healthCheck.maxFailed = 3",
                ]
            )
        lines.append("")
    return "\n".join(lines)


def _peer_addrs(cfg):
    peer = cfg.get("peer") or {}
    out = {}
    if peer.get("addr4"):
        out[4] = peer["addr4"]
    if peer.get("addr6"):
        out[6] = peer["addr6"]
    return out


def _host(value, family):
    return "[%s]" % value if family == 6 else value


def _families(cfg):
    family = cfg.get("family", "auto")
    if family == "6":
        return [6]
    if family == "4":
        return [4]
    # Auto: serve users on IPv4 and IPv6. The peer path is added only for the
    # families that the peer really has.
    return [4, 6]


GATE_MARK = "0x5442"
DEFAULT_MSS = 1360


def gate_ruleset(cfg, decisions, mss=True, own_addrs=None, mss_value=None):
    """Build the nftables ruleset for weighted split and peer failover.

    The own path DNATs to a local address of this server, not to 127.0.0.1.
    frps answers UDP from a socket bound to 0.0.0.0, so the reply source is
    the outbound address.  The reply only matches the connection tracking
    entry when the DNAT target is that same address.  A mark chain runs for
    every packet and keeps the internal ports closed to direct access.
    """
    peers = _peer_addrs(cfg)
    families = _families(cfg)
    own_addrs = dict(own_addrs or {})
    own_marked = [
        fam
        for fam in families
        if own_addrs.get(fam) and own_addrs[fam] != ("127.0.0.1" if fam == 4 else "::1")
    ]
    lines = [
        "# TwinBridge gate. Generated file - use: sudo amir",
        "flush table inet twinbridge",
        "table inet twinbridge {",
        "\tchain tb_dnat {",
        "\t\ttype nat hook prerouting priority dstnat; policy accept;",
        '\t\tiif "lo" return',
    ]
    # Each rule keeps the transport protocol match and the DNAT target in the
    # same rule. nft needs that match to map the target port.
    for (public, proto), entry in sorted(decisions.items()):
        if not entry.get("own") and not entry.get("peer"):
            continue
        percent = int(entry.get("percent", 100))
        own_port = int(entry["own_port"])
        peer_port = int(entry["peer_port"])
        for fam in families:
            target = "dnat ip to" if fam == 4 else "dnat ip6 to"
            loopback = "127.0.0.1" if fam == 4 else "::1"
            own_addr = own_addrs.get(fam) or loopback
            own_host = _host(own_addr, fam)
            peer_addr = peers.get(fam, "")
            peer_host = _host(peer_addr, fam) if peer_addr else ""
            own_rule = "%s %s:%d" % (target, own_host, own_port)
            peer_rule = "%s %s:%d" % (target, peer_host, peer_port) if peer_host else ""
            has_own = bool(entry.get("own"))
            has_peer = bool(entry.get("peer")) and bool(peer_rule)
            match = "\t\tmeta nfproto ipv%d %s dport %d" % (fam, proto, public)
            if has_own and has_peer and 0 < percent < 100:
                lines.append("%s numgen random mod 100 < %d %s" % (match, percent, own_rule))
                lines.append("%s %s" % (match, peer_rule))
            elif has_own and has_peer:
                lines.append("%s %s" % (match, own_rule if percent >= 100 else peer_rule))
            elif has_own:
                lines.append("%s %s" % (match, own_rule))
            elif has_peer:
                lines.append("%s %s" % (match, peer_rule))
    lines.append("\t}")
    lines.append("")

    # The mark must be set in a filter chain: a nat chain only sees the first
    # packet of a connection, so later packets would miss the mark and the
    # input chain would drop them.
    if own_marked:
        lines.append("\tchain tb_mark {")
        lines.append("\t\ttype filter hook prerouting priority mangle; policy accept;")
        for fam in own_marked:
            for proto in ("tcp", "udp"):
                ports = sorted({public for (public, kind) in decisions if kind == proto})
                if not ports:
                    continue
                lines.append(
                    "\t\tmeta nfproto ipv%d %s dport { %s } meta mark set %s"
                    % (fam, proto, ", ".join(str(value) for value in ports), GATE_MARK)
                )
        lines.append("\t}")
        lines.append("")

    tcp_ports = sorted({public for (public, proto) in decisions if proto == "tcp"})
    if mss and tcp_ports and families:
        value = int(mss_value or DEFAULT_MSS)
        lines.append("\tchain mss {")
        lines.append("\t\ttype filter hook prerouting priority mangle; policy accept;")
        for fam in families:
            # rt mtu is not supported on every kernel and resolves to the
            # loopback MTU for a local destination, so use a fixed value.
            size = value - 20 if fam == 6 else value
            lines.append(
                "\t\tmeta nfproto ipv%d meta l4proto tcp tcp dport { %s } tcp flags syn "
                "tcp option maxseg size set %d"
                % (fam, ", ".join(str(port) for port in tcp_ports), size)
            )
        lines.append("\t}")
        lines.append("")

    internal = "%d-%d" % (
        config_mod.PORTS_BASE[1],
        config_mod.PORTS_BASE[2] + config_mod.PORT_BAND - 1,
    )
    lines.extend(
        [
            "\tchain input {",
            "\t\ttype filter hook input priority filter; policy accept;",
            '\t\tiif "lo" accept',
            "\t\tmeta nfproto ipv4 ip daddr 127.0.0.0/8 accept",
            "\t\tmeta nfproto ipv6 ip6 daddr ::1 accept",
            "\t\tmeta mark %s tcp dport %s accept" % (GATE_MARK, internal),
            "\t\tmeta mark %s udp dport %s accept" % (GATE_MARK, internal),
        ]
    )
    for fam in families:
        peer = peers.get(fam)
        keyword = "ip" if fam == 4 else "ip6"
        loopback = "127.0.0.0/8" if fam == 4 else "::1"
        if peer:
            lines.append(
                "\t\tmeta nfproto ipv%d %s saddr %s tcp dport %s accept"
                % (fam, keyword, peer, internal)
            )
            lines.append(
                "\t\tmeta nfproto ipv%d %s saddr %s udp dport %s accept"
                % (fam, keyword, peer, internal)
            )
            lines.append(
                "\t\tmeta nfproto ipv%d %s saddr %s tcp dport %d accept"
                % (fam, keyword, peer, config_mod.health_port(cfg))
            )
        # Gate traffic is DNATed to the loopback address, so only traffic for
        # other addresses is dropped here.
        lines.append(
            "\t\tmeta nfproto ipv%d %s daddr != %s tcp dport %s drop"
            % (fam, keyword, loopback, internal)
        )
        lines.append(
            "\t\tmeta nfproto ipv%d %s daddr != %s udp dport %s drop"
            % (fam, keyword, loopback, internal)
        )
        lines.append(
            "\t\tmeta nfproto ipv%d %s daddr != %s tcp dport %d drop"
            % (fam, keyword, loopback, config_mod.health_port(cfg))
        )
    lines.extend(["\t}", ""])

    lines.extend(["}", ""])
    return "\n".join(lines)


def sysctl_profile(cfg):
    """Performance and stability settings applied every hour."""
    entry = cfg.get("role") == "entry"
    items = [
        ("net.core.rmem_max", "134217728"),
        ("net.core.wmem_max", "134217728"),
        ("net.core.rmem_default", "1048576"),
        ("net.core.wmem_default", "1048576"),
        ("net.core.somaxconn", "65535"),
        ("net.core.netdev_max_backlog", "65535"),
        ("net.ipv4.tcp_rmem", "4096 1048576 134217728"),
        ("net.ipv4.tcp_wmem", "4096 1048576 134217728"),
        ("net.ipv4.tcp_fastopen", "3"),
        ("net.ipv4.tcp_mtu_probing", "1"),
        ("net.ipv4.tcp_slow_start_after_idle", "0"),
        ("net.ipv4.tcp_notsent_lowat", "131072"),
        ("net.ipv4.tcp_tw_reuse", "1"),
        ("net.ipv4.tcp_max_syn_backlog", "65535"),
        ("net.ipv4.ip_local_port_range", "10240 65535"),
        ("net.ipv4.tcp_syncookies", "1"),
    ]
    if entry:
        # DNAT to 127.0.0.1 needs route_localnet.
        items.extend(
            [
                ("net.ipv4.conf.all.route_localnet", "1"),
                ("net.ipv4.conf.default.route_localnet", "1"),
            ]
        )
    if cfg.get("tuning", {}).get("bbr", True):
        items.append(("net.core.default_qdisc", "fq"))
        items.append(("net.ipv4.tcp_congestion_control", "bbr"))
    lines = ["# Managed by TwinBridge. Regenerated every hour."]
    for key, value in items:
        lines.append("%s = %s" % (key, value))
    lines.append("")
    return "\n".join(lines)


def write_entry(cfg):
    path = util.ETC / "frps.toml"
    util.write_text(path, frps_config(cfg), 0o600)
    return [path]


def write_relay(cfg):
    paths = []
    for node in cfg.get("nodes", []):
        path = util.ETC / ("frpc-n%d.toml" % int(node["id"]))
        util.write_text(path, frpc_config(cfg, node), 0o600)
        paths.append(path)
    return paths
