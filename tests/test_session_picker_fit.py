"""Synthetic session comparison, full keys, and pagination at laptop sizes."""
import pytest
from PySide6 import QtCore, QtGui, QtWidgets

from GUI.database import SessionPickerDialog


@pytest.mark.parametrize("display", [(1280, 800), (1440, 900)])
def test_session_columns_and_full_key_survive_append(display, monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    monkeypatch.setattr(QtGui.QScreen, "availableGeometry", lambda _screen: QtCore.QRect(0, 0, *display))
    key = "SYNTHETIC_" + "unbroken_session_segment_" * 12 + "DISTINCT_SUFFIX"
    sessions = [dict(id=str(i), session_key=f"{key}_{i}", material="Invented zircon",
                     started_at="2026-11-28T12:34:56Z", acquisition_count=120 + i,
                     status="complete") for i in range(80)]
    dialog = SessionPickerDialog(sessions, "https://lab.example.org")
    # Default first view must fit; no manual resize-to-contents or wide-screen override.
    assert dialog.width() == 960
    assert dialog.width() <= display[0] - 80
    assert dialog.height() <= display[1] - 80
    dialog.show()
    app.processEvents()
    table = dialog.table
    assert table.horizontalScrollBar().maximum() == 0
    for column in range(2, 5):
        rect = table.visualItemRect(table.item(0, column))
        assert rect.left() >= 0 and rect.right() < table.viewport().width()
        assert table.fontMetrics().horizontalAdvance(table.item(0, column).text()) < rect.width() - 8
    assert table.item(0, 0).toolTip() == f"{key}_0"
    assert table.item(0, 2).toolTip() == "2026-11-28T12:34:56Z"
    table.selectRow(30)
    table.scrollToItem(table.item(30, 0), QtWidgets.QAbstractItemView.ScrollHint.PositionAtTop)
    app.processEvents()
    assert dialog.session_key.toPlainText() == f"{key}_30"
    assert dialog.session_key.horizontalScrollBar().maximum() == 0
    dialog.session_key.selectAll()
    dialog.session_key.copy()
    assert app.clipboard().text() == f"{key}_30"
    widths = [table.columnWidth(c) for c in range(5)]
    dialog.set_next_cursor("invented-page-2")
    app.processEvents()
    scroll = table.verticalScrollBar().value()
    dialog.append_sessions([dict(sessions[0], id="more", session_key="SYNTHETIC_" + "longer_" * 100)])
    app.processEvents()
    assert [table.columnWidth(c) for c in range(5)] == widths
    assert table.verticalScrollBar().value() == scroll
    assert table.selectionModel().selectedRows()[0].row() == 30
    assert dialog.session_key.toPlainText() == f"{key}_30"
    dialog.filter_edit.setText("DISTINCT_SUFFIX_30")
    dialog.append_sessions([dict(sessions[0], id="hidden", session_key="OTHER_SYNTHETIC")])
    assert table.isRowHidden(table.rowCount() - 1)
    assert not table.isRowHidden(30)
    dialog.accept()
    assert dialog.session_id == "30"
    assert dialog.result() == QtWidgets.QDialog.DialogCode.Accepted
    dialog.close()
