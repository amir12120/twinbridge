"""Unit tests for configuration, port math and join strings."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from tb import config, util


class PortParsing(unittest.TestCase):
    def test_plain_list(self):
        self.assertEqual(
            config.parse_ports("443,8443"),
            [{"public": 443, "local": 443}, {"public": 8443, "local": 8443}],
        )

    def test_mapping_and_sort(self):
        self.assertEqual(
            config.parse_ports(" 2053 , 443:8443 "),
            [{"public": 443, "local": 8443}, {"public": 2053, "local": 2053}],
        )

    def test_list_input(self):
        self.assertEqual(len(config.parse_ports(["53", "853"])), 2)

    def test_duplicate_is_rejected(self):
        with self.assertRaises(config.ConfigError):
            config.parse_ports("443,443")

    def test_range_is_checked(self):
        with self.assertRaises(config.ConfigError):
            config.parse_ports("0")
        with self.assertRaises(config.ConfigError):
            config.parse_ports("70000")
        with self.assertRaises(config.ConfigError):
            config.parse_ports("abc")

    def test_empty_is_rejected(self):
        with self.assertRaises(config.ConfigError):
            config.parse_ports("")
        with self.assertRaises(config.ConfigError):
            config.parse_ports(" , ")

    def test_format_roundtrip(self):
        text = "443:8443,2053"
        self.assertEqual(config.format_ports(config.parse_ports(text)), "443:8443,2053")


class TunnelMath(unittest.TestCase):
    def test_slots_cover_tcp_and_udp(self):
        slots = config.slots(config.parse_ports("443,8443"))
        self.assertEqual([item["index"] for item in slots], [0, 1, 2, 3])
        self.assertEqual([item["proto"] for item in slots], ["tcp", "udp", "tcp", "udp"])

    def test_node_bands(self):
        ports = config.parse_ports("443,8443")
        self.assertEqual([config.tunnel_port(1, item["index"]) for item in config.slots(ports)], [20000, 20001, 20002, 20003])
        self.assertEqual([config.tunnel_port(2, item["index"]) for item in config.slots(ports)], [21000, 21001, 21002, 21003])

    def test_proxy_names_are_unique(self):
        names = set()
        for node in (1, 2):
            for slot in config.slots(config.parse_ports("443,8443")):
                names.add(config.proxy_name(slot["public"], slot["proto"], node))
        self.assertEqual(len(names), 8)

    def test_peer_id(self):
        self.assertEqual(config.peer_id(1), 2)
        self.assertEqual(config.peer_id(2), 1)
        self.assertEqual(config.peer_base(2), 20000)


class Peers(unittest.TestCase):
    def test_ipv4(self):
        cfg = config.set_peer(config.defaults(), addr="203.0.113.9")
        self.assertEqual(cfg["peer"]["addr"], "203.0.113.9")
        self.assertEqual(cfg["peer"]["addr4"], "203.0.113.9")
        self.assertEqual(cfg["peer"]["addr6"], "")

    def test_ipv6(self):
        cfg = config.set_peer(config.defaults(), addr="2001:db8::5")
        self.assertEqual(cfg["peer"]["addr6"], "2001:db8::5")
        self.assertEqual(cfg["peer"]["addr4"], "")

    def test_bad_address(self):
        with self.assertRaises(config.ConfigError):
            config.set_peer(config.defaults(), addr="example.com")


class Split(unittest.TestCase):
    def test_clamped(self):
        cfg = config.defaults()
        cfg["split"]["self_percent"] = 250
        self.assertEqual(config.split_percent(cfg), 100)
        cfg["split"]["self_percent"] = -5
        self.assertEqual(config.split_percent(cfg), 0)

    def test_validate_percentage(self):
        cfg = config.defaults()
        cfg.update({"role": "entry", "ports": config.parse_ports("443"), "token": "x"})
        cfg["split"]["self_percent"] = 101
        self.assertTrue(any("percentage" in item for item in config.validate(cfg)))


class JoinStrings(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.saved = (util.ETC, util.TLS_DIR, util.STATE, util.LOGS, util.RUN)
        util.ETC = Path(self.tmp.name)
        util.TLS_DIR = util.ETC / "tls"
        util.STATE = util.ETC / "state"
        util.LOGS = util.ETC / "log"
        util.RUN = util.ETC / "run"
        util.ensure_dirs()
        util.write_text(
            util.TLS_DIR / "server.crt",
            "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n",
        )
        self.cfg = config.defaults()
        self.cfg.update(
            {
                "role": "entry",
                "node_id": 2,
                "token": "secret-token",
                "health_token": "health",
                "api_password": "api",
                "tunnel_port": 7443,
                "protocol": "tcp",
                "family": "auto",
                "ports": config.parse_ports("443,8443"),
            }
        )

    def tearDown(self):
        util.ETC, util.TLS_DIR, util.STATE, util.LOGS, util.RUN = self.saved
        self.tmp.cleanup()

    def test_roundtrip(self):
        text = config.make_join(self.cfg, "203.0.113.9")
        self.assertTrue(text.startswith("tb://"))
        data = config.read_join(text)
        self.assertEqual(data["node"], 2)
        self.assertEqual(data["port"], 7443)
        self.assertEqual(data["ports"], [443, 8443])
        self.assertEqual(data["token"], "secret-token")
        self.assertIn("BEGIN CERTIFICATE", data["cert"])

    def test_relay_add_node(self):
        data = config.read_join(config.make_join(self.cfg, "203.0.113.9"))
        relay = config.defaults()
        relay["role"] = "relay"
        relay = config.add_node(relay, data)
        self.assertEqual(len(relay["nodes"]), 1)
        self.assertEqual(relay["nodes"][0]["id"], 2)
        self.assertEqual(relay["ports"], [{"public": 443, "local": 443}, {"public": 8443, "local": 8443}])
        self.assertTrue((util.TLS_DIR / "node-2.pem").is_file())

    def test_relay_port_mismatch(self):
        data = config.read_join(config.make_join(self.cfg, "203.0.113.9"))
        relay = config.defaults()
        with self.assertRaises(config.ConfigError):
            config.add_node(relay, data, "8443:18081")

    def test_relay_port_mapping(self):
        data = config.read_join(config.make_join(self.cfg, "203.0.113.9"))
        relay = config.defaults()
        relay = config.add_node(relay, data, "443:18443,8443:18444")
        self.assertEqual(relay["ports"][0]["local"], 18443)

    def test_update_replaces_same_node(self):
        data = config.read_join(config.make_join(self.cfg, "203.0.113.9"))
        relay = config.defaults()
        relay = config.add_node(relay, data)
        relay = config.add_node(relay, data)
        self.assertEqual(len(relay["nodes"]), 1)

    def test_garbage_is_rejected(self):
        for text in ("", "tb://", "not-a-join-string", "tb://YWJj"):
            with self.assertRaises(config.ConfigError):
                config.read_join(text)


class Validation(unittest.TestCase):
    def test_entry_defaults_need_ports(self):
        cfg = config.defaults()
        cfg.update({"role": "entry", "token": "x"})
        self.assertTrue(any("port" in item for item in config.validate(cfg)))

    def test_internal_port_is_rejected(self):
        cfg = config.defaults()
        cfg.update({"role": "entry", "token": "x", "ports": [{"public": 7500, "local": 7500}]})
        self.assertTrue(config.validate(cfg))

    def test_bad_role(self):
        cfg = config.defaults()
        cfg["role"] = "master"
        self.assertTrue(config.validate(cfg))


if __name__ == "__main__":
    unittest.main()
