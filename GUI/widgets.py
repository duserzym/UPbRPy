from __future__ import annotations

import os
import html
import re
import sys
import weakref
from collections.abc import Callable, Iterable
from html import escape
from types import MethodType

import numpy as np
import pandas as pd

os.environ.setdefault("PYQTGRAPH_QT_LIB", "PySide6")

from PySide6 import QtCore, QtGui, QtWidgets

import pyqtgraph as pg
from pyqtgraph.graphicsItems.LegendItem import ItemSample

from GUI.services import CHANNEL_SECTIONS, _parse_channel_name, current_standard_archive
from GUI.state import ReductionSession
from GUI.selection_windows import EDGE_NAMES, EDGE_LABELS, constrain_window_edit
from GUI.legend_series import LegendSeries
from GUI.spot_colours import (SpotColours, SAMPLE_PALETTE as _REVIEW_SAMPLE_COLORS,
                              SPOT_PALETTE as _DIAG_SPOT_COLORS)
from GUI.review_fits import ReviewFitPanel
from GUI.theme import NeumorphicFrame, ThemeSpec, active_theme, theme_color
from GUI.workers import FunctionWorker
from GUI.stage_process import StageTask, calibration_preview, enabled as stage_process_enabled
from UPbRPy.isochron import tera_wasserburg_point, wetherill_point
from UPbRPy.naming import natural_sort_key
from UPbRPy.isoplot import format_age_label, nice_step, visible_concordia_age_labels
from UPbRPy.results import format_mswd, format_value_with_uncertainty, weighted_mean_and_mswd
from UPbRPy.ratios import (
    excel_plateau_inlier_mask,
    normalize_plateau_filter_method,
)


_MASS_RE = re.compile(r'^(\d+)\s*([A-Za-z]+)$')


def _disable_si_prefix(axis: pg.AxisItem) -> None:
    """Keep raw tick values through pyqtgraph 0.14's prefix refresh paths."""
    def update_auto_si_prefix(axis):
        if axis.autoSIPrefix:
            type(axis).updateAutoSIPrefix(axis)
        else:
            axis.autoSIPrefixScale = 1.0
            axis.labelUnitPrefix = ""
            axis._updateLabel()

    axis.updateAutoSIPrefix = MethodType(update_auto_si_prefix, axis)
    axis.autoSIPrefix = False
    axis.updateAutoSIPrefix()


class CalibrationPanel(QtWidgets.QWidget):
    """Calibration sub-tabs with a shared state and confirmation area."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.header = QtWidgets.QVBoxLayout()
        self.header.setSpacing(4)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(4)
        layout.addLayout(self.header)
        self.tabs = QtWidgets.QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.tabBar().setDrawBase(False)
        layout.addWidget(self.tabs, 1)

    # Retain the inspector page's tab API for callers selecting Calibration.
    def addTab(self, widget, title):
        return self.tabs.addTab(widget, title)

    def setCurrentIndex(self, index):
        self.tabs.setCurrentIndex(index)

    def currentIndex(self):
        return self.tabs.currentIndex()

    def currentWidget(self):
        return self.tabs.currentWidget()

    def widget(self, index):
        return self.tabs.widget(index)

    def tabText(self, index):
        return self.tabs.tabText(index)

    def count(self):
        return self.tabs.count()


class CalibrationScrollArea(QtWidgets.QScrollArea):
    """Keep a calibration form's width within its scroll viewport."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

    def setWidget(self, widget):
        widget.setMinimumWidth(0)
        widget.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)
        if widget.layout():
            widget.layout().setSizeConstraint(QtWidgets.QLayout.SizeConstraint.SetNoConstraint)
        widget.installEventFilter(self)
        super().setWidget(widget)
        self._fit_width()

    def viewportEvent(self, event):
        result = super().viewportEvent(event)
        if event.type() == QtCore.QEvent.Type.Resize:
            self._fit_width()
        return result

    def _fit_width(self):
        if self.widget() is not None:
            page = self.widget()
            width = self.viewport().width()
            page.setFixedWidth(width)
            if page.layout():
                page.setMinimumHeight(max(page.layout().minimumSize().height(), page.layout().heightForWidth(width)))

    def eventFilter(self, watched, event):
        if watched is self.widget() and event.type() == QtCore.QEvent.Type.LayoutRequest:
            self._fit_width()
        return super().eventFilter(watched, event)


class _CalibrationChipLayout(QtWidgets.QLayout):
    """Wrap material pills, allowing long labels to elide within one row."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._items = []
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(4)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):
        return QtCore.Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._arrange(QtCore.QRect(0, 0, width, 0), measure=True)

    def minimumSize(self):
        return QtCore.QSize(0, 0)

    def sizeHint(self):
        return QtCore.QSize(200, self.heightForWidth(200))

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._arrange(rect)

    def _arrange(self, rect, *, measure=False):
        x, y, row_height = rect.x(), rect.y(), 0
        for item in self._items:
            hint = item.sizeHint()
            width = min(max(1, rect.width()), hint.width())
            if row_height and x + width > rect.right() + 1:
                x, y, row_height = rect.x(), y + row_height + self.spacing(), 0
            if not measure:
                item.setGeometry(QtCore.QRect(x, y, width, hint.height()))
            x += width + self.spacing()
            row_height = max(row_height, hint.height())
        return y - rect.y() + row_height


class CalibrationMaterialList(QtWidgets.QWidget):
    """Compact removable materials, updated only when their row data changes."""

    remove_requested = QtCore.Signal(str)

    def __init__(self, parent=None, *, chips=False):
        super().__init__(parent)
        self.chips = chips
        self.rows = None
        self._add_button = None
        self.grid = _CalibrationChipLayout(self) if chips else QtWidgets.QVBoxLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(4)
        self.setMinimumWidth(0)

    def set_add_button(self, button):
        """Place the Add pill in the same wrapping layout as the materials."""
        self._add_button = button
        self.grid.addWidget(button)

    def set_materials(self, rows):
        """Show ``(name, count, detail, status[, tooltip])`` rows."""
        rows = tuple(rows)
        if rows == self.rows:
            return
        self.rows = rows
        while self.grid.count():
            item = self.grid.takeAt(0)
            if item.widget() and item.widget() is not self._add_button:
                item.widget().hide()
                item.widget().deleteLater()
        for values in rows:
            name, count, detail, status = values[:4]
            tooltip = values[4] if len(values) > 4 else ""
            row = QtWidgets.QFrame()
            row.setMinimumWidth(0)
            row.setToolTip(tooltip)
            layout = QtWidgets.QHBoxLayout(row)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(4)
            if self.chips:
                row.setObjectName("CalibrationMaterialChip")
                row.setStyleSheet("QFrame#CalibrationMaterialChip { border: 1px solid palette(mid); "
                                 "border-radius: 9px; background: palette(button); }")
                layout.setContentsMargins(7, 1, 4, 1)
                label = ElidedLabel(name)
                label.setSizePolicy(QtWidgets.QSizePolicy.Policy.Preferred, QtWidgets.QSizePolicy.Policy.Preferred)
                label.setStyleSheet("font-size: 11px;")
                layout.addWidget(label, 1)
            else:
                lines = QtWidgets.QVBoxLayout()
                lines.setSpacing(1)
                heading = QtWidgets.QHBoxLayout()
                heading.setSpacing(4)
                icon = QtWidgets.QLabel()
                icon.setObjectName("CalibrationMaterialStatus")
                icon.setFixedWidth(13)
                if status == "warn":
                    icon.setPixmap(self.style().standardIcon(
                        QtWidgets.QStyle.StandardPixmap.SP_MessageBoxWarning).pixmap(12, 12))
                elif status == "ok":
                    icon.setPixmap(self.style().standardIcon(
                        QtWidgets.QStyle.StandardPixmap.SP_DialogApplyButton).pixmap(12, 12))
                    icon.setAccessibleName("Within 2σ")
                heading.addWidget(icon)
                label = ElidedLabel(name)
                label.setToolTip(tooltip)
                label.setStyleSheet("font-size: 11px;")
                heading.addWidget(label, 1)
                count_label = QtWidgets.QLabel(f"{count} an.")
                count_label.setObjectName("SecondaryText")
                count_label.setStyleSheet("font-size: 10px;")
                heading.addWidget(count_label)
                lines.addLayout(heading)
                if detail:
                    quality = ElidedLabel(detail)
                    quality.setToolTip(tooltip)
                    quality.setObjectName("SecondaryText")
                    quality.setStyleSheet("font-size: 10px;")
                    lines.addWidget(quality)
                layout.addLayout(lines, 1)
            label.setTextFormat(QtCore.Qt.TextFormat.PlainText)
            remove = QtWidgets.QToolButton()
            remove.setText("×")
            remove.setToolTip(f"Remove {name}")
            remove.setAccessibleName(f"Remove {name}")
            remove.setStyleSheet("QToolButton { padding: 0; border: none; background: transparent; "
                                "min-width: 16px; min-height: 16px; font-size: 12px; }")
            remove.clicked.connect(lambda _checked=False, value=name: self.remove_requested.emit(value))
            layout.addWidget(remove, 0, QtCore.Qt.AlignmentFlag.AlignVCenter)
            self.grid.addWidget(row)
        if self._add_button is not None:
            self.grid.addWidget(self._add_button)


class IssueBanner(QtWidgets.QFrame):
    """Dismissible inline issue with recovery actions and collapsed details."""

    undo_requested = QtCore.Signal()
    fix_requested = QtCore.Signal(object, str)
    dismissed = QtCore.Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("ReductionIssueBanner")
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(4)
        heading = QtWidgets.QHBoxLayout()
        self.message = QtWidgets.QLabel()
        self.message.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.message.setWordWrap(True)
        heading.addWidget(self.message, 1)
        self.dismiss_button = QtWidgets.QToolButton()
        self.dismiss_button.setText("Dismiss")
        self.dismiss_button.clicked.connect(self._dismiss)
        heading.addWidget(self.dismiss_button, 0, QtCore.Qt.AlignmentFlag.AlignTop)
        layout.addLayout(heading)
        self.next_step = QtWidgets.QLabel()
        self.next_step.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.next_step.setWordWrap(True)
        layout.addWidget(self.next_step)
        actions = QtWidgets.QHBoxLayout()
        self.undo_button = QtWidgets.QPushButton("Go back to previous settings")
        self.undo_button.clicked.connect(self.undo_requested.emit)
        actions.addWidget(self.undo_button)
        self.details_button = QtWidgets.QPushButton("Show details")
        self.details_button.setCheckable(True)
        self.details_button.toggled.connect(self._toggle_details)
        actions.addWidget(self.details_button)
        actions.addStretch()
        layout.addLayout(actions)
        self.fix_actions = QtWidgets.QHBoxLayout()
        layout.addLayout(self.fix_actions)
        self.details = QtWidgets.QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setMaximumHeight(120)
        layout.addWidget(self.details)
        self.details.hide()
        self.hide()

    def _toggle_details(self, checked):
        self.details.setVisible(checked)
        self.details_button.setText("Hide details" if checked else "Show details")

    def _dismiss(self):
        self.hide()
        self.dismissed.emit()

    def show_issue(self, issue, *, stage=None, details="", can_undo=False):
        """Display an error or notice without entering a modal event loop."""
        self.issue = issue
        stage = getattr(issue, "stage", None) or stage or "Reduction"
        self.stage = str(stage)
        self.message.setText(f"{self.stage.replace('_', ' ').capitalize()}: {getattr(issue, 'message', str(issue))}")
        self.next_step.setText(getattr(issue, "next_step", "Review the settings for this step and try again."))
        self.undo_button.setVisible(can_undo)
        self.details.setPlainText(details)
        self.details_button.setChecked(False)
        self.details_button.setVisible(bool(details))
        self.details.hide()
        while self.fix_actions.count():
            item = self.fix_actions.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for code in getattr(issue, "fixes", ()):
            label = {"choose_standard": "Choose standard", "enter_value": "Enter value"}.get(code)
            if label:
                button = QtWidgets.QPushButton(label)
                button.clicked.connect(lambda _checked=False, action=code: self.fix_requested.emit(issue, action))
                self.fix_actions.addWidget(button)
        self.fix_actions.addStretch()
        self.show()


class ReductionNoticeList(QtWidgets.QScrollArea):
    """Compact, non-blocking reference-value notices for calibration controls."""

    fix_requested = QtCore.Signal(object, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.setMaximumHeight(170)
        self.setMinimumHeight(0)
        self.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.notices = []
        self.hide()

    def set_notices(self, notices):
        """Replace only changed notice rows, retaining scroll position otherwise."""
        if self.notices == list(notices):
            return
        self.notices = list(notices)
        content = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        for notice in notices:
            label = QtWidgets.QLabel(notice.message)
            label.setWordWrap(True)
            label.setTextFormat(QtCore.Qt.TextFormat.PlainText)
            if notice.level == "info":
                label.setObjectName("SecondaryText")
            layout.addWidget(label)
            actions = QtWidgets.QHBoxLayout()
            actions.setSpacing(8)
            for code in notice.fixes:
                button = QtWidgets.QToolButton()
                button.setText({"choose_standard": "Choose standard", "enter_value": "Enter value"}.get(code, code))
                button.setStyleSheet("QToolButton { border: none; background: transparent; padding: 0; "
                                    "font-size: 10px; color: palette(highlighted-text); text-decoration: underline; }")
                button.clicked.connect(lambda _checked=False, item=notice, action=code: self.fix_requested.emit(item, action))
                actions.addWidget(button)
            actions.addStretch()
            layout.addLayout(actions)
        previous = self.takeWidget()
        if previous is not None:
            previous.deleteLater()
        content.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)
        self.setWidget(content)
        self.setVisible(bool(notices))
        self._fit_notice_height()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_notice_height()

    def _fit_notice_height(self):
        content = self.widget()
        if content is not None:
            content.setFixedWidth(self.viewport().width())
            height = content.layout().heightForWidth(self.viewport().width())
            self.setFixedHeight(min(170, max(0, height)))


class PendingChangeBar(QtWidgets.QFrame):
    """Inline confirmation and one-level undo for a destructive setting change."""

    apply_requested = QtCore.Signal()
    cancel_requested = QtCore.Signal()
    undo_requested = QtCore.Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        self.message = QtWidgets.QLabel()
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        buttons = QtWidgets.QHBoxLayout()
        self.apply_button = QtWidgets.QPushButton("Apply")
        self.cancel_button = QtWidgets.QPushButton("Cancel")
        self.undo_button = QtWidgets.QPushButton("Undo")
        for button, signal in ((self.apply_button, self.apply_requested),
                               (self.cancel_button, self.cancel_requested),
                               (self.undo_button, self.undo_requested)):
            button.clicked.connect(signal.emit)
            buttons.addWidget(button)
        layout.addLayout(buttons)
        self.hide()

    def show_pending(self, message: str) -> None:
        """Show the proposed change with Apply and Cancel actions."""
        self.message.setText(message)
        self.apply_button.show()
        self.cancel_button.show()
        self.undo_button.hide()
        self.show()

    def show_undo(self, label: str) -> None:
        """Show an applied change with its Undo action."""
        self.message.setText(f"Changed {label}.")
        self.apply_button.hide()
        self.cancel_button.hide()
        self.undo_button.show()
        self.show()


def _parse_channel(name: str) -> tuple[str, str] | None:
    """Return (Element_Capitalized, mass_str) for '238U' / 'U238', else None."""
    return _parse_channel_name(name)


class _RoundedCanvas:
    """Clip only the outer canvas corners; plot items retain normal rendering."""

    def resizeEvent(self, event):
        super().resizeEvent(event)
        path = QtGui.QPainterPath()
        path.addRoundedRect(QtCore.QRectF(self.rect()), 11, 11)
        self.setMask(QtGui.QRegion(path.toFillPolygon().toPolygon()))


class RoundedPlotWidget(_RoundedCanvas, pg.PlotWidget):
    """An opaque scientific plot with rounded outer corners."""


class RoundedGraphicsLayoutWidget(_RoundedCanvas, pg.GraphicsLayoutWidget):
    """A rounded canvas for multi-panel scientific plots."""


class RoundedLegendItem(pg.LegendItem):
    """Paint a compact rounded legend without a graphics effect."""

    def paint(self, painter, *args):
        if not self.items:
            return
        theme = active_theme()
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        fill = theme_color(theme.glass_strong)
        painter.setBrush(fill)
        painter.setPen(QtGui.QPen(theme_color(theme.input_border), 1))
        painter.drawRoundedRect(self.boundingRect().adjusted(0.5, 0.5, -0.5, -0.5), 9, 9)


def _rounded_legend(plot, **options):
    legend = RoundedLegendItem(**options)
    legend.setParentItem(plot.vb)
    plot.legend = legend
    return legend


class _PillLineLabel(pg.InfLineLabel):
    def itemChange(self, change, value):
        # TextItem disconnects its paint slot only on a later paint in a
        # different scene. Removed labels never paint again, and their cycle
        # with InfiniteLine delays destruction until GC, possibly during
        # PySide signal dispatch. Disconnect while the receiver is alive.
        if change == self.GraphicsItemChange.ItemSceneChange:
            scene = getattr(self, "_lastScene", None)
            if scene is not None:
                try:
                    scene.sigPrepareForPaint.disconnect(self.updateTransform)
                except (RuntimeError, TypeError):
                    pass  # pyqtgraph already disconnected it
                self._lastScene = None
        return super().itemChange(change, value)

    def updatePosition(self):
        super().updatePosition()
        if callback := getattr(self, "position_callback", None):
            callback()

    def paint(self, painter, *args):
        # Keep pyqtgraph's transform and drag handling; paint only the background.
        super().paint(painter, *args)
        theme = active_theme()
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        painter.setBrush(theme_color(theme.glass_strong))
        painter.setPen(QtGui.QPen(theme_color(theme.input_border), 1))
        rect = self.textItem.mapRectToParent(self.textItem.boundingRect())
        painter.drawRoundedRect(rect, rect.height()/2, rect.height()/2)


class WrappingButton(QtWidgets.QPushButton):
    """A native push button that paints its full label on wrapped lines."""

    def __init__(self, text: str, parent=None):
        super().__init__(text, parent)
        self.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Fixed,
        )
        self.setToolTip(text)
        self.setAccessibleName(text)

    def _text_rect(self, width: int, height: int) -> QtCore.QRect:
        option = QtWidgets.QStyleOptionButton()
        self.initStyleOption(option)
        option.rect = QtCore.QRect(0, 0, width, height)
        return self.style().subElementRect(
            QtWidgets.QStyle.SubElement.SE_PushButtonContents, option, self,
        )

    def heightForWidth(self, width: int) -> int:
        if self.property("compactIcon"):
            return 28
        rect = self._text_rect(max(width, 40), 1000)
        text_height = self.fontMetrics().boundingRect(
            QtCore.QRect(0, 0, max(1, rect.width()), 1000),
            QtCore.Qt.TextFlag.TextWordWrap, self.text(),
        ).height()
        return text_height + 1000 - rect.height() + 2

    def sizeHint(self) -> QtCore.QSize:
        return QtCore.QSize(160, self.heightForWidth(max(160, self.width())))

    def minimumSizeHint(self) -> QtCore.QSize:
        if self.property("compactIcon"):
            return QtCore.QSize(24, 28)
        return QtCore.QSize(80, self.heightForWidth(max(80, self.width())))

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self.setFixedHeight(self.heightForWidth(event.size().width()))

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        option = QtWidgets.QStyleOptionButton()
        self.initStyleOption(option)
        if self.property("compactIcon"):
            painter = QtWidgets.QStylePainter(self)
            painter.drawControl(QtWidgets.QStyle.ControlElement.CE_PushButton, option)
            return
        option.text = ""
        painter = QtWidgets.QStylePainter(self)
        painter.drawControl(QtWidgets.QStyle.ControlElement.CE_PushButton, option)
        painter.drawItemText(
            self._text_rect(self.width(), self.height()),
            QtCore.Qt.AlignmentFlag.AlignCenter | QtCore.Qt.TextFlag.TextWordWrap,
            option.palette, self.isEnabled(), self.text(),
            QtGui.QPalette.ColorRole.ButtonText,
        )


class SegmentButton(QtWidgets.QToolButton):
    """A segment whose full title stays in its tooltip when space is tight."""

    def minimumSizeHint(self):
        return QtCore.QSize(24, self.sizeHint().height())

    def paintEvent(self, event):
        option = QtWidgets.QStyleOptionToolButton()
        self.initStyleOption(option)
        option.text = self.fontMetrics().elidedText(self.text(), QtCore.Qt.TextElideMode.ElideRight, max(8, self.width()-8))
        painter = QtWidgets.QStylePainter(self)
        painter.drawComplexControl(QtWidgets.QStyle.ComplexControl.CC_ToolButton, option)


class _WorkflowRailDelegate(QtWidgets.QStyledItemDelegate):
    """Connect existing stage icons without changing their labels or state."""

    def paint(self, painter, option, index):
        if not self.parent().property("compactRail"):
            super().paint(painter, option, index)
            styled = QtWidgets.QStyleOptionViewItem(option)
            self.initStyleOption(styled, index)
            icon_rect = self.parent().style().subElementRect(
                QtWidgets.QStyle.SubElement.SE_ItemViewItemDecoration, styled, self.parent())
            self._paint_connector(painter, option.rect, icon_rect, index)
            return
        theme = active_theme()
        painter.save()
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        rect = option.rect.adjusted(1, 1, -1, -1)
        selected = bool(option.state & QtWidgets.QStyle.StateFlag.State_Selected)
        if selected or option.state & QtWidgets.QStyle.StateFlag.State_MouseOver:
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(theme_color(theme.accent_soft if selected else theme.row_hover))
            painter.drawRoundedRect(QtCore.QRectF(rect), 7, 7)
        self._paint_connector(painter, option.rect, QtCore.QRect(rect.left()+5, rect.center().y()-10, 20, 20), index)
        icon = index.data(QtCore.Qt.ItemDataRole.DecorationRole)
        icon.paint(painter, QtCore.QRect(rect.left()+5, rect.center().y()-10, 20, 20))
        font = option.font
        font.setPixelSize(9)
        painter.setFont(font)
        painter.setPen(QtGui.QColor(theme.accent if selected else theme.muted))
        painter.drawText(rect.adjusted(27, 0, -2, 0), QtCore.Qt.AlignmentFlag.AlignCenter, str(index.row()+1))
        painter.restore()

    def _paint_connector(self, painter, row_rect, icon_rect, index):
        """Paint only the line between neighbouring stage icons."""
        painter.save()
        painter.setPen(QtGui.QPen(theme_color(active_theme().input_border), 1))
        x = icon_rect.center().x()
        if index.row() > 0:
            painter.drawLine(x, row_rect.top(), x, icon_rect.top()-1)
        if index.row() < index.model().rowCount()-1:
            painter.drawLine(x, icon_rect.bottom()+1, x, row_rect.bottom())
        painter.restore()


class SegmentedBar(QtWidgets.QFrame):
    """A stage bar with a short, painted selection transition."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pill = QtCore.QRectF()
        self._selected = None
        self._motion = QtCore.QVariantAnimation(self)
        self._motion.setDuration(180)
        self._motion.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        self._motion.valueChanged.connect(self._move_pill)

    def add_segment(self, button):
        button.setProperty("segmentChild", True)
        button.toggled.connect(lambda checked: self._select(button, checked))

    def select_checked(self):
        for button in self.findChildren(SegmentButton):
            if button.isChecked():
                self._select(button, True)
                break

    def _move_pill(self, rect):
        self._pill = rect
        self.update()

    def _select(self, button, checked):
        if not checked:
            return
        self._selected = button
        target = QtCore.QRectF(button.geometry())
        self._motion.stop()
        if self._pill.isEmpty() or not self.isVisible():
            self._move_pill(target)
        else:
            self._motion.setStartValue(self._pill)
            self._motion.setEndValue(target)
            self._motion.start()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._motion.stop()
        QtCore.QTimer.singleShot(0, self, self._sync_pill)

    def _sync_pill(self):
        if self._selected is not None:
            self._move_pill(QtCore.QRectF(self._selected.geometry()))

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        painter.setPen(QtGui.QPen(theme_color(active_theme().input_border), 1))
        for button in self.findChildren(SegmentButton)[1:]:
            rect = button.geometry()
            painter.drawLine(rect.left(), rect.top()+5, rect.left(), rect.bottom()-5)
        if self._pill.isEmpty():
            return
        painter.setPen(QtGui.QPen(theme_color(active_theme().accent), 1))
        painter.setBrush(theme_color(active_theme().accent_soft))
        painter.drawRoundedRect(self._pill.adjusted(.5, .5, -.5, -.5), 7, 7)


# -- SpotTree --------------------------------------------------------------

SPOT_TREE_COUNT_ROLE = QtCore.Qt.ItemDataRole.UserRole + 9
SPOT_TREE_COLOUR_ROLE = QtCore.Qt.ItemDataRole.UserRole + 10
SPOT_TREE_TIMS_ROLE = QtCore.Qt.ItemDataRole.UserRole + 11
SPOT_TREE_TIMS_GRAIN_ROLE = QtCore.Qt.ItemDataRole.UserRole + 12
SPOT_TREE_TIMS_TOOLTIP_ROLE = QtCore.Qt.ItemDataRole.UserRole + 13


class _SpotTreeDelegate(QtWidgets.QStyledItemDelegate):
    """Draw folder counts and spot TIMS badges to the right of the name."""

    @staticmethod
    def _tims_layout(option, index):
        badge = index.data(SPOT_TREE_TIMS_ROLE)
        if not badge:
            return None
        font = QtGui.QFont(option.font)
        if font.pointSizeF() > 0:
            font.setPointSizeF(max(8.0, font.pointSizeF() - 1))
        else:
            font.setPixelSize(max(8, font.pixelSize() - 1))
        rect = option.rect.adjusted(0, 0, -18 if index.data(SPOT_TREE_COLOUR_ROLE) else 0, 0)
        width = min(QtGui.QFontMetrics(font).horizontalAdvance(badge) + 8, max(0, rect.width() - 22))
        return font, QtCore.QRect(rect.right() - width - 3, rect.top(), width, rect.height())

    def helpEvent(self, event, view, option, index):
        layout = self._tims_layout(option, index)
        if (event is not None and view is not None and layout is not None
                and event.type() == QtCore.QEvent.Type.ToolTip and layout[1].contains(event.pos())):
            text = index.data(SPOT_TREE_TIMS_TOOLTIP_ROLE)
            if text:
                QtWidgets.QToolTip.showText(event.globalPos(), text, view.viewport(), layout[1])
                return True
        return super().helpEvent(event, view, option, index)

    def createEditor(self, parent, option, index):
        if index.column() != 0:
            return None
        editor = super().createEditor(parent, option, index)
        if isinstance(editor, QtWidgets.QLineEdit):
            theme = active_theme()
            # Opaque: the row's own text is painted underneath the editor.
            editor.setAutoFillBackground(True)
            editor.setStyleSheet(
                f"QLineEdit {{ padding: 1px 3px; margin: 0; border: 1px solid {theme.accent};"
                f" background: {theme.surface}; color: {theme.text}; }}")
            editor.setMinimumHeight(editor.fontMetrics().height() + 8)
        return editor

    def setEditorData(self, editor, index):
        super().setEditorData(editor, index)
        name = index.data(QtCore.Qt.ItemDataRole.UserRole)
        if isinstance(editor, QtWidgets.QLineEdit) and name and not str(name).startswith("__"):
            editor.setText(str(name))
            editor.selectAll()

    def updateEditorGeometry(self, editor, option, index):
        rect = QtCore.QRect(option.rect)
        rect.setHeight(max(rect.height(), editor.minimumHeight()))
        rect.setWidth(max(rect.width(), editor.fontMetrics().horizontalAdvance(editor.text()) + 18))
        # Keep the editor visible even in the narrow rail. Long labels can
        # extend over the tree's indentation instead of clipping vertically.
        viewport = editor.parentWidget()
        if rect.right() > viewport.width():
            rect.moveRight(viewport.width())
        editor.setGeometry(rect)

    def paint(self, painter, option, index):
        badge_layout = self._tims_layout(option, index)
        colour = index.data(SPOT_TREE_COLOUR_ROLE)
        if colour:
            painter.save()
            painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
            painter.setPen(pg.mkPen(colour, width=1))
            painter.setBrush(QtGui.QColor(colour))
            painter.drawEllipse(QtCore.QPointF(option.rect.right() - 8, option.rect.center().y()), 4, 4)
            painter.restore()
            option = QtWidgets.QStyleOptionViewItem(option)
            option.rect = option.rect.adjusted(0, 0, -18, 0)
        if badge_layout is not None:
            font, rect = badge_layout
            name_option = QtWidgets.QStyleOptionViewItem(option)
            name_option.rect.setWidth(max(0, rect.left() - option.rect.left() - 4))
            super().paint(painter, name_option, index)
            painter.save()
            painter.setFont(font)
            theme = active_theme()
            painter.setPen(theme_color(theme.faint if index.data(SPOT_TREE_TIMS_GRAIN_ROLE) else theme.muted))
            text = QtGui.QFontMetrics(font).elidedText(index.data(SPOT_TREE_TIMS_ROLE),
                                                     QtCore.Qt.TextElideMode.ElideMiddle, rect.width())
            painter.drawText(rect, int(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter), text)
            painter.restore()
            return
        count = index.data(SPOT_TREE_COUNT_ROLE)
        if not count:
            return super().paint(painter, option, index)
        width = option.fontMetrics.horizontalAdvance(count) + 12
        name_option = QtWidgets.QStyleOptionViewItem(option)
        name_option.rect = option.rect.adjusted(0, 0, -width, 0)
        super().paint(painter, name_option, index)
        painter.save()
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        badge = QtCore.QRectF(option.rect.right()-width, option.rect.center().y()-8, width-2, 16)
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.setBrush(theme_color(active_theme().input_border))
        painter.drawRoundedRect(badge, 7, 7)
        painter.setPen(theme_color(active_theme().muted))
        painter.drawText(badge, int(QtCore.Qt.AlignmentFlag.AlignCenter), count)
        painter.restore()


class SpotTree(QtWidgets.QTreeWidget):
    """QTreeWidget with F2-rename and Delete-key support for spot management."""

    deleteRequested = QtCore.Signal()
    colourRequested = QtCore.Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setAllColumnsShowFocus(False)
        # Middle elision keeps the distinguishing end (the spot number) visible.
        self.setTextElideMode(QtCore.Qt.TextElideMode.ElideMiddle)
        self.setItemDelegate(_SpotTreeDelegate(self))
        self.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._check_press = None

    def check_rect(self, index: QtCore.QModelIndex) -> QtCore.QRect:
        """The check box of a row in column 0, in viewport coordinates."""
        option = QtWidgets.QStyleOptionViewItem()
        self.initViewItemOption(option)
        option.rect = self.visualRect(index)
        option.features |= QtWidgets.QStyleOptionViewItem.ViewItemFeature.HasCheckIndicator
        return self.style().subElementRect(
            QtWidgets.QStyle.SubElement.SE_ItemViewItemCheckIndicator, option, self)

    def _check_index_at(self, pos: QtCore.QPoint) -> QtCore.QModelIndex | None:
        index = self.indexAt(pos)
        if not index.isValid() or index.column() != 0:
            return None
        if not index.flags() & QtCore.Qt.ItemFlag.ItemIsUserCheckable:
            return None
        return index if self.check_rect(index).adjusted(-3, -3, 3, 3).contains(pos) else None

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:  # type: ignore[override]
        index = self.indexAt(event.position().toPoint())
        if (index.isValid() and index.data(SPOT_TREE_COLOUR_ROLE)
                and event.button() == QtCore.Qt.MouseButton.LeftButton
                and event.position().x() >= self.visualRect(index).right() - 18):
            self.colourRequested.emit(self.itemFromIndex(index))
            event.accept()
            return
        # The check box shows or hides a spot; it never changes the browsed spot.
        index = self._check_index_at(event.position().toPoint())
        if index is not None and event.button() == QtCore.Qt.MouseButton.LeftButton:
            self._check_press = QtCore.QPersistentModelIndex(index)
            event.accept()
            return
        self._check_press = None
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:  # type: ignore[override]
        if self._check_press is not None:
            index = self._check_index_at(event.position().toPoint())
            pressed, self._check_press = self._check_press, None
            if index is not None and QtCore.QModelIndex(pressed) == index:
                item = self.itemFromIndex(index)
                state = item.checkState(0)
                item.setCheckState(0, QtCore.Qt.CheckState.Unchecked if state == QtCore.Qt.CheckState.Checked
                                   else QtCore.Qt.CheckState.Checked)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QtGui.QMouseEvent) -> None:  # type: ignore[override]
        if self._check_index_at(event.position().toPoint()) is not None:
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def drawBranches(self, painter, rect, index):
        # Draw only the disclosure; Fusion's branch selection fills the indent.
        if not self.model().hasChildren(index):
            return
        option = QtWidgets.QStyleOption()
        option.rect = QtCore.QRect(rect.right()-self.indentation()+4, rect.y(), self.indentation()-8, rect.height())
        option.state = QtWidgets.QStyle.StateFlag.State_Enabled
        primitive = (QtWidgets.QStyle.PrimitiveElement.PE_IndicatorArrowDown if self.isExpanded(index)
                     else QtWidgets.QStyle.PrimitiveElement.PE_IndicatorArrowRight)
        self.style().drawPrimitive(primitive, option, painter, self)

    def drawRow(self, painter, option, index):
        clean = QtWidgets.QStyleOptionViewItem(option)
        selected = bool(clean.state & QtWidgets.QStyle.StateFlag.State_Selected)
        hovered = bool(clean.state & QtWidgets.QStyle.StateFlag.State_MouseOver)
        clean.state &= ~(QtWidgets.QStyle.StateFlag.State_Selected | QtWidgets.QStyle.StateFlag.State_MouseOver)
        if selected or hovered:
            theme = active_theme()
            rect = QtCore.QRectF(self.visualRect(index)).adjusted(1, 1, -2, -1)
            painter.save()
            painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(theme_color(theme.accent_soft if selected else theme.row_hover))
            painter.drawRoundedRect(rect, 8, 8)
            painter.restore()
            if selected:
                clean.palette.setColor(QtGui.QPalette.ColorRole.Text, QtGui.QColor(theme.accent))
        painter.save()
        path = QtGui.QPainterPath()
        path.addRoundedRect(QtCore.QRectF(self.visualRect(index)), 8, 8)
        painter.setClipPath(path, QtCore.Qt.ClipOperation.IntersectClip)
        super().drawRow(painter, clean, index)
        painter.restore()
        branches = QtCore.QRect(0, option.rect.top(), self.visualRect(index).left(), option.rect.height())
        self.drawBranches(painter, branches, index)

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:  # type: ignore[override]
        key = event.key()
        if key == QtCore.Qt.Key.Key_F2:
            item = self.currentItem()
            if item and (item.flags() & QtCore.Qt.ItemFlag.ItemIsEditable):
                self.editItem(item, 0)
                return
        elif key in (QtCore.Qt.Key.Key_Delete, QtCore.Qt.Key.Key_Backspace):
            self.deleteRequested.emit()
            return
        super().keyPressEvent(event)


class ComboPopupListView(QtWidgets.QListView):
    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectItems)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:  # type: ignore[override]
        index = self.indexAt(event.position().toPoint())
        if index.isValid() and index != self.currentIndex():
            self.setCurrentIndex(index)
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:  # type: ignore[override]
        index = self.indexAt(event.position().toPoint())
        if index.isValid():
            self.setCurrentIndex(index)
        super().mousePressEvent(event)


class StyledComboBox(QtWidgets.QComboBox):
    def __init__(self, parent: QtWidgets.QWidget | None = None, *,
                 elide_mode=QtCore.Qt.TextElideMode.ElideRight) -> None:
        super().__init__(parent)
        self._elide_mode = elide_mode
        popup_view = ComboPopupListView(self)
        popup_view.setTextElideMode(elide_mode)
        popup_view.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        popup_view.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        popup_view.setVerticalScrollMode(QtWidgets.QAbstractItemView.ScrollMode.ScrollPerPixel)
        popup_view.setSpacing(0)
        popup_view.setUniformItemSizes(True)
        popup_view.viewport().setAutoFillBackground(False)
        self.setView(popup_view)

    def minimumSizeHint(self):
        hint = super().minimumSizeHint()
        return QtCore.QSize(80, hint.height())

    def paintEvent(self, event):
        if self.isEditable():
            return super().paintEvent(event)
        option = QtWidgets.QStyleOptionComboBox()
        self.initStyleOption(option)
        field = self.style().subControlRect(
            QtWidgets.QStyle.ComplexControl.CC_ComboBox, option,
            QtWidgets.QStyle.SubControl.SC_ComboBoxEditField, self,
        )
        option.currentText = self.fontMetrics().elidedText(
            self.currentText(), self._elide_mode, max(0, field.width()-2),
        )
        painter = QtWidgets.QStylePainter(self)
        painter.drawComplexControl(QtWidgets.QStyle.ComplexControl.CC_ComboBox, option)
        painter.drawControl(QtWidgets.QStyle.ControlElement.CE_ComboBoxLabel, option)

    def showPopup(self) -> None:
        super().showPopup()
        self._sync_popup_current_index()
        self._expand_popup_to_contents()
        self._style_popup_container()

    def _expand_popup_to_contents(self) -> None:
        """Keep long scientific method names readable in narrow inspectors."""
        view = self.view()
        if view is None or self.count() == 0:
            return
        widest_text = max(
            self.fontMetrics().horizontalAdvance(self.itemText(index))
            for index in range(self.count())
        )
        popup_width = max(self.width(), widest_text + 54)
        view.setMinimumWidth(popup_width)
        popup = view.window()
        if popup is not None:
            popup.setMinimumWidth(popup_width)

    def _sync_popup_current_index(self) -> None:
        view = self.view()
        model = self.model()
        current_row = self.currentIndex()
        if view is None or model is None or current_row < 0:
            return
        index = model.index(current_row, self.modelColumn(), self.rootModelIndex())
        if index.isValid():
            view.setCurrentIndex(index)
            view.scrollTo(index, QtWidgets.QAbstractItemView.ScrollHint.PositionAtCenter)

    def _style_popup_container(self) -> None:
        view = self.view()
        if view is None:
            return
        popup = view.window()
        if popup is None:
            return

        popup.setObjectName("ComboPopupContainer")
        popup.setContentsMargins(0, 0, 0, 0)
        popup.setAutoFillBackground(False)
        popup.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        popup.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
        theme = active_theme()
        popup.setStyleSheet(
            "QFrame#ComboPopupContainer {"
            f"background: {theme.surface}; border: 1px solid {theme.input_border};"
            "border-radius: 12px; }"
        )

        rect = popup.rect()
        if rect.width() <= 0 or rect.height() <= 0:
            return
        path = QtGui.QPainterPath()
        path.addRoundedRect(QtCore.QRectF(rect.adjusted(0, 0, -1, -1)), 12, 12)
        popup.setMask(QtGui.QRegion(path.toFillPolygon().toPolygon()))

class ChipButton(QtWidgets.QPushButton):
    """Accessible periodic-table isotope tile with an explicit active marker."""

    doubleClicked = QtCore.Signal()

    def __init__(
        self,
        element: str,
        mass: str,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        """Create a tile whose mass and element use separate typography."""
        super().__init__(parent)
        self.element = element
        self.mass = mass
        self.tile_color = QtGui.QColor("#6177a2")
        self.tile_active = True
        self.tile_selected = False
        self.dark_theme = True
        self.hovered = False
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(f"{mass}{element} isotope channel")

    def set_visual_state(
        self,
        color: str,
        *,
        active: bool,
        selected: bool,
        dark_theme: bool,
    ) -> None:
        """Update the tile without relying on hue as the only state cue."""
        self.tile_color = QtGui.QColor(color)
        self.tile_active = active
        self.tile_selected = selected
        self.dark_theme = dark_theme
        self.update()

    def enterEvent(self, event: QtCore.QEvent) -> None:
        self.hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        self.hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        """Paint a high-contrast miniature periodic-table cell."""
        del event
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        rect = QtCore.QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)

        if self.tile_active:
            background = QtGui.QColor(self.tile_color)
            background = (
                background.lighter(112)
                if self.hovered
                else background
            )
        else:
            background = QtGui.QColor(
                "#242a34" if self.dark_theme else "#edf0f4"
            )

        border = QtGui.QColor(
            "#ffffff" if self.dark_theme else "#111827"
        )
        if not self.tile_selected:
            border = (
                self.tile_color.darker(145)
                if self.tile_active
                else QtGui.QColor(
                    "#667085" if self.dark_theme else "#98a2b3"
                )
            )
        pen = QtGui.QPen(border, 2.6 if self.tile_selected else 1.2)
        if not self.tile_active:
            pen.setStyle(QtCore.Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.setBrush(background)
        painter.drawRoundedRect(rect, 8, 8)

        luminance = (
            0.2126 * background.redF()
            + 0.7152 * background.greenF()
            + 0.0722 * background.blueF()
        )
        foreground = QtGui.QColor(
            "#111318" if luminance > 0.58 else "#ffffff"
        )
        if not self.tile_active:
            foreground = QtGui.QColor(
                "#98a2b3" if self.dark_theme else "#667085"
            )
        painter.setPen(foreground)

        mass_font = QtGui.QFont(self.font())
        mass_font.setPointSizeF(max(7.0, self.height() * 0.17))
        mass_font.setWeight(QtGui.QFont.Weight.DemiBold)
        painter.setFont(mass_font)
        painter.drawText(
            QtCore.QRectF(rect.left() + 5, rect.top() + 2, 22, 12),
            QtCore.Qt.AlignmentFlag.AlignLeft,
            self.mass,
        )

        element_font = QtGui.QFont(self.font())
        element_font.setPointSizeF(max(10.0, self.height() * 0.28))
        element_font.setWeight(QtGui.QFont.Weight.Bold)
        painter.setFont(element_font)
        painter.drawText(
            rect.adjusted(0, 8, 0, 0),
            QtCore.Qt.AlignmentFlag.AlignCenter,
            self.element,
        )

        marker_center = QtCore.QPointF(rect.right() - 6, rect.bottom() - 6)
        marker_pen = QtGui.QPen(foreground, 1.4)
        painter.setPen(marker_pen)
        painter.setBrush(
            foreground if self.tile_active else QtCore.Qt.BrushStyle.NoBrush
        )
        painter.drawEllipse(marker_center, 2.6, 2.6)
        painter.end()

    def mouseDoubleClickEvent(self, event: QtGui.QMouseEvent) -> None:  # type: ignore[override]
        self.doubleClicked.emit()
        event.accept()


class TileFlowLayout(QtWidgets.QLayout):
    """Left-to-right layout of fixed-size tiles that wraps onto new rows."""

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._items: list[QtWidgets.QLayoutItem] = []
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(4)

    def addItem(self, item):  # type: ignore[override]
        self._items.append(item)

    def count(self):  # type: ignore[override]
        return len(self._items)

    def itemAt(self, index):  # type: ignore[override]
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):  # type: ignore[override]
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):  # type: ignore[override]
        return QtCore.Qt.Orientation(0)

    def hasHeightForWidth(self):  # type: ignore[override]
        return True

    def heightForWidth(self, width):  # type: ignore[override]
        return self._arrange(QtCore.QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect):  # type: ignore[override]
        super().setGeometry(rect)
        self._arrange(rect, apply=True)

    def sizeHint(self):  # type: ignore[override]
        return self.minimumSize()

    def minimumSize(self):  # type: ignore[override]
        size = QtCore.QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        return size

    def _arrange(self, rect: QtCore.QRect, *, apply: bool) -> int:
        x, y, row_height = rect.x(), rect.y(), 0
        spacing = self.spacing()
        for item in self._items:
            hint = item.sizeHint()
            if x + hint.width() > rect.right() + 1 and row_height > 0:
                x, y, row_height = rect.x(), y + row_height + spacing, 0
            if apply:
                item.setGeometry(QtCore.QRect(QtCore.QPoint(x, y), hint))
            x += hint.width() + spacing
            row_height = max(row_height, hint.height())
        return y + row_height - rect.y()


class IsotopeGridWidget(QtWidgets.QWidget):
    """Compact element-grouped channel toggle grid.

    Channels are displayed in geochemical sections (Geochronology, Internal
    Standards, REE+Y, HFSE, ...).  Each element occupies one row with
    mass-number chips.

    Interaction
    -----------
    * Single click  → selects the chip as the active stats channel
                      (emits ``channelSelected``).
    * Double click  → toggles the channel on/off in the trace plot
                      (emits ``channelToggled``).
    * Right click   → opens a colour picker
                      (emits ``colorChangeRequested``).
    """

    channelToggled = QtCore.Signal(str, bool)   # (channel_name, active)
    channelSelected = QtCore.Signal(str)         # channel_name (stats channel)
    colorChangeRequested = QtCore.Signal(str)    # channel_name

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._channels: list[str] = []
        self._checked: dict[str, bool] = {}
        self._colors: dict[str, str] = {}
        self._buttons: dict[str, ChipButton] = {}
        self._selected_channel: str | None = None
        self._theme_name: str = "dark"
        self._layout = QtWidgets.QVBoxLayout(self)
        self._layout.setContentsMargins(4, 4, 4, 4)
        self._layout.setSpacing(2)

    # -- Public API --------------------------------------------------------

    def set_channels(
        self,
        channels: list[str],
        checked: set[str],
        colors: dict[str, str],
        theme_name: str = "dark",
    ) -> None:
        self._channels = list(channels)
        self._checked = {ch: ch in checked for ch in channels}
        self._colors = dict(colors)
        self._theme_name = theme_name
        # Preserve selected channel if it is still present
        if self._selected_channel not in channels:
            self._selected_channel = None
        self._rebuild()

    def set_selected_channel(self, channel: str | None) -> None:
        """Highlight *channel* as the active stats channel."""
        old = self._selected_channel
        self._selected_channel = channel
        for ch in {old, channel}:
            if ch and ch in self._buttons:
                idx = self._buttons[ch].property("isotope_index") or 0
                self._apply_chip_style(self._buttons[ch], ch, isotope_index=idx)

    def set_color(self, channel: str, color: str) -> None:
        self._colors[channel] = color
        if channel in self._buttons:
            idx = self._buttons[channel].property("isotope_index") or 0
            self._apply_chip_style(self._buttons[channel], channel, isotope_index=idx)

    def set_theme(self, theme_name: str) -> None:
        """Re-apply chip styles after a theme switch."""
        self._theme_name = theme_name
        for ch, btn in self._buttons.items():
            idx = btn.property("isotope_index") or 0
            self._apply_chip_style(btn, ch, isotope_index=idx)

    def checked_channels(self) -> list[str]:
        return [ch for ch, state in self._checked.items() if state]

    # -- Internal ----------------------------------------------------------

    def _rebuild(self) -> None:
        while self._layout.count():
            item = self._layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                # Removed rows must stop painting before deferred deletion runs.
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        self._buttons.clear()

        element_groups: dict[str, list[str]] = {}
        other: list[str] = []
        for ch in self._channels:
            parsed = _parse_channel(ch)
            if parsed:
                elem, _ = parsed
                element_groups.setdefault(elem, []).append(ch)
            else:
                other.append(ch)

        placed: set[str] = set()

        for section_label, section_elems in CHANNEL_SECTIONS:
            if section_elems is None:
                present = [e for e in sorted(element_groups) if e not in placed]
            else:
                present = [e for e in section_elems if e in element_groups and e not in placed]

            has_other = section_elems is None and bool(other)
            if not present and not has_other:
                continue

            self._layout.addWidget(self._make_section_header(section_label))
            # The section's tiles wrap to the panel width; each tile shows its
            # element, so no separate element column is needed.
            tiles = QtWidgets.QWidget()
            flow = TileFlowLayout(tiles)
            for elem in present:
                ordered = sorted(element_groups[elem],
                                 key=lambda c: int(_parse_channel(c)[1]) if _parse_channel(c) else 0)
                for idx, ch in enumerate(ordered):
                    flow.addWidget(self._make_chip(ch, isotope_index=idx))
                placed.add(elem)
            if has_other:
                for ch in other:
                    flow.addWidget(self._make_chip(ch))
            self._layout.addWidget(tiles)

        self._layout.addStretch(1)

    def _make_section_header(self, title: str) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        layout = QtWidgets.QHBoxLayout(w)
        layout.setContentsMargins(0, 6, 0, 1)
        layout.setSpacing(6)
        lbl = QtWidgets.QLabel(title)
        lbl.setObjectName("IsotopeSectionLabel")
        line = QtWidgets.QWidget()
        line.setFixedHeight(1)
        line.setObjectName("IsotopeSectionLine")
        line.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Fixed,
        )
        layout.addWidget(lbl)
        layout.addWidget(line, 1)
        return w

    def _make_element_row(self, elem: str, channels: list[str]) -> QtWidgets.QWidget:
        row = QtWidgets.QWidget()
        row_layout = QtWidgets.QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(4)
        elem_lbl = QtWidgets.QLabel(elem)
        elem_lbl.setObjectName("IsotopeElemLabel")
        elem_lbl.setFixedWidth(26)
        row_layout.addWidget(elem_lbl)
        sorted_channels = sorted(channels, key=lambda c: int(_parse_channel(c)[1]) if _parse_channel(c) else 0)
        for idx, ch in enumerate(sorted_channels):
            row_layout.addWidget(self._make_chip(ch, isotope_index=idx))
        row_layout.addStretch(1)
        return row

    def _make_other_row(self, channels: list[str]) -> QtWidgets.QWidget:
        row = QtWidgets.QWidget()
        row_layout = QtWidgets.QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(4)
        lbl = QtWidgets.QLabel("...")
        lbl.setObjectName("IsotopeElemLabel")
        lbl.setFixedWidth(26)
        row_layout.addWidget(lbl)
        for ch in channels:
            row_layout.addWidget(self._make_chip(ch))
        row_layout.addStretch(1)
        return row

    def _make_chip(self, channel: str, isotope_index: int = 0) -> ChipButton:
        parsed = _parse_channel(channel)
        element, mass = parsed if parsed else (channel, "")
        btn = ChipButton(element, mass)
        btn.setObjectName("IsotopeChip")
        # A slightly denser tile preserves the periodic-table visual language
        # while exposing substantially more elements in the inspector.
        btn.setFixedSize(36, 34)
        btn.setToolTip(
            f"{channel}\nClick: use for selection statistics\n"
            "Double-click: show or hide trace\nRight-click: choose color"
        )
        btn.setProperty("isotope_index", isotope_index)
        self._apply_chip_style(btn, channel, isotope_index=isotope_index)
        btn.clicked.connect(lambda _checked=False, ch=channel: self._on_chip_clicked(ch))
        btn.doubleClicked.connect(lambda ch=channel: self._on_chip_double_clicked(ch))
        btn.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        btn.customContextMenuRequested.connect(
            lambda _pos, ch=channel: self.colorChangeRequested.emit(ch)
        )
        self._buttons[channel] = btn
        return btn

    def _apply_chip_style(
        self,
        btn: ChipButton,
        channel: str,
        *,
        isotope_index: int = 0,
    ) -> None:
        color = self._colors.get(channel, "#6c7a8a")
        is_active = self._checked.get(channel, True)
        is_selected = (channel == self._selected_channel)
        is_dark = (self._theme_name == "dark")
        btn.set_visual_state(
            color,
            active=is_active,
            selected=is_selected,
            dark_theme=is_dark,
        )

    # -- Interaction handlers ----------------------------------------------

    def _on_chip_clicked(self, channel: str) -> None:
        """Single click: select chip as the active stats channel."""
        old = self._selected_channel
        self._selected_channel = channel
        # Refresh styles for old and new selection
        for ch in {old, channel}:
            if ch and ch in self._buttons:
                idx = self._buttons[ch].property("isotope_index") or 0
                self._apply_chip_style(self._buttons[ch], ch, isotope_index=idx)
        self.channelSelected.emit(channel)

    def _on_chip_double_clicked(self, channel: str) -> None:
        """Double click: toggle channel on/off in the trace plot."""
        new_state = not self._checked.get(channel, True)
        self._checked[channel] = new_state
        if channel in self._buttons:
            idx = self._buttons[channel].property("isotope_index") or 0
            self._apply_chip_style(self._buttons[channel], channel, isotope_index=idx)
        self.channelToggled.emit(channel, new_state)


class DataFrameTableModel(QtCore.QAbstractTableModel):
    """A pandas view with an optional, separate review include column."""

    includeChanged = QtCore.Signal(str, bool)

    def __init__(
        self,
        frame: pd.DataFrame | None = None,
        parent: QtCore.QObject | None = None,
        *,
        include_flags: dict[str, bool] | None = None,
    ) -> None:
        super().__init__(parent)
        self.include_flags = include_flags
        self.excluded_spots = set()
        self.column_marks: dict[str, int] = {}   # column name -> 1 quiet, 2 strong
        self.flash_columns: set[str] = set()
        self._replace_frame(frame)

    def _replace_frame(self, frame: pd.DataFrame | None) -> None:
        self.frame = pd.DataFrame() if frame is None else frame.copy()
        # Qt can query thousands of cells during a header resize. Retain
        # column arrays so each lookup avoids pandas slicing and attrs copies.
        self._columns = tuple(column.array for _name, column in self.frame.items())
        self._spot_names = self.frame["spot_name"].array if "spot_name" in self.frame else None
        self._spot_rows = {}
        if self._spot_names is not None:
            for row, name in enumerate(self._spot_names):
                self._spot_rows.setdefault(str(name), []).append(row)

    def spot_name(self, row: int) -> str:
        """Return the stable spot key for a source-model row."""
        return str(self._spot_names[row]) if self._spot_names is not None else ""

    def flags(self, index):
        """Allow checking only the optional include column."""
        flags = super().flags(index)
        if index.isValid() and self.include_flags is not None and index.column() == 0:
            flags |= QtCore.Qt.ItemFlag.ItemIsUserCheckable
        return flags

    def setData(self, index, value, role=QtCore.Qt.ItemDataRole.EditRole):
        """Request a review include change without editing the frame."""
        if (index.isValid() and self.include_flags is not None and index.column() == 0
                and role == QtCore.Qt.ItemDataRole.CheckStateRole):
            included = value == QtCore.Qt.CheckState.Checked or value == QtCore.Qt.CheckState.Checked.value
            self.include_flags[self.spot_name(index.row())] = included
            self.dataChanged.emit(index, index, [QtCore.Qt.ItemDataRole.CheckStateRole,
                                                QtCore.Qt.ItemDataRole.UserRole])
            self.includeChanged.emit(self.spot_name(index.row()), included)
            return True
        return False

    def set_frame(self, frame: pd.DataFrame | None) -> None:
        """Replace the displayed frame with one model reset notification."""
        self.beginResetModel()
        self._replace_frame(frame)
        self.endResetModel()

    def rowCount(
        self,
        parent: QtCore.QModelIndex = QtCore.QModelIndex(),
    ) -> int:
        return 0 if parent.isValid() else len(self.frame)

    def columnCount(
        self,
        parent: QtCore.QModelIndex = QtCore.QModelIndex(),
    ) -> int:
        if parent.isValid() or not len(self.frame.columns):
            return 0
        return len(self.frame.columns) + int(self.include_flags is not None)

    def data(
        self,
        index: QtCore.QModelIndex,
        role: int = int(QtCore.Qt.ItemDataRole.DisplayRole),
    ) -> object:
        if not index.isValid():
            return None
        if self.spot_name(index.row()) in self.excluded_spots:
            if role == QtCore.Qt.ItemDataRole.FontRole:
                font = QtGui.QFont()
                font.setItalic(True)
                return font
            if role == QtCore.Qt.ItemDataRole.ForegroundRole:
                return QtGui.QBrush(QtGui.QColor((getattr(self, "review_theme", None) or active_theme()).muted))
            if role == QtCore.Qt.ItemDataRole.ToolTipRole:
                return "Excluded from calculations"
        offset = int(self.include_flags is not None)
        if role == QtCore.Qt.ItemDataRole.BackgroundRole and self.column_marks and index.column() >= offset:
            mark = self.column_marks.get(self.frame.columns[index.column() - offset], 0)
            if mark:
                theme = getattr(self, "review_theme", None) or active_theme()
                color = QtGui.QColor(theme_color(theme.accent))
                color.setAlpha(34 if mark == 2 else 14)
                return QtGui.QBrush(color)
            return None
        if offset and index.column() == 0:
            if role not in (QtCore.Qt.ItemDataRole.CheckStateRole, QtCore.Qt.ItemDataRole.UserRole):
                return None
            included = self.include_flags.get(self.spot_name(index.row()), True)
            if role == QtCore.Qt.ItemDataRole.CheckStateRole:
                return QtCore.Qt.CheckState.Checked if included else QtCore.Qt.CheckState.Unchecked
            return included
        if role not in (
            QtCore.Qt.ItemDataRole.DisplayRole, QtCore.Qt.ItemDataRole.TextAlignmentRole,
            QtCore.Qt.ItemDataRole.UserRole,
        ):
            return None
        value = self._columns[index.column() - offset][index.row()]
        if role == int(QtCore.Qt.ItemDataRole.DisplayRole):
            if pd.isna(value):
                return ""
            if isinstance(value, (float, np.floating)):
                return f"{float(value):.7g}"
            return str(value)
        if role == int(QtCore.Qt.ItemDataRole.TextAlignmentRole):
            if isinstance(value, (int, float, np.integer, np.floating)):
                return int(
                    QtCore.Qt.AlignmentFlag.AlignRight
                    | QtCore.Qt.AlignmentFlag.AlignVCenter
                )
        if role == int(QtCore.Qt.ItemDataRole.UserRole):
            if pd.isna(value):
                return ""
            return value.item() if isinstance(value, np.generic) else value
        return None

    def headerData(
        self,
        section: int,
        orientation: QtCore.Qt.Orientation,
        role: int = int(QtCore.Qt.ItemDataRole.DisplayRole),
    ) -> object:
        offset = int(self.include_flags is not None)
        if (orientation == QtCore.Qt.Orientation.Horizontal and role != int(QtCore.Qt.ItemDataRole.DisplayRole)
                and section >= offset and section - offset < len(self.frame.columns)):
            name = self.frame.columns[section - offset]
            mark = self.column_marks.get(name, 0)
            if role == int(QtCore.Qt.ItemDataRole.BackgroundRole) and (mark or name in self.flash_columns):
                theme = getattr(self, "review_theme", None) or active_theme()
                color = theme.accent if name in self.flash_columns else (
                    theme.accent_soft if mark == 2 else theme.row_hover)
                return QtGui.QBrush(theme_color(color))
            if role == int(QtCore.Qt.ItemDataRole.FontRole) and mark:
                font = QtGui.QFont()
                font.setBold(True)
                return font
            if role == int(QtCore.Qt.ItemDataRole.ToolTipRole):
                if name == "preferred_date":
                    return ("Preferred date (Ma). The method varies by row, as in the exports: see "
                            "preferred_date_method (206Pb/238U below the transition age, 207Pb/206Pb "
                            "above, or the chosen common-Pb correction).")
                source = RESULTS_ADDED_COLUMNS.get(name)
                if source is not None:
                    return f"{name}: spot-mean column {source} (shown here only; exports are unchanged)"
                return name
        if role != int(QtCore.Qt.ItemDataRole.DisplayRole):
            return None
        if orientation == QtCore.Qt.Orientation.Horizontal:
            if self.include_flags is not None and section == 0:
                return "Include"  # Legacy model API; the view proxy labels this Shown.
            return str(self.frame.columns[section - int(self.include_flags is not None)])
        return str(section + 1)


_SPOT_NAMES_ROLE = int(QtCore.Qt.ItemDataRole.UserRole) + 1
_SAMPLE_ROLE = _SPOT_NAMES_ROLE + 1


class _SpotReviewProxy(QtCore.QSortFilterProxyModel):
    """Filter spot names and samples, keeping tree groups in sample order."""

    def __init__(self, parent=None, *, grouped=False):
        super().__init__(parent)
        self._query = ""
        self._plucked_names = None
        self._grouped = grouped
        self.setRecursiveFilteringEnabled(grouped)
        self.setSortRole(QtCore.Qt.ItemDataRole.UserRole)

    def headerData(self, section, orientation, role=QtCore.Qt.ItemDataRole.DisplayRole):
        value = super().headerData(section, orientation, role)
        if orientation == QtCore.Qt.Orientation.Horizontal and section == 0 and value == "Include":
            return "Shown"
        return value

    def data(self, index, role=QtCore.Qt.ItemDataRole.DisplayRole):
        value = super().data(index, role)
        # Keep legacy source-model labels for callers while presenting viewing
        # choices as Show/Hide in the UI.
        if (self._grouped and not index.parent().isValid() and isinstance(value, str)
                and role in (QtCore.Qt.ItemDataRole.DisplayRole, QtCore.Qt.ItemDataRole.ToolTipRole)):
            value = value.replace(" included)", " shown)").replace(" included /", " shown /")
        return value

    def set_spot_filter(self, text):
        """Apply a literal, case-insensitive spot or sample substring."""
        self.beginFilterChange()
        self._query = text.strip().casefold()
        self.endFilterChange()

    def set_plucked_filter(self, names):
        self.beginFilterChange()
        self._plucked_names = names
        self.endFilterChange()

    def filterAcceptsRow(self, row, parent):
        """Match spots directly and retain their sample ancestors recursively."""
        if not self._query and self._plucked_names is None:
            return super().filterAcceptsRow(row, parent)
        model = self.sourceModel()
        index = model.index(row, 0, parent)
        if self._grouped:
            if not parent.isValid():
                return False  # Recursive filtering retains matching children.
            names = index.data(_SPOT_NAMES_ROLE) or []
            sample = index.data(_SAMPLE_ROLE) or ""
        else:
            names = [model.spot_name(row)]
            sample = model.frame.iloc[row].get("sample", "")
        return ((self._plucked_names is None or bool(set(names) & self._plucked_names))
                and any(self._query in str(value).casefold() for value in [*names, sample]))

    def lessThan(self, left, right):
        """Sort samples ascending even when their spot sort is descending."""
        if self._grouped and not left.parent().isValid():
            model = self.sourceModel()
            a = model.index(left.row(), 0).data(_SAMPLE_ROLE)
            b = model.index(right.row(), 0).data(_SAMPLE_ROLE)
            a, b = natural_sort_key(str(a)), natural_sort_key(str(b))
            return a > b if self.sortOrder() == QtCore.Qt.SortOrder.DescendingOrder else a < b
        model = self.sourceModel()
        header = model.headerData(left.column(), QtCore.Qt.Orientation.Horizontal)
        if header in {"spot_name", "sample"}:
            a, b = left.data(self.sortRole()), right.data(self.sortRole())
            if isinstance(a, str) and isinstance(b, str):
                if header == "sample" and a == b and isinstance(model, DataFrameTableModel):
                    return natural_sort_key(model.spot_name(left.row())) < natural_sort_key(model.spot_name(right.row()))
                return natural_sort_key(a) < natural_sort_key(b)
        if self._grouped and model.columnCount() == 1:
            return natural_sort_key(str(left.data())) < natural_sort_key(str(right.data()))
        return super().lessThan(left, right)


class _ConcordiaLegendSample(ItemSample):
    """A small colour swatch without the default 20-pixel row height."""

    def __init__(self, item):
        super().__init__(item)
        self.setFixedWidth(12)
        self.setFixedHeight(14)

    def mouseClickEvent(self, event):
        if event.button() == QtCore.Qt.MouseButton.RightButton and hasattr(self.item, "choose_colour"):
            event.accept()
            self.item.choose_colour()
            return
        super().mouseClickEvent(event)

    def boundingRect(self):
        return QtCore.QRectF(0, 0, 12, 14)

    def paint(self, painter, *args):
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.setBrush(self.item.opts["brush"] if self.item.isVisible() else pg.mkBrush(None))
        if not self.item.isVisible():
            painter.setPen(pg.mkPen(self.item.opts["brush"].color(), width=1))
        painter.drawEllipse(QtCore.QPointF(6, 7), 3.25, 3.25)


class AxisZoomViewBox(pg.ViewBox):
    """Constrain zoom axes while allowing panning in both directions."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.set_zoom_axes("xy")

    def set_zoom_axes(self, mode: str) -> None:
        """Choose xy, x, or y for zooming without restricting panning."""
        self._zoom_axes = mode if mode in {"xy", "x", "y"} else "xy"
        self.setMouseEnabled(x=True, y=True)

    def zoom_axes(self) -> str:
        """Return the selected zoom axes."""
        return self._zoom_axes

    def _zoom_mask(self):
        return [self.state["mouseEnabled"][0] and self._zoom_axes != "y",
                self.state["mouseEnabled"][1] and self._zoom_axes != "x"]

    def wheelEvent(self, event, axis=None):
        """Zoom the chosen axes, or the axis item receiving the wheel."""
        mask = ([enabled and index == axis
                 for index, enabled in enumerate(self.state["mouseEnabled"])]
                if axis in (0, 1) else self._zoom_mask())
        if not any(mask):
            event.ignore()
            return
        scale = 1.02 ** (event.delta() * self.state["wheelScaleFactor"])
        factors = [scale if enabled else None for enabled in mask]
        transform = pg.functions.invertQTransform(self.childGroup.transform())
        center = pg.Point(transform.map(event.pos()))
        self._resetTarget()
        self.scaleBy(factors, center)
        event.accept()
        self.sigRangeChangedManually.emit(mask)

    def mouseDragEvent(self, event, axis=None):
        """Pan with left/middle drag and constrain right-drag zoom axes."""
        button = event.button()
        if (button == QtCore.Qt.MouseButton.LeftButton
                and self.state["mouseMode"] == self.RectMode and axis is None):
            # Keep pyqtgraph's rubber band and view history; showAxRect below
            # applies the zoom-axis choice when the rectangle is finished.
            super().mouseDragEvent(event, axis=axis)
            return

        event.accept()
        transform = pg.functions.invertQTransform(self.childGroup.transform())
        if button in (QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.MouseButton.MiddleButton):
            mask = [enabled and (axis is None or index == axis)
                    for index, enabled in enumerate(self.state["mouseEnabled"])]
            delta = (event.lastPos() - event.pos()) * np.array(mask, dtype=float)
            delta = transform.map(delta) - transform.map(pg.Point(0, 0))
            self._resetTarget()
            if any(mask):
                self.translateBy(x=delta.x() if mask[0] else None,
                                 y=delta.y() if mask[1] else None)
            self.sigRangeChangedManually.emit(mask)
        elif button == QtCore.Qt.MouseButton.RightButton:
            mask = [enabled and (axis is None or index == axis)
                    for index, enabled in enumerate(self._zoom_mask())]
            if self.state["aspectLocked"] is not False:
                mask[0] = False
            delta = event.screenPos() - event.lastScreenPos()
            factors = (1 + np.array(mask, dtype=float) * 0.02) ** np.array([-delta.x(), delta.y()])
            center = pg.Point(transform.map(event.buttonDownPos(button)))
            self._resetTarget()
            self.scaleBy(x=factors[0] if mask[0] else None,
                         y=factors[1] if mask[1] else None, center=center)
            self.sigRangeChangedManually.emit(mask)

    def showAxRect(self, rect, **kwargs):
        """Apply rectangle zoom only to the selected zoom axes."""
        rect = rect.normalized()
        mask = self._zoom_mask()
        limits = {}
        if mask[0]:
            limits["xRange"] = (rect.left(), rect.right())
        if mask[1]:
            limits["yRange"] = (rect.top(), rect.bottom())
        if self._zoom_axes != "xy":
            kwargs.setdefault("padding", 0)
        self.setRange(**limits, **kwargs)
        self.sigRangeChangedManually.emit(mask)


class _AntialiasedPathItem(QtWidgets.QGraphicsPathItem):
    """Paint vector overlays smoothly without enabling trace antialiasing."""

    def paint(self, painter, option, widget=None):
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        super().paint(painter, option, widget)


class _AntialiasedRectItem(QtWidgets.QGraphicsRectItem):
    def paint(self, painter, option, widget=None):
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        super().paint(painter, option, widget)


class _ConcordiaHoverRing(_AntialiasedPathItem):
    """A cosmetic, device-resolution ring with no scatter symbol atlas."""

    def __init__(self, pen):
        super().__init__()
        self.setPen(pen)
        self.setFlag(QtWidgets.QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
        self.setAcceptedMouseButtons(QtCore.Qt.MouseButton.NoButton)
        self.setData([], [])

    def setData(self, x, y):
        self._data = x, y
        path = QtGui.QPainterPath()
        if len(x):
            path.addEllipse(QtCore.QRectF(-8, -8, 16, 16))
            self.setPos(float(x[0]), float(y[0]))
        self.setPath(path)

    def getData(self):
        return self._data


class _ConcordiaViewBox(AxisZoomViewBox):
    """Route spot clicks and selection rectangles to the review widget."""

    def __init__(self, review):
        super().__init__()
        self.review = weakref.proxy(review)
        self._selection_drag_modifiers = None
        self._selection_box = _AntialiasedRectItem(self)
        self._selection_box.setZValue(1e9)
        self._selection_box.setAcceptedMouseButtons(QtCore.Qt.MouseButton.NoButton)
        self._selection_box.hide()

    def zoom_gesture(self, scale, center):
        mask = self._zoom_mask()
        self._resetTarget()
        self.scaleBy([scale if enabled else None for enabled in mask], center)
        self.sigRangeChangedManually.emit(mask)

    def gesture_wheel(self, event, scene_pos):
        """Trackpad gestures pan; wheel notches and modified scroll zoom."""
        pixel = event.pixelDelta()
        angle = event.angleDelta()
        modified = event.modifiers() & (QtCore.Qt.KeyboardModifier.ControlModifier |
                                        QtCore.Qt.KeyboardModifier.MetaModifier)
        trackpad = (not pixel.isNull() or event.phase() != QtCore.Qt.ScrollPhase.NoScrollPhase
                    or event.source() != QtCore.Qt.MouseEventSource.MouseEventNotSynthesized)
        if trackpad and not modified:
            delta = pixel if not pixel.isNull() else angle / 8
            rect = self.sceneBoundingRect()
            ranges = self.viewRange()
            self._resetTarget()
            self.translateBy(x=-delta.x() * (ranges[0][1]-ranges[0][0]) / max(1, rect.width()),
                             y=delta.y() * (ranges[1][1]-ranges[1][0]) / max(1, rect.height()))
            self.sigRangeChangedManually.emit([True, True])
        else:
            amount = angle.y() or pixel.y() or angle.x() or pixel.x()
            self.zoom_gesture(1.02 ** (amount * self.state["wheelScaleFactor"]),
                              self.mapSceneToView(scene_pos))
        event.accept()

    def mouseClickEvent(self, event):
        self.review.setFocus(QtCore.Qt.FocusReason.MouseFocusReason)
        if event.double() and event.button() == QtCore.Qt.MouseButton.LeftButton:
            self.review._reset_from_double_click(event.scenePos())
            event.accept()
        elif (event.button() == QtCore.Qt.MouseButton.RightButton
                or (sys.platform == "darwin" and event.button() == QtCore.Qt.MouseButton.LeftButton
                    and event.modifiers() & QtCore.Qt.KeyboardModifier.MetaModifier)):
            self.review.customContextMenuRequested.emit(self.review.mapFromScene(event.scenePos()))
            event.accept()
        elif self.review.supports_select_mode() and event.button() == QtCore.Qt.MouseButton.LeftButton:
            self.review._select_at(event.scenePos(), event.modifiers())
            event.accept()
        else:
            super().mouseClickEvent(event)

    def mouseDragEvent(self, event, axis=None):
        if (isinstance(self.review, ConcordiaReviewWidget)
                and (event.button() == QtCore.Qt.MouseButton.MiddleButton
                     or (event.button() == QtCore.Qt.MouseButton.LeftButton and self.review._space_pan))):
            self.review.setFocus(QtCore.Qt.FocusReason.MouseFocusReason)
            self.review.viewport().setCursor(QtCore.Qt.CursorShape.ClosedHandCursor)
            previous = self.state["mouseMode"]
            self.state["mouseMode"] = self.PanMode
            try:
                AxisZoomViewBox.mouseDragEvent(self, event, axis)
            finally:
                self.state["mouseMode"] = previous
            if event.isFinish():
                if self.review._space_pan:
                    self.review.viewport().setCursor(QtCore.Qt.CursorShape.OpenHandCursor)
                else:
                    self.review.viewport().unsetCursor()
            return
        shift = QtCore.Qt.KeyboardModifier.ShiftModifier
        modifiers = (event.modifiers() if hasattr(event, "modifiers")
                     else QtCore.Qt.KeyboardModifier.NoModifier)
        if (axis is None and event.button() == QtCore.Qt.MouseButton.LeftButton
                and (self._selection_drag_modifiers is not None
                     or self.review.interaction_mode() == "select" or modifiers & shift)):
            event.accept()
            if self._selection_drag_modifiers is None:
                self._selection_drag_modifiers = modifiers
                self.review.setFocus(QtCore.Qt.FocusReason.MouseFocusReason)
                self.review._set_hover(None)
            if event.isFinish():
                self._selection_box.hide()
                modifiers = self._selection_drag_modifiers
                self._selection_drag_modifiers = None
                rect = QtCore.QRectF(self.mapToView(event.buttonDownPos()), self.mapToView(event.pos()))
                if isinstance(self.review, ConcordiaReviewWidget):
                    self.review.select_rectangle(
                        rect, extend=bool(modifiers & shift),
                        toggle=bool(modifiers & (QtCore.Qt.KeyboardModifier.ControlModifier |
                                                QtCore.Qt.KeyboardModifier.MetaModifier)))
                else:
                    # The standard-bias canvas also uses this ViewBox.
                    self.review.select_rectangle(rect, extend=bool(modifiers & (
                        shift | QtCore.Qt.KeyboardModifier.ControlModifier)))
            else:
                # ViewBox coordinates keep the pen width constant at any scale.
                theme = self.review._theme
                color = QtGui.QColor(theme.accent if theme else "#2468d4")
                pen = pg.mkPen(color, width=1.5)
                pen.setCosmetic(True)
                self._selection_box.setPen(pen)
                color.setAlphaF(.16)
                self._selection_box.setBrush(pg.mkBrush(color))
                self._selection_box.setRect(QtCore.QRectF(event.buttonDownPos(), event.pos()).normalized())
                self._selection_box.show()
        else:
            super().mouseDragEvent(event, axis=axis)


class _ConcordiaRows:
    """Materialize only tooltip rows, preserving edits to already read rows."""

    def __init__(self, frame, positions):
        self.frame = frame
        self.positions = np.asarray(positions, dtype=int)
        self.rows = {}

    def __len__(self):
        return len(self.positions)

    def __getitem__(self, index):
        if index not in self.rows:
            self.rows[index] = self.frame.iloc[self.positions[index]].to_dict()
        return self.rows[index]


class _ConcordiaMetadata:
    """Merge tooltip metadata only for spots actually inspected."""

    def __init__(self, sources):
        self.sources = []
        self.rows = {}
        for frame in sources:
            positions = {}
            if "spot_name" in frame:
                for row, name in enumerate(frame["spot_name"].astype(str)):
                    positions.setdefault(name, []).append(row)
            self.sources.append((frame, positions))

    def get(self, name, default=None):
        if name not in self.rows:
            merged = {}
            for frame, positions in self.sources:
                for row in positions.get(name, ()):
                    merged.update({key: value for key, value in frame.iloc[row].items()
                                   if ConcordiaReviewWidget._has_value(value)})
            self.rows[name] = merged
        return self.rows[name] or default


class _ConcordiaEllipse:
    """A per-row ellipse handle; the canvas owns the single graphics item."""

    def __init__(self, owner, x, y, pen, outline_color=None, *, center=None, matrix=None):
        self.owner = weakref.ref(owner)
        self.x, self.y = x, y
        # The quarter-turn vertices retain the original eigensystem exactly.
        # Keep getData() for consumers of the diagnostic coordinates; painting
        # and picking use the affine circle, never this polygon.
        quarter = (len(x) - 1) // 4
        self.center = np.array([(x[0] + x[2*quarter])/2, (y[0] + y[2*quarter])/2])
        self.matrix = np.column_stack((np.array([x[0], y[0]]) - self.center,
                                       np.array([x[quarter], y[quarter]]) - self.center))
        if center is not None:
            self.center = np.asarray(center, dtype=float)
            self.matrix = np.asarray(matrix, dtype=float)
        a, b = self.matrix[:, 0], self.matrix[:, 1]
        unit = QtGui.QPainterPath()
        unit.addEllipse(QtCore.QRectF(-1, -1, 2, 2))
        transform = QtGui.QTransform(a[0], a[1], b[0], b[1], *self.center)
        self.path = transform.map(unit)
        self.opts = {"pen": pen}
        self.outline_color = outline_color
        self._style_key = None
        self.visible = True

    def getData(self):
        return self.x, self.y

    def setPen(self, pen):
        if pen != self.opts["pen"]:
            self.opts["pen"] = pen
            self._mark_dirty()

    def setVisible(self, visible):
        if self.visible != visible:
            self.visible = visible
            self._mark_dirty()

    def style_key(self):
        """Cache the effective outline style across visibility-only redraws."""
        if self._style_key is None:
            pen = self.opts["pen"]
            color = pen.color()
            if self.outline_color is not None:
                alpha = color.alpha()
                color = QtGui.QColor(self.outline_color)
                color.setAlpha(alpha)
            self._style_key = color.rgba(), pen.widthF(), pen.style(), tuple(pen.dashPattern())
        return self._style_key

    def _mark_dirty(self):
        self._style_key = None
        owner = self.owner()
        if owner is not None:
            owner.dirty = True

    def isVisible(self):
        return self.visible


class _ConcordiaEllipseBatch(pg.GraphicsObject):
    """Cache ellipse paths by pen, with no per-ellipse scene objects."""

    def __init__(self):
        super().__init__()
        self.handles = []
        self.paths = []
        self._paint_chunks = []
        self.setFlag(QtWidgets.QGraphicsItem.GraphicsItemFlag.ItemUsesExtendedStyleOption, True)
        self.dirty = True
        self._bounds = QtCore.QRectF()
        self.setAcceptedMouseButtons(QtCore.Qt.MouseButton.NoButton)

    def rebuild(self):
        if not self.dirty:
            return
        groups = {}
        for handle in self.handles:
            if not handle.visible:
                continue
            groups.setdefault(handle.style_key(), []).append(handle)
        paths, chunks = [], []
        bounds = QtCore.QRectF()
        for (rgba, width, style, dash), handles in groups.items():
            pen = pg.mkPen(QtGui.QColor.fromRgba(rgba), width=width, style=style)
            if style == QtCore.Qt.PenStyle.CustomDashLine:
                pen.setDashPattern(list(dash))
            pen.setCosmetic(True)
            path = QtGui.QPainterPath()
            # Retain one style path for vector export and bounded spatial
            # chunks for painting. Zoomed views need not tessellate every
            # offscreen ellipse just to discard its pixels at the clip edge.
            ordered = sorted(handles, key=lambda handle: handle.center[0])
            # Small groups cost less as one draw call; spatial clipping pays
            # for the extra calls only on larger groups.
            chunk_size = len(ordered) if len(ordered) <= 512 else 128
            for start in range(0, len(ordered), chunk_size):
                chunk = QtGui.QPainterPath()
                for handle in ordered[start:start+chunk_size]:
                    chunk.addPath(handle.path)
                path.addPath(chunk)
                chunks.append((pen, chunk, chunk.boundingRect()))
            paths.append((pen, path))
            bounds = bounds.united(path.boundingRect())
        self.prepareGeometryChange()
        self._bounds = bounds
        self.paths = paths
        self._paint_chunks = chunks
        self.dirty = False
        self.update()

    def boundingRect(self):
        return self._bounds

    def paint(self, painter, option=None, *_args):
        painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        exposed = option.exposedRect if option is not None else self._bounds
        # Include cosmetic stroke pixels just outside each data-space bound.
        transform = painter.worldTransform()
        inverse, invertible = transform.inverted()
        if invertible:
            origin = inverse.map(QtCore.QPointF(0, 0))
            pixel = inverse.map(QtCore.QPointF(3, 3)) - origin
            exposed = exposed.adjusted(-abs(pixel.x()), -abs(pixel.y()), abs(pixel.x()), abs(pixel.y()))
        for pen, path, bounds in self._paint_chunks:
            if exposed.intersects(bounds):
                painter.setPen(pen)
                painter.drawPath(path)


class _ConcordiaMarker(pg.ScatterPlotItem):
    """Let plot clicks pass through decorative markers and hover rings."""

    def mouseClickEvent(self, event):
        # pyqtgraph dispatches synthetic clicks regardless of acceptedMouseButtons.
        event.ignore()


class ConcordiaReviewWidget(RoundedGraphicsLayoutWidget):
    """Lightweight native concordia review with two-sigma ratio ellipses.

    The widget consumes already reduced ratio columns.  It deliberately does
    not calculate ages or corrections, keeping the GUI as a view over the
    shared :mod:`UPbRPy` pipeline rather than creating a second reduction
    implementation.
    """

    selectionChanged = QtCore.Signal(object)
    spotHovered = QtCore.Signal(str)
    reviewAction = QtCore.Signal(str)
    rangeSettled = QtCore.Signal()
    sampleColourRequested = QtCore.Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self._theme: ThemeSpec | None = None
        self._frame = pd.DataFrame()
        self._source_frame = self._frame
        self._source_positions = np.array([], dtype=int)
        self._geometry_cache = {}
        self._row_draw_cache = {}
        self._scatter_brush_cache = {}
        self._render_key = None
        self._ellipse_batch = None
        self._empty_message = None
        self._diagram = "wetherill"
        self._kind = "spot"
        self._include_calibration_uncertainty = True
        self._plot_item: pg.PlotItem | None = None
        self._zoom_mode = "xy"
        self._interaction_mode = "select"
        self._space_pan = False
        # Diagnostic axis styling historically enables both concordia grids.
        self._grid_visible = True
        self.selected_spots: set[str] = set()
        self.excluded_spots: set[str] = set()
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
        self._scatter = None
        self._ellipses = []
        self._points = []
        self._point_xy = np.empty((0, 2))
        self._point_rows = []
        self._all_points = []
        self._all_point_rows = []
        self._point_errors = np.empty((0, 2))
        self._included_spots: set[str] | None = None
        self._legend_samples: list[str] = []
        self._legend_series = LegendSeries()
        self._visible_spot_names = set()
        self._metadata_by_spot = {}
        self._include_flags = {}
        self.colours = SpotColours()
        self._owns_colours = True
        self._spot_colors = {}
        self._sample_colors = {}
        self._colour_mode = "sample"
        self._depth_colormap = "plasma"
        self._colorbar = None
        self._default_range = None
        self._age_items = []
        self._label_ages = np.array([])
        self._label_step = 100.0
        self._curve = None
        self._legend = None
        self._hover_index = None
        self._hover_ring = None
        self._hover_text = None
        self._click_timer = QtCore.QElapsedTimer()
        self._click_selection = set()
        self._click_scene_pos = None
        # Ellipse hit-testing: bounding boxes and areas per drawn ellipse set,
        # the last click's candidates for cycling, and one highlight item.
        self._hit_cache = None
        self._last_hit = None
        self._highlight = None
        self._label_timer = QtCore.QTimer(self)
        self._label_timer.setSingleShot(True)
        self._label_timer.timeout.connect(self._update_concordia_labels)
        self.scene().sigMouseMoved.connect(self._on_mouse_moved)

    def set_spot_context(self, frame: pd.DataFrame, selected_frame: pd.DataFrame,
                         include_flags: dict[str, bool]) -> None:
        """Retain whole-result metadata and stable palettes for spot review."""
        self._include_flags = include_flags
        self._metadata_by_spot = _ConcordiaMetadata((frame, selected_frame))
        names = list(dict.fromkeys(name for source in (frame, selected_frame)
                                  if "spot_name" in source for name in source["spot_name"].astype(str)))
        samples = {str(value) for source in (frame, selected_frame) if "sample" in source
                   for value in source["sample"].dropna().unique() if self._has_value(value)}
        if self._owns_colours:
            self.colours.set_order(samples, names)
        elif not samples.issubset(self.colours._samples):
            # Also support reduced frames installed independently of a session.
            self.colours.set_order(samples | self.colours._samples.keys(), [*self.colours._spots, *names])
        self._sync_colours()

    def _sync_colours(self):
        self._sample_colors = {name: self.colours.sample_colour(name) for name in self.colours._samples}
        self._spot_colors = {name: self.colours.spot_colour(name, "", "spot") for name in self.colours._spots}

    def refresh_colours(self):
        """Repaint retained geometry and legends without refitting data."""
        self._sync_colours()
        self._render_key = None
        self._row_draw_cache.clear()
        self._scatter_brush_cache.clear()
        self._draw(preserve_view=True)

    def supports_select_mode(self) -> bool:
        """Return whether this canvas shows selectable spot means."""
        return True

    def select_spots(self, spot_names, *, extend: bool = False, toggle: bool = False) -> None:
        """Select spot keys, optionally extending or toggling the selection."""
        names = set(spot_names)
        selected = (self.selected_spots ^ names if toggle else
                    self.selected_spots | names if extend else names)
        if selected != self.selected_spots:
            self.selected_spots = selected
            self._update_selection_style()
            self._update_highlight()
            self.selectionChanged.emit(set(selected))

    def select_rectangle(self, rect: QtCore.QRectF, *, extend: bool = False,
                         toggle: bool = False) -> None:
        """Select spots whose centres lie inside a data rectangle, adding or toggling keys.

        Centres, not ellipse outlines: a large two-sigma ellipse touching the
        box must not join a selection drawn around a cluster of small ones.
        """
        rect = rect.normalized()
        xy = self._point_xy
        inside = np.flatnonzero((xy[:, 0] >= rect.left()) & (xy[:, 0] <= rect.right())
                                & (xy[:, 1] >= rect.top()) & (xy[:, 1] <= rect.bottom()))
        self.select_spots({self._points[i][0] for i in inside}, extend=extend, toggle=toggle)

    def set_grid_visible(self, visible: bool) -> None:
        """Show or hide both axis grids without changing the plot range."""
        self._grid_visible = bool(visible)
        self._apply_grid()

    def grid_visible(self) -> bool:
        """Return whether both concordia axis grids are enabled."""
        return self._grid_visible

    def _apply_grid(self) -> None:
        if self._plot_item is None or self._theme is None:
            return
        for name in ("left", "bottom"):
            self._plot_item.getAxis(name).setTickPen(self._theme.axis_text)
        self._plot_item.showGrid(x=self._grid_visible, y=self._grid_visible, alpha=.25)

    def _ellipse_hit_data(self):
        """Cache exact ellipse bounds, areas and affine handles for picking."""
        ellipses = self._ellipses
        if self._hit_cache is not None and self._hit_cache[0] is ellipses:
            return self._hit_cache[1]
        names = [name for name, _handle, _color in ellipses]
        handles = [handle for _name, handle, _color in ellipses]
        centers = np.asarray([h.center for h in handles]).reshape(-1, 2)
        matrices = np.asarray([h.matrix for h in handles]).reshape(-1, 2, 2)
        radii = np.sqrt(np.sum(matrices**2, axis=2))
        boxes = np.column_stack((centers[:, 0]-radii[:, 0], centers[:, 0]+radii[:, 0],
                                 centers[:, 1]-radii[:, 1], centers[:, 1]+radii[:, 1]))
        areas = np.pi * np.abs(np.linalg.det(matrices))
        self._hit_centers = centers
        self._hit_inverse = np.linalg.inv(matrices)
        data = names, boxes, areas, handles
        self._hit_cache = ellipses, data
        return data

    def _ellipse_contains(self, point):
        """Vectorised true conic test, independent of zoom and paint tessellation."""
        self._ellipse_hit_data()
        offsets = np.asarray(point) - self._hit_centers
        unit = np.einsum("nij,nj->ni", self._hit_inverse, offsets)
        return np.einsum("ni,ni->n", unit, unit) <= 1 + 1e-12

    def _ellipse_intersects_rectangle(self, rect):
        """Minimise each conic on four rectangle edges, without polygon tests."""
        self._ellipse_hit_data()
        center = self._hit_centers
        inverse = self._hit_inverse
        metric = np.einsum("nji,njk->nik", inverse, inverse)
        qxx, qxy, qyy = metric[:, 0, 0], metric[:, 0, 1], metric[:, 1, 1]
        cx, cy = center.T
        inside = ((cx >= rect.left()) & (cx <= rect.right()) &
                  (cy >= rect.top()) & (cy <= rect.bottom()))
        for x in (rect.left(), rect.right()):
            dx = x-cx
            dy = np.clip(cy-qxy/qyy*dx, rect.top(), rect.bottom())-cy
            inside |= qxx*dx*dx + 2*qxy*dx*dy + qyy*dy*dy <= 1+1e-12
        for y in (rect.top(), rect.bottom()):
            dy = y-cy
            dx = np.clip(cx-qxy/qxx*dy, rect.left(), rect.right())-cx
            inside |= qxx*dx*dx + 2*qxy*dx*dy + qyy*dy*dy <= 1+1e-12
        return inside

    def spots_at(self, scene_pos) -> list[str]:
        """Spots under a scene position, smallest ellipse first.

        A drawn centre within 10 px whose ellipse does not contain the point
        (tiny or missing) is put first. Calculation-hidden spots still hit;
        spots removed from the plot are ignored.
        """
        if self._plot_item is None:
            return []
        vb = self._plot_item.vb
        if not vb.sceneBoundingRect().contains(scene_pos):
            return []
        pos = vb.mapSceneToView(scene_pos)
        px, py = pos.x(), pos.y()
        visible = {point[0] for point in self._points}
        names, boxes, areas, polygons = self._ellipse_hit_data()
        hits = []
        if len(names):
            inside = np.flatnonzero(self._ellipse_contains((px, py)))
            hits = [(areas[i], names[i]) for i in inside if names[i] in visible]
        ordered = [name for _area, name in sorted(hits)]
        index = self.nearest_point(scene_pos, radius=10)
        if index is not None and self._points[index][0] not in ordered:
            # A centre without a containing ellipse (tiny or missing) still hits.
            ordered.insert(0, self._points[index][0])
        return ordered

    def _select_at(self, scene_pos, modifiers):
        self._click_selection = set(self.selected_spots)
        self._click_scene_pos = QtCore.QPointF(scene_pos)
        self._click_timer.start()
        candidates = self.spots_at(scene_pos)
        control = bool(modifiers & QtCore.Qt.KeyboardModifier.ControlModifier)
        shift = bool(modifiers & QtCore.Qt.KeyboardModifier.ShiftModifier)
        choice = 0
        last = self._last_hit
        if (candidates and last is not None and not (control or shift) and last[1] == candidates
                and (QtCore.QPointF(scene_pos) - last[0]).manhattanLength() <= 4):
            # Repeated clicks on overlapping ellipses step through them.
            choice = (last[2] + 1) % len(candidates)
        self._last_hit = (QtCore.QPointF(scene_pos), candidates, choice) if candidates else None
        names = {candidates[choice]} if candidates else set()
        if names or not (control or shift):
            self.select_spots(names, extend=shift, toggle=control)

    def _update_highlight(self) -> None:
        """Draw the selected spots' ellipses thicker, on top of the others."""
        if self._plot_item is None:
            return
        if self._highlight is None or self._highlight.scene() is None:
            self._highlight = _AntialiasedPathItem()
            self._highlight.setZValue(30)
            self._highlight.setAcceptedMouseButtons(QtCore.Qt.MouseButton.NoButton)
            self._plot_item.addItem(self._highlight, ignoreBounds=True)
        path = QtGui.QPainterPath()
        if self.selected_spots:
            names, _boxes, _areas, handles = self._ellipse_hit_data()
            visible = {point[0] for point in self._points}
            for name, handle in zip(names, handles):
                if name in self.selected_spots and name in visible:
                    path.addPath(handle.path)
        theme = self._theme
        pen = pg.mkPen(theme.accent if theme is not None else "#2468d4", width=3.0)
        pen.setCosmetic(True)
        self._highlight.setPen(pen)
        self._highlight.setBrush(QtGui.QBrush(QtCore.Qt.BrushStyle.NoBrush))
        self._highlight.setPath(path)

    def _scatter_brush(self, color):
        # ScatterPlotItem keys its symbol atlas by brush object identity.
        key = color.getRgbF()
        if key not in self._scatter_brush_cache:
            self._scatter_brush_cache[key] = pg.mkBrush(color)
        return self._scatter_brush_cache[key]

    def set_excluded_spots(self, names: set[str]) -> None:
        """Draw excluded analyses hollow with a muted dashed outline."""
        self.excluded_spots = set(names)
        self._update_selection_style()

    def keyPressEvent(self, event):
        if event.key() in (QtCore.Qt.Key.Key_H, QtCore.Qt.Key.Key_E):
            # A held key must not toggle back on a delayed repeat, including
            # repeats queued while the user clicks a toolbar control.
            if event.isAutoRepeat() or event.modifiers() & (
                    QtCore.Qt.KeyboardModifier.ControlModifier |
                    QtCore.Qt.KeyboardModifier.MetaModifier |
                    QtCore.Qt.KeyboardModifier.AltModifier):
                event.accept()
                return
        action = None
        if event.key() == QtCore.Qt.Key.Key_Space:
            self._space_pan = True
            self.viewport().setCursor(QtCore.Qt.CursorShape.OpenHandCursor)
            event.accept()
            return
        if event.matches(QtGui.QKeySequence.StandardKey.SelectAll):
            self.select_spots({p[0] for p in self._points})
        elif event.key() == QtCore.Qt.Key.Key_Escape:
            self.select_spots(set())
        elif event.key() == QtCore.Qt.Key.Key_H:
            action = "all" if event.modifiers() & QtCore.Qt.KeyboardModifier.ShiftModifier else "exclude_toggle"
        elif event.key() == QtCore.Qt.Key.Key_E:
            action = "exclude_toggle"
        elif event.key() == QtCore.Qt.Key.Key_0:
            self.restore_default_view()
        else:
            return super().keyPressEvent(event)
        if action:
            self.reviewAction.emit(action)
        event.accept()

    def keyReleaseEvent(self, event):
        if event.key() == QtCore.Qt.Key.Key_Space:
            if not event.isAutoRepeat():
                self._space_pan = False
                self.viewport().unsetCursor()
            event.accept()
            return
        super().keyReleaseEvent(event)

    def focusOutEvent(self, event):
        self._space_pan = False
        self.viewport().unsetCursor()
        super().focusOutEvent(event)

    def mousePressEvent(self, event):
        super().mousePressEvent(event)
        self.setFocus(QtCore.Qt.FocusReason.MouseFocusReason)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        # Scene dispatch emits selection signals synchronously. Linked views
        # and newly shown card controls must finish before we retain focus.
        if self.isVisible() and QtWidgets.QApplication.activePopupWidget() is None:
            self.setFocus(QtCore.Qt.FocusReason.MouseFocusReason)

    def event(self, event):
        if (event.type() == QtCore.QEvent.Type.ShortcutOverride
                and event.key() == QtCore.Qt.Key.Key_Space):
            event.accept()
            return True
        return super().event(event)

    def viewportEvent(self, event):
        if getattr(self, "_plot_item", None) is not None:
            vb = self._plot_item.vb
            if event.type() == QtCore.QEvent.Type.Wheel:
                vb.gesture_wheel(event, self.mapToScene(event.position().toPoint()))
                return True
            if (event.type() == QtCore.QEvent.Type.NativeGesture
                    and event.gestureType() == QtCore.Qt.NativeGestureType.ZoomNativeGesture):
                center = vb.mapSceneToView(self.mapToScene(event.position().toPoint()))
                vb.zoom_gesture(1 / max(.01, 1 + event.value()), center)
                event.accept()
                return True
        return super().viewportEvent(event)

    def _update_selection_style(self, *, positions_changed=False):
        if self._scatter is None:
            return
        # Preserve the fast full-colour depth path when no review styling is needed.
        if self._kind == "depth" and not self.selected_spots and not self.excluded_spots:
            if positions_changed:
                self._scatter.setData(x=self._point_xy[:, 0], y=self._point_xy[:, 1], size=6,
                                      pen=pg.mkPen(self._theme.axis_text, width=.7),
                                      brush=[self._scatter_brush(p[3]) for p in self._points])
            else:
                self._scatter.setBrush([self._scatter_brush(p[3]) for p in self._points])
                self._scatter.setPen(pg.mkPen(self._theme.axis_text, width=.7))
                self._scatter.setSize(6)
            pens = {}
            for name, ellipse, color in self._ellipses:
                if not getattr(ellipse, "review_styled", False):
                    continue
                ellipse.review_styled = False
                key = color.rgba()
                if key not in pens:
                    line = QtGui.QColor(color)
                    line.setAlpha(155)
                    pens[key] = pg.mkPen(line, width=1.)
                ellipse.setPen(pens[key])
                if hasattr(ellipse, "original_outline") and ellipse.outline_color != ellipse.original_outline:
                    ellipse.outline_color = ellipse.original_outline
                    ellipse._mark_dirty()
            self._ellipse_batch.rebuild()
            return
        theme = self._theme
        brushes, pens, sizes = [], [], []
        styles = {}
        hollow = pg.mkBrush(None)
        for name, _x, _y, color in self._points:
            selected, excluded = name in self.selected_spots, name in self.excluded_spots
            dimmed = bool(self.selected_spots) and not selected
            key = color.rgba(), selected, excluded, dimmed
            if key not in styles:
                fill = QtGui.QColor(color)
                fill.setAlpha(100 if dimmed else 255)
                line = QtGui.QColor(theme.muted if excluded else color)
                line.setAlpha(70 if dimmed else 255 if selected else 155)
                ellipse_pen = pg.mkPen(line, width=1.8 if selected else 1.,
                    style=QtCore.Qt.PenStyle.DashLine if excluded else QtCore.Qt.PenStyle.SolidLine)
                point_pen = (ellipse_pen if excluded else
                             pg.mkPen(theme.accent if selected else theme.axis_text, width=2 if selected else .7))
                styles[key] = hollow if excluded else self._scatter_brush(fill), point_pen, ellipse_pen
            brush, pen, _ = styles[key]
            brushes.append(brush)
            pens.append(pen)
            sizes.append(11 if selected else 6 if self._kind == "depth" else 8)
        if positions_changed:
            self._scatter.setData(x=self._point_xy[:, 0], y=self._point_xy[:, 1],
                                  brush=brushes, pen=pens, size=sizes)
        else:
            self._scatter.setBrush(brushes)
            self._scatter.setPen(pens)
            self._scatter.setSize(sizes)
        for name, ellipse, color in self._ellipses:
            selected, excluded = name in self.selected_spots, name in self.excluded_spots
            ellipse.review_styled = True
            dimmed = bool(self.selected_spots) and not selected
            key = color.rgba(), selected, excluded, dimmed
            if key in styles:
                ellipse.setPen(styles[key][2])
            # Depth outlines keep their quantised colour except for excluded data.
            if not hasattr(ellipse, "original_outline"):
                ellipse.original_outline = ellipse.outline_color
            outline = theme.muted if excluded else ellipse.original_outline
            if ellipse.outline_color != outline:
                ellipse.outline_color = outline
                ellipse._mark_dirty()
        if self._ellipse_batch is not None:
            self._ellipse_batch.rebuild()

    def apply_theme(self, theme: ThemeSpec) -> None:
        """Apply a theme and redraw the retained concordia data."""
        self._theme = theme
        self._render_key = None
        self._row_draw_cache.clear()
        self.setBackground(theme.plot_background)
        self._draw(preserve_view=True)

    def show_data(
        self,
        frame: pd.DataFrame,
        *,
        diagram: str,
        kind: str,
        include_calibration_uncertainty: bool,
        theme: ThemeSpec,
        reset_view: bool = True,
        colour_mode: str = "sample",
        depth_colormap: str = "plasma",
        included_spots: set[str] | None = None,
        source_frame: pd.DataFrame | None = None,
        row_positions: np.ndarray | None = None,
    ) -> None:
        """Display reduced rows, optionally retaining geometry from a source frame.

        A supplied source is immutable until replaced by new results. Positions
        identify the displayed rows within that source, including duplicate index
        labels. Without a source, each call reads the input anew.
        """
        source = frame if source_frame is None else source_frame
        positions = np.arange(len(source)) if row_positions is None else np.asarray(row_positions, dtype=int)
        if positions.ndim != 1 or len(positions) != len(frame):
            raise ValueError("row_positions must identify each displayed row within source_frame")
        if np.any(positions < 0) or np.any(positions >= len(source)):
            raise ValueError("row_positions must be within source_frame")
        if source_frame is None or source is not self._source_frame:
            self._geometry_cache.clear()
            self._row_draw_cache.clear()
            self._scatter_brush_cache.clear()
            self._render_key = None
        self._source_frame = source
        if self._owns_colours and kind == "spot" and "sample" in frame:
            samples = set(frame["sample"].dropna().astype(str)) | self.colours._samples.keys()
            names = list(self.colours._spots) + (frame["spot_name"].astype(str).tolist() if "spot_name" in frame else [])
            self.colours.set_order(samples, names)
        self._sync_colours()
        render_key = (id(source), diagram, kind, bool(include_calibration_uncertainty),
                      id(theme), colour_mode, depth_colormap,
                      tuple(self._sample_colors.items()), tuple(self._spot_colors.items()))
        same_render = self._render_key == render_key and self._plot_item is not None
        same_rows = np.array_equal(positions, self._source_positions)
        previous_included = self._included_spots
        self._source_positions = positions
        preserve_view = (not reset_view and self._diagram == diagram and self._kind == kind)
        self._frame = frame.copy()
        self._included_spots = included_spots
        self._diagram = (
            "tera_wasserburg"
            if diagram == "tera_wasserburg"
            else "wetherill"
        )
        self._kind = "depth" if kind == "depth" else "spot"
        self._include_calibration_uncertainty = bool(
            include_calibration_uncertainty
        )
        self._theme = theme
        self._colour_mode = colour_mode
        self._depth_colormap = depth_colormap
        self.setBackground(theme.plot_background)
        self._render_key = render_key
        if same_render:
            if same_rows:
                self._included_spots = previous_included
                self.set_included_spots(included_spots)
            else:
                hovered = self._points[self._hover_index][0] if self._hover_index is not None else None
                self._set_hover(None)
                self._populate_data()
                self._default_range = self._initial_range(*self._concordia_coordinates)
                self._update_sample_legend()
                if hovered is not None:
                    self._set_hover(next((i for i, p in enumerate(self._points) if p[0] == hovered), None))
            if reset_view:
                self.restore_default_view()
            return
        self._row_draw_cache.clear()
        self._draw(preserve_view=preserve_view)

    def set_included_spots(self, names: set[str] | None) -> None:
        """Update spot visibility while retaining the plotted geometry and view."""
        previous = self._included_spots
        if previous == names:
            return
        self._included_spots = names
        if self._scatter is None:
            return
        hovered = self._points[self._hover_index][0] if self._hover_index is not None else None
        if hovered is not None and names is not None and hovered not in names:
            self._set_hover(None)
        self._update_visible_points()
        self._update_highlight()
        changed = previous ^ names if previous is not None and names is not None else None
        for name, ellipse, _color in self._ellipses:
            if changed is None or name in changed:
                ellipse.setVisible(name in self._visible_spot_names)
        self._ellipse_batch.rebuild()
        self._update_selection_style(positions_changed=True)
        old_rect = self._legend.sceneBoundingRect() if self._legend is not None else None
        self._update_sample_legend()
        self._position_sample_legend()
        new_rect = self._legend.sceneBoundingRect() if self._legend is not None else None
        if old_rect != new_rect:
            self._schedule_labels()
        self._default_range = self._initial_range(*self._concordia_coordinates)
        if hovered is not None and (names is None or hovered in names):
            self._hover_index = next(i for i, point in enumerate(self._points) if point[0] == hovered)
            self._position_hover()

    def _update_visible_points(self) -> None:
        included = self._included_spots
        hidden = set()
        if self._kind == "spot" and self._colour_mode == "sample" and self._legend_series.hidden:
            frame = self._all_point_rows.frame if isinstance(self._all_point_rows, _ConcordiaRows) else self._frame
            if "sample" in frame and "spot_name" in frame:
                hidden = set(frame.loc[frame["sample"].astype(str).isin(self._legend_series.hidden), "spot_name"].astype(str))
        indices = [
            index for index, point in enumerate(self._all_points)
            if (included is None or point[0] in included) and point[0] not in hidden
        ]
        self._points = [self._all_points[index] for index in indices]
        self._visible_spot_names = {p[0] for p in self._points}
        if isinstance(self._all_point_rows, _ConcordiaRows):
            self._point_rows = _ConcordiaRows(self._all_point_rows.frame, self._all_point_rows.positions[indices])
        else:
            self._point_rows = []
        self._point_xy = np.asarray(
            [(x, y) for _name, x, y, _color in self._points], dtype=float
        ).reshape(-1, 2)
        self._visible_errors = self._point_errors[indices]

    @staticmethod
    def depth_color_map(name: str) -> pg.ColorMap:
        """Return a built-in map oriented with its lighter endpoint at time zero."""
        source = pg.colormap.get(name)
        colors = source.color.copy()
        qcolors = source.mapToQColor(source.pos)

        def luminance(rgb):
            rgb = rgb[:3]
            linear = np.where(rgb <= .04045, rgb / 12.92, ((rgb + .055) / 1.055) ** 2.4)
            return float(linear @ np.array([.2126, .7152, .0722]))

        if luminance(colors[0]) < luminance(colors[-1]):
            return pg.ColorMap(1 - source.pos[::-1], qcolors[::-1], name=name)
        return pg.ColorMap(source.pos.copy(), qcolors, name=name)

    def _depth_brushes(self, frame, theme):
        use_time = "signal_relative_time" in frame
        times = (pd.to_numeric(frame["signal_relative_time"], errors="coerce").to_numpy(dtype=float)
                 if use_time else np.arange(len(frame), dtype=float))
        finite = times[np.isfinite(times)]
        low, high = (float(finite.min()), float(finite.max())) if finite.size else (0., 1.)
        cmap = self.depth_color_map(self._depth_colormap)
        normalized = (times - low) / max(high - low, np.finfo(float).eps)
        brushes = cmap.mapToQColor(np.clip(np.nan_to_num(normalized), 0, 1))
        for index in np.flatnonzero(~np.isfinite(normalized)):
            brushes[index] = pg.mkColor(theme.muted)
        if self._colorbar is None:
            self._colorbar = pg.ColorBarItem(width=10, interactive=False, orientation="horizontal",
                                             colorMapMenu=False)
            self.addItem(self._colorbar, 1, 0)
            self.ci.layout.setRowStretchFactor(0, 1)
            self.ci.layout.setRowStretchFactor(1, 0)
            self._colorbar.setMaximumHeight(65)
        self._colorbar.show()
        self._colorbar.setColorMap(cmap)
        self._colorbar.setLevels((low, high if high > low else low + 1))
        for name in ("left", "right", "top", "bottom"):
            axis = self._colorbar.getAxis(name)
            axis.setPen(pg.mkPen(theme.axis_line))
            axis.setTextPen(pg.mkPen(theme.axis_text))
        label = "Time in ablation (s)" if use_time else "Sweep"
        self._colorbar.axis.setLabel(label, color=theme.axis_text)

        def endpoint(value, depth):
            text = f"{value:.2g} s" if use_time else f"sweep {int(value) + 1}"
            return value, f"{text} ({depth})"

        ticks = [endpoint(low, "shallow")]
        if high > low:
            ticks.append(endpoint(high, "deep"))
        # Tick text is centred at each endpoint. Reserve its overhang inside
        # the canvas and allow the axis to draw the full labels.
        metrics = QtGui.QFontMetricsF(self._colorbar.axis.style["tickFont"] or self.font())
        margin = int(max(metrics.horizontalAdvance(text) for _, text in ticks) / 2) + 10
        self._colorbar.layout.setContentsMargins(margin, 0, margin, 0)
        self._colorbar.axis.setStyle(hideOverlappingLabels=margin)
        self._colorbar.axis.setTicks([ticks])
        return brushes

    @staticmethod
    def uncertainty_column(
        frame: pd.DataFrame,
        value_column: str,
        include_calibration_uncertainty: bool,
    ) -> str | None:
        """Resolve a named two-SE branch, falling back to the legacy column."""
        branch = (
            "with_calibration"
            if include_calibration_uncertainty
            else "no_calibration"
        )
        for candidate in (
            f"{value_column}_2e_{branch}",
            f"{value_column}_2e",
        ):
            if candidate in frame.columns:
                return candidate
        return None

    @staticmethod
    def ellipse_coordinates(
        x: float,
        y: float,
        x_2e: float,
        y_2e: float,
        rho: float,
        *,
        points: int = 48,
    ) -> tuple[np.ndarray, np.ndarray]:
        """Return a two-standard-error covariance ellipse in ratio space."""
        if not all(np.isfinite([x, y, x_2e, y_2e])):
            return np.array([]), np.array([])
        sx = float(x_2e) / 2.0
        sy = float(y_2e) / 2.0
        if sx <= 0 or sy <= 0:
            return np.array([]), np.array([])
        correlation = float(np.clip(0.0 if np.isnan(rho) else rho, -0.999, 0.999))
        covariance = np.array(
            [[sx * sx, correlation * sx * sy],
             [correlation * sx * sy, sy * sy]],
            dtype=float,
        )
        eigenvalues, eigenvectors = np.linalg.eigh(covariance)
        eigenvalues = np.maximum(eigenvalues, 0.0)
        # Include all four cardinal angles, including the closing point.
        count = max(4, int(np.ceil((points - 1) / 4)) * 4)
        angle = np.linspace(0.0, 2.0 * np.pi, count + 1)
        circle = np.vstack((np.cos(angle), np.sin(angle)))
        # The supplied columns are absolute 2SE values, so multiplying the
        # one-SE covariance axes by two returns the requested 2SE ellipse.
        offsets = eigenvectors @ np.diag(2.0 * np.sqrt(eigenvalues)) @ circle
        return x + offsets[0], y + offsets[1]

    @staticmethod
    def ellipse_coordinates_batch(x, y, x_2e, y_2e, rho, *, points=48) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Return stacked two-SE ellipses and a mask of valid input rows.

        Invalid rows have NaN vertices. The angle grid and covariance
        eigendecomposition match :meth:`ellipse_coordinates`.
        """
        x, y, x_2e, y_2e, rho = np.broadcast_arrays(
            *[np.asarray(value, dtype=float) for value in (x, y, x_2e, y_2e, rho)])
        x, y, x_2e, y_2e, rho = [a.reshape(-1) for a in (x, y, x_2e, y_2e, rho)]
        valid = (np.isfinite(x) & np.isfinite(y) & np.isfinite(x_2e) & np.isfinite(y_2e)
                 & (x_2e > 0) & (y_2e > 0))
        count = max(4, int(np.ceil((points - 1) / 4)) * 4)
        ex = np.full((len(x), count + 1), np.nan)
        ey = np.full_like(ex, np.nan)
        sx, sy = x_2e[valid] / 2, y_2e[valid] / 2
        correlation = np.clip(np.where(np.isnan(rho[valid]), 0., rho[valid]), -.999, .999)
        covariance = np.empty((len(sx), 2, 2))
        covariance[:, 0, 0], covariance[:, 1, 1] = sx * sx, sy * sy
        covariance[:, 0, 1] = covariance[:, 1, 0] = correlation * sx * sy
        eigenvalues, eigenvectors = np.linalg.eigh(covariance)
        axes = np.zeros_like(covariance)
        axes[:, 0, 0], axes[:, 1, 1] = (2 * np.sqrt(np.maximum(eigenvalues, 0.))).T
        angle = np.linspace(0., 2. * np.pi, count + 1)
        circle = np.vstack((np.cos(angle), np.sin(angle)))
        offsets = eigenvectors @ axes @ circle
        ex[valid], ey[valid] = x[valid, None] + offsets[:, 0], y[valid, None] + offsets[:, 1]
        return ex, ey, valid

    def _ratio_columns(self) -> tuple[str, str, str | None, str | None]:
        prefix = "" if self._kind == "spot" else "_fractionation_corrected"
        if self._diagram == "wetherill":
            x_column = f"207Pb/235U{prefix}"
            y_column = f"206Pb/238U{prefix}"
        else:
            x_column = f"238U/206Pb{prefix}"
            y_column = f"207Pb/206Pb{prefix}"
        return (
            x_column,
            y_column,
            self.uncertainty_column(
                self._frame,
                x_column,
                self._include_calibration_uncertainty,
            ),
            self.uncertainty_column(
                self._frame,
                y_column,
                self._include_calibration_uncertainty,
            ),
        )

    def _draw(self, *, preserve_view=False) -> None:
        retained_range = self._plot_item.vb.viewRange() if preserve_view and self._plot_item else None
        hovered = (self._points[self._hover_index][0] if self._hover_index is not None else None)
        self._legend_series.reset()
        self._label_timer.stop()
        if self._hover_index is not None:
            self._set_hover(None)
        # GraphicsLayout.clear() only detaches PlotItems; their parentless
        # menus and scroll areas depend on Python wrapper lifetime. Retain
        # one plot and give its QWidget controls the canvas as Qt owner.
        if self._plot_item is not None:
            self._plot_item.clear()
            for overlay in (self._hover_text, self._legend):
                if overlay is not None:
                    self.scene().removeItem(overlay)
                    overlay.deleteLater()
        self._scatter = None
        self._ellipse_batch = None
        self._empty_message = None
        self._ellipses = []
        self._points = []
        self._point_xy = np.empty((0, 2))
        self._point_rows = []
        self._all_points = []
        self._all_point_rows = []
        self._hover_index = None
        self._age_items = []
        self._label_ages = np.array([])
        self._default_range = None
        self._legend = None
        self._legend_samples = []
        if self._colorbar is not None:
            self._colorbar.hide()
        theme = self._theme
        if theme is None:
            return
        if self._plot_item is None:
            self._plot_item = self.addPlot(0, 0, viewBox=_ConcordiaViewBox(self))
            for menu in (self._plot_item.ctrlMenu, self._plot_item.vb.menu):
                menu.setParent(self, menu.windowFlags())
            self._plot_item.vb.sigRangeChanged.connect(self._schedule_labels)
            self._plot_item.vb.sigResized.connect(self._schedule_labels)
        plot = self._plot_item
        plot.hideButtons()
        _make_diag_axis(plot, theme)
        self._apply_grid()
        plot.setAspectLocked(False)
        tick_font = QtGui.QFont()
        tick_font.setPointSizeF(12.0)
        for axis_name in ("left", "bottom"):
            _disable_si_prefix(plot.getAxis(axis_name))
            plot.getAxis(axis_name).setStyle(
                tickFont=tick_font,
                tickTextOffset=8,
            )

        if self._diagram == "wetherill":
            plot.setLabel(
                "bottom", "207Pb/235U", color=theme.axis_text, size="15px"
            )
            plot.setLabel(
                "left", "206Pb/238U", color=theme.axis_text, size="15px"
            )
            concordia_x, concordia_y = wetherill_point(
                np.linspace(1.0, 4500.0, 900)
            )
        else:
            plot.setLabel(
                "bottom", "238U/206Pb", color=theme.axis_text, size="15px"
            )
            plot.setLabel(
                "left", "207Pb/206Pb", color=theme.axis_text, size="15px"
            )
            concordia_x, concordia_y = tera_wasserburg_point(
                np.linspace(1.0, 4500.0, 900)
            )
        plot.setTitle(
            "Spot-mean concordia review"
            if self._kind == "spot"
            else "Sweep-wise depth-profile concordia review",
            color=theme.axis_text,
            size="13pt",
        )
        self._concordia_coordinates = concordia_x, concordia_y
        self._curve = plot.plot(
            concordia_x,
            concordia_y,
            pen=pg.mkPen(theme.muted, width=1.4),
        )
        self._hover_ring = _ConcordiaHoverRing(pg.mkPen(theme.accent, width=2))
        self._hover_ring.setAcceptedMouseButtons(QtCore.Qt.MouseButton.NoButton)
        plot.addItem(self._hover_ring, ignoreBounds=True)
        hover_background = theme_color(theme.surface)
        hover_background.setAlpha(245)
        self._hover_text = pg.TextItem(color=theme.axis_text, fill=pg.mkBrush(hover_background),
                                      border=pg.mkPen(theme_color(theme.input_border)), anchor=(0, 0))
        self._hover_text.setZValue(30)
        self._hover_ring.setZValue(29)
        self._hover_text.setAcceptedMouseButtons(QtCore.Qt.MouseButton.NoButton)
        # A viewport child stays above the legend and does not enter auto-range.
        self._hover_text.setParentItem(plot.vb)
        self._hover_text.hide()

        frame = self._frame
        x_column, y_column, sx_column, sy_column = self._ratio_columns()
        required = [x_column, y_column]
        if frame.empty or any(column not in frame.columns for column in required):
            message = pg.TextItem(
                "No compatible corrected ratios are available for this view.",
                color=theme.muted,
                anchor=(0.5, 0.5),
            )
            plot.addItem(message)
            self._empty_message = message
            message.setPos(0.5, 0.5)
            self._default_range = [[0, 1], [0, 1]]
            plot.setRange(xRange=(0, 1), yRange=(0, 1), padding=0)
            if retained_range is not None:
                plot.setRange(xRange=retained_range[0], yRange=retained_range[1], padding=0)
            self._apply_zoom_mode()
            self._apply_interaction_mode()
            self._schedule_labels()
            return

        self._populate_data()

        self._default_range = self._initial_range(concordia_x, concordia_y)
        view = retained_range if retained_range is not None else self._default_range
        plot.setRange(xRange=view[0], yRange=view[1], padding=0)
        self._update_sample_legend()
        if hovered is not None:
            index = next((i for i, point in enumerate(self._points) if point[0] == hovered), None)
            self._set_hover(index)
        self._schedule_labels()
        self._apply_zoom_mode()
        self._apply_interaction_mode()

    def _geometry(self):
        """Cache full-source ratio arrays and vertices for each uncertainty branch."""
        key = self._diagram, self._kind, self._include_calibration_uncertainty
        if key in self._geometry_cache:
            return self._geometry_cache[key]
        frame = self._source_frame
        x_column, y_column, sx_column, sy_column = self._ratio_columns()

        def values(column):
            return (pd.to_numeric(frame[column], errors="coerce").to_numpy(dtype=float)
                    if column is not None and column in frame else np.full(len(frame), np.nan))

        x, y = values(x_column), values(y_column)
        if sx_column and sy_column:
            sx, sy = values(sx_column), values(sy_column)
        else:
            sx, sy = np.full(len(frame), np.nan), np.full(len(frame), np.nan)
        branch = "with_calibration" if self._include_calibration_uncertainty else "no_calibration"
        stem = "err_corr" if self._diagram == "wetherill" else "tw_rho"
        column = next((c for c in (f"{stem}_{branch}", stem) if c in frame), None)
        rho = values(column) if column is not None else np.zeros(len(frame))
        ex, ey, valid = self.ellipse_coordinates_batch(x, y, sx, sy, rho)
        result = x, y, sx, sy, ex, ey, valid, rho
        self._geometry_cache[key] = result
        return result

    def _populate_data(self):
        """Replace visible rows without replacing the scene or recomputing vertices."""
        frame, theme = self._frame, self._theme
        x, y, sx, sy, ex, ey, valid, _rho = self._geometry()
        if self._empty_message is not None:
            self._empty_message.setVisible(frame.empty)
        elif frame.empty:
            self._empty_message = pg.TextItem("No compatible corrected ratios are available for this view.",
                                              color=theme.muted, anchor=(.5, .5))
            self._plot_item.addItem(self._empty_message)
            self._empty_message.setPos(.5, .5)
        positions = self._source_positions
        if self._ellipse_batch is None:
            self._ellipse_batch = _ConcordiaEllipseBatch()
            self._plot_item.addItem(self._ellipse_batch, ignoreBounds=True)
        cache_key = self._render_key, positions.tobytes()
        cached = self._row_draw_cache.get(cache_key)
        if cached is None:
            if self._kind == "depth":
                brushes = self._depth_brushes(frame, theme)
                # Only ellipse outlines are quantised; points keep full map precision.
                cmap = self.depth_color_map(self._depth_colormap)
                palette = cmap.mapToQColor(np.linspace(0, 1, 64))
                times = (pd.to_numeric(frame["signal_relative_time"], errors="coerce").to_numpy(dtype=float)
                         if "signal_relative_time" in frame else np.arange(len(frame), dtype=float))
                finite_times = times[np.isfinite(times)]
                low, high = ((finite_times.min(), finite_times.max()) if finite_times.size else (0., 1.))
                normalized = (times - low) / max(high - low, np.finfo(float).eps)
                levels = np.rint(np.clip(np.nan_to_num(normalized), 0, 1) * 63).astype(int)
                outlines = [palette[level] if np.isfinite(time) else pg.mkColor(theme.muted)
                            for level, time in zip(levels, times)]
            else:
                samples = frame["sample"].astype(str) if "sample" in frame else [""] * len(frame)
                names = frame["spot_name"].astype(str) if "spot_name" in frame else [""] * len(frame)
                brushes = [pg.mkColor(self.colours.spot_colour(name, sample, self._colour_mode,
                                                               accent=theme.accent))
                           for sample, name in zip(samples, names)]
                outlines = [None] * len(frame)
            names = frame["spot_name"].astype(str).to_numpy() if "spot_name" in frame else [""] * len(frame)
            finite = np.isfinite(x[positions]) & np.isfinite(y[positions])
            indices = np.flatnonzero(finite)
            point_positions = positions[finite]
            points = [(names[i], float(x[p]), float(y[p]), brushes[i])
                      for i, p in zip(indices, point_positions)]
            rows = _ConcordiaRows(self._source_frame, point_positions)
            ellipses = []
            pens = {}
            for i, p in zip(indices, point_positions):
                if valid[p]:
                    color = brushes[i]
                    rgba = color.rgba()
                    if rgba not in pens:
                        line = QtGui.QColor(color)
                        line.setAlpha(155)
                        pens[rgba] = pg.mkPen(line, width=1.0)
                    correlation = float(np.clip(0. if np.isnan(_rho[p]) else _rho[p], -.999, .999))
                    matrix = ((sx[p], 0.), (correlation*sy[p], sy[p]*np.sqrt(1-correlation**2)))
                    handle = _ConcordiaEllipse(self._ellipse_batch, ex[p], ey[p], pens[rgba], outlines[i],
                                              center=(x[p], y[p]), matrix=matrix)
                    ellipses.append((names[i], handle, color))
            errors = np.column_stack((sx[point_positions], sy[point_positions]))
            cached = points, rows, ellipses, errors
            # Bound retained subset colours and handles during repeated filtering.
            if len(self._row_draw_cache) >= 4:
                self._row_draw_cache.pop(next(iter(self._row_draw_cache)))
            self._row_draw_cache[cache_key] = cached
        elif self._kind == "depth":
            # Update levels and labels as well when a previous subset is restored.
            self._depth_brushes(frame, theme)
        self._all_points, self._all_point_rows, self._ellipses, self._point_errors = cached
        self._update_visible_points()
        self._update_highlight()
        self._ellipse_batch.handles = [handle for _, handle, _ in self._ellipses]
        self._ellipse_batch.dirty = True
        for name, handle, _ in self._ellipses:
            handle.setVisible(name in self._visible_spot_names)
        if self._scatter is None:
            self._scatter = pg.ScatterPlotItem(symbol="o", size=6 if self._kind == "depth" else 8,
                                             pen=pg.mkPen(theme.axis_text, width=.7))
            self._scatter.setAcceptedMouseButtons(QtCore.Qt.MouseButton.LeftButton)
            self._plot_item.addItem(self._scatter)
            self._scatter.sigClicked.connect(self._spot_clicked)
        self._update_selection_style(positions_changed=True)
        self._ellipse_batch.rebuild()

    def set_zoom_mode(self, mode: str) -> None:
        """Restrict mouse zooming to both axes or one selected axis."""
        self._zoom_mode = mode if mode in {"xy", "x", "y"} else "xy"
        self._apply_zoom_mode()

    def zoom_mode(self) -> str:
        """Return the current concordia zoom-axis mode."""
        return self._zoom_mode

    def set_interaction_mode(self, mode: str) -> None:
        """Choose box zoom, pan, or spot rectangle selection."""
        allowed = {"pan", "zoom", "select"} if self.supports_select_mode() else {"pan", "zoom"}
        self._interaction_mode = mode if mode in allowed else "zoom"
        self._apply_interaction_mode()

    def _spot_clicked(self, _scatter, _points, event):
        self.setFocus(QtCore.Qt.FocusReason.MouseFocusReason)
        if event.double():
            self._reset_from_double_click(event.scenePos())
        elif (sys.platform == "darwin" and event.modifiers() & QtCore.Qt.KeyboardModifier.MetaModifier):
            self.customContextMenuRequested.emit(self.mapFromScene(event.scenePos()))
        elif self.supports_select_mode():
            self._select_at(event.scenePos(), event.modifiers())

    def interaction_mode(self) -> str:
        """Return the current concordia mouse interaction."""
        return self._interaction_mode

    def _apply_zoom_mode(self) -> None:
        if self._plot_item is None:
            return
        self._plot_item.vb.set_zoom_axes(self._zoom_mode)

    def _apply_interaction_mode(self) -> None:
        if self._plot_item is None:
            return
        self._plot_item.vb.setMouseMode(
            pg.ViewBox.PanMode
            if self._interaction_mode == "pan"
            else pg.ViewBox.RectMode
        )

    def restore_default_view(self) -> None:
        """Reset the data-plus-concordia range without rebuilding plot items."""
        if self._plot_item is not None and self._default_range is not None:
            self._plot_item.setRange(xRange=self._default_range[0],
                                     yRange=self._default_range[1], padding=0)

    def mouseDoubleClickEvent(self, event):
        """Reset on a native double-click anywhere inside the plot area."""
        scene_pos = self.mapToScene(event.position().toPoint())
        if (event.button() == QtCore.Qt.MouseButton.LeftButton and self._plot_item is not None
                and self._plot_item.vb.sceneBoundingRect().contains(scene_pos)):
            self._reset_from_double_click(scene_pos)
            self.setFocus(QtCore.Qt.FocusReason.MouseFocusReason)
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)

    def _reset_from_double_click(self, scene_pos):
        # Qt delivers the first click before it recognizes a double-click.
        # Undo that click's selection edit while keeping ordinary clicks immediate.
        if (self.supports_select_mode() and self._click_timer.isValid()
                and self._click_timer.elapsed() <= QtWidgets.QApplication.doubleClickInterval()
                and (scene_pos - self._click_scene_pos).manhattanLength()
                <= QtWidgets.QApplication.startDragDistance()):
            self.select_spots(self._click_selection)
        self.restore_default_view()

    def _schedule_labels(self, *_args):
        if not self.closed and self.isVisible() and not self._label_timer.isActive():
            self._label_timer.start(0)

    def _visible_age_interval(self, ranges):
        """Invert each monotonic ratio to find the visible age interval."""
        point = wetherill_point if self._diagram == "wetherill" else tera_wasserburg_point
        limits = np.sort(np.asarray(ranges, dtype=float), axis=1)
        ends = np.asarray(point(np.array([.001, 4567.3])))
        increasing = ends[:, 1] > ends[:, 0]
        lo, hi = np.full((2, 2), .001), np.full((2, 2), 4567.3)
        # Both limits of both axes are inverted in the same 48 evaluations.
        for _ in range(48):
            mid = (lo + hi) / 2
            px, py = point(mid)
            values = np.stack((px[0], py[1]))
            advance = (values < limits) == increasing[:, None]
            lo = np.where(advance, mid, lo)
            hi = np.where(advance, hi, mid)
        ages = (lo + hi) / 2
        return max(.001, ages.min(axis=1).max()), min(4567.3, ages.max(axis=1).min())

    @QtCore.Slot()
    def _update_concordia_labels(self):
        if self._plot_item is None or self._curve is None:
            return
        plot, theme = self._plot_item, self._theme
        self._position_sample_legend()
        legend_rect = self._legend.sceneBoundingRect() if self._legend is not None else QtCore.QRectF()
        for item in self._age_items:
            plot.removeItem(item)
        self._age_items = []
        self._label_ages = np.array([])
        ranges = plot.vb.viewRange()
        lo, hi = self._visible_age_interval(ranges)
        point = wetherill_point if self._diagram == "wetherill" else tera_wasserburg_point
        if hi <= lo:
            self._curve.setData([], [])
            self.rangeSettled.emit()
            return
        from GUI.concordia_geometry import sample_curve
        # Keep the established 1200-point density on ordinary viewports,
        # refining further when screen-space length/curvature requires it.
        x, y = sample_curve(point, lo, hi, plot.vb, min_points=1200)
        # Labels use age values, not the sampled path's vertex indices.
        ages = np.linspace(lo, hi, 1200)
        label_x, label_y = point(ages)
        self._curve.setData(x, y)
        self.rangeSettled.emit()
        candidates = visible_concordia_age_labels(
            "Wetherill" if self._diagram == "wetherill" else "TW",
            ages, label_x, label_y, ranges[0], ranges[1], maximum=12,
        )
        step = (nice_step(round(float(np.ptp(candidates)) / (len(candidates) - 1), 10))
                if len(candidates) > 1 else nice_step(max(hi - lo, 1) / 10))
        self._label_step = step
        previous = []
        accepted = []
        for age in candidates:
            px, py = point(age)
            scene_pos = plot.vb.mapViewToScene(QtCore.QPointF(float(px), float(py)))
            label = pg.TextItem(format_age_label(age, step), color=theme.muted, anchor=(0, 0))
            font = QtGui.QFont()
            font.setPointSizeF(10.5)
            label.setFont(font)
            plot.addItem(label, ignoreBounds=True)
            self._place_text(label, scene_pos + QtCore.QPointF(5, -8))
            rect = label.sceneBoundingRect().adjusted(-4, -3, 4, 3)
            if (not plot.vb.sceneBoundingRect().contains(label.sceneBoundingRect())
                    or rect.intersects(legend_rect)
                    or any(rect.intersects(other) for other in previous)):
                plot.removeItem(label)
                continue
            marker = _ConcordiaMarker(x=[px], y=[py], size=4,
                                        pen=pg.mkPen(theme.muted), brush=pg.mkBrush(theme.muted))
            marker.setAcceptedMouseButtons(QtCore.Qt.MouseButton.NoButton)
            label.setAcceptedMouseButtons(QtCore.Qt.MouseButton.NoButton)
            plot.addItem(marker, ignoreBounds=True)
            previous.append(rect)
            accepted.append(age)
            self._age_items.extend((label, marker))
        self._label_ages = np.asarray(accepted)
        if self._hover_index is not None:
            self._position_hover()

    def _place_text(self, item, scene_pos):
        item.updateTransform()
        bounds = self._plot_item.vb.sceneBoundingRect().adjusted(3, 3, -3, -3)
        rect = item.sceneBoundingRect()
        x = max(bounds.left(), min(scene_pos.x(), bounds.right() - rect.width()))
        y = max(bounds.top(), min(scene_pos.y(), bounds.bottom() - rect.height()))
        item.setPos(item.parentItem().mapFromScene(QtCore.QPointF(x, y)))

    def _update_sample_legend(self):
        if self._kind != "spot" or self._colour_mode != "sample":
            return
        values = []
        if isinstance(self._all_point_rows, _ConcordiaRows) and "sample" in self._all_point_rows.frame:
            rows = self._all_point_rows.frame.iloc[self._all_point_rows.positions]
            if self._included_spots is not None:
                rows = rows.loc[rows["spot_name"].astype(str).isin(self._included_spots)]
            values = rows["sample"]
        samples = sorted({str(value) for value in values if self._has_value(value)})
        if samples == self._legend_samples:
            return
        self._legend_samples = samples
        self._legend_series.reset()
        if self._legend is not None:
            self.scene().removeItem(self._legend)
            self._legend.deleteLater()
            self._legend = None
        if len(samples) < 2:
            return
        self._legend = pg.LegendItem(labelTextColor=self._theme.axis_text,
                                     labelTextSize="8.5pt", verSpacing=-1, horSpacing=3,
                                     sampleType=_ConcordiaLegendSample,
                                     brush=pg.mkBrush(theme_color(self._theme.glass_strong)),
                                     pen=pg.mkPen(theme_color(self._theme.input_border)))
        self._legend.setParentItem(self._plot_item.vb)
        self._legend.setZValue(20)
        self._legend.layout.setContentsMargins(5, 4, 5, 4)
        self._legend.setColumnCount(2 if len(samples) > 10 else 1)
        for sample in samples:
            swatch = pg.ScatterPlotItem(size=7, pen=pg.mkPen(None),
                                        brush=pg.mkBrush(self._sample_colors[sample]))
            swatch.choose_colour = lambda sample=sample: self.sampleColourRequested.emit(sample)
            self._legend.addItem(swatch, escape(sample))
            self._legend.items[-1][0].setToolTip("Left-click: hide/show sample. Right-click: set sample colour.")
            self._legend_series.bind(sample, swatch, legend=self._legend, changed=self._sample_visibility_changed)
            label = self._legend.items[-1][1]
            def toggle_label(label, event, primary=swatch):
                if event.button() == QtCore.Qt.MouseButton.LeftButton:
                    primary.setVisible(not primary.isVisible())
                    self.select_spots(())
                    self.setFocus(QtCore.Qt.FocusReason.MouseFocusReason)
                    event.accept()
                else:
                    event.ignore()
            label.mouseClickEvent = MethodType(toggle_label, label)
            label.setAcceptedMouseButtons(QtCore.Qt.MouseButton.LeftButton)
            label.setToolTip("Click: hide/show sample. Right-click its swatch to set colour.")
            label.item.document().setDocumentMargin(0)
            label.updateMin()
        self._legend.layout.activate()
        self._legend.updateSize()

    def _sample_visibility_changed(self, key, visible):
        self._set_hover(None)
        self._last_hit = None
        self._update_visible_points()
        for name, ellipse, _color in self._ellipses:
            ellipse.setVisible(name in self._visible_spot_names)
        self._update_selection_style(positions_changed=True)
        self._update_highlight()
        self._schedule_labels()

    def _position_sample_legend(self):
        """Choose the corner covering the fewest drawn centres in this view."""
        if self._legend is None:
            return
        vb = self._plot_item.vb
        bounds = vb.boundingRect().adjusted(8, 8, -8, -8)
        size = self._legend.boundingRect().size()
        corners = [QtCore.QPointF(x, y)
                   for y in (bounds.top(), bounds.bottom() - size.height())
                   for x in (bounds.right() - size.width(), bounds.left())]
        boxes = [QtCore.QRectF(corner, size) for corner in corners]
        # Map four boxes, then count all centres together with numpy.
        limits = [vb.childGroup.mapRectFromParent(box) for box in boxes]
        low = np.array([[box.left(), box.top()] for box in limits])
        high = np.array([[box.right(), box.bottom()] for box in limits])
        counts = np.all((self._point_xy[:, None, :] >= low)
                        & (self._point_xy[:, None, :] <= high), axis=2).sum(axis=0)
        self._legend.setPos(corners[int(np.argmin(counts))])

    def nearest_point(self, scene_pos, *, radius: float = 6) -> int | None:
        """Return the nearest drawn centre within a screen-space pixel radius."""
        if self._plot_item is None or not len(self._point_xy):
            return None
        vb = self._plot_item.vb
        if not vb.sceneBoundingRect().contains(scene_pos):
            return None
        pos = vb.mapSceneToView(scene_pos)
        scale = np.abs(vb.viewPixelSize())
        if not np.all(np.isfinite(scale)) or np.any(scale <= 0):
            return None
        delta = (self._point_xy - [pos.x(), pos.y()]) / scale
        distances = np.einsum("ij,ij->i", delta, delta)
        index = int(np.argmin(distances))
        return index if distances[index] <= radius * radius else None

    @staticmethod
    def _has_value(value):
        if isinstance(value, (int, float, np.number)):
            return bool(np.isfinite(value))
        return value is not None and str(value).strip() not in {"", "nan", "None", "<NA>"}

    def tooltip_text(self, index: int) -> str:
        """Build a plain-text tooltip for one drawn spot or corrected sweep."""
        row = self._point_rows[index].copy()
        name = self._points[index][0]
        if self._kind == "spot":
            row.update(self._metadata_by_spot.get(name, {}))
        lines = [name] if name else []
        lines.append("Shown: yes" + (" · Excluded from calculations" if name in self.excluded_spots else ""))

        def add(label, value, suffix=""):
            if self._has_value(value):
                lines.append(f"{label}: {value}{suffix}")

        def measured(label, column, suffix):
            error_column = self.uncertainty_column(pd.DataFrame(columns=list(row)), column,
                                                  self._include_calibration_uncertainty)
            text = format_value_with_uncertainty(row.get(column), row.get(error_column))
            add(label, text, suffix)

        if self._kind == "depth":
            time = row.get("signal_relative_time")
            if self._has_value(time):
                add("Sweep time", f"{float(time):.3g}", " s")
            for ratio in ("206Pb/238U", "207Pb/235U", "238U/206Pb", "207Pb/206Pb", "208Pb/232Th"):
                measured(ratio, f"{ratio}_fractionation_corrected", "")
            return "\n".join(lines)
        add("Sample", row.get("sample"))
        grain = row.get("grain")
        if self._has_value(grain):
            add("Grain", grain)
        else:
            number = row.get("spot_number")
            match = re.search(r"(\d+)$", name)
            add("Spot number", number if self._has_value(number) else match.group(1) if match else None)
        preferred = format_value_with_uncertainty(
            row.get("preferred_date"), row.get(self.uncertainty_column(
                pd.DataFrame(columns=list(row)), "preferred_date", self._include_calibration_uncertainty)))
        details = []
        method = row.get("preferred_date_method")
        if self._has_value(method):
            details.append(str(method))
        passed = row.get("preferred_date_pass")
        if self._has_value(passed):
            details.append("pass" if passed is True or str(passed).lower() == "true" else "fail")
        add("Preferred date", preferred, " Ma" + (f" ({', '.join(details)})" if details else ""))
        for ratio in ("206Pb/238U", "207Pb/235U", "207Pb/206Pb"):
            measured(f"{ratio} date", f"{ratio}_age", " Ma")
        for key, label, spec, suffix in (("disc%", "Discordance", ".1f", "%"),
                                         ("U", "U", ".3g", " ug/g"),
                                         ("Th", "Th", ".3g", " ug/g"),
                                         ("Th/U", "Th/U", ".3g", "")):
            value = row.get(key)
            if self._has_value(value):
                add(label, format(float(value), spec), suffix)
        add("Automatic flags", row.get("automatic_flags"))
        add("Review flag", row.get("review_flag"))
        add("Included in review", "yes" if self._include_flags.get(name, True) else "no")
        return "\n".join(lines)

    @QtCore.Slot(object)
    def _on_mouse_moved(self, scene_pos):
        if self._plot_item is not None and self._plot_item.vb._selection_drag_modifiers is not None:
            return
        self._set_hover(self.nearest_point(scene_pos))

    def _set_hover(self, index):
        if index == self._hover_index:
            return
        self._hover_index = index
        if index is None:
            self._hover_ring.setData([], [])
            self._hover_text.hide()
            if self._kind == "spot":
                self.spotHovered.emit("")
            return
        name, x, y, _color = self._points[index]
        self._hover_ring.setData([x], [y])
        self._hover_text.setHtml('<div style="color:' + self._theme.axis_text +
                                 '; padding:3px; font-size:11px">' +
                                 escape("\n".join(line for line in self.tooltip_text(index).splitlines()
                                                   if not line.startswith("Included in review:"))).replace("\n", "<br>") + '</div>')
        self._hover_text.show()
        self._position_hover()
        if self._kind == "spot":
            self.spotHovered.emit(name)

    def _position_hover(self):
        _name, x, y, _color = self._points[self._hover_index]
        scene_pos = self._plot_item.vb.mapViewToScene(QtCore.QPointF(x, y))
        self._place_text(self._hover_text, scene_pos + QtCore.QPointF(12, 12))

    def leaveEvent(self, event):
        """Clear the hover highlight when the pointer leaves the canvas."""
        if self._hover_ring is not None:
            self._set_hover(None)
        super().leaveEvent(event)

    def hideEvent(self, event):
        """Stop deferred scene edits and clear hover while the canvas is hidden."""
        self._label_timer.stop()
        if not self.closed and self._hover_index is not None:
            self._set_hover(None)
        super().hideEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        self._schedule_labels()

    def _initial_range(self, concordia_x: np.ndarray, concordia_y: np.ndarray):
        """Frame centres and nearby concordia, with bounded error margins."""
        if not len(self._point_xy):
            return [[0, 1], [0, 1]]
        x_values, y_values = self._point_xy.T
        x_errors, y_errors = self._visible_errors.T
        finite_xe = np.where(np.isfinite(x_errors), np.abs(x_errors), 0.0)
        finite_ye = np.where(np.isfinite(y_errors), np.abs(y_errors), 0.0)
        x_low = float(np.min(x_values))
        x_high = float(np.max(x_values))
        y_low = float(np.min(y_values))
        y_high = float(np.max(y_values))

        x_scale = max(x_high - x_low, abs(np.nanmean(x_values)) * 0.15, 1e-6)
        y_scale = max(y_high - y_low, abs(np.nanmean(y_values)) * 0.15, 1e-6)
        center_x = float(np.nanmean(x_values))
        center_y = float(np.nanmean(y_values))
        distances = (
            ((concordia_x - center_x) / x_scale) ** 2
            + ((concordia_y - center_y) / y_scale) ** 2
        )
        nearest = int(np.nanargmin(distances))
        x_low = min(x_low, float(concordia_x[nearest]))
        x_high = max(x_high, float(concordia_x[nearest]))
        y_low = min(y_low, float(concordia_y[nearest]))
        y_high = max(y_high, float(concordia_y[nearest]))
        # Errors may extend each side by 10% of the centre/curve span.
        # With 12% padding, the total margin stays within 24.4% of that span.
        x_margin = max(x_high - x_low, x_scale) * 0.10
        y_margin = max(y_high - y_low, y_scale) * 0.10
        x_low = max(x_low - x_margin, min(x_low, float(np.min(x_values - finite_xe))))
        x_high = min(x_high + x_margin, max(x_high, float(np.max(x_values + finite_xe))))
        y_low = max(y_low - y_margin, min(y_low, float(np.min(y_values - finite_ye))))
        y_high = min(y_high + y_margin, max(y_high, float(np.max(y_values + finite_ye))))
        x_padding = max((x_high - x_low) * 0.12, 1e-6)
        y_padding = max((y_high - y_low) * 0.12, 1e-6)
        return [
            [max(0.0, x_low - x_padding), x_high + x_padding],
            [max(0.0, y_low - y_padding), y_high + y_padding],
        ]


class ElidedLabel(QtWidgets.QLabel):
    """A one-line label that shortens its text with "…" instead of forcing
    its parent wider; the full text is the tooltip while it is shortened.

    Small screens (a 14-inch laptop) cannot give every header label its
    natural width, and a plain ``QLabel`` would either widen the window or
    be cut off mid-character.
    """

    def __init__(self, text: str = "", parent: QtWidgets.QWidget | None = None, *,
                 elide_mode=QtCore.Qt.TextElideMode.ElideRight) -> None:
        super().__init__(parent)
        self._elide_mode = elide_mode
        self._full_text = ""
        self._own_tooltip = ""
        self.setWordWrap(False)
        self.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored,
            QtWidgets.QSizePolicy.Policy.Preferred,
        )
        self.setText(text)

    def setText(self, text: str) -> None:  # noqa: N802 - Qt API
        self._full_text = str(text)
        self._elide()

    def text(self) -> str:  # noqa: D401 - Qt API
        return self._full_text

    def setToolTip(self, tooltip: str) -> None:  # noqa: N802 - Qt API
        self._own_tooltip = tooltip
        super().setToolTip(tooltip)

    def sizeHint(self) -> QtCore.QSize:  # noqa: N802 - Qt API
        metrics = self.fontMetrics()
        margins = self.contentsMargins()
        return QtCore.QSize(
            metrics.horizontalAdvance(self._full_text) + margins.left() + margins.right() + 2,
            super().sizeHint().height(),
        )

    def minimumSizeHint(self) -> QtCore.QSize:  # noqa: N802 - Qt API
        metrics = self.fontMetrics()
        return QtCore.QSize(
            metrics.horizontalAdvance("…") + 4,
            super().minimumSizeHint().height(),
        )

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        self._elide()

    def changeEvent(self, event: QtCore.QEvent) -> None:  # noqa: N802 - Qt API
        super().changeEvent(event)
        if event.type() in (QtCore.QEvent.Type.FontChange, QtCore.QEvent.Type.StyleChange):
            self._elide()

    def _elide(self) -> None:
        margins = self.contentsMargins()
        width = max(0, self.width() - margins.left() - margins.right())
        shown = self.fontMetrics().elidedText(
            self._full_text, self._elide_mode, width
        )
        super().setText(shown)
        elided = shown != self._full_text
        super().setToolTip(self._full_text if elided and not self._own_tooltip else self._own_tooltip)


def scrolling_page(page: QtWidgets.QWidget) -> QtWidgets.QScrollArea:
    """Put a tab page in a frameless scroll area: it fills the tab when
    there is room and scrolls instead of imposing its minimum size."""
    scroll = QtWidgets.QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
    scroll.setWidget(page)
    return scroll


def elide_tab_titles(tabs: QtWidgets.QTabWidget) -> None:
    """Shorten tab titles with "…" on narrow panels instead of showing the
    tab bar's scroll arrows; each title stays readable as its tooltip."""
    tabs.setElideMode(QtCore.Qt.TextElideMode.ElideRight)
    tabs.setUsesScrollButtons(False)
    for index in range(tabs.count()):
        if not tabs.tabToolTip(index):
            tabs.setTabToolTip(index, tabs.tabText(index))


class DetectorCalibrationPanel(NeumorphicFrame):
    """Preview overlap fits and request re-import with explicit detector settings."""

    apply_requested = QtCore.Signal(dict)

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("DetectorCalibrationPanel")
        self._session = None
        self._preview_key = None
        self._preview_qtegra = None
        self._preview_task = None
        self._preview_worker = None
        self._preview_generation = 0
        self._preview_pending = False
        self._preview_requested_key = None
        lifetime = self._preview_lifetime = [None]
        self.destroyed.connect(lambda: lifetime[0].cancel() if lifetime[0] is not None else None)
        self._constant = None
        self._drift = None
        self._options = {}
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(8, 12, 8, 12)
        layout.setSpacing(6)
        title = ElidedLabel("Detector cross-calibration")
        title.setObjectName("SectionTitle")
        layout.addWidget(title)
        self.reason_label = ElidedLabel()
        layout.addWidget(self.reason_label)

        form = QtWidgets.QFormLayout()
        form.setSpacing(4)
        form.setFormAlignment(QtCore.Qt.AlignmentFlag.AlignTop)
        self.mode_combo = StyledComboBox()
        for label, value in (("Qtegra factor", "qtegra"),
                             ("Session constant", "constant"), ("Time drift", "drift")):
            self.mode_combo.addItem(label, value)
        self.basis_combo = StyledComboBox()
        self.basis_combo.addItem("All acquisitions", "all")
        self.basis_combo.addItem("Primary standard", "primary_standard")
        self.channel_combo = StyledComboBox()
        self.channel_combo.setToolTip("Channel shown in the plot; Apply calibrates all fitted channels.")
        for combo in (self.mode_combo, self.basis_combo, self.channel_combo):
            combo.setMinimumContentsLength(6)
            combo.setStyleSheet(
                "QComboBox { min-height: 18px; padding: 4px 26px 4px 7px; border-width: 1px; }"
            )
            combo.setSizeAdjustPolicy(
                QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
            )
        form.addRow("Mode", self.mode_combo)
        form.addRow("Basis", self.basis_combo)
        form.addRow("Plot channel", self.channel_combo)
        layout.addLayout(form)
        self.apply_button = QtWidgets.QPushButton("Apply")
        self.apply_button.setToolTip("Re-import detector signals and keep reviewed selection windows.")
        self.apply_button.clicked.connect(lambda: self.apply_requested.emit(self.settings()))
        layout.addWidget(self.apply_button)
        self.plot = RoundedPlotWidget()
        self.plot.setMinimumSize(0, 220)
        self.plot.setMaximumHeight(220)
        self.plot.setLabel("bottom", "Session time", units="min")
        self.plot.setLabel("left", "Factor")
        self.plot.setToolTip("Points: acquisition slopes; curve: smoothed drift; solid: session constant; dashed: Qtegra.")
        layout.addWidget(self.plot)
        self.plot_caption = QtWidgets.QLabel(
            "points: per-acquisition slope · line: smoothed drift · "
            "solid: session constant · dashed: Qtegra"
        )
        self.plot_caption.setObjectName("SecondaryText")
        self.plot_caption.setStyleSheet("font-size: 10px;")
        self.plot_caption.setWordWrap(True)
        layout.addWidget(self.plot_caption)
        self.table = QtWidgets.QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Channel", "Qtegra", "Fitted ± SE", "Δ %"])
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setWordWrap(False)
        self.table.setStyleSheet(
            "QTableWidget { font-size: 11px; }"
            "QHeaderView::section { font-size: 10px; padding: 3px; }"
        )
        header_font = QtGui.QFont(self.table.font())
        header_font.setPixelSize(10)
        self.table.horizontalHeader().setFont(header_font)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(24)
        self.table.horizontalHeader().setMinimumHeight(1)
        self.table.setMinimumSize(0, 92)
        self.table.setMaximumHeight(112)
        self.table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table)
        layout.addStretch(1)
        self.basis_combo.currentIndexChanged.connect(self._refresh_preview)
        self.channel_combo.currentIndexChanged.connect(self._draw)
        self.mode_combo.currentIndexChanged.connect(self._update_apply_button)
        self.mode_combo.currentIndexChanged.connect(self._draw)
        self.set_session(None)

    def set_session(self, session: ReductionSession | None) -> None:
        """Show the retained raw session and its saved detector choices."""
        self._session = session
        options = {} if session is None else session.import_settings.get("detector_calibration", {})
        self._options = dict(options) if isinstance(options, dict) else {"mode": options}
        qtegra = None if session is None else session.qtegra
        capable = qtegra is not None and qtegra.has("analog_counter")
        self.setEnabled(capable)
        for combo in (self.mode_combo, self.basis_combo):
            combo.blockSignals(True)
        self.mode_combo.setCurrentIndex(max(0, self.mode_combo.findData(self._options.get("mode", "qtegra"))))
        self.basis_combo.setCurrentIndex(max(0, self.basis_combo.findData(self._options.get("on", "all"))))
        primary = "" if session is None else session.primary_68_standard
        self.basis_combo.setItemText(1, f"Primary standard ({primary})" if primary else "Primary standard")
        for combo in (self.mode_combo, self.basis_combo):
            combo.blockSignals(False)
        if capable:
            self._refresh_preview()
        else:
            self.cancel_preview()
            self._preview_key = None
            self._preview_qtegra = None
            self._constant = self._drift = None
            self.channel_combo.clear()
            self.table.setRowCount(0)
            self.plot.clear()
            self.reason_label.setText("Needs a Rich export: analog and counter readings")
            self.reason_label.show()
            self._update_apply_button()

    def settings(self) -> dict:
        """Return the reader's detector-calibration mapping for the pending choice."""
        options = dict(self._options)
        options.update(mode=self.mode_combo.currentData(), on=self.basis_combo.currentData())
        if options["on"] == "primary_standard":
            options["primary_standard"] = self._session.primary_68_standard
        else:
            options.pop("primary_standard", None)
        return options

    def _refresh_preview(self, *_args) -> None:
        if self._session is None or self._session.qtegra is None or not self.isEnabled():
            return
        options = self.settings()
        sep = self._session.import_settings.get("sep")
        if sep is None:
            from UPbRPy.io import resolve_session_manifest
            manifest = resolve_session_manifest(
                self._session.qtegra, self._session.import_settings.get("session_manifest"),
            )
            sep = manifest.sep if manifest is not None and manifest.sep else "_"
        fit_options = dict(
            on=options["on"], primary_standard=options.get("primary_standard"),
            window=options.get("window", (1e5, 2.4e6)),
            smoothing_s=options.get("smoothing_s", 1800.0), sep=sep,
        )
        # Retain the cached/pending input so its id cannot be reused by a
        # different session while the preview key is still valid.
        self._preview_qtegra = self._session.qtegra
        key = (id(self._preview_qtegra), repr(fit_options))
        if self._preview_pending and key == self._preview_requested_key:
            return
        if key != self._preview_key:
            previous = self.channel_combo.currentText()
            self.cancel_preview()
            self._preview_requested_key = key
            generation = self._preview_generation
            if not stage_process_enabled():
                # Preserve the synchronous display path in explicit thread
                # mode: no transient widget/stylesheet changes while fitting.
                try:
                    result = calibration_preview(self._session.qtegra, fit_options)
                except Exception as exc:
                    self._reject_preview(generation, str(exc))
                else:
                    self._accept_preview(generation, key, previous, result)
                return
            self._constant = self._drift = None
            self.channel_combo.setEnabled(False)
            self.table.setRowCount(0)
            self.plot.clear()
            self._preview_pending = True
            self.reason_label.setText("Computing detector calibration…")
            self.reason_label.show()
            self._update_apply_button()
            task = self._preview_task = self._preview_lifetime[0] = StageTask()
            task.prepare_preview(self._session.qtegra, fit_options)
            qtegra = self._session.qtegra
            worker = self._preview_worker = FunctionWorker(
                lambda: task.run(lambda: calibration_preview(qtegra, fit_options)))
            worker.signals.preview_context = (generation, key, previous)
            worker.signals.succeeded.connect(self._preview_succeeded)
            worker.signals.failed.connect(self._preview_failed)
            QtCore.QThreadPool.globalInstance().start(worker)
            return
        self._fill_preview()

    def cancel_preview(self):
        """Discard stale results and terminate this panel's in-flight child."""
        self._preview_generation += 1
        self._preview_pending = False
        if self._preview_task is not None:
            self._preview_task.cancel()
            self._preview_task = None
        self._preview_lifetime[0] = None

    @QtCore.Slot(object)
    def _preview_succeeded(self, result):
        self._accept_preview(*self.sender().preview_context, result)

    @QtCore.Slot(str, str)
    def _preview_failed(self, message, _details):
        self._reject_preview(self.sender().preview_context[0], message)

    def _accept_preview(self, generation, key, previous, result):
        if generation != self._preview_generation:
            return
        self._preview_pending = False
        self._preview_key = key
        self._constant, self._drift = result
        self._preview_task = self._preview_lifetime[0] = None
        self._fill_preview(previous)

    def _reject_preview(self, generation, message):
        if generation != self._preview_generation:
            return
        self._preview_pending = False
        self._preview_task = self._preview_lifetime[0] = None
        self._constant = self._drift = None
        self.table.setRowCount(0)
        self.plot.clear()
        self.channel_combo.clear()
        self.channel_combo.setEnabled(True)
        self.reason_label.setText(message)
        self.reason_label.show()
        self._update_apply_button()

    def _fill_preview(self, previous=None):
        self.channel_combo.setEnabled(True)
        if previous is None:
            previous = self.channel_combo.currentText()
        self.channel_combo.blockSignals(True)
        self.channel_combo.clear()
        self.channel_combo.addItems(list(self._constant.channels))
        target = previous if previous in self._constant.channels else "238U"
        self.channel_combo.setCurrentIndex(max(0, self.channel_combo.findText(target)))
        self.channel_combo.blockSignals(False)
        self.reason_label.setText("" if self._constant.channels else "No overlap points for this basis.")
        self.reason_label.setVisible(not self._constant.channels)
        self._update_apply_button()
        self._draw()

    def _update_apply_button(self, *_args) -> None:
        self.apply_button.setEnabled(
            self.isEnabled() and not self._preview_pending and (self.mode_combo.currentData() == "qtegra"
                                  or bool(self._constant and self._constant.channels))
        )

    def apply_theme(self, theme: ThemeSpec) -> None:
        """Use the Studio plot palette for all detector diagnostics."""
        self.plot.setBackground(theme.plot_background)
        for name in ("left", "bottom"):
            axis = self.plot.getAxis(name)
            axis.setPen(pg.mkPen(theme.axis_line))
            axis.setTextPen(pg.mkPen(theme.axis_text))
        self._draw()

    def _draw(self, *_args) -> None:
        self.plot.clear()
        if self._constant is None:
            return
        theme = active_theme()
        table_fits = self._drift if self.mode_combo.currentData() == "drift" else self._constant
        self.table.setRowCount(len(table_fits.channels))
        for row, (name, fit) in enumerate(table_fits.channels.items()):
            difference = "—" if not fit.qtegra_factor else f"{100 * (fit.factor / fit.qtegra_factor - 1):+.1f}"
            factor = f"{fit.factor:,.0f}" if abs(fit.factor) >= 1000 else f"{fit.factor:.4g}"
            error = f"{fit.factor_se:,.0f}" if abs(fit.factor) >= 1000 else f"{fit.factor_se:.2g}"
            qtegra = ("—" if fit.qtegra_factor is None else
                      f"{fit.qtegra_factor:,.0f}" if abs(fit.qtegra_factor) >= 1000 else
                      f"{fit.qtegra_factor:.4g}")
            values = (name, qtegra, f"{factor} ± {error}", difference)
            for column, value in enumerate(values):
                self.table.setItem(row, column, QtWidgets.QTableWidgetItem(value))
            if name == self.channel_combo.currentText():
                self.table.selectRow(row)
        name = self.channel_combo.currentText()
        if name not in self._constant.channels:
            return
        constant = self._constant.channels[name]
        drift = self._drift.channels[name]
        self.plot.addItem(pg.InfiniteLine(pos=constant.factor, angle=0,
                                         pen=pg.mkPen(theme.muted, width=1)))
        if constant.qtegra_factor is not None:
            self.plot.addItem(pg.InfiniteLine(pos=constant.qtegra_factor, angle=0,
                pen=pg.mkPen(theme.muted, width=1, style=QtCore.Qt.PenStyle.DashLine)))
        if drift.times_s is not None:
            point_color = QtGui.QColor(theme.accent)
            point_color.setAlpha(90)
            scatter = pg.ScatterPlotItem(
                x=drift.times_s / 60, y=drift.raw_factors,
                size=6, brush=point_color, pen=None, hoverable=True, hoverSize=10,
                data=drift.acquisition_labels,
                tip=lambda x, y, spot: f"{spot}\nSession time: {x:.2f} min\nFactor: {y:.5g}",
            )
            scatter.setZValue(3)
            self.plot.addItem(scatter)
            self.plot.plot(drift.times_s / 60, drift.factors,
                           pen=pg.mkPen(theme.accent, width=3)).setZValue(2)


class _ReviewSummary(QtWidgets.QToolButton):
    """Give tab titles priority, with the complete summary in a popup."""

    def __init__(self, text):
        super().__init__()
        self._summary_text = text
        self._compact = False
        self.setStyleSheet("QToolButton { padding: 2px; min-width: 0px; min-height: 0px; } "
                           "QToolButton::menu-indicator { image: none; width: 0px; }")
        self.setPopupMode(QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QtWidgets.QMenu(self)
        self._details = QtWidgets.QLabel()
        self._details.setWordWrap(True)
        self._details.setFixedWidth(360)
        self._details.setMargin(10)
        action = QtWidgets.QWidgetAction(menu)
        action.setDefaultWidget(self._details)
        menu.addAction(action)
        self.setMenu(menu)
        self.setText(text)

    def text(self):
        return self._summary_text

    def setText(self, text):
        self._summary_text = str(text)
        self.setToolTip(self._summary_text)
        self._details.setText(self._summary_text)
        self._show_text()

    def _show_text(self):
        shown = "ⓘ" if self._compact else self.fontMetrics().elidedText(
            self._summary_text, QtCore.Qt.TextElideMode.ElideRight, 150)
        super().setText(shown)
        self.setFixedWidth(26 if self._compact else min(160, self.fontMetrics().horizontalAdvance(shown) + 8))

    def set_compact(self, compact):
        if self._compact != compact:
            self._compact = compact
            self._show_text()


class _ReviewTabs(QtWidgets.QTabWidget):
    """Accept table handles and reserve the full titles before the summary."""

    def setCurrentWidget(self, widget):
        """Select the tab containing a review view or page."""
        while widget is not None and self.indexOf(widget) < 0:
            widget = widget.parentWidget()
        if widget is not None:
            super().setCurrentWidget(widget)

    def resizeEvent(self, event):
        summary = self.cornerWidget(QtCore.Qt.Corner.TopRightCorner)
        if summary is not None:
            titles = sum(self.tabBar().tabSizeHint(i).width() for i in range(self.count()))
            summary.set_compact(self.width() < titles + 168)
        super().resizeEvent(event)


class FlowLayout(QtWidgets.QLayout):
    """Lay out review chips in rows, constraining each item to the row width."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._items = []
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(4)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):
        return QtCore.Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._arrange(QtCore.QRect(0, 0, width, 0), measure=True)

    def minimumSize(self):
        return QtCore.QSize(0, 0)

    def sizeHint(self):
        return QtCore.QSize(200, self.heightForWidth(200))

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._arrange(rect)

    def _arrange(self, rect, *, measure=False):
        x, y, row_height = rect.x(), rect.y(), 0
        width = max(1, rect.width())
        for item in self._items:
            chip = item.widget()
            if chip.isHidden():
                continue
            item_width = min(width, item.sizeHint().width())
            item_height = chip.height_for_width(item_width)
            if row_height and x + item_width > rect.x() + width:
                x, y, row_height = rect.x(), y + row_height + self.spacing(), 0
            if not measure:
                item.setGeometry(QtCore.QRect(x, y, item_width, item_height))
            x += item_width + self.spacing()
            row_height = max(row_height, item_height)
        return y - rect.y() + row_height


class _SampleChip(QtWidgets.QAbstractButton):
    """A sample swatch and count with a full, partial or empty inclusion border."""

    def __init__(self, sample, count, color, parent=None):
        super().__init__(parent)
        self.sample_color = QtGui.QColor(color)
        self.setText(f"{sample} {count}")
        self.setAccessibleName(self.text())
        option = "Option" if sys.platform == "darwin" else "Alt"
        self.setToolTip(f"{sample}: {count} spots\nClick: show or hide · {option}-click: show only · Shift-click: add range")
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.setProperty("inclusionState", "inactive")
        font = self.font()
        font.setPixelSize(11)
        self.setFont(font)
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Preferred, QtWidgets.QSizePolicy.Policy.Preferred)

    def keyPressEvent(self, event):
        if event.key() in (QtCore.Qt.Key.Key_Return, QtCore.Qt.Key.Key_Enter):
            self.click()
            event.accept()
        else:
            super().keyPressEvent(event)

    def sizeHint(self):
        # Leave one pixel for Qt's fractional glyph-advance rounding.
        return QtCore.QSize(self.fontMetrics().horizontalAdvance(self.text()) + 25,
                            self.height_for_width(10000))

    def minimumSizeHint(self):
        return QtCore.QSize(0, self.sizeHint().height())

    def height_for_width(self, width):
        return max(22, self.fontMetrics().height() + 6)

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        state = self.property("inclusionState")
        color = self.sample_color
        background = self.palette().color(QtGui.QPalette.ColorRole.Button)
        painter.setBrush(background)
        border = color if state != "inactive" else self.palette().color(QtGui.QPalette.ColorRole.Mid)
        pen = QtGui.QPen(border, 2 if state == "active" or self.hasFocus() else 1)
        if state == "partial":
            pen.setStyle(QtCore.Qt.PenStyle.DashLine)
        painter.setPen(pen)
        rect = QtCore.QRectF(self.rect()).adjusted(1, 1, -1, -1)
        painter.drawRoundedRect(rect, 7, 7)
        if state != "inactive" or self.isDown():
            tint = QtGui.QColor(color)
            tint.setAlpha(28 if state == "active" else 12)
            painter.setBrush(tint)
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.drawRoundedRect(rect, 7, 7)
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(QtCore.QRectF(6, (self.height() - 8) / 2, 8, 8))
        painter.setPen(self.palette().color(QtGui.QPalette.ColorRole.ButtonText))
        painter.drawText(self.rect().adjusted(18, 3, -6, -3),
                         QtCore.Qt.AlignmentFlag.AlignVCenter,
                         self.fontMetrics().elidedText(self.text(), QtCore.Qt.TextElideMode.ElideRight,
                                                       max(1, self.width() - 24)))


class _SampleChipArea(QtWidgets.QScrollArea):
    """Wrap chips, scrolling at the height allowed by the containing popup."""

    def __init__(self):
        super().__init__()
        self.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(0)
        content = QtWidgets.QWidget()
        self.flow = FlowLayout(content)
        self.setWidget(content)
        self.chips = {}
        self.viewport().installEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() == QtCore.QEvent.Type.Resize:
            self.reflow()
        return super().eventFilter(watched, event)

    def reflow(self):
        height = self.flow.heightForWidth(self.viewport().width())
        self.widget().setMinimumHeight(height)
        row_height = max((chip.sizeHint().height() for chip in self.chips.values()
                          if not chip.isHidden()), default=22)
        limit = getattr(self, "popup_height_limit", 3 * row_height + 2 * self.flow.spacing())
        self.setFixedHeight(min(height, limit))
        self.flow.invalidate()


def _spot_number(row: dict, column: str) -> float:
    try:
        value = float(row.get(column, np.nan))
    except (TypeError, ValueError):
        return np.nan
    return value


class SpotInfoCard(QtWidgets.QFrame):
    """Metadata, dates and ratios of the spot selected on the concordia.

    :meth:`show_spot` takes the spot's final-results row and its spot-mean
    row; values are shown as stored there, rounded to their uncertainty.
    """

    showSignalRequested = QtCore.Signal(str)
    excludeToggled = QtCore.Signal(str, bool)
    expansionChanged = QtCore.Signal(bool)

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("SpotInfoCard")
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self._name = ""
        self._excluded = False
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(6, 4, 6, 4)
        layout.setSpacing(1)
        header_row = QtWidgets.QHBoxLayout()
        header_row.setSpacing(2)
        self.header = ElidedLabel()
        header_row.addWidget(self.header, 1)
        layout.addLayout(header_row)
        self.close_button = QtWidgets.QToolButton()
        self.close_button.setText("×")
        self.close_button.setFixedSize(22, 22)
        self.close_button.setStyleSheet("padding: 0px; min-width: 0px; min-height: 0px;")
        self.close_button.setToolTip("Hide this card until the selection changes")
        self.setAutoFillBackground(True)
        self.body = QtWidgets.QLabel()
        self.body.setObjectName("SpotInfoBody")
        self.body.setWordWrap(True)
        self.body.setTextFormat(QtCore.Qt.TextFormat.RichText)
        self.body.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.body.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop | QtCore.Qt.AlignmentFlag.AlignLeft)
        self.scroll = QtWidgets.QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setWidget(self.body)
        self.scroll.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.body.setFocusPolicy(QtCore.Qt.FocusPolicy.ClickFocus)
        self.scroll.setMinimumHeight(24)
        self.compact_body = QtWidgets.QLabel()
        self.compact_body.setTextFormat(QtCore.Qt.TextFormat.RichText)
        layout.addWidget(self.compact_body)
        layout.addWidget(self.scroll, 1)
        self.show_signal_button = QtWidgets.QToolButton()
        self.show_signal_button.setText("Show signal")
        self.show_signal_button.setToolTip("Show this spot's time-resolved signal and windows")
        self.show_signal_button.clicked.connect(lambda: self.showSignalRequested.emit(self._name))
        self.exclude_button = QtWidgets.QToolButton()
        self.exclude_button.setToolTip("Hide this spot from calculations or unhide it (H; E also works)")
        self.exclude_button.clicked.connect(lambda: self.excludeToggled.emit(self._name, not self._excluded))
        self.show_signal_button.setIcon(self.style().standardIcon(QtWidgets.QStyle.StandardPixmap.SP_MediaPlay))
        for button in (self.show_signal_button, self.exclude_button, self.close_button):
            button.setFixedSize(18, 18)
            button.setIconSize(QtCore.QSize(12, 12))
            button.setToolButtonStyle(QtCore.Qt.ToolButtonStyle.ToolButtonIconOnly)
            button.setStyleSheet("padding: 0px; min-width: 0px; min-height: 0px;")
            header_row.addWidget(button)
        self.more_button = QtWidgets.QToolButton()
        self.more_button.setText("More ▸")
        self.more_button.setCheckable(True)
        self.more_button.setStyleSheet("padding: 0px; min-width: 0px; min-height: 0px;")
        self.more_button.toggled.connect(self.set_expanded)
        for button in (self.show_signal_button, self.exclude_button, self.close_button, self.more_button):
            button.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        layout.addWidget(self.more_button, 0, QtCore.Qt.AlignmentFlag.AlignLeft)
        self.set_expanded(False)
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Preferred, QtWidgets.QSizePolicy.Policy.Ignored)
        self.hide()

    def set_expanded(self, expanded: bool) -> None:
        """Show the full stored table or only the three dates."""
        with QtCore.QSignalBlocker(self.more_button):
            self.more_button.setChecked(expanded)
        self.more_button.setText("Less ▾" if expanded else "More ▸")
        self.scroll.setVisible(expanded)
        self.compact_body.setVisible(not expanded)
        self.expansionChanged.emit(expanded)

    def spot_name(self) -> str:
        return self._name

    def show_names(self, names: list[str]) -> None:
        """Several spots: their count and names, without per-spot values."""
        self._name = ""
        shown = ", ".join(names[:12]) + (f", … ({len(names) - 12} more)" if len(names) > 12 else "")
        self.body.setText(f"<b>{len(names)} spots selected</b><br>{shown}")
        self.show_signal_button.setEnabled(False)
        self.exclude_button.setEnabled(False)
        self.exclude_button.setText("Hide")
        self.show()

    def show_spot(self, name: str, final_row: dict, spot_row: dict, *, excluded: bool,
                  acquisition: tuple[int, str] | None = None, transition_ma: float = 1000.0,
                  calibration: bool = True, tims_marks=()) -> None:
        """Show one spot. ``final_row`` and ``spot_row`` may be empty dicts."""
        self._name, self._excluded = name, bool(excluded)
        row = {**spot_row, **final_row}
        branch = "with_calibration" if calibration else "no_calibration"

        def value(column, error_columns):
            number = _spot_number(row, column)
            if not np.isfinite(number):
                return ""
            error = next((e for e in (_spot_number(row, c) for c in error_columns) if np.isfinite(e)), np.nan)
            return format_value_with_uncertainty(number, error)

        def line(label, text, unit=""):
            return f"<tr><td style='padding-right:8px'>{label}</td><td>{text}{unit}</td></tr>" if text else ""

        sample = html.escape(str(row.get("sample", "")))
        header = f"<b>{html.escape(name)}</b><br>{sample}"
        if acquisition is not None:
            header += f" · #{acquisition[0]}" + (f" · {html.escape(acquisition[1])}" if acquisition[1] else "")
        self.header.setText(name + (f" · #{acquisition[0]}" if acquisition else ""))
        self.header.setToolTip(header.replace("<br>", "\n"))
        compact = []
        for system in ("206Pb/238U", "207Pb/235U", "207Pb/206Pb"):
            base = system + "_age"
            compact.append(line(system.replace("Pb", "").replace("U", ""),
                                value(base, [f"{base}_2e_{branch}", f"{base}_2e"]) or "—", " Ma (2σ)"))
        self.compact_body.setText("<table cellspacing='0' cellpadding='0'>" + "".join(compact) + "</table>")
        self.compact_body.setToolTip("Dates ± 2σ in Ma")
        preferred = value("preferred_date", ["preferred_date_2e"])
        method = html.escape(str(row.get("preferred_date_method", "")))
        rows = [line("<b>Preferred</b>", f"<b>{preferred}</b>", " Ma (2σ)" if preferred else "")]
        if method:
            rows.append(line("Method", method + "*"))
        for label, base in (("206Pb/238U date", "206Pb/238U_age"), ("207Pb/235U date", "207Pb/235U_age"),
                            ("207Pb/206Pb date", "207Pb/206Pb_age"), ("207Pb-corr. date", "207Pb_corrected_age"),
                            ("208Pb-corr. date", "208Pb_corrected_age")):
            rows.append(line(label, value(base, [f"{base}_2e_{branch}", f"{base}_2e"]), " Ma"))
        disc = _spot_number(row, "disc%")
        if np.isfinite(disc):
            rows.append(line("Discordance", f"{disc:.1f}", " %"))
        for label, base in (("207Pb/235U", "207Pb/235U"), ("206Pb/238U", "206Pb/238U"),
                            ("238U/206Pb", "238U/206Pb"), ("207Pb/206Pb", "207Pb/206Pb")):
            rows.append(line(label, value(base, [f"{base}_2e_{branch}", f"{base}_2e"])))
        for label, column in (("ρ 7/35–6/38", f"err_corr_{branch}"), ("ρ T–W", f"tw_rho_{branch}")):
            number = _spot_number(row, column)
            if not np.isfinite(number):
                number = _spot_number(row, column.rsplit("_", 2)[0])
            if np.isfinite(number):
                rows.append(line(label, f"{number:.3f}"))
        uranium = _spot_number(row, "U")
        if np.isfinite(uranium):
            rows.append(line("U", value("U", ["U_95CI"]) or f"{uranium:.4g}", " µg/g"))
        th_u = _spot_number(row, "Th/U")
        if np.isfinite(th_u):
            rows.append(line("Th/U", f"{th_u:.3g}"))
        for label, column in (("f206 (207Pb)", "207Pb_common_fraction_206"), ("f206 (204Pb)", "204Pb_common_fraction_206")):
            number = _spot_number(row, column)
            if np.isfinite(number):
                rows.append(line(label, f"{number:.3g}"))
        for label, column in (("Grain", "grain_id"), ("Mount", "mount")):
            if str(row.get(column, "")).strip() not in {"", "nan", "None"}:
                rows.append(line(label, html.escape(str(row[column]))))
        flags = str(row.get("automatic_flags", "") or "").strip()
        rows.append(line("Flags", html.escape(flags) if flags and flags != "nan" else "none"))
        rows.append(line("State", "hidden from calculations" if excluded else "included"))
        footnote = (f"<br><span style='font-size:9pt'>* The method varies by spot: "
                    f"206Pb/238U below {transition_ma:g} Ma, 207Pb/206Pb above, unless a "
                    f"common-Pb correction is chosen.</span>") if method else ""
        from GUI.tims import tims_html

        tims_block = tims_html(tims_marks)
        if tims_marks:
            first = tims_marks[0]
            short = f"{first.badge} · {first.fraction.get('status', '')}"
            if len(tims_marks) > 1:
                short += f" (+{len(tims_marks) - 1})"
            self.compact_body.setText(self.compact_body.text() + "<br>TIMS: " + html.escape(short))
            self.compact_body.setToolTip("Dates ± 2σ in Ma" + tims_block)
        self.body.setText(f"{header}<table cellspacing='0' cellpadding='1'>{''.join(rows)}</table>{tims_block}{footnote}")
        self.show_signal_button.setEnabled(True)
        self.exclude_button.setEnabled(True)
        self.exclude_button.setText("Unhide" if excluded else "Hide")
        self.exclude_button.setIcon(self.style().standardIcon(
            QtWidgets.QStyle.StandardPixmap.SP_DialogApplyButton if excluded else
            QtWidgets.QStyle.StandardPixmap.SP_DialogCancelButton))
        self.exclude_button.setToolTip(
            (f"Unhide {name}" if excluded else f"Hide {name} from calculations") + " (H; E also works)")
        self.show()



# ── Final results table: key columns ──────────────────────────────────────
# Spot-mean columns shown in the Studio table next to the final results
# (display only; exports are built from the finalized results). Display
# name -> source column. Mass-204 concentrations and ratios come from the
# cached export display frame, prepared by the finalization worker.
RESULTS_DATE_COLUMNS = {
    "206Pb/238U_age": "206Pb/238U_age", "206Pb/238U_age_2e": "206Pb/238U_age_2e",
    "207Pb/235U_age": "207Pb/235U_age", "207Pb/235U_age_2e": "207Pb/235U_age_2e",
    "207Pb/206Pb_age": "207Pb/206Pb_age", "207Pb/206Pb_age_2e": "207Pb/206Pb_age_2e",
    "207Pb_corrected_age": "207Pb_corrected_age", "207Pb_corrected_age_2e": "207Pb_corrected_age_2e",
    "208Pb_corrected_age": "208Pb_corrected_age", "208Pb_corrected_age_2e": "208Pb_corrected_age_2e",
    "disc%": "disc%",
}
RESULTS_CONCENTRATION_COLUMNS = {
    "U (µg/g)": "U", "Th/U": "Th/U",
    "204Pb (µg/g)": "204Pb", "204Pb status": "204Pb_status",
    "206Pb/204Pb": "206Pb/204Pb", "206Pb/204Pb ±1s": "206Pb/204Pb_1s",
    "204Pb mean (cps)": "qc_204Pb_mean",
    "204Pb common fraction (f206)": "204Pb_common_fraction_206",
    "207Pb common fraction (f206)": "207Pb_common_fraction_206",
}
RESULTS_ADDED_COLUMNS = {**RESULTS_DATE_COLUMNS, **RESULTS_CONCENTRATION_COLUMNS}

# Jump-to chips in order: label, columns (the first present one is the
# target), and how strongly the columns are marked (2 strong, 1 quiet, 0 none).
RESULTS_KEY_GROUPS = (
    ("Preferred age", ("preferred_date", "preferred_date_2e", "preferred_date_method"), 2),
    ("206/238 date", ("206Pb/238U_age", "206Pb/238U_age_2e"), 1),
    ("207/235 date", ("207Pb/235U_age", "207Pb/235U_age_2e"), 1),
    ("207/206 date", ("207Pb/206Pb_age", "207Pb/206Pb_age_2e"), 1),
    ("207-corrected age", ("207Pb_corrected_age", "207Pb_corrected_age_2e"), 1),
    ("208-corrected age", ("208Pb_corrected_age", "208Pb_corrected_age_2e"), 1),
    ("Discordance", ("disc%",), 1),
    ("U (µg/g)", ("U (µg/g)",), 1),
    ("Th/U", ("Th/U",), 1),
    ("204Pb", ("204Pb (µg/g)", "204Pb status", "206Pb/204Pb", "206Pb/204Pb ±1s",
               "204Pb mean (cps)", "204Pb common fraction (f206)", "207Pb common fraction (f206)"), 1),
    ("Ratios", ("206Pb/238U", "207Pb/206Pb", "208Pb/232Th", "207Pb/235U", "238U/206Pb"), 0),
    ("Flags", ("automatic_flags", "preferred_date_pass"), 0),
)
RESULTS_FROZEN_COLUMNS = ("sample", "spot_name", "TIMS")


def results_column_group(name: str) -> str:
    """The band label of a final-results column."""
    if name in RESULTS_FROZEN_COLUMNS:
        return "Spot"
    if name.startswith("preferred_date") or name in RESULTS_DATE_COLUMNS and not name.startswith(("207Pb_c", "208Pb_c")) and name != "disc%":
        return "Ages"
    if name.startswith(("207Pb_corrected", "208Pb_corrected")):
        return "Corrected ages"
    if name in RESULTS_CONCENTRATION_COLUMNS:
        return "Concentrations"
    if name in {"disc%", "automatic_flags"}:
        return "QC"
    if "/" in name or name.startswith(("err_corr", "tw_rho")):
        return "Ratios"
    return ""


def results_key_columns(frame: pd.DataFrame) -> set[str]:
    """Columns kept by "Key columns only"."""
    keep = set(RESULTS_FROZEN_COLUMNS)
    for _label, columns, _strength in RESULTS_KEY_GROUPS:
        keep.update(column for column in columns if column in frame)
    keep.update(column for column in frame.columns if results_column_group(column) == "Ratios"
                and not column.endswith("_no_calibration"))
    return keep & set(frame.columns)


def results_display_frame(
    final_frame: pd.DataFrame, spot_frame: pd.DataFrame,
    pb204_frame: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Final results with key spot-mean columns placed beside them.

    The final-results columns keep their order and values, except mass-204
    display quantities supplied by the export frame. Dates and the
    discordance follow the preferred-date columns; concentrations and
    common-Pb quantities follow the flags. Inputs are never modified.
    """
    if "spot_name" not in final_frame or "spot_name" not in spot_frame or final_frame.empty:
        return final_frame
    source = spot_frame.drop_duplicates("spot_name").set_index(spot_frame.drop_duplicates("spot_name")["spot_name"].astype(str))
    names = final_frame["spot_name"].astype(str)
    if pb204_frame is not None:
        exported = pb204_frame.drop_duplicates("spot_name").set_index("spot_name")
        exported.index = exported.index.astype(str)
        source = source.drop(columns=exported.columns, errors="ignore").join(exported, how="outer")
        # The export values take precedence over any legacy final ratio.
        final_frame = final_frame.drop(columns=[display for display, column in
            RESULTS_CONCENTRATION_COLUMNS.items() if column in exported], errors="ignore")

    def added(mapping):
        return {display: source[column].reindex(names).to_numpy() for display, column in mapping.items()
                if column in source and display not in final_frame}

    dates, concentrations = added(RESULTS_DATE_COLUMNS), added(RESULTS_CONCENTRATION_COLUMNS)
    if not dates and not concentrations:
        return final_frame
    columns = list(final_frame.columns)
    after_dates = max((columns.index(c) for c in ("preferred_date", "preferred_date_2e", "preferred_date_method",
                                                    "preferred_date_pass") if c in columns), default=len(columns) - 1)
    after_flags = columns.index("automatic_flags") if "automatic_flags" in columns else len(columns) - 1
    parts, start = [], 0
    for cut, extra in sorted(((after_dates, dates), (after_flags, concentrations)), key=lambda item: item[0]):
        parts.append(final_frame.iloc[:, start:cut + 1])
        parts.append(pd.DataFrame(extra, index=final_frame.index))
        start = cut + 1
    parts.append(final_frame.iloc[:, start:])
    return pd.concat(parts, axis=1)


class FrozenColumnsView(QtWidgets.QTableView):
    """Keeps a table's first columns (Include, sample, spot) visible while it scrolls.

    It shares the table's model and selection and sits over its left edge.
    """

    def __init__(self, table: QtWidgets.QTableView, frozen_names) -> None:
        super().__init__(table)
        self._table = table
        self._frozen_names = tuple(frozen_names)
        self.setObjectName("FrozenColumns")
        self.setModel(table.model())
        self.setSelectionModel(table.selectionModel())
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.verticalHeader().setVisible(False)
        self.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(table.verticalScrollMode())
        self.setSelectionBehavior(table.selectionBehavior())
        self.setSelectionMode(table.selectionMode())
        self.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setAlternatingRowColors(True)
        self.setWordWrap(False)
        self.setSortingEnabled(True)
        self.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.Fixed)
        theme = active_theme()
        self.setStyleSheet(
            f"QTableView#FrozenColumns {{ border: none; border-right: 1px solid {theme.input_border}; "
            f"background: {theme.surface}; }}")
        self.viewport().setAutoFillBackground(True)
        # One-way: the table owns the scroll position; wheel events over the
        # frozen columns are passed to it.
        table.verticalScrollBar().valueChanged.connect(self._follow_table_scroll)
        table.verticalScrollBar().rangeChanged.connect(lambda *_args: self._follow_table_scroll())
        self._refresh_timer = QtCore.QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.timeout.connect(self._refresh)
        table.horizontalHeader().sectionResized.connect(lambda *_: self._refresh_timer.start(0))
        table.horizontalHeader().sortIndicatorChanged.connect(
            lambda column, order: self.horizontalHeader().setSortIndicator(column, order))
        model = table.model()
        for signal in (model.modelReset, model.layoutChanged, model.columnsInserted, model.columnsRemoved):
            signal.connect(self._refresh)
        self.viewport().installEventFilter(self)
        self._refresh()

    def _follow_table_scroll(self, *_args) -> None:
        bar = self.verticalScrollBar()
        bar.setRange(self._table.verticalScrollBar().minimum(), self._table.verticalScrollBar().maximum())
        bar.setValue(self._table.verticalScrollBar().value())

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt API
        QtWidgets.QApplication.sendEvent(self._table.viewport(), event)

    def frozen_columns(self) -> list[int]:
        model = self._table.model()
        names = [model.headerData(column, QtCore.Qt.Orientation.Horizontal) for column in range(model.columnCount())]
        count = 0
        for index, name in enumerate(names):
            if index == 0 and name in {"Include", "Shown"} or name in self._frozen_names:
                count = index + 1
            else:
                break
        return list(range(count))

    def frozen_width(self) -> int:
        return sum(self._table.columnWidth(column) for column in self.frozen_columns()
                   if not self._table.isColumnHidden(column))

    def _refresh(self, *_args) -> None:
        frozen = set(self.frozen_columns())
        for column in range(self.model().columnCount()):
            self.setColumnHidden(column, column not in frozen or self._table.isColumnHidden(column))
            if column in frozen:
                self.setColumnWidth(column, self._table.columnWidth(column))
        self.setVisible(bool(frozen))
        self.update_geometry()

    def update_geometry(self) -> None:
        table = self._table
        frame = table.frameWidth()
        left = table.verticalHeader().width() if table.verticalHeader().isVisible() else 0
        self.setGeometry(frame + left, frame, self.frozen_width() + 1,
                         table.viewport().height() + table.horizontalHeader().height())
        self._follow_table_scroll()


class ColumnGroupBand(QtWidgets.QWidget):
    """A thin band naming the column groups above a table's header."""

    def __init__(self, table: QtWidgets.QTableView, frozen: FrozenColumnsView | None = None) -> None:
        super().__init__()
        self._table = table
        self._frozen = frozen
        self.setObjectName("ColumnGroupBand")
        self.setFixedHeight(self.fontMetrics().height() + 4)
        header = table.horizontalHeader()
        header.sectionResized.connect(self.update)
        header.geometriesChanged.connect(self.update)
        table.horizontalScrollBar().valueChanged.connect(self.update)
        table.model().modelReset.connect(self.update)

    def runs(self) -> list[tuple[str, int, int]]:
        """(group, first column, last column) for visible runs of one group."""
        model, out = self._table.model(), []
        for column in range(model.columnCount()):
            if self._table.isColumnHidden(column):
                continue
            name = str(model.headerData(column, QtCore.Qt.Orientation.Horizontal))
            group = "Spot" if name in {"Include", "Shown"} else results_column_group(name)
            if out and out[-1][0] == group:
                out[-1] = (group, out[-1][1], column)
            else:
                out.append((group, column, column))
        return out

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API
        painter = QtGui.QPainter(self)
        theme = active_theme()
        header = self._table.horizontalHeader()
        vertical = self._table.verticalHeader()
        offset = self._table.frameWidth() + (vertical.width() if vertical.isVisible() else 0)
        frozen = self._frozen.frozen_width() if self._frozen is not None and self._frozen.isVisible() else 0
        font = QtGui.QFont(self.font())
        font.setPointSizeF(max(8.0, font.pointSizeF() - 1.5))
        font.setWeight(QtGui.QFont.Weight.DemiBold)
        painter.setFont(font)
        for group, first, last in self.runs():
            if not group:
                continue
            frozen_run = self._frozen is not None and first in self._frozen.frozen_columns()
            left = header.sectionPosition(first) if frozen_run else header.sectionViewportPosition(first)
            right = (header.sectionPosition(last) + header.sectionSize(last) if frozen_run
                     else header.sectionViewportPosition(last) + header.sectionSize(last))
            if not frozen_run:
                left = max(left, frozen)
            if right <= left:
                continue
            rect = QtCore.QRect(offset + left + 2, 1, right - left - 4, self.height() - 2)
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(theme_color(theme.row_hover))
            painter.drawRoundedRect(rect, 4, 4)
            painter.setPen(theme_color(theme.muted))
            painter.drawText(rect.adjusted(6, 0, -4, 0),
                             int(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter),
                             painter.fontMetrics().elidedText(group, QtCore.Qt.TextElideMode.ElideRight,
                                                              max(0, rect.width() - 10)))
        painter.end()


class ResultsJumpBar(QtWidgets.QWidget):
    """Chips that scroll the final-results table to its key column groups.

    Chips whose columns are absent are not shown; chips that do not fit go to
    a More menu. "Key columns only" hides every other column.
    """

    jumpRequested = QtCore.Signal(str)
    keyOnlyToggled = QtCore.Signal(bool)

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("ResultsJumpBar")
        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        caption = QtWidgets.QLabel("Jump to")
        caption.setObjectName("SecondaryText")
        layout.addWidget(caption)
        self.chips: dict[str, QtWidgets.QToolButton] = {}
        for label, _columns, _strength in RESULTS_KEY_GROUPS:
            chip = QtWidgets.QToolButton()
            chip.setText(label)
            chip.setProperty("modeToggle", True)
            chip.setToolTip(f"Scroll to the {label} columns")
            chip.clicked.connect(lambda _checked=False, label=label: self.jumpRequested.emit(label))
            layout.addWidget(chip)
            self.chips[label] = chip
        self.more = QtWidgets.QToolButton()
        self.more.setText("More")
        self.more.setPopupMode(QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
        self.more.setMenu(QtWidgets.QMenu(self.more))
        layout.addWidget(self.more)
        layout.addStretch(1)
        self.key_only = QtWidgets.QToolButton()
        self.key_only.setText("Key columns only")
        self.key_only.setCheckable(True)
        self.key_only.setProperty("modeToggle", True)
        self.key_only.setToolTip("Show only the marked key columns; exports always contain every column")
        self.key_only.toggled.connect(self.keyOnlyToggled)
        layout.addWidget(self.key_only)
        self._available: list[str] = []

    def minimumSizeHint(self) -> QtCore.QSize:  # noqa: N802 - Qt API
        # Chips that do not fit go to More, so only the fixed parts count.
        return QtCore.QSize(self.more.sizeHint().width() + self.key_only.sizeHint().width() + 70,
                            super().minimumSizeHint().height())

    def sizeHint(self) -> QtCore.QSize:  # noqa: N802 - Qt API
        return self.minimumSizeHint()

    def set_available(self, labels) -> None:
        wanted = set(labels)
        self._available = [label for label, _c, _s in RESULTS_KEY_GROUPS if label in wanted]
        self._arrange()

    def visible_chips(self) -> list[str]:
        return [label for label, chip in self.chips.items() if chip.isVisibleTo(self)]

    def overflow(self) -> list[str]:
        return [action.text() for action in self.more.menu().actions()]

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        self._arrange()

    def _arrange(self) -> None:
        layout = self.layout()
        fixed = sum(layout.itemAt(i).widget().sizeHint().width() + layout.spacing()
                    for i in (0,) if layout.itemAt(i).widget() is not None)
        fixed += self.key_only.sizeHint().width() + self.more.sizeHint().width() + 3 * layout.spacing()
        room = self.width() - fixed
        menu = self.more.menu()
        menu.clear()
        used = 0
        for label, chip in self.chips.items():
            if label not in self._available:
                chip.hide()
                continue
            width = chip.sizeHint().width() + layout.spacing()
            if used + width <= room and not menu.actions():
                chip.show()
                used += width
            else:
                chip.hide()
                menu.addAction(label, lambda label=label: self.jumpRequested.emit(label))
        self.more.setVisible(bool(menu.actions()))


class _DeferredReviewModel(QtGui.QStandardItemModel):
    """Populate for explicit Python reads; Qt's layout queries stay cheap."""

    def rowCount(self, parent=None):
        # Qt supplies a QModelIndex, including for root layout queries. Keep
        # no-argument Python inspection of the source model working as before.
        if parent is None:
            self.parent().ensure_populated()
            parent = QtCore.QModelIndex()
        return super().rowCount(parent)

    def item(self, row, column=0):
        self.parent().ensure_populated()
        return super().item(row, column)


class _DeferredReviewTree(QtWidgets.QTreeView):
    """Populate on display or an explicit sort, leaving hidden trees empty."""

    populate = None

    def ensure_populated(self):
        if self.populate is not None:
            self.populate()

    def showEvent(self, event):
        self.ensure_populated()
        super().showEvent(event)

    def sortByColumn(self, column, order):
        self.ensure_populated()
        super().sortByColumn(column, order)


class _PopoverContent(QtWidgets.QWidget):
    """Make a QWidgetAction honour the content's requested minimum size."""

    def sizeHint(self):
        return super().sizeHint().expandedTo(QtCore.QSize(320, 340))

    def minimumSizeHint(self):
        return super().minimumSizeHint().expandedTo(QtCore.QSize(320, 340))


class _PopoverButton(QtWidgets.QToolButton):
    """A menu button whose checked state comes from its underlying control."""

    def nextCheckState(self):
        pass


class _SamplesPopup(QtWidgets.QFrame):
    """A persistent widget popup, independent of native menu item activation."""

    def __init__(self, button, content, area):
        super().__init__(button, QtCore.Qt.WindowType.Popup)
        self.button, self.content, self.area = button, content, area
        self.setObjectName("SamplesPopup")
        self.setFrameShape(QtWidgets.QFrame.Shape.StyledPanel)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.addWidget(content)

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        painter.fillRect(self.rect(), theme_color(active_theme().surface))
        painter.end()
        super().paintEvent(event)

    def popup(self, position):
        theme = active_theme()
        self.setStyleSheet(f"QFrame#SamplesPopup {{ background: {theme.surface}; "
                          f"border: 1px solid {theme.input_border}; border-radius: 8px; }}")
        window = self.button.window()
        bounds = QtCore.QRect(window.mapToGlobal(QtCore.QPoint()), window.size()).adjusted(4, 4, -4, -4)
        width = min(386, bounds.width())
        margins = self.content.layout().contentsMargins()
        inner_width = width - 12 - margins.left() - margins.right()
        # Measure after polishing, at the width the chips will actually get.
        self.content.ensurePolished()
        self.area.popup_height_limit = max(22, int(bounds.height() * .6) - 80)
        if window.width() < 760:
            # Small standalone viewers retain a compact three-row chooser.
            row_height = max((chip.sizeHint().height() for chip in self.area.chips.values()), default=22)
            self.area.popup_height_limit = min(self.area.popup_height_limit,
                                               3 * row_height + 2 * self.area.flow.spacing())
        self.area.resize(inner_width, self.area.height())
        self.area.reflow()
        self.content.layout().activate()
        height = self.content.layout().sizeHint().height() + 12
        self.resize(width, min(height, int(bounds.height() * .6)))
        self.move(max(bounds.left(), min(position.x(), bounds.right() - self.width() + 1)),
                  max(bounds.top(), min(position.y(), bounds.bottom() - self.height() + 1)))
        self.show()
        self.area.reflow()

    def keyPressEvent(self, event):
        if event.key() == QtCore.Qt.Key.Key_Escape:
            self.hide()
            event.accept()
        else:
            super().keyPressEvent(event)


class _SamplesButton(QtWidgets.QToolButton):
    def paintEvent(self, event):
        option = QtWidgets.QStyleOptionToolButton()
        self.initStyleOption(option)
        option.features |= QtWidgets.QStyleOptionToolButton.ToolButtonFeature.HasMenu
        painter = QtWidgets.QStylePainter(self)
        painter.drawComplexControl(QtWidgets.QStyle.ComplexControl.CC_ToolButton, option)

    def menu(self):
        return self.samples_popup

    def showMenu(self):
        self.samples_popup.popup(self.mapToGlobal(QtCore.QPoint(0, self.height())))


class _ConcordiaStatus(QtWidgets.QWidget):
    """Wrap dates and move the fit below when the complete row cannot fit."""

    def __init__(self, age, fit, details):
        super().__init__()
        self.setObjectName("ConcordiaStatus")
        self.age, self.fit = age, fit
        self._second_row = None
        self.grid = QtWidgets.QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(4)
        self.grid.setVerticalSpacing(0)
        self.grid.addWidget(details, 0, 3, QtCore.Qt.AlignmentFlag.AlignTop)
        self.grid.setColumnStretch(1, 1)
        self.reflow()

    def reflow(self):
        age_width = self.age.fontMetrics().horizontalAdvance(self.age.text())
        fit_width = self.fit.fontMetrics().horizontalAdvance(self.fit.text())
        fixed = self.grid.itemAtPosition(0, 3).widget().sizeHint().width() + 8
        second_row = age_width + fit_width + fixed > self.width()
        self.fit.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored if second_row else
                               QtWidgets.QSizePolicy.Policy.Preferred, QtWidgets.QSizePolicy.Policy.Preferred)
        self.fit.setMinimumWidth(0 if second_row else fit_width + 2)
        self.fit.setMaximumWidth(16777215 if second_row else fit_width + 2)
        if second_row != self._second_row:
            self._second_row = second_row
            self.grid.removeWidget(self.age)
            self.grid.removeWidget(self.fit)
            self.grid.addWidget(self.age, 0, 1, 1, 2 if second_row else 1)
            self.grid.addWidget(self.fit, 1 if second_row else 0, 1 if second_row else 2,
                                1, 2 if second_row else 1)
            self.fit.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
            self.updateGeometry()

    def resizeEvent(self, event):
        self.reflow()
        super().resizeEvent(event)


class _ConcordiaToolbar(QtWidgets.QWidget):
    """Move secondary control groups into menus when the row is too narrow."""

    def __init__(self):
        super().__init__()
        self.setObjectName("ConcordiaToolbar")
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Fixed)
        self.row = QtWidgets.QHBoxLayout(self)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setSpacing(2)
        self.entries = []
        self._order = []
        self.overflow = QtWidgets.QToolButton()
        self.overflow.setText("⋯")
        self.overflow.setFixedHeight(26)
        self.overflow.setToolTip("More plot controls")
        self.overflow.setPopupMode(QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
        self.menu = QtWidgets.QMenu(self.overflow)
        self.overflow.setMenu(self.menu)
        self._style_button(self.overflow)
        self.row.addWidget(self.overflow)
        self.overflow.hide()
        self._busy = False
        self._divider_width = 0

    @staticmethod
    def _style_button(button):
        button.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
        button.setProperty("hasToolbarMenu", button.menu() is not None)
        button.setStyleSheet(
            "QToolButton { padding: 2px 3px; min-width: 0px; min-height: 0px; } "
            "QToolButton[hasToolbarMenu=\"true\"] { padding-right: 14px; } "
            "QToolButton::menu-indicator { subcontrol-origin: padding; "
            "subcontrol-position: right center; right: 3px; width: 7px; }")

    def add_separator(self):
        line = QtWidgets.QFrame()
        line.setFrameShape(QtWidgets.QFrame.Shape.VLine)
        line.setFixedWidth(1)
        self.row.insertWidget(self.row.count()-1, line)
        self._order.append(line)
        self._divider_width += 1 + self.row.spacing()

    def add_control(self, widget, title, priority=0):
        if isinstance(widget, QtWidgets.QComboBox):
            widget.setStyleSheet("padding: 2px 6px; min-height: 0px;")
            widget.setFixedHeight(26)
        popup = self.menu.addMenu(title)
        content = QtWidgets.QWidget()
        box = QtWidgets.QVBoxLayout(content)
        box.setContentsMargins(6, 6, 6, 6)
        action = QtWidgets.QWidgetAction(popup)
        action.setDefaultWidget(content)
        popup.addAction(action)
        popup.menuAction().setVisible(False)
        for button in ([widget] if isinstance(widget, QtWidgets.QToolButton) else
                       widget.findChildren(QtWidgets.QToolButton)):
            self._style_button(button)
            button.setFixedHeight(26)
        self.row.insertWidget(self.row.count()-1, widget)
        self._order.append(widget)
        self.entries.append((widget, popup, content, priority))
        widget.installEventFilter(self)

    def add_stretch(self):
        self.row.insertStretch(self.row.count()-1, 1)
        self._order.append(None)

    def eventFilter(self, watched, event):
        if event.type() in (QtCore.QEvent.Type.Show, QtCore.QEvent.Type.Hide, QtCore.QEvent.Type.LayoutRequest):
            if not self._busy:
                QtCore.QTimer.singleShot(0, self, self.reflow)
        return super().eventFilter(watched, event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.reflow()

    def showEvent(self, event):
        super().showEvent(event)
        self.reflow()

    def minimumSizeHint(self):
        return QtCore.QSize(50, self.sizeHint().height())

    def reflow(self):
        if self._busy:
            return
        self._busy = True
        try:
            for w, menu, box, _ in self.entries:
                if w.property("toolbarAvailable") is False:
                    menu.menuAction().setVisible(False)
            active = [(w, menu, box, priority) for w, menu, box, priority in self.entries
                      if w.property("toolbarAvailable") is not False
                      and (not w.isHidden() or menu.menuAction().isVisible())]
            widths = {w: w.sizeHint().expandedTo(w.minimumSizeHint()).expandedTo(w.minimumSize())
                      .boundedTo(w.maximumSize()).width() + self.row.spacing() for w, *_ in active}
            total = sum(widths.values()) + self._divider_width - self.row.spacing()
            folded = set()
            if total > self.width():
                total += self.overflow.sizeHint().width() + self.row.spacing()
                for w, menu, box, priority in sorted(active, key=lambda item: -item[3]):
                    if total <= self.width():
                        break
                    folded.add(w)
                    total -= widths[w]
            for w, menu, box, _ in active:
                if w in folded:
                    if w.parentWidget() is not box:
                        self.row.removeWidget(w)
                        box.layout().addWidget(w)
                    w.show()
                    menu.menuAction().setVisible(True)
                else:
                    if w.parentWidget() is box:
                        box.layout().removeWidget(w)
                        w.setParent(self)
                    menu.menuAction().setVisible(False)
                    w.show()
            desired = [item for item in self._order if item is None or item.parentWidget() is self]
            desired.append(self.overflow)
            current = [self.row.itemAt(i).widget() for i in range(self.row.count())]
            if current != desired:
                while self.row.count():
                    self.row.takeAt(0)
                for item in desired:
                    if item is None:
                        self.row.addStretch(1)
                    else:
                        self.row.addWidget(item)
            self.overflow.setVisible(bool(folded))
        finally:
            self._busy = False


class ResultsTableWidget(QtWidgets.QWidget):
    """Sortable tables plus quick concordia reviews of final products."""

    selectedSpotsChanged = QtCore.Signal(object)
    showSignalRequested = QtCore.Signal(str)
    mouseModeRequested = QtCore.Signal(str)
    chooserRequested = QtCore.Signal()
    includedSpotsChanged = QtCore.Signal()
    showGlassesChanged = QtCore.Signal(bool)
    appearance_changed = QtCore.Signal()
    resetColoursRequested = QtCore.Signal()
    excludedSpotsChanged = QtCore.Signal(object)
    concordiaGridChanged = QtCore.Signal(bool)
    focusRequested = QtCore.Signal(bool)
    sigmaRequested = QtCore.Signal()

    def __init__(self, parent: QtWidgets.QWidget | None = None, *,
                 settings: QtCore.QSettings | None = None) -> None:
        """Create review views, optionally remembering display preferences."""
        super().__init__(parent)
        self._settings = settings
        mode = "select"
        if settings is not None:
            mode = settings.value("review_concordia_mouse_v2", "", type=str)
            if not mode:
                legacy = settings.value("review_concordia_mouse_v1", "select", type=str)
                mode = "select" if legacy == "pan" else legacy
        self._saved_mouse_mode = mode if mode in {"select", "pan", "zoom"} else "select"
        self._concordia_grid = (settings.value("review_concordia_grid_v1", True, type=bool)
                                if settings is not None else True)
        self.include_flags: dict[str, bool] = {}
        self.excluded_spots: set[str] = set()
        self.fit_panels = {}
        self.tims_marks = {}
        self._tims_enabled = False
        self.tims_menu = None
        self.selected_spots: set[str] = set()
        self._spot_samples: dict[str, str] = {}
        self._spot_sample_order: list[str] = []
        self._depth_sample_order: list[str] = []
        self._run_order: list[str] = []
        archive = current_standard_archive()
        self._glass_materials = (set(archive.index[archive["material"].eq("glass")].astype(str))
                                 if "material" in archive else set())
        self._show_glasses = False
        self._glass_buttons = []
        self._chip_areas = []
        self._mouse_button_sets = []
        self._zoom_button_sets = []
        self._grid_buttons = []
        self._sigma_buttons = []
        self._focus_buttons = []
        self._card_selection = frozenset()
        self._card_dismissed = False
        self._card_anchor_key = None
        self._last_sample_chip = None
        self._depth_sample_choices = False
        self._blank_empty_readout = False
        self._syncing_selection = False
        self._pending_group_views = set()
        self._pending_concordia_refresh = {}
        self._lazy_concordia = False
        self._pending_column_sizes = []
        self._column_resize_timer = QtCore.QTimer(self)
        self._column_resize_timer.setSingleShot(True)
        self._column_resize_timer.timeout.connect(self._resize_column_slice)
        self._readout_timer = QtCore.QTimer(self)
        self._readout_timer.setSingleShot(True)
        self._readout_timer.timeout.connect(self._update_age_readout)
        self._readout_timer.timeout.connect(self._update_spot_card)
        self._spot_acquisition: dict[str, tuple[int, str]] = {}
        self._age_transition_ma = 1000.0
        self.weighted_mean_dates = {}
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(2, 0, 2, 0)
        layout.setSpacing(4)
        self.summary_label = _ReviewSummary(
            "Calculate final results to review preferred ages and flags."
        )
        self.summary_label.setObjectName("SecondaryText")
        self.summary_label.setMaximumWidth(190)

        self.tabs = _ReviewTabs()
        self.tabs.tabBar().setStyleSheet("QTabBar::tab { padding: 4px 7px; min-height: 18px; }")
        self.results_table, self.results_model = self.create_table(include_flags=self.include_flags)
        self.results_model.includeChanged.connect(self._table_include_changed)
        self.results_table.selectionModel().selectionChanged.connect(self._table_selection_changed)
        self.secondary_table, self.secondary_model = self.create_table()
        self.depth_table, self.depth_model = self.create_table()
        self.results_tree, self.results_group_model = self._create_grouped_view()
        self.secondary_tree, self.secondary_group_model = self._create_grouped_view()
        (self.results_page, self.results_group_toggle, self.results_filter,
         self._results_stack) = self._create_group_page(self.results_table, self.results_tree, "final")
        self.plucked_only = QtWidgets.QCheckBox("Plucked only")
        self.plucked_only.hide()
        self.plucked_only.toggled.connect(self._filter_tims)
        self.results_page.layout().itemAt(0).layout().addWidget(self.plucked_only)
        self._build_results_navigation()
        (self.secondary_page, self.secondary_group_toggle, self.secondary_filter,
         self._secondary_stack) = self._create_group_page(self.secondary_table, self.secondary_tree, "secondary")
        self.tabs.addTab(self.results_page, "Final results")
        self.tabs.addTab(self.secondary_page, "Secondary standards")
        self.tabs.addTab(self.depth_table, "Depth profile")
        # The concordia pages scroll when the plot column is short, so a
        # laptop screen does not force every results page to their height.
        self.spot_concordia_page = scrolling_page(self.create_spot_concordia_page())
        self.depth_concordia_page = scrolling_page(self.create_depth_concordia_page())
        self.tabs.addTab(self.spot_concordia_page, "Spot concordia")
        self.tabs.addTab(self.depth_concordia_page, "Depth concordia")
        elide_tab_titles(self.tabs)
        self.tabs.setCornerWidget(self.summary_label, QtCore.Qt.Corner.TopRightCorner)
        layout.addWidget(self.tabs, 1)

        self._theme: ThemeSpec | None = None
        self._spot_frame = pd.DataFrame()
        self._depth_frame = pd.DataFrame()
        self._include_calibration_uncertainty = True
        for view in self._review_views():
            view.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.ExtendedSelection)
            view.installEventFilter(self)
            view.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
            view.customContextMenuRequested.connect(self._show_spot_menu)
        self.spot_choice_list.itemSelectionChanged.connect(self._chooser_selection_changed)
        for view in (self.results_tree, self.secondary_tree, self.spot_choice_tree, self.depth_choice_tree):
            view.selectionModel().selectionChanged.connect(
                lambda *args, view=view: self._group_selection_changed(view))
        self.spot_concordia.selectionChanged.connect(
            lambda names: self.set_selected_spots(names, origin=self.spot_concordia)
        )
        self.depth_concordia.selectionChanged.connect(
            lambda names: self.set_selected_spots(names, origin=self.depth_concordia))
        for kind, canvas in (("spot", self.spot_concordia), ("depth", self.depth_concordia)):
            canvas.set_grid_visible(self._concordia_grid)
            canvas.reviewAction.connect(lambda action, kind=kind: self._review_action(action, kind))
            canvas.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
            canvas.customContextMenuRequested.connect(lambda pos, kind=kind: self._canvas_menu(pos, kind))
        self.spot_concordia.spotHovered.connect(self._scroll_hovered_spot)
        self.tabs.currentChanged.connect(self._results_tab_changed)
        self.set_interaction_mode(self._saved_mouse_mode)
        self._hovered_choice_name = ""
        for view in (self.results_tree, self.secondary_tree, self.spot_choice_tree, self.depth_choice_tree):
            view.populate = lambda view=view: self._ensure_grouped_view(view)

    def _build_results_navigation(self) -> None:
        """Jump-to chips, a group band and frozen spot columns for the results table."""
        table = self.results_table
        table.setHorizontalScrollMode(QtWidgets.QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.results_frozen = FrozenColumnsView(table, RESULTS_FROZEN_COLUMNS)
        self.results_band = ColumnGroupBand(table, self.results_frozen)
        container = QtWidgets.QWidget()
        box = QtWidgets.QVBoxLayout(container)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        stack = self._results_stack
        stack.removeWidget(table)
        box.addWidget(self.results_band)
        box.addWidget(table, 1)
        table.show()  # removeWidget hid it
        stack.insertWidget(0, container)
        stack.setCurrentIndex(int(self.results_group_toggle.isChecked()))
        self.results_jump_bar = ResultsJumpBar()
        self.results_jump_bar.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored,
                                            QtWidgets.QSizePolicy.Policy.Fixed)
        self.results_page.layout().insertWidget(1, self.results_jump_bar)
        self.results_jump_bar.jumpRequested.connect(self.jump_to_column_group)
        self.results_jump_bar.keyOnlyToggled.connect(self.set_key_columns_only)
        saved = (self._settings.value("review_key_columns_only_v1", False, type=bool)
                 if self._settings is not None else False)
        blocker = QtCore.QSignalBlocker(self.results_jump_bar.key_only)
        self.results_jump_bar.key_only.setChecked(bool(saved))
        del blocker
        self._flash_timer = QtCore.QTimer(self)
        self._flash_timer.setSingleShot(True)
        self._flash_timer.setInterval(900)
        self._flash_timer.timeout.connect(self._clear_column_flash)

    def key_columns_only(self) -> bool:
        return self.results_jump_bar.key_only.isChecked()

    def set_key_columns_only(self, enabled: bool) -> None:
        """Show only the key columns (remembered per user); exports keep all."""
        if self.results_jump_bar.key_only.isChecked() != bool(enabled):
            self.results_jump_bar.key_only.setChecked(bool(enabled))  # re-enters via the signal
            return
        if self._settings is not None:
            self._settings.setValue("review_key_columns_only_v1", bool(enabled))
        self._apply_column_visibility()

    def _apply_column_visibility(self) -> None:
        frame = self.results_model.frame
        keep = (results_key_columns(frame) | {"TIMS"}) if self.key_columns_only() else set(frame.columns)
        for position, name in enumerate(frame.columns):
            self.results_table.setColumnHidden(position + 1, name not in keep)
        self.results_frozen._refresh()
        self.results_band.update()

    def _style_key_columns(self) -> None:
        frame = self.results_model.frame
        marks = {}
        for _label, columns, strength in RESULTS_KEY_GROUPS:
            for column in columns:
                if column in frame and strength:
                    marks[column] = max(strength, marks.get(column, 0))
        # The strongest mark is for the preferred date and its uncertainty.
        marks.pop("preferred_date_method", None)
        self.results_model.column_marks = marks
        self.results_jump_bar.set_available(
            label for label, columns, _s in RESULTS_KEY_GROUPS if any(c in frame for c in columns))
        self._apply_column_visibility()

    def jump_to_column_group(self, label: str) -> bool:
        """Scroll the final-results table to a key column group and flash it."""
        columns = next((columns for name, columns, _s in RESULTS_KEY_GROUPS if name == label), ())
        frame = self.results_model.frame
        present = [column for column in columns if column in frame]
        if not present:
            return False
        self.tabs.setCurrentWidget(self.results_page)
        if self.results_group_toggle.isChecked():
            self.results_group_toggle.setChecked(False)
        column = frame.columns.get_loc(present[0]) + 1
        self.results_table.setColumnHidden(column, False)
        header = self.results_table.horizontalHeader()
        self.results_table.horizontalScrollBar().setValue(
            max(0, header.sectionPosition(column) - self.results_frozen.frozen_width()))
        self.results_model.flash_columns = set(present)
        self.results_model.headerDataChanged.emit(QtCore.Qt.Orientation.Horizontal, 0,
                                                  self.results_model.columnCount() - 1)
        self._flash_timer.start()
        return True

    def _clear_column_flash(self) -> None:
        self.results_model.flash_columns = set()
        self.results_model.headerDataChanged.emit(QtCore.Qt.Orientation.Horizontal, 0,
                                                  max(0, self.results_model.columnCount() - 1))

    def _fit_panel(self, kind):
        panel = ReviewFitPanel(self, kind)
        panel.setParent(self)
        self.fit_panels[kind] = panel
        return panel

    def _schedule_fits(self):
        if getattr(self, "_preparing_fit_canvas", False):
            return
        for panel in self.fit_panels.values():
            panel.invalidate()

    def fit_settings(self) -> dict:
        """Return each page's fit controls for the project workspace."""
        return {kind: panel.settings() for kind, panel in self.fit_panels.items()}

    def fit_records(self) -> list[dict]:
        """Return the last fit records of both pages for project saving."""
        return [dict(record) for panel in self.fit_panels.values() for record in panel.records]

    def apply_fit_default(self, enabled: bool) -> None:
        """Set whether live fits start on for a new session (both pages)."""
        for panel in self.fit_panels.values():
            panel.set_enabled_default(enabled)

    def restore_review_state(self, workspace: dict, spot_names) -> None:
        """Restore calculation decisions and fits, ignoring unknown spot keys."""
        self.excluded_spots.clear()
        saved = workspace.get("review_excluded_spots", [])
        saved = saved if isinstance(saved, (list, tuple, set)) else []
        self.set_spot_excluded(set(saved) & set(spot_names), True)
        settings = workspace.get("review_fit_settings", {})
        records = workspace.get("review_fits", [])
        records = records if isinstance(records, list) else []
        for kind, panel in self.fit_panels.items():
            if isinstance(settings, dict) and isinstance(settings.get(kind), dict):
                panel.restore_settings(settings[kind])
            saved_space = next((r.get("space") for r in records if isinstance(r, dict)
                                and r.get("view") == panel.view_name), None)
            buttons = getattr(self, kind + "_diagram_buttons")
            if saved_space in buttons:
                buttons[saved_space].setChecked(True)
        self.refresh_spot_concordia()
        self.refresh_depth_concordia(reset_view=False)
        for panel in self.fit_panels.values():
            panel.records = [{k: (np.nan if v is None else v) for k, v in r.items()}
                             for r in records if isinstance(r, dict) and r.get("view") == panel.view_name]
            panel.show_records()
            if panel.records:
                # Visibility is deliberately not saved. Keep the recorded fit
                # scope until the viewer makes a new selection or setting edit.
                panel._timer.stop()
                if panel.fit_button.isChecked() and all(r.get("space") == panel.canvas._diagram for r in panel.records):
                    panel._analytical_complete = True
                    panel._draw_records()

    def set_spot_excluded(self, names, excluded: bool) -> None:
        """Set calculation exclusions independently of spot visibility."""
        names = {names} if isinstance(names, str) else set(names)
        changed = names - self.excluded_spots if excluded else names & self.excluded_spots
        if not changed:
            return
        if excluded:
            self.excluded_spots.update(names)
        else:
            self.excluded_spots.difference_update(names)
        self._update_group_inclusion(changed_names=changed)
        self._update_exclusion_styles(changed_names=changed)
        for canvas in (self.spot_concordia, self.depth_concordia):
            canvas.set_excluded_spots(self.excluded_spots)
        self._readout_timer.start(0)
        self._schedule_fits()
        self.excludedSpotsChanged.emit(set(self.excluded_spots))
        self._update_spot_card()
        self.appearance_changed.emit()

    def set_spot_acquisition(self, info: dict[str, tuple[int, str]]) -> None:
        """Sequence number and start time per spot, shown on the spot card."""
        self._spot_acquisition = dict(info)

    def _update_spot_card(self) -> None:
        card = getattr(self, "spot_card", None)
        if card is None:
            return
        selection = frozenset(self.selected_spots)
        if selection != self._card_selection:
            self._card_selection, self._card_dismissed = selection, False
            self._card_anchor_key = None
        if self._card_dismissed:
            card.hide()
            return
        names = [name for name in self._in_spot_order(self.selected_spots)]
        if not names:
            card.hide()
            return
        if len(names) > 1:
            # The readout below shows the selected count and pooled age.
            card.hide()
            return
        name = names[0]
        final = self.results_model.frame
        final_row = (final.loc[final["spot_name"].astype(str).eq(name)].iloc[0].to_dict()
                     if "spot_name" in final and final["spot_name"].astype(str).eq(name).any() else {})
        spots = self._spot_frame
        spot_row = (spots.loc[spots["spot_name"].astype(str).eq(name)].iloc[0].to_dict()
                    if "spot_name" in spots and spots["spot_name"].astype(str).eq(name).any() else {})
        card.show_spot(name, final_row, spot_row, excluded=name in self.excluded_spots,
                       acquisition=self._spot_acquisition.get(name),
                       transition_ma=self._age_transition_ma,
                       calibration=self._include_calibration_uncertainty,
                       tims_marks=self.tims_marks.get(name, ()))
        self._position_spot_card()

    def _in_spot_order(self, names) -> list[str]:
        order = {name: index for index, name in enumerate(self._spot_acquisition)}
        return sorted(map(str, names), key=lambda name: (order.get(name, len(order)), natural_sort_key(name)))

    def _update_exclusion_styles(self, *, group_models=None, flat=True, changed_names=None):
        for model in (self.results_model, self.depth_model) if flat else ():
            model.excluded_spots = self.excluded_spots
            rows = (range(model.rowCount()) if changed_names is None else
                    sorted({row for name in changed_names for row in model._spot_rows.get(name, ())}))
            roles = [QtCore.Qt.ItemDataRole.FontRole, QtCore.Qt.ItemDataRole.ForegroundRole, QtCore.Qt.ItemDataRole.ToolTipRole]
            if changed_names is None and model.rowCount():
                model.dataChanged.emit(model.index(0, 0), model.index(model.rowCount()-1, model.columnCount()-1), roles)
            elif changed_names is not None:
                for row in rows:
                    model.dataChanged.emit(model.index(row, 0), model.index(row, model.columnCount()-1), roles)
        blocker = QtCore.QSignalBlocker(self.spot_choice_list)
        choices = (getattr(self, "_choice_items", {}).values() if changed_names is None else
                   (self._choice_items[n] for n in changed_names if n in getattr(self, "_choice_items", {})))
        for item in choices if flat else ():
            excluded = item.text() in self.excluded_spots
            font = item.font()
            font.setItalic(excluded)
            item.setFont(font)
            item.setForeground(QtGui.QBrush(QtGui.QColor((self._theme or active_theme()).muted)) if excluded else QtGui.QBrush())
            item.setToolTip(item.text() + (" · Excluded from calculations" if excluded else ""))
        del blocker
        updating = getattr(self, "_updating_groups", False)
        self._updating_groups = True
        try:
            models = (self.results_group_model, self.secondary_group_model,
                      self.spot_choice_group_model, self.depth_choice_group_model)
            for model in models if group_models is None else group_models:
                blocker = QtCore.QSignalBlocker(model)
                try:
                    parents, children = self._group_changed_items(model, changed_names)
                    for parent in parents:
                        names = parent.data(_SPOT_NAMES_ROLE) or []
                        excluded = bool(names) and all(n in self.excluded_spots for n in names)
                        font = parent.font()
                        font.setItalic(excluded)
                        parent.setFont(font)
                        parent.setForeground(QtGui.QBrush(QtGui.QColor((self._theme or active_theme()).muted)) if excluded else QtGui.QBrush())
                        for first in children.get(parent.row(), ()):
                            names = first.data(_SPOT_NAMES_ROLE) or []
                            excluded = bool(names) and all(n in self.excluded_spots for n in names)
                            for column in range(parent.columnCount()):
                                child = parent.child(first.row(), column)
                                if child is None:
                                    continue
                                font = child.font()
                                font.setItalic(excluded)
                                child.setFont(font)
                                child.setForeground(QtGui.QBrush(QtGui.QColor((self._theme or active_theme()).muted)) if excluded else QtGui.QBrush())
                                child.setToolTip(" · ".join(names) + (" · Excluded from calculations" if excluded else ""))
                finally:
                    del blocker
                roles = [QtCore.Qt.ItemDataRole.FontRole, QtCore.Qt.ItemDataRole.ForegroundRole, QtCore.Qt.ItemDataRole.ToolTipRole]
                if changed_names is None:
                    self._notify_group_data_changed(model, roles)
                else:
                    self._notify_changed_group_items(model, parents, children, roles)
        finally:
            self._updating_groups = updating

    def _build_depth_choices(self):
        self._defer_grouped_view(self.depth_choice_tree)
        if self.depth_choice_tree.isVisible():
            self._ensure_grouped_view(self.depth_choice_tree)

    def show_only_selected(self) -> None:
        """Show exactly the selected spots on both concordia pages."""
        self._depth_sample_choices = True
        self._set_spot_inclusions({n: n in self.selected_spots for n in self.include_flags})

    def hide_selected(self) -> None:
        """Remove selected spots from the plot (legacy visibility helper)."""
        self.exclude_selected()

    def show_all(self) -> None:
        """Show all spots, respecting the Glasses default."""
        self.set_all_spot_choices(True)

    def _review_action(self, action, kind):
        if action == "only":
            self.show_only_selected()
        elif action == "hide":
            self.hide_selected()
        elif action == "remove":
            self.exclude_selected()
        elif action == "all":
            self.show_all()
        elif action == "show":
            self.include_selected()
        elif action in {"exclude", "include", "exclude_toggle"}:
            if not self.selected_spots:
                return
            excluded = action == "exclude" or (action == "exclude_toggle" and not self.selected_spots <= self.excluded_spots)
            self.set_spot_excluded(self.selected_spots, excluded)
        elif action == "fit":
            self.fit_panels[kind].fit_button.setChecked(True)
            self.fit_panels[kind].invalidate()

    def _hide_action_text(self):
        names = self.selected_spots
        label = next(iter(names)) if len(names) == 1 else f"{len(names)} spots"
        return (f"Unhide {label}" if names and names <= self.excluded_spots
                else f"Hide {label} from calculations") + "\tH"

    def _action_menu(self, parent, kind):
        menu = QtWidgets.QMenu(parent)
        toggle = menu.addAction(self._hide_action_text(),
                                lambda: self._review_action("exclude_toggle", kind))

        def update_toggle():
            toggle.setText(self._hide_action_text())
            toggle.setEnabled(bool(self.selected_spots))

        menu.aboutToShow.connect(update_toggle)
        toggle.triggered.connect(update_toggle)
        update_toggle()
        for text, action in (("Show only selected", "only"),
                             ("Remove selected from plot", "remove"), ("Show all\tShift+H", "all")):
            menu.addAction(text, lambda checked=False, action=action: self._review_action(action, kind))
        menu.addSeparator()
        menu.addAction("Fit selected", lambda: self._review_action("fit", kind))
        menu.addSeparator()
        menu.addAction("Select all shown\tCmd/Ctrl+A", lambda: self.set_selected_spots(
            {p[0] for p in getattr(self, kind + "_concordia")._points}))
        menu.addAction("Clear selection\tEsc", lambda: self.set_selected_spots(set()))
        return menu

    def _selection_actions(self, kind):
        button = QtWidgets.QToolButton()
        button.setText("Selection actions")
        button.setPopupMode(QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
        button.setMenu(self._action_menu(button, kind))
        return button

    def _canvas_menu(self, pos, kind):
        canvas = getattr(self, kind + "_concordia")
        canvas.setFocus(QtCore.Qt.FocusReason.MouseFocusReason)
        hits = canvas.spots_at(canvas.mapToScene(pos))
        if hits and hits[0] not in self.selected_spots:
            self.set_selected_spots({hits[0]})
        menu = self._action_menu(canvas, kind)
        try:
            menu.exec(canvas.mapToGlobal(pos))
        finally:
            menu.deleteLater()
            if canvas.isVisible():
                canvas.setFocus(QtCore.Qt.FocusReason.PopupFocusReason)

    _sample_names_cache = {}

    @staticmethod
    def _sample_names(*frames):
        """Return the first sample per spot in frame order, caching installed frames."""
        samples = {}
        cache = ResultsTableWidget._sample_names_cache
        for frame in frames:
            key = id(frame)
            cached = cache.get(key)
            if cached is None or cached[0]() is not frame:
                mapping = {}
                if "spot_name" in frame:
                    names = frame["spot_name"].astype(str)
                    first = ~names.duplicated()
                    values = (frame["sample"].where(frame["sample"].notna(), "").astype(str)
                              if "sample" in frame else pd.Series("", index=frame.index))
                    mapping = dict(zip(names[first], values[first]))
                cache[key] = weakref.ref(frame, lambda _ref, key=key: cache.pop(key, None)), mapping
            for name, sample in cache[key][1].items():
                samples.setdefault(name, sample)
        return samples

    def _glass_spot_names(self):
        samples = self._sample_names(self._depth_frame)
        samples.update(self._spot_samples)
        return {name for name, sample in samples.items() if sample in self._glass_materials}

    def set_glass_materials(self, names: Iterable[str]) -> None:
        """Replace glass sample names; apply defaults to reclassified spots."""
        materials = set(map(str, names))
        if materials == self._glass_materials:
            return
        previous = self._glass_spot_names()
        self._glass_materials = materials
        current = self._glass_spot_names()
        self._set_spot_inclusions({**dict.fromkeys(previous - current, True),
                                   **dict.fromkeys(current - previous, self._show_glasses)})
        self._update_glass_buttons()

    def show_glasses(self) -> bool:
        """Return the bulk glass inclusion preference."""
        return self._show_glasses

    def set_show_glasses(self, enabled: bool) -> None:
        """Set all glass spots' inclusion without emitting showGlassesChanged."""
        self._show_glasses = bool(enabled)
        for button in self._glass_buttons:
            blocker = QtCore.QSignalBlocker(button)
            button.setChecked(self._show_glasses)
            del blocker
        self.set_spot_included(self._glass_spot_names(), self._show_glasses)

    def _glass_toggled(self, enabled):
        self.set_show_glasses(enabled)
        self.showGlassesChanged.emit(self._show_glasses)
        self.appearance_changed.emit()

    def _create_glass_button(self):
        button = QtWidgets.QToolButton()
        button.setText("Glasses")
        button.setCheckable(True)
        button.setProperty("modeToggle", True)
        button.setToolTip("Show or hide all glass reference spots")
        button.setChecked(self._show_glasses)
        button.setVisible(False)
        button.toggled.connect(self._glass_toggled)
        self._glass_buttons.append(button)
        return button

    def _update_glass_buttons(self):
        visible = bool(self._glass_spot_names())
        for button in self._glass_buttons:
            button.setVisible(visible)
        self._update_sample_chips()

    def _sample_spots(self):
        samples = dict(self._spot_samples)
        for name, sample in self._sample_names(self._depth_frame).items():
            samples.setdefault(name, sample)
        return samples

    def sample_chip_names(self) -> list[str]:
        """Return samples in run order, then depth-only samples."""
        return self._in_run_order(self._spot_sample_order + self._depth_sample_order)

    def set_sample_run_order(self, names: Iterable[str]) -> None:
        """Order the sample chips by acquisition (first spot of each sample).

        The reduction frames are grouped by sample, so the caller supplies the
        order taken from the session's acquisition start times. Samples not
        named keep their frame order after the named ones.
        """
        self._run_order = list(dict.fromkeys(map(str, names)))
        if self._chip_areas:
            self._rebuild_sample_chips()

    def _in_run_order(self, names):
        names = list(dict.fromkeys(names))
        rank = {name: index for index, name in enumerate(self._run_order)}
        return sorted(names, key=lambda name: (rank.get(name, len(rank)), names.index(name)))

    @staticmethod
    def _sample_order(*frames):
        return list(dict.fromkeys(sample for sample in
                                  ResultsTableWidget._sample_names(*frames).values() if sample))

    def _create_sample_chips(self, kind):
        area = _SampleChipArea()
        area.kind = kind
        self._chip_areas.append(area)
        return area

    def _rebuild_sample_chips(self):
        samples = self._sample_spots()
        names = self.sample_chip_names()
        colours = self.spot_concordia.colours
        colors = {sample: colours.sample_colour(sample) for sample in names}
        self.depth_concordia.colours = colours
        self.depth_concordia._sync_colours()
        for area in self._chip_areas:
            while area.flow.count():
                chip = area.flow.takeAt(0).widget()
                chip.hide()
                chip.deleteLater()
            area.chips.clear()
            page_spots = (self._spot_samples if area.kind == "spot"
                          else self._sample_names(self._depth_frame))
            page_order = self._in_run_order(
                self._spot_sample_order if area.kind == "spot" else self._depth_sample_order
            )
            for sample in page_order:
                count = sum(samples.get(name) == sample for name in page_spots)
                if not count:
                    continue
                chip = _SampleChip(sample, count, colors[sample])
                chip.clicked.connect(lambda checked=False, sample=sample, area=area:
                                     self._sample_chip_clicked(sample, area))
                area.chips[sample] = chip
                area.flow.addWidget(chip)
        if self._last_sample_chip not in names:
            self._last_sample_chip = None
        self._update_sample_chips()

    def _update_sample_chips(self):
        samples = self._sample_spots()
        for area in self._chip_areas:
            page_spots = (self._spot_samples if area.kind == "spot"
                          else self._sample_names(self._depth_frame))
            for sample, chip in area.chips.items():
                flags = [self.include_flags.get(name, False) for name in page_spots
                         if samples.get(name) == sample]
                state = "active" if all(flags) else "partial" if any(flags) else "inactive"
                chip.setProperty("inclusionState", state)
                chip.setVisible(self._show_glasses or sample not in self._glass_materials)
                chip.update()
            area.setVisible(any(not chip.isHidden() for chip in area.chips.values()))
            area.reflow()
            if hasattr(area, "menu_button"):
                shown = sum(chip.property("inclusionState") != "inactive" for chip in area.chips.values())
                area.menu_button.setText(f"Samples {shown}/{len(area.chips)}")

    def _sample_chip_clicked(self, sample, area):
        modifiers = QtWidgets.QApplication.keyboardModifiers()
        names = [name for name, chip in area.chips.items() if not chip.isHidden()]
        if (modifiers & QtCore.Qt.KeyboardModifier.ShiftModifier
                and self._last_sample_chip in names):
            first, last = sorted((names.index(self._last_sample_chip), names.index(sample)))
            self.show_samples(names[first:last + 1], mode="add")
        else:
            mode = "replace" if modifiers & QtCore.Qt.KeyboardModifier.AltModifier else "toggle"
            self.show_samples([sample], mode=mode)
        self._last_sample_chip = sample

    def show_samples(self, names: Iterable[str], *, mode: str = "replace") -> None:
        """Include whole samples by replacement, per-sample toggle or addition.

        A partially included sample toggles to fully included. Glass samples
        can be selected through chips only while the Glasses toggle is on.
        """
        if mode not in {"replace", "toggle", "add"}:
            raise ValueError("mode must be 'replace', 'toggle' or 'add'")
        names = {names} if isinstance(names, str) else set(names)
        samples = self._sample_spots()
        groups = {sample: [name for name, value in samples.items() if value == sample]
                  for sample in names if self._show_glasses or sample not in self._glass_materials}
        changes = dict.fromkeys(self.include_flags, False) if mode == "replace" else {}
        for spots in groups.values():
            included = mode != "toggle" or not all(self.include_flags.get(name, False) for name in spots)
            changes.update(dict.fromkeys(spots, included))
        self._depth_sample_choices = True
        self.set_selected_spots(set())
        self._set_spot_inclusions(changes)

    def clear_spot_choices(self) -> None:
        """Exclude every spot, clear selection and blank the live age readout."""
        self.set_selected_spots(set())
        self._set_spot_inclusions(dict.fromkeys(self.include_flags, False))
        self._blank_empty_readout = True

    def _create_spot_bulk_buttons(self):
        row = QtWidgets.QHBoxLayout()
        for text, callback in (("All", lambda: self.set_all_spot_choices(True)),
                               ("Clear", self.clear_spot_choices)):
            button = QtWidgets.QPushButton(text)
            button.clicked.connect(callback)
            row.addWidget(button)
        return row

    def _review_views(self):
        return (self.results_table, self.results_tree, self.secondary_tree,
                self.spot_choice_list, self.spot_choice_tree, self.depth_choice_tree)

    def _create_grouped_view(self):
        view = _DeferredReviewTree()
        view.setObjectName("ReviewGroupedTree")
        view.setStyleSheet("QTreeView#ReviewGroupedTree::item { border-radius: 0px; }")
        model = _DeferredReviewModel(view)
        proxy = _SpotReviewProxy(view, grouped=True)
        proxy.setSourceModel(model)
        view.setModel(proxy)
        view.setSortingEnabled(True)
        view.setAlternatingRowColors(True)
        view.setUniformRowHeights(True)
        view.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        view.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        view.header().setStretchLastSection(False)
        view.header().setResizeContentsPrecision(64)
        view.header().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        model.itemChanged.connect(lambda item: self._group_include_changed(item))
        return view, model

    def _group_button(self, key):
        button = QtWidgets.QToolButton()
        button.setText("Group by sample")
        button.setCheckable(True)
        button.setProperty("modeToggle", True)
        if self._settings is not None:
            button.setChecked(self._settings.value(f"review_group_{key}_v1", False, type=bool))
            button.toggled.connect(lambda checked: self._settings.setValue(f"review_group_{key}_v1", checked))
        return button

    def _create_group_page(self, flat, tree, key):
        page = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(6)
        toggle = self._group_button(key)
        search = QtWidgets.QLineEdit()
        search.setMinimumWidth(0)
        search.setPlaceholderText("Filter spots…")
        search.setClearButtonEnabled(True)
        row.addWidget(toggle)
        row.addWidget(search, 1)
        layout.addLayout(row)
        stack = QtWidgets.QStackedWidget()
        stack.addWidget(flat)
        stack.addWidget(tree)
        stack.setCurrentIndex(int(toggle.isChecked()))
        toggle.toggled.connect(lambda checked: self._switch_group_view(stack, checked))
        search.textChanged.connect(lambda text: self._filter_group_page(flat, tree, text))
        layout.addWidget(stack, 1)
        return page, toggle, search, stack

    def _switch_group_view(self, stack, checked):
        if checked:
            stack.widget(1).ensure_populated()
        stack.setCurrentIndex(int(checked))
        self.set_selected_spots(self.selected_spots)

    def _filter_group_page(self, flat, tree, text):
        self._syncing_selection = True
        try:
            if flat is self.results_table:
                flat.model().set_spot_filter(text)
            else:
                flat.model().setFilterKeyColumn(-1)
                flat.model().setFilterFixedString(text)
                flat.model().setFilterCaseSensitivity(QtCore.Qt.CaseSensitivity.CaseInsensitive)
            tree.model().set_spot_filter(text)
        finally:
            self._syncing_selection = False
        self.set_selected_spots(self.selected_spots)

    @staticmethod
    def _tree_rows(view):
        model = view.model()
        for row in range(model.rowCount()):
            parent = model.index(row, 0)
            yield parent
            for child in range(model.rowCount(parent)):
                yield model.index(child, 0, parent)

    def _group_selection_changed(self, view):
        if self._syncing_selection:
            return
        names = {name for index in view.selectionModel().selectedRows()
                 for name in index.data(_SPOT_NAMES_ROLE) or []}
        visible = self._visible_spot_names(view)
        self.set_selected_spots(names | (self.selected_spots - visible), origin=view)

    def _group_include_changed(self, item):
        if not getattr(self, "_updating_groups", False) and item.column() == 0 and item.isCheckable():
            if item.model() is self.depth_choice_group_model:
                self._depth_sample_choices = True
            self.set_spot_included(item.data(_SPOT_NAMES_ROLE) or [],
                                   item.checkState() != QtCore.Qt.CheckState.Unchecked)

    def _sample_summary(self, names):
        frame = self.results_model.frame
        if not {"spot_name", "preferred_date", "preferred_date_2e"}.issubset(frame.columns):
            return ""
        included = [name for name in names if self.include_flags.get(name, True) and name not in self.excluded_spots]
        spots = frame.loc[frame.spot_name.astype(str).isin(included)]
        result = weighted_mean_and_mswd(pd.to_numeric(spots.preferred_date, errors="coerce"),
                                        pd.to_numeric(spots.preferred_date_2e, errors="coerce"))
        if result["n"] < 2:
            return ""
        value = format_value_with_uncertainty(result["weighted_mean"], result["weighted_mean_2e"])
        return f"{value} Ma (2SE); MSWD {format_mswd(result['mswd'])}; n={result['n']}"

    @staticmethod
    def _secondary_summary(row):
        """Describe the engine's secondary summary without recalculating it."""
        if "6/38 WM ±2s" in row:
            return " · ".join([str(row["sample"]), f"n={row['n']}", *(
                f"{system} {row[system + ' WM ±2s']} Ma; accepted "
                f"{row[system + ' accepted']} Ma; offset {row[system + ' offset %']}%"
                for system in ("6/38", "7/6"))])
        def number(column):
            try:
                return float(row.get(column, np.nan))
            except (TypeError, ValueError):
                return np.nan

        parts = [str(row["sample"])]
        total, flagged = number("n_total"), number("n_flagged")
        counts = f"{total:g} spots" if np.isfinite(total) else ""
        if np.isfinite(flagged):
            counts += f" ({flagged:g} flagged)" if counts else f"{flagged:g} flagged"
        if counts:
            parts.append(counts)
        mean = format_value_with_uncertainty(number("weighted_mean"), number("weighted_mean_2e"))
        if mean:
            parts.append(f"weighted mean {mean} Ma (2SE)")
        mswd = format_mswd(number("mswd"))
        if mswd:
            parts.append(f"MSWD {mswd}")
        accepted, error = number("accepted_age"), number("accepted_age_2e")
        if np.isfinite(accepted):
            uncertainty = f" ± {error:g}" if np.isfinite(error) else ""
            parts.append(f"accepted {accepted:g}{uncertainty} Ma")
        offset = number("offset_percent")
        if np.isfinite(offset):
            parts.append(f"offset {offset:+.1f}%")
        return " · ".join(parts)

    @staticmethod
    def _group_row(values, columns, names, sample):
        items = [QtGui.QStandardItem() for _ in range(len(columns) + 1)]
        for item in items:
            item.setEditable(False)
        items[0].setCheckable(True)
        items[0].setData(list(names), _SPOT_NAMES_ROLE)
        items[0].setData(sample, _SAMPLE_ROLE)
        for item, column in zip(items[1:], columns):
            value = values.get(column, "")
            if pd.isna(value):
                value = ""
            if isinstance(value, np.generic):
                value = value.item()
            item.setText(f"{value:.7g}" if isinstance(value, float) else str(value))
            item.setData(value, QtCore.Qt.ItemDataRole.UserRole)
        return items

    def _defer_grouped_view(self, view):
        """Discard old rows without disturbing shared review selection."""
        syncing = self._syncing_selection
        self._syncing_selection = True
        try:
            self._pending_group_views.add(view)
            view._population_pending = True
            view.model().sourceModel().clear()
            view.model().sourceModel()._review_items = None
        finally:
            self._syncing_selection = syncing

    def _build_grouped_views(self):
        """Invalidate trees; only fill the ones currently on screen."""
        views = (self.results_tree, self.secondary_tree, self.spot_choice_tree)
        for view in views:
            self._defer_grouped_view(view)
        for view in views:
            if view.isVisible():
                self._ensure_grouped_view(view, style=False)

    def _ensure_grouped_view(self, view, *, style=True):
        """Fill one deferred tree using the latest inclusion and exclusion state."""
        if view not in self._pending_group_views:
            return
        self._pending_group_views.remove(view)
        view._population_pending = False
        syncing = self._syncing_selection
        updating = getattr(self, "_updating_groups", False)
        updates_enabled = view.updatesEnabled()
        self._syncing_selection = self._updating_groups = True
        view.setUpdatesEnabled(False)
        model = view.model().sourceModel()
        try:
            self._fill_grouped_view(view, model)
            self._update_group_inclusion(models=(model,))
            if style:
                self._update_exclusion_styles(group_models=(model,), flat=False)
            columns = [model.headerData(column, QtCore.Qt.Orientation.Horizontal)
                       for column in range(model.columnCount())]
            view.header().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
            self._size_tims_column(view, columns)
            view.sortByColumn(columns.index("spot_name") if "spot_name" in columns else 0,
                              QtCore.Qt.SortOrder.AscendingOrder)
            for row in range(view.model().rowCount()):
                if view in (self.results_tree, self.secondary_tree):
                    view.setFirstColumnSpanned(row, QtCore.QModelIndex(), True)
            view.expandAll()
        finally:
            self._syncing_selection = syncing
            self._updating_groups = updating
            view.setUpdatesEnabled(updates_enabled)
        if not syncing:
            self.set_selected_spots(self.selected_spots)

    def _fill_grouped_view(self, view, model):
        """Attach each sample only after its child rows have been filled."""
        model._review_items = None
        final = self.results_model.frame
        if view is self.results_tree:
            columns = list(final.columns)
            model.setHorizontalHeaderLabels(["Include", *map(str, columns)])
            if "spot_name" in final:
                samples = final.spot_name.astype(str).map(self._spot_samples)
                for sample in sorted(set(samples), key=natural_sort_key):
                    spots = final.loc[samples.eq(sample)]
                    names = list(spots.spot_name.astype(str))
                    parent = self._group_row({}, columns, names, sample)
                    for row in spots.to_dict("records"):
                        parent[0].appendRow(self._group_row(row, columns, [str(row["spot_name"])], sample))
                    model.appendRow(parent)
        elif view is self.secondary_tree:
            columns = [name for name in ("spot_name", "preferred_date", "preferred_date_2e",
                       "preferred_date_method", "preferred_date_pass", "disc%", "automatic_flags")
                       if name in self._spot_frame]
            model.setHorizontalHeaderLabels(["Include", *columns])
            secondary = self.secondary_model.frame
            if "sample" in secondary:
                for row in sorted(secondary.to_dict("records"), key=lambda row: natural_sort_key(str(row["sample"]))):
                    sample = str(row["sample"])
                    spots = self._spot_frame
                    spots = (spots.loc[spots["sample"].astype(str).eq(sample)]
                             if {"sample", "spot_name"}.issubset(spots.columns) else pd.DataFrame())
                    names = list(spots.spot_name.astype(str)) if "spot_name" in spots else []
                    parent = self._group_row({}, columns, names, sample)
                    parent[0].setText(self._secondary_summary(row))
                    for spot in spots.to_dict("records"):
                        parent[0].appendRow(self._group_row(spot, columns, [str(spot["spot_name"])], sample))
                    model.appendRow(parent)
        else:
            depth = view is self.depth_choice_tree
            model.setHorizontalHeaderLabels(["Acquisitions shown" if depth else "Spots"])
            samples = self._sample_names(self._depth_frame) if depth else self._spot_samples
            sample_order = dict.fromkeys(samples.values()) if depth else sorted(set(samples.values()), key=natural_sort_key)
            for sample in sample_order:
                names = [name for name in (samples if depth else self.include_flags)
                         if samples.get(name) == sample]
                parent = self._group_row({}, [], names, sample)[0]
                for name in names:
                    child = self._group_row({}, [], [name], sample)[0]
                    child.setText(name)
                    parent.appendRow(child)
                model.appendRow(parent)

    @staticmethod
    def _notify_group_data_changed(model, roles):
        """Notify each sibling range once after a batch of item edits."""
        root = QtCore.QModelIndex()
        rows = model.rowCount(root)
        if not rows:
            return
        last_column = model.columnCount() - 1
        model.dataChanged.emit(model.index(0, 0), model.index(rows - 1, last_column), roles)
        for row in range(rows):
            parent = model.index(row, 0)
            children = model.rowCount(parent)
            if children:
                model.dataChanged.emit(model.index(0, 0, parent),
                                       model.index(children - 1, last_column, parent), roles)

    @staticmethod
    def _group_changed_items(model, changed_names):
        """Index a newly built tree once; resolve later edits by stable spot key."""
        if getattr(model.parent(), "_population_pending", False):
            return [], {}
        cache = getattr(model, "_review_items", None)
        if cache is None:
            cache = {}
            for row in range(model.rowCount(QtCore.QModelIndex())):
                parent = model.item(row)
                for child_row in range(parent.rowCount()):
                    child = parent.child(child_row)
                    for name in child.data(_SPOT_NAMES_ROLE) or ():
                        cache.setdefault(name, []).append(child)
            model._review_items = cache
        children = {}
        seen = set()
        for name in cache if changed_names is None else changed_names:
            for child in cache.get(name, ()):
                key = (child.parent().row(), child.row())
                if key not in seen:
                    seen.add(key)
                    children.setdefault(key[0], []).append(child)
        # Summary-only models have no child rows.
        parent_rows = range(model.rowCount(QtCore.QModelIndex())) if changed_names is None else children
        parents = [model.item(row) for row in parent_rows]
        return parents, children

    @staticmethod
    def _notify_changed_group_items(model, parents, children, roles):
        for parent in parents:
            model.dataChanged.emit(parent.index(), parent.index().siblingAtColumn(model.columnCount()-1), roles)
            for child in children.get(parent.row(), ()):
                index = child.index()
                model.dataChanged.emit(index, index.siblingAtColumn(model.columnCount()-1), roles)

    def _update_group_inclusion(self, *, models=None, changed_names=None):
        updating = getattr(self, "_updating_groups", False)
        self._updating_groups = True
        try:
            group_models = (self.results_group_model, self.secondary_group_model,
                            self.spot_choice_group_model, self.depth_choice_group_model)
            for model in group_models if models is None else models:
                blocker = QtCore.QSignalBlocker(model)
                try:
                    parents, children = self._group_changed_items(model, changed_names)
                    for parent in parents:
                        names = parent.data(_SPOT_NAMES_ROLE) or []
                        count = sum(self.include_flags.get(name, True) for name in names)
                        state = (QtCore.Qt.CheckState.PartiallyChecked if 0 < count < len(names)
                                 else QtCore.Qt.CheckState.Checked if count else QtCore.Qt.CheckState.Unchecked)
                        parent.setCheckState(state)
                        sample = parent.data(_SAMPLE_ROLE) or "(no sample)"
                        if model is self.results_group_model:
                            summary = self._sample_summary(names)
                            parent.setText(f"{sample} · {len(names)} spots ({count} included)" + (f" · {summary}" if summary else ""))
                        elif model in (self.spot_choice_group_model, self.depth_choice_group_model):
                            parent.setText(f"{sample} · {count}/{len(names)}")
                        tooltip = (f"{sample} ({count} included / {len(names)})"
                                   if model in (self.spot_choice_group_model, self.depth_choice_group_model) else parent.text())
                        excluded_count = len(set(names) & self.excluded_spots)
                        parent.setToolTip(tooltip + (f" · {excluded_count} excluded from calculations" if excluded_count else ""))
                        for child in children.get(parent.row(), ()):
                            included = self.include_flags.get(child.data(_SPOT_NAMES_ROLE)[0], True)
                            child.setCheckState(QtCore.Qt.CheckState.Checked if included else QtCore.Qt.CheckState.Unchecked)
                            child.setData(included, QtCore.Qt.ItemDataRole.UserRole)
                finally:
                    del blocker
                roles = [QtCore.Qt.ItemDataRole.CheckStateRole, QtCore.Qt.ItemDataRole.UserRole, QtCore.Qt.ItemDataRole.DisplayRole, QtCore.Qt.ItemDataRole.ToolTipRole]
                if changed_names is None:
                    self._notify_group_data_changed(model, roles)
                else:
                    self._notify_changed_group_items(model, parents, children, roles)
        finally:
            self._updating_groups = updating

    def _scroll_hovered_spot(self, name):
        chooser = self.spot_choice_tree if self.spot_group_toggle.isChecked() else self.spot_choice_list
        if chooser is self.spot_choice_tree:
            model = self.spot_choice_group_model
            rows = []
            self._updating_groups = True
            try:
                for index in self._tree_rows(chooser):
                    if not index.parent().isValid():
                        continue
                    names = index.data(_SPOT_NAMES_ROLE)
                    item = model.itemFromIndex(chooser.model().mapToSource(index))
                    item.setData(QtGui.QBrush(theme_color(self._theme.accent_soft)) if names == [name] else None,
                                 QtCore.Qt.ItemDataRole.BackgroundRole)
                    if names == [name]:
                        chooser.expand(index.parent())
                        rows.append(index)
            finally:
                self._updating_groups = False
            self._scroll_selection_into_view(chooser, rows)
            self._hovered_choice_name = name
            return
        blocker = QtCore.QSignalBlocker(chooser)
        for row in range(chooser.count()):
            item = chooser.item(row)
            if item.text() == self._hovered_choice_name:
                item.setData(QtCore.Qt.ItemDataRole.BackgroundRole, None)
            if name and item.text() == name and not item.isHidden():
                color = theme_color(self._theme.accent_soft)
                item.setBackground(QtGui.QBrush(color))
                self._scroll_selection_into_view(chooser, [chooser.indexFromItem(item)])
        self._hovered_choice_name = name
        del blocker

    def _results_tab_changed(self, _index):
        for kind in ("spot", "depth"):
            if self.tabs.currentWidget() is getattr(self, kind + "_concordia_page", None):
                pending = self._pending_concordia_refresh.pop(kind, None)
                if pending is not None:
                    getattr(self, "refresh_" + kind + "_concordia")(**pending)
                canvas = getattr(self, kind + "_concordia")
                if getattr(canvas, "_review_style_dirty", False):
                    canvas._review_style_dirty = False
                    canvas._update_selection_style()
                    canvas._update_highlight()
        if self.tabs.currentWidget() is self.results_page:
            if self._pending_column_sizes:
                self._column_resize_timer.start(0)
            view = self.results_tree if self.results_group_toggle.isChecked() else self.results_table
            rows = view.selectionModel().selectedRows()
            if view is self.results_tree:
                for index in rows:
                    view.expand(index.parent())
                self._scroll_selection_into_view(view, rows)
                return
            rows = sorted(rows, key=lambda index: index.row())
            self._scroll_selection_into_view(
                self.results_table, [index for index in rows if not self.results_table.isRowHidden(index.row())])

    def _table_include_changed(self, name, included):
        self.set_spot_included({name}, included)

    def _chooser_include_changed(self, item):
        self.set_spot_included({item.text()}, item.checkState() == QtCore.Qt.CheckState.Checked)

    def set_spot_included(self, spot_names, included: bool) -> None:
        """Set review inclusion for spot keys and update both views once."""
        self._set_spot_inclusions(dict.fromkeys([spot_names] if isinstance(spot_names, str) else spot_names, bool(included)))

    def _set_spot_inclusions(self, changes):
        """Apply mixed inclusion changes before notifying views or fitting."""
        self._blank_empty_readout = False
        # The table model writes its shared flag before emitting includeChanged.
        # Always propagate requested keys, even when their flag already matches.
        changes = {name: bool(value) for name, value in changes.items()}
        self.include_flags.update(changes)
        blocker = QtCore.QSignalBlocker(self.spot_choice_list)
        for name, included in changes.items():
            item = getattr(self, "_choice_items", {}).get(name)
            if item is not None:
                item.setCheckState(QtCore.Qt.CheckState.Checked if included else QtCore.Qt.CheckState.Unchecked)
        del blocker
        for name in changes:
            for row in self.results_model._spot_rows.get(name, ()):
                index = self.results_model.index(row, 0)
                self.results_model.dataChanged.emit(index, index,
                    [QtCore.Qt.ItemDataRole.CheckStateRole, QtCore.Qt.ItemDataRole.UserRole])
        self._update_group_inclusion(changed_names=changes.keys())
        self._update_sample_chips()
        self.refresh_spot_concordia(inclusions_only=True)
        self.refresh_depth_concordia(reset_view=False, inclusions_only=True)
        self._update_spot_count()
        self.includedSpotsChanged.emit()

    def set_spot_inclusions(self, changes: dict[str, bool]) -> None:
        """Show or hide many spots at once; views and fits update once."""
        self._set_spot_inclusions(dict(changes))

    def spot_shown(self, name: str) -> bool:
        """Whether a spot is displayed (default: shown, glasses per Glasses)."""
        if name in self.include_flags:
            return bool(self.include_flags[name])
        return self._show_glasses or name not in self._glass_spot_names()

    def _update_spot_count(self) -> None:
        total = len(self.include_flags)
        shown = sum(bool(value) for value in self.include_flags.values())
        text = f"{shown}/{total}" if total else ""
        if hasattr(self, "spot_count_label"):
            self.spot_count_label.setText(text)
        if hasattr(self, "spot_summary_button"):
            self.spot_summary_button.setText(f"Showing {shown} of {total} spots" if total else "No spots shown")

    def set_external_chooser(self, enabled: bool) -> None:
        """Hide this page's spot list when another view (Studio's Spots tree) chooses."""
        self.spot_spots_button.setProperty("toolbarAvailable", not enabled)
        self.spot_spots_button.setVisible(not enabled)
        self.spot_summary_button.hide()
        self.spot_toolbar.reflow()
        self._update_spot_count()

    def set_selected_spots(self, spot_names, *, origin=None) -> None:
        """Share spot selection, keeping the origin view's scroll position."""
        if self._syncing_selection:
            return
        previous_selection = self.selected_spots
        self.selected_spots = set(spot_names) & self.include_flags.keys()
        self._syncing_selection = True
        try:
            selection = QtCore.QItemSelection()
            proxy = self.results_table.model()
            table_rows = []
            for name in self.selected_spots:
                for source_row in self.results_model._spot_rows.get(name, ()):
                    index = proxy.mapFromSource(self.results_model.index(source_row, 0))
                    if index.isValid():
                        selection.select(index, index.siblingAtColumn(proxy.columnCount()-1))
                        if not self.results_table.isRowHidden(index.row()):
                            table_rows.append(index)
            self.results_table.selectionModel().select(selection, QtCore.QItemSelectionModel.SelectionFlag.ClearAndSelect)
            chooser_rows = []
            choices = getattr(self, "_choice_items", {})
            for name in previous_selection ^ self.selected_spots:
                if name in choices:
                    choices[name].setSelected(name in self.selected_spots)
            chooser_rows = [self.spot_choice_list.indexFromItem(choices[name])
                            for name in self.selected_spots if name in choices and not choices[name].isHidden()]
            table_rows.sort(key=lambda index: index.row())
            chooser_rows.sort(key=lambda index: index.row())
            for view, rows in ((self.results_table, table_rows),
                               (self.spot_choice_list, chooser_rows)):
                if view is not origin:
                    self._scroll_selection_into_view(view, rows)
            for view in (self.results_tree, self.secondary_tree, self.spot_choice_tree, self.depth_choice_tree):
                selection = QtCore.QItemSelection()
                rows = []
                proxy = view.model()
                model = proxy.sourceModel()
                _parents, children = self._group_changed_items(model, self.selected_spots)
                for items in children.values():
                    for child in items:
                        names = set(child.data(_SPOT_NAMES_ROLE) or ())
                        index = proxy.mapFromSource(child.index())
                        if index.isValid() and names and names <= self.selected_spots:
                            selection.select(index, index.siblingAtColumn(proxy.columnCount()-1))
                            rows.append(index)
                view.selectionModel().select(selection, QtCore.QItemSelectionModel.SelectionFlag.ClearAndSelect)
                if view is not origin and view.isVisible():
                    for index in rows:
                        view.expand(index.parent())
                    self._scroll_selection_into_view(view, rows)
            self.spot_concordia.select_spots(self.selected_spots)
            self.depth_concordia.select_spots(self.selected_spots)
        finally:
            self._syncing_selection = False
        self.selectedSpotsChanged.emit(set(self.selected_spots))
        self._readout_timer.start(0)
        self._schedule_fits()

    @staticmethod
    def _scroll_selection_into_view(view, rows) -> None:
        """Reveal the first selected row only when all are outside the viewport."""
        if not view.isVisible():
            return
        for index in rows:
            rect = view.visualRect(index)
            if rect.height() > 0 and rect.bottom() >= 0 and rect.top() < view.viewport().height():
                return
        if rows:
            view.scrollTo(rows[0])

    def _table_selection_changed(self, *_args):
        if not self._syncing_selection:
            proxy = self.results_table.model()
            self.set_selected_spots({self.results_model.spot_name(proxy.mapToSource(index).row())
                                     for index in self.results_table.selectionModel().selectedRows()}
                                    | (self.selected_spots - self._visible_spot_names(self.results_table)),
                                    origin=self.results_table)

    def _chooser_selection_changed(self):
        if not self._syncing_selection:
            hidden = {self.spot_choice_list.item(i).text() for i in range(self.spot_choice_list.count())
                      if self.spot_choice_list.item(i).isHidden()}
            self.set_selected_spots({item.text() for item in self.spot_choice_list.selectedItems()}
                                    | (self.selected_spots & hidden), origin=self.spot_choice_list)

    def _visible_spot_names(self, view):
        if view in (self.results_tree, self.secondary_tree, self.spot_choice_tree, self.depth_choice_tree):
            return {name for index in self._tree_rows(view) if index.parent().isValid()
                    for name in index.data(_SPOT_NAMES_ROLE) or []}
        if view is self.spot_choice_list:
            return {view.item(i).text() for i in range(view.count()) if not view.item(i).isHidden()}
        proxy = self.results_table.model()
        return {self.results_model.spot_name(proxy.mapToSource(proxy.index(row, 0)).row())
                for row in range(proxy.rowCount()) if not self.results_table.isRowHidden(row)}

    def toggle_selected_inclusion(self) -> None:
        """Exclude an entirely included selection; otherwise include it."""
        if self.selected_spots:
            self.set_spot_included(self.selected_spots, not all(self.include_flags.get(name, True)
                                                             for name in self.selected_spots))

    def include_selected(self) -> None:
        """Include all selected spots in the review plot."""
        self.set_spot_included(self.selected_spots, True)

    def exclude_selected(self) -> None:
        """Exclude all selected spots from the review plot."""
        self.set_spot_included(self.selected_spots, False)

    def invert_selection(self, view=None) -> None:
        """Invert selection within the invoking view's visible spots."""
        if view is None:
            view = self.results_tree if self.results_group_toggle.isChecked() else self.results_table
        visible = self._visible_spot_names(view)
        self.set_selected_spots(self.selected_spots ^ visible, origin=view)

    def select_same_sample(self) -> None:
        """Select all spots belonging to any currently selected sample."""
        samples = {self._spot_samples[name] for name in self.selected_spots if name in self._spot_samples}
        self.set_selected_spots({name for name, sample in self._spot_samples.items() if sample in samples})

    def set_tims_marks(self, marks, *, linked=True):
        """Decorate the display frame without changing finalized results."""
        self.tims_marks = marks if linked else {}
        self._tims_enabled = bool(linked)
        self.plucked_only.setVisible(linked)
        if not linked:
            self.plucked_only.setChecked(False)
        frame = self.results_model.frame
        display = self._tims_display_frame(frame)
        if not frame.equals(display):
            selected = set(self.selected_spots)
            syncing = self._syncing_selection
            self._syncing_selection = True
            try:
                self._set_results_frame(display)
                self._defer_grouped_view(self.results_tree)
                if self.results_tree.isVisible():
                    self._ensure_grouped_view(self.results_tree)
                self._apply_column_visibility()
            finally:
                self._syncing_selection = syncing
            if not syncing:
                self.set_selected_spots(selected)
        self._filter_tims()
        self._update_spot_card()

    def _tims_display_frame(self, frame):
        """Insert the in-memory badge beside the spot name in either view."""
        from GUI.tims import badge_text

        display = frame.drop(columns=["TIMS"], errors="ignore")
        if self._tims_enabled and "spot_name" in display:
            display = display.copy()
            display.insert(display.columns.get_loc("spot_name") + 1, "TIMS",
                           display["spot_name"].map(lambda name: badge_text(self.tims_marks.get(str(name), ()))))
        return display

    @staticmethod
    def _size_tims_column(view, columns):
        """Keep the badge column compact without truncating a normal badge."""
        if "TIMS" in columns:
            column = columns.index("TIMS")
            header = view.header() if isinstance(view, QtWidgets.QTreeView) else view.horizontalHeader()
            header.setSectionResizeMode(column, QtWidgets.QHeaderView.ResizeMode.Fixed)
            width = max(view.fontMetrics().horizontalAdvance("K12 · z13†"),
                        header.fontMetrics().horizontalAdvance("TIMS")) + 24
            header.resizeSection(column, width)

    def _set_results_frame(self, frame):
        """Preserve widths by name when the display-only column comes or goes."""
        header = self.results_table.horizontalHeader()
        model = self.results_model
        sizes = {model.headerData(column, QtCore.Qt.Orientation.Horizontal):
                 (header.sectionSize(column), header.sectionResizeMode(column))
                 for column in range(model.columnCount())}
        model.set_frame(frame)
        columns = [model.headerData(column, QtCore.Qt.Orientation.Horizontal)
                   for column in range(model.columnCount())]
        for column, name in enumerate(columns):
            width, mode = sizes.get(name, (header.defaultSectionSize(), QtWidgets.QHeaderView.ResizeMode.Interactive))
            header.setSectionResizeMode(column, mode)
            header.resizeSection(column, width)
        self._size_tims_column(self.results_table, columns)

    def _filter_tims(self, *_args):
        names = {name for name, marks in self.tims_marks.items() if marks} if self.plucked_only.isChecked() else None
        for view in (self.results_table, self.results_tree):
            view.model().set_plucked_filter(names)

    def _show_spot_menu(self, pos):
        view = self.sender()
        menu = QtWidgets.QMenu(view)
        if self.tims_menu is not None:
            self.tims_menu(menu, self._in_spot_order(self.selected_spots))
        for text, callback in ((self._hide_action_text(), lambda: self._review_action("exclude_toggle", "spot")),
                               ("Show only selected", self.show_only_selected),
                               ("Remove selected from plot", self.exclude_selected),
                               ("Show all\tShift+H", self.show_all),
                               ("Invert selection", lambda: self.invert_selection(view)),
                               ("Select same sample", self.select_same_sample)):
            menu.addAction(text, callback)
        if isinstance(view, QtWidgets.QTreeView):
            menu.addSeparator()
            menu.addAction("Expand all", view.expandAll)
            menu.addAction("Collapse all", view.collapseAll)
        menu.exec(view.viewport().mapToGlobal(pos))

    def eventFilter(self, watched, event):
        """Handle review inclusion and native Select All keyboard commands."""
        if watched is self.spot_concordia and event.type() == QtCore.QEvent.Type.Resize:
            QtCore.QTimer.singleShot(0, self, self._position_spot_card)
        if event.type() == QtCore.QEvent.Type.KeyPress and watched in self._review_views():
            if event.key() == QtCore.Qt.Key.Key_Space:
                self.toggle_selected_inclusion()
                return True
            if event.matches(QtGui.QKeySequence.StandardKey.SelectAll):
                self.set_selected_spots(self._visible_spot_names(watched), origin=watched)
                return True
        return super().eventFilter(watched, event)

    def create_diagram_buttons(
        self,
        callback,
    ) -> tuple[QtWidgets.QWidget, dict[str, QtWidgets.QToolButton]]:
        """Create an exclusive Wetherill/Tera--Wasserburg toggle row."""
        buttons: dict[str, QtWidgets.QToolButton] = {}
        for key, label in (
            ("wetherill", "Wetherill"),
            ("tera_wasserburg", "Tera–Wasserburg"),
        ):
            button = QtWidgets.QToolButton()
            button.setText(label)
            button.setCheckable(True)
            button.setProperty("modeToggle", True)
            button.setChecked(key == "wetherill")
            button.clicked.connect(callback)
            buttons[key] = button
        container = self._segmented_buttons(list(buttons.values()))
        group = QtWidgets.QButtonGroup(container)
        group.setExclusive(True)
        for button in buttons.values():
            group.addButton(button)
        return container, buttons

    def _segmented_buttons(self, buttons: list[QtWidgets.QToolButton]) -> QtWidgets.QWidget:
        """A full-width control with equally sized segments."""
        row = QtWidgets.QWidget(self)
        layout = QtWidgets.QGridLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        for column, button in enumerate(buttons):
            button.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Fixed)
            layout.addWidget(button, 0, column)
            button.ensurePolished()
        # Native hints include extra button chrome. Keep the text and the
        # mode-toggle's 6 px padding on each side within the 230 px panel.
        minimum = max(button.fontMetrics().horizontalAdvance(button.text()) for button in buttons) + 12
        for column, button in enumerate(buttons):
            button.setMinimumWidth(minimum)
            layout.setColumnStretch(column, 1)
        return row

    @staticmethod
    def _hairline() -> QtWidgets.QFrame:
        line = QtWidgets.QFrame()
        line.setObjectName("PanelHairline")
        line.setFrameShape(QtWidgets.QFrame.Shape.HLine)
        line.setFixedHeight(1)
        return line

    def set_mouse_mode_buttons(self, mode: str) -> None:
        """Show the shared select, pan or zoom mode on the concordia panel."""
        for buttons in self._mouse_button_sets:
            for key, button in buttons.items():
                with QtCore.QSignalBlocker(button):
                    button.setChecked(key == mode)

    def _mouse_mode_clicked(self, mode: str) -> None:
        self.set_interaction_mode(mode)
        self.set_mouse_mode_buttons(mode)
        self.mouseModeRequested.emit(mode)

    def _popover(self, text, content):
        button = _PopoverButton()
        button.setText(text)
        button.setPopupMode(QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QtWidgets.QMenu(button)
        action = QtWidgets.QWidgetAction(menu)
        action.setDefaultWidget(content)
        menu.addAction(action)
        button.setMenu(menu)
        return button

    def _samples_popover(self, kind):
        content = QtWidgets.QWidget()
        box = QtWidgets.QVBoxLayout(content)
        row = self._create_spot_bulk_buttons()
        row.itemAt(1).widget().setText("None")
        glasses = self._create_glass_button()
        glasses.setMinimumWidth(glasses.sizeHint().width())
        row.addWidget(glasses)
        box.addLayout(row)
        area = self._create_sample_chips(kind)
        box.addWidget(area)
        button = _SamplesButton()
        button.setText("Samples 0/0")
        button.samples_popup = _SamplesPopup(button, content, area)
        button.clicked.connect(lambda checked=False: button.showMenu())
        area.menu_button = button
        return button, area

    def _fit_popover(self, kind):
        panel = self._fit_panel(kind)
        # The original option form and toggle stay connected to the fit worker.
        content = QtWidgets.QWidget()
        box = QtWidgets.QVBoxLayout(content)
        box.addWidget(panel.fit_button)
        options = panel.options_button.menu()
        form = options.actions()[0].defaultWidget()
        # Keep the original options action alive for the panel lifetime.
        form.setParent(content)
        box.addWidget(form)
        form.show()
        panel.options_button.hide()
        panel.hide()
        button = self._popover("Fit", content)
        button.setCheckable(True)
        panel.fit_button.toggled.connect(button.setChecked)
        panel.fit_button.toggled.connect(lambda: self._update_fit_status(kind))
        button.setChecked(panel.fit_button.isChecked())
        panel.readout.textChanged.connect(lambda: self._update_fit_status(kind))
        panel.recordsChanged.connect(lambda: self._update_fit_status(kind))
        return button

    def _toolbar_segment(self, buttons):
        row = QtWidgets.QWidget()
        box = QtWidgets.QHBoxLayout(row)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        for button in buttons.values():
            button.setMinimumWidth(0)
            button.setStyleSheet("padding: 3px 5px;")
            box.addWidget(button)
        return row

    def _canvas_controls(self, toolbar, kind):
        mouse = {}
        group = QtWidgets.QButtonGroup(toolbar)
        for mode in ("select", "pan", "zoom"):
            button = QtWidgets.QToolButton()
            button.setText(mode.title())
            button.setCheckable(True)
            button.setChecked(mode == "select")
            button.setProperty("modeToggle", True)
            button.setToolTip(("Drag: select (Shift adds, Cmd/Ctrl toggles)" if mode == "select" else
                               f"Drag: {mode}; Shift+drag: select") + " · Space+drag or middle-drag: pan")
            command = "Cmd" if sys.platform == "darwin" else "Ctrl"
            button.setToolTip(button.toolTip() + "\n" +
                f"Scroll: pan · Pinch, wheel or {command}+scroll: zoom · Double-click: reset view · "
                "Right-click: hide/show · H hide · Shift+H show all · Esc clear")
            button.clicked.connect(lambda checked=False, mode=mode: self._mouse_mode_clicked(mode))
            group.addButton(button)
            mouse[mode] = button
        self._mouse_button_sets.append(mouse)
        if kind == "spot":
            self.mouse_mode_buttons = mouse
        else:
            self.depth_mouse_mode_buttons = mouse
        toolbar.add_control(self._toolbar_segment(mouse), "Mouse")
        axes = {}
        group = QtWidgets.QButtonGroup(toolbar)
        for mode in ("xy", "x", "y"):
            button = QtWidgets.QToolButton()
            button.setText(mode.upper())
            button.setCheckable(True)
            button.setChecked(mode == "xy")
            button.setProperty("modeToggle", True)
            button.setToolTip(f"Zoom {mode.upper()} axes; pan always moves both axes")
            button.clicked.connect(lambda checked=False, mode=mode: self.set_zoom_mode(mode))
            group.addButton(button)
            axes[mode] = button
        self._zoom_button_sets.append(axes)
        toolbar.add_control(self._toolbar_segment(axes), "Zoom axes", priority=5)
        toolbar.add_separator()
        grid = QtWidgets.QToolButton()
        grid.setText("Grid")
        grid.setCheckable(True)
        grid.setChecked(self._concordia_grid)
        grid.toggled.connect(self.set_concordia_grid)
        self._grid_buttons.append(grid)
        toolbar.add_control(grid, "Grid", priority=4)
        sigma = QtWidgets.QToolButton()
        sigma.setText("2σ")
        sigma.setCheckable(True)
        sigma.setChecked(True)
        sigma.setProperty("modeToggle", True)
        sigma.setToolTip("Displayed uncertainty level (concordia ellipses and weighted dates use 2σ)")
        sigma.clicked.connect(self.sigmaRequested)
        self._sigma_buttons.append(sigma)
        toolbar.add_control(sigma, "Uncertainty", priority=6)
        reset = QtWidgets.QToolButton()
        reset.setText("Reset")
        reset.clicked.connect(lambda: getattr(self, kind + "_concordia").restore_default_view())
        toolbar.add_control(reset, "Reset view", priority=3)

    def _focus_control(self, toolbar):
        button = QtWidgets.QToolButton()
        button.setText("Focus")
        button.setCheckable(True)
        button.setToolTip("Fold or restore the workflow rail and inspector (Cmd/Ctrl+Shift+F)")
        button.toggled.connect(self.focusRequested.emit)
        self._focus_buttons.append(button)
        toolbar.add_control(button, "Focus")

    def set_focus_checked(self, enabled: bool) -> None:
        """Reflect the containing viewer's Focus preference on both pages."""
        for button in self._focus_buttons:
            with QtCore.QSignalBlocker(button):
                button.setChecked(enabled)

    def set_sigma_level(self, sigma_level: int) -> None:
        """Reflect the viewer's uncertainty display toggle on both toolbars."""
        for button in self._sigma_buttons:
            with QtCore.QSignalBlocker(button):
                button.setChecked(sigma_level == 2)
                button.setText(f"{sigma_level}σ")

    def _status_line(self, kind):
        command = "Cmd" if sys.platform == "darwin" else "Ctrl"
        gestures = (
            f"Drag: select (Shift adds, {command} toggles) · Space+drag or middle-drag: pan · "
            f"Scroll: pan · Pinch, wheel or {command}+scroll: zoom · Double-click: reset view · "
            "Right-click: hide/show · H/E hide · Shift+H show all · 0 fit view · Esc clear")
        content = QtWidgets.QLabel(gestures)
        content.setWordWrap(True)
        content.setFixedWidth(300)
        content.setMargin(8)
        help_button = self._popover("?", content)
        help_button.setToolTip(gestures)
        help_button.setAccessibleName("Plot gestures")
        getattr(self, kind + "_toolbar").add_control(help_button, "Plot gestures")
        age = QtWidgets.QLabel()
        age.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        age.setWordWrap(True)
        age.setMinimumWidth(0)
        age.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)
        age.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse |
                                    QtCore.Qt.TextInteractionFlag.TextSelectableByKeyboard)
        fit = QtWidgets.QLabel("Fit off")
        fit.setWordWrap(True)
        fit.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        fit.setSizePolicy(QtWidgets.QSizePolicy.Policy.Preferred, QtWidgets.QSizePolicy.Policy.Preferred)
        fit.setTextInteractionFlags(age.textInteractionFlags())
        details = QtWidgets.QToolButton()
        details.setText("details")
        details.setStyleSheet("padding: 2px 4px; min-height: 0px;")
        details.setFixedHeight(24)
        details.clicked.connect(lambda: self._show_readout_details(kind))
        line = _ConcordiaStatus(age, fit, details)
        setattr(self, kind + "_age_label", age)
        setattr(self, kind + "_fit_label", fit)
        setattr(self, kind + "_status_line", line)
        return line

    def _update_fit_status(self, kind):
        label = getattr(self, kind + "_fit_label", None)
        if label is None:
            return
        panel = self.fit_panels[kind]
        parts = []
        for record in panel.records:
            fields = [str(record.get("label", "Fit"))]
            suffix = "_1s_with_decay" if record.get("decay_uncertainty_included") else "_1s"
            for which in ("lower", "upper"):
                age = record.get(which + "_age_ma", np.nan)
                if np.isfinite(age):
                    value = format_value_with_uncertainty(age, 2 * record.get(which + "_age" + suffix, np.nan))
                    fields.append(f"{which} {value} Ma")
            fields.append(f"MSWD {format_mswd(record.get('mswd', np.nan))}")
            fields.append(f"bootstrap {record.get('bootstrap_resamples', 0)}/{record.get('requested_resamples', panel.resamples.value())}")
            parts.append(" · ".join(fields))
        label.setText((("Fit off · " if not panel.fit_button.isChecked() else "") + "; ".join(parts)) if parts else (panel.readout.toPlainText().split("\n")[0]
                                                       if panel.fit_button.isChecked() else "Fit off"))
        label.setToolTip(panel.readout.toPlainText())
        getattr(self, kind + "_status_line").reflow()

    def _show_readout_details(self, kind):
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("Dates and fit details")
        dialog.resize(620, 380)
        box = QtWidgets.QVBoxLayout(dialog)
        readout = QtWidgets.QPlainTextEdit()
        readout.setReadOnly(True)
        def update():
            readout.setPlainText(getattr(self, kind + "_age_label").toolTip() + "\n\n" +
                                 self.fit_panels[kind].readout.toPlainText())
        update()
        self.fit_panels[kind].readout.textChanged.connect(update)
        self._readout_timer.timeout.connect(update)
        box.addWidget(readout)
        dialog.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose)
        def closed():
            self.fit_panels[kind].readout.textChanged.disconnect(update)
            self._readout_timer.timeout.disconnect(update)
        dialog.finished.connect(closed)
        dialog.show()

    def create_spot_concordia_page(self) -> QtWidgets.QWidget:
        """Full-width concordia with one responsive toolbar and a status line."""
        page = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        toolbar = self.spot_toolbar = _ConcordiaToolbar()
        layout.addWidget(toolbar)
        diagram_group = QtWidgets.QButtonGroup(page)
        self.spot_diagram_buttons = {}
        for key, label, tip in (("wetherill", "Wetherill", "Wetherill concordia"),
                                ("tera_wasserburg", "T–W", "Tera–Wasserburg concordia")):
            button = QtWidgets.QToolButton()
            button.setText(label)
            button.setToolTip(tip)
            button.setCheckable(True)
            button.setProperty("modeToggle", True)
            button.setChecked(key == "wetherill")
            button.clicked.connect(self.refresh_spot_concordia)
            diagram_group.addButton(button)
            self.spot_diagram_buttons[key] = button
        colour_group = QtWidgets.QButtonGroup(page)
        self.spot_colour_buttons = {}
        saved_colour = (self._settings.value("review_spot_colour_v1", "sample", type=str)
                        if self._settings is not None else "sample")
        if saved_colour not in {"sample", "spot", "single"}:
            saved_colour = "sample"
        for key, label in (("sample", "Sample"), ("spot", "Spot"), ("single", "Single")):
            button = QtWidgets.QToolButton()
            button.setText(label)
            button.setCheckable(True)
            button.setProperty("modeToggle", True)
            button.setChecked(key == saved_colour)
            button.clicked.connect(lambda checked=False, key=key: self.set_spot_colour_mode(key))
            colour_group.addButton(button)
            self.spot_colour_buttons[key] = button
        toolbar.add_control(self._toolbar_segment(self.spot_diagram_buttons), "Diagram")
        colours = QtWidgets.QWidget()
        box = QtWidgets.QVBoxLayout(colours)
        for button in self.spot_colour_buttons.values():
            box.addWidget(button)
        self.reset_colours_button = QtWidgets.QPushButton("Reset all colours")
        self.reset_colours_button.clicked.connect(self.resetColoursRequested)
        box.addWidget(self.reset_colours_button)
        self.spot_colour_menu = self._popover("Colour: " + saved_colour.title(), colours)
        toolbar.add_control(self.spot_colour_menu, "Colour", priority=2)
        toolbar.add_separator()
        self._canvas_controls(toolbar, "spot")
        toolbar.add_stretch()
        samples, self.spot_sample_chips = self._samples_popover("spot")
        toolbar.add_control(samples, "Samples")
        self.spot_chooser_section = _PopoverContent()
        self.spot_chooser_section.setMinimumSize(320, 340)
        chooser_layout = QtWidgets.QVBoxLayout(self.spot_chooser_section)
        chooser_layout.setContentsMargins(0, 0, 0, 0)
        chooser_layout.setSpacing(4)
        header = QtWidgets.QHBoxLayout()
        header.setSpacing(2)
        spots_title = QtWidgets.QLabel("Spots")
        spots_title.setObjectName("SectionTitle")
        header.addWidget(spots_title)
        self.spot_count_label = QtWidgets.QLabel("")
        self.spot_count_label.setObjectName("SecondaryText")
        self.spot_count_label.setMinimumWidth(0)
        self.spot_count_label.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored,
                                            QtWidgets.QSizePolicy.Policy.Preferred)
        header.addWidget(self.spot_count_label, 1)
        for text, callback, tip in (("All", lambda: self.set_all_spot_choices(True), "Show every spot"),
                                    ("Clear", self.clear_spot_choices, "Show no spots")):
            button = QtWidgets.QPushButton(text)
            button.setToolTip(tip)
            button.setStyleSheet("padding: 2px 6px;")
            button.setSizePolicy(QtWidgets.QSizePolicy.Policy.Fixed, QtWidgets.QSizePolicy.Policy.Fixed)
            button.clicked.connect(callback)
            header.addWidget(button)
        actions = self._selection_actions("spot")
        actions.setText("⋯")
        actions.setToolTip("Selection actions")
        actions.setStyleSheet("QToolButton::menu-indicator { image: none; width: 0; }")
        header.addWidget(actions)
        chooser_layout.addLayout(header)
        self.spot_filter = QtWidgets.QLineEdit()
        self.spot_filter.setMinimumWidth(0)
        self.spot_filter.setPlaceholderText("Filter spots…")
        self.spot_filter.textChanged.connect(self.filter_spot_choices)
        self.spot_group_toggle = self._group_button("chooser")
        filter_row = QtWidgets.QHBoxLayout()
        filter_row.setSpacing(4)
        filter_row.addWidget(self.spot_group_toggle)
        self.spot_glasses_toggle = self._create_glass_button()
        filter_row.addWidget(self.spot_glasses_toggle)
        filter_row.addStretch(1)
        chooser_layout.addLayout(filter_row)
        chooser_layout.addWidget(self.spot_filter)
        self.spot_choice_list = QtWidgets.QListWidget()
        self.spot_choice_list.setTextElideMode(QtCore.Qt.TextElideMode.ElideMiddle)
        self.spot_choice_list.itemChanged.connect(self._chooser_include_changed)
        self.spot_choice_tree, self.spot_choice_group_model = self._create_grouped_view()
        self.spot_choice_tree.model().setSortRole(QtCore.Qt.ItemDataRole.DisplayRole)
        self.spot_choice_tree.setHeaderHidden(True)
        self.spot_choice_tree.setIndentation(14)
        self.spot_choice_tree.setTextElideMode(QtCore.Qt.TextElideMode.ElideMiddle)
        self.spot_choice_tree.header().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.Stretch)
        self._chooser_stack = QtWidgets.QStackedWidget()
        # The chooser has its own bounded popup, outside the canvas layout.
        self._chooser_stack.setMinimumHeight(180)
        self._chooser_stack.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding,
                                           QtWidgets.QSizePolicy.Policy.Ignored)
        self._chooser_stack.addWidget(self.spot_choice_list)
        self._chooser_stack.addWidget(self.spot_choice_tree)
        self._chooser_stack.setCurrentIndex(int(self.spot_group_toggle.isChecked()))
        self.spot_group_toggle.toggled.connect(lambda checked: self._switch_group_view(self._chooser_stack, checked))
        chooser_layout.addWidget(self._chooser_stack, 1)

        # In Studio the Spots tree is the chooser; this summary takes its place.
        self.spot_summary_button = QtWidgets.QToolButton()
        self.spot_summary_button.setObjectName("SpotSummaryLink")
        self.spot_summary_button.setToolButtonStyle(QtCore.Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.spot_summary_button.setAutoRaise(True)
        self.spot_summary_button.setToolTip("Choose the spots to display in the Spots list")
        self.spot_summary_button.clicked.connect(self.chooserRequested)
        self.spot_summary_button.hide()
        self.spot_summary_button.setParent(page)

        self.spot_spots_button = self._popover("Spots", self.spot_chooser_section)
        toolbar.add_control(self.spot_spots_button, "Spots", priority=1)
        self.spot_fit_button = self._fit_popover("spot")
        toolbar.add_control(self.spot_fit_button, "Fit")
        self._focus_control(toolbar)
        self.spot_concordia = ConcordiaReviewWidget()
        self.spot_concordia.rangeSettled.connect(self.fit_panels["spot"]._draw_records)
        self.spot_concordia.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding,
                                         QtWidgets.QSizePolicy.Policy.Ignored)
        layout.addWidget(self.spot_concordia, 1)
        layout.addWidget(self._status_line("spot"))
        self.spot_card = SpotInfoCard(self.spot_concordia)
        self.spot_card.set_expanded(self._settings.value("review_spot_card_expanded_v1", False, type=bool)
                                    if self._settings is not None else False)
        self.spot_card.expansionChanged.connect(self._spot_card_expansion_changed)
        self.spot_card.showSignalRequested.connect(self.showSignalRequested)
        self.spot_card.excludeToggled.connect(lambda name, excluded: self.set_spot_excluded({name}, excluded))
        self.spot_card.close_button.clicked.connect(self._dismiss_spot_card)
        self.spot_concordia.installEventFilter(self)
        return page

    def _dismiss_spot_card(self):
        self._card_dismissed = True
        self.spot_card.hide()

    def _spot_card_expansion_changed(self, expanded):
        if self._settings is not None:
            self._settings.setValue("review_spot_card_expanded_v1", expanded)
        self._position_spot_card()

    def _position_spot_card(self):
        """Avoid the legend and selected ellipse, retaining the chosen corner."""
        plot, card = self.spot_concordia, self.spot_card
        card.setFont(self.spot_age_label.font())
        expanded = card.more_button.isChecked()
        card.layout().invalidate()
        card.resize(min(300 if expanded else 240, max(1, plot.width() - 20)),
                    min(260 if expanded else card.sizeHint().height(), max(1, plot.height() - 20)))
        key = (self._card_selection, plot.size(), card.size())
        if key != self._card_anchor_key:
            self._card_anchor_key = key
            obstacles = []
            if plot._legend is not None:
                # Resizing a hidden tab can position the card before the
                # canvas's deferred label pass positions its legend.
                plot._position_sample_legend()
                obstacles.append(plot.mapFromScene(plot._legend.sceneBoundingRect()).boundingRect())
            if plot._plot_item is not None:
                vb = plot._plot_item.vb
                for name, ellipse, _color in plot._ellipses:
                    if name in self._card_selection and ellipse.isVisible():
                        x, y = ellipse.getData()
                        bounds = QtCore.QRectF(QtCore.QPointF(float(np.min(x)), float(np.min(y))),
                                              QtCore.QPointF(float(np.max(x)), float(np.max(y))))
                        obstacles.append(plot.mapFromScene(vb.mapViewToScene(bounds)).boundingRect())
            point = next((p for p in plot._points if p[0] in self._card_selection), None)
            preferred = (True, True)
            if point is not None and plot._plot_item is not None:
                scene = plot._plot_item.vb.mapViewToScene(QtCore.QPointF(point[1], point[2]))
                centre = plot.mapFromScene(scene)
                preferred = (centre.x() < plot.width()/2, centre.y() < plot.height()/2)

            def overlap(corner):
                right, bottom = corner
                box = QtCore.QRect(plot.width() - card.width() - 10 if right else 10,
                                   plot.height() - card.height() - 10 if bottom else 10,
                                   card.width(), card.height())
                intersections = [box.intersected(obstacle) for obstacle in obstacles]
                return sum(r.width() * r.height() for r in intersections), corner != preferred

            self._card_corner = min(((True, True), (False, True), (True, False), (False, False)),
                                    key=overlap)
        right, bottom = self._card_corner
        card.move(max(0, plot.width() - card.width() - 10) if right else 10,
                  max(0, plot.height() - card.height() - 10) if bottom else 10)
        card.raise_()

    def create_depth_concordia_page(self) -> QtWidgets.QWidget:
        """Full-width depth concordia with acquisition and fit popovers."""
        page = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        toolbar = self.depth_toolbar = _ConcordiaToolbar()
        layout.addWidget(toolbar)
        self.depth_spot_combo = StyledComboBox(elide_mode=QtCore.Qt.TextElideMode.ElideMiddle)
        self.depth_spot_combo.setMinimumContentsLength(8)
        self.depth_spot_combo.setMaximumWidth(145)
        self.depth_spot_combo.setSizeAdjustPolicy(QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.depth_spot_combo.currentTextChanged.connect(self.depth_spot_combo.setToolTip)
        self.depth_spot_combo.currentIndexChanged.connect(self._depth_spot_changed)
        toolbar.add_control(self.depth_spot_combo, "Focused acquisition")
        self.depth_glasses_toggle = self._create_glass_button()
        toolbar.add_control(self.depth_glasses_toggle, "Glasses", priority=1)
        diagram, self.depth_diagram_buttons = self.create_diagram_buttons(self.refresh_depth_concordia)
        self.depth_diagram_buttons["tera_wasserburg"].setText("T–W")
        # Remove the caption used by the previous options column.
        diagram.hide()
        diagram.setParent(page)
        self._depth_diagram_group = QtWidgets.QButtonGroup(page)
        for button in self.depth_diagram_buttons.values():
            self._depth_diagram_group.addButton(button)
        toolbar.add_control(self._toolbar_segment(self.depth_diagram_buttons), "Diagram", priority=1)
        self.depth_colormap_combo = StyledComboBox()
        self.depth_colormap_combo.setToolTip("Colour map for depth / signal time")
        self.depth_colormap_combo.addItems([name for name in (
            "plasma", "viridis", "inferno", "magma", "cividis", "turbo", "CET-L1", "CET-L2")
            if name in set(pg.colormap.listMaps())])
        saved_map = self._settings.value("review_depth_colormap_v1", "plasma", type=str) if self._settings else "plasma"
        self.depth_colormap_combo.setCurrentIndex(max(0, self.depth_colormap_combo.findText(saved_map)))
        self.depth_colormap_combo.currentTextChanged.connect(self.set_depth_colormap)
        toolbar.add_control(self.depth_colormap_combo, "Colour map", priority=2)
        toolbar.add_separator()
        self._canvas_controls(toolbar, "depth")
        toolbar.add_stretch()
        samples, self.depth_sample_chips = self._samples_popover("depth")
        toolbar.add_control(samples, "Samples", priority=1)
        content = QtWidgets.QWidget()
        box = QtWidgets.QVBoxLayout(content)
        self.depth_choice_tree, self.depth_choice_group_model = self._create_grouped_view()
        self.depth_choice_tree.setHeaderHidden(True)
        self.depth_choice_tree.setMinimumSize(300, 220)
        box.addWidget(self.depth_choice_tree)
        box.addLayout(self._create_spot_bulk_buttons())
        actions = self._selection_actions("depth")
        actions.setText("Actions")
        toolbar.add_control(actions, "Selection actions", priority=1)
        self.depth_spots_button = self._popover("Spots", content)
        toolbar.add_control(self.depth_spots_button, "Spots", priority=1)
        self.depth_fit_button = self._fit_popover("depth")
        toolbar.add_control(self.depth_fit_button, "Fit")
        self._focus_control(toolbar)
        self.depth_concordia = ConcordiaReviewWidget()
        self.depth_concordia.rangeSettled.connect(self.fit_panels["depth"]._draw_records)
        self.depth_concordia.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding,
                                          QtWidgets.QSizePolicy.Policy.Ignored)
        layout.addWidget(self.depth_concordia, 1)
        layout.addWidget(self._status_line("depth"))
        return page

    @staticmethod
    def selected_diagram(
        buttons: dict[str, QtWidgets.QToolButton],
    ) -> str:
        """Return the checked concordia coordinate system."""
        for key, button in buttons.items():
            if button.isChecked():
                return key
        return "wetherill"

    def apply_theme(self, theme: ThemeSpec) -> None:
        """Theme and redraw both embedded concordia canvases."""
        self._theme = theme
        fill = theme_color(theme.glass_strong)
        fill.setAlpha(232)
        self.spot_card.setStyleSheet(
            f"QFrame#SpotInfoCard {{ background: rgba({fill.red()}, {fill.green()}, {fill.blue()}, 232); "
            f"border: 1px solid {theme.input_border}; border-radius: 9px; }}")
        self.results_model.review_theme = self.depth_model.review_theme = theme
        self._update_exclusion_styles()
        self.refresh_spot_concordia()
        self.refresh_depth_concordia()

    def active_concordia(self) -> ConcordiaReviewWidget | None:
        """Return the concordia canvas represented by the current result tab."""
        current = self.tabs.currentWidget()
        if current is self.spot_concordia_page:
            return self.spot_concordia
        if current is self.depth_concordia_page:
            return self.depth_concordia
        # When the plot mode is switched directly to Final or Depth, use the
        # corresponding review canvas even before its tab is opened.
        return None

    def set_zoom_mode(self, mode: str) -> None:
        """Forward zoom-axis changes to the visible concordia canvas."""
        for target in (self.spot_concordia, self.depth_concordia):
            target.set_zoom_mode(mode)
        for buttons in self._zoom_button_sets:
            for key, button in buttons.items():
                with QtCore.QSignalBlocker(button):
                    button.setChecked(key == mode)

    def zoom_mode(self) -> str:
        """Return the visible concordia zoom mode, or the default."""
        target = self.active_concordia()
        return target.zoom_mode() if target is not None else "xy"

    def set_interaction_mode(self, mode: str) -> None:
        """Share the select, pan or zoom mode across both concordia canvases."""
        for canvas in (self.spot_concordia, self.depth_concordia):
            canvas.set_interaction_mode(mode)
        self.set_mouse_mode_buttons(self.spot_concordia.interaction_mode())
        if self._settings is not None:
            self._settings.setValue("review_concordia_mouse_v2", self.spot_concordia.interaction_mode())

    def set_concordia_grid(self, visible: bool) -> None:
        """Apply both concordia grids and remember this viewer preference."""
        self._concordia_grid = bool(visible)
        for button in self._grid_buttons:
            with QtCore.QSignalBlocker(button):
                button.setChecked(visible)
        for canvas in (self.spot_concordia, self.depth_concordia):
            canvas.set_grid_visible(visible)
        if self._settings is not None:
            self._settings.setValue("review_concordia_grid_v1", self._concordia_grid)
        self.concordiaGridChanged.emit(self._concordia_grid)

    def concordia_grid(self) -> bool:
        """Return the viewer's shared concordia grid preference."""
        return self._concordia_grid

    def interaction_mode(self) -> str:
        """Return the visible concordia interaction mode, or the default."""
        target = self.active_concordia()
        return target.interaction_mode() if target is not None else "zoom"

    def supports_select_mode(self) -> bool:
        """Return whether the active result canvas supports spot selection."""
        target = self.active_concordia()
        return target is not None and target.supports_select_mode()

    def restore_default_view(self) -> None:
        """Restore the current concordia view without changing table state."""
        target = self.active_concordia()
        if target is not None:
            target.restore_default_view()

    def filter_spot_choices(self, text: str) -> None:
        """Hide non-matching spot selectors without changing selections."""
        query = text.strip().casefold()
        blocker = QtCore.QSignalBlocker(self.spot_choice_list)
        for index in range(self.spot_choice_list.count()):
            item = self.spot_choice_list.item(index)
            sample = getattr(self, "_spot_samples", {}).get(item.text(), "")
            item.setHidden(not any(query in value.casefold() for value in (item.text(), sample)))
        del blocker
        syncing = self._syncing_selection
        self._syncing_selection = True
        try:
            self.spot_choice_tree.model().set_spot_filter(text)
        finally:
            self._syncing_selection = syncing
        if not syncing:
            self.set_selected_spots(self.selected_spots, origin=self.spot_choice_list)

    def set_all_spot_choices(self, checked: bool) -> None:
        """Include all non-glass spots and glasses per the toggle.

        False retains the legacy action of excluding filtered chooser spots;
        clear_spot_choices() excludes every spot regardless of the filter.
        """
        if checked:
            glasses = self._glass_spot_names()
            self._depth_sample_choices = True
            self.set_selected_spots(set())
            self._set_spot_inclusions({name: self._show_glasses or name not in glasses
                                       for name in self.include_flags})
        else:
            view = self.spot_choice_tree if self.spot_group_toggle.isChecked() else self.spot_choice_list
            self.set_spot_included(self._visible_spot_names(view), False)

    def _ensure_fit_canvas(self, kind):
        """Materialise a deferred page when a fit explicitly needs its ratios."""
        pending = self._pending_concordia_refresh.pop(kind, None)
        if pending is None:
            return
        lazy, preparing = self._lazy_concordia, getattr(self, "_preparing_fit_canvas", False)
        self._lazy_concordia, self._preparing_fit_canvas = False, True
        try:
            getattr(self, "refresh_" + kind + "_concordia")(**pending)
        finally:
            self._lazy_concordia, self._preparing_fit_canvas = lazy, preparing

    def _defer_concordia_refresh(self, kind, reset_view, inclusions_only):
        if not self._lazy_concordia or self.tabs.currentWidget() is getattr(self, kind + "_concordia_page"):
            return False
        previous = self._pending_concordia_refresh.get(kind)
        self._pending_concordia_refresh[kind] = dict(
            reset_view=reset_view or bool(previous and previous["reset_view"]),
            inclusions_only=inclusions_only and (previous is None or previous["inclusions_only"]))
        return True

    def refresh_spot_concordia(
        self, *, reset_view: bool = False, inclusions_only: bool = False,
    ) -> None:
        """Refresh the checked spot means, reusing geometry for inclusion changes."""
        # Visibility edits update retained items immediately, including their
        # logical point list used by linked tables. Full hidden redraws wait.
        if not inclusions_only and self._defer_concordia_refresh("spot", reset_view, inclusions_only):
            return
        if self._theme is None:
            return
        selected_names = {name for name, included in self.include_flags.items() if included}
        if inclusions_only:
            self.spot_concordia.set_included_spots(selected_names)
        else:
            self.spot_concordia.show_data(
                self._spot_frame,
                source_frame=self._spot_frame,
                diagram=self.selected_diagram(self.spot_diagram_buttons),
                kind="spot",
                include_calibration_uncertainty=self._include_calibration_uncertainty,
                theme=self._theme,
                reset_view=reset_view,
                colour_mode=self.spot_colour_mode(),
                included_spots=selected_names,
            )
        self._readout_timer.start(0)
        self._schedule_fits()

    def refresh_colours(self):
        """Repaint sample chips, concordias and existing fitted overlays."""
        self._rebuild_sample_chips()
        for canvas in (self.spot_concordia, self.depth_concordia):
            canvas.refresh_colours()
        for panel in self.fit_panels.values():
            panel._draw_records()

    def spot_colour_mode(self) -> str:
        """Return the spot ellipse and point colour mode."""
        return next(key for key, button in self.spot_colour_buttons.items() if button.isChecked())

    def set_spot_colour_mode(self, mode: str) -> None:
        """Choose sample, spot or single colour and remember the preference."""
        if mode not in self.spot_colour_buttons:
            return
        self.spot_colour_buttons[mode].setChecked(True)
        self.spot_colour_menu.setText("Colour: " + mode.title())
        if self._settings is not None:
            self._settings.setValue("review_spot_colour_v1", mode)
        self.refresh_spot_concordia()
        self.appearance_changed.emit()

    def set_depth_colormap(self, name: str) -> None:
        """Choose a built-in depth map, recolouring without changing the view."""
        index = self.depth_colormap_combo.findText(name)
        if index < 0:
            return
        blocker = QtCore.QSignalBlocker(self.depth_colormap_combo)
        self.depth_colormap_combo.setCurrentIndex(index)
        del blocker
        if self._settings is not None:
            self._settings.setValue("review_depth_colormap_v1", name)
        self.refresh_depth_concordia(reset_view=False)
        self.appearance_changed.emit()

    def _update_age_readout(self):
        # Three column-wise reductions; no Python loop over acquisitions.
        source = self.results_model.frame
        selected = bool(self.selected_spots)
        systems = ("206Pb/238U", "207Pb/235U", "207Pb/206Pb")
        # Final decisions supply dates; spot means supply any absent branches.
        if "spot_name" in source and "spot_name" in self._spot_frame:
            missing = [system + suffix for system in systems for suffix in (
                "_age", "_age_2e", "_age_2e_with_calibration", "_age_2e_no_calibration")
                if system + suffix not in source and system + suffix in self._spot_frame]
            if missing:
                source = source.merge(self._spot_frame[["spot_name", *missing]], on="spot_name", how="left")
        if "spot_name" in source:
            keys = source.spot_name.astype(str)
            shown = keys.map(self.include_flags).fillna(False).astype(bool)
            requested = keys.isin(self.selected_spots) if selected else shown
            mask = requested & shown & ~keys.isin(self.excluded_spots)
            frame = source.loc[mask]
            total = len(self.selected_spots) if selected else int(shown.sum())
        else:
            frame, total = source.iloc[:0], 0
        prefix = "Selected" if selected else "Included"
        count = len(frame)
        scope = f"{prefix} {count}" if count == total else f"{prefix} {count} of {total} used"
        parts, details = [scope], [scope]
        self.weighted_mean_dates = {}
        branch = "with_calibration" if self._include_calibration_uncertainty else "no_calibration"
        for system in systems:
            base = system + "_age"
            error = next((column for column in (base + "_2e_" + branch, base + "_2e") if column in frame), None)
            if base not in frame or error is None:
                continue
            result = weighted_mean_and_mswd(pd.to_numeric(frame[base], errors="coerce"),
                                            pd.to_numeric(frame[error], errors="coerce"))
            self.weighted_mean_dates[system] = result
            if result["n"]:
                value = format_value_with_uncertainty(result["weighted_mean"], result["weighted_mean_2e"])
                compact_system = system.replace("Pb", "").replace("U", "")
                parts.append(f"{compact_system} {value}")
                details.append(f"{system} {value} Ma (2σ) · MSWD {format_mswd(result['mswd'])} · n={result['n']}")
        text = " · ".join(parts) + (" Ma (2σ)" if len(parts) > 1 else " · No dates available")
        if self._blank_empty_readout and total == 0:
            text = ""
        details.append("Inverse-variance weighted means, internal 2σ uncertainties; no MSWD inflation. "
                       + "Calibration uncertainty " + ("included." if self._include_calibration_uncertainty else "excluded."))
        for label in (self.spot_age_label, self.depth_age_label):
            label.setText(text)
            label.setToolTip("\n".join(details))
        for line in (self.spot_status_line, self.depth_status_line):
            line.reflow()

    def hideEvent(self, event):
        """Stop pending fits before closing or hiding the review views."""
        self._readout_timer.stop()
        super().hideEvent(event)

    def showEvent(self, event):
        """Refresh the readout when returning to the review views."""
        self._lazy_concordia = True
        super().showEvent(event)
        self._results_tab_changed(self.tabs.currentIndex())
        self._readout_timer.start(0)

    def _depth_spot_changed(self, _index):
        self._depth_sample_choices = False
        self.refresh_depth_concordia()

    def refresh_depth_concordia(
        self, *, reset_view: bool = True, inclusions_only: bool = False,
    ) -> None:
        """Redraw corrected sweeps for the chosen depth-profile spot."""
        if self._defer_concordia_refresh("depth", reset_view, inclusions_only):
            return
        if self._theme is None:
            return
        spot_name = self.depth_spot_combo.currentText()
        source = self._depth_frame
        mask = np.ones(len(source), dtype=bool)
        if self._depth_sample_choices and "spot_name" in source:
            names = {name for name, included in self.include_flags.items() if included}
            mask = source["spot_name"].astype(str).isin(names).to_numpy()
        elif spot_name and "spot_name" in source:
            mask = source["spot_name"].astype(str).eq(spot_name).to_numpy()
        if not self._depth_sample_choices and not self.include_flags.get(spot_name, self._show_glasses
                                      if spot_name in self._glass_spot_names() else True):
            mask = np.zeros(len(source), dtype=bool)
        positions = np.flatnonzero(mask)
        selected = source.iloc[positions]
        self.depth_concordia.show_data(
            selected,
            source_frame=source,
            row_positions=positions,
            diagram=self.selected_diagram(self.depth_diagram_buttons),
            kind="depth",
            include_calibration_uncertainty=(
                self._include_calibration_uncertainty
            ),
            theme=self._theme,
            reset_view=reset_view,
            depth_colormap=self.depth_colormap_combo.currentText(),
        )
        self._schedule_fits()

    def create_table(
        self,
        *,
        include_flags: dict[str, bool] | None = None,
    ) -> tuple[QtWidgets.QTableView, DataFrameTableModel]:
        """Create one sortable table backed by a Qt proxy."""
        view = QtWidgets.QTableView()
        model = DataFrameTableModel(parent=view, include_flags=include_flags)
        proxy = _SpotReviewProxy(view) if include_flags is not None else QtCore.QSortFilterProxyModel(view)
        proxy.setSourceModel(model)
        proxy.setSortRole(QtCore.Qt.ItemDataRole.UserRole)
        view.setModel(proxy)
        view.setSortingEnabled(True)
        if include_flags is not None:
            view.sortByColumn(-1, QtCore.Qt.SortOrder.AscendingOrder)
        view.setAlternatingRowColors(True)
        view.setSelectionBehavior(
            QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows
        )
        view.setEditTriggers(
            QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers
        )
        view.setWordWrap(False)
        view.verticalHeader().setVisible(False)
        view.horizontalHeader().setStretchLastSection(False)
        # A fixed sample bounds sizing work even for wide saved reductions.
        # Qt also measures the header, so long labels retain their full width.
        view.horizontalHeader().setResizeContentsPrecision(16)
        if include_flags is None:
            view.horizontalHeader().setSectionResizeMode(
                QtWidgets.QHeaderView.ResizeMode.ResizeToContents
            )
        return view, model

    def _resize_column_slice(self):
        """Measure a bounded column batch, yielding to paints between batches."""
        if self._lazy_concordia and not self.results_table.isVisible():
            return
        # Each column samples at most 16 rows. A fixed batch also bounds Qt
        # header/geometry work independently of the width of the results frame.
        columns, self._pending_column_sizes = self._pending_column_sizes[:4], self._pending_column_sizes[4:]
        for column in columns:
            if self.results_model.headerData(column, QtCore.Qt.Orientation.Horizontal) != "TIMS":
                self.results_table.resizeColumnToContents(column)
        if self._pending_column_sizes:
            self._column_resize_timer.start(0)

    def show_results(
        self, finalized: object, *, review_flags: dict[str, str] | None = None,
        pb204_frame: pd.DataFrame | None = None,
    ) -> None:
        """Display results with cached export quantities and review annotations."""
        final_frame = getattr(finalized, "selected_results", pd.DataFrame())
        parallel_frame = getattr(finalized, "parallel_results", pd.DataFrame())
        if review_flags:
            def annotated(frame: pd.DataFrame) -> pd.DataFrame:
                if "spot_name" not in frame:
                    return frame
                return frame.assign(review_flag=frame["spot_name"].map(review_flags).fillna(""))

            final_frame = annotated(final_frame)
            parallel_frame = annotated(parallel_frame)
        # Capture acquisition order before any table or grouped-view sorting.
        self._spot_sample_order = self._sample_order(parallel_frame, final_frame)
        secondary = getattr(
            finalized,
            "secondary_standard_summary",
            pd.DataFrame(),
        )
        by_system = getattr(finalized, "reference_material_summary_by_system", pd.DataFrame())
        if not by_system.empty:
            from UPbRPy.export_table import secondary_summary_wide

            wide = secondary_summary_wide(by_system)
            secondary = wide[["sample", "n"]].copy()
            for system, prefix in (("6/38", "68"), ("7/6", "76")):
                secondary[system + " WM ±2s"] = [
                    f"{mean:.1f} ± {error:.1f}" if np.isfinite(mean) and np.isfinite(error) else ""
                    for mean, error in zip(wide[prefix + "_weighted_mean"], wide[prefix + "_weighted_mean_2e"])
                ]
                secondary[system + " accepted"] = wide[prefix + "_accepted_date"].map(
                    lambda value: f"{value:.1f}" if np.isfinite(value) else "")
                secondary[system + " offset %"] = wide[prefix + "_offset_percent"].map(
                    lambda value: f"{value:+.2f}" if np.isfinite(value) else "")
        retained_selection = set(self.selected_spots)
        self._syncing_selection = True
        display = results_display_frame(final_frame, parallel_frame, pb204_frame)
        display = self._tims_display_frame(display)
        self._set_results_frame(display)
        self._style_key_columns()
        sort_column = next((display.columns.get_loc(name) + 1
                            for name in ("sample", "spot_name") if name in display), -1)
        self.results_table.sortByColumn(sort_column, QtCore.Qt.SortOrder.AscendingOrder)
        # Data replacement can change column widths. Review checkboxes cannot.
        # Header text must fit immediately, including before the first event
        # turn. Row sampling remains deferred and bounded below.
        header = self.results_table.horizontalHeader()
        metrics = header.fontMetrics()
        for column in range(self.results_model.columnCount()):
            label = str(self.results_model.headerData(column, QtCore.Qt.Orientation.Horizontal) or "")
            if label != "TIMS":
                header.resizeSection(column, max(header.sectionSize(column), metrics.horizontalAdvance(label)+28))
        self._pending_column_sizes = list(range(self.results_model.columnCount()))
        self._column_resize_timer.start(0)
        self.secondary_model.set_frame(secondary)
        self._spot_frame = parallel_frame.copy()
        decision = getattr(finalized, "decision", None)
        self._age_transition_ma = float(getattr(decision, "age_transition_ma", 1000.0) or 1000.0)
        method = getattr(decision, "common_pb_method", "none")
        uncertainty = getattr(
            decision,
            "include_calibration_uncertainty",
            True,
        )
        self._include_calibration_uncertainty = bool(uncertainty)
        self.summary_label.setText(
            f"{len(final_frame):,} spots · common-Pb method {method} · "
            f"calibration uncertainty {'included' if uncertainty else 'excluded'}"
        )
        spot_names = list(dict.fromkeys(name for frame in (final_frame, self._spot_frame)
                                      if "spot_name" in frame
                                      for name in frame["spot_name"].dropna().astype(str)))
        self._spot_samples = self._sample_names(self.results_model.frame, self._spot_frame)
        glass_spots = self._glass_spot_names()
        retained_flags = {name: self.include_flags.get(
            name, self._show_glasses if name in glass_spots else True) for name in dict.fromkeys([*spot_names, *self._sample_names(self._depth_frame)])}
        self.include_flags.clear()
        self.include_flags.update(retained_flags)
        self._update_glass_buttons()
        self.spot_concordia.set_spot_context(self._spot_frame, final_frame, self.include_flags)
        self.spot_choice_list.blockSignals(True)
        self.spot_choice_list.clear()
        self._choice_items = {}
        for spot_name in dict.fromkeys(spot_names):
            item = QtWidgets.QListWidgetItem(spot_name)
            item.setToolTip(spot_name)
            item.setFlags(item.flags() | QtCore.Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                QtCore.Qt.CheckState.Checked if self.include_flags[spot_name] else QtCore.Qt.CheckState.Unchecked
            )
            self.spot_choice_list.addItem(item)
            self._choice_items[spot_name] = item
        self.spot_choice_list.blockSignals(False)
        self._build_grouped_views()
        self._update_exclusion_styles()
        self._rebuild_sample_chips()
        self._syncing_selection = False
        self.filter_spot_choices(self.spot_filter.text())
        self.set_selected_spots(retained_selection)
        self.refresh_spot_concordia(reset_view=True)
        self.refresh_depth_concordia()
        self._update_spot_count()
        self.includedSpotsChanged.emit()
        if self.tabs.currentWidget() not in (
            self.results_page,
            self.secondary_page,
            self.spot_concordia_page,
        ):
            self.tabs.setCurrentWidget(self.results_page)

    def show_depth_profile(
        self,
        depth_profile: pd.DataFrame,
        spot_name: str | None,
        *,
        include_calibration_uncertainty: bool = True,
    ) -> None:
        """Review the useful sweep-wise columns for one selected spot."""
        header = self.depth_table.horizontalHeader()
        # Avoid sizing every column once on reset and again on tab exposure.
        # Restore the same automatic sizing policy after the table is installed.
        header.setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.Interactive)
        try:
            self._include_calibration_uncertainty = bool(
                include_calibration_uncertainty
            )
            self._depth_sample_order = self._sample_order(depth_profile)
            selected = pd.DataFrame(depth_profile, copy=False)
            if spot_name and "spot_name" in selected:
                selected = selected[selected["spot_name"].eq(spot_name)]
            review_columns = [
                column
                for column in ("sample", "spot_name", "signal_relative_time")
                if column in selected.columns
            ]
            for ratio in ("206Pb/238U", "207Pb/206Pb", "208Pb/232Th"):
                ratio_column = f"{ratio}_fractionation_corrected"
                if ratio_column in selected.columns:
                    review_columns.append(ratio_column)
                    uncertainty_column = ConcordiaReviewWidget.uncertainty_column(
                        selected,
                        ratio_column,
                        self._include_calibration_uncertainty,
                    )
                    if uncertainty_column:
                        review_columns.append(uncertainty_column)
            for ratio in ("206Pb/238U", "207Pb/206Pb", "208Pb/232Th"):
                age_column = f"{ratio}_age"
                if age_column in selected.columns:
                    review_columns.append(age_column)
                    uncertainty_column = ConcordiaReviewWidget.uncertainty_column(
                        selected,
                        age_column,
                        self._include_calibration_uncertainty,
                    )
                    if uncertainty_column:
                        review_columns.append(uncertainty_column)
            review_frame = selected.loc[:, review_columns].copy()
            review_frame = review_frame.rename(
                columns={
                    column: str(column).replace("_age", "_date")
                    for column in review_frame.columns
                    if "_age" in str(column)
                }
            )
            self.depth_model.set_frame(review_frame)
            self._depth_frame = pd.DataFrame(depth_profile, copy=False)
            self._depth_sample_choices = False
            glasses = self._glass_spot_names()
            for name in self._sample_names(self._depth_frame):
                self.include_flags.setdefault(name, self._show_glasses if name in glasses else True)
            self._build_depth_choices()
            self._rebuild_sample_chips()
            self._update_glass_buttons()
            existing_spot = self.depth_spot_combo.currentText()
            spot_names = (
                depth_profile["spot_name"].dropna().astype(str).drop_duplicates().tolist()
                if "spot_name" in depth_profile.columns
                else []
            )
            self.depth_spot_combo.blockSignals(True)
            self.depth_spot_combo.clear()
            self.depth_spot_combo.addItems(spot_names)
            for index, name in enumerate(spot_names):
                self.depth_spot_combo.setItemData(index, name, QtCore.Qt.ItemDataRole.ToolTipRole)
            preferred = spot_name or existing_spot
            preferred_index = self.depth_spot_combo.findText(preferred)
            if preferred_index >= 0:
                self.depth_spot_combo.setCurrentIndex(preferred_index)
            self.depth_spot_combo.blockSignals(False)
            self.depth_spot_combo.setToolTip(self.depth_spot_combo.currentText())
            self.refresh_depth_concordia()
            target = spot_name or "all spots"
            self.summary_label.setText(
                f"{len(selected):,} corrected signal sweeps · {target}"
            )
            if self.tabs.currentWidget() not in (
                self.depth_table,
                self.depth_concordia_page,
            ):
                self.tabs.setCurrentWidget(self.depth_table)
        finally:
            header.setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.ResizeToContents)


class MetricCard(NeumorphicFrame):
    def __init__(self, label: str, value: str, tone: str) -> None:
        super().__init__()
        self.setObjectName("MetricCard")
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(2)

        label_widget = QtWidgets.QLabel(label)
        label_widget.setObjectName("MetricLabel")
        self.value_widget = QtWidgets.QLabel(value)
        self.value_widget.setObjectName("MetricValue")
        swatch = QtWidgets.QLabel()
        swatch.setFixedHeight(5)
        swatch.setStyleSheet(f"background: {tone}; border-radius: 2px; margin-top: 6px;")

        layout.addWidget(label_widget)
        layout.addWidget(self.value_widget)
        layout.addWidget(swatch)

    def set_value(self, value: str) -> None:
        self.value_widget.setText(value)


def _make_diag_axis(plot_item: pg.PlotItem, theme: ThemeSpec) -> None:
    """Apply consistent axis styling to a diagnostic sub-plot."""
    tick_font = QtGui.QFont()
    tick_font.setPointSizeF(9.0)
    for axis_name in ("left", "bottom"):
        ax = plot_item.getAxis(axis_name)
        ax.setPen(theme.axis_line)
        ax.setTextPen(theme.axis_text)
        ax.setStyle(tickFont=tick_font, tickTextOffset=4)
    plot_item.showGrid(x=True, y=True, alpha=theme.grid_alpha)
    plot_item.setContentsMargins(4, 4, 4, 4)


class _DiagnosticPlotItem(pg.PlotItem):
    """Retain diagnostic axes and curves between result installations."""

    def __init__(self):
        super().__init__(viewBox=AxisZoomViewBox())
        self._curves = []
        self._curve_count = 0

    def begin_update(self):
        self._curve_count = 0
        for item in list(self.items):
            if item not in self._curves:
                self.removeItem(item)

    def plot(self, *args, **kwargs):
        index = self._curve_count
        self._curve_count += 1
        if index == len(self._curves):
            self._curves.append(super().plot(*args, **kwargs))
        else:
            self._curves[index].setData(*args, **kwargs)
        return self._curves[index]

    def end_update(self):
        for item in self._curves[self._curve_count:]:
            self.removeItem(item)
        del self._curves[self._curve_count:]
        self.enableAutoRange()


def _diagnostic_plot(widget):
    if widget._plot_item is None:
        widget._plot_item = _DiagnosticPlotItem()
        widget.addItem(widget._plot_item, row=0, col=0)
    widget._plot_item.begin_update()
    return widget._plot_item


class DownholeFractionationWidget(RoundedGraphicsLayoutWidget):
    """Primary-RM downhole factors with an adjustable uncertainty envelope.

    Data is supplied via :meth:`show_data`.  Accepts the dict returned by
    ``services.get_downhole_plot_data``.
    """

    def __init__(self) -> None:
        super().__init__()
        self.colours = SpotColours()
        self._theme: ThemeSpec | None = None
        self._data: dict | None = None
        self._plot_item: pg.PlotItem | None = None
        self._spot_segments: list[tuple[str, np.ndarray, np.ndarray]] = []
        self._hover_proxy = pg.SignalProxy(
            self.scene().sigMouseMoved, rateLimit=30, slot=self._on_mouse_moved
        )
        self._sigma_level = 2
        self._zoom_mode = "xy"
        self._interaction_mode = "zoom"
        self.setSizePolicy(
            QtWidgets.QSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding,
                                  QtWidgets.QSizePolicy.Policy.Expanding)
        )
        _diagnostic_plot(self)

    def apply_theme(self, theme: ThemeSpec) -> None:
        self._theme = theme
        self.setBackground(theme.plot_background)
        if self._data is not None:
            self._draw()

    def show_data(self, data: dict | None, theme: ThemeSpec) -> None:
        self._theme = theme
        self._data = data
        self.setBackground(theme.plot_background)
        self._draw()

    def _draw(self) -> None:
        self._spot_segments.clear()
        theme = self._theme
        data = self._data
        if theme is None:
            return
        p = _diagnostic_plot(self)
        if data is None:
            self.clear()
            self._plot_item = None
            p = _diagnostic_plot(self)
            lbl = pg.TextItem("No downhole correction data available.\nRun the downhole correction step first.",
                              color=theme.muted, anchor=(0.5, 0.5))
            lbl.setFont(QtGui.QFont("", 11))
            p.addItem(lbl)
            lbl.setPos(0.5, 0.5)
            p.end_update()
            return

        ratio_name = data["ratio_name"]
        unified_time = data["unified_time"]
        mean_frac = data["mean_frac"]
        std_frac = float(data["std_frac"])
        primary_standard = data["primary_standard"]
        fit_label = str(data.get("fit_label", "Interpolated"))

        _make_diag_axis(p, theme)
        p.setLabel("bottom", "Relative time (s)", color=theme.axis_text, size="9px")
        p.setLabel("left", "Fractionation factor", color=theme.axis_text, size="9px")
        p.setTitle(
            f"{ratio_name}  downhole fractionation — {primary_standard} ({fit_label})",
            color=theme.axis_text, size="10pt",
        )

        # Individual spot traces (thin, semi-transparent)
        spot_names = data.get("spot_names", [])
        for i, (rel_t, r) in enumerate(zip(data["spot_times"], data["spot_ratios"])):
            with np.errstate(divide="ignore", invalid="ignore"):
                frac = np.where(r > 0, data["known_ratio"] / r, np.nan)
            name = str(spot_names[i]) if i < len(spot_names) else str(i)
            if not self.colours._spots:
                self.colours.set_order([primary_standard], spot_names or map(str, range(len(data["spot_times"]))))
            mode = "sample" if primary_standard in self.colours.sample_colours else "spot"
            color = self.colours.spot_colour(name, primary_standard, mode)
            c = pg.mkColor(color)
            c.setAlpha(120)
            p.plot(rel_t, frac, pen=pg.mkPen(c, width=1.2))
            if i < len(spot_names):
                points = np.column_stack((rel_t, frac))
                valid = np.all(np.isfinite(points), axis=1)
                segments = valid[:-1] & valid[1:]
                self._spot_segments.append((spot_names[i], points[:-1][segments], points[1:][segments]))

        # Residual scatter is the uncertainty model currently retained by the
        # reduction core.  The toolbar chooses whether one or two standard
        # deviations of that scatter are displayed around the fitted curve.
        if np.isfinite(std_frac) and std_frac >= 0:
            spread = self._sigma_level * std_frac
            upper = mean_frac + spread
            lower = mean_frac - spread
            fill_brush = pg.mkColor("#888888")
            fill_brush.setAlpha(30)
            upper_curve = p.plot(
                unified_time,
                upper,
                pen=pg.mkPen(
                    "#888888",
                    width=1,
                    style=QtCore.Qt.PenStyle.DashLine,
                ),
            )
            lower_curve = p.plot(
                unified_time,
                lower,
                pen=pg.mkPen(
                    "#888888",
                    width=1,
                    style=QtCore.Qt.PenStyle.DashLine,
                ),
            )
            fill = pg.FillBetweenItem(
                upper_curve,
                lower_curve,
                brush=fill_brush,
            )
            fill.uncertainty_band = True
            p.addItem(fill)

        # Mean fractionation (bold dashed white/dark)
        mean_color = theme.text
        p.plot(unified_time, mean_frac,
               pen=pg.mkPen(mean_color, width=2, style=QtCore.Qt.PenStyle.DashLine))

        # Reference line at 1.0
        p.addLine(y=1.0, pen=pg.mkPen(theme.muted, width=1,
                                       style=QtCore.Qt.PenStyle.DotLine))
        p.end_update()
        self._apply_zoom_mode()
        self._apply_interaction_mode()

    def _on_mouse_moved(self, event: tuple) -> None:
        if self._plot_item is None or not event:
            return
        vb = self._plot_item.vb
        scene_pos = event[0]
        if vb.sceneBoundingRect().contains(scene_pos):
            pos = vb.mapSceneToView(scene_pos)
            scale = np.abs(vb.viewPixelSize())
            if np.all(np.isfinite(scale)) and np.all(scale > 0):
                name = self._nearest_trace(np.array([pos.x(), pos.y()]), scale)
                if name:
                    QtWidgets.QToolTip.showText(QtGui.QCursor.pos(), name, self)
                    return
        QtWidgets.QToolTip.hideText()

    def _nearest_trace(self, pos: np.ndarray, scale: np.ndarray) -> str:
        name = ""
        closest = 6.0 ** 2
        for spot, start, end in self._spot_segments:
            delta = (end - start) / scale
            offset = (pos - start) / scale
            length_sq = np.sum(delta * delta, axis=1)
            projection = np.divide(
                np.sum(offset * delta, axis=1), length_sq,
                out=np.zeros_like(length_sq), where=length_sq > 0,
            )
            residual = offset - np.clip(projection, 0, 1)[:, None] * delta
            distance_sq = np.min(np.sum(residual * residual, axis=1), initial=np.inf)
            if distance_sq < closest:
                name, closest = spot, distance_sq
        return name

    def set_sigma_level(self, sigma_level: int) -> None:
        """Redraw the diagnostic with a one- or two-sigma envelope."""
        self._sigma_level = 1 if sigma_level <= 1 else 2
        if self._data is not None:
            self._draw()

    def sigma_level(self) -> int:
        """Return the displayed uncertainty multiplier."""
        return self._sigma_level

    def set_zoom_mode(self, mode: str) -> None:
        self._zoom_mode = mode if mode in {"xy", "x", "y"} else "xy"
        self._apply_zoom_mode()

    def zoom_mode(self) -> str:
        return self._zoom_mode

    def set_interaction_mode(self, mode: str) -> None:
        self._interaction_mode = mode if mode in {"pan", "zoom"} else "zoom"
        self._apply_interaction_mode()

    def interaction_mode(self) -> str:
        return self._interaction_mode

    def _apply_zoom_mode(self) -> None:
        if self._plot_item is None:
            return
        self._plot_item.vb.set_zoom_axes(self._zoom_mode)

    def _apply_interaction_mode(self) -> None:
        if self._plot_item is None:
            return
        if self._interaction_mode == "pan":
            self._plot_item.vb.setMouseMode(pg.ViewBox.PanMode)
        else:
            self._plot_item.vb.setMouseMode(pg.ViewBox.RectMode)


class SessionFractionationWidget(RoundedGraphicsLayoutWidget):
    """Session factors and fitted correction with adjustable uncertainty.

    Data is supplied via :meth:`show_data`.  Accepts the dict returned by
    ``services.get_session_plot_data``.
    """

    def __init__(self) -> None:
        super().__init__()
        # GraphicsLayoutWidget installs an instance alias that hides clear().
        self.__dict__.pop("clear", None)
        self.colours = SpotColours()
        self._theme: ThemeSpec | None = None
        self._data: dict | None = None
        self._plot_item: pg.PlotItem | None = None
        self._point_index = None
        self._curve_index = None
        self._hover_ring = None
        self._max_weight = float("nan")
        self._spot_status_provider = None
        self._hover_proxy = pg.SignalProxy(
            self.scene().sigMouseMoved, rateLimit=30, slot=self._on_mouse_moved
        )
        self._sigma_level = 2
        self._zoom_mode = "xy"
        self._interaction_mode = "zoom"
        self.setSizePolicy(
            QtWidgets.QSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding,
                                  QtWidgets.QSizePolicy.Policy.Expanding)
        )
        _diagnostic_plot(self)

    def apply_theme(self, theme: ThemeSpec) -> None:
        self._theme = theme
        self.setBackground(theme.plot_background)
        if self._data is not None:
            self._draw()

    def show_data(self, data: dict | None, theme: ThemeSpec) -> None:
        if data is not None and self._data is None:
            # Placeholder ticks use the default font and leave AxisItem's
            # text-width hysteresis behind. Start real data with fresh axes,
            # just as on the first draw, regardless of placeholder paints.
            self.clear()
        self._theme = theme
        self._data = data
        self.setBackground(theme.plot_background)
        self._draw()

    def _draw(self) -> None:
        self._hide_hover()
        self._point_index = self._curve_index = None
        theme = self._theme
        data = self._data
        if theme is None:
            return
        p = _diagnostic_plot(self)
        if data is None:
            self.clear()
            self._plot_item = None
            p = _diagnostic_plot(self)
            lbl = pg.TextItem("No session fractionation data available.\nRun the session correction step first.",
                              color=theme.muted, anchor=(0.5, 0.5))
            lbl.setFont(QtGui.QFont("", 11))
            p.addItem(lbl)
            lbl.setPos(0.5, 0.5)
            p.end_update()
            return

        ratio_name = data["ratio_name"]
        primary_standard = data["primary_standard"]
        t_arr = data["spot_mean_times"]
        f_arr = data["spot_mean_fracs"]
        e_arr = data["spot_frac_errs"]
        fit_times = data["fit_times"]
        fit_vals = data["fit_vals"]
        fit_std = float(data["fit_std"])
        show_uncertainty = bool(data.get("show_uncertainty", False))
        fit_label = str(data.get("fit_label", "Polynomial"))

        _make_diag_axis(p, theme)
        p.setLabel("bottom", "Session time (s)", color=theme.axis_text, size="9px")
        p.setLabel("left", "Fractionation factor", color=theme.axis_text, size="9px")
        p.setTitle(
            f"{ratio_name}  session fractionation — {primary_standard} ({fit_label})",
            color=theme.axis_text, size="10pt",
        )

        if show_uncertainty:
            spread = self._sigma_level * fit_std
            fill_brush = pg.mkColor("#888888")
            fill_brush.setAlpha(30)
            upper_curve = p.plot(
                fit_times,
                fit_vals + spread,
                pen=pg.mkPen("#888888", width=1, style=QtCore.Qt.PenStyle.DashLine),
            )
            lower_curve = p.plot(
                fit_times,
                fit_vals - spread,
                pen=pg.mkPen("#888888", width=1, style=QtCore.Qt.PenStyle.DashLine),
            )
            fill = pg.FillBetweenItem(upper_curve, lower_curve, brush=fill_brush)
            fill.uncertainty_band = True
            p.addItem(fill)

        # Polynomial fit follows the same weighted notebook fit stored by the core.
        p.plot(fit_times, fit_vals, pen=pg.mkPen("#e05050", width=2))

        if not self.colours._samples:
            self.colours.set_order([primary_standard], data.get("spot_names", []))
        point_colors = [self.colours.spot_colour(str(name), primary_standard, "sample")
                        if str(name) in self.colours.spot_colours or primary_standard in self.colours.sample_colours
                        else theme.text for name in data.get("spot_names", [primary_standard] * len(t_arr))]
        if show_uncertainty:
            for color in dict.fromkeys(point_colors):
                mask = np.asarray(point_colors) == color
                p.addItem(pg.ErrorBarItem(x=np.asarray(t_arr)[mask], y=np.asarray(f_arr)[mask],
                          height=2 * self._sigma_level * np.asarray(e_arr)[mask], beam=0,
                          pen=pg.mkPen(color, width=1.2)))
        scatter = pg.ScatterPlotItem(
            x=t_arr,
            y=f_arr,
            symbol="o",
            size=8,
            pen=[pg.mkPen(color, width=1.2) for color in point_colors],
            brush=[pg.mkBrush(color) for color in point_colors],
            data=data.get("spot_names", [primary_standard] * len(t_arr)),
        )
        p.addItem(scatter)
        self._point_index = self._build_hover_index(t_arr, f_arr)
        self._curve_index = self._build_hover_index(fit_times, fit_vals)
        weights = np.asarray(data.get("spot_weights", []), dtype=float)
        finite_weights = weights[np.isfinite(weights)]
        self._max_weight = float(np.max(finite_weights)) if finite_weights.size else float("nan")
        self._hover_ring = _ConcordiaHoverRing(pg.mkPen(theme.accent, width=2))
        self._hover_ring.setZValue(20)
        self._hover_ring.hide()
        p.addItem(self._hover_ring, ignoreBounds=True)

        # Reference line at 1.0
        p.addLine(y=1.0, pen=pg.mkPen(theme.muted, width=1,
                                       style=QtCore.Qt.PenStyle.DotLine))
        p.end_update()
        self._apply_zoom_mode()
        self._apply_interaction_mode()

    def set_spot_status_provider(
        self, provider: Callable[[str], tuple[bool, str]] | None,
    ) -> None:
        """Read review status for the hovered spot, or clear the provider."""
        self._spot_status_provider = provider

    @staticmethod
    def _build_hover_index(times, values):
        times = np.asarray(times, dtype=float)
        values = np.asarray(values, dtype=float)
        order = np.flatnonzero(np.isfinite(times))
        order = order[np.argsort(times[order], kind="stable")]
        return times[order], values[order], order

    @staticmethod
    def _hover_candidates(index, time, radius, *, segments=False):
        """Return only time-window candidates, including crossing segments."""
        times = index[0]
        lo = int(np.searchsorted(times, time - radius, side="left"))
        hi = int(np.searchsorted(times, time + radius, side="right"))
        if segments:
            return np.arange(max(0, lo - 1), min(hi, len(times) - 1))
        return np.arange(lo, hi)

    def _hide_hover(self) -> None:
        QtWidgets.QToolTip.hideText()
        if self._hover_ring is not None:
            self._hover_ring.hide()

    def clear(self) -> None:
        """Clear the plot and its hover state."""
        self._hide_hover()
        self._point_index = self._curve_index = None
        self._hover_ring = None
        self._plot_item = None
        self.ci.clear()

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        self._hide_hover()
        super().leaveEvent(event)

    def _on_mouse_moved(self, event: tuple) -> None:
        if self._plot_item is None or self._point_index is None or not event:
            self._hide_hover()
            return
        vb = self._plot_item.vb
        if not vb.sceneBoundingRect().contains(event[0]):
            self._hide_hover()
            return
        point = vb.mapSceneToView(event[0])
        pos = np.array([point.x(), point.y()])
        scale = np.abs(vb.viewPixelSize())
        if not np.all(np.isfinite(scale)) or not np.all(scale > 0):
            self._hide_hover()
            return
        times, values, source = self._point_index
        candidates = self._hover_candidates(self._point_index, pos[0], 6 * scale[0])
        if candidates.size:
            offsets = (np.column_stack((times[candidates], values[candidates])) - pos) / scale
            distances = np.sum(offsets ** 2, axis=1)
            distances[~np.isfinite(distances)] = np.inf
            nearest = int(np.argmin(distances))
            if distances[nearest] <= 6 ** 2:
                hit = candidates[nearest]
                self._hover_ring.setData([times[hit]], [values[hit]])
                self._hover_ring.show()
                QtWidgets.QToolTip.showText(QtGui.QCursor.pos(), self._point_tooltip(int(source[hit])), self)
                return

        self._hover_ring.hide()
        times, values, _source = self._curve_index
        candidates = self._hover_candidates(self._curve_index, pos[0], 6 * scale[0], segments=True)
        if candidates.size:
            start = np.column_stack((times[candidates], values[candidates]))
            end = np.column_stack((times[candidates + 1], values[candidates + 1]))
            delta = (end - start) / scale
            offset = (pos - start) / scale
            lengths = np.sum(delta ** 2, axis=1)
            fraction = np.clip(np.divide(np.sum(offset * delta, axis=1), lengths,
                                         out=np.zeros_like(lengths), where=lengths > 0), 0, 1)
            distances = np.sum((offset - fraction[:, None] * delta) ** 2, axis=1)
            distances[~np.isfinite(distances)] = np.inf
            nearest = int(np.argmin(distances))
            if distances[nearest] <= 6 ** 2:
                time, factor = (start + fraction[:, None] * (end - start))[nearest]
                QtWidgets.QToolTip.showText(QtGui.QCursor.pos(), self._fit_tooltip(time, factor), self)
                return
        elif len(times) == 1 and np.isfinite(values[0]):
            if np.sum(((np.array([times[0], values[0]]) - pos) / scale) ** 2) <= 6 ** 2:
                QtWidgets.QToolTip.showText(QtGui.QCursor.pos(), self._fit_tooltip(times[0], values[0]), self)
                return
        self._hide_hover()

    def _point_tooltip(self, index: int) -> str:
        data = self._data
        def value(key, default=np.nan):
            values = data.get(key, ())
            return values[index] if index < len(values) else default

        name = str(value("spot_names", f"standard {index + 1}"))
        sample = str(value("spot_samples", data["primary_standard"]))
        time = float(value("spot_mean_times"))
        seconds = int(round(time))
        elapsed = f"{seconds // 3600}:{seconds // 60 % 60:02d}:{seconds % 60:02d}"
        order = value("spot_order")
        acquisition = f"#{int(order)} of {data['total_spots']} · " if np.isfinite(order) and data.get("total_spots") else ""
        lines = [sample, f"Acquisition: {acquisition}session time {time:,.1f} s ({elapsed})"]
        factor = float(value("spot_mean_fracs"))
        error = float(value("spot_frac_errs"))
        uncertainty = f" ± {self._sigma_level * error:.4f} ({self._sigma_level}σ)" if np.isfinite(error) else ""
        ratio = data.get("known_ratio", np.nan) / factor if factor else np.nan
        measured = f" · {data['ratio_name']} {ratio:.5f}" if np.isfinite(ratio) else ""
        lines.append(f"Factor {factor:.4f}{uncertainty}{measured}")
        fit = ["Used in session fit"]
        weight = float(value("spot_weights"))
        residual = float(value("spot_residuals"))
        if np.isfinite(weight) and self._max_weight > 0:
            fit.append(f"weight {weight / self._max_weight:.2f} (relative)")
        if np.isfinite(residual):
            fit.append(f"residual {residual:.4f}".replace("-", "−"))
        lines.append(" · ".join(fit))
        if self._spot_status_provider is not None:
            excluded, reason = self._spot_status_provider(name)
            if excluded:
                lines.append("Excluded in review")
            if reason:
                lines.append(f"Flagged: {reason}")
        return f"<b>{escape(name)}</b><br>" + "<br>".join(escape(line) for line in lines)

    def _fit_tooltip(self, time: float, factor: float) -> str:
        data = self._data
        text = f"Session fit ({data.get('fit_label', 'Polynomial')}) · t {time:,.1f} s · factor {factor:.4f}"
        error = float(data["fit_std"])
        if data.get("show_uncertainty", False) and np.isfinite(error):
            text += f" ± {self._sigma_level * error:.4f} ({self._sigma_level}σ)"
        return escape(text)

    def set_sigma_level(self, sigma_level: int) -> None:
        """Redraw fit bands and standard-spot error bars at 1σ or 2σ."""
        self._sigma_level = 1 if sigma_level <= 1 else 2
        if self._data is not None:
            self._draw()

    def sigma_level(self) -> int:
        """Return the displayed uncertainty multiplier."""
        return self._sigma_level

    def set_zoom_mode(self, mode: str) -> None:
        self._zoom_mode = mode if mode in {"xy", "x", "y"} else "xy"
        self._apply_zoom_mode()

    def zoom_mode(self) -> str:
        return self._zoom_mode

    def set_interaction_mode(self, mode: str) -> None:
        self._interaction_mode = mode if mode in {"pan", "zoom"} else "zoom"
        self._apply_interaction_mode()

    def interaction_mode(self) -> str:
        return self._interaction_mode

    def _apply_zoom_mode(self) -> None:
        if self._plot_item is None:
            return
        self._plot_item.vb.set_zoom_axes(self._zoom_mode)

    def _apply_interaction_mode(self) -> None:
        if self._plot_item is None:
            return
        if self._interaction_mode == "pan":
            self._plot_item.vb.setMouseMode(pg.ViewBox.PanMode)
        else:
            self._plot_item.vb.setMouseMode(pg.ViewBox.RectMode)


class _CompactAxis(pg.AxisItem):
    """Tick labels such as 500k and 1.2M for narrow small-multiple axes."""

    def tickStrings(self, values, scale, spacing):
        labels = []
        for value in values:
            magnitude = abs(value * scale)
            for factor, suffix in ((1e9, "G"), (1e6, "M"), (1e3, "k")):
                if magnitude >= factor:
                    labels.append(f"{value * scale / factor:.3g}{suffix}")
                    break
            else:
                labels.append(f"{value * scale:.3g}")
        return labels


CALIBRATION_GRID = "*all elements grid*"


class CalibrationSlopesWidget(RoundedGraphicsLayoutWidget):
    """Measured glass points and origin-anchored fits (cps vs. known ppm).

    Data is supplied via :meth:`show_data`.  Accepts the dict returned by
    ``services.get_calibration_slope_data``. The channel is one element, None
    (every element on one plot) or :data:`CALIBRATION_GRID` (every element as
    a grid of small plots, each on its own ppm and cps scale; double-clicking
    one emits :attr:`channelRequested`).
    """

    channelRequested = QtCore.Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.colours = SpotColours()
        self._grid_items: dict[str, pg.PlotItem] = {}
        self._theme: ThemeSpec | None = None
        self._data: dict | None = None
        self._channel: str | None = None
        self._legend_series = LegendSeries()
        self._plot_item: pg.PlotItem | None = None
        self._zoom_mode = "xy"
        self._interaction_mode = "zoom"
        self.setSizePolicy(
            QtWidgets.QSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding,
                                  QtWidgets.QSizePolicy.Policy.Expanding)
        )

    @property
    def _scatter_for_line(self):
        """Compatibility view for diagnostic callers; links live in LegendSeries."""
        return {primary: companions[0] for _key, primary, companions in self._legend_series.items()
                if companions}

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        if getattr(self, "_grid_items", None) and self._grid_columns(len(self._grid_items)) != self._drawn_columns:
            self._draw()
            return
        plot = getattr(self, "_plot_item", None)
        if plot is not None and plot.legend is not None:
            columns = self._legend_column_count(len(self._scatter_for_line))
            if plot.legend.columnCount != columns:
                plot.legend.setColumnCount(columns)

    def apply_theme(self, theme: ThemeSpec) -> None:
        self._theme = theme
        self.setBackground(theme.plot_background)
        if self._data is not None:
            self._draw()

    def show_data(
        self, data: dict | None, theme: ThemeSpec, *, channel: str | None = None,
    ) -> None:
        """Display one channel, all channels on one plot (None), or the grid.

        The same data object, channel and theme are not drawn again.
        """
        if data is self._data and channel == self._channel and theme == self._theme:
            return
        self._theme = theme
        self._data = data
        self._channel = channel
        self.setBackground(theme.plot_background)
        self._draw()

    def set_channel(self, channel: str | None) -> None:
        """Switch the plotted channel. A value of None displays all channels."""
        if channel != self._channel:
            self._channel = channel
            self._draw()

    def channel(self) -> str | None:
        return self._channel

    def grid_channels(self) -> list[str]:
        """Channels drawn as small plots (empty when one channel is shown)."""
        return list(self._grid_items)

    def restore_default_view(self) -> None:
        for item in self._grid_items.values():
            item.enableAutoRange()
        if self._plot_item is not None:
            self._plot_item.enableAutoRange()

    def _grid_columns(self, count: int) -> int:
        if count <= 1:
            return 1
        # The fewest columns whose panels are at most 1.6 times as wide as
        # tall; more columns make panels narrower and rows fewer.
        width, height = max(self.width(), 300), max(self.height(), 200)
        for columns in range(1, count + 1):
            rows = -(-count // columns)
            if (width / columns) / (height / rows) <= 1.6:
                return columns
        return count

    def _draw_grid(self, channels: list[str], all_channels: list[str], theme: ThemeSpec) -> None:
        data = self._data
        columns = self._grid_columns(len(channels))
        self._drawn_columns = columns
        tick_font = QtGui.QFont()
        tick_font.setPointSizeF(7.5)
        self.ci.layout.setSpacing(2)
        for index, channel in enumerate(channels):
            ch_data = data["channel_data"][channel]
            ppm = np.asarray(ch_data["ppm"], dtype=float)
            cps = np.asarray(ch_data["cps"], dtype=float)
            slope = float(ch_data["slope"])
            color = _DIAG_SPOT_COLORS[all_channels.index(channel) % len(_DIAG_SPOT_COLORS)]
            item = self.addPlot(
                row=index // columns, col=index % columns, viewBox=AxisZoomViewBox(),
                axisItems={"left": _CompactAxis("left"), "bottom": _CompactAxis("bottom")},
            )
            for axis_name in ("left", "bottom"):
                axis = item.getAxis(axis_name)
                axis.setPen(theme.axis_line)
                axis.setTextPen(theme.axis_text)
                axis.setStyle(tickFont=tick_font, tickTextOffset=2, maxTickLevel=0)
            item.getAxis("left").setWidth(38)
            item.getAxis("bottom").setHeight(18)
            item.showGrid(x=True, y=True, alpha=theme.grid_alpha)
            item.setContentsMargins(2, 2, 2, 2)
            item.setTitle(f"{channel}", color=theme.axis_text, size="8pt")
            labels = ch_data.get("labels", [channel] * len(ppm))
            spot_names = ch_data.get("spot_names", labels)
            scatter = pg.ScatterPlotItem(
                x=ppm, y=cps, size=6,
                pen=pg.mkPen(theme.axis_text, width=0.6), brush=[pg.mkBrush(self.colours.spot_colour(str(name), str(sample), "sample"))
                       if str(name) in self.colours.spot_colours or str(sample) in self.colours.sample_colours
                       else pg.mkBrush(color) for name, sample in zip(spot_names, labels)],
                hoverable=True, hoverSize=9,
                data=list(zip(spot_names, labels, [channel] * len(ppm))),
                tip=lambda x, y, spot: (
                    f"{spot[0]} · {spot[1]} · {spot[2]}\n"
                    f"Reference: {x:,.4g} ppm\nMeasured: {y:,.5g} cps"
                ),
            )
            item.addItem(scatter)
            if np.isfinite(slope) and slope > 0 and ppm.size:
                xmax = float(np.nanmax(ppm)) * 1.05
                item.plot([0.0, xmax], [0.0, xmax / slope],
                          pen=pg.mkPen(color, width=1.6, style=QtCore.Qt.PenStyle.DashLine))
            item.setToolTip(f"{channel}: double-click to show this element on its own")
            self._grid_items[channel] = item
        self._apply_zoom_mode()
        self._apply_interaction_mode()

    def mouseDoubleClickEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._grid_items:
            scene_point = self.mapToScene(event.position().toPoint())
            for channel, item in self._grid_items.items():
                if item.sceneBoundingRect().contains(scene_point):
                    self.channelRequested.emit(channel)
                    event.accept()
                    return
        super().mouseDoubleClickEvent(event)

    def _draw(self) -> None:
        self._legend_series.reset()
        self.clear()
        self._plot_item = None
        self._grid_items = {}
        self._drawn_columns = 0
        theme = self._theme
        data = self._data
        if theme is None:
            return
        if data is None or not data.get("channels"):
            p = self.addPlot(0, 0, viewBox=AxisZoomViewBox())
            self._plot_item = p
            lbl = pg.TextItem("No calibration data available.\nRun the concentration calibration step first.",
                              color=theme.muted, anchor=(0.5, 0.5))
            lbl.setFont(QtGui.QFont("", 11))
            p.addItem(lbl)
            lbl.setPos(0.5, 0.5)
            return

        all_channels = data["channels"]
        channels = [self._channel] if self._channel in all_channels else all_channels
        if self._channel == CALIBRATION_GRID and len(channels) > 1:
            self._draw_grid(channels, all_channels, theme)
            return
        p = self.addPlot(row=0, col=0, viewBox=AxisZoomViewBox())
        self._plot_item = p
        _make_diag_axis(p, theme)
        title = f"{channels[0]} calibration · measured glass spots" if len(channels) == 1 else "Calibration slopes by element"
        p.setTitle(title, color=theme.axis_text, size="10pt")
        p.setLabel("left", "cps", color=theme.axis_text, size="9px")
        p.setLabel("bottom", "ppm", color=theme.axis_text, size="9px")
        legend = _rounded_legend(p, offset=(12, 12), labelTextColor=theme.axis_text, labelTextSize="9pt")
        if legend is not None:
            legend.setColumnCount(self._legend_column_count(len(channels)))

        for channel in channels:
            ch_data = data["channel_data"][channel]
            ppm = np.asarray(ch_data["ppm"], dtype=float)
            cps = np.asarray(ch_data["cps"], dtype=float)
            slope = float(ch_data["slope"])
            color = _DIAG_SPOT_COLORS[all_channels.index(channel) % len(_DIAG_SPOT_COLORS)]
            labels = ch_data.get("labels", [channel] * len(ppm))
            spot_names = ch_data.get("spot_names", labels)
            sample_symbols = dict(zip(dict.fromkeys(labels), ("o", "s", "t", "d")))
            scatter = pg.ScatterPlotItem(
                x=ppm,
                y=cps,
                symbol=[sample_symbols.get(label, "o") for label in labels],
                size=9,
                pen=pg.mkPen(theme.axis_text, width=0.9),
                brush=[pg.mkBrush(self.colours.spot_colour(str(name), str(sample), "sample"))
                       if str(name) in self.colours.spot_colours or str(sample) in self.colours.sample_colours
                       else pg.mkBrush(color) for name, sample in zip(spot_names, labels)],
                hoverable=True,
                hoverSize=13,
                data=list(zip(spot_names, labels, [channel] * len(ppm))),
                tip=lambda x, y, spot: (
                    f"{spot[0]} · {spot[1]} · {spot[2]}\n"
                    f"Reference: {x:,.4g} ppm\nMeasured: {y:,.5g} cps"
                ),
            )
            scatter.setZValue(5)
            p.addItem(scatter)

            # Dashed origin-anchored slope line. Keep this as the legend item;
            # clicking the legend sample will toggle both this line and its scatter.
            # Notebook calibration slope is ppm/cps. In this plot x=ppm, y=cps,
            # so the physically consistent origin-anchored line is y = x / slope.
            if np.isfinite(slope) and slope > 0:
                line_xmax = float(np.nanmax(ppm)) * 1.05
                line_item = p.plot(
                    [0.0, line_xmax],
                    [0.0, line_xmax / slope],
                    pen=pg.mkPen(color, width=2.0, style=QtCore.Qt.PenStyle.DashLine),
                    name=channel,
                )
            else:
                line_item = p.plot(
                    [0.0],
                    [0.0],
                    pen=pg.mkPen(color, width=2.0, style=QtCore.Qt.PenStyle.DashLine),
                    name=channel,
                )
            self._legend_series.bind(channel, line_item, [scatter], legend=legend)

        self._apply_zoom_mode()
        self._apply_interaction_mode()

    def _legend_column_count(self, n_channels: int) -> int:
        if n_channels <= 0:
            return 1
        # Width-based estimate (roughly one legend column per ~220 px).
        width_cap = max(1, int(self.width() / 220))
        # Row-based estimate to avoid very tall legends with many channels.
        # Keep around <=12 rows when possible.
        row_based = max(1, (n_channels + 11) // 12)
        return min(n_channels, max(width_cap, row_based))

    def set_zoom_mode(self, mode: str) -> None:
        self._zoom_mode = mode if mode in {"xy", "x", "y"} else "xy"
        self._apply_zoom_mode()

    def zoom_mode(self) -> str:
        return self._zoom_mode

    def set_interaction_mode(self, mode: str) -> None:
        self._interaction_mode = mode if mode in {"pan", "zoom"} else "zoom"
        self._apply_interaction_mode()

    def interaction_mode(self) -> str:
        return self._interaction_mode

    def _plot_items(self) -> list[pg.PlotItem]:
        items = list(self._grid_items.values())
        if self._plot_item is not None:
            items.append(self._plot_item)
        return items

    def _apply_zoom_mode(self) -> None:
        for item in self._plot_items():
            item.vb.set_zoom_axes(self._zoom_mode)

    def _apply_interaction_mode(self) -> None:
        mode = pg.ViewBox.PanMode if self._interaction_mode == "pan" else pg.ViewBox.RectMode
        for item in self._plot_items():
            item.vb.setMouseMode(mode)


def _spot_time_spans(frame: pd.DataFrame) -> tuple[np.ndarray, np.ndarray, list[str]]:
    """Index acquisition intervals for spot tooltips on session-time axes."""
    if frame.empty or "spot_name" not in frame or "Time" not in frame:
        return np.array([]), np.array([]), []
    bounds = frame.groupby("spot_name", sort=False)["Time"].agg(["min", "max"])
    bounds = bounds.dropna().sort_values("min")
    return bounds["min"].to_numpy(), bounds["max"].to_numpy(), bounds.index.astype(str).tolist()


def _spot_at_time(spans: tuple[np.ndarray, np.ndarray, list[str]], time: float) -> str:
    starts, ends, names = spans
    index = int(np.searchsorted(starts, time, side="right")) - 1
    return names[index] if index >= 0 and time <= ends[index] else ""


class _UniformScatterItem(pg.ScatterPlotItem):
    """Build one symbol-atlas entry for a uniformly styled trace series."""

    def updateSpots(self, dataSet=None):
        data = self.data if dataSet is None else dataSet
        # Fall back to pyqtgraph for individual styles, hover styles or other
        # rendering modes. This fast path changes only atlas lookup batching.
        try:
            if (not len(data) or not self.opts["pxMode"] or not self.opts["useCache"]
                    or np.any(data["size"] != -1) or np.any(data["symbol"] != None)
                    or np.any(data["pen"] != None) or np.any(data["brush"] != None)
                    or np.any(data["hovered"])):
                return super().updateSpots(dataSet)
            mask = data["sourceRect"]["w"] == 0
            if np.any(mask):
                style = tuple(values[0] for values in self._style(
                    ["symbol", "size", "pen", "brush"], data=data[:1]))
                data["sourceRect"][mask] = self.fragmentAtlas[[style]][0]
                self._maybeRebuildAtlas()
            self._updateMaxSpotSizes(data=data)
        except (AttributeError, KeyError, TypeError, ValueError, IndexError):
            # These are pyqtgraph internals (tested on 0.14); if a newer
            # release changes them, draw through pyqtgraph's own path.
            return super().updateSpots(dataSet)
        if np.any(mask):
            self.invalidate()


class _TraceSeriesItem(pg.PlotDataItem):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.curve.setParentItem(None)
        self.curve = _ResizeCachedCurveItem()
        self.curve.setParentItem(self)
        self.curve.sigClicked.connect(self.sigClicked)
        old = self.scatter
        old.setParentItem(None)
        self.scatter = _UniformScatterItem()
        self.scatter.setParentItem(self)
        self.scatter.sigClicked.connect(self.scatterClicked)
        self.scatter.sigHovered.connect(self.sigPointsHovered)


class SweepNumberSpinBox(QtWidgets.QSpinBox):
    """Commit typed sweeps on Enter/Tab, step immediately, and revert on Esc."""

    sweepCommitted = QtCore.Signal(int)

    def __init__(self):
        super().__init__()
        self._saved_sweep = 1
        self.setKeyboardTracking(False)
        self.setStyleSheet("QSpinBox {padding: 2px 3px; padding-right: 20px; min-height: 18px;}"
                           "QSpinBox::up-button, QSpinBox::down-button {width: 16px;}"
                           "QSpinBox::up-arrow, QSpinBox::down-arrow {width: 9px; height: 9px;}")
        self.setMinimumWidth(0)
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored,
                           QtWidgets.QSizePolicy.Policy.Fixed)
        self.editingFinished.connect(self._commit_sweep)

    def show_sweep(self, value):
        with QtCore.QSignalBlocker(self):
            self.setValue(value)
        self._saved_sweep = value

    def _commit_sweep(self):
        if self.value() != self._saved_sweep:
            self.sweepCommitted.emit(self.value())

    def stepBy(self, steps):
        super().stepBy(steps)
        self._commit_sweep()

    def keyPressEvent(self, event):
        if event.key() == QtCore.Qt.Key.Key_Escape:
            self.show_sweep(self._saved_sweep)
            event.accept()
            return
        super().keyPressEvent(event)


class TracePlotWidget(RoundedPlotWidget):
    regionChanged = QtCore.Signal(str, tuple)
    windowsChanging = QtCore.Signal(dict)
    windowEditStarted = QtCore.Signal()
    xWindowChanged = QtCore.Signal(tuple)

    def __init__(self) -> None:
        super().__init__(viewBox=AxisZoomViewBox())
        # 160 px keeps the trace editable when a laptop screen squeezes the
        # column; it normally gets 250 px or more (tests/test_small_screens.py).
        self.setMinimumHeight(160)
        self.setSizePolicy(
            QtWidgets.QSizePolicy(
                QtWidgets.QSizePolicy.Policy.Expanding,
                QtWidgets.QSizePolicy.Policy.Expanding,
            )
        )
        self.plot_item = self.getPlotItem()
        self._theme = active_theme()
        self._legend_series = LegendSeries()
        self._region_overlays: dict[str, dict[str, object]] = {}
        self._signal_boundaries: dict[str, pg.InfiniteLine] = {}
        self._laser_marks: dict[str, pg.InfiniteLine] = {}
        self._signal_markers: dict[str, pg.ScatterPlotItem] = {}
        self._hover_series: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        self._measurement_layers: dict[str, pg.PlotDataItem] = {}
        self._measurement_point_limit = 3000
        self._selection_times = np.array([], dtype=float)
        self._selection_channel: str | None = None
        self._sigma_level = 2
        self._zoom_mode = "xy"
        self._interaction_mode = "zoom"
        self._suspend_x_window_signal = False
        self._navigation_active = False
        self._snap_guard = False
        self._last_window_regions = {}
        self._drag_edge = None
        self._drag_pens = {}
        self._window_frame_timer = QtCore.QTimer(self)
        self._window_frame_timer.setSingleShot(True)
        self._window_frame_timer.setInterval(16)
        self._window_frame_timer.timeout.connect(self._draw_window_frame)
        self._overlay_label_timer = QtCore.QTimer(self)
        self._overlay_label_timer.setSingleShot(True)
        self._overlay_label_timer.setInterval(0)
        self._overlay_label_timer.timeout.connect(self._layout_overlay_labels)
        self._measurement_refresh_timer = QtCore.QTimer(self)
        self._measurement_refresh_timer.setSingleShot(True)
        self._measurement_refresh_timer.setInterval(35)
        self._measurement_refresh_timer.timeout.connect(
            self._update_visible_measurement_points
        )
        self.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        self._hover_proxy = pg.SignalProxy(self.scene().sigMouseMoved, rateLimit=60, slot=self._on_scene_mouse_moved)
        self.plot_item.vb.sigXRangeChanged.connect(self._on_x_range_changed)
        self.plot_item.vb.sigYRangeChanged.connect(self._on_y_range_changed)
        self.plot_item.vb.sigResized.connect(self._position_signal_labels)
        self._configure_plot()

        # Floating spot-name label in the top-right corner
        self._spot_name_label = ElidedLabel("", self, elide_mode=QtCore.Qt.TextElideMode.ElideMiddle)
        self._spot_name_label.setObjectName("SpotOverlayLabel")
        self._spot_name_label.setStyleSheet(
            f"color: {self._theme.muted}; font-size: 11px; font-weight: 600;"
            " background: transparent; padding: 2px 6px;"
        )
        self._spot_name_label.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground)
        self._spot_name_label.hide()

        self.show_empty("")

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        if not hasattr(self, "plot_item"):
            return
        if self._navigation_active:
            # Geometry still follows the divider live. Keep legend/label
            # layout out of the drag, and settle the graphics transform now
            # so prepareForPaint does not dirty an already painting view.
            self.plot_item.layout.activate()
            self.plot_item.vb.updateMatrix()
            return
        self._apply_width_layout()
        self._reposition_spot_label()
        self._layout_trace_legend()
        self._position_signal_labels()

    def _apply_width_layout(self) -> None:
        narrow = self.window().width() < 1280
        self.plot_item.layout.setRowFixedHeight(3, 50 if narrow else 62)
        self.plot_item.getAxis("bottom").setHeight(44 if narrow else 54)
        self.plot_item.showAxis("bottom")

    def _layout_trace_legend(self) -> None:
        """Reserve a row outside the data view for narrow-window legends."""
        legend = self.plot_item.legend
        if legend is None:
            return
        outside = self.window().width() < 1280
        if outside != bool(getattr(legend, "_outside_trace", False)):
            # Anchored legends reposition themselves on every geometry change;
            # a fresh unanchored item lets the graphics layout own its position.
            replacement = RoundedLegendItem(
                offset=None if outside else (12, 8),
                labelTextColor=self._theme.axis_text, labelTextSize="9pt" if outside else "10pt",
            )
            for sample, label in legend.items:
                replacement.addItem(sample.item, label.text)
            if getattr(legend, "_outside_trace", False):
                self.plot_item.layout.removeItem(legend)
            if legend.scene() is not None:
                legend.scene().removeItem(legend)
            legend = replacement
            self.plot_item.legend = legend
            if outside:
                legend.setParentItem(self.plot_item)
                self.plot_item.layout.addItem(legend, 4, 1)
                legend.setAcceptedMouseButtons(QtCore.Qt.MouseButton.NoButton)
                legend.layout.setContentsMargins(4, 0, 4, 0)
            else:
                legend.setParentItem(self.plot_item.vb)
            legend._outside_trace = outside
        legend.setColumnCount(max(1, min(6, (self.width()-115)//100)) if outside else 2)
        # Keep the empty legend's graphics-layout geometry valid on narrow
        # canvases, without adding entries or data items.
        legend.setMinimumHeight(1)
        if getattr(self, "_series_items", None):
            self._link_trace_series()

    def _update_spot_label(self, spot_name: str | None) -> None:
        if not hasattr(self, "_spot_name_label"):
            return
        if spot_name:
            self._spot_name_label.setText(spot_name)
            self._spot_name_label.setToolTip(spot_name)
            self._spot_name_label.adjustSize()
            self._reposition_spot_label()
            self._spot_name_label.show()
            self._position_signal_labels()
        else:
            self._spot_name_label.hide()

    def set_overlay_rect(self, rect: QtCore.QRect | None) -> None:
        """Keep the spot name and edge labels clear of controls floating over the plot."""
        if getattr(self, "_overlay_rect", None) != rect:
            self._overlay_rect = rect
            self._position_signal_labels()

    def _reposition_spot_label(self) -> None:
        if not hasattr(self, "_spot_name_label"):
            return
        lbl = self._spot_name_label
        lbl.setMaximumWidth(max(1, self.width() - 28))
        lbl.adjustSize()
        margin = 14
        x = self.width() - lbl.width() - margin
        overlay = getattr(self, "_overlay_rect", None)
        top = 0 if self.window().width() < 1280 else margin
        if overlay is not None and overlay.intersects(QtCore.QRect(x, top, lbl.width(), lbl.height()).adjusted(-6, -4, 6, 4)):
            x = overlay.left() - lbl.width() - 8
            if x < margin:  # no room on the left: go below the controls
                x, top = self.width() - lbl.width() - margin, overlay.bottom() + 6
        lbl.move(max(0, x), max(0, top))

    def _position_signal_labels(self) -> None:
        """Coalesce label updates after view, content and overlay changes."""
        if self._navigation_active:
            return
        if not getattr(self, "_positioning_signal_labels", False) and not self._overlay_label_timer.isActive():
            self._overlay_label_timer.start()

    def _layout_overlay_labels(self) -> None:
        self._reposition_spot_label()
        self._layout_signal_labels()

    def _layout_signal_labels(self) -> None:
        """Keep edge pills outside selection boxes and inside the view."""
        if getattr(self, "_positioning_signal_labels", False):
            return
        self._positioning_signal_labels = True
        try:
            view = self.plot_item.vb
            area = view.sceneBoundingRect().adjusted(5, 5, -5, -5)
            if area.width() <= 0 or area.height() <= 0:
                return
            obstacles = []
            for overlay in self._region_overlays.values():
                if "mean" not in overlay:
                    continue
                start, end = overlay["region"].getRegion()
                mean, spread = overlay["mean"], overlay["spread"]
                rect = QtCore.QRectF(
                    view.mapViewToScene(QtCore.QPointF(start, mean + spread)),
                    view.mapViewToScene(QtCore.QPointF(end, mean - spread)),
                ).normalized().adjusted(-4, -4, 4, 4)
                obstacles.append(rect)
            overlay = getattr(self, "_overlay_rect", None)
            hard_obstacles = []
            if overlay is not None:
                # Controls floating over the plot.
                hard_obstacles.append(self.mapToScene(overlay).boundingRect().adjusted(-4, -4, 4, 4))
                obstacles.extend(hard_obstacles)
            for name in ("signal_start", "signal_end"):
                line = self._signal_boundaries.get(name)
                if line is None:
                    continue
                label = line.label
                x = view.mapViewToScene(QtCore.QPointF(line.value(), 0)).x()
                label.setVisible(view.sceneBoundingRect().left() <= x <= view.sceneBoundingRect().right())
                if not label.isVisible():
                    continue
                size = label.sceneBoundingRect().size()
                width, height = size.width(), size.height()
                if width <= 0 or height <= 0:
                    continue
                left = x - width - 5 if name == "signal_start" else x + 5
                left = max(area.left(), min(left, area.right() - width))
                # Try the top first, then lanes above/below each obstacle.
                candidates = [area.top(), area.bottom() - height]
                for obstacle in obstacles:
                    candidates.extend((obstacle.top() - height - 5, obstacle.bottom() + 5))
                # A very short plot may lack two vertical lanes. In that case
                # slide along the nearest box edge rather than cover a pill.
                left_candidates = [left]
                for obstacle in obstacles:
                    left_candidates.extend((obstacle.left() - width - 5, obstacle.right() + 5))
                left_candidates = sorted(set(left_candidates), key=lambda x: abs(x - left))
                placement = next((
                    (candidate_x, y) for blocked in (obstacles, hard_obstacles)
                    for candidate_x in left_candidates for y in sorted(candidates)
                    if area.left() <= candidate_x <= area.right() - width
                    and area.top() <= y <= area.bottom() - height
                    and not any(QtCore.QRectF(candidate_x, y, width, height).intersects(rect)
                                for rect in blocked)
                ), None)
                if placement is None:
                    # No visible lane remains when controls fill the view.
                    label.hide()
                    continue
                left, top = placement
                anchor = ((x - left) / width, 0.5)
                label.anchors = [anchor, anchor]
                position = 1 - (top + height / 2 - view.sceneBoundingRect().top()) / max(1, view.height())
                label.setPosition(position)
                occupied = QtCore.QRectF(left, top, width, height).adjusted(-5, -5, 5, 5)
                obstacles.append(occupied)
                hard_obstacles.append(occupied)
        finally:
            self._positioning_signal_labels = False

    def apply_theme(self, theme: ThemeSpec) -> None:
        if theme == self._theme:
            return
        self._theme = theme
        self.setBackground(theme.plot_background)
        self._configure_plot()
        for line in self._laser_marks.values():
            line.setPen(pg.mkPen(theme.muted, width=1, style=QtCore.Qt.PenStyle.DashLine))
        if hasattr(self, "_spot_name_label"):
            self._spot_name_label.setStyleSheet(f"color: {theme.muted}; background: transparent; padding: 2px 6px; font-size: 11px;")
        self._position_signal_labels()

    def _configure_plot(self) -> None:
        if getattr(self, "_configured_theme", None) == self._theme:
            return
        self._configured_theme = self._theme
        self.setBackground(self._theme.plot_background)
        self.showGrid(x=True, y=True, alpha=self._theme.grid_alpha)
        self.setMenuEnabled(False)
        self._apply_zoom_mode()
        self._apply_interaction_mode()
        self.setClipToView(True)
        self.plot_item.hideButtons()
        self.plot_item.setContentsMargins(20, 16, 20, 8)
        narrow = self.window().width() < 1280
        self.plot_item.layout.setRowFixedHeight(3, 50 if narrow else 62)
        label_style = {"color": self._theme.axis_text, "font-size": "15px", "font-weight": "600"}
        self.plot_item.setLabel("bottom", "Acquisition Time (s)", **label_style)
        self.plot_item.setLabel("left", "Counts / cps", **label_style)
        tick_font = QtGui.QFont()
        tick_font.setPointSizeF(11.5)
        left_axis = self.plot_item.getAxis("left")
        bottom_axis = self.plot_item.getAxis("bottom")
        left_axis.setPen(self._theme.plot_grid)
        bottom_axis.setPen(self._theme.plot_grid)
        left_axis.setTextPen(self._theme.axis_text)
        bottom_axis.setTextPen(self._theme.axis_text)
        left_axis.setStyle(tickFont=tick_font, tickTextOffset=10, autoExpandTextSpace=False)
        bottom_axis.setStyle(tickFont=tick_font, tickTextOffset=6, autoExpandTextSpace=True)
        left_axis.setWidth(88)
        bottom_axis.setHeight(44 if narrow else 54)
        self.plot_item.showAxis("bottom")

    def closeEvent(self, event):
        self._window_frame_timer.stop()
        self._overlay_label_timer.stop()
        self._measurement_refresh_timer.stop()
        super().closeEvent(event)

    def _reset_items(self) -> None:
        self._legend_series.reset()
        legend = self.plot_item.legend
        if legend is not None and legend.scene() is not None:
            if getattr(legend, "_outside_trace", False):
                self.plot_item.layout.removeItem(legend)
            legend.scene().removeItem(legend)
            self.plot_item.legend = None
        self._window_frame_timer.stop()
        self._finish_window_feedback()
        self.plot_item.clear()
        self._drag_readout = None
        self._last_window_regions = {}
        self._series_items = {}
        self._region_overlays = {}
        self._signal_boundaries = {}
        self._laser_marks = {}
        self._signal_markers = {}
        self._hover_series = {}
        self._hover_spans = _spot_time_spans(pd.DataFrame())
        self._hover_spot_name = None
        self._measurement_layers = {}
        self._selection_times = np.array([], dtype=float)
        self._selection_channel = None
        self._configure_plot()
        _rounded_legend(self.plot_item, offset=(12, 8), labelTextColor=self._theme.axis_text, labelTextSize="10pt", colCount=2)
        self._layout_trace_legend()

    def set_laser_marks(
        self, on_time: float | None = None, off_time: float | None = None,
        *, transport_delay_s: float | None = None,
    ) -> None:
        """Show noninteractive firing marks on the session time axis."""
        for line in self._laser_marks.values():
            self.plot_item.removeItem(line)
        self._laser_marks.clear()
        delay = 0.0 if transport_delay_s is None else transport_delay_s
        for name, value in (("on", on_time), ("off", off_time)):
            if value is None or not np.isfinite(value):
                continue
            text = "Laser on (+delay)" if name == "on" else "Laser off"
            note = ("transport delay unknown; using 0 s" if transport_delay_s is None
                    else f"transport delay {delay:.2f} s")
            line = pg.InfiniteLine(
                pos=float(value + delay), angle=90, movable=False,
                pen=pg.mkPen(self._theme.muted, width=1, style=QtCore.Qt.PenStyle.DashLine),
            )
            line.setAcceptedMouseButtons(QtCore.Qt.MouseButton.NoButton)
            line.setAcceptHoverEvents(False)
            line.setZValue(1)
            line.setToolTip(f"{text}: {value + delay:.2f} s ({note})")
            self.plot_item.addItem(line, ignoreBounds=True)
            self._laser_marks[name] = line

    def show_spot(
        self,
        spot_data: pd.DataFrame,
        channels: list[str],
        channel_colors: dict[str, str],
        regions: dict[str, tuple[float, float] | None],
        *,
        editable_regions: bool = False,
        y_label: str = "Counts / cps",
        stats_channel: str | None = None,
        region_colors: dict[str, str] | None = None,
        spot_name: str | None = None,
        plateau_filter_method: str = "none",
        selection_frame: pd.DataFrame | None = None,
    ) -> None:
        """Show session traces with selections evaluated for one active spot.

        ``spot_data`` may contain the complete session so the user can widen
        the overview navigator beyond the active ablation. Selection points,
        statistics, and point-snapping use ``selection_frame`` when supplied,
        keeping the reviewed spot isolated from neighboring acquisitions.
        """
        if spot_data.empty:
            self.show_empty("")
            self._update_spot_label(None)
            return
        if not channels:
            self.show_empty("Check one or more channels to display traces.", y_label=y_label)
            self._update_spot_label(None)
            return

        self._reset_items()
        self._update_spot_label(spot_name)
        self._hover_spans = _spot_time_spans(spot_data)
        self._hover_spot_name = spot_name if "spot_name" not in spot_data else None
        label_style = {"color": self._theme.axis_text, "font-size": "15px", "font-weight": "600"}
        self.plot_item.setLabel("left", y_label, **label_style)
        x_values = spot_data["Time"].to_numpy(dtype=float)
        y_min = None
        y_max = None
        region_channel = stats_channel or channels[0]
        active_selection_frame = (
            selection_frame
            if selection_frame is not None and not selection_frame.empty
            else spot_data
        )
        self._selection_times = active_selection_frame["Time"].to_numpy(
            dtype=float
        )
        self._selection_channel = region_channel
        colors = _resolved_region_colors(region_colors)
        point_size = 5.5 if len(channels) <= 4 else 4.0

        for channel in channels:
            if channel not in spot_data:
                continue
            y_values = spot_data[channel].to_numpy(dtype=float)
            color = channel_colors.get(channel, "#69e2ff")
            curve = _ResizeCachedSeriesItem(
                x_values,
                y_values,
                pen=pg.mkPen(color, width=1.8),
                name=channel,
            )
            self.plot_item.addItem(curve)
            curve.setDownsampling(auto=True, method="peak")
            curve.setClipToView(True)
            curve.setZValue(2)

            # Draw sampled sweeps as a separate layer.  Keeping the points
            # separate from the connecting curve lets selection uncertainty
            # envelopes remain behind the observations while the mean bars
            # remain readable.  Automatic downsampling and clipping keep a
            # full-session trace responsive even when many channels are on.
            measurements = self.plot_item.plot(
                [],
                [],
                pen=None,
                symbol="o",
                symbolSize=point_size,
                symbolBrush=pg.mkBrush(color),
                symbolPen=pg.mkPen(self._theme.plot_background, width=0.7),
            )
            measurements.setDownsampling(auto=True, method="subsample")
            measurements.setClipToView(True)
            measurements.setZValue(5)
            measurements.setProperty("measurement_points", True)
            self._measurement_layers[channel] = measurements
            self._series_items[channel] = curve
            self._hover_series[channel] = (x_values, y_values)
            finite_values = y_values[np.isfinite(y_values)]
            if finite_values.size:
                current_min = float(np.min(finite_values))
                current_max = float(np.max(finite_values))
                y_min = current_min if y_min is None else min(y_min, current_min)
                y_max = current_max if y_max is None else max(y_max, current_max)

        if regions.get("baseline"):
            self._add_region("baseline", regions["baseline"], colors["baseline"], 44, movable=editable_regions, frame=active_selection_frame, stats_channel=region_channel, plateau_filter_method="none")
        if regions.get("plateau"):
            self._add_region("plateau", regions["plateau"], colors["plateau"], 52, movable=editable_regions, frame=active_selection_frame, stats_channel=region_channel, plateau_filter_method=plateau_filter_method)
        signal_region = regions.get("signal")
        if signal_region:
            minimum_time = float(np.nanmin(self._selection_times))
            maximum_time = float(np.nanmax(self._selection_times))
            self._add_signal_boundary(
                "signal_start",
                float(signal_region[0]),
                "#00e676",
                "signal start",
                movable=editable_regions,
                bounds=(minimum_time, maximum_time),
            )
            self._add_signal_boundary(
                "signal_end",
                float(signal_region[1]),
                "#ff8c1a",
                "signal end",
                movable=editable_regions,
                bounds=(minimum_time, maximum_time),
            )

        self._last_window_regions = self.current_regions()
        self._link_trace_series()
        self.setXRange(float(np.min(x_values)), float(np.max(x_values)), padding=0.01)
        if y_min is not None and y_max is not None:
            lower = y_min - max(1.0, abs(y_min) * 0.08)
            upper = y_max + max(1.0, abs(y_max) * 0.08)
            self.setYRange(lower, upper, padding=0.02)

    def show_series(
        self,
        frame: pd.DataFrame,
        series_names: list[str],
        series_colors: dict[str, str],
        *,
        y_label: str,
        line_style: str = "line",
    ) -> None:
        if frame.empty:
            self.show_empty("")
            return
        if not series_names:
            self.show_empty("Check one or more channels to display traces.", y_label=y_label)
            return

        order = [name for name in series_names if name in frame]
        retained = [name for name in self._series_items if name in order]
        appended = [name for name in order if name not in self._series_items]
        if self._measurement_layers or not self._series_items or retained + appended != order:
            self._reset_items()
        wanted = set(series_names)
        for name in list(self._series_items):
            if name not in wanted or name not in frame:
                self.plot_item.removeItem(self._series_items.pop(name))
                if self.plot_item.legend is not None:
                    self.plot_item.legend.removeItem(name)
        self._hover_series = {}
        self._hover_spans = _spot_time_spans(frame)
        label_style = {"color": self._theme.axis_text, "font-size": "15px", "font-weight": "600"}
        self.plot_item.setLabel("left", y_label, **label_style)
        x_values = frame["Time"].to_numpy(dtype=float)
        y_min = None
        y_max = None

        for name in series_names:
            if name not in frame:
                continue
            y_values = frame[name].to_numpy(dtype=float)
            finite_values = y_values[np.isfinite(y_values)]
            if not finite_values.size:
                if name in self._series_items:
                    self.plot_item.removeItem(self._series_items.pop(name))
                    if self.plot_item.legend is not None:
                        self.plot_item.legend.removeItem(name)
                continue
            color = series_colors.get(name, "#1f63cf")
            symbol = None if line_style == "line" else "o"
            # Configure clipping before the first data assignment. Creating a
            # populated item first builds the full-session symbol atlas even
            # though the attached view will immediately downsample it.
            curve = self._series_items.get(name)
            if curve is None:
                curve = _TraceSeriesItem(name=name)
                curve.setDownsampling(auto=True, method="peak")
                curve.setClipToView(True)
                self.plot_item.addItem(curve)
                self._series_items[name] = curve
            curve.setData(
                x_values, y_values,
                pen=pg.mkPen(color, width=2.0),
                symbol=symbol,
                symbolSize=5 if symbol else None,
                symbolBrush=pg.mkBrush(color) if symbol else None,
                symbolPen=pg.mkPen(color, width=1) if symbol else None,
            )
            self._hover_series[name] = (x_values, y_values)
            current_min = float(np.min(finite_values))
            current_max = float(np.max(finite_values))
            y_min = current_min if y_min is None else min(y_min, current_min)
            y_max = current_max if y_max is None else max(y_max, current_max)

        self._link_trace_series()
        ranges = dict(xRange=(float(np.min(x_values)), float(np.max(x_values))))
        if y_min is not None and y_max is not None:
            lower = y_min - abs(y_min) * 0.08 if y_min < 0 else y_min * 0.92
            upper = y_max * 1.08 if y_max > 0 else 1.0
            ranges["yRange"] = (lower, upper)
        self.plot_item.vb.setRange(**ranges, padding=0.02)

    def _link_trace_series(self):
        for channel, curve in self._series_items.items():
            companions = []
            if channel in self._measurement_layers:
                companions.append(self._measurement_layers[channel])
            if channel == self._selection_channel:
                companions.extend(self._signal_markers.values())
            for overlay in self._region_overlays.values():
                if overlay["channel"] == channel:
                    # The region is the shared selection window, not part of the series.
                    companions.extend(overlay[key] for key in (
                        "fill", "mean_line", "upper_line", "lower_line", "selected_points",
                        "excluded_points", "excluded_segments", "excluded_segment_mask"))
            self._legend_series.bind(channel, curve, companions, legend=self.plot_item.legend)

    def current_regions(self) -> dict[str, tuple[float, float] | None]:
        regions = {
            name: tuple(sorted(float(value) for value in region["region"].getRegion()))
            for name, region in self._region_overlays.items()
        }
        signal_start = self._signal_boundaries.get("signal_start")
        signal_end = self._signal_boundaries.get("signal_end")
        regions["signal"] = (
            tuple(
                sorted(
                    (
                        float(signal_start.value()),
                        float(signal_end.value()),
                    )
                )
            )
            if signal_start is not None and signal_end is not None
            else None
        )
        return regions

    def show_empty(self, message: str, *, y_label: str = "Counts / cps") -> None:
        self._reset_items()
        label_style = {"color": self._theme.axis_text, "font-size": "15px", "font-weight": "600"}
        self.plot_item.setLabel("left", y_label, **label_style)
        self.plot_item.setLabel("bottom", "Acquisition Time", units="s", **label_style)
        self._update_spot_label(None)
        if message:
            text_item = pg.TextItem(
                html=f"<div style='color:{self._theme.muted}; font-size:13pt; font-weight:600'>{message}</div>",
                anchor=(0.5, 0.5),
            )
            text_item.setPos(0.5, 0.5)
            self.plot_item.addItem(text_item)
        self.setXRange(0.0, 1.0, padding=0.0)
        self.setYRange(0.0, 1.0, padding=0.0)

    def visible_x_range(self) -> tuple[float, float]:
        x_range, _y_range = self.plot_item.viewRange()
        return float(x_range[0]), float(x_range[1])

    def visible_y_range(self) -> tuple[float, float]:
        _x_range, y_range = self.plot_item.viewRange()
        return float(y_range[0]), float(y_range[1])

    def set_x_window(self, bounds: tuple[float, float]) -> None:
        start_value, end_value = sorted(float(value) for value in bounds)
        self._suspend_x_window_signal = True
        try:
            if self._navigation_active:
                self._segment_navigation_lines()
            self.setXRange(start_value, end_value, padding=0.0)
            if self._navigation_active:
                # Commit the transform before QGraphicsView starts painting.
                # Doing it in prepareForPaint dirties the scene mid-paint and
                # otherwise schedules a second paint for the same x window.
                self.plot_item.vb.updateMatrix()
        finally:
            self._suspend_x_window_signal = False

    def set_navigation_active(self, active: bool) -> None:
        """Defer labels and sweep glyph rebuilds while navigating or resizing."""
        if active == self._navigation_active:
            return
        self._navigation_active = active
        if active:
            self._overlay_label_timer.stop()
            self._measurement_refresh_timer.stop()
        else:
            for series in self._series_items.values():
                curve = series.curve
                if hasattr(curve, "_navigation_line_mode"):
                    curve.setSegmentedLineMode(curve._navigation_line_mode)
                    del curve._navigation_line_mode
            # Resizes during the drag skipped the width-dependent layout.
            self._apply_width_layout()
            self._layout_trace_legend()
            self._position_signal_labels()
            self._measurement_refresh_timer.start()

    def _segment_navigation_lines(self) -> None:
        # Keep antialiasing, but avoid Qt's expensive joined-path stroker
        # while moving. Change modes inside the coalesced x update so it does
        # not request an extra paint before that update arrives.
        for series in self._series_items.values():
            curve = series.curve
            if not hasattr(curve, "_navigation_line_mode"):
                curve._navigation_line_mode = curve.opts["segmentedLineMode"]
                curve.setSegmentedLineMode("on")

    def set_resize_active(self, active: bool) -> None:
        """Scale antialiased curve rasters while a panel divider is held."""
        self.set_navigation_active(active)
        if active:
            self._segment_navigation_lines()
        for series in self._series_items.values():
            series.curve.set_resize_active(active)

    def set_y_window(self, bounds: tuple[float, float]) -> None:
        lower, upper = sorted(float(value) for value in bounds)
        self.setYRange(lower, upper, padding=0.0)

    def fit_y_to_visible_data(self) -> None:
        if not self._hover_series:
            return
        x_start, x_end = self.visible_x_range()
        y_min: float | None = None
        y_max: float | None = None

        for x_values, y_values in self._hover_series.values():
            mask = (x_values >= x_start) & (x_values <= x_end) & np.isfinite(y_values)
            if not np.any(mask):
                continue
            local_values = y_values[mask]
            if local_values.size >= 8:
                local_min = float(np.quantile(local_values, 0.01))
                local_max = float(np.quantile(local_values, 0.995))
            else:
                local_min = float(np.min(local_values))
                local_max = float(np.max(local_values))
            y_min = local_min if y_min is None else min(y_min, local_min)
            y_max = local_max if y_max is None else max(y_max, local_max)

        if y_min is None or y_max is None:
            return
        span = max(y_max - y_min, 1.0)
        lower = y_min - span * 0.03
        if y_min >= 0.0 and lower < span * 0.02:
            lower = 0.0
        upper = y_max + span * 0.10
        self.setYRange(lower, upper, padding=0.0)

    def set_zoom_mode(self, mode: str) -> None:
        self._zoom_mode = mode if mode in {"xy", "x", "y"} else "xy"
        self._apply_zoom_mode()

    def zoom_mode(self) -> str:
        return self._zoom_mode

    def set_interaction_mode(self, mode: str) -> None:
        mode = mode if mode in {"pan", "zoom"} else "zoom"
        if mode == self._interaction_mode:
            return
        self._interaction_mode = mode
        self._apply_interaction_mode()

    def interaction_mode(self) -> str:
        return self._interaction_mode

    def _apply_interaction_mode(self) -> None:
        if self._interaction_mode == "pan":
            self.plot_item.vb.setMouseMode(pg.ViewBox.PanMode)
        else:
            self.plot_item.vb.setMouseMode(pg.ViewBox.RectMode)

    def _apply_zoom_mode(self) -> None:
        self.plot_item.vb.set_zoom_axes(self._zoom_mode)

    def set_sigma_level(self, sigma_level: int) -> None:
        self._sigma_level = 1 if sigma_level <= 1 else 2
        for region_name in list(self._region_overlays):
            self._update_region_overlay(region_name)

    def sigma_level(self) -> int:
        return self._sigma_level

    def _add_region(
        self,
        name: str,
        bounds: tuple[float, float],
        color: str,
        alpha: int,
        *,
        movable: bool,
        frame: pd.DataFrame,
        stats_channel: str | None,
        plateau_filter_method: str,
    ) -> None:
        base_color = pg.mkColor(color)
        region = pg.LinearRegionItem(
            values=sorted(bounds),
            movable=movable,
            swapMode=None if name == "plateau" else "sort",
            # The statistical FillBetweenItem below is the visible selection
            # box.  Keeping the region brush transparent avoids painting a
            # full-height vertical strip through unrelated channels.
            brush=pg.mkBrush(0, 0, 0, 0),
            hoverBrush=pg.mkBrush(
                base_color.red(),
                base_color.green(),
                base_color.blue(),
                14,
            ),
        )
        edge_pen = pg.mkPen(
            base_color.red(),
            base_color.green(),
            base_color.blue(),
            145 if movable else 70,
            width=1.3,
        )
        hover_pen = pg.mkPen(color, width=3.0)
        for line in region.lines:
            line.setPen(edge_pen)
            line.setHoverPen(hover_pen)
            # InfiniteLine's hit rectangle adds marker radius + pen/2 + 1 px.
            # Reserve five pixels even without a marker: about 8 px to grab.
            line._maxMarkerSize = 5
            line.setCursor(QtCore.Qt.CursorShape.SizeHorCursor)
        region.setCursor(QtCore.Qt.CursorShape.SizeHorCursor)
        region.setZValue(6)
        mean_line = pg.PlotDataItem(pen=pg.mkPen(color, width=2.5))
        upper_line = pg.PlotDataItem(pen=pg.mkPen(base_color.red(), base_color.green(), base_color.blue(), max(120, alpha * 4), width=1.3))
        lower_line = pg.PlotDataItem(pen=pg.mkPen(base_color.red(), base_color.green(), base_color.blue(), max(120, alpha * 4), width=1.3))
        fill = pg.FillBetweenItem(upper_line, lower_line, brush=pg.mkBrush(base_color.red(), base_color.green(), base_color.blue(), alpha))
        fill.setZValue(3)
        mean_line.setZValue(4)
        upper_line.setZValue(3)
        lower_line.setZValue(3)
        selected_points = pg.ScatterPlotItem(
            symbol="o",
            size=8.0,
            pen=pg.mkPen(self._theme.plot_background, width=1.0),
            brush=pg.mkBrush(color),
        )
        selected_points.setZValue(9)
        excluded_points = pg.ScatterPlotItem(
            symbol="o",
            size=9.0,
            pen=pg.mkPen(color, width=2.0),
            brush=pg.mkBrush(self._theme.plot_background),
        )
        excluded_points.setZValue(10)
        excluded_segments = pg.PlotDataItem(
            pen=pg.mkPen(
                color,
                width=1.8,
                style=QtCore.Qt.PenStyle.DashLine,
            )
        )
        excluded_segments.setZValue(8)
        excluded_segment_mask = pg.PlotDataItem(
            pen=pg.mkPen(self._theme.plot_background, width=4.2)
        )
        excluded_segment_mask.setZValue(7)

        self.plot_item.addItem(region)
        self.plot_item.addItem(fill)
        self.plot_item.addItem(upper_line)
        self.plot_item.addItem(lower_line)
        self.plot_item.addItem(mean_line)
        self.plot_item.addItem(excluded_segment_mask)
        self.plot_item.addItem(excluded_segments)
        self.plot_item.addItem(selected_points)
        self.plot_item.addItem(excluded_points)

        overlay_frame = frame[["Time", stats_channel]].dropna().copy() if stats_channel and stats_channel in frame else frame[["Time"]].copy()
        self._region_overlays[name] = {
            "region": region,
            "fill": fill,
            "mean_line": mean_line,
            "upper_line": upper_line,
            "lower_line": lower_line,
            "frame": overlay_frame,
            "channel": stats_channel,
            "selected_points": selected_points,
            "excluded_points": excluded_points,
            "excluded_segments": excluded_segments,
            "excluded_segment_mask": excluded_segment_mask,
            "plateau_filter_method": normalize_plateau_filter_method(
                plateau_filter_method
            ),
        }
        self._update_region_overlay(name)

        if movable:
            region.sigRegionChanged.connect(lambda _item, region_name=name: self._on_region_position_changed(region_name))
            region.sigRegionChangeFinished.connect(lambda _item, region_name=name: self._emit_region_change(region_name))

    def _add_signal_boundary(
        self,
        name: str,
        value: float,
        color: str,
        label: str,
        *,
        movable: bool,
        bounds: tuple[float, float],
    ) -> None:
        """Add a draggable signal edge within the active acquisition."""
        line = pg.InfiniteLine(
            pos=value,
            angle=90,
            movable=movable,
            pen=pg.mkPen(color, width=2.6),
            hoverPen=pg.mkPen(color, width=4.0),
        )
        line._maxMarkerSize = 5
        line.setCursor(QtCore.Qt.CursorShape.SizeHorCursor)
        line.label = _PillLineLabel(line, text=label, position=0.93, color=self._theme.axis_text, movable=movable)
        line.label.textItem.document().setDocumentMargin(6)
        line.label.position_callback = self._position_signal_labels
        line.setBounds(tuple(sorted(float(item) for item in bounds)))
        line.setZValue(12)
        self.plot_item.addItem(line)
        self._signal_boundaries[name] = line
        self._position_signal_labels()
        marker = pg.ScatterPlotItem(
            symbol="d" if name == "signal_start" else "s",
            size=15 if name == "signal_start" else 13,
            pen=pg.mkPen(self._theme.plot_background, width=1.4),
            brush=pg.mkBrush(color),
        )
        marker.setZValue(14)
        self.plot_item.addItem(marker)
        self._signal_markers[name] = marker
        self._update_signal_marker(name)
        if movable:
            line.sigPositionChanged.connect(
                lambda _item, boundary_name=name: self._on_signal_position_changed(
                    boundary_name
                )
            )
            line.sigPositionChangeFinished.connect(
                lambda _item, boundary_name=name: self._emit_signal_change(
                    boundary_name
                )
            )

    def _nearest_measurement_time(self, value: float) -> float:
        """Return the measured sweep time nearest a dragged boundary."""
        finite_times = self._selection_times[
            np.isfinite(self._selection_times)
        ]
        if not finite_times.size:
            return float(value)
        return float(finite_times[np.argmin(np.abs(finite_times - value))])

    def _on_signal_position_changed(self, boundary_name: str) -> None:
        if self._snap_guard:
            return
        line = self._signal_boundaries.get(boundary_name)
        if line is not None:
            self._move_window(boundary_name, float(line.value()))

    def _on_region_position_changed(self, region_name):
        if self._snap_guard:
            return
        region = self._region_overlays[region_name]["region"]
        bounds = tuple(float(v) for v in region.getRegion())
        if region_name == "plateau" and self._last_window_regions.get("plateau"):
            previous = self._last_window_regions["plateau"]
            moving = [i for i, line in enumerate(region.lines) if line.moving]
            if region.moving or (not moving and all(a != b for a, b in zip(bounds, previous))):
                translated = np.isclose(bounds[0] - previous[0], bounds[1] - previous[1])
                kind = "plateau" if region.moving or translated or self._drag_edge == "plateau" else "plateau_range"
                self._move_window(kind, bounds)
            else:
                i = moving[0] if moving else (0 if bounds[0] != previous[0] else 1)
                self._move_window(("plateau_start", "plateau_end")[i], bounds[i])
        else:
            self._move_window(region_name, bounds)

    def _move_window(self, edge, value):
        if self._drag_edge is None:
            self.windowEditStarted.emit()
        previous = self._last_window_regions or self.current_regions()
        if edge == "baseline":
            updated = dict(previous)
            updated[edge] = tuple(sorted(self._nearest_measurement_time(v) for v in value))
        else:
            updated = constrain_window_edit(self._selection_times, previous, edge, value)
        self._snap_guard = True
        try:
            for name in ("baseline", "plateau"):
                if updated.get(name) and name in self._region_overlays:
                    self._region_overlays[name]["region"].setRegion(updated[name])
            for i, name in enumerate(("signal_start", "signal_end")):
                if updated.get("signal") and name in self._signal_boundaries:
                    self._signal_boundaries[name].setValue(updated["signal"][i])
        finally:
            self._snap_guard = False
        self._last_window_regions = updated
        self._show_window_feedback(edge, previous, updated)
        self.windowsChanging.emit(updated)
        if not self._window_frame_timer.isActive():
            self._window_frame_timer.start()

    def _window_lines(self):
        lines = dict(self._signal_boundaries)
        for name, overlay in self._region_overlays.items():
            lines[name + "_start"], lines[name + "_end"] = overlay["region"].lines
        return lines

    def _show_window_feedback(self, edge, before, after):
        self._drag_edge = edge
        lines = self._window_lines()
        active = {"plateau_start", "plateau_end"} if edge in {"plateau", "plateau_range"} else {edge}
        for name in EDGE_NAMES:
            window, side = name.rsplit("_", 1)
            i = 0 if side == "start" else 1
            if before.get(window) and after.get(window) and before[window][i] != after[window][i]:
                active.add(name)
        for name in active:
            if name in lines:
                line = lines[name]
                if name not in self._drag_pens:
                    self._drag_pens[name] = QtGui.QPen(line.pen)
                line.setPen(pg.mkPen(line.pen.color(), width=4))
        if not getattr(self, "_drag_readout", None):
            self._drag_readout = pg.TextItem(color=self._theme.axis_text,
                                             fill=pg.mkBrush(self._theme.plot_background),
                                             anchor=(0, 1))
            self._drag_readout.setZValue(30)
            self.plot_item.addItem(self._drag_readout, ignoreBounds=True)
        read_edge = "plateau_end" if edge in {"plateau", "plateau_range"} else edge
        window, side = read_edge.rsplit("_", 1) if "_" in read_edge else (read_edge, "end")
        value = after[window][0 if side == "start" else 1]
        sweep = int(np.argmin(np.abs(self._selection_times - value))) + 1
        label = EDGE_LABELS[EDGE_NAMES.index(read_edge)] if read_edge in EDGE_NAMES else "Baseline"
        self._drag_readout.setText(f"{label} · sweep {sweep} · {value:.6g} s")
        x_range, y_range = self.plot_item.vb.viewRange()
        # Keep the text inside the view when an edge approaches the right side.
        self._drag_readout.setAnchor((1 if value > sum(x_range) / 2 else 0, 1))
        self._drag_readout.setPos(value, y_range[1] - (y_range[1] - y_range[0]) * .12)
        self._drag_readout.show()

    def _draw_window_frame(self):
        # Move the cached uncertainty box without recalculating statistics.
        # Qt coalesces paint requests; this timer limits overlay data to 60 Hz.
        for overlay in self._region_overlays.values():
            bounds = sorted(overlay["region"].getRegion())
            mean = overlay.get("mean")
            if mean is None:
                continue
            spread = overlay.get("spread", 0)
            for name, y in (("mean_line", mean), ("upper_line", mean + spread),
                            ("lower_line", mean - spread)):
                overlay[name].setData(bounds, [y, y])
        for name in self._signal_boundaries:
            self._update_signal_marker(name)
        self._position_signal_labels()

    def _finish_window_feedback(self):
        self._window_frame_timer.stop()
        lines = self._window_lines()
        for name, pen in self._drag_pens.items():
            if name in lines:
                lines[name].setPen(pen)
        self._drag_pens.clear()
        self._drag_edge = None
        if getattr(self, "_drag_readout", None) is not None:
            self._drag_readout.hide()

    def _finish_window_edit(self):
        self._finish_window_feedback()
        for name in self._region_overlays:
            self._update_region_overlay(name)
        for name in self._signal_boundaries:
            self._update_signal_marker(name)

    def _update_signal_marker(self, boundary_name: str) -> None:
        """Place a signal-start/end glyph on the selected display channel."""
        marker = self._signal_markers.get(boundary_name)
        line = self._signal_boundaries.get(boundary_name)
        series = self._hover_series.get(self._selection_channel or "")
        if marker is None or line is None or series is None:
            return
        x_values, y_values = series
        if not len(x_values):
            return
        index = int(np.argmin(np.abs(x_values - float(line.value()))))
        marker.setData(
            x=[float(x_values[index])],
            y=[float(y_values[index])],
        )

    def _emit_signal_change(self, boundary_name: str) -> None:
        """Report the combined signal interval after either edge moves."""
        if self._snap_guard:
            return
        self._finish_window_edit()
        start = self._signal_boundaries.get("signal_start")
        end = self._signal_boundaries.get("signal_end")
        if start is None or end is None:
            return
        bounds = tuple(sorted((float(start.value()), float(end.value()))))
        self.regionChanged.emit(boundary_name, bounds)

    def _update_region_overlay(self, region_name: str) -> None:
        """Calculate selection statistics on installation or drag release."""
        overlay = self._region_overlays.get(region_name)
        if overlay is None:
            return
        start_value, end_value = sorted(float(value) for value in overlay["region"].getRegion())
        frame = overlay["frame"]
        stats_channel = overlay["channel"]
        if frame.empty or stats_channel is None or stats_channel not in frame:
            return
        subset = frame[
            (frame["Time"] >= start_value) & (frame["Time"] < end_value)
        ]
        if subset.empty:
            overlay["selected_points"].setData([], [])
            overlay["excluded_points"].setData([], [])
            overlay["excluded_segments"].setData([], [])
            overlay["excluded_segment_mask"].setData([], [])
            return
        selected_times = subset["Time"].to_numpy(dtype=float)
        y_values = subset[stats_channel].to_numpy(dtype=float)
        finite_mask = np.isfinite(selected_times) & np.isfinite(y_values)
        inlier_mask = finite_mask.copy()
        if (
            region_name == "plateau"
            and overlay["plateau_filter_method"] == "excel_2sigma"
            and finite_mask.sum() >= 3
        ):
            local_mask = excel_plateau_inlier_mask(
                selected_times[finite_mask],
                y_values[finite_mask],
            )
            inlier_mask[:] = False
            inlier_mask[np.flatnonzero(finite_mask)] = local_mask
        excluded_mask = finite_mask & ~inlier_mask
        overlay["selected_points"].setData(
            x=selected_times[inlier_mask],
            y=y_values[inlier_mask],
        )
        overlay["excluded_points"].setData(
            x=selected_times[excluded_mask],
            y=y_values[excluded_mask],
        )
        dashed_x: list[float] = []
        dashed_y: list[float] = []
        for index in range(max(0, len(selected_times) - 1)):
            if not (finite_mask[index] and finite_mask[index + 1]):
                continue
            if excluded_mask[index] or excluded_mask[index + 1]:
                dashed_x.extend(
                    [selected_times[index], selected_times[index + 1], np.nan]
                )
                dashed_y.extend([y_values[index], y_values[index + 1], np.nan])
        overlay["excluded_segments"].setData(dashed_x, dashed_y)
        overlay["excluded_segment_mask"].setData(dashed_x, dashed_y)

        finite_values = y_values[inlier_mask]
        if finite_values.size == 0:
            return
        mean_value = float(np.mean(finite_values))
        std_value = float(np.std(finite_values, ddof=1)) if finite_values.size > 1 else 0.0
        spread = self._sigma_level * std_value
        x_bounds = np.array([start_value, end_value], dtype=float)

        overlay["mean_line"].setData(x_bounds, np.array([mean_value, mean_value], dtype=float))
        overlay["upper_line"].setData(x_bounds, np.array([mean_value + spread, mean_value + spread], dtype=float))
        overlay["lower_line"].setData(x_bounds, np.array([mean_value - spread, mean_value - spread], dtype=float))
        overlay["mean"] = mean_value
        overlay["std"] = std_value
        overlay["spread"] = spread
        overlay["included_count"] = int(inlier_mask.sum())
        overlay["excluded_count"] = int(excluded_mask.sum())
        self._update_region_span(overlay)
        self._position_signal_labels()

    def _region_stats_text(self, x_value: float) -> list[str]:
        texts: list[str] = []
        for region_name, overlay in self._region_overlays.items():
            start_value, end_value = sorted(float(value) for value in overlay["region"].getRegion())
            if start_value <= x_value <= end_value and "mean" in overlay and "std" in overlay:
                mean_value = float(overlay["mean"])
                std_value = float(overlay["std"])
                sigma = self._sigma_level
                included = int(overlay.get("included_count", 0))
                excluded = int(overlay.get("excluded_count", 0))
                exclusion_note = (
                    f", {excluded} excluded" if excluded else ""
                )
                texts.append(
                    f"{region_name}: n={included}{exclusion_note}, "
                    f"mean {mean_value:,.2f}, {sigma}σ ±{sigma * std_value:,.2f}"
                )
        return texts

    def _emit_region_change(self, region_name: str) -> None:
        if self._snap_guard:
            return
        overlay = self._region_overlays.get(region_name)
        if overlay is None:
            return
        current = tuple(sorted(float(value) for value in overlay["region"].getRegion()))
        if current != self._last_window_regions.get(region_name):
            self._on_region_position_changed(region_name)
        self._finish_window_edit()
        bounds = tuple(sorted(float(value) for value in overlay["region"].getRegion()))
        self.regionChanged.emit(region_name, bounds)

    def _on_x_range_changed(self, _view_box: object, x_range: object) -> None:
        self._position_signal_labels()
        if self._navigation_active:
            return
        if self._suspend_x_window_signal:
            self._measurement_refresh_timer.start()
            return
        self._measurement_refresh_timer.start()
        self.xWindowChanged.emit(tuple(float(value) for value in x_range))

    def _update_visible_measurement_points(self) -> None:
        """Draw real sweeps in view without carrying invisible scatter glyphs.

        The connecting curves always retain every sweep. When zoomed into one
        or several spots, every measured point is drawn. At session scale an
        evenly spaced subset is sufficient because multiple points occupy the
        same screen pixel; limiting glyphs keeps pan and navigator drags fluid.
        """
        if not self._measurement_layers:
            return
        x_start, x_end = self.visible_x_range()
        for channel, layer in self._measurement_layers.items():
            series = self._hover_series.get(channel)
            if series is None:
                continue
            x_values, y_values = series
            if not len(x_values):
                layer.setData([], [])
                continue
            if np.all(np.diff(x_values) >= 0.0):
                start_index = int(np.searchsorted(x_values, x_start, side="left"))
                end_index = int(np.searchsorted(x_values, x_end, side="right"))
                visible_indices = np.arange(start_index, end_index, dtype=int)
            else:
                visible_indices = np.flatnonzero(
                    (x_values >= x_start) & (x_values <= x_end)
                )
            if visible_indices.size > self._measurement_point_limit:
                sample_positions = np.linspace(
                    0,
                    visible_indices.size - 1,
                    self._measurement_point_limit,
                    dtype=int,
                )
                visible_indices = visible_indices[sample_positions]
            layer.setData(
                x=x_values[visible_indices],
                y=y_values[visible_indices],
            )

    def _on_y_range_changed(self, _view_box: object, _y_range: object) -> None:
        """Keep draggable selection edges confined to the uncertainty box."""
        for overlay in self._region_overlays.values():
            self._update_region_span(overlay)
        self._position_signal_labels()

    def _update_region_span(self, overlay: dict[str, object]) -> None:
        """Map mean ± displayed sigma into the view's normalized height.

        ``LinearRegionItem`` uses a normalized vertical span for its fill and
        draggable edges.  Updating that span when the y-axis changes makes the
        selection look like a compact statistical box rather than a vertical
        band, without sacrificing its point-snapped horizontal handles.
        """
        if "mean" not in overlay or "spread" not in overlay:
            return
        y_min, y_max = self.visible_y_range()
        y_span = y_max - y_min
        if not np.isfinite(y_span) or y_span <= 0.0:
            return
        mean_value = float(overlay["mean"])
        spread = float(overlay["spread"])
        lower = (mean_value - spread - y_min) / y_span
        upper = (mean_value + spread - y_min) / y_span
        lower, upper = sorted((lower, upper))
        # A nearly constant selection still needs a usable visual handle.
        minimum_span = 0.012
        if upper - lower < minimum_span:
            center = 0.5 * (lower + upper)
            lower = center - minimum_span / 2.0
            upper = center + minimum_span / 2.0
        region = overlay["region"]
        region.setSpan(
            max(0.0, min(1.0, lower)),
            max(0.0, min(1.0, upper)),
        )

    def mouseDoubleClickEvent(self, event: QtGui.QMouseEvent) -> None:
        self.enableAutoRange(axis=pg.ViewBox.XYAxes, enable=True)
        self.autoRange()
        event.accept()

    def _on_scene_mouse_moved(self, event: tuple[object]) -> None:
        if not event:
            return
        scene_position = event[0]
        if not self.plot_item.vb.sceneBoundingRect().contains(scene_position) or not self._hover_series:
            QtWidgets.QToolTip.hideText()
            return
        mouse_point = self.plot_item.vb.mapSceneToView(scene_position)
        x_value = float(mouse_point.x())
        spot = _spot_at_time(self._hover_spans, x_value) or self._hover_spot_name
        tooltip_lines = [f"Spot: {spot}"] if spot else []
        tooltip_lines.append(f"Time: {x_value:,.2f} s")
        for line in self._laser_marks.values():
            mark_x = self.plot_item.vb.mapViewToScene(QtCore.QPointF(line.value(), 0)).x()
            if abs(mark_x - scene_position.x()) <= 6:
                tooltip_lines.append(line.toolTip())

        for name, (x_values, y_values) in list(self._hover_series.items())[:6]:
            if len(x_values) == 0:
                continue
            index = int(np.clip(np.searchsorted(x_values, x_value), 0, len(x_values) - 1))
            if index > 0 and abs(x_values[index - 1] - x_value) < abs(x_values[index] - x_value):
                index -= 1
            tooltip_lines.append(f"{name}: {float(y_values[index]):,.2f}")

        tooltip_lines.extend(self._region_stats_text(x_value))
        QtWidgets.QToolTip.showText(QtGui.QCursor.pos(), "\n".join(tooltip_lines), self)


class _ResizeCachedCurveItem(pg.PlotCurveItem):
    """Reuse an antialiased trace raster for the duration of a live resize."""

    def __init__(self, *, cache_static=False):
        super().__init__()
        self._resize_image = None
        self._normal_cache = (QtWidgets.QGraphicsItem.CacheMode.DeviceCoordinateCache if cache_static
                              else QtWidgets.QGraphicsItem.CacheMode.NoCache)
        self.setCacheMode(self._normal_cache)

    def set_resize_active(self, active: bool) -> None:
        if active and self._resize_image is None and self.xData is not None:
            vb = self.getViewBox()
            rect = QtCore.QRectF(vb.viewRect())
            if rect.width() <= 0 or rect.height() <= 0:
                return
            ratio = vb.getViewWidget().devicePixelRatioF()
            width, height = max(1, round(vb.width() * ratio)), max(1, round(vb.height() * ratio))
            image = QtGui.QImage(width, height, QtGui.QImage.Format.Format_ARGB32_Premultiplied)
            image.setDevicePixelRatio(ratio)
            image.fill(QtCore.Qt.GlobalColor.transparent)
            painter = QtGui.QPainter(image)
            sx, sy = width / ratio / rect.width(), height / ratio / rect.height()
            # Store the raster in increasing data-y order. The view's normal
            # transform flips it for display, just as it flips the curve.
            painter.setTransform(QtGui.QTransform(sx, 0, 0, sy, -rect.left() * sx, -rect.top() * sy))
            super().paint(painter, QtWidgets.QStyleOptionGraphicsItem(), None)
            painter.end()
            self._resize_image = (rect, image)
            self.setCacheMode(QtWidgets.QGraphicsItem.CacheMode.NoCache)
        elif not active and self._resize_image is not None:
            self._resize_image = None
            self.setCacheMode(self._normal_cache)
        self.update()

    def paint(self, painter, option, widget):
        if self._resize_image is None:
            return super().paint(painter, option, widget)
        rect, image = self._resize_image
        painter.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.drawImage(rect, image)


class _ResizeCachedSeriesItem(pg.PlotDataItem):
    def __init__(self, x, y, *, cache_static=False, **kwargs):
        super().__init__()
        self.curve.setParentItem(None)
        self.curve = _ResizeCachedCurveItem(cache_static=cache_static)
        self.curve.setParentItem(self)
        self.curve.sigClicked.connect(self.sigClicked)
        self.setData(x, y, **kwargs)


class SessionOverviewWidget(RoundedPlotWidget):
    windowChanged = QtCore.Signal(tuple)
    windowChangeFinished = QtCore.Signal()

    def __init__(self) -> None:
        super().__init__()
        # The overview is a navigation strip; keeping it shallow reserves the
        # larger share of the plot card for sweep-level selection editing.
        self.setFixedHeight(115)
        self.plot_item = self.getPlotItem()
        self._theme = active_theme()
        self._window_region: pg.LinearRegionItem | None = None
        self._sync_guard = False
        self._region_dragging = False
        self._hover_proxy = pg.SignalProxy(
            self.scene().sigMouseMoved, rateLimit=30, slot=self._on_mouse_moved
        )
        self.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        self._configure_plot()
        self.show_empty()

    def apply_theme(self, theme: ThemeSpec) -> None:
        self._theme = theme
        self._configure_plot()
        if self._window_region is not None:
            self._window_region.setBrush(pg.mkBrush(31, 99, 207, 32 if theme.name == "light" else 56))
            for line in self._window_region.lines:
                line.setPen(pg.mkPen(theme.accent, width=1.2))

    def _configure_plot(self) -> None:
        self.setBackground(self._theme.plot_background)
        self.showGrid(x=True, y=False, alpha=self._theme.grid_alpha * 0.9)
        self.setMenuEnabled(False)
        self.setMouseEnabled(x=False, y=False)
        self.plot_item.hideButtons()
        self.plot_item.setContentsMargins(16, 2, 12, 10)
        label_style = {"color": self._theme.axis_text, "font-size": "12px", "font-weight": "600"}
        self.plot_item.setLabel("bottom", "Session time", units="s", **label_style)
        self.plot_item.setLabel("left", "Counts", **label_style)
        tick_font = QtGui.QFont()
        tick_font.setPointSizeF(9.5)
        left_axis = self.plot_item.getAxis("left")
        bottom_axis = self.plot_item.getAxis("bottom")
        left_axis.setPen(self._theme.plot_grid)
        bottom_axis.setPen(self._theme.plot_grid)
        left_axis.setTextPen(self._theme.axis_text)
        bottom_axis.setTextPen(self._theme.axis_text)
        left_axis.setStyle(tickFont=tick_font, tickTextOffset=8, autoExpandTextSpace=False)
        bottom_axis.setStyle(tickFont=tick_font, tickTextOffset=4, autoExpandTextSpace=True)
        left_axis.setWidth(68)
        bottom_axis.setHeight(44)

    def _reset_items(self) -> None:
        self.plot_item.clear()
        self._window_region = None
        self._region_dragging = False
        self._hover_spans = _spot_time_spans(pd.DataFrame())
        self._configure_plot()

    def show_empty(self) -> None:
        """Clear session traces and navigation regions, keeping the axes."""
        self._reset_items()
        self.setXRange(0.0, 1.0, padding=0.0)
        self.setYRange(0.0, 1.0, padding=0.0)

    def show_series(self, frame: pd.DataFrame, channel: str, color: str, current_window: tuple[float, float]) -> None:
        self._reset_items()
        if frame.empty or channel not in frame or "Time" not in frame:
            self.show_empty()
            return
        x_values = frame["Time"].to_numpy(dtype=float)
        y_values = frame[channel].to_numpy(dtype=float)
        finite_mask = np.isfinite(x_values) & np.isfinite(y_values)
        if not finite_mask.any():
            self.show_empty()
            return
        self._hover_spans = _spot_time_spans(frame)
        x_values = x_values[finite_mask]
        y_values = y_values[finite_mask]
        # show_empty fixes the y range at 0..1, which turns y auto-range off.
        self.plot_item.enableAutoRange(axis=pg.ViewBox.YAxis)
        curve = _ResizeCachedSeriesItem(x_values, y_values, cache_static=True, pen=pg.mkPen(color, width=1.4))
        self.plot_item.addItem(curve)
        curve.setDownsampling(auto=True, method="peak")
        curve.setClipToView(True)
        self._ensure_window_region(current_window)
        self.setXRange(float(np.min(x_values)), float(np.max(x_values)), padding=0.01)

    def set_resize_active(self, active: bool) -> None:
        """Scale the curve's raster during a divider drag; redraw on release."""
        for series in self.plot_item.listDataItems():
            series.curve.set_resize_active(active)

    def _on_mouse_moved(self, event: tuple) -> None:
        if self._region_dragging or not event:
            return
        vb = self.plot_item.vb
        scene_pos = event[0]
        if vb.sceneBoundingRect().contains(scene_pos):
            time = vb.mapSceneToView(scene_pos).x()
            name = _spot_at_time(self._hover_spans, time)
            if name:
                QtWidgets.QToolTip.showText(
                    QtGui.QCursor.pos(), f"Spot: {name}\nSession time: {time:,.2f} s", self
                )
                return
        QtWidgets.QToolTip.hideText()

    def set_window(self, bounds: tuple[float, float]) -> None:
        self._sync_guard = True
        try:
            self._ensure_window_region(bounds)
        finally:
            self._sync_guard = False

    def _ensure_window_region(self, bounds: tuple[float, float]) -> None:
        if self._window_region is None:
            self._window_region = pg.LinearRegionItem(
                values=sorted(float(value) for value in bounds),
                movable=True,
                brush=pg.mkBrush(31, 99, 207, 32 if self._theme.name == "light" else 56),
            )
            for line in self._window_region.lines:
                line.setPen(pg.mkPen(self._theme.accent, width=1.2))
            self._window_region.setZValue(5)
            self.plot_item.addItem(self._window_region)
            self._window_region.sigRegionChanged.connect(self._on_region_changed)
            self._window_region.sigRegionChangeFinished.connect(self._on_region_finished)
        else:
            self._window_region.setRegion(sorted(float(value) for value in bounds))

    def _on_region_changed(self) -> None:
        if self._sync_guard or self._window_region is None:
            return
        self._region_dragging = True
        QtWidgets.QToolTip.hideText()
        self.windowChanged.emit(tuple(float(value) for value in self._window_region.getRegion()))

    def _on_region_finished(self) -> None:
        if self._sync_guard:
            return
        # LinearRegionItem's final body-drag event emits only Finished. Read
        # its final coordinates too, including a release beyond the last move.
        self._on_region_changed()
        self._region_dragging = False
        self.windowChangeFinished.emit()


def make_list_item(text: str, checked: bool = False) -> QtWidgets.QListWidgetItem:
    item = QtWidgets.QListWidgetItem(text)
    item.setFlags(item.flags() | QtCore.Qt.ItemFlag.ItemIsUserCheckable)
    item.setCheckState(QtCore.Qt.CheckState.Checked if checked else QtCore.Qt.CheckState.Unchecked)
    return item


def _resolved_region_colors(region_colors: dict[str, str] | None) -> dict[str, str]:
    colors = {
        "baseline": "#8a4c34",
        "plateau": "#2c5e87",
    }
    if region_colors:
        colors.update({key: value for key, value in region_colors.items() if key in colors and value})
    return colors


class StandardBiasWidget(RoundedGraphicsLayoutWidget):
    """Selectable reference-material date offsets supplied by UPbRPy.bias."""

    selectionChanged = QtCore.Signal(object)
    spotHovered = QtCore.Signal(str)
    reviewAction = QtCore.Signal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent=parent)
        self.colours = SpotColours()
        self._theme = active_theme()
        self._table = pd.DataFrame()
        self._unknowns = pd.DataFrame()
        self._legend_series = LegendSeries()
        self._summary = {}
        self._log_x = False
        self._per_sample_trends = False
        self._x_label = "U, ug/g"
        self._y_label = "Offset from accepted 206Pb/238U date (%)"
        self._zoom_mode = "xy"
        self._interaction_mode = "zoom"
        self.selected_spots = set()
        self._scatters = {}
        self._point_rows = []
        self._point_xy = np.empty((0, 2))
        self._hover_index = None
        self._legend = self._hover_text = self._trend_text = None
        self._plot_item = self.addPlot(0, 0, viewBox=_ConcordiaViewBox(self))
        for menu in (self._plot_item.ctrlMenu, self._plot_item.vb.menu):
            menu.setParent(self, menu.windowFlags())
        self._plot_item.vb.sigRangeChanged.connect(self._position_labels)
        self._plot_item.vb.sigResized.connect(self._position_labels)
        self.scene().sigMouseMoved.connect(self._on_mouse_moved)

    def show_bias(self, table, summary, *, theme, log_x=False, x_label, y_label,
                  y_tooltip: str | None = None, unknowns=None, x_tooltip=None) -> None:
        """Draw a bias table and matching summary; labels describe original units."""
        self._table = table.copy()
        self._unknowns = unknowns.copy() if unknowns is not None else pd.DataFrame()
        self._summary = summary
        self._theme = theme
        self._log_x = bool(log_x)
        self._x_label, self._y_label = x_label, y_label
        self._draw()
        self._plot_item.getAxis("left").setToolTip(y_tooltip or "")
        self._plot_item.getAxis("bottom").setToolTip(x_tooltip or "")

    def apply_theme(self, theme: ThemeSpec) -> None:
        """Redraw using the supplied Studio palette."""
        self._theme = theme
        self._draw()

    def set_per_sample_trends(self, enabled: bool) -> None:
        """Show or hide the optional individual reference-material fits."""
        self._per_sample_trends = bool(enabled)
        self._draw()

    def _draw(self):
        plot, theme = self._plot_item, self._theme
        self._set_hover(None)
        self._legend_series.reset()
        plot.clear()
        for item in (self._legend, self._hover_text, self._trend_text):
            if item is not None and item.scene() is not None:
                item.scene().removeItem(item)
        self._legend = self._hover_text = self._trend_text = None
        self._scatters = {}
        self._point_rows = []
        self._point_xy = np.empty((0, 2))
        self._error_bars = []
        self._mean_lines = []
        self._trend_lines = []
        self.setBackground(theme.plot_background)
        _make_diag_axis(plot, theme)
        plot.setLogMode(x=self._log_x, y=False)
        plot.setLabel("bottom", self._x_label, color=theme.axis_text)
        plot.setLabel("left", self._y_label, color=theme.axis_text)
        for name in ("bottom", "left"):
            _disable_si_prefix(plot.getAxis(name))
        plot.addItem(pg.InfiniteLine(pos=0, angle=0, pen=pg.mkPen(theme.muted, width=1)))
        table = self._table
        if not table.empty:
            finite = table.plottable & np.isfinite(table.x) & np.isfinite(table.offset_percent)
            if self._log_x:
                finite &= table.x > 0
            visible = table.loc[finite]
            samples = sorted(table["sample"].astype(str).unique())
            if not self.colours._samples:
                self.colours.set_order(samples, table.spot_name.astype(str))
            colors = {name: self.colours.sample_colour(name) for name in samples}
            self._legend = _rounded_legend(plot, offset=(-10, 32), labelTextColor=theme.axis_text,
                                           labelTextSize="9pt", verSpacing=0)
            self._legend.anchor((1, 0), (1, 0), offset=(-10, 32))
            for sample, group in visible.groupby("sample", sort=True):
                color = colors[str(sample)]
                x = group.x.to_numpy(dtype=float)
                y = group.offset_percent.to_numpy(dtype=float)
                display_x = np.log10(x) if self._log_x else x
                point_colors = [self.colours.spot_colour(str(name), str(sample), "sample")
                                for name in group.spot_name]
                scatter = pg.ScatterPlotItem(x=display_x, y=y, size=8,
                                             brush=[pg.mkBrush(c) for c in point_colors],
                                             pen=[pg.mkPen(c, width=0.8) for c in point_colors])
                # ScatterPlotItem and ErrorBarItem have no pyqtgraph log transform;
                # only their coordinates are mapped, while the axis uses log mode.
                scatter.sigClicked.connect(self._spot_clicked)
                scatter._bias_rows = group.to_dict("records")
                scatter._bias_color = color
                scatter._bias_colors = point_colors
                # Legend uses the sample colour; point brushes retain overrides.
                scatter.setBrush(color, update=False)
                scatter.setPen(pg.mkPen(color, width=.8), update=False)
                self._scatters[sample] = scatter
                plot.addItem(scatter)
                self._point_rows.extend(scatter._bias_rows)
                errors = group.offset_2s_percent.to_numpy(dtype=float)
                valid_error = np.isfinite(errors) & (errors >= 0)
                companions = []
                for bar_color in dict.fromkeys(point_colors):
                    mask = valid_error & (np.asarray(point_colors) == bar_color)
                    bars = pg.ErrorBarItem(x=display_x[mask], y=y[mask], top=errors[mask], bottom=errors[mask],
                                          pen=pg.mkPen(bar_color, width=1))
                    plot.addItem(bars)
                    self._error_bars.append(bars)
                    companions.append(bars)
                stats = self._summary.get("samples", {}).get(sample, {})
                mean, error = stats.get("weighted_mean", np.nan), stats.get("weighted_mean_2e", np.nan)
                self._legend.addItem(scatter, f"{sample}  {mean:+.1f} ± {error:.1f} %  n {stats.get('n', 0)}")
                if np.isfinite(mean):
                    self._mean_lines.append(plot.plot([x.min(), x.max()], [mean, mean],
                        pen=pg.mkPen(color, width=1.5, style=QtCore.Qt.PenStyle.DashLine)))
                    companions.append(self._mean_lines[-1])
                if self._per_sample_trends:
                    line = self._draw_trend(self._summary.get("trend_by_sample", {}).get(sample), color)
                    if line is not None:
                        companions.append(line)
                self._legend_series.bind(str(sample), scatter, companions, legend=self._legend,
                                         changed=self._bias_visibility_changed)
        self._draw_trend(self._summary.get("trend"), theme.text)
        self._draw_unknowns()
        self._point_xy = np.array([
            [np.log10(row['x']) if self._log_x else row['x'],
             row.get('predicted_offset_percent', row.get('offset_percent', np.nan))]
            for row in self._point_rows], dtype=float).reshape(-1, 2)
        background = theme_color(theme.surface)
        background.setAlpha(245)
        self._hover_text = pg.TextItem(color=theme.axis_text, fill=pg.mkBrush(background),
                                      border=pg.mkPen(theme_color(theme.input_border)))
        self._hover_text.setParentItem(plot.vb)
        self._hover_text.setZValue(30)
        self._hover_text.setAcceptedMouseButtons(QtCore.Qt.MouseButton.NoButton)
        self._hover_text.hide()
        fit = self._summary.get("trend")
        self._trend_text = pg.TextItem(color=theme.text)
        self._trend_text.setParentItem(plot.vb)
        self._trend_text.setAcceptedMouseButtons(QtCore.Qt.MouseButton.NoButton)
        self._trend_text.setZValue(20)
        self._trend_text.setText(self._slope_text(fit) if fit else "Trend unavailable (requires 3 points with errors and x spread)")
        self._update_selection_style()
        plot.autoRange()
        self._apply_zoom_mode()
        self._apply_interaction_mode()
        self._position_labels()

    @staticmethod
    def _slope_text(fit):
        units = fit['units'].replace('percent', '%')
        return (f"slope {fit['slope']:+.3g} ± {fit['slope_2s']:.3g} {units} (2σ), "
                f"p {fit['p_value']:.2g}, n {fit['n']}")

    def _draw_trend(self, fit, color):
        if not fit:
            return
        bounds = fit["x_range"]
        x = np.geomspace(*bounds, 100) if self._log_x else np.linspace(*bounds, 100)
        y = fit["intercept"] + fit["slope"] * (np.log10(x) if self._log_x else x)
        line = self._plot_item.plot(x, y, pen=pg.mkPen(color, width=1.8))
        self._trend_lines.append(line)
        return line

    def _draw_unknowns(self):
        fit = self._summary.get("trend")
        if not fit or self._unknowns.empty:
            return
        frame = self._unknowns
        valid = frame.plottable & np.isfinite(frame.x)
        if self._log_x:
            valid &= frame.x > 0
        frame = frame.loc[valid]
        if self._legend is None:
            self._legend = _rounded_legend(self._plot_item, offset=(-10, 32),
                                           labelTextColor=self._theme.axis_text)
        for extrapolated, label, color in (
                (False, "Unknowns on trend", self._theme.muted),
                (True, "Unknowns extrapolated", self._theme.danger)):
            group = frame.loc[frame.extrapolated == extrapolated]
            if group.empty:
                continue
            x = group.x.to_numpy(dtype=float)
            display_x = np.log10(x) if self._log_x else x
            scatter = pg.ScatterPlotItem(x=display_x, y=group.predicted_offset_percent.to_numpy(),
                                         symbol="d", size=8, brush=pg.mkBrush(None), pen=pg.mkPen(color))
            scatter._bias_color = color
            scatter._bias_rows = group.to_dict("records")
            scatter.sigClicked.connect(self._spot_clicked)
            self._plot_item.addItem(scatter)
            self._scatters[label] = scatter
            self._point_rows.extend(scatter._bias_rows)
            self._legend.addItem(scatter, f"{label} ({len(group)})")
            extensions = []
            if extrapolated:
                low, high = fit["x_range"]
                for bounds in ((min(x.min(), low), low), (high, max(x.max(), high))):
                    if bounds[0] == bounds[1]:
                        continue
                    line_x = np.geomspace(*bounds, 100) if self._log_x else np.linspace(*bounds, 100)
                    line_y = fit["intercept"] + fit["slope"] * (np.log10(line_x) if self._log_x else line_x)
                    line = self._plot_item.plot(line_x, line_y, pen=pg.mkPen(
                        self._theme.text, width=1.8, style=QtCore.Qt.PenStyle.DashLine))
                    extensions.append(line)
                    self._trend_lines.append(line)
            self._legend_series.bind(label, scatter, extensions, legend=self._legend,
                                     changed=self._bias_visibility_changed)

    def _bias_visibility_changed(self, key, visible):
        self._set_hover(None)

    def _visible_point_mask(self):
        visible = {str(r["spot_name"]) for scatter in self._scatters.values() if scatter.isVisible()
                   for r in scatter._bias_rows}
        return np.array([str(row["spot_name"]) in visible for row in self._point_rows], dtype=bool)

    def set_selected_spots(self, names) -> None:
        """Highlight spot names without emitting selectionChanged."""
        self.selected_spots = set(names)
        self._update_selection_style()

    def select_spots(self, names, *, extend=False, toggle=False) -> None:
        """Update the selection and emit only when its set changes."""
        names = set(names)
        selected = (self.selected_spots ^ names if toggle else
                    self.selected_spots | names if extend else names)
        if selected != self.selected_spots:
            self.set_selected_spots(selected)
            self.selectionChanged.emit(set(selected))

    def _update_selection_style(self):
        for scatter in self._scatters.values():
            chosen = [str(row["spot_name"]) in self.selected_spots for row in scatter._bias_rows]
            colors = getattr(scatter, "_bias_colors", [scatter._bias_color] * len(chosen))
            scatter.setPen([pg.mkPen(color, width=2.5 if selected else 0.8)
                            for color, selected in zip(colors, chosen)])
            scatter.setSize([11 if selected else 8 for selected in chosen])

    def supports_select_mode(self) -> bool:
        """Return True because all displayed points represent individual spots."""
        return True

    def _select_at(self, scene_pos, modifiers):
        index = self.nearest_point(scene_pos, radius=10)
        names = {str(self._point_rows[index]["spot_name"])} if index is not None else set()
        toggle = bool(modifiers & (QtCore.Qt.KeyboardModifier.ControlModifier
                                   | QtCore.Qt.KeyboardModifier.MetaModifier))
        extend = bool(modifiers & QtCore.Qt.KeyboardModifier.ShiftModifier)
        if names or not (toggle or extend):
            self.select_spots(names, extend=extend, toggle=toggle)

    def _spot_clicked(self, scatter, points, event):
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            if event.double():
                self._reset_from_double_click(event.scenePos())
            else:
                self._select_at(event.scenePos(), event.modifiers())

    def select_rectangle(self, rect, *, extend=False) -> None:
        """Select centres in view coordinates, including log coordinates."""
        rect = rect.normalized()
        self.select_spots({str(row["spot_name"]) for row, xy, visible in zip(self._point_rows, self._point_xy, self._visible_point_mask())
                           if visible and rect.contains(QtCore.QPointF(*xy))}, extend=extend)

    def nearest_point(self, scene_pos, *, radius=6):
        """Return the nearest visible point within a radius in screen pixels."""
        if not len(self._point_xy) or not self._plot_item.vb.sceneBoundingRect().contains(scene_pos):
            return None
        vb = self._plot_item.vb
        point = vb.mapSceneToView(scene_pos)
        scale = np.abs(vb.viewPixelSize())
        if np.any(scale <= 0) or not np.all(np.isfinite(scale)):
            return None
        delta = (self._point_xy - [point.x(), point.y()]) / scale
        distances = np.einsum("ij,ij->i", delta, delta)
        distances[~self._visible_point_mask()] = np.inf
        index = int(np.argmin(distances))
        return index if distances[index] <= radius**2 else None

    def _reset_from_double_click(self, scene_pos):
        self._plot_item.autoRange()

    def tooltip_text(self, index: int) -> str:
        """Return the spot's date, reference value and offset with absolute 2s."""
        row = self._point_rows[index]
        if "predicted_offset_percent" in row:
            text = (f"{row['spot_name']}\n{row['sample']}\n{self._x_label}: {row['x']:.5g}\n"
                    f"Date ({row['date_system']}): {row['date']:.5g} Ma\n"
                    f"Predicted bias: {row['predicted_offset_percent']:+.4g} ± "
                    f"{row['predicted_offset_2s_percent']:.4g} % (2σ)\n"
                    f"Implied correction: {row['implied_correction_percent']:+.4g} %, "
                    f"{row['implied_correction_ma']:+.4g} Ma\n"
                    f"Corrected date: {row['corrected_date_ma']:.5g} Ma (not applied)")
            if row['extrapolated']:
                text += "\noutside the reference-material x-range (extrapolated)"
            return text
        return (f"{row['spot_name']}\n{row['sample']}\n{self._x_label}: {row['x']:.5g}\n"
                f"Date: {row['date']:.5g} ± {row['date_2s']:.4g} Ma (2σ)\n"
                f"Accepted {row['date_system']}: {row['accepted']:.5g} Ma\n"
                f"Offset: {row['offset_percent']:+.4g} ± {row['offset_2s_percent']:.4g} % (2σ)")

    def _on_mouse_moved(self, scene_pos):
        self._set_hover(self.nearest_point(scene_pos))

    def _set_hover(self, index):
        if index == self._hover_index:
            return
        self._hover_index = index
        if index is None:
            if self._hover_text is not None:
                self._hover_text.hide()
            self.spotHovered.emit("")
            return
        self._hover_text.setHtml('<div style="color:' + self._theme.axis_text +
            '; padding:3px; font-size:11px">' + escape(self.tooltip_text(index)).replace('\n', '<br>') + '</div>')
        self._hover_text.show()
        self._position_labels()
        self.spotHovered.emit(str(self._point_rows[index]["spot_name"]))

    def _position_labels(self, *args):
        vb = self._plot_item.vb
        if self._trend_text is not None:
            self._trend_text.setPos(8, 8)
        if self._hover_index is not None and self._hover_text is not None:
            point = vb.mapFromView(QtCore.QPointF(*self._point_xy[self._hover_index]))
            bounds = self._hover_text.boundingRect()
            self._hover_text.setPos(max(4, min(point.x() + 12, vb.width() - bounds.width() - 4)),
                                    max(4, min(point.y() + 12, vb.height() - bounds.height() - 4)))

    def leaveEvent(self, event):
        self._set_hover(None)
        super().leaveEvent(event)

    def set_zoom_mode(self, mode: str) -> None:
        """Constrain mouse zoom to xy, x, or y."""
        self._zoom_mode = mode if mode in {"xy", "x", "y"} else "xy"
        self._apply_zoom_mode()

    def zoom_mode(self) -> str:
        """Return the current zoom-axis constraint."""
        return self._zoom_mode

    def set_interaction_mode(self, mode: str) -> None:
        """Set pan, rectangle zoom, or rectangle spot selection."""
        self._interaction_mode = mode if mode in {"pan", "zoom", "select"} else "zoom"
        self._apply_interaction_mode()

    def interaction_mode(self) -> str:
        """Return the current mouse interaction mode."""
        return self._interaction_mode

    def _apply_zoom_mode(self):
        self._plot_item.vb.set_zoom_axes(self._zoom_mode)

    def _apply_interaction_mode(self):
        self._plot_item.vb.setMouseMode(pg.ViewBox.PanMode if self._interaction_mode == "pan"
                                       else pg.ViewBox.RectMode)


class StandardBiasControls(QtWidgets.QWidget):
    """Compact date and x selectors with an externally supplied bias summary."""

    changed = QtCore.Signal(dict)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        from UPbRPy.bias import BIAS_DATE_SYSTEMS, BIAS_QUANTITIES

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        form = QtWidgets.QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setFieldGrowthPolicy(QtWidgets.QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.date_combo = StyledComboBox()
        self.quantity_combo = StyledComboBox()
        self._pending_quantity = None
        self._quantities_known = False
        self.date_combo.addItem("As calibrated", "calibrated")
        for system in BIAS_DATE_SYSTEMS:
            label = ("Preferred" if system == "preferred" else
                     "207Pb-corrected 206Pb/238U" if system == "207Pb-corrected" else system)
            self.date_combo.addItem(label, system)
        for key, label in BIAS_QUANTITIES.items():
            self.quantity_combo.addItem(label, key)
        for combo in (self.date_combo, self.quantity_combo):
            combo.setSizeAdjustPolicy(QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(5)
            combo.setMinimumWidth(0)
        form.addRow("Date", self.date_combo)
        form.addRow("X", self.quantity_combo)
        layout.addLayout(form)
        self.log_x_check = QtWidgets.QCheckBox("Log x")
        self.per_sample_trends_check = QtWidgets.QCheckBox("Per-standard trends")
        layout.addWidget(self.log_x_check)
        layout.addWidget(self.per_sample_trends_check)
        self.summary_label = ElidedLabel()
        self.summary_label.setWordWrap(True)
        self.summary_label.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.summary_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.summary_label.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)
        layout.addWidget(self.summary_label)
        layout.addStretch(1)
        self.date_combo.currentIndexChanged.connect(self._emit_changed)
        self.quantity_combo.currentIndexChanged.connect(self._emit_changed)
        self.log_x_check.toggled.connect(self._emit_changed)
        self.per_sample_trends_check.toggled.connect(self._emit_changed)

    def state(self) -> dict:
        """Return date, quantity, log_x and per_sample_trends settings."""
        return {"version": 2, "date": self.date_combo.currentData(), "quantity": self._pending_quantity or self.quantity_combo.currentData(),
                "log_x": self.log_x_check.isChecked(),
                "per_sample_trends": self.per_sample_trends_check.isChecked()}

    def set_state(self, state: dict) -> None:
        """Apply known settings without emitting changed; ignore unknown keys."""
        widgets = (self.date_combo, self.quantity_combo, self.log_x_check, self.per_sample_trends_check)
        blockers = [QtCore.QSignalBlocker(widget) for widget in widgets]
        state = dict(state)
        if "version" not in state and state.get("date") == "206Pb/238U":
            state["date"] = "calibrated"
        for key, combo in (("date", self.date_combo), ("quantity", self.quantity_combo)):
            if key in state:
                index = combo.findData(state[key])
                if index >= 0:
                    combo.setCurrentIndex(index)
                if key == "quantity":
                    self._pending_quantity = state[key] if not self._quantities_known else None
                    if index < 0 and self._quantities_known:
                        fallback = combo.findData("U")
                        if fallback < 0:
                            fallback = next((i for i in range(combo.count())
                                             if combo.itemData(i) is not None), -1)
                        combo.setCurrentIndex(fallback)
        for key, check in (("log_x", self.log_x_check), ("per_sample_trends", self.per_sample_trends_check)):
            if key in state:
                check.setChecked(bool(state[key]))
        from UPbRPy.radiation_damage import ALPHA_DOSE_TOOLTIP
        self.quantity_combo.setToolTip(ALPHA_DOSE_TOOLTIP if self.quantity_combo.currentData() == "alpha_dose" else "")
        del blockers

    def set_quantities(self, mapping):
        """Refill grouped measured attributes silently, retaining restored choices."""
        from UPbRPy.bias import _RATIO_INPUTS, _SIGNALS
        from UPbRPy.radiation_damage import ALPHA_DOSE_TOOLTIP
        current = self._pending_quantity or self.quantity_combo.currentData()
        blocker = QtCore.QSignalBlocker(self.quantity_combo)
        self.quantity_combo.clear()
        groups = [
            ("Signal", [key for key in mapping if key in _SIGNALS]),
            ("Composition µg/g", [key for key in mapping if key not in _SIGNALS
                                  and key not in _RATIO_INPUTS and key not in {"alpha_dose", "206Pb/204Pb"}]),
            ("Ratios", [key for key in mapping if key in _RATIO_INPUTS or key == "206Pb/204Pb"]),
            ("Radiation damage", [key for key in mapping if key == "alpha_dose"]),
        ]
        for title, keys in groups:
            if not keys:
                continue
            index = self.quantity_combo.count()
            self.quantity_combo.insertSeparator(index)
            self.quantity_combo.setItemText(index, title)
            for key in keys:
                self.quantity_combo.addItem(mapping[key], key)
                if key == "alpha_dose":
                    self.quantity_combo.setItemData(self.quantity_combo.count()-1, ALPHA_DOSE_TOOLTIP,
                                                    QtCore.Qt.ItemDataRole.ToolTipRole)
        index = self.quantity_combo.findData(current) if current is not None else -1
        if index < 0:
            index = self.quantity_combo.findData("U")
        if index < 0:
            index = next((i for i in range(self.quantity_combo.count())
                          if self.quantity_combo.itemData(i) is not None), -1)
        self.quantity_combo.setCurrentIndex(index)
        self._pending_quantity = None
        self._quantities_known = True
        self.quantity_combo.setToolTip(ALPHA_DOSE_TOOLTIP if self.quantity_combo.currentData() == "alpha_dose" else "")
        del blocker

    def set_date_tooltip(self, text: str) -> None:
        """Explain the selected date quantity and its initial-Pb convention."""
        self.date_combo.setToolTip(text)

    def set_summary(self, summary: dict) -> None:
        """Show the pooled slope and sample weighted means in percent (2s)."""
        fit = summary.get("trend")
        lines = [StandardBiasWidget._slope_text(fit) if fit else "Trend unavailable"]
        for sample, stats in summary.get("samples", {}).items():
            lines.append(f"{sample}: {stats['weighted_mean']:+.1f} ± {stats['weighted_mean_2e']:.1f} % (2σ), n {stats['n']}")
        self.summary_label.setText("\n".join(lines))

    def _emit_changed(self, *args):
        if self.sender() is self.quantity_combo:
            self._pending_quantity = None
        from UPbRPy.radiation_damage import ALPHA_DOSE_TOOLTIP
        self.quantity_combo.setToolTip(ALPHA_DOSE_TOOLTIP if self.quantity_combo.currentData() == "alpha_dose" else "")
        self.changed.emit(self.state())
