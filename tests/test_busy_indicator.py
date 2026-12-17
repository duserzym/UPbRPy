"""Status motion timing, stable layout and UI responsiveness during restore."""
import os

import time
from types import SimpleNamespace

import pytest
from PySide6 import QtCore, QtTest, QtWidgets
import shiboken6
from qt_wait import wait_until

from GUI.busy_indicator import BusyIndicator
from GUI.theme import build_application
from test_restore_process import fixture_project  # noqa: F401 - shared pytest fixture


@pytest.fixture
def app():
    return QtWidgets.QApplication.instance() or build_application([], theme_mode="light")


def test_busy_indicator_delay_fades_and_fixed_slot(app, monkeypatch):
    monkeypatch.setenv("UPBRPY_REDUCE_MOTION", "0")
    window = QtWidgets.QMainWindow()
    indicator = BusyIndicator()
    neighbour = QtWidgets.QLabel("Project summary")
    window.statusBar().addPermanentWidget(indicator)
    window.statusBar().addPermanentWidget(neighbour)
    window.resize(900, 400)
    window.show()
    app.processEvents()
    geometry = neighbour.geometry()
    try:
        assert indicator.isVisible()  # Its transparent slot always participates in layout.
        indicator.start("Opening project")
        assert indicator.opacity == 0
        assert indicator.delay_timer.isActive() and indicator.delay_timer.interval() == 150
        assert not indicator.motion_timer.isActive()
        wait_until(app, lambda: not indicator.delay_timer.isActive())
        assert indicator.fade.duration() == 180
        wait_until(app, lambda: indicator.opacity == 1
                   and indicator.fade.state() == QtCore.QAbstractAnimation.State.Stopped)
        # Sample interpolation deterministically, even if a busy runner missed
        # every intermediate animation frame.
        indicator.fade.start()
        indicator.fade.pause()
        indicator.fade.setCurrentTime(indicator.fade.duration() // 2)
        assert 0 < indicator.opacity < 1
        indicator.fade.setCurrentTime(indicator.fade.duration())
        assert indicator.opacity == 1
        assert neighbour.geometry() == geometry
        indicator.set_progress("Ratios")
        assert indicator.toolTip() == "Opening project · Ratios"
        indicator.stop()
        wait_until(app, lambda: indicator.opacity == 0
                   and indicator.fade.state() == QtCore.QAbstractAnimation.State.Stopped)
        assert indicator.opacity == 0
        assert not indicator.motion_timer.isActive()
        assert neighbour.geometry() == geometry
        indicator.start("Fast task")
        indicator.stop()
        assert not indicator.delay_timer.isActive()
        indicator.delay_timer.timeout.emit()  # A stale delivery cannot reveal a stopped task.
        assert indicator.opacity == 0
    finally:
        window.close()


def test_busy_indicator_reduced_motion(app, monkeypatch):
    monkeypatch.setenv("UPBRPY_REDUCE_MOTION", "1")
    indicator = BusyIndicator()
    indicator.show()
    try:
        indicator.start("Opening project")
        wait_until(app, lambda: indicator.opacity == 1)
        assert indicator.opacity == 1
        assert not indicator.motion_timer.isActive()
        assert indicator.fade.state() == QtCore.QAbstractAnimation.State.Stopped
        indicator.stop()
        assert indicator.opacity == 0
    finally:
        indicator.close()


@pytest.mark.isolated
def test_background_restore_frame_gaps(app, fixture_project, monkeypatch):
    from GUI import main_window

    monkeypatch.delenv("UPBRPY_RESTORE_IN_PROCESS", raising=False)
    monkeypatch.setattr(main_window.Updater, "start_scheduler", lambda self: None)
    monkeypatch.setattr(QtWidgets.QMessageBox, "critical", lambda *args: pytest.fail(str(args)))
    window = main_window.MainWindow(theme_mode="light")
    window.resize(1440, 900)
    window.show()
    app.processEvents()
    gaps = []
    last = time.perf_counter()

    def tick():
        nonlocal last
        now = time.perf_counter()
        gaps.append(now - last)
        last = now

    timer = QtCore.QTimer()
    timer.setInterval(16)
    timer.timeout.connect(tick)
    timer.start()
    started = time.perf_counter()
    try:
        window.load_project_file(fixture_project, background=True)
        wait_until(app, lambda: window._active_worker is None, timeout=180)
        elapsed = time.perf_counter() - started
        tick()  # Include the final install even if it completed between timer ticks.
        assert window._active_worker is None
        assert window.session.loaded
        # Shared GitHub-hosted CPUs do not give stable wall-clock bounds.
        if os.environ.get('GITHUB_ACTIONS') != 'true':
            assert max(gaps) <= 0.1, f"UI gap {max(gaps) * 1000:.1f} ms over {elapsed:.2f} s"
    finally:
        timer.stop()
        window._cancel_restore()
        window.thread_pool.waitForDone(120000)
        app.processEvents()
        window.has_unsaved_changes = lambda: False
        if shiboken6.isValid(window):
            window.close()


def test_window_close_terminates_restore(app, fixture_project, monkeypatch):
    from GUI import main_window

    monkeypatch.setattr(main_window.Updater, "start_scheduler", lambda self: None)
    monkeypatch.setattr(QtWidgets.QMessageBox, "critical", lambda *args: pytest.fail(str(args)))
    window = main_window.MainWindow(theme_mode="light")
    window.resize(1440, 900)
    task = None

    def close_on_progress(stage):
        window.close()

    window.restore_progress.connect(close_on_progress, QtCore.Qt.ConnectionType.QueuedConnection)
    try:
        window.load_project_file(fixture_project)
        task = window._restore_task
        wait_until(app, lambda: window._active_worker is None, timeout=180)
        assert task.cancelled
        assert task._process is None
        assert window._active_worker is None
        assert not window.session.loaded
    finally:
        window._cancel_restore()
        window.thread_pool.waitForDone(120000)
        app.processEvents()
        window.has_unsaved_changes = lambda: False
        if shiboken6.isValid(window):
            window.close()


@pytest.mark.parametrize("cancel", [False, True], ids=["finish", "close_between_batches"])
def test_restore_install_keeps_worker_until_last_ui_batch(app, monkeypatch, cancel):
    from GUI import main_window
    from GUI.restore_process import RestoreTask

    monkeypatch.setattr(main_window.Updater, "start_scheduler", lambda self: None)
    window = main_window.MainWindow(theme_mode="light")
    window.has_unsaved_changes = lambda: False
    task = window._restore_task = RestoreTask()
    batches = []
    heartbeat = []
    completed = []

    def install(result):
        assert result == "restored"
        window._installing_project = True
        try:
            batches.append("first")
            assert window._active_worker is not None
            assert not window.save_project_button.isEnabled()
            # A queued UI event must run before the next installation batch.
            QtCore.QTimer.singleShot(0, lambda: heartbeat.append("paint"))
            if cancel:
                QtCore.QTimer.singleShot(0, window, window.close)
            yield
            assert heartbeat == ["paint"]
            assert window._active_worker is not None
            assert not window.save_project_button.isEnabled()
            batches.append("last")
        finally:
            window._installing_project = False

    try:
        window.run_background("Opening project", lambda: "restored", install)
        window._active_worker.signals.finished.connect(
            lambda: completed.append((tuple(batches), window._active_worker,
                                      window._installing_project)))
        deadline = time.perf_counter() + 5
        while window._active_worker is not None and time.perf_counter() < deadline:
            QtTest.QTest.qWait(5)
        assert window._active_worker is None
        assert batches == (["first"] if cancel else ["first", "last"])
        assert task.cancelled == cancel
        assert not window._installing_project
        assert completed == [(tuple(batches), None, False)]
    finally:
        window._cancel_restore()
        window.thread_pool.waitForDone(3000)
        if shiboken6.isValid(window):
            window.close()


def test_system_motion_preference_cached_and_overridden(monkeypatch):
    from GUI import busy_indicator

    calls = []

    def read(*args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(returncode=0, stdout="1\n")

    busy_indicator._system_reduced_motion.cache_clear()
    monkeypatch.setattr(busy_indicator.sys, "platform", "darwin")
    monkeypatch.setattr(busy_indicator.subprocess, "run", read)
    monkeypatch.delenv("UPBRPY_REDUCE_MOTION", raising=False)
    try:
        assert busy_indicator.reduced_motion()
        assert busy_indicator.reduced_motion()
        assert len(calls) == 1
        assert calls[0][1]["timeout"] == 1
        monkeypatch.setenv("UPBRPY_REDUCE_MOTION", "0")
        assert not busy_indicator.reduced_motion()
        monkeypatch.setenv("UPBRPY_REDUCE_MOTION", "1")
        assert busy_indicator.reduced_motion()
        assert len(calls) == 1
    finally:
        busy_indicator._system_reduced_motion.cache_clear()
