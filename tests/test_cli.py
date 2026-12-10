"""End-to-end tests of the command line commands (no systemd, temp dirs)."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tb import cli, config as config_mod, service, util


def setup_args(**over):
    values = {
        "role": "entry",
        "node_id": 1,
        "tunnel_port": None,
        "protocol": None,
        "family": None,
        "ports": "443,8443",
        "peer": None,
        "peer6": None,
        "bind_addr": None,
        "advertise": "203.0.113.9",
        "advertise6": "",
        "split": None,
        "node1": None,
        "node2": None,
        "api_port": None,
        "health_port": None,
        "no_service": True,
    }
    values.update(over)
    return argparse.Namespace(**values)


class CliBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.saved = (
            util.ETC,
            util.TLS_DIR,
            util.STATE,
            util.LOGS,
            util.RUN,
            util.CONFIG_FILE,
            util.OPT,
        )
        util.ETC = root / "etc"
        util.TLS_DIR = util.ETC / "tls"
        util.STATE = root / "state"
        util.LOGS = root / "log"
        util.RUN = root / "run"
        util.CONFIG_FILE = util.ETC / "config.json"
        util.OPT = root / "opt"
        util.ensure_dirs()
        self.patches = [
            mock.patch.object(service, "available", return_value=False),
            mock.patch.object(util, "is_root", return_value=True),
        ]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in self.patches:
            item.stop()
        (
            util.ETC,
            util.TLS_DIR,
            util.STATE,
            util.LOGS,
            util.RUN,
            util.CONFIG_FILE,
            util.OPT,
        ) = self.saved
        self.tmp.cleanup()

    def run_cli(self, func, args):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            result = func(args)
        return result, buffer.getvalue()

    def cfg(self):
        return config_mod.load()

    def setup_entry(self, **over):
        return self.run_cli(cli.cmd_setup, setup_args(**over))


class EntrySetupTests(CliBase):
    def test_setup_writes_config_and_join(self):
        _, out = self.setup_entry(peer="203.0.113.10", split=60)
        cfg = self.cfg()
        self.assertEqual(cfg["role"], "entry")
        self.assertEqual(cfg["node_id"], 1)
        self.assertEqual([item["public"] for item in cfg["ports"]], [443, 8443])
        self.assertEqual(cfg["split"]["self_percent"], 60)
        self.assertEqual(cfg["peer"]["addr"], "203.0.113.10")
        self.assertTrue(cfg["token"])
        self.assertTrue((util.ETC / "frps.toml").is_file())
        self.assertTrue((util.ETC / "join.txt").is_file())
        self.assertIn("tb://", out)
        self.assertIn("Entry node is configured", out)

    def test_join_string_roundtrip(self):
        self.setup_entry()
        _, out = self.run_cli(cli.cmd_join_string, argparse.Namespace(advertise=None, advertise6=None))
        data = config_mod.read_join(out.strip().splitlines()[-1])
        self.assertEqual(data["node"], 1)
        self.assertEqual(data["ports"], [443, 8443])
        self.assertEqual(data["addr4"], "203.0.113.9")

    def test_join_uses_advertise6(self):
        self.setup_entry(advertise6="2001:db8::9")
        cfg = self.cfg()
        self.assertEqual(cfg["advertise6"], "2001:db8::9")
        text = config_mod.make_join(cfg, cfg["advertise"])
        data = config_mod.read_join(text)
        self.assertEqual(data["addr6"], "2001:db8::9")

    def test_tunnel_port_and_protocol(self):
        self.setup_entry(tunnel_port=7443, protocol="quic", family="6")
        cfg = self.cfg()
        self.assertEqual(cfg["tunnel_port"], 7443)
        self.assertEqual(cfg["protocol"], "quic")
        self.assertEqual(cfg["family"], "6")
        text = (util.ETC / "frps.toml").read_text(encoding="utf-8")
        self.assertIn("bindPort = 7443", text)
        self.assertIn("quicBindPort = 7443", text)

    def test_bad_port_list(self):
        with self.assertRaises(SystemExit):
            self.setup_entry(ports="443,443")

    def test_internal_port_is_rejected(self):
        with self.assertRaises(SystemExit):
            self.setup_entry(ports="443,20500")

    def test_missing_address(self):
        with mock.patch.object(cli, "detect_addr", return_value=""):
            with self.assertRaises(SystemExit):
                self.setup_entry(advertise="")

    def test_split_out_of_range(self):
        with self.assertRaises(SystemExit):
            self.setup_entry(split=150)

    def test_no_terminal_means_clear_error(self):
        args = argparse.Namespace(role=None, no_service=True)
        with self.assertRaises(SystemExit):
            self.run_cli(cli.cmd_setup, args)


class CommandTests(CliBase):
    def setUp(self):
        super().setUp()
        self.setup_entry(peer="203.0.113.10", split=60)

    def test_ports_change(self):
        _, out = self.run_cli(cli.cmd_ports, argparse.Namespace(ports="2053:12053,443"))
        cfg = self.cfg()
        self.assertEqual([item["public"] for item in cfg["ports"]], [443, 2053])
        self.assertEqual(cfg["ports"][1]["local"], 12053)
        self.assertIn("Ports set to", out)

    def test_split_change(self):
        self.run_cli(cli.cmd_split, argparse.Namespace(percent=40))
        self.assertEqual(self.cfg()["split"]["self_percent"], 40)
        with self.assertRaises(SystemExit):
            self.run_cli(cli.cmd_split, argparse.Namespace(percent=101))

    def test_failover_timing(self):
        _, out = self.run_cli(
            cli.cmd_failover,
            argparse.Namespace(interval=2, max_failures=3, recover=None),
        )
        cfg = self.cfg()
        self.assertEqual(cfg["failover"]["interval"], 2)
        self.assertEqual(cfg["failover"]["max_failures"], 3)
        self.assertIn("6s", out)

    def test_tunnel_change(self):
        self.run_cli(
            cli.cmd_tunnel,
            argparse.Namespace(
                port=7443,
                protocol="kcp",
                family="4",
                bind_addr=None,
                advertise=None,
                peer=None,
                peer6=None,
            ),
        )
        cfg = self.cfg()
        self.assertEqual(cfg["tunnel_port"], 7443)
        self.assertEqual(cfg["protocol"], "kcp")
        self.assertEqual(cfg["family"], "4")
        text = (util.ETC / "frps.toml").read_text(encoding="utf-8")
        self.assertIn("kcpBindPort = 7443", text)

    def test_tunnel_bad_port(self):
        with self.assertRaises(SystemExit):
            self.run_cli(
                cli.cmd_tunnel,
                argparse.Namespace(
                    port=70000,
                    protocol=None,
                    family=None,
                    bind_addr=None,
                    advertise=None,
                    peer=None,
                    peer6=None,
                ),
            )

    def test_status_json(self):
        _, out = self.run_cli(cli.cmd_status, argparse.Namespace(json=True))
        data = json.loads(out)
        self.assertEqual(data["role"], "entry")
        self.assertEqual(len(data["ports"]), 4)
        self.assertEqual(data["split"], 60)

    def test_split_needs_entry_role(self):
        cfg = self.cfg()
        cfg["role"] = "relay"
        config_mod.save(cfg)
        with self.assertRaises(SystemExit):
            self.run_cli(cli.cmd_split, argparse.Namespace(percent=50))

    def test_backup_and_restore(self):
        target = Path(self.tmp.name) / "backup.tar.gz"
        _, out = self.run_cli(cli.cmd_backup, argparse.Namespace(path=str(target)))
        self.assertTrue(target.is_file())
        self.assertIn("Backup written", out)
        cfg = self.cfg()
        cfg["split"]["self_percent"] = 11
        config_mod.save(cfg)
        self.run_cli(cli.cmd_restore, argparse.Namespace(path=str(target)))
        self.assertEqual(self.cfg()["split"]["self_percent"], 60)

    def test_restore_rejects_a_bad_file(self):
        bad = Path(self.tmp.name) / "bad.tar.gz"
        bad.write_bytes(b"not a tar")
        with self.assertRaises(SystemExit):
            self.run_cli(cli.cmd_restore, argparse.Namespace(path=str(bad)))


class RelayTests(CliBase):
    def _entry_join(self, node_id=1, advertise6=""):
        self.setup_entry(node_id=node_id, advertise="203.0.113.%d" % (8 + node_id), advertise6=advertise6)
        cfg = self.cfg()
        return config_mod.make_join(cfg, cfg["advertise"], advertise6=cfg["advertise6"])

    def test_relay_setup_and_join(self):
        join1 = self._entry_join(1)
        _, out = self.run_cli(
            cli.cmd_setup,
            setup_args(role="relay", node1=join1, ports=None),
        )
        cfg = self.cfg()
        self.assertEqual(cfg["role"], "relay")
        self.assertEqual(len(cfg["nodes"]), 1)
        self.assertTrue((util.ETC / "frpc-n1.toml").is_file())
        self.assertIn("Relay is configured", out)

    def test_relay_second_node_and_family(self):
        join1 = self._entry_join(1)
        join2 = self._entry_join(2, advertise6="2001:db8::12")
        self.run_cli(cli.cmd_setup, setup_args(role="relay", node1=join1))
        _, out = self.run_cli(
            cli.cmd_join,
            argparse.Namespace(join_string=join2, ports=None, family=None),
        )
        cfg = self.cfg()
        self.assertEqual(len(cfg["nodes"]), 2)
        self.assertEqual(cfg["nodes"][1]["family"], "6")
        self.assertIn("[2001:db8::12]:7100", out)
        text = (util.ETC / "frpc-n2.toml").read_text(encoding="utf-8")
        self.assertIn('serverAddr = "2001:db8::12"', text)

    def test_node_family_switch(self):
        join1 = self._entry_join(1, advertise6="2001:db8::11")
        self.run_cli(cli.cmd_setup, setup_args(role="relay", node1=join1))
        self.run_cli(cli.cmd_node_family, argparse.Namespace(node_id=1, family="6"))
        self.assertIn("2001:db8::11", (util.ETC / "frpc-n1.toml").read_text(encoding="utf-8"))
        self.run_cli(cli.cmd_node_family, argparse.Namespace(node_id=1, family="4"))
        self.assertIn("203.0.113.9", (util.ETC / "frpc-n1.toml").read_text(encoding="utf-8"))

    def test_node_family_without_address(self):
        join1 = self._entry_join(1)
        self.run_cli(cli.cmd_setup, setup_args(role="relay", node1=join1))
        with self.assertRaises(SystemExit):
            self.run_cli(cli.cmd_node_family, argparse.Namespace(node_id=1, family="6"))

    def test_remove_node(self):
        join1 = self._entry_join(1)
        self.run_cli(cli.cmd_setup, setup_args(role="relay", node1=join1))
        self.run_cli(cli.cmd_nodes, argparse.Namespace(remove=1))
        self.assertEqual(self.cfg()["nodes"], [])
        self.assertFalse((util.ETC / "frpc-n1.toml").exists())

    def test_bad_join_string(self):
        self.run_cli(cli.cmd_setup, setup_args(role="relay"))
        with self.assertRaises(SystemExit):
            self.run_cli(
                cli.cmd_join,
                argparse.Namespace(join_string="tb://not-valid", ports=None, family=None),
            )

    def test_join_port_mismatch(self):
        join1 = self._entry_join(1)
        self.run_cli(cli.cmd_setup, setup_args(role="relay"))
        with self.assertRaises(SystemExit):
            self.run_cli(
                cli.cmd_join,
                argparse.Namespace(join_string=join1, ports="443:18443", family=None),
            )


class ServiceCommandTests(CliBase):
    def test_start_and_stop(self):
        self.setup_entry()
        with mock.patch.object(service, "available", return_value=True), mock.patch.object(
            service, "start", return_value=True
        ) as start_call:
            _, out = self.run_cli(cli.cmd_start, argparse.Namespace())
        start_call.assert_called_once()
        self.assertIn("Service started", out)
        with mock.patch.object(service, "available", return_value=True), mock.patch.object(
            service, "stop", return_value=True
        ) as stop_call:
            _, out = self.run_cli(cli.cmd_stop, argparse.Namespace())
        stop_call.assert_called_once()
        self.assertIn("Service stopped", out)

    def test_enable_and_disable(self):
        self.setup_entry()
        with mock.patch.object(service, "available", return_value=True), mock.patch.object(
            service, "enable", return_value=True
        ) as enable_call:
            _, out = self.run_cli(cli.cmd_enable, argparse.Namespace())
        enable_call.assert_called_once()
        self.assertIn("start at boot", out)
        with mock.patch.object(service, "available", return_value=True), mock.patch.object(
            service, "disable", return_value=True
        ) as disable_call:
            _, out = self.run_cli(cli.cmd_disable, argparse.Namespace())
        disable_call.assert_called_once()
        self.assertIn("not start at boot", out)

    def test_service_commands_are_in_the_parser(self):
        parser = cli.build_parser()
        for name in ("start", "stop", "restart", "enable", "disable"):
            args = parser.parse_args([name])
            self.assertTrue(hasattr(args, "func"))


class SafetyTests(CliBase):
    def test_uninstall_needs_confirmation(self):
        self.setup_entry()
        with mock.patch.object(cli, "ask_bool", return_value=False):
            _, out = self.run_cli(cli.cmd_uninstall, argparse.Namespace(yes=False))
        self.assertIn("Cancelled", out)
        self.assertTrue(self.cfg()["role"])

    def test_no_config_is_reported(self):
        with self.assertRaises(SystemExit):
            self.run_cli(cli.cmd_ports, argparse.Namespace(ports="443"))

    def test_render_commands(self):
        self.setup_entry(peer="203.0.113.10")
        _, gate = self.run_cli(cli.cmd_render, argparse.Namespace(what="gate"))
        self.assertIn("numgen random mod 100", gate)
        self.assertIn("dnat ip to ", gate)
        self.assertIn(":20000", gate)
        self.assertIn("meta mark 0x5442", gate)
        _, sysctl = self.run_cli(cli.cmd_render, argparse.Namespace(what="sysctl"))
        self.assertIn("net.core.rmem_max", sysctl)


if __name__ == "__main__":
    unittest.main()
