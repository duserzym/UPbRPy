"""Shared version controls and Studio's updates and standards dialog."""

from html import escape
from PySide6 import QtCore, QtGui, QtWidgets
from GUI.standards_updates import STANDARDS_PAGE
from GUI.theme import active_theme
from GUI.updater import DOWNLOAD_PAGE
from GUI.labupdate.qt import (CheckUpdatesButton as SharedCheckUpdatesButton,
                              WhatsNewCard, NotesLabel, release_notes_url)
from GUI.labupdate.state import button_view


class CheckUpdatesButton(SharedCheckUpdatesButton):
    """One status-bar control for the running version and both update types."""
    def __init__(self, updater, open_settings=None, parent=None):
        self._dialog = None
        super().__init__(updater, open_settings or self.open_dialog, parent)
        updater.standardsChanged.connect(self._standards_changed)

    @QtCore.Slot()
    def _standards_changed(self):
        self._changed(self.updater.state)

    def _changed(self, state):
        super()._changed(state)
        self.setText(f"v{self.updater.version.removeprefix('v')}")
        self.setFixedSize(self.fontMetrics().horizontalAdvance(self.text()) + 38,
                          max(21, self.fontMetrics().height() + 4))
        action = "Open update actions"
        if state.status in {"idle", "none", "error", "unsupported"}:
            action = "Check for updates and open update actions"
        if self.updater.standards.warning and (self.updater.standards.snapshot_path or self.updater.standards.validation_error):
            self.setProperty("badge", True)
            action = ("Open app and standards updates" if state.status in {"available", "ready", "downloading"}
                      else "Review standards update")
        view = button_view(state, self.updater.version, self.updater.auto_download)
        self.setToolTip(f"{self.text()} · {action} · {view.text}")
        self.update()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QtCore.QEvent.Type.FontChange:
            self._changed(self.updater.state)

    def _toggle(self):
        controller = getattr(self.window(), "standards_controller", None)
        root = self.window()
        if controller is None and hasattr(root, "tabs"):
            controller = getattr(root.tabs.currentWidget(), "standards_controller", None)
        if self.updater.state.status in {"available", "ready", "downloading"} and self.updater.standards.warning:
            self.open_dialog()
            return
        if controller and self.updater.standards.warning and (self.updater.standards.snapshot_path or self.updater.standards.validation_error):
            controller.show_notice()
        else:
            super()._toggle()

    def paintEvent(self, event):
        # Keep the host's button surface and focus/hover styling. Only the
        # contents differ from the shared icon-only updater control.
        option = QtWidgets.QStyleOptionToolButton()
        self.initStyleOption(option)
        option.text = ""
        painter = QtWidgets.QStylePainter(self)
        painter.drawComplexControl(QtWidgets.QStyle.ComplexControl.CC_ToolButton, option)
        painter.setPen(self.palette().color(QtGui.QPalette.ColorRole.ButtonText))
        painter.drawText(QtCore.QRect(7, 0, self.width() - 32, self.height()),
                         QtCore.Qt.AlignmentFlag.AlignVCenter | QtCore.Qt.AlignmentFlag.AlignLeft,
                         self.text())
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        painter.save()
        painter.translate(self.width() - 13, self.height() / 2)
        painter.rotate(self._angle)
        painter.setPen(QtGui.QPen(self.palette().color(QtGui.QPalette.ColorRole.ButtonText), 1.6,
                                  QtCore.Qt.PenStyle.SolidLine, QtCore.Qt.PenCapStyle.RoundCap))
        for rotation in (0, 180):
            painter.save()
            painter.rotate(rotation)
            painter.drawArc(QtCore.QRectF(-6, -6, 12, 12), 20 * 16, 140 * 16)
            painter.drawPolyline(QtGui.QPolygonF([QtCore.QPointF(-7, -5), QtCore.QPointF(-5.6, -2), QtCore.QPointF(-2.5, -3.5)]))
            painter.restore()
        painter.restore()
        if self.property("badge"):
            theme = active_theme()
            check = self.updater.standards
            critical = bool(check.difference and check.difference.calibration_standards
                            and any(e["importance"] == "critical" for e in check.difference.reasons))
            painter.setPen(QtGui.QPen(QtGui.QColor("white"), 1.5))
            painter.setBrush(QtGui.QColor("#d97706" if critical else theme.accent))
            painter.drawEllipse(QtCore.QPointF(self.width() - 5, 5), 4, 4)
        painter.end()

    def open_dialog(self, manual=False):
        """Open the shared updater's dialog; Help also requests a manual check."""
        if self._dialog is None:
            self._dialog = UpdatesDialog(self.updater, self.window())
            self._dialog.destroyed.connect(self._forget_dialog)
        elif self._dialog.parentWidget() is not self.window():
            self._dialog.setParent(self.window(), self._dialog.windowFlags())
        self._dialog.show()
        self._dialog.raise_()
        self._dialog.activateWindow()
        if manual:
            self.updater.check(manual=True)
        return self._dialog

    def _forget_dialog(self, *_args):
        self._dialog = None


def _last_check(updater):
    value = updater.prefs.value("updates/last_check", "", type=str)
    date = QtCore.QDateTime.fromString(value, QtCore.Qt.DateFormat.ISODate)
    return date.toLocalTime().toString("HH:mm") if date.isValid() else "Never"


class UpdatesDialog(QtWidgets.QDialog):
    """Update status, release notes and persistent download preferences."""

    def __init__(self, updater, parent=None):
        super().__init__(parent)
        self.updater = updater
        self.setObjectName("UpdatesDialog")
        self.setWindowTitle("Updates")
        self.resize(520, 420)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(10)
        self.heading = QtWidgets.QLabel(f"UPbRPy Studio v{updater.version}")
        font = self.heading.font()
        font.setBold(True)
        self.heading.setFont(font)
        layout.addWidget(self.heading)
        self.status = QtWidgets.QLabel()
        self.status.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.details = QtWidgets.QLabel()
        self.details.setWordWrap(True)
        self.details.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        layout.addWidget(self.details)
        row = QtWidgets.QHBoxLayout()
        self.check_button = QtWidgets.QPushButton("Check now")
        self.check_button.clicked.connect(lambda: updater.check(manual=True))
        self.download_button = QtWidgets.QPushButton("Download")
        self.download_button.clicked.connect(updater.download)
        self.restart_button = QtWidgets.QPushButton("Restart to update")
        self.restart_button.clicked.connect(updater.install)
        self.page_button = QtWidgets.QPushButton("Open download page")
        self.page_button.clicked.connect(lambda: QtGui.QDesktopServices.openUrl(QtCore.QUrl(DOWNLOAD_PAGE)))
        for button in (self.check_button, self.download_button, self.restart_button, self.page_button):
            row.addWidget(button)
        row.addStretch()
        layout.addLayout(row)
        self.auto_checkbox = QtWidgets.QCheckBox("Download updates automatically")
        self.auto_checkbox.setChecked(updater.auto_download)
        self.auto_checkbox.toggled.connect(self._auto_changed)
        layout.addWidget(self.auto_checkbox)
        self.last_check = QtWidgets.QLabel()
        self.last_check.setWordWrap(True)
        layout.addWidget(self.last_check)
        self.notes = NotesLabel()
        layout.addWidget(self.notes, 1)
        self.notes_link = QtWidgets.QLabel()
        self.notes_link.linkActivated.connect(lambda _: QtGui.QDesktopServices.openUrl(QtCore.QUrl(release_notes_url(self.updater))))
        layout.addWidget(self.notes_link)
        self.standards_status = QtWidgets.QLabel()
        self.standards_status.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.standards_status.setWordWrap(True)
        layout.addWidget(self.standards_status)
        standards_row = QtWidgets.QHBoxLayout()
        self.standards_check = QtWidgets.QPushButton("Check standards")
        self.standards_check.clicked.connect(lambda: updater.check_standards())
        standards_row.addWidget(self.standards_check)
        self.standards_ack = QtWidgets.QPushButton("Acknowledge library change")
        self.standards_ack.clicked.connect(updater.acknowledge_standards)
        standards_row.addWidget(self.standards_ack)
        standards_page = QtWidgets.QPushButton("Standards on GitHub")
        standards_page.clicked.connect(
            lambda: QtGui.QDesktopServices.openUrl(QtCore.QUrl(STANDARDS_PAGE)))
        standards_row.addWidget(standards_page)
        standards_row.addStretch()
        layout.addLayout(standards_row)
        self.standards_review = QtWidgets.QPushButton("Review standards update")
        self.standards_review.clicked.connect(self._review_standards)
        standards_row.addWidget(self.standards_review)
        self.standards_rollback = QtWidgets.QPushButton("Roll back standards")
        self.standards_rollback.clicked.connect(lambda: self._controller().adopt(rollback=True) if self._controller() else None)
        layout.addWidget(self.standards_rollback)
        self.standards_sessions = QtWidgets.QPushButton("Review open sessions")
        self.standards_sessions.clicked.connect(lambda: self._controller().review_sessions() if self._controller() else None)
        layout.addWidget(self.standards_sessions)
        self.auto_standards = QtWidgets.QCheckBox("Check standards automatically")
        self.auto_standards.setChecked(updater.auto_standards)
        self.auto_standards.toggled.connect(updater.set_auto_standards)
        layout.addWidget(self.auto_standards)
        updater.stateChanged.connect(self._changed)
        updater.standardsChanged.connect(self._standards_changed)
        self._standards_changed()
        QtWidgets.QApplication.instance().installEventFilter(self)
        self._style()
        self._changed(updater.state)

    def eventFilter(self, watched, event):
        if event.type() == QtCore.QEvent.Type.DynamicPropertyChange:
            if bytes(event.propertyName()) == b"upbrpy.resolved_theme":
                self._style()
        return super().eventFilter(watched, event)

    def _style(self):
        theme = active_theme()
        self.setStyleSheet(f"""
            QDialog#UpdatesDialog {{ background: {theme.window}; color: {theme.text}; }}
            QDialog#UpdatesDialog QLabel {{ color: {theme.text}; }}
            QDialog#UpdatesDialog QPlainTextEdit {{ background: {theme.input_bg};
                color: {theme.text}; border: 1px solid {theme.input_border}; border-radius: 6px; }}
        """)
        self._set_notes_link()

    def _set_notes_link(self):
        self.notes_link.setText('<a href="release">Release notes</a>')

    def _auto_changed(self, checked):
        self.updater.set_auto_download(checked)

    def _changed(self, state):
        view = button_view(state, self.updater.version, self.updater.auto_download)
        self.status.setText(view.text)
        self.check_button.setEnabled(not view.busy)
        self.download_button.setVisible(view.action == "download")
        self.restart_button.setVisible(view.action == "restart")
        self.page_button.setVisible(view.action == "page")
        raw = " ".join(state.message.split())
        self.details.setText("Details: " + (raw[:119] + "…" if len(raw) > 120 else raw))
        self.details.setVisible(state.status == "error")
        self.last_check.setText(f"Last check: {_last_check(self.updater)} · "
                                + self.updater.prefs.value("updates/last_result", "Not checked yet", type=str))
        self.notes.setText(getattr(state.info, "notes", "") if state.status in {"available", "ready"} else "")
        self.notes.setVisible(bool(self.notes.text()))
        self.notes_link.setVisible(state.status in {"available", "ready"})
        self._set_notes_link()

    def _controller(self):
        root = self.parentWidget()
        if hasattr(root, "tabs"):
            root = root.tabs.currentWidget()
        return getattr(root, "standards_controller", None)

    def _review_standards(self):
        if self._controller():
            self._controller().show_notice()

    def _standards_changed(self):
        status = self.updater.standards
        message = "Checking standards…" if self.updater.standards_checking else status.message
        if self.updater.standards_library_changed:
            message += " Warning: the configured library changed since you last reviewed it."
        self.standards_status.setText(message)
        self.standards_status.setToolTip(escape("\n".join((*status.changed, status.details))))
        self.standards_check.setEnabled(not self.updater.standards_checking)
        self.standards_ack.setVisible(self.updater.standards_library_changed)
        self.standards_sessions.setVisible(bool(self._controller() and self._controller()._review_prompt))
        self.standards_review.setVisible(bool(status.snapshot_path and status.warning))
        from GUI.standards_refresh import LibraryStore
        try:
            self.standards_rollback.setVisible(bool(LibraryStore().state().get("previous")))
        except (ValueError, OSError):
            self.standards_rollback.hide()
