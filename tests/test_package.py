# SPDX-License-Identifier: GPL-3.0-or-later
"""Check the two release archives without touching the checkout's dist directory."""

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import manage  # noqa: E402


class PackageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.dist = self.root / "dist"
        for name in manage.SOURCE_FILES:
            dest = self.root / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, dest)

    def package(self, check=True):
        return subprocess.run(
            [sys.executable, "-IB", "manage.py", "package"],
            cwd=self.root,
            capture_output=True,
            text=True,
            timeout=10,
            check=check,
        )

    def test_archives_match_sources_and_exclude_unrelated_files(self):
        (self.root / "docs/private.png").write_bytes(b"private")
        (self.root / "tests/local.py").write_bytes(b"local")
        self.package()
        archive = self.dist / f"portlight-{manage.VERSION}.tar.gz"
        bundle = self.dist / "portlight-gnome.shell-extension.zip"
        with tarfile.open(archive) as tar:
            for member in tar:
                prefix, name = member.name.split("/", 1)
                self.assertEqual(prefix, f"portlight-{manage.VERSION}")
                self.assertIn(name, manage.SOURCE_FILES)
                self.assertTrue(member.isfile())
                self.assertEqual(member.mode & 0o111 != 0, name in manage.EXECUTABLES)
                self.assertEqual(
                    tar.extractfile(member).read(), (ROOT / name).read_bytes()
                )
            self.assertEqual(len(tar.getmembers()), len(manage.SOURCE_FILES))
        with zipfile.ZipFile(bundle) as panel:
            self.assertCountEqual(panel.namelist(), [*manage.PANEL_FILES, "LICENSE"])
            self.assertEqual(json.loads(panel.read("metadata.json")), manage.META)
            self.assertEqual(panel.read("LICENSE"), (ROOT / "LICENSE").read_bytes())
            for name in manage.PANEL_FILES:
                self.assertEqual(panel.read(name), (ROOT / "src" / name).read_bytes())
        sums = (self.dist / "SHA256SUMS").read_text().splitlines()
        self.assertEqual(
            sums,
            [
                f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}"
                for path in (archive, bundle)
            ],
        )
        self.package()
        self.assertEqual(sums, (self.dist / "SHA256SUMS").read_text().splitlines())

    def test_refuses_symlinks_in_release_sources(self):
        path = self.root / "docs/panel.png"
        path.unlink()
        path.symlink_to(ROOT / "docs/panel.png")
        result = self.package(check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("docs/panel.png", result.stderr)
        self.assertFalse(self.dist.exists())


if __name__ == "__main__":
    unittest.main()
