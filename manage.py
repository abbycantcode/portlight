#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Install, remove or package Portlight."""

from __future__ import annotations

import argparse
import ast
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
META = json.loads((SRC / "metadata.json").read_text())
UUID = META["uuid"]
VERSION = META["version-name"]
APP_ID = "org.portlight.Tray"
PANEL_FILES = (
    "metadata.json",
    "extension.js",
    "stylesheet.css",
    "ports.py",
    "icons/portlight-symbolic.svg",
    "icons/portlight.svg",
)
TRAY_FILES = (
    "metadata.json",
    "window.py",
    "window.qss",
    "ports.py",
    "icons/portlight.png",
)
# Only these files may enter the source release, even in a developer's checkout.
SOURCE_FILES = {
    ".github/workflows/check.yml",
    ".gitignore",
    "CONTRIBUTING.md",
    "LICENSE",
    "Makefile",
    "README.md",
    "SECURITY.md",
    "docs/desktop.png",
    "docs/guide.md",
    "docs/panel.png",
    "manage.py",
    "portlight",
    "tests/fixture.py",
    "tests/gnome.sh",
    "tests/panel.js",
    "tests/test_install.py",
    "tests/test_package.py",
    "tests/test_ports.py",
    "tests/test_window.py",
    *("src/" + name for name in PANEL_FILES + TRAY_FILES),
}
EXECUTABLES = {"manage.py", "portlight", "tests/gnome.sh"}

DATA = Path(os.environ.get("XDG_DATA_HOME", ""))
if not DATA.is_absolute():
    DATA = Path.home() / ".local/share"
PANEL = DATA / "gnome-shell/extensions" / UUID
APP = DATA / "portlight"
COMMAND = Path.home() / ".local/bin/portlight"
DESKTOP = DATA / f"applications/{APP_ID}.desktop"
MARKER = ".portlight-installed"
SIGNATURE = b"Installed by Portlight"


def atomic_write(path: Path, data: bytes, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            tmp.chmod(mode)
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def supported_shell():
    if "gnome" not in os.environ.get("XDG_CURRENT_DESKTOP", "").casefold():
        return False
    try:
        version = subprocess.check_output(
            ["gnome-shell", "--version"], text=True, timeout=3
        )
    except (OSError, subprocess.SubprocessError):
        return False
    major = re.search(r"\d+", version)
    return major and major.group() in META["shell-version"]


def set_panel_enabled(enabled: bool):
    """Preserve other extensions, even before Shell discovers Portlight."""
    if not shutil.which("gsettings"):
        return False
    try:
        for key in ("disabled-extensions", "enabled-extensions"):
            args = ["org.gnome.shell", key]
            value = subprocess.check_output(
                ["gsettings", "get", *args],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=3,
            )
            existing = ast.literal_eval(value.strip().removeprefix("@as "))
            if not isinstance(existing, list) or not all(
                isinstance(s, str) for s in existing
            ):
                return False
            result = [x for x in existing if x != UUID]
            if key == "enabled-extensions" and enabled:
                if UUID in existing:
                    continue
                result.append(UUID)
            if result != existing:
                subprocess.run(
                    ["gsettings", "set", *args, repr(result)], check=True, timeout=3
                )
        return True
    except (OSError, SyntaxError, ValueError, subprocess.SubprocessError):
        return False


def is_managed(folder: Path) -> bool:
    marker = folder / MARKER
    return (
        not folder.is_symlink()
        and not marker.is_symlink()
        and marker.is_file()
        and marker.read_bytes().strip() == SIGNATURE
    )


def check_target(folder: Path):
    if folder.is_symlink() or (folder.exists() and not is_managed(folder)):
        raise SystemExit(f"Refusing to overwrite an unmanaged installation at {folder}")
    if (folder / "icons").is_symlink():
        raise SystemExit(f"Refusing to follow an icons symlink in {folder}")


def managed_launcher(path: Path) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    with path.open("rb") as stream:
        stream.readline(512)
        return stream.readline(512).strip() == b"# " + SIGNATURE


def check_launcher(path):
    if path.is_symlink() or (path.exists() and not managed_launcher(path)):
        raise SystemExit(f"Refusing to overwrite an unrelated launcher at {path}")


def install_tree(folder, names):
    atomic_write(folder / MARKER, SIGNATURE + b"\n")
    for name in names:
        atomic_write(folder / name, (SRC / name).read_bytes())
    atomic_write(folder / "LICENSE", (ROOT / "LICENSE").read_bytes())


def desktop_entry():
    # Desktop entries have different quoting rules from shell scripts.
    path = str(COMMAND)
    if any(char in path or char in str(APP) for char in "\r\n"):
        raise SystemExit("An application launcher cannot contain newlines in its path.")
    for char in ("\\", '"', "`", "$"):
        path = path.replace(char, "\\" + char)
    path = path.replace("\\", "\\\\").replace("%", "%%")
    icon = str(APP / "icons/portlight.png").replace("\\", "\\\\")
    return f"""[Desktop Entry]
# Installed by Portlight
Type=Application
Name=Portlight
GenericName=Listening port manager
Comment=Find listening ports and stop your local servers
Exec="{path}"
Icon={icon}
Terminal=false
Categories=System;Monitor;
Keywords=port;socket;listen;server;TCP;UDP;process;
StartupWMClass=Portlight
StartupNotify=false
"""


def install(args):
    panel = args.panel_only or (not args.tray_only and supported_shell())
    tray = not args.panel_only
    if tray:
        check = subprocess.run(
            [sys.executable, "-IB", "-c", "from PyQt6 import QtWidgets, QtDBus"],
            capture_output=True,
        )
        if check.returncode and panel and not args.tray_only:
            print("PyQt6 unavailable. Installing the native GNOME panel only.")
            tray = False
        elif check.returncode:
            raise SystemExit(
                "The desktop app needs PyQt6. On Ubuntu install python3-pyqt6."
            )
    if panel:
        check_target(PANEL)
    if tray:
        check_target(APP)
        for file in (COMMAND, DESKTOP):
            check_launcher(file)
        entry = desktop_entry()
        command = shlex.join([sys.executable, "-IB", str(APP / "window.py")])
        script = f'#!/bin/sh\n# Installed by Portlight\nexec {command} "$@"\n'
        install_tree(APP, TRAY_FILES)
        atomic_write(COMMAND, script.encode(), 0o755)
        atomic_write(DESKTOP, entry.encode())
        print(f"Open Portlight from Applications or run {COMMAND}")
    if panel:
        install_tree(PANEL, PANEL_FILES)
        if not args.no_enable and set_panel_enabled(True):
            print("Sign out and back in to load Portlight in the GNOME panel.")
        else:
            print("Sign out and back in, then enable Portlight in Extensions.")
    print("To remove Portlight, run ./manage.py uninstall")


def remove_tree(folder, names):
    for name in (*names, "LICENSE", MARKER):
        (folder / name).unlink(missing_ok=True)
    for directory in (folder / "icons", folder):
        if directory.is_dir() and not any(directory.iterdir()):
            directory.rmdir()


def uninstall(args):
    if not args.tray_only and is_managed(PANEL):
        check_target(PANEL)
        if not set_panel_enabled(False):
            print("Check GNOME Extensions. Portlight could not update its settings.")
        remove_tree(PANEL, PANEL_FILES)
        print("Removed the GNOME panel.")
    if not args.panel_only and is_managed(APP):
        check_target(APP)
        if (APP / "window.py").is_file() and (
            os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
        ):
            try:
                subprocess.run(
                    [sys.executable, "-IB", str(SRC / "window.py"), "--quit"],
                    check=True,
                    timeout=4,
                    capture_output=True,
                )
            except (OSError, subprocess.SubprocessError):
                print("If the old tray is running, choose Quit Portlight.")
        for file in (DESKTOP, COMMAND):
            if managed_launcher(file):
                file.unlink()
        remove_tree(APP, TRAY_FILES)
        print("Removed the desktop app and launchers.")


def write_panel(bundle: Path):
    with zipfile.ZipFile(bundle, "w") as archive:
        for name in (*PANEL_FILES, "LICENSE"):
            path = (ROOT if name == "LICENSE" else SRC) / name
            info = zipfile.ZipInfo(name)
            info.external_attr = 0o100644 << 16
            archive.writestr(
                info, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED
            )


def write_source(archive: Path):
    with (
        archive.open("wb") as dest,
        gzip.GzipFile(filename="", mode="wb", fileobj=dest, mtime=0) as gz,
        tarfile.open(fileobj=gz, mode="w") as tar,
    ):
        for name in sorted(SOURCE_FILES):
            data = (ROOT / name).read_bytes()
            entry = tarfile.TarInfo(f"portlight-{VERSION}/{name}")
            entry.mode = 0o755 if name in EXECUTABLES else 0o644
            entry.size = len(data)
            tar.addfile(entry, io.BytesIO(data))


def package():
    for name in sorted(SOURCE_FILES):
        path = ROOT / name
        if not path.is_file() or path.resolve() != path:
            raise SystemExit(f"Missing file or symlink in release sources: {name}")
    out = ROOT / "dist"
    if out.is_symlink():
        raise SystemExit("Refusing to write releases through a dist symlink.")
    out.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as folder:
        bundle = Path(folder) / "portlight-gnome.shell-extension.zip"
        source = Path(folder) / f"portlight-{VERSION}.tar.gz"
        write_panel(bundle)
        write_source(source)
        sums = Path(folder) / "SHA256SUMS"
        sums.write_text(
            "".join(
                f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n"
                for path in (source, bundle)
            )
        )
        for path in (source, bundle, sums):
            print(path.replace(out / path.name))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("install", "uninstall"):
        cmd = commands.add_parser(name)
        group = cmd.add_mutually_exclusive_group()
        group.add_argument(
            "--panel-only", action="store_true", help="GNOME extension only"
        )
        group.add_argument("--tray-only", action="store_true", help="desktop app only")
        if name == "install":
            cmd.add_argument(
                "--no-enable", action="store_true", help="leave GNOME settings alone"
            )
    commands.add_parser("package")
    args = parser.parse_args()
    if args.command == "package":
        package()
    elif os.geteuid() == 0:
        parser.error("This is a per-user installation. Please run without sudo.")
    elif args.command == "install":
        install(args)
    else:
        uninstall(args)


if __name__ == "__main__":
    main()
