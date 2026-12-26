# Using Portlight

## Find and stop a server

Open the socket icon and start typing. Search terms can match different fields. For example, `node 3000` finds rows containing both terms. Click **TCP** or **UDP** to filter by protocol. **Mine** shows sockets owned by your account. Click **Port** or **Process** to change the sort order.

Click a row to see the full address, systemd unit when available, and other ports held by the process. Click the address to copy it. IPv6 addresses include brackets, as in `[::1]:8080`.

| Control | What it does |
| --- | --- |
| Ctrl+F | Focus the search field. |
| Ctrl+R or the circular arrow | Refresh once, even when paused. |
| Live or Paused | Pause or resume the four-second refresh. |
| Escape | Cancel a confirmation, clear the search or close the list, in that order. |
| Ctrl+Q | Quit the standalone app. |

**Stop** sends `SIGTERM` to the process. **Stop…** asks first because the process owns multiple listening sockets. The prompt shows up to three distinct ports and counts the rest. Portlight checks the full set before sending a signal. If it changed, review the updated list and try again.

After a stop request, Portlight waits up to 1.4 seconds for the process to exit and checks the port again. If the same process still holds that socket, **Force** lets you send `SIGKILL`. Give the server time to save its work before you decide. Force can discard unsaved data.

## Install, update or remove

Install as the user who runs your desktop. Choose one installation method for the GNOME extension and use it for updates and removal.

### GNOME extension ZIP

Download the [latest ZIP](https://github.com/abbycantcode/portlight/releases/latest/download/portlight-gnome.shell-extension.zip) and run the command for your situation from the download folder.

| Task | Command |
| --- | --- |
| First install | `gnome-extensions install portlight-gnome.shell-extension.zip` |
| Update a ZIP installation | `gnome-extensions install --force portlight-gnome.shell-extension.zip` |
| Enable after signing back in | `gnome-extensions enable portlight@portlight.local` |
| Check status | `gnome-extensions info portlight@portlight.local` |
| Remove | `gnome-extensions uninstall portlight@portlight.local` |

Sign out and back in after installing or updating. If the icon is missing, check the main switch in GNOME Extensions and the switch for Portlight. The extension needs Python 3.10 or later on the desktop session's search path.

### Source archive or Git checkout

Extract the `portlight-*.tar.gz` file from [Releases](https://github.com/abbycantcode/portlight/releases/latest) or clone the repository. Run the following commands from the directory containing `manage.py`. To check both release downloads, save the ZIP, the Portlight tarball and `SHA256SUMS` in one directory and run `sha256sum -c SHA256SUMS` there.

| Task | Command |
| --- | --- |
| Install for the current desktop | `./manage.py install` |
| Install only the GNOME extension | `./manage.py install --panel-only` |
| Install only the tray app and launcher | `./manage.py install --tray-only` |
| Leave GNOME extension preferences unchanged | Add `--no-enable` to the install command. |
| Remove both components | `./manage.py uninstall` |
| Remove one component | Add `--panel-only` or `--tray-only` to the uninstall command. |

On a supported GNOME desktop, the installer adds the panel extension and, if PyQt6 is available, the standalone app. Other desktops get the standalone app. The installer uses `$XDG_DATA_HOME` (normally `~/.local/share`) and writes the tray launcher to `~/.local/bin/portlight`. It refuses to overwrite an unrelated installation. To switch from a ZIP installation, remove the extension with `gnome-extensions uninstall` first.

For an update, quit the tray app and run the same installation command from the new source directory. Sign out and back in if you updated the panel.

### Standalone app

On Ubuntu, run `sudo apt install python3-pyqt6` to install the Qt dependency. Run Portlight itself as your regular user. If your active Python environment cannot find the distribution package, try `/usr/bin/python3 src/window.py` from the source directory.

Open Portlight from Applications or run `~/.local/bin/portlight`. Some tray hosts show a menu first. Choose **Open Portlight**. Closing the window hides it when a tray is available. Choose **Quit Portlight** to exit.

| Option | Behavior |
| --- | --- |
| `--tray` | Start hidden if the desktop has a tray. |
| `--window` | Start without a tray icon. |
| `--toggle` | Show or hide the window. Use this for a keyboard shortcut. |
| `--quit` | Quit the running app. |

The app uses the session bus to reach an existing instance. It skips the tray icon when the native GNOME extension is active. Portlight does not add itself to startup.

## What the list means

Portlight lists listening TCP sockets and unconnected, bound UDP sockets over IPv4 and IPv6 in the current network namespace. It excludes outbound connections and Unix sockets. A container in another network namespace can have its own list. An address of `0.0.0.0` or `::` is a wildcard bind. Routing and firewall rules determine who can reach it.

### Why does a row have a lock or no PID?

Linux can hide a process while still showing its socket. The row keeps the socket owner's name or numeric UID. If installed, `ss` from `iproute2` can sometimes identify a systemd unit even when Linux hides the PID. Portlight never guesses a service from a port number.

Click a lock for its reason. Portlight protects other users' processes, PID 1 and selected desktop components. It also disables Stop for elevated sessions, incomplete socket tables and systems without Linux process file descriptors.

### Why is the port still in use?

A socket can have several owners. Portlight lists each visible owner separately and signals only the selected process. Another process may listen on the same port at a different address. A service manager may also start a replacement. Refresh and check the address, PID and unit before trying again.

Portlight leaves service definitions and firewall rules alone. If you need a service to stay off, use the service manager that started it.
