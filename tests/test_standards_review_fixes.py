"""Regression coverage for the independent standards-notice reviews."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import shutil

import pandas as pd
import pytest
from PySide6 import QtCore, QtGui, QtWidgets

from test_standards_refresh import libraries, app, change, rehash, pump_standards, BASE
from test_lab_overlay import library
from test_tls_standards import install_http, snapshot_zip
from GUI import standards_refresh as refresh, standards_updates as fetch
from GUI.standards_refresh import LibraryStore


def serve(monkeypatch, root, *, payload=None):
    import io, zipfile
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as archive:
        for file in root.rglob('*'):
            if file.is_file() and file.name != 'UPSTREAM.toml':
                archive.writestr('upb-standards-' + 'a'*40 + '/' + file.relative_to(root).as_posix(), file.read_bytes())
    return install_http(monkeypatch, data.getvalue() if payload is None else payload)


def test_revision_and_summary_without_data_never_announce(libraries, tmp_path, monkeypatch, app):
    from GUI.updater import Updater
    old, new = libraries
    (old / refresh.SUMMARY_FILE).unlink()
    (new / 'README.md').write_text('New site and documentation only')
    serve(monkeypatch, new)
    checked = fetch.check_refresh(old, tmp_path / 'download', '0.1.15')
    assert checked.revision and not checked.warning
    assert not checked.difference
    assert not refresh.compare_libraries(old, new).reasons
    updater = Updater(preview='idle', settings=QtCore.QSettings(str(tmp_path/'prefs'), QtCore.QSettings.IniFormat))
    events = []
    updater.standardsNotice.connect(lambda: events.append(True))
    updater._standards_result(checked)
    assert not events and not updater.prefs.value('standards/pending_snapshot')
    updater.shutdown()


@pytest.mark.parametrize('fault', ['role', 'uncertainty', 'mineral', 'field', 'format', 'status'])
def test_schema_failures_through_check_refresh(libraries, tmp_path, monkeypatch, fault):
    old, new = libraries
    if fault == 'role':
        change(new, 'role = "radiogenic_ratio"', 'role = "future_age"')
    elif fault == 'uncertainty':
        change(new, 'uncertainty_type = "2sd"', 'uncertainty_type = "future_uncertainty"')
    elif fault == 'mineral':
        (new / 'monazite').mkdir()
        (new / 'zircon/FC1.toml').rename(new / 'monazite/FC1.toml')
        change(new, 'zircon/FC1.toml', 'monazite/FC1.toml', 'library.toml')
    elif fault == 'field':
        change(new, 'material = "zircon"', 'material = "zircon"\nfuture_field = true')
    elif fault == 'format':
        change(new, 'format_version = 2', 'format_version = 3', 'library.toml')
    else:
        change(new, 'status = "recommended"', 'status = "future_status"')
    serve(monkeypatch, new)
    checked = fetch.check_refresh(old, tmp_path / 'download', '0.1.15')
    assert checked.warning and checked.snapshot_path and checked.revision
    assert 'newer Studio version' in checked.compatibility
    assert '0.1.15' in checked.compatibility


def test_declared_newer_minimum_is_specific(libraries, tmp_path, monkeypatch):
    old, new = libraries
    change(new, '0.1852894162586702', '0.1854')
    change(new, '"minimum_studio": "0.1.15"', '"minimum_studio": "0.2.0"', refresh.SUMMARY_FILE)
    serve(monkeypatch, new)
    checked = fetch.check_refresh(old, tmp_path / 'download', '0.1.15')
    assert 'Studio 0.2.0 or newer' in checked.compatibility


def test_real_overlay_conflict_is_actionable_and_activation_stays_strict(libraries, tmp_path, monkeypatch):
    old, new = libraries
    overlay = library(tmp_path / 'lab', name='LAB-HFO', replaces=('MR-HFO',))
    monkeypatch.setenv('UPBRPY_LAB_STANDARDS', str(overlay))
    refresh.validate_library(old, '0.1.15')
    target=new/'hematite/HFO.toml'
    target.write_text(target.read_text().replace('MR-HFO','NEW-HFO').replace('MR_HFO','NEW_HFO')); rehash(new)
    serve(monkeypatch, new)
    checked = fetch.check_refresh(old, tmp_path / 'download', '0.1.15')
    assert checked.warning and checked.difference and checked.snapshot_path
    assert 'MR-HFO' in checked.validation_error and 'LAB-HFO' in checked.validation_error
    assert str(overlay) in checked.validation_error and 'maintainer' in checked.validation_error
    store = LibraryStore(tmp_path / 'managed')
    with pytest.raises(refresh.OverlayConflict, match='lab overlay'):
        store.activate(checked.snapshot_path, old, version='0.1.15')
    assert not store.state()


@pytest.mark.parametrize('kind', ['aliases', 'material'])
def test_recognition_and_material_are_calibration(libraries, kind):
    old, new = libraries
    if kind == 'aliases':
        change(new, 'aliases = ["FC-1"]', 'aliases = []')
    else:
        change(new, 'material = "zircon"', 'material = "glass"')
    diff = refresh.compare_libraries(old, new)
    assert 'FC1' in diff.calibration_standards
    from UPbRPy.standards import build_standard_archive, load_standard_measurements
    archive = build_standard_archive(load_standard_measurements(old))
    candidate = build_standard_archive(load_standard_measurements(new))
    session = SimpleNamespace(primary_68_standard='FC-1', pipeline=SimpleNamespace(
        config=None, standard_archive=archive, reference_library_identity=lambda: archive.attrs['reference_library']))
    assert refresh.affected_standards(session, diff, candidate) == ('FC-1',)


def test_detector_reimport_keeps_pinned_library(libraries):
    from GUI import services
    from GUI.workflows import get_workflow_preset
    old, new = libraries
    original, original_path = services.current_standard_archive(), services.current_standard_archive_path()
    try:
        services.load_standard_archive_from_path(old)
        rich = Path(__file__).parent / 'fixtures/qtegra/Zircon_demo/Zircon_demo_Rich.csv'
        session = services.load_session(str(rich), preset=get_workflow_preset('zircon'))
        pipeline = services.ensure_shared_pipeline(session, get_workflow_preset('zircon'))
        pipeline._standards_refresh_pinned = True
        archive, identity = pipeline.base_standard_archive, pipeline.reference_library_identity()
        services.load_standard_archive_from_path(new)
        updated = services.reimport_detector_calibration(session, {'mode': 'qtegra'})
        assert updated.pipeline.base_standard_archive is archive
        assert updated.pipeline.reference_library_path == pipeline.reference_library_path
        assert updated.pipeline._standards_refresh_pinned
        assert updated.pipeline.reference_library_identity() == identity
        assert services.session_standard_archive(updated) is updated.pipeline.standard_archive
    finally:
        services.activate_validated_standard_archive(original_path, original)


@pytest.mark.parametrize('bundled_case', ['newer', 'same_revision', 'same_content', 'older', 'ambiguous', 'invalid_date'])
def test_new_bundle_precedence_offline(libraries, tmp_path, bundled_case):
    old, managed = libraries
    change(managed, '0.1852894162586702', '0.1854'); rehash(managed)
    shipped = tmp_path / 'shipped'; shutil.copytree(old, shipped)
    metadata = shipped / 'UPSTREAM.toml'
    text = metadata.read_text()
    if bundled_case == 'newer':
        text = text.replace('2026-12-05T21:11:54-06:00', '2026-12-06T21:11:54-06:00')
    elif bundled_case == 'same_revision':
        text = text.replace('a'*40, 'b'*40)
    elif bundled_case == 'same_content':
        change(shipped, '0.1852894162586702', '0.1854'); rehash(shipped); text = metadata.read_text()
    elif bundled_case == 'older':
        text = text.replace('2026-12-05T21:11:54-06:00', '2026-12-04T21:11:54-06:00')
    elif bundled_case == 'invalid_date':
        text = text.replace('2026-12-05T21:11:54-06:00', 'unknown')
    metadata.write_text(text)
    store = LibraryStore(tmp_path / 'managed')
    path, _ = store.activate(managed, old, version='0.1.15')
    result = store.selected(bundled=shipped)
    if bundled_case in {'newer', 'same_revision', 'same_content'}:
        assert result is None and store.state()['previous'] == str(path)
        assert store.state()['suspended'] and path.is_dir()
    else:
        assert result == str(path)


def test_live_custom_rollback_validates_latest_file(libraries, tmp_path):
    old, new = libraries
    store = LibraryStore(tmp_path / 'managed')
    path, _ = store.activate(new, old, version='0.1.15', custom_path=str(old/'library.toml'), allow_custom=True)
    # Store compares roots too: a chooser may save the manifest, not its folder.
    assert store.state()['previous_custom_path'] == str(old/'library.toml')
    change(old, '0.1852894162586702', '-1')
    with pytest.raises(ValueError, match='positive'):
        store.rollback(version='0.1.15')
    assert store.state()['active'] == str(path)
    change(old, 'value = -1,', 'value = 0.1855,')
    restored, archive = store.rollback(version='0.1.15')
    assert restored == old/'library.toml' and archive.loc['FC1', '206Pb/238U*'] == 0.1855
    assert store.selected(str(restored)) == str(restored)


def test_pending_already_active_is_cleared(libraries, tmp_path, app):
    from GUI.updater import Updater, _RestoreWorker
    old, new = libraries
    prefs = QtCore.QSettings(str(tmp_path/'prefs'), QtCore.QSettings.IniFormat)
    updater = Updater(preview='idle', settings=prefs, version='0.1.15')
    prefs.setValue('standards/pending_snapshot', str(new)); prefs.setValue('standards/pending_revision', 'b'*40)
    events = []; updater.standardsNotice.connect(lambda: events.append(True))
    worker = _RestoreWorker(old, str(new), 'b'*40, updater)
    worker.result.connect(updater._standards_result); worker.run()
    assert not events and not updater.standards.warning
    assert not prefs.value('standards/pending_snapshot')
    updater.shutdown()


def test_actual_scheduled_path_is_automatic_with_timer_tolerance(tmp_path, app, monkeypatch):
    from GUI.updater import Updater
    from GUI import updater as module
    updater = Updater(settings=QtCore.QSettings(str(tmp_path/'prefs'), QtCore.QSettings.IniFormat))
    monkeypatch.setattr(module.time, 'time', lambda: 100000 + 6*3600*0.95)
    updater.prefs.setValue('standards/last_attempt', 100000)
    class Worker(QtCore.QThread):
        result=QtCore.Signal(object)
        def __init__(self, path, checkout, parent):
            super().__init__(parent)
        def run(self):
            self.result.emit(fetch.StandardsCheck('Offline'))
    monkeypatch.setattr(module, '_StandardsWorker', Worker)
    updater._standards_timer.timeout.emit()
    assert updater._standards_job is not None and updater._standards_manual is False
    pump_standards(app, lambda: not updater.standards_checking)
    updater.set_auto_standards(False); updater._standards_timer.timeout.emit()
    assert updater._standards_job is None
    updater.shutdown()


def test_interrupted_publication_and_orphans_cleaned(libraries, tmp_path):
    old, new = libraries
    store = LibraryStore(tmp_path/'managed')
    store.activate(new, old, version='0.1.15')
    before = store.state()
    script = '''import os,sys
from GUI.standards_refresh import LibraryStore
store=LibraryStore(sys.argv[1])
store._write=lambda state: os._exit(71)
store.activate(sys.argv[2], sys.argv[3], version="0.1.15")
'''
    result = subprocess.run([sys.executable, '-c', script, str(store.root), str(new), str(old)], env={**os.environ, 'UPBRPY_LAB_STANDARDS':'none'})
    assert result.returncode == 71
    assert len(list(store.root.glob('library-*'))) > 2
    assert store.state() == before
    LibraryStore(store.root).selected()
    assert len(list(store.root.glob('library-*'))) == 2
    assert not list(store.root.glob('.validate-*'))


def test_concurrent_process_adoptions_preserve_immediate_previous(libraries, tmp_path):
    old, new = libraries
    other = tmp_path/'other'; shutil.copytree(new, other)
    change(new, '0.1852894162586702', '0.1854'); rehash(new)
    change(other, '0.1852894162586702', '0.1855'); rehash(other)
    root = tmp_path/'managed'; ready = tmp_path/'go'
    script = '''import sys,time
from pathlib import Path
from GUI.standards_refresh import LibraryStore
while not Path(sys.argv[4]).exists(): time.sleep(.005)
path,_=LibraryStore(sys.argv[1]).activate(sys.argv[2], sys.argv[3], version="0.1.15")
print(path)
'''
    processes = [subprocess.Popen([sys.executable, '-c', script, str(root), str(source), str(old), str(ready)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env={**os.environ, 'UPBRPY_LAB_STANDARDS':'none'}) for source in (new, other)]
    ready.touch()
    for process in processes:
        output, error = process.communicate(timeout=60)
        assert process.returncode == 0, error
    from UPbRPy.standards import load_standard_measurements, build_standard_archive
    store = LibraryStore(root); state = store.state()
    values = {build_standard_archive(load_standard_measurements(state[key])).loc['FC1','206Pb/238U*'] for key in ('active','previous')}
    assert values == {0.1854, 0.1855} and len(list(root.glob('library-*'))) == 2


def test_corrupt_selection_recovered_before_staging(libraries, tmp_path):
    old, new = libraries
    store = LibraryStore(tmp_path/'managed'); store.root.mkdir()
    (store.root/'selection.json').write_text('{broken')
    store.activate(new, old, version='0.1.15')
    assert len(list(store.root.glob('selection-corrupt-*.json'))) == 1
    assert len(list(store.root.glob('library-*'))) == 2
    assert store.state()['active']


def test_files_are_synced_before_selection_publish(libraries, tmp_path, monkeypatch):
    old, new = libraries
    store = LibraryStore(tmp_path/'managed'); real_write = store._write
    syncs = []; real_sync = refresh.os.fsync
    def sync(fd):
        syncs.append(os.fstat(fd).st_size); return real_sync(fd)
    monkeypatch.setattr(refresh.os, 'fsync', sync)
    def publish(state):
        assert sum(size > 0 for size in syncs) > 20
        return real_write(state)
    monkeypatch.setattr(store, '_write', publish)
    store.activate(new, old, version='0.1.15')


def test_truncated_zip_is_announced_once_as_validation_error(libraries, tmp_path, monkeypatch, app):
    from GUI.updater import Updater
    old, new = libraries
    serve(monkeypatch, new, payload=b'PK\x03\x04truncated')
    checked = fetch.check_refresh(old, tmp_path/'download', '0.1.15')
    assert checked.warning and checked.validation_error and checked.revision
    assert not checked.snapshot_path and not (tmp_path/'download').exists()
    updater = Updater(preview='idle', settings=QtCore.QSettings(str(tmp_path/'prefs'), QtCore.QSettings.IniFormat))
    events=[]; updater.standardsNotice.connect(lambda: events.append(True))
    updater._standards_result(checked); updater._standards_result(checked)
    assert events == [True]
    updater.shutdown()


@pytest.mark.parametrize('uncertainty,value,expected', [(0.000029057328949201066,0.1852894162586702,'0.185289 ± 0.000029'), (0.6,1099.,'1099.00 ± 0.60'), (0.00999,1.23456,'1.235 ± 0.010'), (None,17.817981877915678,'17.818')])
def test_readable_numbers_keep_full_precision(uncertainty, value, expected):
    from GUI.standards_notice import _text
    record={'value':value,'uncertainty':uncertainty,'unit':'ratio','uncertainty_type':'2sd'}
    assert _text(record).startswith(expected)
    assert repr(value) in _text(record, exact=True)
    assert 'ratio' not in _text(record)


@pytest.mark.parametrize('kind,label', [
    ('2sd', '2σ'), ('2s', '2σ'), ('1sd', '1σ'),
    ('1sd_abs', '1σ (absolute)'), ('expanded_95', '95% conf.'),
    ('reported_unspecified', 'reported, type unspecified'),
    ('', 'type unspecified'), (None, 'type unspecified'),
    ('future_uncertainty', 'future_uncertainty'),
])
def test_uncertainty_labels_are_display_only(kind, label, app):
    from GUI.standards_notice import _text, summary_html
    before = {'value': 1.23456789, 'uncertainty': 0.00123456,
              'uncertainty_type': kind, 'unit': 'ratio'}
    after = dict(before, value=1.3)
    difference = refresh.LibraryDiff(
        (refresh.LibraryChange('Example', '206Pb/238U*', before, after, True),),
        (), (), (),
    )
    original = json.dumps(difference.changes[0].__dict__, sort_keys=True)
    assert f'({label})' in _text(before)
    for mode, expected in [('summary', label), ('exact', kind or 'type unspecified')]:
        document = QtGui.QTextDocument()
        document.setHtml(summary_html(difference, mode=mode))
        text = document.toPlainText()
        assert f'({expected})' in text
        if kind and kind != label:
            assert (f'({kind})' in text) == (mode == 'exact')
    assert repr(before['value']) in _text(before, exact=True)
    assert repr(before['uncertainty']) in _text(before, exact=True)
    assert json.dumps(difference.changes[0].__dict__, sort_keys=True) == original


def test_notice_tabs_render_one_literal_ampersand(app):
    from GUI.standards_notice import StandardsNotice

    class LiteralLabelStyle(QtWidgets.QProxyStyle):
        """Compare Qt mnemonic painting against explicitly literal text."""
        literal = False

        def drawItemText(self, painter, rect, flags, palette, enabled, text, role=QtGui.QPalette.ColorRole.NoRole):
            if self.literal:
                text = text.replace('&&', '&')
                flags &= ~int(QtCore.Qt.TextFlag.TextShowMnemonic | QtCore.Qt.TextFlag.TextHideMnemonic)
            super().drawItemText(painter, rect, flags, palette, enabled, text, role)

    notice = StandardsNotice(fetch.StandardsCheck('pending', True))
    bar = notice.tabs.tabBar()
    style = LiteralLabelStyle(QtWidgets.QStyleFactory.create('Fusion'))
    style.setParent(bar)
    bar.setStyle(style)
    try:
        notice.show()
        app.processEvents()
        for index, visible in enumerate(('Summary & target changes', 'Notes & citations')):
            assert bar.tabText(index) == visible.replace('&', '&&')
            notice.tabs.setCurrentIndex(index)
            style.literal = False
            actual = bar.grab().toImage()
            style.literal = True
            literal = bar.grab().toImage()
            assert not actual.isNull() and actual == literal
            # A single unescaped ampersand is consumed as a mnemonic.
            style.literal = False
            bar.setTabText(index, visible)
            assert bar.grab().toImage() != literal
            bar.setTabText(index, visible.replace('&', '&&'))
    finally:
        notice.close()


def test_summary_order_and_expandable_details(libraries, app):
    from GUI.standards_notice import StandardsNotice, summary_html
    old, new = libraries
    (old/refresh.SUMMARY_FILE).unlink()
    change(new, '0.1852894162586702', '0.1854')
    change(new, 'MR-HFO synthetic', 'New MR-HFO description', 'hematite/HFO.toml')
    diff = refresh.compare_libraries(old, new)
    html = summary_html(diff, {'FC1':'primary U/Pb'})
    assert html.index('Critical') < html.index('Recommended')
    assert '<table' in html and 'details:FC1' in html and 'exact:FC1' in html
    assert 'analytical-error-weighted' not in html
    notice = StandardsNotice(fetch.StandardsCheck('pending',True,snapshot_path=str(new),difference=diff), {'FC1':'primary U/Pb'})
    notice._expand(QtCore.QUrl('exact:FC1')); assert notice.tabs.currentIndex() == 2
    assert '0.1852894162586702' in notice.browsers[2].toPlainText()
    assert '0.1852894162586702' not in notice.browser.toPlainText()
    notice.close()


def test_roles_keep_primary_and_secondary(libraries):
    session=SimpleNamespace(primary_68_standard='FC1', primary_76_standard='FC1', secondary_standards=('FC1',),pipeline=None)
    assert refresh.standard_names(session)['FC1'] == 'primary U/Pb, primary Pb/Pb, secondary'


def test_failed_adoption_never_pins_and_restores_intro(libraries, tmp_path, app, monkeypatch):
    from GUI import services
    from GUI.main_window import MainWindow
    from GUI.updater import Updater
    from GUI.standards_notice import StandardsNotice
    from GUI.workflows import get_workflow_preset
    old, new = libraries
    updater = Updater(preview='idle', version='0.1.15', settings=QtCore.QSettings(str(tmp_path/'prefs'), QtCore.QSettings.IniFormat))
    window = MainWindow(updater=updater); controller = window.standards_controller
    controller.store = LibraryStore(tmp_path/'managed'); window.settings.remove('reference_library_path')
    rich = Path(__file__).parent/'fixtures/qtegra/Zircon_demo/Zircon_demo_Rich.csv'
    window.session = services.load_session(str(rich), preset=get_workflow_preset('zircon'))
    pipeline = services.ensure_shared_pipeline(window.session, window.workflow_preset)
    change(new, '0.1852894162586702', '0.1854')  # deliberately stale checksum
    updater.standards = fetch.StandardsCheck('pending', True, snapshot_path=str(new), revision='failure', difference=refresh.compare_libraries(old,new))
    controller.dialog = StandardsNotice(updater.standards)
    try:
        controller.adopt(); pump_standards(app, lambda: controller.job is None)
        assert not getattr(pipeline, '_standards_refresh_pinned', False)
        assert controller.dialog.intro.text() == controller.dialog.original_intro
        assert controller.dialog.update_button.isEnabled()
        assert controller.message.action.text() == 'Check again' and controller.message.action.isDefault()
    finally:
        controller.dialog.close(); controller.message.close(); window.has_unsaved_changes=lambda:False
        window.close(); updater.shutdown()


def test_documentation_and_validation_messages_once_per_revision(libraries, tmp_path, app):
    from GUI.main_window import MainWindow
    from GUI.updater import Updater
    old, new = libraries
    change(new, 'MR-HFO synthetic', 'Documented MR-HFO synthetic', 'hematite/HFO.toml')
    updater = Updater(preview='idle', settings=QtCore.QSettings(str(tmp_path/'prefs'), QtCore.QSettings.IniFormat))
    window = MainWindow(updater=updater); window.show(); app.processEvents()
    controller=window.standards_controller
    try:
        for revision, error in [('quiet-documentation-test',''), ('overlay-attention-test','Your lab overlay conflicts with this update: LAB-X')]:
            updater.standards = fetch.StandardsCheck('pending',True,snapshot_path=str(new),revision=revision,
                difference=refresh.compare_libraries(old,new),validation_error=error)
            app._standards_noticed=set(); controller._auto_notice()
            message=controller.message
            assert message and message.isVisible() and controller.dialog is None
            message.close(); app._standards_noticed=set()  # simulate another launch
            controller._auto_notice()
            assert not message.isVisible()
            assert updater.prefs.value('standards/attention_revision' if error else 'standards/documentation_noticed_revision') == revision
    finally:
        if controller.message: controller.message.close()
        window.has_unsaved_changes=lambda:False; window.close(); updater.shutdown()


def test_pinned_no_path_and_menus_use_retained_archive(libraries, tmp_path, app):
    from GUI import services
    from GUI.main_window import MainWindow
    from GUI.updater import Updater
    from GUI.workflows import get_workflow_preset
    from GUI.stage_process import StageTask
    from UPbRPy.export_table import ExportSettings
    updater=Updater(preview='idle',settings=QtCore.QSettings(str(tmp_path/'prefs'),QtCore.QSettings.IniFormat))
    window=MainWindow(updater=updater)
    rich=Path(__file__).parent/'fixtures/qtegra/Zircon_demo/Zircon_demo_Rich.csv'
    window.session=services.load_session(str(rich),preset=get_workflow_preset('zircon'))
    pipeline=services.ensure_shared_pipeline(window.session,window.workflow_preset)
    archive=pipeline.base_standard_archive.copy(deep=True)
    archive.attrs['standard_aliases']={**archive.attrs.get('standard_aliases',{}),'FC1':['Retained old alias']}
    pipeline.standard_archive=archive; pipeline._standards_refresh_pinned=True; pipeline.reference_library_path=None
    captured=[]; task=StageTask(); task._prepare=lambda kind,args,references: captured.append(args[-1])
    try:
        task.prepare(window.session,'zircon',ExportSettings(),'ratios')
        assert captured == [None]
        assert window._spot_edit_archive() is pipeline.standard_archive
        assert window._is_reference_material('Retained old alias')
        assert window._canonical_material('Retained old alias') == 'FC1'
    finally:
        window.has_unsaved_changes=lambda:False; window.close(); updater.shutdown()


def test_managed_path_does_not_ask_custom_confirmation(libraries, tmp_path, app):
    from GUI.main_window import MainWindow
    from GUI.updater import Updater
    old,new=libraries
    updater=Updater(preview='idle',settings=QtCore.QSettings(str(tmp_path/'prefs'),QtCore.QSettings.IniFormat))
    window=MainWindow(updater=updater); controller=window.standards_controller
    controller.store=LibraryStore(tmp_path/'managed')
    managed=controller.store.root/'library-old'
    window.settings.setValue('reference_library_path',str(managed))
    updater.standards=fetch.StandardsCheck('pending',True,snapshot_path=str(new))
    try:
        controller.adopt(); pump_standards(app,lambda:controller.job is None)
        assert controller.message.windowTitle() != 'Switch to the public standards library?'
    finally:
        window.settings.remove('reference_library_path')
        if controller.message: controller.message.close()
        window.has_unsaved_changes=lambda:False; window.close(); updater.shutdown()


def test_both_update_types_open_updates_dialog(tmp_path, app, monkeypatch):
    from GUI.update_widgets import CheckUpdatesButton
    from GUI.updater import Updater
    from GUI.labupdate.state import UpdateState
    updater=Updater(preview='idle', settings=QtCore.QSettings(str(tmp_path/'prefs'),QtCore.QSettings.IniFormat))
    updater.standards=fetch.StandardsCheck('pending',True,snapshot_path='download')
    updater._state=UpdateState(status='available')
    button=CheckUpdatesButton(updater); opened=[]
    monkeypatch.setattr(button,'window',lambda:SimpleNamespace(version_chip=SimpleNamespace(open_dialog=lambda:opened.append('both'))))
    button._toggle(); assert opened == ['both']
    button.close(); updater.shutdown()


def test_unrelated_pyproject_does_not_override_installed_version(tmp_path,monkeypatch):
    from GUI import updates
    (tmp_path/'GUI').mkdir(); (tmp_path/'GUI/updates.py').touch()
    monkeypatch.setattr(updates,'__file__',str(tmp_path/'GUI/updates.py'))
    monkeypatch.setattr(updates,'is_frozen',lambda:False)
    monkeypatch.setattr(updates.metadata,'version',lambda name:'9.8.7')
    for content in ('[project]\nname="unrelated"\nversion="1.0"','[project]\nname="unrelated"','broken = ['):
        (tmp_path/'pyproject.toml').write_text(content)
        assert updates.installed_version() == '9.8.7'


def test_cleanup_preserves_paths_recorded_by_older_sessions(libraries, tmp_path):
    old, new = libraries
    store=LibraryStore(tmp_path/'managed')
    first,_=store.activate(new,old,version='0.1.15')
    recorded_bytes=(first/'zircon/FC1.toml').read_bytes()
    for value in ('0.1854','0.1855'):
        target=new/'zircon/FC1.toml'
        target.write_text(target.read_text().replace('0.1852894162586702' if value=='0.1854' else '0.1854',value))
        rehash(new)
        store.activate(new,store.selected(),version='0.1.15')
    orphan=store.root/'library-unpublished-orphan';orphan.mkdir()
    store.selected()
    assert first.is_dir() and (first/'zircon/FC1.toml').read_bytes()==recorded_bytes
    assert str(first) in store.state()['recorded']
    assert not orphan.exists()
    refresh.validate_library(first,'0.1.15')


def test_custom_choice_without_managed_selection_needs_no_writes(tmp_path):
    store=LibraryStore(tmp_path/'not-created')
    store.use_custom()
    assert not store.root.exists()
