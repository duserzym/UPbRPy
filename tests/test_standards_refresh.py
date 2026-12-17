"""Offline exact comparisons and transactional reference-library adoption."""
from dataclasses import replace
import hashlib
import io
import json
from pathlib import Path
import shutil
import time
from types import SimpleNamespace
import zipfile

import numpy as np
import pandas as pd
import pytest
from PySide6 import QtCore, QtWidgets

from GUI import standards_refresh as refresh, standards_updates as fetch
from GUI.standards_refresh import LibraryStore, NeedsNewerStudio
from UPbRPy.standards import build_standard_archive, load_standard_measurements

def pump_standards(app, condition):
    deadline = time.monotonic() + 120
    while not condition() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)  # allow the Python comparison/validation worker to run
    assert condition()


BASE = Path(__file__).parents[1] / "UPbRPy/reference_materials"


@pytest.fixture
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def libraries(tmp_path, monkeypatch):
    monkeypatch.setenv("UPBRPY_LAB_STANDARDS", "none")
    old, new = tmp_path / "old", tmp_path / "new"
    shutil.copytree(BASE, old); shutil.copytree(BASE, new)
    summary = Path(__file__).parents[1] / 'tests/fixtures/standards-change-summary.md'
    for root in (old, new):
        shutil.copyfile(summary, root / refresh.SUMMARY_FILE)
        rehash(root)
    meta = old / "UPSTREAM.toml"
    meta.write_text(meta.read_text().replace("b" * 40, "a" * 40))
    return old, new


def change(path, old, new, file="zircon/FC1.toml"):
    target = path / file
    text = target.read_text()
    assert old in text
    target.write_text(text.replace(old, new, 1))


def rehash(root):
    files = [p for p in root.rglob("*") if p.is_file() and p.name != "UPSTREAM.toml"]
    contents = {p.relative_to(root).as_posix(): p.read_bytes() for p in files}
    metadata = ['repository = "https://github.com/duserzym/upb-standards"', 'commit_date = "2026-12-05T21:11:54-06:00"', 'commit = "' + 'b' * 40 + '"', 'files = ' + json.dumps(sorted(contents)), '[sha256]']
    metadata += [json.dumps(n) + ' = ' + json.dumps(hashlib.sha256(data).hexdigest()) for n, data in sorted(contents.items())]
    (root / "UPSTREAM.toml").write_text("\n".join(metadata))


def test_exact_diff_values_uncertainties_derived_and_documentation(libraries):
    old, new = libraries
    change(new, '0.1852894162586702', '0.1854')
    change(new, '2.9057328949201066e-05', '0.000031')
    diff = refresh.compare_libraries(old, new)
    c = next(c for c in diff.changes if c.standard == 'FC1' and c.quantity == '206Pb/238U*')
    assert c.calibration and not c.derived
    assert c.before['value'] == pytest.approx(0.1852894162586702, rel=1e-12, abs=0) and c.after['value'] == 0.1854
    assert c.before['uncertainty'] == pytest.approx(0.000029057328949201066, rel=1e-12, abs=0) and c.after['uncertainty'] == 0.000031
    derived = next(c for c in diff.changes if c.standard == 'FC1' and c.quantity == '238U/206Pb*')
    assert derived.derived and derived.calibration
    assert derived.after['value'] == pytest.approx(1 / 0.1854, rel=1e-12, abs=0)
    change(new, 'Swanson-Hysell', 'Revised citation', file='sources.toml')
    diff = refresh.compare_libraries(old, new)
    assert any(c.quantity == 'sources' and not c.calibration for c in diff.changes)
    assert diff.calibration_standards == {'FC1'}


def test_documentation_does_not_change_targets(libraries):
    old, new = libraries
    change(new, 'MR-HFO synthetic', 'Documented MR-HFO synthetic', 'hematite/HFO.toml')
    diff = refresh.compare_libraries(old, new)
    assert not diff.calibration_standards
    assert [c.quantity for c in diff.changes] == ['description']


def test_add_remove_and_unavailable_targets(libraries):
    old, new = libraries
    file = new / 'hematite/HFO.toml'
    file.write_text(file.read_text().replace('"MR-HFO"', '"NEW-HFO"'))
    diff = refresh.compare_libraries(old, new)
    assert diff.added == ('NEW-HFO',) and diff.removed == ('MR-HFO',)
    change(new, 'unavailable_ratios = ["208Pb/232Th*"]', '', 'apatite/MAD.toml')
    diff = refresh.compare_libraries(old, new)
    assert any(c.quantity == '208Pb/232Th*' and c.calibration for c in diff.changes)


def test_summary_schema_and_stable_ids(libraries):
    old, new = libraries
    summary = refresh.read_summary(new)
    assert len(summary['entries']) == 7
    assert summary['minimum_studio'] == '0.1.15'
    assert len([e for e in summary['entries'] if e['importance'] == 'critical']) == 5
    assert not refresh.compare_libraries(old, new).reasons
    (old / refresh.SUMMARY_FILE).unlink()
    # Identical target bytes must not resurrect historical critical notices.
    assert not refresh.compare_libraries(old, new).reasons
    text = (new / refresh.SUMMARY_FILE).read_text()
    (new / refresh.SUMMARY_FILE).write_text(text.replace('"critical"', '"urgent"', 1))
    with pytest.raises(ValueError, match='Invalid'):
        refresh.read_summary(new)


@pytest.mark.parametrize('fault', ['schema', 'version', 'minimum'])
def test_forward_compatibility_message(libraries, fault):
    old, new = libraries
    if fault == 'schema':
        change(new, 'material = "zircon"', 'material = "zircon"\nfuture_field = true')
    elif fault == 'version':
        change(new, 'format_version = 2', 'format_version = 3', 'library.toml')
    else:
        change(new, '"minimum_studio": "0.1.15"', '"minimum_studio": "0.2.0"', refresh.SUMMARY_FILE)
    with pytest.raises(NeedsNewerStudio, match='Update Studio first') as caught:
        refresh.validate_library(new, '0.1.15')
    if fault == 'minimum':
        assert 'Studio 0.2.0 or newer' in str(caught.value)


@pytest.mark.parametrize('fault', ['semantic', 'checksum', 'partial_write', 'overlay'])
def test_validation_before_activation_preserves_selection(libraries, tmp_path, monkeypatch, fault):
    old, new = libraries
    store = LibraryStore(tmp_path / 'managed')
    original = build_standard_archive(load_standard_measurements(old))
    if fault == 'semantic':
        change(new, '0.1852894162586702', '-1')
        rehash(new)
    elif fault == 'checksum':
        change(new, '0.1852894162586702', '0.3')
    elif fault == 'partial_write':
        monkeypatch.setattr(refresh.os, 'replace', lambda *args: (_ for _ in ()).throw(OSError('disk full')))
    else:
        monkeypatch.setenv('UPBRPY_LAB_STANDARDS', str(tmp_path / 'broken-overlay'))
    with pytest.raises((ValueError, OSError)):
        store.activate(new, old, version='0.1.15')
    assert not store.state() and not (store.root / 'selection.json').exists()
    pd.testing.assert_frame_equal(original, build_standard_archive(load_standard_measurements(old, overlay=None)), check_exact=True)


def test_adoption_immutable_copy_and_one_click_rollback(libraries, tmp_path):
    old, new = libraries
    change(new, '0.1852894162586702', '0.1854'); rehash(new)
    store = LibraryStore(tmp_path / 'managed')
    path, archive = store.activate(new, old, version='0.1.15')
    assert store.selected() == str(path)
    assert archive.loc['FC1', '206Pb/238U*'] == 0.1854
    change(new, '0.1854', '0.2')  # the staged download is no longer authoritative
    change(old, '0.1852894162586702', '0.4')  # rollback does not depend on editable source
    path2, previous = store.rollback(version='0.1.15')
    assert store.selected() == str(path2)
    assert previous.loc['FC1', '206Pb/238U*'] == pytest.approx(0.1852894162586702, rel=1e-12, abs=0)
    np.testing.assert_array_equal(archive.drop(index='FC1').select_dtypes('number'), previous.drop(index='FC1').select_dtypes('number'))


def test_custom_path_requires_explicit_choice_and_is_preserved(libraries, tmp_path):
    old, new = libraries
    store = LibraryStore(tmp_path / 'managed')
    with pytest.raises(ValueError, match='custom library'):
        store.activate(new, old, version='0.1.15', custom_path=str(old))
    before = (old / 'library.toml').read_bytes()
    path, _ = store.activate(new, old, version='0.1.15', custom_path=str(old), allow_custom=True)
    assert store.selected(str(old)) == str(path)
    assert store.selected('/different/custom/library.toml') == '/different/custom/library.toml'
    assert (old / 'library.toml').read_bytes() == before
    store.use_custom()
    assert store.selected(str(old)) == str(old)


def test_overlay_preserved_on_update_and_rollback(libraries, tmp_path, monkeypatch):
    from test_lab_overlay import library
    old, new = libraries
    overlay = library(tmp_path / 'lab')
    monkeypatch.setenv('UPBRPY_LAB_STANDARDS', str(overlay))
    before = {p: p.read_bytes() for p in overlay.rglob('*') if p.is_file()}
    store = LibraryStore(tmp_path / 'managed')
    _, archive = store.activate(new, old, version='0.1.15')
    assert archive.loc['LABX', '206Pb/238U*'] == 0.0123
    _, previous = store.rollback(version='0.1.15')
    assert previous.loc['LABX', '206Pb/238U*'] == 0.0123
    assert before == {p: p.read_bytes() for p in before}


def test_throttling_and_pending_survives_failure(app, tmp_path):
    from GUI.updater import Updater
    settings = QtCore.QSettings(str(tmp_path / 'prefs.ini'), QtCore.QSettings.Format.IniFormat)
    updater = Updater(settings=settings)
    try:
        assert updater.standards_due(now=100000)
        settings.setValue('standards/last_attempt', 100000)
        assert not updater.standards_due(now=100001)
        assert updater.standards_due(now=121600)
        updater.set_auto_standards(False)
        assert not updater.standards_due(now=200000)
        updater.standards = fetch.StandardsCheck('pending', True, snapshot_path='download', revision='b'*40)
        updater._standards_result(fetch.StandardsCheck('offline', details='network unavailable'))
        assert updater.standards.snapshot_path == 'download' and updater.standards.warning
    finally:
        updater.shutdown()


def test_fetch_uses_two_requests_then_reuses_snapshot(libraries, tmp_path, monkeypatch):
    old, new = libraries
    change(new, '0.1852894162586702', '0.1854'); rehash(new)
    commit = 'b'*40
    transport = io.BytesIO()
    with zipfile.ZipFile(transport, 'w') as archive:
        for p in new.rglob('*'):
            if p.is_file() and p.name != 'UPSTREAM.toml':
                archive.writestr(f'upb-standards-{commit}/{p.relative_to(new).as_posix()}', p.read_bytes())
    atom = f'<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>commit/{commit}</id><updated>2026-12-05</updated></entry></feed>'.encode()
    calls = []
    def read(url, **kwargs):
        calls.append(url)
        return (atom if url.endswith('.atom') else transport.getvalue()), {}
    monkeypatch.setattr(fetch, '_read_url', read)
    result = fetch.check_refresh(old, tmp_path / 'download', '0.1.15')
    assert result.warning and result.difference is not None
    assert len(calls) == 2
    result2 = fetch.check_refresh(old, tmp_path / 'download', '0.1.15')
    assert result2.revision == commit and len(calls) == 3  # feed only, no ZIP
    monkeypatch.setattr(fetch, '_read_url', lambda *a, **kw: (_ for _ in ()).throw(TimeoutError()))
    assert not fetch.check_refresh(old, tmp_path / 'offline', '0.1.15').snapshot_path


def test_affected_sessions_use_recorded_targets_aliases_and_digest(libraries):
    old, new = libraries
    archive = build_standard_archive(load_standard_measurements(old))
    updated = archive.copy(deep=True)
    updated.loc['FC1', '206Pb/238U*'] = 0.3
    config = SimpleNamespace(primary_68_standard='FC-1')
    pipeline = SimpleNamespace(standard_archive=archive, config=config,
        reference_library_identity=lambda: archive.attrs['reference_library'])
    session = SimpleNamespace(pipeline=pipeline, secondary_standards=('91500',))
    difference = refresh.compare_libraries(old, new)
    assert refresh.affected_standards(session, difference, updated) == ('FC-1',)
    assert not refresh.affected_standards(session, difference, archive)


def test_popup_badge_and_later_offscreen(app, libraries, tmp_path):
    from GUI.standards_notice import StandardsNotice, summary_html
    from GUI.update_widgets import CheckUpdatesButton
    from GUI.updater import Updater
    old, new = libraries
    change(new, '0.1852894162586702', '0.1854')
    check = fetch.StandardsCheck('available', True, snapshot_path=str(new), revision='b'*40,
        difference=refresh.compare_libraries(old, new))
    settings = QtCore.QSettings(str(tmp_path / 'prefs.ini'), QtCore.QSettings.Format.IniFormat)
    updater = Updater(settings=settings)
    updater.standards = check
    notice = StandardsNotice(check, {'FC1': 'primary'}, None)
    button = CheckUpdatesButton(updater)
    try:
        notice.show(); button.show(); app.processEvents()
        assert notice.width() <= 1280 and notice.height() <= 800
        assert notice.update_button.text() == 'Update standards' and notice.update_button.isDefault()
        assert 'primary · open session' in notice.browser.toPlainText()
        assert '0.185289 ± 0.000029' in notice.browser.toPlainText()
        assert '0.1852894162586702' in notice.browsers[2].toPlainText()
        assert button.property('badge')
        notice.later.click(); app.processEvents()
        assert not notice.isVisible() and button.property('badge')
        updater.stateChanged.emit(updater.state)
        assert button.property('badge')
        assert '&lt;script&gt;' in summary_html(replace(check.difference, reasons=({'importance':'critical', 'title':'<script>', 'why':'<script>', 'date':'2026-12-05','id':'x','standards':['FC1']},)))
    finally:
        notice.close(); button.close(); updater.shutdown()


def test_real_controller_adopts_without_mutating_loaded_pipeline(app, libraries, tmp_path, monkeypatch):
    from GUI import services, standards_notice
    from GUI.main_window import MainWindow
    from GUI.updater import Updater
    from GUI.workflows import get_workflow_preset
    from GUI.stage_process import StageTask
    from UPbRPy.export_table import ExportSettings
    old, new = libraries
    change(new, '0.1852894162586702', '0.1854'); rehash(new)
    original_archive, original_path = services.current_standard_archive(), services.current_standard_archive_path()
    settings = QtCore.QSettings(str(tmp_path / 'prefs.ini'), QtCore.QSettings.Format.IniFormat)
    updater = Updater(preview='idle', settings=settings, version='0.1.15')
    window = MainWindow(updater=updater)
    controller = window.standards_controller
    controller.store = LibraryStore(tmp_path / 'managed')
    window.settings.remove('reference_library_path')
    try:
        rich = Path(__file__).parent / 'fixtures/qtegra/Zircon_demo/Zircon_demo_Rich.csv'
        window.session = services.load_session(str(rich), preset=get_workflow_preset('zircon'))
        window.session.primary_68_standard = 'FC1'
        pipeline = services.ensure_shared_pipeline(window.session, window.workflow_preset)
        pipeline_archive = pipeline.base_standard_archive
        result = pd.DataFrame({'unchanged': [1.2345678901234567]})
        window.session.reduction_cache['previous_result'] = result
        updater.standards = fetch.StandardsCheck('pending', True, snapshot_path=str(new), revision='b'*40,
            difference=refresh.compare_libraries(old, new))
        controller.adopt()
        pump_standards(app, lambda: controller.job is None)
        assert controller._review_prompt is not None
        assert 'FC1' in controller._review_prompt.body.toPlainText()
        assert 'recorded library ' in controller._review_prompt.body.toPlainText()
        assert services.current_standard_archive().loc['FC1', '206Pb/238U*'] == 0.1854
        assert pipeline.base_standard_archive is pipeline_archive
        assert window.session.reduction_cache['previous_result'] is result
        services.ensure_shared_pipeline(window.session, window.workflow_preset)
        assert pipeline.base_standard_archive is pipeline_archive
        task = StageTask()
        task.prepare(window.session, 'zircon', ExportSettings(), 'ratios')
        assert task._references['archive'] is pipeline_archive
        task._release_snapshot()
        assert 'recompute' in controller._review_prompt.action.text().lower()
    finally:
        for dialog in (controller.dialog, controller.message):
            if dialog:
                dialog.close()
        window.has_unsaved_changes = lambda: False
        window.close(); updater.shutdown()
        services.activate_validated_standard_archive(original_path, original_archive)


def test_once_per_revision_and_next_launch_pending(app, libraries, tmp_path):
    from GUI.updater import Updater
    old, new = libraries
    change(new, '0.1852894162586702', '0.1854'); rehash(new)
    settings = QtCore.QSettings(str(tmp_path / 'prefs.ini'), QtCore.QSettings.Format.IniFormat)
    updater = Updater(settings=settings, version='0.1.15')
    events = []
    updater.standardsNotice.connect(lambda: events.append(True))
    result = fetch.StandardsCheck('pending', True, snapshot_path=str(new), revision='b'*40)
    updater._standards_result(result); updater._standards_result(result)
    assert events == [True]
    updater._standards_result(replace(result, revision='c'*40))
    assert events == [True, True]
    updater.shutdown()
    next_launch = Updater(settings=settings, version='0.1.15')
    again = []
    next_launch.standardsNotice.connect(lambda: again.append(True))
    try:
        pump_standards(app, lambda: bool(again) and not next_launch.standards_checking)
        assert len(again) == 1
        assert next_launch.standards.snapshot_path == str(new)
    finally:
        next_launch.shutdown()


def test_stored_to_derived_target_shows_actual_new_target(libraries):
    old, new = libraries
    file = new / 'zircon/FC1.toml'
    file.write_text('\n'.join(line for line in file.read_text().splitlines() if not line.startswith('"207Pb/206Pb*" =')) + '\n')
    difference = refresh.compare_libraries(old, new)
    effective = next(c for c in difference.changes if c.quantity == '207Pb/206Pb*' and c.derived)
    assert effective.before['value'] == pytest.approx(0.07611928246989288, rel=1e-12, abs=0)
    assert effective.after['value'] == build_standard_archive(load_standard_measurements(new)).loc['FC1', '207Pb/206Pb*']


def test_rollback_checksums_and_custom_selection_survive_restart(libraries, tmp_path):
    old, new = libraries
    store = LibraryStore(tmp_path / 'managed')
    path, _ = store.activate(new, old, version='0.1.15', custom_path=str(old), allow_custom=True)
    change(old, '0.1852894162586702', '0.2')  # live file edits must be used
    previous, archive = store.rollback(version='0.1.15')
    assert previous == old
    assert archive.loc['FC1', '206Pb/238U*'] == 0.2
    assert LibraryStore(store.root).selected(str(old)) == str(old)


def test_corrupt_cached_snapshot_can_be_downloaded_again(libraries, tmp_path, monkeypatch):
    from test_tls_standards import install_http, snapshot_zip
    old, new = libraries
    calls = install_http(monkeypatch, snapshot_zip())
    monkeypatch.setattr(fetch, '_app_data_snapshots', lambda: tmp_path / 'fallback')
    first = fetch.check_refresh(old, tmp_path / 'cache', '0.1.15')
    damaged = Path(first.snapshot_path)
    change(damaged, '0.1852894162586702', '0.3')
    second = fetch.check_refresh(old, tmp_path / 'cache', '0.1.15')
    assert len(calls) == 4 and second.snapshot_path != first.snapshot_path
    assert '0.3' in (damaged / 'zircon/FC1.toml').read_text()
    third = fetch.check_refresh(old, tmp_path / 'cache', '0.1.15')
    assert third.snapshot_path == second.snapshot_path and len(calls) == 5


def test_restore_keeps_managed_default_and_recorded_project_archive(libraries, tmp_path, monkeypatch):
    from GUI import services, restore_process
    from GUI.workflows import get_workflow_preset
    from UPbRPy.project import write_reduction_project
    import pickle
    old, new = libraries
    monkeypatch.setattr(refresh, 'managed_selection_active', lambda: True)
    original, original_path = services.current_standard_archive(), services.current_standard_archive_path()
    try:
        services.load_standard_archive_from_path(str(old))
        rich = Path(__file__).parent / 'fixtures/qtegra/Zircon_demo/Zircon_demo_Rich.csv'
        preset = get_workflow_preset('zircon')
        session = services.load_session(str(rich), preset=preset)
        pipeline = services.ensure_shared_pipeline(session, preset)
        project = write_reduction_project(pipeline, tmp_path / 'old.upbr')
        services.load_standard_archive_from_path(str(new))
        active = services.current_standard_archive()
        restored = services.restore_session_from_project(project)
        assert services.current_standard_archive() is active
        assert restored.session.pipeline.reference_library_path == old
        assert restored.session.pipeline._standards_refresh_pinned
        payload = pickle.dumps(restored)
        restored2 = restore_process._finish_payload(payload)
        assert services.current_standard_archive() is active
        assert restored2.session.pipeline._standards_refresh_pinned
        assert restored2.session.pipeline.base_standard_archive.attrs['reference_library']['revision'] == 'a'*40
    finally:
        services.activate_validated_standard_archive(original_path, original)
