"""Studio adapter for signed lab updates and independent standards checks."""

import os
from pathlib import Path
import time

from PySide6 import QtCore
from shiboken6 import isValid

from GUI.labupdate import qt as shared
from GUI.standards_updates import StandardsCheck, check_refresh
from GUI.update_config import update_config
from GUI.updates import installed_version

DOWNLOAD_PAGE = "https://github.com/duserzym/UPbRPy/releases/latest"


class _StandardsWorker(QtCore.QThread):
    result = QtCore.Signal(object)

    def __init__(self, path, checkout, parent):
        super().__init__(parent)
        self.path = path
        self.checkout = checkout
        self.version = parent.version

    def run(self):
        self.result.emit(check_refresh(self.path, self.checkout, self.version))


class _RestoreWorker(_StandardsWorker):
    def __init__(self, active, snapshot, revision, parent):
        super().__init__(active, snapshot, parent)
        self.revision = revision

    def run(self):
        from GUI.standards_updates import review_snapshot
        try:
            self.result.emit(review_snapshot(self.path, self.checkout, self.revision, self.version))
        except Exception:
            # Clear corrupt or missing pending records; the scheduled check can retry.
            self.result.emit(StandardsCheck("Standards will be checked again.", snapshot_path=str(self.checkout)))



class Updater(shared.Updater):
    """Keep Studio's standards lifecycle alongside the shared application updater."""

    standardsChanged = QtCore.Signal()
    standardsNotice = QtCore.Signal()

    def __init__(self, parent=None, *, opener=None, runner=None, preview=None,
                 version=None, settings=None, root=None, config=None):
        super().__init__(config or update_config(), version or installed_version(), parent,
                         opener=opener, runner=runner,
                         preview=preview or os.environ.get("UPBRPY_UPDATE_PREVIEW"),
                         settings=settings, root=root)
        self._standards_job = None
        self._standards_workers = set()
        self._standards_restore_pending = False
        self._noticed_revisions = set()
        self._standards_manual = False
        self.standards = StandardsCheck("Standards have not been checked.")
        self._standards_timer = QtCore.QTimer(self)
        self._standards_timer.setInterval(self._initial_timer.interval())
        self._standards_timer.timeout.connect(self._scheduled_standards_check)
        QtCore.QTimer.singleShot(0, self._restore_standards_notice)

    def _restore_standards_notice(self):
        path = self.prefs.value("standards/pending_snapshot", "", type=str)
        revision = self.prefs.value("standards/pending_revision", "", type=str)
        if path and Path(path).is_dir() and not self._preview and not self._closing:
            if self._standards_job is not None:
                # Keep the persisted notice even if an early manual check is
                # offline; validate it once that check has released the slot.
                self._standards_restore_pending = True
                return
            from GUI.services import current_standard_archive_path
            # Reuse the worker for local comparisons too; no UI-thread hashing.
            job = _RestoreWorker(current_standard_archive_path(), path, revision, self)
            self._standards_job = job
            job.result.connect(self._standards_result)
            job.finished.connect(self._standards_finished)
            self._start_standards_worker(job)

    def _start_standards_worker(self, worker):
        """Retain checks and adoptions independently of their Qt owners."""
        # A tab/updater can be destroyed before queued finished delivery. Keep
        # the QThread parentless and retained until a GUI-thread callback joins
        # it; neither result delivery nor owner survival is needed for cleanup.
        worker.setParent(None)
        workers = self._standards_workers
        workers.add(worker)
        shared._RUNNING.add(worker)

        def unregister():
            workers.discard(worker)
            shared._RUNNING.discard(worker)

        def finished():
            if isValid(worker):
                worker.wait()  # finished precedes thread-local destructor cleanup
                worker.deleteLater()
            unregister()

        worker.finished.connect(finished, QtCore.Qt.ConnectionType.QueuedConnection)
        worker.destroyed.connect(unregister)
        worker.start()

    def _start_scheduler(self):
        if not self._started and not self._preview and not self._closing:
            self._standards_timer.start()
        super()._start_scheduler()

    def check(self, manual=False):
        if manual and not self._closing:
            self.check_standards()
        super().check(manual)

    @property
    def standards_library_changed(self):
        previous = self.prefs.value("standards/reviewed_digest", "", type=str)
        return bool(previous and self.standards.digest and previous != self.standards.digest)

    @property
    def standards_warning(self):
        return self.standards.warning or self.standards_library_changed

    def acknowledge_standards(self):
        if self.standards.digest:
            self.prefs.setValue("standards/reviewed_digest", self.standards.digest)
            self.standardsChanged.emit()

    def _scheduled_standards_check(self):
        self._standards_timer.setInterval(self._timer.interval())
        if self.standards_due():
            # Keep the original no-argument callback contract for embedding apps.
            # The automatic context is applied before any throttle/manual logic.
            self._standards_scheduled = True
            try:
                self.check_standards()
            finally:
                self._standards_scheduled = False

    @property
    def auto_standards(self):
        return self.prefs.value("standards/automatic", True, type=bool)

    def set_auto_standards(self, enabled):
        self.prefs.setValue("standards/automatic", bool(enabled))

    def standards_due(self, now=None):
        now = time.time() if now is None else now
        last = float(self.prefs.value("standards/last_attempt", 0))
        return self.auto_standards and (now < last or now - last >= 5.5 * 3600)

    def check_standards(self, manual=True):
        if getattr(self, "_standards_scheduled", False):
            manual = False
        if self._preview or self._standards_job is not None or self._closing:
            return
        if not manual and not self.standards_due():
            return
        self._standards_manual = bool(manual)
        self.prefs.setValue("standards/last_attempt", time.time())
        from GUI.services import current_standard_archive_path

        default_checkout = Path.home() / "UPbRPy" / "upb-standards"
        checkout = Path(os.environ.get("UPB_STANDARDS_DIR") or default_checkout)
        job = _StandardsWorker(current_standard_archive_path(), checkout.expanduser(), self)
        self._standards_job = job
        job.result.connect(self._standards_result)
        job.finished.connect(self._standards_finished)
        self._start_standards_worker(job)
        self.standardsChanged.emit()

    @property
    def standards_checking(self):
        return self._standards_job is not None

    @QtCore.Slot(object)
    def _standards_result(self, result):
        if self._closing:
            return
        # Failed automatic checks leave the pending badge and notice intact.
        if not result.snapshot_path and not result.validation_error and self.standards.snapshot_path:
            from dataclasses import replace
            self.standards = replace(self.standards, message=result.message, details=result.details)
        elif result.snapshot_path or result.validation_error or self._standards_manual or result.digest:
            self.standards = result
        if result.snapshot_path:
            self.prefs.setValue("standards/pending_snapshot", result.snapshot_path if result.warning else "")
            self.prefs.setValue("standards/pending_revision", result.revision if result.warning else "")
        if result.digest and not self.prefs.value("standards/reviewed_digest", "", type=str):
            self.prefs.setValue("standards/reviewed_digest", result.digest)
        self.standardsChanged.emit()
        if (result.snapshot_path or result.validation_error) and result.warning and result.revision not in self._noticed_revisions:
            self._noticed_revisions.add(result.revision)
            self.standardsNotice.emit()

    @QtCore.Slot()
    def _standards_finished(self):
        if self.sender() is self._standards_job:
            self._standards_job = None
            if not self._closing:
                if self._standards_restore_pending:
                    self._standards_restore_pending = False
                    self._restore_standards_notice()
                self.standardsChanged.emit()

    @QtCore.Slot()
    def shutdown(self):
        self._standards_timer.stop()
        super().shutdown()
        for worker in tuple(self._standards_workers):
            if isValid(worker):
                if worker.isRunning():
                    worker.requestInterruption()
                worker.wait()
            shared._RUNNING.discard(worker)
        QtCore.QCoreApplication.sendPostedEvents(self, QtCore.QEvent.Type.MetaCall)

    def _shutdown(self):
        """Compatibility with Studio's existing close hooks."""
        self.shutdown()


def _wait_for_running_threads():
    """Retain Studio's existing shutdown hook for shared and standards workers."""
    shared._wait_for_threads()
