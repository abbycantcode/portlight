# SPDX-License-Identifier: GPL-3.0-or-later
"""Install only into private XDG directories with an isolated settings backend."""

import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
META = json.loads((ROOT / "src/metadata.json").read_text())
UUID = META["uuid"]


@unittest.skipIf(os.geteuid() == 0, "per-user installation refuses root")
class InstallerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="Portlight test ")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.env = dict(
            PATH=os.environ["PATH"],
            HOME=temp.name,
            LANG="C.UTF-8",
            XDG_DATA_HOME=str(self.home / "data files"),
            XDG_CONFIG_HOME=str(self.home / "config"),
            XDG_CURRENT_DESKTOP="GNOME",
            GSETTINGS_BACKEND="keyfile",
        )
        self.data = Path(self.env["XDG_DATA_HOME"])
        self.panel = self.data / "gnome-shell/extensions" / UUID
        self.desktop = self.data / "applications/org.portlight.Tray.desktop"
        self.command = self.home / ".local/bin/portlight"

    def manage(self, *args, check=True):
        return subprocess.run(
            [sys.executable, "-IB", ROOT / "manage.py", *args],
            cwd=self.home,
            env=self.env,
            capture_output=True,
            check=check,
            text=True,
            timeout=10,
        )

    def test_extension_only(self):
        self.manage("install", "--panel-only", "--no-enable")
        self.assertTrue((self.panel / "ports.py").is_file())
        self.assertFalse((self.panel / "window.py").exists())
        self.assertFalse(self.command.exists())
        self.manage("uninstall", "--panel-only")
        self.assertFalse(self.panel.exists())

    @unittest.skipUnless(shutil.which("gsettings"), "needs gsettings")
    def test_extension_settings_preserved(self):
        def settings(*args):
            return subprocess.run(
                ["gsettings", *args],
                env=self.env,
                text=True,
                capture_output=True,
                timeout=4,
            )

        other = "['other-extension@local']"
        if settings("set", "org.gnome.shell", "enabled-extensions", other).returncode:
            self.skipTest("GNOME Shell schema is not installed")
        self.manage("install", "--panel-only")
        self.manage("install", "--panel-only")
        active = settings("get", "org.gnome.shell", "enabled-extensions").stdout
        self.assertEqual(active.count(UUID), 1)
        self.assertIn("other-extension@local", active)
        self.manage("uninstall")
        self.assertEqual(
            settings("get", "org.gnome.shell", "enabled-extensions").stdout.strip(),
            other,
        )

    @unittest.skipUnless(importlib.util.find_spec("PyQt6"), "needs PyQt6")
    def test_desktop_round_trip_and_foreign_file(self):
        self.command.parent.mkdir(parents=True)
        self.command.touch()
        refused = self.manage("install", "--tray-only", check=False)
        self.assertIn("Refusing", refused.stderr)
        self.assertEqual(self.command.read_bytes(), b"")
        self.command.unlink()
        for _ in range(2):
            self.manage("install", "--tray-only")
        self.assertTrue(self.desktop.is_file())
        self.assertFalse(self.panel.exists())
        if shutil.which("desktop-file-validate"):
            subprocess.run(
                ["desktop-file-validate", self.desktop], env=self.env, check=True
            )
        version = subprocess.check_output(
            [self.command, "--version"], env=self.env, text=True
        )
        self.assertEqual(version.strip(), f"Portlight {META['version-name']}")
        self.command.write_text("another command")
        extra = self.data / "portlight/notes.txt"
        extra.write_text("preserve")
        self.manage("uninstall")
        self.assertFalse(self.desktop.exists())
        self.assertEqual(extra.read_text(), "preserve")
        self.assertEqual(self.command.read_text(), "another command")

    def test_relative_data_home_uses_xdg_default(self):
        self.env["XDG_DATA_HOME"] = "relative"
        self.manage("install", "--panel-only", "--no-enable")
        default = self.home / ".local/share/gnome-shell/extensions" / UUID
        self.assertTrue((default / "ports.py").is_file())
        self.assertFalse((self.home / "relative").exists())
        self.manage("uninstall")
        self.assertFalse(default.exists())

    def test_symlinked_install_marker_does_not_grant_ownership(self):
        self.panel.mkdir(parents=True)
        target = self.home / "foreign"
        target.write_text("Installed by Portlight\n")
        marker = self.panel / ".portlight-installed"
        marker.symlink_to(target)
        result = self.manage("install", "--panel-only", "--no-enable", check=False)
        self.assertIn("Refusing", result.stderr)
        self.manage("uninstall")
        self.assertTrue(marker.is_symlink())
        self.assertEqual(target.read_text(), "Installed by Portlight\n")

    def test_refuse_icons_symlink_on_update_and_uninstall(self):
        self.manage("install", "--panel-only", "--no-enable")
        icons = self.panel / "icons"
        other = self.home / "unrelated"
        icons.rename(other)
        icons.symlink_to(other)
        for cmd in ("install", "uninstall"):
            result = self.manage(cmd, "--panel-only", check=False)
            self.assertIn("Refusing", result.stderr)
        self.assertTrue((other / "portlight.svg").exists())

    @unittest.skipUnless(importlib.util.find_spec("PyQt6"), "needs PyQt6")
    def test_reject_multiline_desktop_paths_before_install(self):
        self.env["XDG_DATA_HOME"] = f"{self.home}/data\nfield"
        result = self.manage("install", "--tray-only", check=False)
        self.assertIn("newlines", result.stderr)
        self.assertFalse(self.command.exists())

    def test_unmanaged_extension_is_untouched(self):
        self.panel.mkdir(parents=True)
        file = self.panel / "metadata.json"
        file.write_text("something else")
        result = self.manage("install", "--panel-only", "--no-enable", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.manage("uninstall")
        self.assertEqual(file.read_text(), "something else")


if __name__ == "__main__":
    unittest.main()
