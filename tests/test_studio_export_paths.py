"""Session routing and byte parity over entirely synthetic cached reductions."""

from datetime import datetime, timezone
from itertools import count
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest

from PySide6 import QtCore

from GUI.export_paths import default_export_directory, remember_export_directory, session_export_directory
from UPbRPy.reproducibility import export_reduction_bundle
from export_golden_helpers import golden_pipeline


@pytest.fixture
def settings(tmp_path):
    return QtCore.QSettings(str(tmp_path / "prefs.ini"), QtCore.QSettings.Format.IniFormat)


@pytest.mark.parametrize("source,is_file", [("run.one", False), ("run.two", False),
    ("folder.csv", False), ("run.csv", True), ("run_Rich.CSV", True)])
def test_session_data_folder_is_default(tmp_path, settings, source, is_file):
    source = tmp_path / source
    if is_file:
        source.touch()
        expected = source.parent
    else:
        source.mkdir()
        expected = source
    settings.setValue("publication_export_folder", str(tmp_path / "old-global"))
    assert default_export_directory(source, settings=settings) == expected
    assert session_export_directory(expected, source, settings=settings) == expected
    assert settings.value("publication_export_folder") == str(tmp_path / "old-global")


@pytest.mark.parametrize("raw", ["missing-folder", "missing/Rich.csv", "read-only", "read-only/Rich.csv"])
def test_project_falls_back_when_data_folder_unavailable(tmp_path, settings, monkeypatch, raw):
    import GUI.export_paths as module
    source = tmp_path / raw
    if "read-only" in raw:
        folder = source.parent if source.suffix else source
        folder.mkdir()
        if source.suffix:
            source.touch()
        # Simulate permissions without depending on the test runner's UID.
        monkeypatch.setattr(module.os, "access", lambda path, mode: False)
    project = tmp_path / "projects" / "saved.upbr"
    project.parent.mkdir()
    assert default_export_directory(source, project_path=project, settings=settings) == project.parent
    assert session_export_directory(project.parent, source, settings=settings) == project.parent


def test_writable_project_source_keeps_data_folder(tmp_path, settings):
    source = tmp_path / "data"
    source.mkdir()
    assert default_export_directory(source, project_path=tmp_path / "saved.upbr", settings=settings) == source


def test_folder_memory_is_per_resolved_source(tmp_path, settings):
    first, second = tmp_path / "one.csv", tmp_path / "two.csv"
    first.touch()
    second.touch()
    chosen = tmp_path / "chosen"
    remember_export_directory(first, chosen, settings=settings)
    reloaded = QtCore.QSettings(settings.fileName(), settings.format())
    assert default_export_directory(first, settings=reloaded) == chosen
    assert default_export_directory(tmp_path / "unused" / ".." / "one.csv", settings=reloaded) == chosen
    alias = tmp_path / "alias.csv"
    alias.symlink_to(first)
    assert default_export_directory(alias, settings=reloaded) == chosen
    assert default_export_directory(second, settings=reloaded) == tmp_path


def test_two_csv_sessions_in_one_folder_and_same_session_reexport(tmp_path, settings):
    first, second = tmp_path / "one.csv", tmp_path / "two.csv"
    first.touch()
    second.touch()
    assert session_export_directory(tmp_path, first, settings=settings) == tmp_path
    (tmp_path / "reduction_manifest.json").write_bytes(b"first session")
    target = session_export_directory(tmp_path, second, settings=settings)
    assert target == tmp_path / "two"
    assert session_export_directory(tmp_path, first, settings=settings) == tmp_path
    assert session_export_directory(tmp_path, second, settings=settings) == target
    assert (tmp_path / "reduction_manifest.json").read_bytes() == b"first session"


def test_conflicting_child_names_get_stable_suffixes(tmp_path, settings):
    parent = tmp_path / "exports"
    session_export_directory(parent, tmp_path / "original", settings=settings)
    first = session_export_directory(parent, tmp_path / "one" / "session", settings=settings)
    second = session_export_directory(parent, tmp_path / "two" / "session", settings=settings)
    assert first == parent / "session"
    assert second.name.startswith("session-") and first != second
    assert session_export_directory(parent, tmp_path / "two" / "session", settings=settings) == second
    # An existing unowned data folder is intentionally used directly.
    unowned = tmp_path / "data"
    unowned.mkdir()
    assert session_export_directory(unowned, tmp_path / "source", settings=settings) == unowned


def test_conflicting_child_that_is_a_file_is_preserved(tmp_path, settings):
    session_export_directory(tmp_path, tmp_path / "original", settings=settings)
    occupied = tmp_path / "run"
    occupied.write_bytes(b"raw file")
    target = session_export_directory(tmp_path, tmp_path / "run.csv", settings=settings)
    assert target.name.startswith("run-")
    assert occupied.read_bytes() == b"raw file"


def test_concurrent_tab_exports_claim_distinct_folders(tmp_path, settings):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    barrier = Barrier(2)
    prefs_file, prefs_format = settings.fileName(), settings.format()

    def claim(name):
        prefs = QtCore.QSettings(prefs_file, prefs_format)
        barrier.wait(timeout=120)
        return session_export_directory(tmp_path, tmp_path / name, settings=prefs)

    with ThreadPoolExecutor(max_workers=2) as pool:
        targets = list(pool.map(claim, ("one.csv", "two.csv")))
    assert len(set(targets)) == 2
    assert tmp_path in targets
    assert all(target == tmp_path or target.parent == tmp_path for target in targets)


def test_ownership_settings_failure_stops_export(tmp_path, settings, monkeypatch):
    monkeypatch.setattr(settings, "status", lambda: QtCore.QSettings.Status.AccessError)
    with pytest.raises(OSError, match="Could not save export folder ownership"):
        session_export_directory(tmp_path / "output", tmp_path / "run", settings=settings)


@pytest.mark.parametrize("name", ["..", ".", "../escape", "a/b", "a\\b", "\0", " "])
def test_unsafe_recorded_names_cannot_escape_parent(tmp_path, name):
    with pytest.raises(ValueError):
        session_export_directory(tmp_path, "raw", session_name=name)


@pytest.fixture
def studio(monkeypatch, tmp_path):
    """Exercise MainWindow callbacks without constructing a window or dialog."""
    import GUI.main_window as main
    from UPbRPy.export_table import ExportSettings

    class Signal:
        def connect(self, callback):
            self.callback = callback

    class Dialog:
        def __init__(self, table, parent, *, folder, file_stem, **kwargs):
            self.table = table
            self.finished = Signal()
            self.folder_edit = Mock(text=lambda: folder)
            self.stem_edit = Mock(text=lambda: file_stem)
            self.audit_check = Mock(isChecked=lambda: True)
            self.group_items = {}

        def open(self):
            pass

        def export_settings(self):
            return self.table.settings

        def selected_formats(self):
            return ("xlsx", "csv", "md", "si")

    monkeypatch.setattr(main, "ExportResultsDialog", Dialog)
    monkeypatch.setattr(main.QtCore.QTimer, "singleShot", lambda delay, callback: callback())
    monkeypatch.setattr(main, "ensure_shared_pipeline", lambda session, preset: session.pipeline)
    monkeypatch.setattr(main, "reveal_output", Mock())
    settings = main.QtCore.QSettings(str(tmp_path / "prefs.ini"), main.QtCore.QSettings.Format.IniFormat)
    settings.setValue("publication_export_folder", str(tmp_path / "exports"))
    window = SimpleNamespace(session=SimpleNamespace(directory=str(tmp_path / "run.one"),
        pipeline=None, include_export_concentrations=True, include_export_depth_concentrations=True),
        settings=settings, project_path=None, export_settings=ExportSettings(), workflow_preset=SimpleNamespace(supports_depth_profiles=True),
        results_table=SimpleNamespace(excluded_spots=set()), flush_selection_edits=lambda: True,
        _require_loaded=lambda: True, update_project_window_title=Mock(), append_log=Mock(),
        statusBar=Mock(return_value=Mock()), refresh_view=Mock())
    window.run_background = lambda label, work, success: success(work())
    return main, window


def start_export(main, window, pipeline):
    window.session.pipeline = pipeline
    main.MainWindow.choose_reduction_bundle_export(window)
    return window._export_dialog


def accept(main, dialog):
    dialog.finished.callback(main.QtWidgets.QDialog.DialogCode.Accepted)


@pytest.mark.parametrize("audit", [True, False])
def test_every_exported_file_keeps_its_bytes_in_session_folder(studio, monkeypatch, tmp_path, audit):
    import UPbRPy.pipeline as pipeline_module
    import UPbRPy.reproducibility as repro
    import xlsxwriter.core as workbook_core

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 8, 12, tzinfo=timezone.utc).astimezone(tz)

    # Fix generated timestamps and inject the same unique cell IDs into both
    # exports. Compare complete file bytes, including every XLSX ZIP member;
    # no worksheet-only comparison can hide a changed format or metadata field.
    for module in (pipeline_module, repro, workbook_core):
        monkeypatch.setattr(module, "datetime", FixedDatetime)
    main, window = studio
    pipeline = golden_pipeline()
    pipeline.source_directory = Path(window.session.directory)

    def reset_ids():
        ids = count(1)
        monkeypatch.setattr(repro, "uuid4", lambda: UUID(int=next(ids)))

    reset_ids()
    # Compare the unchanged engine's explicit destination with Studio routing.
    before = export_reduction_bundle(pipeline, tmp_path / "before",
        include_audit_files=audit, file_stem="chosen")
    assert not before.warnings
    reset_ids()
    dialog = start_export(main, window, pipeline)
    dialog.stem_edit.text = lambda: "chosen"
    dialog.audit_check.isChecked = lambda: audit
    accept(main, dialog)
    root = tmp_path / "run.one"
    old = {p.relative_to(before.directory): p for p in before.files}
    new = {p.relative_to(root): p for p in root.rglob("*") if p.is_file()}
    assert old.keys() == new.keys()
    assert {"chosen.xlsx", "chosen_SI.xlsx", "chosen.csv", "chosen.md"} <= {p.name for p in new}
    for name in old:
        assert old[name].read_bytes() == new[name].read_bytes(), name
    main.reveal_output.assert_called_once_with(root)


def test_two_sessions_and_reexport_keep_outputs_separate(studio, tmp_path):
    main, window = studio
    for name in ("run.one", "run.two"):
        window.session.directory = str(tmp_path / name)
        pipeline = golden_pipeline()
        pipeline.source_directory = Path(window.session.directory)
        dialog = start_export(main, window, pipeline)
        assert dialog.folder_edit.text() == str(tmp_path / name)
        dialog.stem_edit.text = lambda: "same"
        accept(main, dialog)
        if name == "run.one":
            original = {p.relative_to(tmp_path / name): p.read_bytes()
                        for p in (tmp_path / name).rglob("*") if p.is_file()}
    assert original == {p.relative_to(tmp_path / "run.one"): p.read_bytes()
                        for p in (tmp_path / "run.one").rglob("*") if p.is_file()}
    (tmp_path / "run.two" / "same.md").write_text("old export")
    (tmp_path / "run.two" / "keep.txt").write_text("unrelated")
    dialog = start_export(main, window, pipeline)
    dialog.stem_edit.text = lambda: "same"
    accept(main, dialog)
    assert (tmp_path / "run.two" / "same.md").read_text() != "old export"
    assert (tmp_path / "run.two" / "keep.txt").read_text() == "unrelated"
    assert window.settings.value("publication_export_folder") == str(tmp_path / "exports")


@pytest.mark.parametrize("audit", [False, True])
def test_shared_folder_redirect_reports_and_reveals_actual_destination(studio, tmp_path, audit):
    main, window = studio
    for name in ("one.csv", "two.csv"):
        source = tmp_path / name
        source.touch()
        window.session.directory = str(source)
        pipeline = golden_pipeline()
        pipeline.source_directory = source
        dialog = start_export(main, window, pipeline)
        assert dialog.folder_edit.text() == str(tmp_path)
        dialog.stem_edit.text = lambda: "same"
        dialog.selected_formats = lambda: ("md",)
        dialog.audit_check.isChecked = lambda: audit
        accept(main, dialog)
        if name == "one.csv":
            original = (tmp_path / "same.md").read_bytes()
            assert "subfolder" not in window.statusBar().showMessage.call_args.args[0]
    assert (tmp_path / "same.md").read_bytes() == original
    assert (tmp_path / "two" / "same.md").is_file()
    message = window.statusBar().showMessage.call_args.args[0]
    assert str(tmp_path / "two") in message and "subfolder" in message
    assert "belongs to another session" in message
    main.reveal_output.assert_called_with(tmp_path / "two")


def test_studio_folder_edits_are_remembered_for_only_that_source(studio, tmp_path):
    main, window = studio
    first = window.session.directory
    chosen = tmp_path / "custom"
    pipeline = golden_pipeline()
    pipeline.source_directory = Path(first)
    dialog = start_export(main, window, pipeline)
    dialog.folder_edit.text = lambda: str(chosen)
    dialog.selected_formats = lambda: ("md",)
    dialog.audit_check.isChecked = lambda: False
    accept(main, dialog)
    assert start_export(main, window, pipeline).folder_edit.text() == str(chosen)
    window.session.directory = str(tmp_path / "other")
    assert start_export(main, window, pipeline).folder_edit.text() == str(tmp_path / "other")
    assert window.settings.value("publication_export_folder") == str(tmp_path / "exports")
    window.session.directory = first
    dialog = start_export(main, window, pipeline)
    dialog.folder_edit.text = lambda: str(tmp_path / "cancelled")
    dialog.finished.callback(main.QtWidgets.QDialog.DialogCode.Rejected)
    assert start_export(main, window, pipeline).folder_edit.text() == str(chosen)


def test_studio_project_fallback_is_not_saved_as_a_folder_edit(studio, tmp_path):
    main, window = studio
    window.project_path = tmp_path / "project" / "saved.upbr"
    window.project_path.parent.mkdir()
    pipeline = golden_pipeline()
    pipeline.source_directory = Path(window.session.directory)
    dialog = start_export(main, window, pipeline)
    assert dialog.folder_edit.text() == str(window.project_path.parent)
    dialog.selected_formats = lambda: ("md",)
    dialog.audit_check.isChecked = lambda: False
    accept(main, dialog)
    assert (window.project_path.parent / "run_results_table.md").exists()
    Path(window.session.directory).mkdir()
    assert start_export(main, window, pipeline).folder_edit.text() == window.session.directory


def test_bundle_raw_inputs_use_recorded_session_key(studio, tmp_path):
    main, window = studio
    parent = tmp_path / "shared"
    session_export_directory(parent, tmp_path / "other", settings=window.settings)
    for name in ("session_A", "session_B"):
        pipeline = golden_pipeline()
        pipeline.origin = {"session_key": name}
        window.session.directory = str(tmp_path / name / "raw")
        pipeline.source_directory = Path(window.session.directory)
        dialog = start_export(main, window, pipeline)
        dialog.folder_edit.text = lambda: str(parent)
        accept(main, dialog)
        assert (parent / name / "reduction_manifest.json").is_file()
    assert not (parent / "raw").exists()


def test_cancel_failure_and_empty_export_do_not_reveal(studio, monkeypatch):
    main, window = studio
    pipeline = golden_pipeline()
    dialog = start_export(main, window, pipeline)
    dialog.finished.callback(main.QtWidgets.QDialog.DialogCode.Rejected)
    main.reveal_output.assert_not_called()
    monkeypatch.setattr(main, "export_reduction_bundle", Mock(side_effect=OSError("disk full")))
    with pytest.raises(OSError, match="disk full"):
        accept(main, dialog)
    main.reveal_output.assert_not_called()
    monkeypatch.setattr(main, "export_reduction_bundle", lambda *a, **k:
        SimpleNamespace(files=(), directory="unused", warnings=()))
    accept(main, dialog)
    main.reveal_output.assert_not_called()


def test_notebook_reveals_only_after_success(studio, monkeypatch, tmp_path):
    main, window = studio
    window.session.pipeline = golden_pipeline()
    target = tmp_path / "chosen notebook.ipynb"
    monkeypatch.setattr(main.QtWidgets.QFileDialog, "getSaveFileName", lambda *a: (str(target), ""))
    main.MainWindow.choose_notebook_export(window)
    assert target.is_file()
    main.reveal_output.assert_called_once_with(target)
    main.reveal_output.reset_mock()
    window._handle_action_error = Mock()
    monkeypatch.setattr(main, "write_reproducibility_notebook", Mock(side_effect=OSError("disk full")))
    main.MainWindow.choose_notebook_export(window)
    main.reveal_output.assert_not_called()
    window._handle_action_error.assert_called_once()
    monkeypatch.setattr(main.QtWidgets.QFileDialog, "getSaveFileName", lambda *a: ("", ""))
    main.MainWindow.choose_notebook_export(window)
    main.reveal_output.assert_not_called()
