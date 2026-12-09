"""Unit tests for per-node tunnel address family selection."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tb import config, render, util


class NodeFamilyTests(unittest.TestCase):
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

    def tearDown(self):
        util.ETC, util.TLS_DIR, util.STATE, util.LOGS, util.RUN = self.saved
        self.tmp.cleanup()

    def _entry(self, node_id=2, v4="198.51.100.7", v6="2001:db8::7"):
        cfg = config.defaults()
        cfg.update(
            {
                "role": "entry",
                "node_id": node_id,
                "token": "tok",
                "health_token": "h",
                "api_password": "a",
                "ports": config.parse_ports("443"),
            }
        )
        cfg["advertise"] = v4
        cfg["advertise6"] = v6
        return cfg

    def _relay(self, join_text):
        relay = config.defaults()
        relay["role"] = "relay"
        return config.add_node(relay, config.read_join(join_text))

    def test_join_carries_both_addresses(self):
        data = config.read_join(config.make_join(self._entry(), "198.51.100.7"))
        self.assertEqual(data["addr4"], "198.51.100.7")
        self.assertEqual(data["addr6"], "2001:db8::7")
        self.assertEqual(data["addr"], "198.51.100.7")

    def test_node_two_defaults_to_ipv6(self):
        relay = self._relay(config.make_join(self._entry(), "198.51.100.7"))
        self.assertEqual(relay["nodes"][0]["family"], "6")
        self.assertEqual(config.node_addr(relay["nodes"][0]), "2001:db8::7")

    def test_node_one_defaults_to_ipv4(self):
        relay = self._relay(config.make_join(self._entry(node_id=1), "198.51.100.7"))
        self.assertEqual(relay["nodes"][0]["family"], "4")
        self.assertEqual(config.node_addr(relay["nodes"][0]), "198.51.100.7")

    def test_node_two_without_ipv6_uses_ipv4(self):
        relay = self._relay(config.make_join(self._entry(v6=""), "198.51.100.7"))
        self.assertEqual(relay["nodes"][0]["family"], "4")

    def test_switch_family(self):
        cfg = self._relay(config.make_join(self._entry(node_id=1), "198.51.100.7"))
        cfg = config.set_node_family(cfg, 1, "6")
        self.assertEqual(cfg["nodes"][0]["family"], "6")
        self.assertEqual(cfg["nodes"][0]["addr"], "2001:db8::7")
        cfg = config.set_node_family(cfg, 1, "4")
        self.assertEqual(cfg["nodes"][0]["addr"], "198.51.100.7")

    def test_switch_family_without_address(self):
        cfg = self._relay(config.make_join(self._entry(v6=""), "198.51.100.7"))
        with self.assertRaises(config.ConfigError):
            config.set_node_family(cfg, 2, "6")

    def test_join_with_explicit_family(self):
        data = config.read_join(config.make_join(self._entry(node_id=1), "198.51.100.7"))
        relay = config.defaults()
        relay = config.add_node(relay, data, family="6")
        self.assertEqual(relay["nodes"][0]["family"], "6")

    def test_frpc_uses_the_selected_address(self):
        join_text = config.make_join(self._entry(node_id=2), "198.51.100.7")
        relay = self._relay(join_text)
        text = render.frpc_config(relay, relay["nodes"][0])
        self.assertIn('serverAddr = "2001:db8::7"', text)
        relay = config.set_node_family(relay, 2, "4")
        text = render.frpc_config(relay, relay["nodes"][0])
        self.assertIn('serverAddr = "198.51.100.7"', text)

    def test_frpc_reports_a_missing_address(self):
        join_text = config.make_join(self._entry(v6=""), "198.51.100.7")
        relay = self._relay(join_text)
        node = dict(relay["nodes"][0])
        node["family"] = "6"
        with self.assertRaises(config.ConfigError):
            render.frpc_config(relay, node)

    def test_ipv6_only_node(self):
        cfg = self._entry(node_id=1, v4="")
        join_text = config.make_join(cfg, "")
        data = config.read_join(join_text)
        self.assertEqual(data["addr4"], "")
        relay = config.defaults()
        relay = config.add_node(relay, data)
        self.assertEqual(relay["nodes"][0]["family"], "6")


if __name__ == "__main__":
    unittest.main()
