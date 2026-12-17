"""Condition-based event delivery for slow and busy offscreen runners."""
from time import monotonic

def wait_until(app, condition, timeout=120, message="Timed out waiting for Qt state"):
    from PySide6 import QtTest

    deadline = monotonic() + timeout
    while True:
        app.processEvents()
        if condition():
            return
        if monotonic() >= deadline:
            raise AssertionError(message)
        QtTest.QTest.qWait(10)  # Poll the condition; this is not a settling delay.


def settle_ui(app):
    """Drain posted layout/deletion work and short, single-shot UI debounces.

    Recurring animation, GC and update timers are deliberately excluded.
    Functional worker completion must still be awaited by its own condition.
    """
    from PySide6 import QtCore

    def pending():
        owners = [app, *app.topLevelWidgets()]
        return any(timer.isActive() and timer.isSingleShot()
                   and 0 <= timer.interval() <= 500
                   for owner in owners for timer in owner.findChildren(QtCore.QTimer))

    wait_until(app, lambda: not pending())
    delivered = []
    QtCore.QTimer.singleShot(0, lambda: delivered.append(True))
    wait_until(app, lambda: bool(delivered) and not pending())
    QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
    app.processEvents()
