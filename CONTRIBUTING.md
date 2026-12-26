# Contributing to Portlight

For a bug, [open an issue](https://github.com/abbycantcode/portlight/issues/new) with your distribution, desktop version, session type (X11 or Wayland), installation method and steps to reproduce. Include what happened and what you expected. Remove usernames, addresses and unrelated processes from screenshots. Please [report security problems privately](SECURITY.md).

## Where to make a change

| File | Purpose |
| --- | --- |
| `src/ports.py` | Read the Linux socket tables, identify owners and handle stop requests. |
| `src/extension.js` and `src/stylesheet.css` | GNOME panel menu. |
| `src/window.py` and `src/window.qss` | Qt tray, window and session bus commands. |
| `src/metadata.json` | Extension identity, supported Shell versions and release version. |
| `manage.py` | Per-user installation, removal and release file lists. |

Both interfaces start `python3 -IS` for each scan or action. The helper reads the [kernel socket tables](https://www.kernel.org/doc/html/latest/networking/proc_net_tcp.html) and matches socket inodes against `/proc/<pid>/fd`. Process cgroups and optional [ss](https://man7.org/linux/man-pages/man8/ss.8.html) output supply unit names for display.

A stop request carries the selected row on standard input. The helper opens a [process file descriptor](https://man7.org/linux/man-pages/man2/pidfd_send_signal.2.html), then checks the socket, process start time, name, user IDs and other listeners. Keep these checks in the helper. The session bus only accepts commands to show, toggle or quit the window.

## Run the tests

Use a regular Linux account with Python 3.10 or later. Install PyQt6 with QtDBus and QtTest for the window tests. On Ubuntu, `python3-pyqt6` provides these modules.

```sh
make test
make check
make test-gnome
```

`make test` runs the Python tests, including loopback servers, the installer and Qt controls. Tests may signal only child processes they started. `make check` also checks JavaScript syntax with Node.js and Python style with Ruff.

`make test-gnome` builds the release ZIP and runs a headless Wayland session. It needs GNOME Shell, `gnome-extensions`, `dbus-run-session`, `gsettings` and a working software renderer. The test uses a temporary home and private bus. It replaces the helper **in that installation only** with `tests/fixture.py`, which returns sample data and sends no signals.

For interface changes, also try keyboard navigation, long addresses, empty searches and shared sockets. Check that closing the list stops polling and that a refresh cannot move rows under a confirmation.

## Prepare a release

Update `version-name` and increment `version` in `src/metadata.json`. If you added files, check the archive lists in `manage.py`. Run the tests above, then

```sh
make package
(cd dist && sha256sum -c SHA256SUMS)
```

Extract the source tarball in a clean directory. Run its tests and try installing and removing both components. Check the ZIP in every Shell version listed in the metadata before tagging the tested commit. Publish the tarball, extension ZIP and checksum file together.
