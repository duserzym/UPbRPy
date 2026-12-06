"""Workflow artwork, state tinting and missing-package fallbacks offscreen."""

import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
from PySide6 import QtCore, QtGui, QtWidgets

from GUI import icon
from GUI.theme import build_application


STAGES = (
    "import", "selection", "baseline", "normalization", "concentration",
    "ratios", "downhole", "session", "finalize", "depth_profile", "submit",
)
COLORS = dict(accent="#c43d72", muted="#657b91", success="#258b46")


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or build_application([], "light")


def pixels(image):
    return [image.pixelColor(x, y) for y in range(image.height()) for x in range(image.width())]


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("state", ["ready", "current", "complete", "locked"])
def test_stage_svg_size_tint_and_modes(app, stage, state):
    artwork = icon.build_workflow_stage_icon(stage, state=state, **COLORS)
    expected = QtGui.QColor(COLORS["success" if state == "complete" else "muted" if state == "locked" else "accent"])
    for size in (20, 24):
        for ratio in (1, 2):
            for mode in QtGui.QIcon.Mode:
                pixmap = artwork.pixmap(QtCore.QSize(size, size), ratio, mode)
                assert not pixmap.isNull()
                assert pixmap.size() == QtCore.QSize(size * ratio, size * ratio)
                assert pixmap.devicePixelRatio() == ratio
                image = pixmap.toImage()
                opaque = [c for c in pixels(image) if c.alpha() >= 200]
                assert opaque, (stage, state, size, ratio, mode)
                for color in opaque:
                    # Overlapping translucent strokes accumulate 8-bit
                    # premultiplication rounding in Qt's rasterizer.
                    assert max(abs(a-b) for a, b in zip(color.getRgb()[:3], expected.getRgb()[:3])) <= 3
                # No rounded tile: the SVG's 2 px outer padding stays clear.
                assert all(image.pixelColor(x, y).alpha() == 0
                           for x, y in ((0, 0), (size*ratio//2, 0), (0, size*ratio//2)))


def test_svg_opacity_is_preserved(app, tmp_path, monkeypatch):
    (tmp_path / "baseline.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
        '<path d="M2 6H22" stroke="currentColor" stroke-width="2" stroke-opacity="0.4"/>'
        '<circle cx="12" cy="18" r="3" fill="currentColor" fill-opacity="0.25"/>'
        '</svg>'
    )
    monkeypatch.setattr(icon, "WORKFLOW_ICON_DIR", tmp_path)
    image = icon.build_workflow_stage_icon("baseline", size=24, **COLORS).pixmap(QtCore.QSize(24, 24), 1).toImage()
    assert image.pixelColor(12, 6).alpha() == pytest.approx(102, abs=1)
    assert image.pixelColor(12, 18).alpha() == pytest.approx(64, abs=1)


@pytest.mark.parametrize("broken", ["missing", "invalid", "unreadable"])
def test_broken_asset_uses_old_drawing(app, tmp_path, monkeypatch, broken):
    normal = icon.build_workflow_stage_icon("baseline").pixmap(28, 28).toImage()
    if broken == "invalid":
        (tmp_path / "baseline.svg").write_bytes(b"not an SVG")
    elif broken == "unreadable":
        (tmp_path / "baseline.svg").mkdir()
    monkeypatch.setattr(icon, "WORKFLOW_ICON_DIR", tmp_path)
    fallback = icon.build_workflow_stage_icon("baseline").pixmap(28, 28).toImage()
    assert any(c.alpha() for c in pixels(fallback))
    assert fallback != normal
    assert fallback != icon.build_workflow_stage_icon("import").pixmap(28, 28).toImage()


def test_submit_is_distinct_and_legacy_options_still_render(app):
    render = lambda stage, **kw: icon.build_workflow_stage_icon(stage, **kw).pixmap(24, 24).toImage()
    assert render("submit") != render("finalize")
    assert render("export") == render("finalize")
    for stage in ("spot_means", "unknown"):
        assert any(c.alpha() for c in pixels(render(stage)))
    for size in (8, 16, 32, 55):
        for ratio in (1, 2):
            requested = max(16, size)
            pixmap = icon.build_workflow_stage_icon("session", size=size).pixmap(QtCore.QSize(requested, requested), ratio)
            assert pixmap.size() == QtCore.QSize(requested*ratio, requested*ratio)
    assert render("baseline", state="attention") == render("baseline", state="ready")


def test_rail_stage_submit_lock_and_attention_glyphs(app, monkeypatch):
    from GUI import database, main_window
    from GUI.workflows import get_workflow_preset
    from UPbRPy.pipeline import PipelineStage

    monkeypatch.setattr(database, "database_availability", lambda: (True, ""))
    preset = get_workflow_preset("zircon")
    rail = QtWidgets.QListWidget()
    for stage in preset.stage_sequence:
        rail.addItem(stage.value)
    rail.addItem("Submit")
    rail.setCurrentRow(2)
    completed = set(preset.stage_sequence[:2])
    owner = SimpleNamespace(
        session=SimpleNamespace(loaded=True, pipeline=SimpleNamespace(
            cache=SimpleNamespace(stages=lambda: completed), notices=[],
        )),
        workflow_preset=preset, workflow_step_list=rail, pending_region_updates={},
        _workflow_icons={}, _sync_step_navigation=lambda rows: None,
        style=rail.style,
    )
    owner._workflow_stage_icon = lambda stage, **kw: main_window.MainWindow._workflow_stage_icon(owner, stage, **kw)
    sync = lambda: main_window.MainWindow._sync_workflow_step_locks(owner)
    try:
        sync()
        assert {key[0] for key in owner._workflow_icons} == {s.value for s in preset.stage_sequence} | {"submit"}
        assert any(dict(key[1])["state"] == "current" for key in owner._workflow_icons)
        assert any(dict(key[1])["state"] == "complete" for key in owner._workflow_icons)
        assert any(dict(key[1])["state"] == "locked" for key in owner._workflow_icons)
        submit = rail.item(rail.count()-1)
        ready = submit.icon().pixmap(24, 24).toImage()
        owner.session.loaded = False
        sync()
        assert not submit.flags() & QtCore.Qt.ItemFlag.ItemIsEnabled
        assert submit.icon().pixmap(24, 24).toImage() != ready
        # Attention continues to use the warning badge in both rail layouts.
        owner._issue_stage = PipelineStage.BASELINE.value
        owner.issue_banner = SimpleNamespace(message=SimpleNamespace(text=lambda: "Check baseline"))
        sync()
        warning = rail.style().standardIcon(QtWidgets.QStyle.StandardPixmap.SP_MessageBoxWarning)
        assert rail.item(2).icon().pixmap(24, 24).toImage() == warning.pixmap(24, 24).toImage()
    finally:
        rail.deleteLater()
