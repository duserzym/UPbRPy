"""Closing a project at every UI batch releases its work without saving it."""

import gc
import subprocess
import sys
import textwrap
import threading
import weakref

import pytest
from PySide6 import QtCore, QtWidgets
import shiboken6

from GUI import main_window
from GUI.main import StudioWindowController
from GUI.restore_process import RestoreTask
from GUI.theme import build_application
from UPbRPy.autosave import selection_autosave_path
from qt_wait import wait_until
from test_restore_process import fixture_project  # noqa: F401


@pytest.fixture
def app():
    return QtWidgets.QApplication.instance() or build_application([], theme_mode="light")


@pytest.mark.parametrize("close_kind", ["tab", "application"])
@pytest.mark.parametrize("after_batch", range(7), ids=["before_first", *(
    f"after_batch_{index}" for index in range(1, 6)), "before_last"])
def test_close_during_restore_releases_work_and_preserves_project(
    app, fixture_project, monkeypatch, tmp_path, close_kind, after_batch,
):
    # Keep the real reader and installation batches; only the process transport
    # is disabled. Its cancellation/child cleanup has separate restore tests.
    monkeypatch.setenv("UPBRPY_RESTORE_IN_PROCESS", "0")
    monkeypatch.setattr(main_window.Updater, "start_scheduler", lambda self: None)
    errors = []
    monkeypatch.setattr(sys, "excepthook", lambda kind, error, tb: errors.append(str(error)))
    for name in ("critical", "warning", "information"):
        monkeypatch.setattr(QtWidgets.QMessageBox, name,
                            lambda *args: errors.append(str(args[1:])))
    prompts = []

    def discard(dialog):
        prompts.append(dialog.text())
        return QtWidgets.QMessageBox.StandardButton.Discard

    monkeypatch.setattr(QtWidgets.QMessageBox, "exec", discard)
    before = fixture_project.read_bytes()
    autosave = tmp_path / "autosave"
    autosave.mkdir(exist_ok=True)
    recovery = selection_autosave_path(str(tmp_path / "fixture_Rich.csv"))
    recovery.write_bytes(before)
    before_autosaves = {p.name: p.read_bytes() for p in autosave.iterdir()}
    controller = StudioWindowController(theme_mode="light", app_icon=None)
    shell = controller.create_window(show=False)
    window = shell.active_reduction
    window_ref = weakref.ref(window)
    batches = []
    generators = []
    closed = []
    completed = []
    close_results = []
    recent_at_close = []
    layout_at_close = []
    started = threading.Event()
    release = threading.Event()
    original_restore = RestoreTask.restore
    original_steps = main_window.MainWindow._install_restored_project_steps

    def restore(task, *args, **kwargs):
        if after_batch == 0 and not started.is_set():
            started.set()
            if not release.wait(120):
                raise AssertionError("Test did not release the restore worker")
        return original_restore(task, *args, **kwargs)

    def close():
        if close_kind == "tab":
            close_results.append(shell.close_tab(shell.tabs.indexOf(window)))
        else:
            # Exercise the actual all-window quit handler without terminating
            # pytest's shared QApplication event loop.
            quit_event = QtCore.QEvent(QtCore.QEvent.Type.Quit)
            close_results.append(not controller.eventFilter(app, quit_event))
        recent_at_close.extend(window._recent_sources())
        layout_at_close.extend(window.settings.value(window.LAYOUT_SETTINGS[name])
                               for name in ("workspace", "content", "spot_channel"))
        QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)

    def steps(owner, result):
        if owner is not window:
            yield from original_steps(owner, result)
            return
        installation = original_steps(owner, result)
        generators.append(weakref.ref(installation))
        try:
            for index, value in enumerate(installation, 1):
                batches.append(index)
                if index == after_batch:
                    QtCore.QTimer.singleShot(0, close)
                yield value
        finally:
            installation.close()
            closed.append(True)

    monkeypatch.setattr(RestoreTask, "restore", restore)
    monkeypatch.setattr(main_window.MainWindow, "_install_restored_project_steps", steps)
    reopened = None
    try:
        window.load_project_file(fixture_project, use_cache=False)
        task = window._restore_task
        worker = window._active_worker
        worker_ref = weakref.ref(worker)
        worker.signals.finished.connect(lambda: completed.append(
            (window_ref()._active_worker, window_ref()._restore_task,
             window_ref()._installing_project if after_batch else False)))
        if after_batch == 0:
            wait_until(app, started.is_set)
            close()
        wait_until(app, lambda: bool(close_results), timeout=180)
        assert close_results == [True]
        assert not shiboken6.isValid(window)
        assert task.cancelled
        assert batches == list(range(1, after_batch + 1))
        # Opening immediately must not depend on the old continuation finishing.
        if close_kind == "application":
            assert not controller.windows
            shell = controller.create_window(show=False)
        reopened = shell.open_project(str(fixture_project))
        release.set()
        wait_until(app, lambda: bool(completed), timeout=20,
                   message="Deleted tab retained its installation worker")
        assert completed == [(None, None, False)]
        assert task._process is None
        assert closed == ([True] if after_batch else [])
        assert batches == list(range(1, after_batch + 1))
        assert all(reference() is None for reference in generators)
        assert window._active_worker is None
        assert not errors
        assert fixture_project.read_bytes() == before
        assert {p.name: p.read_bytes() for p in autosave.iterdir()} == before_autosaves
        # Recent entries and layout settings are intentionally persisted, even
        # on close during opening. They must remain usable and parseable.
        assert any(record["path"] == str(fixture_project.resolve())
                   for record in recent_at_close) == (after_batch >= 2)
        assert all(isinstance(state, QtCore.QByteArray) for state in layout_at_close)
        assert len(prompts) == (1 if after_batch >= 2 else 0)
        assert all(text.startswith("Save changes to") for text in prompts)
        wait_until(app, lambda: reopened._active_worker is None, timeout=180)
        assert reopened.session.loaded
        assert reopened.project_path == fixture_project.resolve()
        assert not reopened.has_unsaved_changes()
        assert fixture_project.read_bytes() == before
        assert {p.name: p.read_bytes() for p in autosave.iterdir()} == before_autosaves
        assert not errors
        # Explicitly prove both the C++ deletion and Python/worker release.
        window = None
        worker = None
        gc.collect()
        wait_until(app, lambda: window_ref() is None and worker_ref() is None,
                   timeout=20, message="Closed window or worker was not freed")
    finally:
        release.set()
        QtCore.QThreadPool.globalInstance().waitForDone(120000)
        if shiboken6.isValid(shell):
            for index in range(shell.tabs.count()):
                reduction = shell.tabs.widget(index)
                reduction.has_unsaved_changes = lambda: False
            shell.close()
        QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)


@pytest.mark.parametrize("phase", ["calculation", "installation"])
def test_application_quit_finishes_work_before_event_loop_exits(phase):
    # A separate QApplication is necessary: emitting a synthetic Quit while
    # pytest continues pumping events would hide a lost shutdown continuation.
    script = textwrap.dedent('''\
        import os
        import sys
        import threading
        import traceback
        from urllib.error import URLError

        sys.path.insert(0, os.path.join(os.getcwd(), 'tests'))
        import conftest  # Isolate settings, autosaves and standards in the child.
        from PySide6 import QtCore
        import shiboken6
        from GUI import main_window, standards_updates
        from GUI.main import StudioWindowController
        from GUI.restore_process import RestoreTask, RestoreCancelled
        from GUI.theme import build_application
        from qt_wait import wait_until

        def offline(*args, **kwargs):
            raise URLError('Offline test transport')

        standards_updates.urlopen = offline
        main_window.Updater.start_scheduler = lambda self: None
        errors = []
        def exception(kind, error, tb):
            errors.append(str(error))
            traceback.print_exception(kind, error, tb)
        sys.excepthook = exception
        app = build_application([], theme_mode='light')
        controller = StudioWindowController(theme_mode='light', app_icon=None)
        app.installEventFilter(controller)
        shell = controller.create_window(show=True)
        window = shell.active_reduction
        window.has_unsaved_changes = lambda: False
        task = window._restore_task = RestoreTask()
        started = threading.Event()
        closed = []
        finished = []

        def calculate():
            if sys.argv[1] == 'calculation':
                started.set()
                assert task._cancelled.wait(120)
                raise RestoreCancelled()
            return 'restored'

        def install(result):
            window._installing_project = True
            try:
                QtCore.QTimer.singleShot(0, app.quit)
                yield
                raise AssertionError('Installation continued after quit')
            finally:
                window._installing_project = False
                closed.append(True)

        window.run_background('Opening project', calculate, install)
        worker = window._active_worker
        worker.signals.finished.connect(lambda: finished.append(True))
        if sys.argv[1] == 'calculation':
            wait_until(app, started.is_set)
            QtCore.QTimer.singleShot(0, app.quit)
        assert app.exec() == 0
        assert not shiboken6.isValid(window)
        assert task.cancelled
        assert window._active_worker is None
        assert window._restore_task is None
        assert finished == [True]
        assert closed == ([True] if sys.argv[1] == 'installation' else [])
        assert not errors, errors
    ''')
    result = subprocess.run([sys.executable, "-c", script, phase],
                            capture_output=True, text=True, timeout=180)
    assert result.returncode == 0, result.stdout + result.stderr
