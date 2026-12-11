"""The interactive menu must list every option before it waits for input."""

from __future__ import annotations

import contextlib
import io
import unittest
from unittest import mock

from tb import cli

import test_cli


class MenuTests(test_cli.CliBase):
    def test_menu_prints_every_option(self):
        self.setup_entry()
        buffer = io.StringIO()
        with mock.patch.object(cli, "ask", side_effect=["0"]), contextlib.redirect_stdout(buffer):
            self.assertEqual(cli.menu(), 0)
        out = buffer.getvalue()
        self.assertIn("1) Show status and path health", out)
        self.assertIn("3) Change the tunneled ports", out)
        self.assertIn("9) Show logs", out)
        self.assertIn("12) Uninstall TwinBridge", out)
        self.assertIn("0) Exit", out)


if __name__ == "__main__":
    unittest.main()
