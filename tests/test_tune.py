"""Hourly tuning: BBR must really be on, also inside the service sandbox."""

from __future__ import annotations

import subprocess
import unittest
from unittest import mock

from tb import service, tune


class LoadBbrTests(unittest.TestCase):
    def test_load_bbr_falls_back_to_sbin(self):
        calls = []

        def fake_run(cmd, timeout=60, check=False, input_text=None):
            calls.append(cmd)
            code = 0 if cmd[0] == "/sbin/modprobe" else 127
            return subprocess.CompletedProcess(cmd, code, "", "")

        with mock.patch.object(tune.util, "run", side_effect=fake_run):
            self.assertTrue(tune._load_bbr())
        self.assertEqual([cmd[0] for cmd in calls], ["modprobe", "/sbin/modprobe"])

    def test_load_bbr_reports_failure(self):
        result = subprocess.CompletedProcess(["modprobe"], 1, "", "denied")
        with mock.patch.object(tune.util, "run", return_value=result):
            self.assertFalse(tune._load_bbr())

    def test_current_cc_is_read_live(self):
        result = subprocess.CompletedProcess(["sysctl"], 0, "bbr\n", "")
        with mock.patch.object(tune.util, "run", return_value=result):
            self.assertEqual(tune._current_cc(), "bbr")


class ServiceUnitTests(unittest.TestCase):
    def test_unit_allows_module_loading(self):
        text = service.unit_text()
        self.assertIn("CAP_SYS_MODULE", text)
        self.assertIn("CapabilityBoundingSet=", text)


if __name__ == "__main__":
    unittest.main()
