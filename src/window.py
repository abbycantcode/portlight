#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Show local ports in a Qt window or the system tray."""

from __future__ import annotations

import argparse
import functools
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import time

try:
    from PyQt6.QtCore import (
        QObject,
        QProcess,
        QRectF,
        QSize,
        Qt,
        QTimer,
        pyqtSignal,
        pyqtSlot,
    )
    from PyQt6.QtDBus import QDBusConnection, QDBusMessage
    from PyQt6.QtGui import (
        QColor,
        QIcon,
        QKeySequence,
        QPainter,
        QPalette,
        QPen,
        QPixmap,
        QShortcut,
    )
    from PyQt6.QtWidgets import (
        QApplication,
        QFrame,
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QMenu,
        QPushButton,
        QScrollArea,
        QSizePolicy,
        QSystemTrayIcon,
        QVBoxLayout,
        QWidget,
    )
except ImportError as exc:
    sys.exit(
        f"Portlight needs PyQt6 for the standalone tray. Install python3-pyqt6 on Ubuntu.\n{exc}"
    )

HERE = Path(__file__).resolve().parent
META = json.loads((HERE / "metadata.json").read_text())
ICON = HERE / "icons/portlight.png"
SERVICE = "org.portlight.Tray"
BUS_PATH = "/org/portlight/Tray"
ALIGN = Qt.AlignmentFlag
CENTER = ALIGN.AlignCenter
BATCH = 60
PERIOD = 4
PORT_WIDTH = 150


@functools.lru_cache(maxsize=32)
def glyph(name: str, color: str = "#bcc9da") -> QIcon:
    """Small symbolic icons that work even without the optional Qt SVG plugin."""
    pix = QPixmap(48, 48)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.scale(3, 3)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    ink = QColor(color)
    painter.setPen(
        QPen(
            ink,
            1.6,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
    )
    if name == "search":
        painter.drawEllipse(QRectF(2, 2, 9, 9))
        painter.drawLine(10, 10, 14, 14)
    elif name == "refresh":
        painter.drawArc(QRectF(2, 2, 12, 12), 40 * 16, 294 * 16)
        painter.drawLine(13, 1, 13, 5)
        painter.drawLine(9, 5, 13, 5)
    elif name == "close":
        painter.drawLine(3, 3, 13, 13)
        painter.drawLine(3, 13, 13, 3)
    elif name == "user":
        painter.drawEllipse(QRectF(5, 1.5, 6, 6))
        painter.drawArc(QRectF(2, 10, 12, 8), 0, 180 * 16)
    elif name == "lock":
        painter.drawArc(QRectF(4.6, 1.5, 6.8, 8), 0, 180 * 16)
        painter.drawLine(5, 5, 5, 8)
        painter.drawLine(11, 5, 11, 8)
        painter.setBrush(ink)
        painter.drawRoundedRect(QRectF(3, 7, 10, 7), 1.5, 1.5)
    elif name == "copy":
        painter.drawRoundedRect(QRectF(6, 6, 8, 8), 1.5, 1.5)
        painter.drawLine(3, 10, 2, 10)
        painter.drawLine(2, 10, 2, 2)
        painter.drawLine(2, 2, 10, 2)
        painter.drawLine(10, 2, 10, 3)
    elif name in ("stop", "live"):
        painter.setBrush(ink)
        painter.setPen(Qt.PenStyle.NoPen)
        if name == "live":
            painter.drawEllipse(QRectF(3, 3, 10, 10))
        else:
            painter.drawRoundedRect(QRectF(1, 1, 14, 14), 3, 3)
    painter.end()
    return QIcon(pix)


def box(parent=None, *, vertical=False, margins=(0, 0, 0, 0), spacing=0):
    layout = QVBoxLayout(parent) if vertical else QHBoxLayout(parent)
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    return layout


def frame(name, **options):
    f = QFrame()
    f.setObjectName(name)
    return f, box(f, **options)


def label(text, name):
    item = QLabel()
    item.setTextFormat(Qt.TextFormat.PlainText)
    item.setText(str(text))
    item.setObjectName(name)
    return item


class ShortLabel(QLabel):
    def __init__(self, text, name):
        super().__init__()
        self.full = text
        self.setObjectName(name)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setText(text)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.setText(
            self.fontMetrics().elidedText(
                self.full, Qt.TextElideMode.ElideRight, self.width()
            )
        )


def button(text, name, callback, *, tip="", symbol=None, size=16):
    b = QPushButton(text)
    b.setObjectName(name)
    if tip:
        b.setAccessibleName(tip)
        b.setToolTip(tip)
    if symbol:
        b.setIcon(glyph(symbol))
        b.setIconSize(QSize(size, size))
    b.clicked.connect(lambda _checked=False: callback())
    return b


def key(row):
    return tuple(
        row[k]
        for k in (
            "inode",
            "pid",
            "start",
            "process",
            "protocol",
            "address",
            "port",
            "scope",
        )
    )


def endpoint(row):
    host = row["address"]
    return (f"[{host}]" if ":" in host else host) + f":{row['port']}"


def matches(row, terms):
    text = " ".join(
        [
            endpoint(row),
            row["protocol"],
            row["user"],
            str(row["pid"] or ""),
            row["process"],
            row["service"],
            "protected" if row["locked"] else "",
        ]
    )
    text = text.casefold()
    return all(term in text for term in terms)


class TitleBar(QFrame):
    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.window().windowHandle().startSystemMove()
        else:
            super().mousePressEvent(event)


class Window(QWidget):
    visibility_changed = pyqtSignal(bool)

    def __init__(self, tray_enabled=False, helper=HERE / "ports.py"):
        super().__init__(flags=Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setWindowTitle("Portlight")
        self.setWindowIcon(QIcon(str(ICON)))
        self.setStyleSheet((HERE / "window.qss").read_text(encoding="utf-8"))
        self.tray_enabled = tray_enabled
        self.helper = helper
        self.rows = []
        self.protocol = "All"
        self.field = "port"
        self.reverse = False
        self.limit = BATCH
        self.expanded = None
        self.force = set()
        self.pending = None
        self.busy = False
        self.child = None
        self.error = ""
        self.missing = []
        self.loaded = False
        self.last_draw = None
        self.settle_until = 0
        self.timer = QTimer(self)
        self.timer.setInterval(PERIOD * 1000)
        self.timer.timeout.connect(self.refresh_if_idle)
        self.timeout = QTimer(self)
        self.timeout.setSingleShot(True)
        self.timeout.timeout.connect(self.timed_out)
        self.notice_timer = QTimer(self)
        self.notice_timer.setSingleShot(True)
        self.notice_timer.timeout.connect(self.show_summary)

        outer = box(self)
        surface, root = frame("surface", vertical=True)
        self.surface = surface
        outer.addWidget(surface)
        self.build_header(root)
        self.build_list(root)
        self.build_footer(root)
        QShortcut(QKeySequence("Ctrl+R"), self, activated=self.refresh)
        QShortcut(QKeySequence("Ctrl+F"), self, activated=self.focus_search)
        QShortcut(QKeySequence("Ctrl+Q"), self, activated=QApplication.quit)
        self.refresh_view()
        self.resize_for_screen()

    def build_header(self, root):
        bar = TitleBar()
        header = box(bar, margins=(18, 14, 12, 12), spacing=6)
        logo = QLabel()
        logo.setPixmap(self.windowIcon().pixmap(32, 32))
        header.addWidget(logo)
        header.addSpacing(4)
        header.addWidget(label("Portlight", "title"), 1)
        self.live = button("Live", "live", self.toggle_refresh)
        self.live.setCheckable(True)
        self.live.setIconSize(QSize(12, 12))
        header.addWidget(self.live)
        header.addWidget(
            button(
                "",
                "iconButton",
                self.refresh,
                tip="Refresh ports (Ctrl+R)",
                symbol="refresh",
                size=18,
            )
        )
        header.addWidget(
            button(
                "",
                "close",
                self.close,
                tip="Hide to tray" if self.tray_enabled else "Close",
                symbol="close",
            )
        )
        root.addWidget(bar)

        search_row = box(margins=(18, 0, 18, 0))
        self.search = QLineEdit()
        self.search.setObjectName("search")
        self.search.setAccessibleName("Search ports")
        self.search.setPlaceholderText("Search port, process, address or PID")
        self.search.setMinimumHeight(41)
        pal = self.search.palette()
        pal.setColor(QPalette.ColorRole.PlaceholderText, QColor("#aebccd"))
        self.search.setPalette(pal)
        self.search.addAction(glyph("search"), QLineEdit.ActionPosition.LeadingPosition)
        self.clear = self.search.addAction(
            glyph("close"), QLineEdit.ActionPosition.TrailingPosition
        )
        self.clear.triggered.connect(self.search.clear)
        self.search.textChanged.connect(self.reset_view)
        search_row.addWidget(self.search)
        root.addLayout(search_row)

        filters = box(margins=(18, 13, 18, 12))
        tabs, tab_row = frame("tabs", margins=(3, 3, 3, 3), spacing=3)
        self.tabs = {}
        for name in ("All", "TCP", "UDP"):
            b = button(name, "tab", functools.partial(self.set_protocol, name))
            b.setCheckable(True)
            tab_row.addWidget(b)
            self.tabs[name] = b
        filters.addWidget(tabs)
        filters.addStretch()
        self.mine = button(
            "Mine",
            "mine",
            self.reset_view,
            symbol="user",
            tip="Only my sockets",
            size=15,
        )
        self.mine.setCheckable(True)
        self.mine.setMinimumHeight(32)
        filters.addWidget(self.mine)
        root.addLayout(filters)

    def build_list(self, root):
        headings, layout = frame("headings", margins=(18, 2, 19, 2))
        self.heads = {}
        for field in ("port", "process"):
            b = button(
                "",
                "heading",
                functools.partial(self.sort, field),
                tip=f"Sort by {field}",
            )
            if field == "port":
                b.setFixedWidth(PORT_WIDTH)
            self.heads[field] = b
            layout.addWidget(b, int(field == "process"))
        action = label("ACTION", "heading")
        action.setAlignment(CENTER)
        action.setFixedWidth(70)
        layout.addWidget(action)
        root.addWidget(headings)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setMinimumHeight(100)
        root.addWidget(self.scroll, 1)

    def build_footer(self, root):
        footer, layout = frame("footer", margins=(18, 9, 18, 9), spacing=7)
        self.summary = label("", "caption")
        self.summary.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.summary.setMinimumHeight(25)
        layout.addWidget(self.summary, 1)
        self.interval = label("", "caption")
        layout.addWidget(self.interval)
        self.question = label("", "question")
        self.question.setWordWrap(True)
        layout.addWidget(self.question, 1)
        self.cancel = button("Cancel", "cancel", self.cancel_confirm)
        self.accept = button("Stop", "accept", self.confirm)
        layout.addWidget(self.accept)
        layout.addWidget(self.cancel)
        root.addWidget(footer)
        self.cancel_confirm()

    def resize_for_screen(self):
        space = self.screen().availableGeometry()
        self.setFixedSize(min(466, space.width() - 12), min(669, space.height() - 24))

    def focus_search(self):
        self.search.setFocus()
        self.search.selectAll()

    def showEvent(self, event):
        super().showEvent(event)
        self.visibility_changed.emit(True)
        self.resize_for_screen()
        self.focus_search()
        self.toggle_refresh(refresh=False)
        self.refresh()

    def hideEvent(self, event):
        self.visibility_changed.emit(False)
        self.timer.stop()
        self.cancel_confirm()
        if not self.busy:
            self.abort()
        self.notice_timer.stop()
        self.rows = []
        self.missing = []
        self.error = ""
        self.loaded = False
        self.force.clear()
        self.search.clear()
        self.reset_view()
        super().hideEvent(event)

    def closeEvent(self, event):
        if self.tray_enabled:
            self.hide()
            event.ignore()
        else:
            event.accept()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            if self.pending:
                self.cancel_confirm()
            elif self.search.text():
                self.search.clear()
            else:
                self.close()
            return
        super().keyPressEvent(event)

    def toggle_refresh(self, refresh=True):
        self.timer.stop()
        if self.isVisible() and not self.live.isChecked():
            self.timer.start()
            if refresh:
                self.refresh()
        self.update_status()

    def update_status(self):
        paused = self.live.isChecked()
        color = "#ffcb85" if paused or self.error else "#75ebc6"
        self.live.setIcon(glyph("live", color))
        self.live.setText("Error" if self.error else "Paused" if paused else "Live")
        self.live.setToolTip(
            "Resume automatic refresh" if paused else "Pause automatic refresh"
        )
        self.interval.setText("Auto-refresh off" if paused else f"Every {PERIOD}s")

    def refresh_if_idle(self):
        if (
            self.isVisible()
            and not self.isMinimized()
            and not self.child
            and not self.pending
        ):
            self.request({"action": "list"})

    def refresh(self):
        if not self.busy:
            self.message("Refreshing…", 1000)
            self.request({"action": "list"})

    def abort(self):
        self.timeout.stop()
        if self.child is not None:
            process, self.child = self.child, None
            process.kill()
            process.waitForFinished(250)
            process.deleteLater()

    def timed_out(self):
        self.abort()
        if self.busy:
            self.fail("Stop timed out. Refresh to check the port.")
        else:
            self.fail("Refresh timed out. Check access to /proc.")

    def request(self, request):
        if self.busy:
            return
        self.abort()
        self.cancel_confirm()
        self.busy = request["action"] != "list"
        if self.busy:
            self.message(f"Stopping PID {request['row']['pid']}…", 10000)
        process = QProcess(self)
        self.child = process
        process.finished.connect(lambda *_: self.receive(process, request))
        process.errorOccurred.connect(lambda e: self.process_error(process, e))
        self.timeout.start(10000)
        process.start(sys.executable, ["-IS", str(self.helper), "request"])
        process.write(json.dumps(request).encode("utf-8"))
        process.closeWriteChannel()

    def process_error(self, process, error):
        if self.child is process and error == QProcess.ProcessError.FailedToStart:
            self.abort()
            self.fail("Could not start Python. Check the installation.")

    def receive(self, process, request):
        if self.child is not process:
            return
        self.child = None
        self.timeout.stop()
        self.busy = False
        process.deleteLater()
        if not self.isVisible():
            return
        try:
            data = json.loads(bytes(process.readAllStandardOutput()))
        except ValueError:
            data = None
        if not isinstance(data, dict):
            self.fail("Cannot read ports. Check Python and /proc.")
            return
        if (
            process.exitCode()
            or "error" in data
            or not isinstance(data.get("rows"), list)
        ):
            self.fail(data.get("error", "Could not read ports. Try refreshing."))
            return
        self.rows = data["rows"]
        self.loaded = True
        self.error = ""
        self.missing = data.get("missing", [])
        self.force.intersection_update(
            key(row) for row in self.rows if not row["locked"]
        )
        if "message" in data:
            self.settle_until = time.monotonic() + 0.65
            self.message(data["message"], 5500, data["outcome"] != "free")
            if data["outcome"] == "busy":
                self.force.add(key(request["row"]))
        elif self.summary.text() == "Refreshing…":
            self.notice_timer.stop()
        self.refresh_view()

    def fail(self, reason):
        self.rows = []
        self.busy = False
        self.missing = []
        self.error = reason
        self.force.clear()
        self.notice_timer.stop()
        self.refresh_view()

    def message(self, text, ms, warning=False):
        self.summary.setText(text)
        self.summary.setStyleSheet("color: #ffcb85" if warning else "color: #82ebca")
        self.interval.hide()
        self.notice_timer.start(ms)

    def show_summary(self):
        self.summary.setText(self.count_text)
        self.summary.setStyleSheet("")
        self.interval.setVisible(not self.pending)

    def set_protocol(self, name):
        self.protocol = name
        self.reset_view()

    def sort(self, field):
        self.reverse = field == self.field and not self.reverse
        self.field = field
        self.reset_view()

    def clear_filters(self):
        self.protocol = "All"
        self.mine.setChecked(False)
        self.search.clear()
        self.reset_view()
        self.focus_search()

    def reset_view(self):
        self.expanded = None
        self.limit = BATCH
        self.cancel_confirm()
        self.scroll.verticalScrollBar().setValue(0)
        self.refresh_view()

    def matching_rows(self):
        self.clear.setVisible(bool(self.search.text()))
        terms = self.search.text().casefold().split()
        rows = [
            r
            for r in self.rows
            if (not self.mine.isChecked() or r["mine"]) and matches(r, terms)
        ]
        for name, b in self.tabs.items():
            total = (
                len(rows) if name == "All" else sum(r["protocol"] == name for r in rows)
            )
            b.setText(f"{name}  {total}")
            b.setChecked(self.protocol == name)
        for field, b in self.heads.items():
            arrow = (" ↓" if self.reverse else " ↑") if field == self.field else ""
            b.setText(field.upper() + arrow)
        if self.protocol != "All":
            rows = [r for r in rows if r["protocol"] == self.protocol]
        if self.field == "process":
            rows.sort(
                key=lambda r: (r["process"] or r["service"] or r["user"]).casefold()
            )
        if self.reverse:
            rows.reverse()
        return rows

    def refresh_view(self):
        rows = self.matching_rows()
        total = len(self.rows)
        count = str(total) if len(rows) == total else f"{len(rows)} of {total}"
        locked = sum(bool(r["locked"]) for r in rows)
        noun = "listener" if total == 1 else "listeners"
        self.count_text = f"{count} {noun}  ·  {locked} protected"
        if self.missing:
            self.count_text = "Missing socket tables: " + ", ".join(self.missing)
        if self.error:
            self.count_text = "Refresh failed"
        self.update_status()
        if not self.notice_timer.isActive():
            self.show_summary()
        visible = rows[: self.limit]
        state = (
            visible,
            len(rows),
            self.expanded,
            frozenset(self.force),
            self.error,
            self.loaded,
        )
        if state == self.last_draw:
            return
        self.last_draw = state
        top = self.scroll.verticalScrollBar().value()
        content, layout = frame("results", vertical=True)
        if not visible:
            self.empty_state(layout)
        for row in visible:
            layout.addWidget(self.row_widget(row))
        if len(rows) > self.limit:
            layout.addWidget(
                button(f"Show more ({len(rows) - self.limit} left)", "link", self.more)
            )
        layout.addStretch()
        old = self.scroll.takeWidget()
        if old:
            old.hide()
            old.deleteLater()
        self.scroll.setWidget(content)
        self.scroll.verticalScrollBar().setValue(top)

    def more(self):
        self.limit += BATCH
        self.refresh_view()

    def empty_state(self, layout):
        layout.addStretch()
        reason = self.error or (
            "Looking for ports…"
            if not self.loaded
            else "No matching ports"
            if self.rows
            else "No active listeners"
        )
        layout.addWidget(label(reason, "empty"), 0, CENTER)
        layout.addSpacing(8)
        if not self.error and self.rows:
            layout.addWidget(
                button("Clear filters", "link", self.clear_filters), 0, CENTER
            )

    def row_widget(self, row):
        identity = key(row)
        expanded = self.expanded == identity
        container, stack = frame("expanded" if expanded else "row", vertical=True)
        line = box(margins=(9, 3, 11, 3), spacing=6)
        stack.addLayout(line)
        reveal = functools.partial(self.show_details, identity)
        info = button("", "info", reveal)
        info.setAccessibleName(
            f"{endpoint(row)} {row['protocol']} {row['process'] or row['service'] or row['user']}. Details"
        )
        info.setFixedHeight(53)
        details = box(info, margins=(9, 6, 6, 6))
        pbox, port = frame("portColumn", vertical=True, spacing=2)
        pbox.setFixedWidth(PORT_WIDTH)
        port.setContentsMargins(0, 0, 7, 0)
        main = box(spacing=7)
        main.addWidget(label(row["port"], "port"))
        main.addWidget(
            label(row["protocol"], row["protocol"].lower()), 0, ALIGN.AlignVCenter
        )
        main.addStretch()
        port.addLayout(main)
        port.addWidget(ShortLabel(row["address"], "address"))
        details.addWidget(pbox)
        process = box(vertical=True, spacing=2)
        process.addWidget(
            ShortLabel(row["process"] or row["service"] or "Hidden process", "process")
        )
        sub = (
            f"PID {row['pid']}  ·  {row['user']}"
            if row["pid"]
            else f"{row['user']}  ·  No PID"
        )
        process.addWidget(ShortLabel(sub, "secondary"))
        details.addLayout(process, 1)
        line.addWidget(info, 1)
        if row["locked"]:
            action = button("", "lock", reveal, symbol="lock", tip=row["locked"])
        else:
            force = identity in self.force
            text = "Force" if force else "Stop…" if row["handles"] > 1 else "Stop"
            action = button(
                text,
                "force" if force else "stop",
                functools.partial(self.ask, row, force),
                tip=f"{text} PID {row['pid']} on port {row['port']}",
            )
            action.setIcon(glyph("stop", "#ffa19e"))
            action.setIconSize(QSize(10, 10))
        action.setFixedSize(70, 31)
        line.addWidget(action)
        if expanded:
            stack.addLayout(self.details(row))
        return container

    def show_details(self, identity):
        self.expanded = identity if self.expanded != identity else None
        self.cancel_confirm()
        self.refresh_view()

    def details(self, row):
        layout = box(vertical=True, margins=(18, 0, 18, 11), spacing=2)
        value = endpoint(row)
        copy = button(
            value,
            "link",
            functools.partial(self.copy, value),
            symbol="copy",
            tip="Copy address",
        )
        layout.addWidget(copy)
        notes = []
        if row["service"]:
            notes.append(f"Unit  {row['service']}")
        if row.get("owners", 1) > 1:
            notes.append(f"Shared by {row['owners']} visible processes.")
        if row["handles"] > 1:
            notes.append(f"{row['handles']} sockets  ·  {row['related']}")
        if row["locked"]:
            notes.append(row["locked"])
        if row["pid"]:
            notes.insert(0, f"{row['process']}  ·  {row['user']}  ·  PID {row['pid']}")
        elif len(row["user"]) > 12:
            notes.insert(0, f"Owner  {row['user']}")
        # Give Qt a line break opportunity inside long unit names.
        display = re.sub(r"(\S{22})(?=\S)", lambda m: m[1] + "\u200b", "\n".join(notes))
        note = label(display, "note")
        note.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        note.setWordWrap(True)
        layout.addWidget(note)
        return layout

    def copy(self, text):
        QApplication.clipboard().setText(text)
        self.message("Address copied", 2000)

    def ask(self, row, force=False):
        if (
            self.busy
            or self.pending
            or row["locked"]
            or time.monotonic() < self.settle_until
        ):
            return
        if not force and row["handles"] == 1:
            self.request(dict(action="stop", row=row))
            return
        # Keep an in-flight refresh from moving rows under the confirmation.
        self.abort()
        self.pending = dict(action="kill" if force else "stop", row=row, confirmed=True)
        prompt = (
            f"Kill PID {row['pid']}? Unsaved work may be lost."
            if force
            else f"Stop PID {row['pid']} on all {row['handles']} sockets?"
        )
        if row.get("related"):
            prompt += f"\n{row['related']}"
        self.question.setText(prompt)
        self.accept.setText("Force kill" if force else "Stop")
        self.summary.hide()
        self.interval.hide()
        for item in (self.question, self.cancel, self.accept):
            item.show()
        self.cancel.setFocus()

    def cancel_confirm(self):
        self.pending = None
        for item in (self.question, self.cancel, self.accept):
            item.hide()
        self.summary.show()
        self.interval.setVisible(not self.notice_timer.isActive())

    def confirm(self):
        if self.pending:
            request = self.pending
            self.cancel_confirm()
            self.request(request)

    def present(self):
        if not self.isVisible() or self.isMinimized():
            self.showNormal()
        if QApplication.platformName() == "xcb":
            self.raise_()
            self.activateWindow()
        self.focus_search()

    def toggle(self):
        if self.isVisible() and not self.isMinimized():
            self.close()
        else:
            self.present()


class Receiver(QObject):
    """An instance can only be brought forward, toggled or closed over the bus."""

    def __init__(self, window):
        super().__init__()
        self.window = window

    @pyqtSlot(str)
    def command(self, action):
        if action == "show":
            self.window.present()
        elif action == "toggle":
            self.window.toggle()
        elif action == "quit":
            QApplication.quit()


def has_panel():
    if "gnome" not in os.environ.get("XDG_CURRENT_DESKTOP", "").casefold():
        return False
    try:
        active = subprocess.run(
            ["gnome-extensions", "list", "--active"],
            capture_output=True,
            text=True,
            timeout=1,
        )
        return META["uuid"] in active.stdout.splitlines()
    except (OSError, subprocess.TimeoutExpired):
        return False


def create_tray(window, app):
    tray = QSystemTrayIcon(window.windowIcon(), window)
    tray.setToolTip("Portlight")
    menu = QMenu(window)
    action = menu.addAction("Open Portlight", window.toggle)
    window.visibility_changed.connect(
        lambda visible: action.setText(
            "Hide Portlight" if visible else "Open Portlight"
        )
    )
    menu.addSeparator()
    menu.addAction("Quit Portlight", app.quit)
    tray.setContextMenu(menu)

    def activate(reason):
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.MiddleClick,
        ):
            window.toggle()
        elif reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            window.present()

    tray.activated.connect(activate)
    tray.show()
    return tray


def main():
    parser = argparse.ArgumentParser(
        description="Find local ports and stop the processes using them."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--tray", action="store_true", help="start hidden when a tray is available"
    )
    mode.add_argument("--window", action="store_true", help="use only a desktop window")
    mode.add_argument(
        "--toggle", action="store_true", help="toggle the existing window"
    )
    mode.add_argument(
        "--quit", action="store_true", help="quit the running desktop app"
    )
    parser.add_argument(
        "--version", action="version", version=f"Portlight {META['version-name']}"
    )
    args = parser.parse_args()
    if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        parser.error("Portlight needs a graphical session.")
    app = QApplication([sys.argv[0]])
    app.setApplicationName("Portlight")
    app.setDesktopFileName(SERVICE)
    app.setWindowIcon(QIcon(str(ICON)))
    bus = QDBusConnection.sessionBus()
    if bus.isConnected() and not bus.registerService(SERVICE):
        if args.tray:
            return 0
        msg = QDBusMessage.createMethodCall(SERVICE, BUS_PATH, SERVICE, "command")
        msg.setArguments(["quit" if args.quit else "toggle" if args.toggle else "show"])
        reply = bus.call(msg)
        if reply.type() == QDBusMessage.MessageType.ErrorMessage:
            print(reply.errorMessage(), file=sys.stderr)
            return 1
        return 0
    if args.quit:
        return 0
    use_tray = (
        not args.window and QSystemTrayIcon.isSystemTrayAvailable() and not has_panel()
    )
    app.setQuitOnLastWindowClosed(not use_tray)
    window = Window(use_tray)
    receiver = Receiver(window)
    if bus.isConnected():
        bus.registerObject(
            BUS_PATH, SERVICE, receiver, QDBusConnection.RegisterOption.ExportAllSlots
        )
    if use_tray:
        tray = create_tray(window, app)
        app.aboutToQuit.connect(tray.hide)
    app.aboutToQuit.connect(window.abort)
    if not args.tray or not use_tray:
        window.present()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
