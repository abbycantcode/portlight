#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""List Linux listeners or handle one stop request from either interface."""

from __future__ import annotations

import contextlib
import functools
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import pwd
import select
import shutil
import signal
import subprocess
import sys
from collections import defaultdict
from dataclasses import asdict, dataclass

PROC = Path("/proc")
TABLES = (("tcp", "0A"), ("tcp6", "0A"), ("udp", "07"), ("udp6", "07"))
# Linux can truncate comm to 15 bytes. Protect both forms of session names.
SESSION_PROCESSES = {
    "systemd",
    "init",
    "gnome-shell",
    "gnome-session",
    "gnome-session-binary",
    "dbus-daemon",
    "dbus-broker",
    "dbus-broker-launch",
    "xorg",
    "xwayland",
    "x",
    "kwin_wayland",
    "kwin_x11",
    "plasmashell",
    "ksmserver",
    "startplasma-wayland",
    "startplasma-x11",
    "cinnamon",
    "cinnamon-session",
    "xfce4-session",
    "xfwm4",
    "mate-session",
    "sway",
    "weston",
    "hyprland",
    "sshd",
    "sshd-session",
    "login",
    "gdm",
}
SESSION_PROCESSES.update({name[:15] for name in SESSION_PROCESSES})


class Refused(Exception):
    """An action was not safe to perform. The message is suitable for display."""


class InventoryError(Exception):
    """No reliable socket inventory is available."""


@dataclass(frozen=True)
class Binding:
    protocol: str
    address: str
    port: int
    uid: int
    inode: str


@dataclass(frozen=True)
class Owner:
    pid: int
    start: str
    process: str
    service: str
    uids: tuple[int, ...]


def clean(value: str) -> str:
    """Keep process names on a single line and strip formatting controls."""
    return "".join(c if c.isprintable() else "�" for c in value[:96])


def decode_address(value: str) -> str:
    # Each 32-bit word in these kernel tables is written in host byte order.
    if len(value) not in (8, 32):
        raise ValueError("invalid address size")
    raw = b"".join(
        int(value[i : i + 8], 16).to_bytes(4, sys.byteorder)
        for i in range(0, len(value), 8)
    )
    return str(ipaddress.ip_address(raw))


def parse_table(lines, protocol: str, state: str):
    for line in lines:
        parts = line.split()
        if not parts or parts[0] == "sl" or (len(parts) >= 4 and parts[3] != state):
            continue
        host, port = parts[1].split(":")
        number = int(port, 16)
        if number:
            yield Binding(
                protocol, decode_address(host), number, int(parts[7]), parts[9]
            )


def bindings(proc: Path = PROC) -> tuple[list[Binding], list[str]]:
    sockets = []
    missing = []
    read = 0
    for table, state in TABLES:
        try:
            with (proc / "net" / table).open(encoding="ascii") as f:
                sockets.extend(parse_table(f, table[:3].upper(), state))
            read += 1
        except FileNotFoundError:
            if not table.endswith("6") or (proc / "net" / "if_inet6").exists():
                missing.append(table)
        except (OSError, IndexError, ValueError, OverflowError):
            missing.append(table)
    if not read:
        raise InventoryError(
            "Cannot read Linux socket tables. Check access to /proc/net."
        )
    return sockets, missing


def read_stat(folder: Path) -> tuple[str, str]:
    # comm (field 2) may contain whitespace, newlines and parentheses itself.
    stat = (folder / "stat").read_bytes().decode("utf-8", "replace")
    name, sep, fields = stat.rpartition(") ")
    if not sep:
        raise ValueError("invalid stat")
    return fields.split()[19], clean(name.partition("(")[2])


def cgroup_unit(path: str) -> str:
    for part in reversed(path.split("/")):
        if part.endswith((".service", ".socket")) and not part.startswith("user@"):
            return clean(part)
    return ""


def socket_units() -> dict[str, str]:
    """Get socket cgroups when the kernel hides another user's file descriptors.

    Cgroups are informational only. Never use these names to select a PID.
    """
    binary = shutil.which("ss", path=os.defpath + ":/usr/sbin:/sbin")
    if not binary:
        return {}
    try:
        output = subprocess.run(
            [binary, "-Hlnute", "--cgroup"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=0.8,
            check=True,
            encoding="utf-8",
            errors="replace",
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    result = {}
    for line in output.splitlines():
        inode = unit = ""
        for field in line.split():
            if field.startswith("ino:"):
                inode = field[4:]
            elif field.startswith("cgroup:/"):
                unit = cgroup_unit(field[7:])
        if inode.isdecimal() and inode != "0" and unit:
            result[inode] = unit
    return result


def service_name(folder: Path) -> str:
    try:
        lines = (folder / "cgroup").read_text(errors="replace").splitlines()
    except OSError:
        return ""
    for line in lines:
        if unit := cgroup_unit(line):
            return unit
    return ""


def owner(folder: Path) -> Owner:
    start, name = read_stat(folder)
    uids = ()
    with (folder / "status").open(errors="replace") as stream:
        for line in stream:
            if line.startswith("Uid:"):
                uids = tuple(map(int, line.split()[1:5]))
                break
    # The kernel's comm field can truncate long executable names.
    if len(name.encode()) >= 15:
        with contextlib.suppress(OSError):
            executable = clean(os.path.basename(os.readlink(folder / "exe")))
            if executable.startswith(name):
                name = executable
    return Owner(
        int(folder.name), start, name or "Unnamed process", service_name(folder), uids
    )


def owned_inodes(folder: Path, wanted: set[str]) -> set[str]:
    result = set()
    with os.scandir(folder / "fd") as files:
        for fd in files:
            try:
                link = os.readlink(fd)
            except FileNotFoundError:  # The descriptor closed during the scan.
                continue
            if link.startswith("socket:[") and link[8:-1] in wanted:
                result.add(link[8:-1])
    return result


def owners(sockets: list[Binding], proc: Path) -> dict[str, list[Owner]]:
    result = defaultdict(list)
    wanted = {s.inode for s in sockets if s.inode != "0"}
    if not wanted:
        return result
    try:
        entries = os.listdir(proc)
    except OSError as exc:
        raise InventoryError("Cannot list /proc to identify socket owners.") from exc
    for name in entries:
        if not name.isdecimal():
            continue
        folder = proc / name
        try:
            matched = owned_inodes(folder, wanted)
            if matched:
                who = owner(folder)
                for inode in matched:
                    result[inode].append(who)
        except (OSError, ValueError, IndexError):
            # Restricted or vanished processes must not hide the binding.
            continue
    return result


@functools.lru_cache(maxsize=128)
def username(uid: int) -> str:
    try:
        return clean(pwd.getpwuid(uid).pw_name)
    except (KeyError, OSError, OverflowError):
        return f"UID {uid}"


@functools.cache
def supports_pidfds() -> bool:
    if not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal"):
        return False
    try:
        os.close(os.pidfd_open(os.getpid()))
    except OSError:
        return False
    return True


def protection(s: Binding, who: Owner | None) -> str:
    if not who:
        return "The process has exited or Linux hides its PID."
    uid = os.getuid()
    if uid == 0 or uid != os.geteuid():
        return "Run Portlight as a regular user to stop processes."
    if s.uid != uid or who.uids != (uid,) * 4:
        return "This socket or process belongs to another user."
    if (
        who.pid in (0, 1, os.getpid(), os.getppid())
        or who.process.casefold() in SESSION_PROCESSES
    ):
        return "This process runs your desktop or login session."
    if not supports_pidfds():
        return "This system does not support process file descriptors."
    return ""


def scope(held: list[Binding]) -> dict:
    """Preview up to three ports, but check every binding at confirmation."""
    if len(held) <= 1:
        return {"handles": len(held), "related": "", "scope": ""}
    ordered = sorted(held, key=lambda s: s.inode)
    identity = [(s.inode, s.protocol, s.address, s.port, s.uid) for s in ordered]
    fingerprint = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    labels = sorted({(s.port, s.protocol) for s in held})
    description = " · ".join(f"{proto} {port}" for port, proto in labels[:3])
    if len(labels) > 3:
        description += f" +{len(labels) - 3} more"
    return {"handles": len(held), "related": description, "scope": fingerprint}


def inventory(proc: Path = PROC) -> dict:
    sockets, missing = bindings(proc)
    by_inode = owners(sockets, proc)
    units = (
        socket_units()
        if proc == PROC and any(not by_inode[s.inode] for s in sockets)
        else {}
    )
    held = defaultdict(list)
    for s in sockets:
        for who in by_inode[s.inode]:
            held[who.pid].append(s)
    scopes = {pid: scope(items) for pid, items in held.items()}
    rows = []
    for s in sockets:
        for who in by_inode[s.inode] or [None]:
            lock = protection(s, who)
            if missing and not lock:
                lock = "Incomplete socket inventory. Refresh before stopping."
            rows.append(
                dict(
                    **asdict(s),
                    user=username(s.uid),
                    mine=s.uid == os.getuid(),
                    pid=who.pid if who else None,
                    start=who.start if who else "",
                    process=who.process if who else "",
                    service=who.service
                    if who and who.service
                    else units.get(s.inode, ""),
                    owners=len(by_inode[s.inode]),
                    **(scopes[who.pid] if who else scope([])),
                    locked=lock,
                )
            )
    rows.sort(
        key=lambda r: (
            r["port"],
            r["protocol"],
            r["address"],
            r["pid"] or 0,
            r["inode"],
        )
    )
    return {"rows": rows, "missing": missing}


def validate_target(request: dict) -> tuple[Binding, int, str]:
    try:
        row = request["row"]
        pid, start = row["pid"], row["start"]
        s = Binding(*(row[k] for k in ("protocol", "address", "port", "uid", "inode")))
        if (
            type(pid) is not int
            or not 1 < pid < 2**31
            or type(start) is not str
            or not start.isdecimal()
            or s.protocol not in ("TCP", "UDP")
            or type(s.address) is not str
            or type(s.port) is not int
            or not 0 < s.port <= 65535
            or type(s.uid) is not int
            or s.uid != os.getuid()
            or type(s.inode) is not str
            or not s.inode.isdecimal()
            or s.inode == "0"
        ):
            raise ValueError
    except (KeyError, ValueError, TypeError):
        raise Refused("Invalid or protected target. Refresh and try again.") from None
    return s, pid, start


def verify_owner(proc: Path, row: dict, s: Binding, confirmed: bool):
    """Check the live socket set while a pidfd pins the selected process."""
    sockets, missing = bindings(proc)
    if missing or s not in sockets:
        raise Refused("The socket list changed. Check the port again.")
    folder = proc / str(row["pid"])
    held = owned_inodes(folder, {b.inode for b in sockets})
    who = owner(folder)
    if (
        s.inode not in held
        or who.start != row["start"]
        or who.process != row.get("process")
    ):
        raise Refused("The process changed. No signal sent.")
    if reason := protection(s, who):
        raise Refused(reason)
    current = scope([b for b in sockets if b.inode in held])
    if any(row.get(k) != v for k, v in current.items()):
        raise Refused("The process changed its ports. Check the list again.")
    if current["handles"] > 1 and not confirmed:
        raise Refused("This process owns multiple sockets. Confirm to stop it.")


def stop(request: dict, proc: Path = PROC, wait_ms: int = 1400) -> dict:
    s, pid, start = validate_target(request)
    force = request.get("action") == "kill"
    confirmed = request.get("confirmed") is True
    if request.get("action") not in ("stop", "kill"):
        raise Refused("Unknown action.")
    if force and not confirmed:
        raise Refused("Force kill needs confirmation.")
    if not supports_pidfds():
        raise Refused("Process file descriptors are unavailable. No signal sent.")
    try:
        handle = os.pidfd_open(pid)
        try:
            verify_owner(proc, request["row"], s, confirmed)
            poller = select.poll()
            poller.register(handle, select.POLLIN)
            signal.pidfd_send_signal(
                handle, signal.SIGKILL if force else signal.SIGTERM
            )
            with contextlib.suppress(OSError):
                poller.poll(wait_ms)
        finally:
            os.close(handle)
    except (ProcessLookupError, FileNotFoundError):
        raise Refused("The process has already exited.") from None
    except PermissionError:
        raise Refused("Permission denied. No signal sent.") from None
    except (IndexError, ValueError, OSError, InventoryError):
        raise Refused("Could not verify or signal this process.") from None

    try:
        result = inventory(proc)
    except InventoryError:
        return {"error": "Signal sent. Refresh to check the port."}
    matching = [
        r for r in result["rows"] if r["port"] == s.port and r["protocol"] == s.protocol
    ]
    if result["missing"]:
        outcome, message = "unknown", "Signal sent. Cannot check all socket tables."
    elif any(
        r["pid"] == pid and r["start"] == start and r["inode"] == s.inode
        for r in matching
    ):
        outcome, message = "busy", f"PID {pid} still holds port {s.port}."
    elif matching:
        outcome, message = "shared", f"{s.protocol} {s.port} is still in use."
    else:
        outcome, message = "free", f"{s.protocol} port {s.port} released."
    return dict(result, outcome=outcome, message=message)


def handle_request(request: dict) -> dict:
    if request == {"action": "list"}:
        return inventory()
    try:
        return stop(request)
    except Refused as exc:
        return dict(inventory(), outcome="refused", message=str(exc))


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in ("list", "request"):
        print("Usage: ports.py list | request  (JSON on stdin)", file=sys.stderr)
        return 2
    try:
        request = {"action": "list"}
        if sys.argv[1] == "request":
            payload = sys.stdin.buffer.read(8193)
            if len(payload) > 8192:
                raise ValueError
            request = json.loads(payload)
            if not isinstance(request, dict):
                raise ValueError
        result = handle_request(request)
    except (TypeError, ValueError, RecursionError):
        result = {"error": "Invalid request."}
    except InventoryError as exc:
        result = {"error": str(exc)}
    print(json.dumps(result, ensure_ascii=True, separators=(",", ":")))
    return 1 if "error" in result else 0


if __name__ == "__main__":
    sys.exit(main())
