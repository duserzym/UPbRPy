"""Laser card selection and isolated Studio preference persistence."""

from types import SimpleNamespace

from PySide6 import QtCore, QtWidgets
import pytest

from GUI.export_dialog import (
    ExportResultsDialog, LASER_PREFERENCE_KEY, laser_export_defaults,
    remember_laser_export_choice,
)
from UPbRPy.export_table import ExportSettings, build_export_table, matching_column_preset
from test_export_dialog import app
from test_export_table import synthetic_pipeline
from test_laser_exports import laser_pipeline
from UPbRPy.laser_exports import STAGE_COLUMNS


@pytest.fixture
def dialogs(app):
    opened = []
    def create(pipeline=None, settings=None):
        dialog = ExportResultsDialog(build_export_table(pipeline or laser_pipeline(), settings))
        opened.append(dialog)
        return dialog
    yield create
    for dialog in opened:
        dialog.close()
        dialog.deleteLater()
    app.processEvents()


def test_laser_card_chips_source_master_and_presets(app, dialogs):
    dialog = dialogs()
    card = dialog.group_items["Laser metadata"]
    assert dialog.sections["core"][2][:3] == ["Analysis", "Laser metadata", "Composition"]
    assert all(chip.isChecked() == (key not in STAGE_COLUMNS)
        for key, chip in dialog.column_items.items() if chip in card.chips)
    assert card.count_label.text() == f"{len(card.chips) - 3}/{len(card.chips)}"
    assert card.checkbox.checkState() == QtCore.Qt.CheckState.PartiallyChecked
    assert dialog.preset_buttons["publication"].isChecked()
    assert not dialog.export_settings().include_stage_coordinates
    assert not set(STAGE_COLUMNS).intersection(dialog.export_settings().excluded_columns)
    assert matching_column_preset(dialog.base_table, dialog.export_settings()) == "publication"
    assert ".lase log tied by spot number" in card.citation_label.text()
    assert "synthetic.lase" in card.citation_label.text()
    assert "a" * 64 in card.toolTip()
    assert card.expand_button is not None
    card.expand_button.click()
    assert not card.body.isHidden()
    card.checkbox.click()
    assert all(chip.isChecked() for chip in card.chips)
    assert dialog.export_settings().include_stage_coordinates
    card.checkbox.click()
    assert not any(chip.isChecked() for chip in card.chips)
    assert not dialog.export_settings().include_stage_coordinates
    card.chips[0].click()
    assert card.checkbox.checkState() == QtCore.Qt.CheckState.PartiallyChecked
    card.checkbox.click()
    assert all(chip.isChecked() for chip in card.chips)
    for name, selected in (("minimal", False), ("publication", True), ("everything", True)):
        dialog.preset_buttons[name].click()
        dialog.refresh_preview()
        assert all(chip.isChecked() == (selected and (key not in STAGE_COLUMNS or name == "everything"))
            for key, chip in dialog.column_items.items() if chip in card.chips)
        assert dialog.export_settings().include_stage_coordinates == (name == "everything")
        assert dialog.preset_buttons[name].isChecked()
        assert ("Laser metadata" in dialog.preview["groups"]) == selected
    assert "Laser metadata" not in dialogs(synthetic_pipeline()).group_items


def test_preference_round_trip_project_override_and_unavailable_fields(app, dialogs, qt_settings_folder):
    preferences = QtCore.QSettings("UPbRPy", "LaserExportTests")
    preferences.clear()
    excluded = ("laser_spot_um", "laser_start")
    settings = ExportSettings(excluded_columns=("notes", *excluded))
    remember_laser_export_choice(settings, preferences)
    preferences.sync()
    reloaded = QtCore.QSettings("UPbRPy", "LaserExportTests")
    assert set(reloaded.value(LASER_PREFERENCE_KEY)) == set(excluded)
    default = laser_export_defaults(ExportSettings(excluded_columns=("Th/U",)), reloaded)
    assert set(default.excluded_columns) == {"Th/U", *excluded}
    dialog = dialogs(settings=default)
    assert not dialog.column_items["laser_spot_um"].isChecked()
    assert "laser_start" in dialog.export_settings().excluded_columns
    assert laser_export_defaults(ExportSettings(), reloaded, project_choice=True) == ExportSettings()
    project = ExportSettings(excluded_columns=("laser_rep_rate_hz",))
    assert laser_export_defaults(project, reloaded) == project
    assert "laser_rep_rate_hz" not in laser_export_defaults(project, reloaded,
        project_choice=False).excluded_columns
    remember_laser_export_choice(ExportSettings(include_stage_coordinates=True,
        excluded_columns=STAGE_COLUMNS[1:]), reloaded)
    assert reloaded.value(LASER_PREFERENCE_KEY) == []
    fresh = laser_export_defaults(ExportSettings(), reloaded)
    assert not fresh.include_stage_coordinates
    assert not set(fresh.excluded_columns).intersection(STAGE_COLUMNS)
    reloaded.setValue(LASER_PREFERENCE_KEY, list(STAGE_COLUMNS))
    assert laser_export_defaults(ExportSettings(), reloaded) == ExportSettings()
    project = ExportSettings(include_stage_coordinates=True, excluded_columns=STAGE_COLUMNS[1:])
    reloaded.setValue(LASER_PREFERENCE_KEY, ["laser_spot_um"])
    assert laser_export_defaults(project, reloaded) == project
    assert laser_export_defaults(project, reloaded, project_choice=True) == project
    restored = dialogs(settings=ExportSettings.from_dict(project.to_dict()))
    assert restored.column_items[STAGE_COLUMNS[0]].isChecked()
    assert not restored.column_items[STAGE_COLUMNS[1]].isChecked()
    remember_laser_export_choice(ExportSettings(), reloaded)
    assert laser_export_defaults(ExportSettings(), reloaded) == ExportSettings()
    reloaded.clear()


def test_studio_accept_remembers_cancel_preserves_and_workspace_marks_choice(app, tmp_path, monkeypatch):
    import GUI.main_window as module
    from GUI.studio_window import StudioWindow
    shell = StudioWindow()
    shell.add_tab()
    window = shell.active_reduction
    pipeline = laser_pipeline()
    pipeline.source_directory = tmp_path / "session"
    window.session.pipeline = pipeline
    window.session.directory = str(tmp_path / "session")
    previous = window.settings.value(LASER_PREFERENCE_KEY)
    previous_folder = window.settings.value("publication_export_folder")
    window.settings.setValue(LASER_PREFERENCE_KEY, ["laser_spot_um"])
    monkeypatch.setattr(window, "_require_loaded", lambda: True)
    monkeypatch.setattr(module, "ensure_shared_pipeline", lambda *args: pipeline)
    monkeypatch.setattr(window, "refresh_view", lambda: None)
    monkeypatch.setattr(window, "run_background", lambda label, work, done: done(work()))
    monkeypatch.setattr(module, "export_reduction_bundle", lambda *args, **kwargs:
        SimpleNamespace(files=(), warnings=(), directory=tmp_path))
    try:
        window.choose_reduction_bundle_export()
        app.processEvents()
        dialog = window._export_dialog
        assert not dialog.column_items["laser_spot_um"].isChecked()
        dialog.column_items["laser_spot_um"].click()
        dialog.reject()
        assert window.settings.value(LASER_PREFERENCE_KEY) == ["laser_spot_um"]
        window.choose_reduction_bundle_export()
        app.processEvents()
        dialog = window._export_dialog
        dialog.column_items["laser_spot_um"].click()
        dialog.folder_edit.setText(str(tmp_path))
        dialog.refresh_preview()
        dialog.accept()
        app.processEvents()
        assert window.settings.value(LASER_PREFERENCE_KEY) == []
        assert window._export_laser_choice_saved
        assert window.project_workspace_state()["export_laser_choice_saved"] is True
        from UPbRPy.project import write_reduction_project, read_reduction_project
        saved = write_reduction_project(pipeline, tmp_path / "choice.upbr",
            workspace=window.project_workspace_state())
        workspace = read_reduction_project(saved)["workspace"]
        assert workspace["export_laser_choice_saved"] is True
        restored = ExportSettings.from_dict(workspace["export_settings"])
        window.settings.setValue(LASER_PREFERENCE_KEY, ["laser_rep_rate_hz"])
        assert laser_export_defaults(restored, window.settings,
            project_choice=workspace["export_laser_choice_saved"]) == restored
        window.choose_reduction_bundle_export()
        app.processEvents()
        assert window._export_dialog.column_items["laser_rep_rate_hz"].isChecked()
        window._export_dialog.reject()
    finally:
        for key, old in ((LASER_PREFERENCE_KEY, previous), ("publication_export_folder", previous_folder)):
            window.settings.remove(key) if old is None else window.settings.setValue(key, old)
        window.has_unsaved_changes = lambda: False
        shell.close()
        shell.deleteLater()
        app.processEvents()
