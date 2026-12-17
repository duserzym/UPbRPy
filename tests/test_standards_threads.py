"""Deterministic standards worker ownership and shutdown regressions."""

import subprocess
import sys
import threading
from pathlib import Path

import pytest
from PySide6 import QtCore, QtWidgets
from shiboken6 import isValid

from GUI import updater as studio
from GUI.labupdate import qt as shared
from GUI.standards_updates import StandardsCheck
from test_standards_refresh import app, libraries, pump_standards


def make_updater(tmp_path, **kwargs):
    prefs = QtCore.QSettings(str(tmp_path / 'prefs.ini'), QtCore.QSettings.IniFormat)
    return studio.Updater(settings=prefs, **kwargs)


def deferred_deletes(target=None):
    QtCore.QCoreApplication.sendPostedEvents(target, QtCore.QEvent.DeferredDelete)


def test_cleanup_discards_deleted_registered_worker(app):
    worker = QtCore.QThread()
    shared._RUNNING.add(worker)
    worker.deleteLater()
    deferred_deletes()
    assert not isValid(worker)
    try:
        shared._wait_for_threads()
        assert worker not in shared._RUNNING
    finally:
        shared._RUNNING.discard(worker)


def test_cleanup_does_not_interrupt_finished_worker(app, monkeypatch):
    worker = QtCore.QThread()
    # Use a completed Python run(), rather than QThread's default event loop.
    monkeypatch.setattr(worker, 'run', lambda: None)
    worker.start()
    assert worker.wait(120000)
    monkeypatch.setattr(worker, 'requestInterruption', lambda: pytest.fail('interrupted finished worker'))
    shared._RUNNING.add(worker)
    try:
        shared._wait_for_threads()
        assert worker not in shared._RUNNING
    finally:
        shared._RUNNING.discard(worker)
        worker.deleteLater()


def test_cleanup_preserves_errors_from_valid_worker(app, monkeypatch):
    worker = QtCore.QThread()
    monkeypatch.setattr(worker, 'isRunning', lambda: True)
    def fail():
        raise RuntimeError('real interruption failure')
    monkeypatch.setattr(worker, 'requestInterruption', fail)
    shared._RUNNING.add(worker)
    try:
        with pytest.raises(RuntimeError, match='real interruption failure'):
            shared._wait_for_threads()
    finally:
        shared._RUNNING.discard(worker)
        worker.deleteLater()


def test_completed_check_survives_owner_deletion_before_finished_delivery(app, tmp_path, monkeypatch):
    monkeypatch.setattr(studio, 'check_refresh', lambda *args: StandardsCheck('offline'))
    updater = make_updater(tmp_path)
    updater.check_standards()
    worker = updater._standards_job
    assert worker.wait(120000)
    # No event pumping: the owner has not received the queued finished signal.
    updater.deleteLater()
    deferred_deletes()
    try:
        shared._wait_for_threads()
        app.processEvents()
        deferred_deletes()
        assert worker not in shared._RUNNING
    finally:
        shared._RUNNING.discard(worker)


def test_pending_restore_does_not_replace_inflight_check(app, tmp_path, monkeypatch):
    updater = make_updater(tmp_path)
    updater.prefs.setValue('standards/pending_snapshot', str(tmp_path))
    updater.prefs.setValue('standards/pending_revision', 'a' * 40)
    # Keep both baseline workers unstarted to avoid deleting a running QThread.
    monkeypatch.setattr(QtCore.QThread, 'start', lambda self: None)
    updater.check_standards()
    worker = updater._standards_job
    jobs = {worker}
    try:
        updater._restore_standards_notice()
        jobs.add(updater._standards_job)
        assert updater._standards_job is worker
    finally:
        updater.shutdown()
        for job in jobs:
            if isValid(job):
                job.deleteLater()
        updater.deleteLater()
        deferred_deletes()
        for job in tuple(shared._RUNNING):
            if not isValid(job):
                shared._RUNNING.discard(job)


def test_overlapping_offline_check_still_restores_pending_notice(app, tmp_path, monkeypatch):
    from GUI import standards_updates
    entered, release = threading.Event(), threading.Event()
    def offline(*args):
        entered.set()
        assert release.wait(120)
        return StandardsCheck('offline')
    monkeypatch.setattr(studio, 'check_refresh', offline)
    restored = StandardsCheck('pending', True, snapshot_path=str(tmp_path), revision='a' * 40)
    monkeypatch.setattr(standards_updates, 'review_snapshot', lambda *a, **kw: restored)
    updater = make_updater(tmp_path)
    updater.prefs.setValue('standards/pending_snapshot', str(tmp_path))
    updater.prefs.setValue('standards/pending_revision', restored.revision)
    updater.check_standards()
    worker = updater._standards_job
    try:
        assert entered.wait(120)
        app.processEvents()  # deliver the startup restore during the check
        assert updater._standards_job is worker
        release.set()
        pump_standards(app, lambda: not updater.standards_checking)
        assert updater.standards == restored
        assert updater.prefs.value('standards/pending_snapshot') == str(tmp_path)
    finally:
        release.set()
        updater.shutdown()


@pytest.mark.parametrize('close_mode', ['window', 'tab', 'shell'])
@pytest.mark.parametrize('published', [False, True])
def test_close_window_during_adoption(app, libraries, tmp_path, monkeypatch, published, close_mode):
    from GUI import services, standards_notice, standards_refresh
    from GUI.main_window import MainWindow
    from GUI.standards_refresh import LibraryStore

    old, new = libraries
    monkeypatch.setattr(standards_refresh, '_app_data_snapshots', lambda: tmp_path / 'snapshots')
    original_path = services.current_standard_archive_path()
    original_archive = services.current_standard_archive()
    updater = make_updater(tmp_path, preview='idle', version='0.1.15')
    window = MainWindow(updater=updater)
    shell = None
    if close_mode != 'window':
        from GUI.studio_window import StudioWindow
        shell = StudioWindow(create_empty=False, reduction_factory=lambda: MainWindow(updater=updater))
        shell.add_tab(window)
    services.activate_validated_standard_archive(old, original_archive)
    controller = window.standards_controller
    controller.store = LibraryStore()
    window.settings.remove('reference_library_path')
    updater.standards = StandardsCheck('pending', True, snapshot_path=str(new))
    notice = controller.dialog = standards_notice.StandardsNotice(updater.standards, parent=window.window())
    notice.show()
    entered, release = threading.Event(), threading.Event()
    if published:
        original = controller.store._write
        def pause(state):
            original(state)  # Publication is atomic and already complete.
            entered.set()
            assert release.wait(120)
        monkeypatch.setattr(controller.store, '_write', pause)
    else:
        original = standards_notice.compare_libraries
        def pause(*args):
            entered.set()
            assert release.wait(120)
            return original(*args)
        monkeypatch.setattr(standards_notice, 'compare_libraries', pause)
    controller.adopt()
    worker = controller.job
    try:
        assert entered.wait(120)
        timer = threading.Timer(0.05, release.set)
        timer.start()
        window.has_unsaved_changes = lambda: False
        if close_mode == 'window':
            assert window.close()
        elif close_mode == 'tab':
            assert shell.close_tab(0)
        else:
            assert shell.close()
        assert not worker.isRunning()
        assert controller.job is None
        assert controller._review_prompt is None
        assert controller.message is None
        assert not notice.isVisible()
        state = controller.store.state()
        if published:
            assert Path(state['active']).is_dir()
            assert Path(services.current_standard_archive_path()) == Path(state['active'])
        else:
            assert not state.get('active')
            assert not list(controller.store.root.glob('library-*'))
        shared._wait_for_threads()
    finally:
        release.set()
        if isValid(worker):
            worker.wait(120000)
        pump_standards(app, lambda: controller.job is None)
        if controller.message:
            controller.message.close()
        updater.shutdown()
        if shell:
            shell.close()
        else:
            window.has_unsaved_changes = lambda: False
            window.close()
            window.deleteLater()
        # Complete Qt deletion while the Python owners still exist, before a
        # later test's event loop can collect a tree of abandoned shell menus.
        deferred_deletes(window)
        if shell:
            deferred_deletes(shell)
        services.activate_validated_standard_archive(original_path, original_archive)


@pytest.mark.parametrize('operation', ['check', 'restore', 'adopt'])
def test_quit_during_standards_work(tmp_path, libraries, operation):
    # A separate event loop exercises real aboutToQuit delivery and Qt teardown.
    script = r'''
import sys, threading
import traceback
from pathlib import Path
import tests.conftest  # Isolate default Qt settings as in the parent test run.
from PySide6 import QtCore, QtWidgets
from shiboken6 import isValid
from GUI import updater as studio, standards_updates, standards_notice, services
from GUI.standards_updates import StandardsCheck
from GUI.standards_refresh import LibraryStore
from GUI.main_window import MainWindow

operation, root, old, new = sys.argv[1:]
app = QtWidgets.QApplication([])
errors = []
def exception_hook(*error):
    errors.append(str(error[1]))
    traceback.print_exception(*error)
sys.excepthook = exception_hook
entered, release = threading.Event(), threading.Event()
def blocked(*args, **kwargs):
    entered.set()
    assert release.wait(120)
    return StandardsCheck('pending', True, snapshot_path=new, revision='a' * 40)
studio.check_refresh = blocked
standards_updates.review_snapshot = blocked
prefs = QtCore.QSettings(root + '/prefs', QtCore.QSettings.IniFormat)
if operation == 'restore':
    prefs.setValue('standards/pending_snapshot', new)
    prefs.setValue('standards/pending_revision', 'a' * 40)
updater = studio.Updater(settings=prefs, version='0.1.15')
if operation == 'adopt':
    services.current_standard_archive_path = lambda: Path(old)
    window = MainWindow(updater=updater)
    window.settings.remove('reference_library_path')
    controller = window.standards_controller
    controller.store = LibraryStore(Path(root) / 'managed')
    updater.standards = StandardsCheck('pending', True, snapshot_path=new)
    compare = standards_notice.compare_libraries
    def review(*args):
        entered.set()
        assert release.wait(120)
        return compare(*args)
    standards_notice.compare_libraries = review
    controller.adopt()
    worker = controller.job
elif operation == 'check':
    updater.check_standards()
    worker = updater._standards_job
notices = []
updater.standardsNotice.connect(lambda: notices.append(True))
def quit_when_running():
    if not entered.is_set():
        QtCore.QTimer.singleShot(5, quit_when_running)
        return
    threading.Timer(0.05, release.set).start()
    app.quit()
QtCore.QTimer.singleShot(0, quit_when_running)
QtCore.QTimer.singleShot(120000, app.quit)
app.exec()
release.set()
if operation == 'restore':
    worker = updater._standards_job
# Inspect before processing queued finished/results: quit must have joined them.
assert worker is None or not isValid(worker) or not worker.isRunning(), 'quit left a running standards worker'
assert not notices, 'shutdown delivered a standards notice'
app.processEvents()
QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.DeferredDelete)
assert not notices, 'queued result delivered a notice after quit'
assert not errors, errors
if operation == 'adopt':
    assert not controller.store.state().get('active'), 'interrupted adoption published'
print('quit joined ' + operation)
'''
    old, new = libraries
    result = subprocess.run([sys.executable, '-c', script, operation, str(tmp_path), str(old), str(new)],
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f'quit joined {operation}' in result.stdout


def test_running_check_survives_owner_destruction(tmp_path):
    script = r'''
import sys, threading
import tests.conftest
from PySide6 import QtCore, QtWidgets
from shiboken6 import isValid
from GUI import updater as studio
from GUI.labupdate import qt as shared
from GUI.standards_updates import StandardsCheck
app = QtWidgets.QApplication([])
entered, release = threading.Event(), threading.Event()
def check(*args):
    entered.set()
    assert release.wait(120)
    return StandardsCheck('offline')
studio.check_refresh = check
updater = studio.Updater(settings=QtCore.QSettings(sys.argv[1], QtCore.QSettings.IniFormat))
updater.check_standards()
worker = updater._standards_job
assert entered.wait(120)
updater.deleteLater()
QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.DeferredDelete)
assert isValid(worker) and worker.isRunning()
release.set()
assert worker.wait(120000)
app.processEvents()
QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.DeferredDelete)
assert worker not in shared._RUNNING
assert not isValid(worker)
shared._wait_for_threads()
print('owner-independent cleanup')
'''
    result = subprocess.run([sys.executable, '-c', script, str(tmp_path / 'prefs')],
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'owner-independent cleanup' in result.stdout


def test_destroyed_button_does_not_receive_standards_signal(app, tmp_path, monkeypatch):
    from GUI.update_widgets import CheckUpdatesButton
    updater = make_updater(tmp_path, preview='idle')
    button = CheckUpdatesButton(updater)
    button.deleteLater()
    deferred_deletes(button)
    assert not isValid(button)
    errors = []
    monkeypatch.setattr(sys, 'excepthook', lambda *error: errors.append(error[1]))
    updater.standardsChanged.emit()
    updater.shutdown()
    assert not errors
