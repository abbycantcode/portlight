# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise real Qt controls offscreen. Only stop a PID spawned by the test."""

import importlib.util
import os
from pathlib import Path
import signal
import sys
import time
import unittest
from unittest.mock import patch

from test_ports import cleanup, start_server, SRC

if importlib.util.find_spec("PyQt6") is None:
    raise unittest.SkipTest("optional PyQt6 desktop app is not installed")

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, str(SRC))
from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402
from PyQt6.QtWidgets import QApplication, QPushButton  # noqa: E402
from window import Window  # noqa: E402

FIXTURE = Path(__file__).with_name("fixture.py")


class WindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def wait_for(self, predicate, timeout=5):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if predicate():
                return
            QTest.qWait(20)
        self.fail("Timed out waiting for the desktop app")

    def open(self, helper=FIXTURE):
        self.w = Window(True, helper)
        self.addCleanup(self.release_window)
        self.w.show()
        self.wait_for(lambda: self.w.loaded or self.w.error)
        self.assertFalse(self.w.error)

    def release_window(self):
        self.w.hide()
        self.w.abort()
        self.w.deleteLater()
        QTest.qWait(20)

    def buttons(self, name):
        return self.w.scroll.widget().findChildren(QPushButton, name)

    def test_filter_sort_and_empty_state(self):
        self.open()
        self.assertEqual(len(self.buttons("info")), 12)
        self.assertTrue(all(x.height() >= 48 for x in self.buttons("info")))
        self.w.tabs["UDP"].click()
        self.assertEqual(len(self.buttons("info")), 3)
        self.w.mine.click()
        self.assertEqual(len(self.buttons("info")), 2)
        self.w.search.setText("::1 relay")
        self.assertEqual(len(self.buttons("info")), 1)
        self.w.search.setText("no such listener")
        self.assertFalse(self.buttons("info"))
        self.buttons("link")[0].click()
        self.assertEqual(len(self.buttons("info")), 12)
        self.w.heads["port"].click()
        self.assertTrue(
            self.buttons("info")[0].accessibleName().startswith("127.0.0.1:27017")
        )

    def test_long_names_pagination_and_search(self):
        self.open()
        self.w.live.click()
        base = self.w.rows[0]
        self.w.rows = [
            dict(
                base,
                port=10000 + n,
                pid=1000000 + n,
                inode=str(n + 1),
                process="Long process " * 5,
                service="very-long-" * 9 + "web.service",
                address="2001:db8:1111:2222:3333:4444:5555:6666",
            )
            for n in range(135)
        ]
        self.w.refresh_view()
        self.assertEqual(len(self.buttons("info")), 60)
        self.buttons("info")[0].click()
        QTest.qWait(35)
        self.assertLessEqual(
            self.w.scroll.widget().width(), self.w.scroll.viewport().width()
        )
        self.assertEqual(len(self.buttons("stop")), 60)
        self.buttons("info")[0].click()
        bar = self.w.scroll.verticalScrollBar()
        bar.setValue(bar.maximum())
        top = bar.value()
        self.assertGreater(top, 0)
        self.buttons("link")[-1].click()
        QTest.qWait(40)
        self.assertEqual(len(self.buttons("info")), 120)
        self.assertEqual(bar.value(), top)
        self.w.search.setText("10134")
        self.assertEqual(len(self.buttons("info")), 1)
        self.assertIn(":10134", self.buttons("info")[0].accessibleName())

    def test_locked_details_and_copy(self):
        self.open()
        self.w.search.setText("postgresql.service")
        self.assertFalse(self.buttons("stop"))
        self.buttons("lock")[0].click()
        self.buttons("link")[0].click()
        self.assertEqual(self.app.clipboard().text(), "[::1]:5432")

    def test_toggle_and_pause(self):
        self.open()
        self.assertTrue(self.w.timer.isActive())
        self.w.live.click()
        self.assertFalse(self.w.timer.isActive())
        self.w.live.click()
        self.w.search.setText("8000")
        QTest.keyClick(self.w, Qt.Key.Key_Escape)
        self.assertFalse(self.w.search.text())
        QTest.keyClick(self.w, Qt.Key.Key_Escape)
        self.assertFalse(self.w.isVisible())
        self.assertFalse(self.w.timer.isActive())
        self.assertIsNone(self.w.child)
        self.assertFalse(self.w.rows)
        self.assertFalse(self.w.loaded)
        self.assertFalse(self.buttons("stop"))
        self.w.toggle()
        self.assertTrue(self.w.isVisible())
        self.assertTrue(self.w.timer.isActive())
        self.wait_for(lambda: self.w.loaded)
        self.assertTrue(self.buttons("stop"))

    def test_confirmation_holds_snapshot_and_resets_on_close(self):
        self.open()
        self.w.refresh()
        self.assertIsNotNone(self.w.child)
        self.w.ask(dict(self.w.rows[0], handles=2, related="TCP 3000 · TCP 8000"))
        self.assertIsNone(self.w.child)
        self.assertTrue(self.w.pending)
        self.w.refresh_if_idle()
        self.assertIsNone(self.w.child)
        self.w.hide()
        self.assertIsNone(self.w.pending)
        self.assertFalse(self.w.notice_timer.isActive())

    def test_helper_error_clears_actions_and_can_recover(self):
        self.open()
        self.w.helper = FIXTURE.with_name("no-such-helper")
        self.w.refresh()
        self.wait_for(lambda: self.w.error)
        self.assertFalse(self.buttons("stop"))
        self.w.helper = FIXTURE
        self.w.refresh()
        self.wait_for(lambda: not self.w.error)
        self.assertTrue(self.buttons("stop"))

    def test_force_and_multisocket_require_consent(self):
        self.open()
        row = self.w.rows[0]
        with patch.object(self.w, "request") as send:
            self.w.ask(dict(row, handles=2, related="TCP 3000 · UDP 9000"))
            self.assertTrue(self.w.question.isVisible())
            self.assertIn("UDP 9000", self.w.question.text())
            self.w.cancel.click()
            send.assert_not_called()
            self.w.ask(row, force=True)
            send.assert_not_called()
            self.w.accept.click()
            send.assert_called_once_with(dict(row=row, action="kill", confirmed=True))

    @unittest.skipIf(os.getuid() == 0, "stop is disabled for elevated sessions")
    def test_one_click_real_loopback_stop(self):
        child, (port,) = start_server("tcp")
        self.addCleanup(cleanup, child)
        self.open(SRC / "ports.py")
        self.w.search.setText(f"{port} {child.pid}")
        (row,) = self.w.matching_rows()
        self.assertEqual((row["pid"], row["port"]), (child.pid, port))
        (target,) = self.buttons("stop")
        self.assertIn(f"PID {child.pid} on port {port}", target.accessibleName())
        QTest.mouseClick(target, Qt.MouseButton.LeftButton)
        self.wait_for(lambda: child.poll() is not None and not self.w.busy)
        self.assertEqual(child.returncode, -signal.SIGTERM)
        self.assertFalse(self.buttons("stop"))
        self.assertIn("released", self.w.summary.text())


if __name__ == "__main__":
    unittest.main()
