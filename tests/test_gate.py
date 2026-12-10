"""Unit tests for the failover decision logic."""

from __future__ import annotations

import unittest

from tb import config, gate


def make_cfg(peer="5.6.7.8", ports="443,8443", percent=60, max_failures=3, recover=2):
    cfg = config.defaults()
    cfg.update(
        {
            "role": "entry",
            "node_id": 1,
            "token": "x",
            "health_token": "h",
            "ports": config.parse_ports(ports),
        }
    )
    cfg["split"]["self_percent"] = percent
    cfg["failover"] = {
        "interval": 3,
        "max_failures": max_failures,
        "recover_successes": recover,
    }
    if peer:
        cfg = config.set_peer(cfg, addr=peer)
    return cfg


def snapshot(cfg, tcp=True, udp=True, shift=0):
    out = {}
    for slot in config.slots(cfg["ports"]):
        out[(slot["public"], slot["proto"])] = {
            "up": tcp if slot["proto"] == "tcp" else udp,
            "index": slot["index"] + shift,
        }
    return out


class StabilityTests(unittest.TestCase):
    def test_three_failures_are_needed(self):
        stable = gate.Stability(max_failures=3, recover_successes=2)
        key = (443, "tcp")
        self.assertTrue(stable.update(key, False))
        self.assertTrue(stable.update(key, False))
        self.assertFalse(stable.update(key, False))
        self.assertFalse(stable.is_up(key))

    def test_one_success_is_not_enough_to_recover(self):
        stable = gate.Stability(max_failures=1, recover_successes=2)
        key = (443, "tcp")
        stable.update(key, False)
        self.assertFalse(stable.update(key, True))
        self.assertTrue(stable.update(key, True))

    def test_success_resets_failures(self):
        stable = gate.Stability(max_failures=3, recover_successes=2)
        key = (443, "udp")
        stable.update(key, False)
        stable.update(key, False)
        stable.update(key, True)
        stable.update(key, False)
        self.assertTrue(stable.update(key, False))
        self.assertTrue(stable.is_up(key))

    def test_unknown_key_starts_up(self):
        self.assertTrue(gate.Stability().is_up((443, "tcp")))


class DecideTests(unittest.TestCase):
    def test_both_paths_up(self):
        cfg = make_cfg(percent=60)
        stability = gate.Stability()
        result = gate.decide(cfg, snapshot(cfg), snapshot(cfg), stability)
        entry = result[(443, "tcp")]
        self.assertTrue(entry["own"])
        self.assertTrue(entry["peer"])
        self.assertEqual(entry["percent"], 60)
        self.assertEqual(entry["own_port"], 20000)
        self.assertEqual(entry["peer_port"], 21000)

    def test_udp_slots_are_separate(self):
        cfg = make_cfg()
        result = gate.decide(cfg, snapshot(cfg), snapshot(cfg), gate.Stability())
        self.assertEqual(result[(443, "udp")]["own_port"], 20001)
        self.assertEqual(result[(443, "udp")]["peer_port"], 21001)
        self.assertEqual(result[(8443, "tcp")]["own_port"], 20002)

    def test_own_path_down(self):
        cfg = make_cfg(max_failures=1)
        result = gate.decide(cfg, snapshot(cfg, tcp=False), snapshot(cfg), gate.Stability(max_failures=1))
        entry = result[(443, "tcp")]
        self.assertFalse(entry["own"])
        self.assertTrue(entry["peer"])

    def test_peer_path_down(self):
        cfg = make_cfg(max_failures=1)
        result = gate.decide(cfg, snapshot(cfg), snapshot(cfg, tcp=False), gate.Stability(max_failures=1))
        entry = result[(443, "tcp")]
        self.assertTrue(entry["own"])
        self.assertFalse(entry["peer"])

    def test_no_peer_means_own_only(self):
        cfg = make_cfg(peer=None)
        result = gate.decide(cfg, snapshot(cfg), {}, gate.Stability())
        for entry in result.values():
            self.assertTrue(entry["own"])
            self.assertFalse(entry["peer"])

    def test_peer_index_is_used_for_the_target_port(self):
        cfg = make_cfg()
        peer = snapshot(cfg, shift=4)
        result = gate.decide(cfg, snapshot(cfg), peer, gate.Stability())
        self.assertEqual(result[(443, "tcp")]["peer_port"], 21004)

    def test_flapping_does_not_move_traffic(self):
        cfg = make_cfg(max_failures=3)
        stability = gate.Stability(3, 2)
        result = gate.decide(cfg, snapshot(cfg, tcp=False), snapshot(cfg), stability)
        self.assertTrue(result[(443, "tcp")]["own"])
        result = gate.decide(cfg, snapshot(cfg), snapshot(cfg), stability)
        self.assertTrue(result[(443, "tcp")]["own"])

    def test_percent_override(self):
        cfg = make_cfg(percent=60)
        result = gate.decide(cfg, snapshot(cfg), snapshot(cfg), gate.Stability(), percent=25)
        self.assertEqual(result[(443, "tcp")]["percent"], 25)


class LocalAddrTests(unittest.TestCase):
    def test_ruleset_uses_the_given_local_address(self):
        cfg = make_cfg()
        result = gate.decide(cfg, snapshot(cfg), snapshot(cfg), gate.Stability())
        text = gate.ruleset(cfg, result, own_addrs={4: "192.0.2.7"})
        self.assertIn("dnat ip to 192.0.2.7:20000", text)
        self.assertIn("dnat ip to 192.0.2.7:20001", text)
        self.assertNotIn("dnat ip to 127.0.0.1", text)


class PeerParsingTests(unittest.TestCase):
    def test_peer_snapshot_without_peer(self):
        cfg = make_cfg(peer=None)
        reachable, data = gate.peer_snapshot(cfg)
        self.assertFalse(reachable)
        self.assertEqual(data, {})


if __name__ == "__main__":
    unittest.main()
