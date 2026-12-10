"""Unit tests for the generated frp, nftables and sysctl files."""

from __future__ import annotations

import unittest

from tb import config, render


def entry_config(peer="5.6.7.8", percent=60, family="auto", **extra):
    cfg = config.defaults()
    cfg.update(
        {
            "role": "entry",
            "node_id": 1,
            "token": "TOKEN123",
            "api_password": "APIPASS",
            "health_token": "HEALTH",
            "tunnel_port": 7100,
            "protocol": "tcp",
            "family": family,
            "ports": config.parse_ports("443,8443"),
        }
    )
    cfg["split"]["self_percent"] = percent
    if peer:
        cfg = config.set_peer(cfg, addr=peer)
    cfg.update(extra)
    return cfg


def relay_config():
    cfg = config.defaults()
    cfg.update(
        {
            "role": "relay",
            "token": "TOKEN123",
            "api_password": "APIPASS",
            "ports": config.parse_ports("443:18443,8443"),
        }
    )
    node = {
        "id": 1,
        "addr": "198.51.100.7",
        "addr4": "198.51.100.7",
        "addr6": "",
        "family": "4",
        "port": 7100,
        "protocol": "tcp",
        "family": "auto",
        "token": "TOKEN123",
        "cert": "/etc/twinbridge/tls/node-1.pem",
        "udp_packet_size": 1400,
    }
    cfg["nodes"] = [node]
    return cfg


def decisions(cfg, own=True, peer=True, percent=None):
    if percent is None:
        percent = config.split_percent(cfg)
    out = {}
    for slot in config.slots(cfg["ports"]):
        out[(slot["public"], slot["proto"])] = {
            "own": own,
            "peer": peer,
            "percent": percent,
            "own_port": config.tunnel_port(1, slot["index"]),
            "peer_port": config.tunnel_port(2, slot["index"]),
        }
    return out


class FrpsTests(unittest.TestCase):
    def setUp(self):
        self.text = render.frps_config(entry_config())

    def test_core_fields(self):
        self.assertIn("bindPort = 7100", self.text)
        self.assertNotIn("kcpBindPort", self.text)
        self.assertNotIn("quicBindPort", self.text)
        self.assertIn("allowPorts = [{ start = 20000, end = 21999 }]", self.text)
        self.assertIn("udpPacketSize = 1400", self.text)

    def test_kcp_listener(self):
        cfg = entry_config()
        cfg["protocol"] = "kcp"
        text = render.frps_config(cfg)
        self.assertIn("kcpBindPort = 7100", text)
        self.assertNotIn("quicBindPort", text)

    def test_quic_listener(self):
        cfg = entry_config()
        cfg["protocol"] = "quic"
        text = render.frps_config(cfg)
        self.assertIn("quicBindPort = 7100", text)
        self.assertNotIn("kcpBindPort", text)

    def test_tls_and_token(self):
        self.assertIn("transport.tls.force = true", self.text)
        self.assertIn("transport.tls.certFile", self.text)
        self.assertIn('auth.token = "TOKEN123"', self.text)
        self.assertIn("transport.heartbeatTimeout = 60", self.text)

    def test_api_is_local_only(self):
        self.assertIn('webServer.addr = "127.0.0.1"', self.text)
        self.assertIn("webServer.port = 7500", self.text)

    def test_ipv4_binding(self):
        text = render.frps_config(entry_config(family="4"))
        self.assertIn('bindAddr = "0.0.0.0"', text)

    def test_custom_api_port(self):
        cfg = entry_config()
        cfg["api_port"] = 17500
        self.assertIn("webServer.port = 17500", render.frps_config(cfg))


class FrpcTests(unittest.TestCase):
    def setUp(self):
        self.cfg = relay_config()
        self.text = render.frpc_config(self.cfg, self.cfg["nodes"][0])

    def test_both_protocols_are_proxied(self):
        self.assertEqual(self.text.count("[[proxies]]"), 4)
        self.assertEqual(self.text.count('\ntype = "tcp"'), 2)
        self.assertEqual(self.text.count('\ntype = "udp"'), 2)

    def test_remote_ports(self):
        for port in (20000, 20001, 20002, 20003):
            self.assertIn("remotePort = %d" % port, self.text)

    def test_local_port_mapping(self):
        self.assertIn("localPort = 18443", self.text)
        self.assertIn("localPort = 8443", self.text)

    def test_encryption_and_health_check(self):
        self.assertIn("transport.useEncryption = true", self.text)
        self.assertEqual(self.text.count('healthCheck.type = "tcp"'), 2)

    def test_keeps_retrying(self):
        self.assertIn("loginFailExit = false", self.text)
        self.assertIn("transport.heartbeatInterval = 10", self.text)
        self.assertIn("transport.heartbeatTimeout = 30", self.text)

    def test_pinned_tls(self):
        self.assertIn('transport.tls.serverName = "twinbridge"', self.text)
        self.assertIn("node-1.pem", self.text)


class GateTests(unittest.TestCase):
    def test_weighted_split(self):
        cfg = entry_config(percent=60)
        text = render.gate_ruleset(cfg, decisions(cfg))
        self.assertIn("numgen random mod 100 < 60", text)
        self.assertIn("dnat ip to 127.0.0.1:20000", text)
        self.assertIn("dnat ip to 5.6.7.8:21000", text)

    def test_own_path_uses_the_local_address(self):
        cfg = entry_config()
        text = render.gate_ruleset(cfg, decisions(cfg), own_addrs={4: "203.0.113.10"})
        self.assertIn("dnat ip to 203.0.113.10:20000", text)
        self.assertNotIn("dnat ip to 127.0.0.1:20000", text)
        self.assertIn("chain tb_mark", text)
        self.assertIn(
            "meta nfproto ipv4 tcp dport { 443, 8443 } meta mark set 0x5442", text
        )
        self.assertIn("meta mark 0x5442 tcp dport 20000-21999 accept", text)
        self.assertIn("meta mark 0x5442 udp dport 20000-21999 accept", text)

    def test_own_path_falls_back_to_loopback(self):
        cfg = entry_config()
        text = render.gate_ruleset(cfg, decisions(cfg), own_addrs={4: "", 6: ""})
        self.assertIn("dnat ip to 127.0.0.1:20000", text)
        self.assertNotIn("mark set", text)
        self.assertNotIn("chain tb_mark", text)

    def test_split_marks_the_own_path(self):
        cfg = entry_config(percent=60)
        text = render.gate_ruleset(cfg, decisions(cfg), own_addrs={4: "203.0.113.10"})
        self.assertIn("numgen random mod 100 < 60 dnat ip to 203.0.113.10:20000", text)
        self.assertIn(
            "meta nfproto ipv4 udp dport { 443, 8443 } meta mark set 0x5442", text
        )
        self.assertIn("dnat ip to 5.6.7.8:21000", text)

    def test_udp_rule_exists(self):
        cfg = entry_config()
        text = render.gate_ruleset(cfg, decisions(cfg))
        self.assertIn(
            "meta nfproto ipv4 udp dport 443 numgen random mod 100 < 60 dnat ip to 127.0.0.1:20001",
            text,
        )

    def test_own_only_when_peer_is_down(self):
        cfg = entry_config()
        text = render.gate_ruleset(cfg, decisions(cfg, own=True, peer=False))
        self.assertNotIn("numgen", text)
        self.assertIn("dnat ip to 127.0.0.1:20000", text)
        self.assertNotIn("5.6.7.8:21000", text)

    def test_peer_only_when_own_is_down(self):
        cfg = entry_config()
        text = render.gate_ruleset(cfg, decisions(cfg, own=False, peer=True))
        self.assertNotIn("127.0.0.1:20000", text)
        self.assertIn("dnat ip to 5.6.7.8:21000", text)

    def test_no_rule_when_both_down(self):
        cfg = entry_config()
        text = render.gate_ruleset(cfg, decisions(cfg, own=False, peer=False))
        self.assertNotIn("dnat ip", text)
        self.assertNotIn("handle", text)

    def test_percent_100_uses_own_only(self):
        cfg = entry_config(percent=100)
        text = render.gate_ruleset(cfg, decisions(cfg))
        self.assertNotIn("numgen", text)
        self.assertIn("dnat ip to 127.0.0.1:20000", text)

    def test_percent_0_uses_peer_only(self):
        cfg = entry_config(percent=0)
        text = render.gate_ruleset(cfg, decisions(cfg))
        self.assertNotIn("numgen", text)
        self.assertIn("dnat ip to 5.6.7.8:21000", text)

    def test_single_node_mode(self):
        cfg = entry_config(peer=None)
        text = render.gate_ruleset(cfg, decisions(cfg, own=True, peer=False))
        self.assertIn("dnat ip to 127.0.0.1:20000", text)
        self.assertNotIn("numgen", text)

    def test_no_jump_chains(self):
        cfg = entry_config()
        text = render.gate_ruleset(cfg, decisions(cfg))
        self.assertNotIn("jump", text)
        self.assertNotIn("ip6 to :", text)

    def test_internal_ports_are_protected(self):
        cfg = entry_config()
        text = render.gate_ruleset(cfg, decisions(cfg))
        self.assertIn("ip daddr 127.0.0.0/8 accept", text)
        self.assertIn("ip saddr 5.6.7.8 tcp dport 20000-21999 accept", text)
        self.assertIn("ip daddr != 127.0.0.0/8 tcp dport 20000-21999 drop", text)
        self.assertIn("ip6 daddr != ::1 tcp dport 20000-21999 drop", text)

    def test_mss_can_be_omitted(self):
        cfg = entry_config()
        text = render.gate_ruleset(cfg, decisions(cfg), mss=False)
        self.assertNotIn("chain mss", text)
        self.assertIn("numgen random mod 100 < 60", text)

    def test_mss_clamp(self):
        cfg = entry_config()
        text = render.gate_ruleset(cfg, decisions(cfg))
        self.assertIn("tcp option maxseg size set 1360", text)

    def test_mss_uses_the_given_value(self):
        cfg = entry_config()
        text = render.gate_ruleset(cfg, decisions(cfg), mss_value=1380)
        self.assertIn("tcp option maxseg size set 1380", text)
        self.assertIn("tcp option maxseg size set 1360", text)

    def test_ipv6_targets(self):
        cfg = entry_config(peer="2001:db8::9", family="auto")
        cfg = config.set_peer(cfg, addr="2001:db8::9", addr6="2001:db8::9")
        text = render.gate_ruleset(cfg, decisions(cfg))
        self.assertIn("dnat ip6 to [2001:db8::9]:21000", text)
        self.assertIn("dnat ip6 to [::1]:20000", text)

    def test_no_empty_ipv6_target(self):
        cfg = entry_config(peer="5.6.7.8")
        text = render.gate_ruleset(cfg, decisions(cfg))
        self.assertNotIn("to :", text)
        self.assertNotIn("ip6 to :", text)
        # The IPv6 chain exists but uses the own path only.
        self.assertIn("dnat ip6 to [::1]:20000", text)

    def test_rule_order_is_stable(self):
        cfg = entry_config()
        first = render.gate_ruleset(cfg, decisions(cfg))
        second = render.gate_ruleset(cfg, decisions(cfg))
        self.assertEqual(first, second)


class TuningTests(unittest.TestCase):
    def test_entry_has_route_localnet(self):
        text = render.sysctl_profile(entry_config())
        self.assertIn("net.ipv4.conf.all.route_localnet = 1", text)
        self.assertIn("net.ipv4.tcp_congestion_control = bbr", text)

    def test_relay_has_no_route_localnet(self):
        text = render.sysctl_profile(relay_config())
        self.assertNotIn("route_localnet", text)

    def test_bbr_can_be_disabled(self):
        cfg = entry_config()
        cfg["tuning"]["bbr"] = False
        text = render.sysctl_profile(cfg)
        self.assertNotIn("tcp_congestion_control", text)


if __name__ == "__main__":
    unittest.main()
