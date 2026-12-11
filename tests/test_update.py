"""`amir update` must accept the release bundle, which has a version folder."""

from __future__ import annotations

import argparse
import io
import shutil
import tarfile
import unittest
from unittest import mock

from tb import cli, util

import test_cli


class _Release:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, *_args):
        return b'{"tag_name": "v1.0.9"}'


class UpdateTests(test_cli.CliBase):
    def test_update_extracts_the_version_folder(self):
        self.setup_entry()
        archive = test_cli.Path(self.tmp.name) / "bundle.tar.gz"
        with tarfile.open(str(archive), "w:gz") as bundle:
            for name, payload in (
                ("twinbridge-1.0.9/tb/cli.py", b"# code\n"),
                ("twinbridge-1.0.9/VERSION", b"1.0.9\n"),
            ):
                info = tarfile.TarInfo(name)
                info.size = len(payload)
                bundle.addfile(info, io.BytesIO(payload))

        def fake_download(_url, path):
            shutil.copyfile(str(archive), str(path))

        with mock.patch.object(cli, "_download", side_effect=fake_download), mock.patch.object(
            cli.urllib.request, "urlopen", return_value=_Release()
        ), mock.patch.object(cli, "reload", return_value=None), mock.patch.object(
            cli.service, "available", return_value=False
        ):
            result = cli.cmd_update(argparse.Namespace(force=False))

        self.assertEqual(result, 0)
        self.assertTrue((util.OPT / "tb" / "cli.py").is_file())
        self.assertEqual((util.OPT / "VERSION").read_text().strip(), "1.0.9")


if __name__ == "__main__":
    unittest.main()
