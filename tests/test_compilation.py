"""Synthetic stored-result compilations: provenance, bounded reads and exports."""
import csv
import io
import json
import time

import pytest

from GUI.compilation import Dataset, AGES, basis_warnings, export_csv, level_frame
from GUI.compilation_http import CompilationReader
from GUI.launch import LaunchError, parse_upbr_url
from UPbRPy.integration import upbdb as db


def ref(kind='laicpms_session', identifier='session-1', **kwargs):
    return dict(kind=kind, ref_id=identifier, label=identifier, visible=True,
                filters=dict(accepted_only=True, show_rejected_grey=False, disc_max_pct=10), **kwargs)


def spot(label='z1', **kwargs):
    return {'label': label, 'acquisition_id': label, 'sample_id': 'sample-1', 'sample_name': 'Synthetic sample',
            'accepted': True, 'disc%': 2., '206Pb/238U_age': 500., '206Pb/238U_age_2e': 2.,
            '207Pb/235U': .6, '206Pb/238U': .08, '207Pb/206Pb': .06,
            '207Pb/235U_2e': .01, '206Pb/238U_2e': .002, 'err_corr': .5,
            'basis': {'uncertainty': 'internal', 'decay_constants': 'synthetic constants',
                      'primary_reference_material': 'Synthetic RM', 'secondary_reference_material': 'Synthetic check'}, **kwargs}


@pytest.mark.parametrize('query', ['?server=https%3A%2F%2Flab.example', '?server=https://lab.example&code=once&via=upblab'])
def test_compilation_links(query):
    target = parse_upbr_url('upbr://compilation/saved-1' + query)
    assert target.kind == 'compilation' and target.identifier == 'saved-1'
    assert target.is_url and target.needs_database
    assert 'compilation' in target.describe()


@pytest.mark.parametrize('link', ['upbr://compilation/id', 'upbr://compilation/?server=x', 'upbr://compilation/a/b?server=x'])
def test_invalid_compilation_links(link):
    with pytest.raises(LaunchError):
        parse_upbr_url(link)


def test_provenance_filters_and_mixed_methods():
    laser = Dataset(ref(sample_ids=['sample-1']))
    for s in [spot(), spot('reject', accepted=False), spot('discordant', **{'disc%': -11}), spot('unknown', accepted=None), spot('other', sample_id='other')]:
        laser.add(s, {'session_key': 'Synthetic LA', 'started_at': '2026-11-30', 'instrument': 'Invented ICP-MS'})
    assert [r['analysis'] for r in laser.filtered()] == ['z1']
    tims = Dataset(ref('tims_date_revision', 'revision-1'))
    tims.add({'id': 'revision-1', 'fraction_id': 'fraction-1', 'date68_ma': '500.0', 'date68_2s_ma': '0.1',
              'ratio68': '.08', 'ratio68_2s_pct': '1', 'accepted': True, 'canonical_results': '{"disc%":1}'},
             {'run_name': 'Synthetic TIMS', 'instrument': 'Invented TIMS', 'acquired_at': '2026-11-29', 'name': 'z1'}, tims=True)
    for d in (laser, tims):
        for row in d.rows:
            assert row['dataset_key'] == d.key
            assert all(k in row for k in ('source_name', 'analysis_date', 'instrument', 'sample', 'method', 'basis', 'source_point_id'))
    assert tims.rows[0]['206Pb/238U_age'] == 500.
    assert tims.rows[0]['206Pb/238U_2e'] == pytest.approx(.0008)
    assert tims.rows[0]['spot_name'] != laser.rows[0]['spot_name']
    assert tims.marker != laser.marker


def test_basis_warning_and_uncertainty_levels():
    d = Dataset(ref())
    d.add(spot())
    d.add(spot('z2', basis={'uncertainty': 'with_systematics', 'decay_constants': 'other constants', 'primary_reference_material': 'Another RM'}))
    text = '\n'.join(basis_warnings(d.rows))
    assert 'Decay constants differ' in text and 'Uncertainty levels differ' in text and 'Primary reference materials differ' in text
    f = level_frame(d.rows, 'internal')
    assert f.iloc[0]['206Pb/238U_age_2e'] == 2
    assert f.iloc[1]['206Pb/238U_age_2e'] != f.iloc[1]['206Pb/238U_age_2e']  # NaN; no relabelled errors.
    d.rows[1]['206Pb/238U_age_2e_no_calibration'] = 1.5
    assert level_frame(d.rows, 'internal').iloc[1]['206Pb/238U_age_2e'] == 1.5


def test_data_export_has_every_age_and_per_dataset_footnotes():
    a, b = Dataset(ref()), Dataset(ref('tims_date_revision', 'date-2'))
    a.add(spot())
    b.add(spot('fraction', basis={'uncertainty': 'internal', 'decay_constants': 'TIMS constants', 'primary_reference_material': 'TIMS RM'}), tims=True)
    rows = list(csv.reader(io.StringIO(export_csv([a, b], 'internal'))))
    assert all(age in rows[0] for age in AGES)
    assert len([r for r in rows if len(r) == len(rows[0])]) == 3
    text = str(rows)
    for d in (a, b):
        assert d.key in text
    assert 'source session/run' in text and 'TIMS constants' in text and 'TIMS RM' in text
    assert 'fit_record' not in text and 'weighted_mean' not in text


@pytest.fixture
def transport(monkeypatch):
    previous = db.set_token_store(db.MemoryTokenStore())
    db.store_token('https://synthetic.example', 'synthetic-test-token')
    calls = []
    replies = {}
    class Response:
        def __init__(self, status, body, headers):
            self.status_code, self.body, self.headers = status, body, headers
            self.text = json.dumps(body)
        def json(self):
            return self.body
    def request(method, url, **kwargs):
        path = url.split('/v1/')[1]
        calls.append((method, path, kwargs))
        key = (method, path, json.dumps(kwargs.get('params') or {}, sort_keys=True))
        status, body, headers = replies.get(key, replies.get((method, path), (404, {'detail': 'Synthetic missing'}, {})))
        return Response(status, body, headers)
    pytest.importorskip('requests')
    monkeypatch.setattr(db.tls, 'request', request)
    yield replies, calls
    db.forget_token('https://synthetic.example')
    db.set_token_store(previous)


def test_loading_large_page_continuation_revalidation_and_missing(transport):
    replies, calls = transport
    replies['GET', 'compilations/saved'] = (200, {'name': 'Synthetic compilation', 'spec': {'spec_version': 1, 'datasets': [ref(), ref(identifier='gone')]},
        'resolution': [{'kind': 'laicpms_session', 'ref_id': 'gone', 'exists': False, 'visible': False, 'reason': 'Source deleted'}]}, {'ETag': 'c1'})
    replies['GET', 'sessions/session-1/results'] = (200, {'rows': [spot(str(i)) for i in range(5000)]}, {'ETag': 'p1', 'X-Next-Cursor': 'next'})
    replies['GET', 'sessions/session-1'] = (200, {'session_key': 'Synthetic LA'}, {})
    reader = CompilationReader('https://synthetic.example')
    start = time.monotonic()
    reader.open('saved')
    assert len(reader.pending) == 1
    reader.next()
    assert len(reader.datasets[0].rows) == 5000 and not reader.pending and len(reader.more) == 1
    assert 'Source deleted' in reader.datasets[1].notes
    assert len(calls) == 3  # compilation, one result page, one session metadata; no per-row requests.
    replies['GET', 'sessions/session-1/results', json.dumps({'after': 'next', 'limit': 200}, sort_keys=True)] = (200, {'rows': [spot('last')]}, {})
    reader.load_more(); reader.next()
    assert len(reader.datasets[0].rows) == 5001 and len(calls) == 4
    replies['GET', 'compilations/saved'] = (304, None, {})
    again = CompilationReader('https://synthetic.example')
    assert again.open('saved')['name'] == 'Synthetic compilation'
    assert calls[-1][2]['headers']['If-None-Match'] == 'c1'
    assert all(c[2]['headers']['Authorization'].startswith('Bearer ') and c[2]['headers']['Accept-Encoding'] == 'gzip' for c in calls)
    assert all(c[2]['timeout'] == (db.CONNECT_TIMEOUT, db.READ_TIMEOUT) for c in calls)
    print(f'Synthetic 5001 points: baseline unsupported; after {reader.requests} requests, {time.monotonic()-start:.3f}s')


@pytest.mark.parametrize('status', [200, 404, 405, 403])
def test_date_details_get_and_post_fallback(transport, status):
    replies, calls = transport
    payload = {'items': [{'id': 'date-1', 'fraction_id': 'fraction-1', 'date68_ma': '500', 'canonical_results': '{"accepted":true,"disc%":1}'}]}
    replies['GET', 'tims/reduction/date-revisions/details'] = (status, payload if status == 200 else {'detail': 'Synthetic reply'}, {})
    replies['POST', 'tims/reduction/date-revisions/details'] = (200, payload, {})
    replies['GET', 'tims/reduction/fractions'] = (200, [{'fraction_id': 'fraction-1', 'name': 'z1', 'sample_id': 'sample-1', 'runs': [{'run_name': 'Synthetic run', 'instrument': 'Invented TIMS'}]}], {})
    reader = CompilationReader('https://synthetic.example')
    datasets = [Dataset(ref('tims_date_revision', 'date-1', sample_ids=['sample-1']))]
    if status == 403:
        with pytest.raises(db.PermissionDenied):
            reader.date_rows(datasets)
        assert len(calls) == 1
    else:
        reader.date_rows(datasets)
        assert len(calls) == (2 if status == 200 else 3)
        assert datasets[0].filtered()[0]['instrument'] == 'Invented TIMS'
        assert [c[0] for c in calls].count('POST') == int(status != 200)


def test_signout_invalidates_reader_and_cache(transport):
    replies, calls = transport
    replies['GET', 'compilations/saved'] = (200, {'spec': {'spec_version': 1, 'datasets': []}}, {'ETag': 'private'})
    reader = CompilationReader('https://synthetic.example'); reader.open('saved')
    db.forget_token('https://synthetic.example')
    with pytest.raises(db.AuthenticationRequired):
        reader.open('saved')
    db.store_token('https://synthetic.example', 'another-synthetic-account')
    CompilationReader('https://synthetic.example').open('saved')
    assert 'If-None-Match' not in calls[-1][2]['headers']


def test_compilation_window_offscreen(transport):
    from PySide6 import QtWidgets
    from GUI.compilation_view import CompilationView
    from GUI.database import DatabaseLinks
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    links = DatabaseLinks(open_bundle=lambda _: None, open_project=lambda _: None, parent_widget=lambda: None)
    view = CompilationView(links, 'https://synthetic.example', 'saved')
    laser, tims = Dataset(ref()), Dataset(ref('tims_date_revision', 'tims'))
    laser.add(spot(), {'instrument': 'Invented ICP-MS'})
    tims.ref['style']['dash'] = '7 2 2 2'
    tims.add(spot('fraction'), tims=True)
    view.reader.datasets = [laser, tims]
    view.opened({'name': 'Synthetic compilation', 'spec': {'display': {'diagram': 'wetherill', 'uncertainty_level': 'internal'}}})
    view.resize(1100, 690);view.show();app.processEvents()
    assert len(view.canvas._points) == 2
    assert 'Dataset: session-1' in view.canvas.tooltip_text(0)
    assert view.model.rowCount() == 2
    assert any(list(pen.dashPattern()) == [7., 2., 2., 2.] for pen, _path in view.canvas._ellipse_batch.paths)
    view.legend.topLevelItem(1).setCheckState(0, __import__('PySide6.QtCore', fromlist=['Qt']).Qt.CheckState.Unchecked)
    assert len(view.canvas._points) == 1
    assert view.minimumSizeHint().width() <= 1280 and view.minimumSizeHint().height() <= 800
    view.close();app.processEvents()


def test_uncertainty_with_systematics_never_uses_calibration_only():
    d = Dataset(ref())
    d.add(spot(**{'206Pb/238U_age_2e_with_calibration': 3., '206Pb/238U_age_2e_sys': 4.}))
    f = level_frame(d.rows, 'with_systematics')
    assert f.iloc[0]['206Pb/238U_age_2e'] == 4.
    assert f.iloc[0]['206Pb/238U_age_2e_with_calibration'] == 4.
    assert f.iloc[0]['207Pb/235U_2e'] is None  # No recorded full systematic ratio error.


def test_duplicate_points_on_result_pages_are_not_pooled_twice():
    d = Dataset(ref())
    d.add(spot());d.add(spot())
    assert len(d.rows) == 1


def test_link_authentication_precedes_compilation_read(monkeypatch):
    from PySide6 import QtWidgets
    from GUI.database import DatabaseLinks
    from GUI.compilation_view import CompilationView
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    links = DatabaseLinks(open_bundle=lambda _: None, open_project=lambda _: None, parent_widget=lambda: None)
    monkeypatch.setattr(links, 'require_available', lambda _: True)
    events = []
    def authorize(server, code, then, title):
        events.append(('auth', server, code));then()
    monkeypatch.setattr(links, '_authorize', authorize)
    monkeypatch.setattr(CompilationView, 'start', lambda self: events.append(('read', self.identifier)))
    links.handle(parse_upbr_url('upbr://compilation/saved?server=https://synthetic.example&code=once'))
    assert events == [('auth', 'https://synthetic.example', 'once'), ('read', 'saved')]
    for view in list(links._flow_dialogs):
        view.close()
    app.processEvents()


def test_view_pooled_mean_exact_point_scope_and_basis_warning(monkeypatch):
    from PySide6 import QtWidgets
    from GUI.compilation_view import CompilationView
    from GUI.database import DatabaseLinks
    from UPbRPy.results import weighted_mean_and_mswd
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    links = DatabaseLinks(open_bundle=lambda _: None, open_project=lambda _: None, parent_widget=lambda: None)
    calculated = []
    def run(function, done, **kwargs):
        result = function();calculated.append(result);done(result)
    monkeypatch.setattr(links, 'run', run)
    view = CompilationView(links, 'https://synthetic.example', 'saved')
    d = Dataset(ref())
    for i in range(3):
        d.add(spot(str(i), **{'206Pb/238U_age': 500.+i}))
    view.reader.datasets = [d]
    view.opened({'name': 'Synthetic', 'spec': {'display': {'diagram': 'wetherill', 'uncertainty_level': 'internal'}}})
    view.canvas.select_spots({r['spot_name'] for r in d.rows[:2]})
    view.pool('mean')
    text = view.readout.toPlainText()
    assert d.rows[0]['spot_name'] in text and d.rows[1]['spot_name'] in text and d.rows[2]['spot_name'] not in text
    assert 'internal' in text and '2σ' in text
    result = calculated[0]
    assert result['weighted_mean'] == weighted_mean_and_mswd([500, 501], [2, 2])['weighted_mean']
    d.rows[1]['basis']['decay_constants'] = 'different constants'
    view.refresh();view.canvas.select_spots({r['spot_name'] for r in d.rows[:2]})
    warnings = []
    def cancel(*args):
        warnings.append(args[2]);return QtWidgets.QMessageBox.StandardButton.Cancel
    monkeypatch.setattr(QtWidgets.QMessageBox, 'warning', cancel)
    view.pool('mean')
    assert 'Decay constants differ' in warnings[0]
    assert len(calculated) == 1  # The cancelled pooling request never reaches the engine.
    view.close();app.processEvents()


def test_metadata_failure_retains_results_and_status_excerpt(transport):
    replies, calls = transport
    replies['GET', 'compilations/saved'] = (200, {'spec': {'spec_version': 1, 'datasets': [ref()]}}, {})
    replies['GET', 'sessions/session-1/results'] = (200, {'rows': [spot()]}, {})
    reader = CompilationReader('https://synthetic.example');reader.open('saved');reader.next()
    assert len(reader.datasets[0].rows) == 1
    assert 'HTTP 404' in reader.datasets[0].notes[0]
    assert 'Synthetic missing' in reader.datasets[0].notes[0]


def test_mixed_compilation_loads_run_and_preserves_pinned_revision(transport):
    replies, calls = transport
    references = [ref(), ref('tims_run', 'run-1'), ref('tims_date_revision', 'pinned-date')]
    replies['GET', 'compilations/mixed'] = (200, {'spec': {'spec_version': 1, 'datasets': references},
        'resolution': [{'kind': 'tims_date_revision', 'ref_id': 'pinned-date', 'changed_since_saved': True, 'reason': 'Source changed since saving'}]}, {})
    replies['GET', 'sessions/session-1/results'] = (200, {'rows': [spot()]}, {})
    replies['GET', 'sessions/session-1'] = (200, {'session_key': 'Invented LA session'}, {})
    replies['GET', 'tims/reduction/acquisitions/run-1'] = (200, {'id': 'run-1', 'run_name': 'Invented TIMS run', 'fraction_id': 'fraction-1', 'instrument': 'Invented TIMS'}, {})
    fraction = {'fraction_id': 'fraction-1', 'sample_id': 'sample-1', 'name': 'z1', 'current_date': {'id': 'current-date'},
                'runs': [{'id': 'run-1', 'run_name': 'Invented TIMS run', 'instrument': 'Invented TIMS', 'acquired_at': '2026-11-30'}]}
    replies['GET', 'tims/reduction/fractions'] = (200, [fraction], {})
    for identifier, age in [('current-date', 500), ('pinned-date', 490)]:
        params = json.dumps({'ids': identifier}, sort_keys=True)
        replies['GET', 'tims/reduction/date-revisions/details', params] = (200, {'items': [{'id': identifier, 'fraction_id': 'fraction-1', 'date68_ma': str(age),
            'canonical_results': '{"accepted":true,"disc%":1,"basis":{"uncertainty":"internal"}}'}]}, {})
    reader = CompilationReader('https://synthetic.example');reader.open('mixed')
    while reader.pending:
        reader.next()
    laser, run, pinned = reader.datasets
    assert laser.rows[0]['method'] == 'LA-ICP-MS' and run.rows[0]['method'] == 'TIMS'
    assert run.rows[0]['206Pb/238U_age'] == 500
    assert pinned.rows[0]['206Pb/238U_age'] == 490 and pinned.rows[0]['source_point_id'] == 'pinned-date'
    assert 'Source changed since saving' in pinned.notes
    assert len(calls) == 8


@pytest.mark.parametrize('diagram', ['wetherill', 'tera_wasserburg'])
@pytest.mark.parametrize('relative_error', [.00001, .03])
def test_compilation_frames_complete_ellipses_and_nearby_curve(transport, diagram, relative_error):
    """Tiny TIMS errors and broad LA errors both retain a useful reset view."""
    import numpy as np
    from PySide6 import QtWidgets
    from GUI.compilation_view import CompilationView
    from GUI.database import DatabaseLinks
    from UPbRPy.isochron import wetherill_point, tera_wasserburg_point
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    links = DatabaseLinks(open_bundle=lambda _: None, open_project=lambda _: None, parent_widget=lambda: None)
    view = CompilationView(links, 'https://synthetic.example', 'saved')
    d = Dataset(ref('tims_date_revision', 'synthetic-tight'))
    r75, r68 = map(float, wetherill_point(560.123))
    _inverse, r76 = map(float, tera_wasserburg_point(560.123))
    d.add(spot(**{'207Pb/235U': r75, '206Pb/238U': r68, '207Pb/206Pb': r76,
                 '207Pb/235U_2e': r75 * relative_error, '206Pb/238U_2e': r68 * relative_error,
                 '207Pb/206Pb_2e': r76 * relative_error}), tims=True)
    view.reader.datasets = [d]
    view.opened({'name': 'Synthetic', 'spec': {'display': {'diagram': diagram, 'uncertainty_level': 'internal'}}})
    view.show()
    for _ in range(4):
        app.processEvents()
    x, y, sx, sy = (float(view.frame.iloc[0][c]) for c in view.canvas._ratio_columns())
    rho = view.frame.iloc[0]['err_corr' if diagram == 'wetherill' else 'tw_rho']
    ex, ey = view.canvas.ellipse_coordinates(x, y, sx, sy, rho)
    bounds = np.asarray(view.canvas._default_range)
    assert bounds[0, 0] < ex.min() < ex.max() < bounds[0, 1]
    assert bounds[1, 0] < ey.min() < ey.max() < bounds[1, 1]
    point = wetherill_point if diagram == 'wetherill' else tera_wasserburg_point
    cx, cy = map(float, point(560.123))
    assert bounds[0, 0] < cx < bounds[0, 1] and bounds[1, 0] < cy < bounds[1, 1]
    assert len(view.canvas._label_ages) >= 2
    assert len(view.canvas._curve.xData) > 0
    assert np.ptp(bounds[0]) < 4 * sx  # A coarse 5 Ma curve sample must not dominate tiny errors.
    view.canvas._plot_item.setRange(xRange=(0, 10), yRange=(0, 1))
    view.canvas.restore_default_view()
    np.testing.assert_allclose(view.canvas._plot_item.vb.viewRange(), bounds)
    view.close();app.processEvents()


def test_compilation_legend_menu_layout_and_table_identity(transport):
    from PySide6 import QtCore, QtTest, QtWidgets
    from GUI.compilation_view import CompilationView
    from GUI.database import DatabaseLinks
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    links = DatabaseLinks(open_bundle=lambda _: None, open_project=lambda _: None, parent_widget=lambda: None)
    view = CompilationView(links, 'https://synthetic.example', 'saved')
    name = 'Synthetic LA session with a long reference mixture and a complete source identity'
    d = Dataset({**ref(), 'label': name})
    d.add(spot(), {'started_at': '2026-11-30'})
    view.reader.datasets = [d]
    view.opened({'name': 'Synthetic', 'spec': {'display': {'diagram': 'wetherill', 'uncertainty_level': 'internal'}}})
    original_export = export_csv([d], 'internal')
    view.resize(1280, 800);view.show();app.processEvents()
    assert view.size().width() == 1280 and view.size().height() == 800
    assert view.minimumSizeHint().width() <= 1280 and view.minimumSizeHint().height() <= 800
    assert view.legend.columnCount() == 1 and not view.legend.findChildren(QtWidgets.QComboBox)
    assert name in view.legend.topLevelItem(0).toolTip(0)
    assert not view.readout.toPlainText().strip() == ''
    assert '1 points available' in view.readout.toPlainText() and 'internal' in view.readout.toPlainText()
    dataset_column = list(view.model.frame.columns).index('dataset')
    age_column = list(view.model.frame.columns).index('206Pb/238U_age')
    assert view.model.data(view.model.index(0, dataset_column), QtCore.Qt.ItemDataRole.ToolTipRole) == name
    assert view.model.data(view.model.index(0, age_column), QtCore.Qt.ItemDataRole.TextAlignmentRole) & QtCore.Qt.AlignmentFlag.AlignRight
    assert view.table.textElideMode() == QtCore.Qt.TextElideMode.ElideMiddle
    # Exercise the actual painted checkbox and edit affordance, including keyboard access.
    index = view.legend.model().index(0, 0)
    rect = view.legend.visualRect(index)
    delegate = view.legend.itemDelegate()
    QtTest.QTest.mouseClick(view.legend.viewport(), QtCore.Qt.MouseButton.LeftButton, pos=delegate.check_rect(rect).center())
    assert view.model.rowCount() == 0
    QtTest.QTest.keyClick(view.legend, QtCore.Qt.Key.Key_Space)
    assert view.model.rowCount() == 1
    QtTest.QTest.mouseClick(view.legend.viewport(), QtCore.Qt.MouseButton.LeftButton, pos=delegate.edit_rect(rect).center())
    menu = view._style_menu
    assert menu.isVisible()
    marker_menu = menu.actions()[0].menu()
    marker_menu.actions()[1].trigger()
    menu.close();app.processEvents()
    assert d.marker == 's' and export_csv([d], 'internal') == original_export
    before = view.split.sizes()
    view.split.moveSplitter(before[0] + 30, 1)
    assert view.split.sizes()[0] != before[0]
    before = view.right_split.sizes()
    view.right_split.moveSplitter(before[0] - 30, 1)
    assert view.right_split.sizes()[0] != before[0]
    view.close();app.processEvents()
