# Portlight

Portlight shows which processes use your TCP and UDP ports. Open the GNOME panel or Linux system tray, type a port such as `5173`, and click **Stop** to shut down your server.

[Download the GNOME extension](https://github.com/abbycantcode/portlight/releases/latest/download/portlight-gnome.shell-extension.zip) · [Install the standalone app](#standalone-app) · [Release notes](https://github.com/abbycantcode/portlight/releases/latest)

<p align="center">
  <img src="docs/panel.png" width="390" alt="Portlight in GNOME showing Vite on TCP port 5173, a Stop button beside it and a lock beside PostgreSQL">
</p>

The screenshot uses sample listeners. [See the standalone window](docs/desktop.png).

## GNOME Shell 46–50

You need Linux and Python 3.10 or later. In the folder where you saved the ZIP, run

```sh
gnome-extensions install portlight-gnome.shell-extension.zip
```

Sign out and back in, then turn on **Portlight** in Extensions. Click the socket icon in the panel to open or close the list.

## Standalone app

The tray app needs Python 3.10 or later and PyQt6 with QtDBus. On Ubuntu, install `python3-pyqt6`. If your desktop has no tray, Portlight opens in a window.

```sh
git clone https://github.com/abbycantcode/portlight.git
cd portlight
./portlight
```

To add Portlight to Applications, run `./manage.py install --tray-only` as your regular user. You can also use the [source archive](https://github.com/abbycantcode/portlight/releases/latest) instead of Git.

## Before you click Stop

**Stop ends the process that owns the socket.** A single click sends `SIGTERM`. If the process owns several listeners, Portlight shows the affected ports and asks first. If the same listener stays open, **Force** asks for a separate confirmation before sending `SIGKILL`. You can lose unsaved work.

Portlight checks the process and socket again before sending a signal. Other users' processes, hidden PIDs and key desktop processes stay locked. A supervisor such as systemd can restart a server.

## Find a listener

Search for a port, process, address, user, PID or systemd unit. Combine terms such as `node 3000`. Click a row to inspect it, copy its address or find out why it's locked.

Portlight reads local Linux socket tables every four seconds while the list is open. Click **Live** to pause. It keeps no history and sends no telemetry.

[Usage, updates and removal](docs/guide.md) · [Contributing](CONTRIBUTING.md) · [Report a security issue](SECURITY.md) · [GPL-3.0-or-later](LICENSE)
