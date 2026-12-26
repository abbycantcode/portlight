# SPDX-License-Identifier: GPL-3.0-or-later
"""Only children created below may receive signals in these tests."""

import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))
import ports  # noqa: E402

SERVER = """
import json, os, signal, socket, sys
sockets = []
for flag in sys.argv[1:]:
    if flag == 'swap':
        continue
    if flag == 'ignore':
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        continue
    if flag.startswith('share='):
        s = socket.socket(fileno=int(flag.split('=')[1]))
    else:
        v6 = flag.endswith('6')
        udp = flag.startswith('udp')
        s = socket.socket(socket.AF_INET6 if v6 else socket.AF_INET,
                          socket.SOCK_DGRAM if udp else socket.SOCK_STREAM)
        s.bind(('::1' if v6 else '127.0.0.1', 0))
        if not udp:
            s.listen()
    sockets.append(s)
print(json.dumps([s.getsockname()[1] for s in sockets]), flush=True)
if 'swap' in sys.argv:
    sys.stdin.readline()
    replacement = socket.socket()
    replacement.bind(('127.0.0.1',0))
    replacement.listen()
    sockets[1].close()
    print(replacement.getsockname()[1], flush=True)
signal.pause()
"""


def start_server(*kinds, pass_fds=()):
    p = subprocess.Popen(
        [sys.executable, "-IS", "-c", SERVER, *kinds],
        pass_fds=pass_fds,
        stdout=subprocess.PIPE,
        stdin=subprocess.PIPE if "swap" in kinds else subprocess.DEVNULL,
        text=True,
    )
    try:
        numbers = json.loads(p.stdout.readline())
        return p, numbers
    except BaseException:
        cleanup(p)
        raise


def cleanup(child):
    if child.poll() is None:
        child.kill()
    child.wait(timeout=3)
    child.stdout.close()
    if child.stdin:
        child.stdin.close()


def find(child, number):
    return next(
        r
        for r in ports.inventory()["rows"]
        if r["pid"] == child.pid and r["port"] == number
    )


class InventoryTests(unittest.TestCase):
    def test_kernel_table_and_byte_order(self):
        raw = socket.inet_pton(socket.AF_INET6, "2001:db8:aa::a")
        host6 = "".join(
            f"{int.from_bytes(raw[i : i + 4], sys.byteorder):08X}"
            for i in range(0, 16, 4)
        )
        host4 = f"{int.from_bytes(socket.inet_aton('127.0.0.1'), sys.byteorder):08X}"
        self.assertEqual(ports.decode_address(host4), "127.0.0.1")
        self.assertEqual(ports.decode_address(host6), "2001:db8:aa::a")
        lines = [
            f"0: {host4}:1F90 00000000:0000 {state} 0 0 0 1000 0 9007199254740993"
            for state in ("01", "06", "0A", "07")
        ]
        for proto, state in (("TCP", "0A"), ("UDP", "07")):
            self.assertEqual(
                list(ports.parse_table(lines, proto, state)),
                [ports.Binding(proto, "127.0.0.1", 8080, 1000, "9007199254740993")],
            )

    def test_unreadable_owner_is_listed_and_locked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "net").mkdir()
            (root / "net/tcp").write_text(
                "0: 00000000:0016 00000000:0000 0A 0 0 0 0 0 441\n"
            )
            (root / "net/udp").touch()
            snapshot = ports.inventory(root)
            self.assertEqual(snapshot["missing"], [])
            (row,) = snapshot["rows"]
            self.assertEqual(row["port"], 22)
            self.assertTrue(row["locked"])
            self.assertIsNone(row["pid"])
            self.assertFalse(row["process"])
            (root / "net/udp").unlink()
            self.assertEqual(ports.inventory(root)["missing"], ["udp"])
            (root / "net/tcp").unlink()
            self.assertRaises(ports.InventoryError, ports.inventory, root)

    def test_proc_stat_name_and_unit(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            fields = ["S"] + ["0"] * 18 + ["123456", "789"]
            (folder / "stat").write_text("46 (my )\nserver) " + " ".join(fields))
            self.assertEqual(ports.read_stat(folder), ("123456", "my )�server"))
            (folder / "cgroup").write_text(
                "0::/user.slice/user@1000.service/app.slice/web.service\n"
            )
            self.assertEqual(ports.service_name(folder), "web.service")
            (folder / "cgroup").write_text(
                "0::/user.slice/user@1000.service/app.slice/app.scope\n"
            )
            self.assertEqual(ports.service_name(folder), "")

    def test_process_names_cannot_add_lines_or_change_text_direction(self):
        self.assertEqual(
            ports.clean("host\n\r\u2028\u2029\u202eserver"), "host�����server"
        )
        self.assertEqual(len(ports.clean("x" * 1000)), 96)

    def test_unavailable_pidfds_lock_owned_processes(self):
        uid = 1012
        s = ports.Binding("TCP", "127.0.0.1", 3000, uid, "97")
        who = ports.Owner(12345, "12", "server", "", (uid,) * 4)
        with (
            mock.patch("ports.os.getuid", return_value=uid),
            mock.patch("ports.os.geteuid", return_value=uid),
            mock.patch("ports.os.pidfd_open", side_effect=OSError),
        ):
            ports.supports_pidfds.cache_clear()
            self.addCleanup(ports.supports_pidfds.cache_clear)
            self.assertIn("process file descriptors", ports.protection(s, who))

    def test_socket_unit_join_and_fallback(self):
        text = (
            "tcp LISTEN 0 128 0.0.0.0:22 *:* ino:240 sk:a cgroup:/system.slice/ssh.socket <->\n"
            "udp UNCONN 0 0 [::]:53 [::]:* ino:241 sk:b cgroup:/system.slice/dns.service\n"
            "udp UNCONN 0 0 *:9999 *:* ino:242 cgroup:/user.slice/user@999.service/a.scope\n"
        )
        with (
            mock.patch("ports.shutil.which", return_value="/usr/bin/ss"),
            mock.patch("ports.subprocess.run") as run,
        ):
            run.return_value.stdout = text
            self.assertEqual(
                ports.socket_units(), {"240": "ssh.socket", "241": "dns.service"}
            )
            run.side_effect = subprocess.TimeoutExpired("ss", 0.8)
            self.assertEqual(ports.socket_units(), {})
        with mock.patch("ports.shutil.which", return_value=None):
            self.assertEqual(ports.socket_units(), {})

    def test_hidden_process_has_service_but_no_action(self):
        s = ports.Binding("TCP", "127.0.0.1", 8080, 0, "3001")
        with (
            mock.patch("ports.bindings", return_value=([s], [])),
            mock.patch("ports.owners", return_value={"3001": []}),
            mock.patch("ports.socket_units", return_value={"3001": "web.service"}),
        ):
            (row,) = ports.inventory()["rows"]
            self.assertEqual(row["service"], "web.service")
            self.assertIsNone(row["pid"])
            self.assertTrue(row["locked"])

    def test_protection_policy(self):
        s = ports.Binding("TCP", "127.0.0.1", 8000, 1012, "987")
        with (
            mock.patch("ports.os.getuid", return_value=1012),
            mock.patch("ports.os.geteuid", return_value=1012),
        ):
            for pid, name, uid in [
                (1, "server", 1012),
                (2, "systemd", 1012),
                (92, "gnome-shell", 1012),
                (93, "dbus-broker-lau", 1012),
                (94, "dbus-broker-launch", 1012),
                (23, "server", 1013),
                (os.getpid(), "python", 1012),
            ]:
                who = ports.Owner(pid, "33", name, "", (uid,) * 4)
                self.assertTrue(ports.protection(s, who))
        with mock.patch("ports.os.getuid", return_value=0):
            self.assertTrue(
                ports.protection(s, ports.Owner(44, "1", "root", "", (0,) * 4))
            )

    def test_never_signal_on_invalid_request(self):
        with mock.patch("ports.os.pidfd_open") as pin:
            for row in ({}, None, "no", dict(pid=-1), dict(pid=1)):
                self.assertRaises(
                    ports.Refused, ports.stop, {"action": "stop", "row": row}
                )
            pin.assert_not_called()

    def test_oversized_request_is_not_truncated_to_valid_json(self):
        result = subprocess.run(
            [sys.executable, "-IS", SRC / "ports.py", "request"],
            input=b'{"action":"list"}'.ljust(8192) + b"x",
            capture_output=True,
            timeout=5,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("error", json.loads(result.stdout))

    def test_malformed_input_fails_closed(self):
        result = subprocess.run(
            [sys.executable, "-IS", SRC / "ports.py", "request"],
            input=b"bad data",
            capture_output=True,
            timeout=5,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("error", json.loads(result.stdout))


class LiveTests(unittest.TestCase):
    def server(self, *kinds, pass_fds=()):
        child, numbers = start_server(*kinds, pass_fds=pass_fds)
        self.addCleanup(cleanup, child)
        return child, numbers

    def test_discovery(self):
        child, (tcp, udp) = self.server("tcp", "udp")
        for port, protocol in ((tcp, "TCP"), (udp, "UDP")):
            row = next(
                r
                for r in ports.inventory()["rows"]
                if r["pid"] == child.pid
                and r["protocol"] == protocol
                and r["port"] == port
            )
            self.assertEqual(row["address"], "127.0.0.1")
            self.assertEqual(row["handles"], 2)
            self.assertTrue(row["mine"])
            self.assertTrue(row["process"])
            self.assertEqual(row["uid"], os.getuid())

    def test_ipv6(self):
        try:
            with socket.socket(socket.AF_INET6) as s:
                s.bind(("::1", 0))
        except OSError:
            self.skipTest("IPv6 loopback is disabled")
        child, (tcp, udp) = self.server("tcp6", "udp6")
        self.assertEqual(find(child, tcp)["address"], "::1")
        self.assertEqual(find(child, udp)["address"], "::1")

    def test_connected_clients_excluded(self):
        with (
            socket.socket() as server,
            socket.socket() as client,
            socket.socket(type=socket.SOCK_DGRAM) as udp,
        ):
            server.bind(("127.0.0.1", 0))
            server.listen()
            client.connect(server.getsockname())
            udp.connect(server.getsockname())
            mine = {
                r["inode"] for r in ports.inventory()["rows"] if r["pid"] == os.getpid()
            }
            self.assertIn(str(os.fstat(server.fileno()).st_ino), mine)
            for outbound in (client, udp):
                self.assertNotIn(str(os.fstat(outbound.fileno()).st_ino), mine)

    def test_stale_and_forged_data_do_not_signal(self):
        child, (port,) = self.server("tcp")
        row = find(child, port)
        with mock.patch("ports.signal.pidfd_send_signal") as send:
            for changes in [
                dict(port=0),
                dict(start="0"),
                dict(inode="1"),
                dict(process="wrong"),
                dict(uid=os.getuid() + 1),
                dict(protocol="UDP"),
                dict(address="::"),
                dict(pid=1),
                dict(pid=False),
            ]:
                self.assertRaises(
                    ports.Refused,
                    ports.stop,
                    dict(row={**row, **changes}, action="stop"),
                    wait_ms=0,
                )
            self.assertRaises(ports.Refused, ports.stop, dict(row=row, action="kill"))
            send.assert_not_called()
        self.assertIsNone(child.poll())


@unittest.skipIf(os.getuid() == 0, "elevated users cannot use stop")
class SignalTests(unittest.TestCase):
    def server(self, *kinds, pass_fds=()):
        child, numbers = start_server(*kinds, pass_fds=pass_fds)
        self.addCleanup(cleanup, child)
        return child, numbers

    def test_stop_through_real_helper(self):
        for kind in ("tcp", "udp"):
            child, (port,) = self.server(kind)
            row = find(child, port)
            self.assertFalse(row["locked"])
            result = subprocess.run(
                [sys.executable, "-IS", SRC / "ports.py", "request"],
                input=json.dumps(dict(row=row, action="stop")),
                text=True,
                check=True,
                capture_output=True,
                timeout=8,
            )
            self.assertEqual(json.loads(result.stdout)["outcome"], "free")
            self.assertEqual(child.wait(timeout=3), -signal.SIGTERM)
            with socket.socket(
                type=socket.SOCK_STREAM if kind == "tcp" else socket.SOCK_DGRAM
            ) as probe:
                probe.bind(("127.0.0.1", port))

    def test_unreadable_descriptor_refuses_stop(self):
        child, (port,) = self.server("tcp")
        row = find(child, port)
        readlink = os.readlink

        def deny_stdin(entry, *args, **kwargs):
            if getattr(entry, "name", None) == "0":
                raise PermissionError
            return readlink(entry, *args, **kwargs)

        with (
            mock.patch("ports.os.readlink", side_effect=deny_stdin),
            mock.patch("ports.signal.pidfd_send_signal") as send,
        ):
            with self.assertRaisesRegex(ports.Refused, "Permission denied"):
                ports.stop(dict(row=row, action="stop"), wait_ms=0)
            send.assert_not_called()
        self.assertIsNone(child.poll())

    def test_report_signal_when_follow_up_scan_fails(self):
        child, (port,) = self.server("tcp")
        row = find(child, port)
        with mock.patch("ports.inventory", side_effect=ports.InventoryError):
            response = ports.stop(dict(row=row, action="stop"))
        self.assertIn("Signal sent", response["error"])
        self.assertEqual(child.wait(timeout=3), -signal.SIGTERM)

    def test_restart_same_port_is_safe(self):
        old, (port,) = self.server("tcp")
        row = find(old, port)
        cleanup(old)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", port))
            listener.listen()
            new, _ = self.server(
                f"share={listener.fileno()}", pass_fds=(listener.fileno(),)
            )
            self.assertRaises(ports.Refused, ports.stop, dict(row=row, action="stop"))
            self.assertIsNone(new.poll())
            self.assertTrue(find(new, port))

    def test_multiple_handles_require_confirmation(self):
        child, (first, _) = self.server("tcp", "tcp")
        row = find(child, first)
        self.assertRaises(ports.Refused, ports.stop, dict(row=row, action="stop"))
        self.assertIsNone(child.poll())
        reply = ports.stop(dict(row=row, action="stop", confirmed=True))
        self.assertEqual(reply["outcome"], "free")
        self.assertEqual(child.wait(timeout=3), -signal.SIGTERM)

    def test_swap_second_port_invalidates_confirmation(self):
        child, (first, previous) = self.server("tcp", "tcp", "swap")
        initial = find(child, first)
        self.assertIn(f"TCP {previous}", initial["related"])
        child.stdin.write("swap\n")
        child.stdin.flush()
        new = int(child.stdout.readline())
        self.assertNotEqual(previous, new)
        self.assertRaises(
            ports.Refused, ports.stop, dict(row=initial, action="stop", confirmed=True)
        )
        self.assertIsNone(child.poll())
        current = find(child, first)
        self.assertEqual(current["handles"], initial["handles"])
        self.assertNotEqual(current["scope"], initial["scope"])
        self.assertIn(f"TCP {new}", current["related"])

    def test_shared_socket_does_not_signal_other_owners(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            child, (port,) = self.server(
                f"share={listener.fileno()}", pass_fds=(listener.fileno(),)
            )
            row = find(child, port)
            self.assertGreaterEqual(row["owners"], 2)
            result = ports.stop(dict(row=row, action="stop"))
            self.assertEqual(result["outcome"], "shared")
            self.assertEqual(child.wait(timeout=3), -signal.SIGTERM)
            self.assertTrue(
                listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)
            )

    def test_ignoring_term_requires_explicit_force(self):
        child, (port,) = self.server("ignore", "tcp")
        row = find(child, port)
        result = ports.stop(dict(row=row, action="stop"), wait_ms=80)
        self.assertEqual(result["outcome"], "busy")
        self.assertIsNone(child.poll())
        result = ports.stop(dict(row=row, action="kill", confirmed=True))
        self.assertEqual(result["outcome"], "free")
        self.assertEqual(child.wait(timeout=3), -signal.SIGKILL)


if __name__ == "__main__":
    unittest.main()
