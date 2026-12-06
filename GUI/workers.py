"""Small Qt worker adapter for keeping reduction calculations off the UI thread."""

from __future__ import annotations

import traceback
from collections.abc import Callable
from typing import Any

from PySide6 import QtCore


class WorkerSignals(QtCore.QObject):
    """Signals emitted by a :class:`FunctionWorker`."""

    succeeded = QtCore.Signal(object)
    failed = QtCore.Signal(str, str)
    finished = QtCore.Signal()
    _calculated = QtCore.Signal()


class FunctionWorker(QtCore.QRunnable):
    """Run one argument-free callable on Qt's shared worker pool."""

    def __init__(self, function: Callable[[], Any]) -> None:
        """Store the callable without executing it on the GUI thread."""
        super().__init__()
        self.function = function
        self.error: Exception | None = None
        self.signals = WorkerSignals()
        self._defer_finished = False
        self.setAutoDelete(True)

    @QtCore.Slot()
    def run(self) -> None:
        """Execute the callable and report either its value or traceback."""
        try:
            result = self.function()
        except Exception as exc:
            self.error = exc
            self.signals.failed.emit(str(exc), traceback.format_exc())
        else:
            self.signals.succeeded.emit(result)
        finally:
            self.signals._calculated.emit()
            if not self._defer_finished:
                self.signals.finished.emit()


__all__ = ["FunctionWorker", "WorkerSignals"]
