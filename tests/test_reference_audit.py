"""Regression coverage for the December 2026 reference-material audit."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import shutil

import numpy as np
import pandas as pd
import pytest

from UPbRPy.bias import accepted_dates
from UPbRPy.fractionation import (
    calc_DH_fractionations_TW, calc_DH_fractionations_rad,
    calc_DH_nominal_fractionation, calc_session_fractionation_TW,
    calc_session_fractionation_rad, calc_session_nominal_fractionation,
)
from UPbRPy.isochron import stacey_kramers_common_pb
from UPbRPy.standards import (
    build_standard_archive, load_standard_measurements, require_reference_ratio,
    write_merged_library,
)

ROOT = Path(__file__).parents[1]


@pytest.fixture
def measurements():
    return load_standard_measurements(os.environ.get('UPBRPY_AUDIT_LIBRARY'), overlay=None)


@pytest.fixture
def archive(measurements):
    return build_standard_archive(measurements)


def traces(name='IOLITE_WC_1'):
    frame = pd.DataFrame(dict(sample=name, spot_name=[f'{name}_{i//4}' for i in range(16)],
                              Time=np.tile(np.arange(4.), 4) + np.repeat(np.arange(4)*20., 4)))
    for ratio, value in [('206Pb/238U', .045), ('207Pb/206Pb', .08), ('208Pb/232Th', .015)]:
        frame[ratio] = value * (1 + np.tile(np.arange(4)*.01, 4))
        frame[ratio + '_DH_corrected'] = frame[ratio]
    return frame


def test_wc1_initial_and_age_derived_radiogenic_ratios(measurements, archive):
    rows = measurements[measurements.standard.eq('IOLITE_WC_1')].set_index('quantity')
    assert '207Pb/206Pb*' not in rows.index
    initial = rows.loc['207Pb/206Pb_i']
    assert (initial.value, initial.uncertainty, initial.uncertainty_type) == (.85, .04, '2sd')
    assert '10.1002/2016GC006784' in initial.source
    assert rows.loc['238U/206Pb*', 'value'] == 24.84
    assert rows.loc['concordia_age', 'value'] == 254.4
    from UPbRPy.constants import lambda_235, lambda_238, common_U238_U235
    expected = np.expm1(lambda_235 * 254.4e6) / np.expm1(lambda_238 * 254.4e6) / common_U238_U235
    assert require_reference_ratio(archive, 'IOLITE_WC_1', '207Pb/206Pb*') == pytest.approx(expected)
    assert accepted_dates(archive, ['IOLITE_WC_1']).loc['IOLITE_WC_1', '207Pb/206Pb'] == pytest.approx(254.4)
    direct = build_standard_archive(measurements, include_derived=False)
    assert np.isnan(accepted_dates(direct, ['IOLITE_WC_1']).loc['IOLITE_WC_1', '207Pb/206Pb'])


@pytest.mark.parametrize('session', [False, True])
def test_wc1_primary_uses_derivation_and_missing_ratio_errors(archive, measurements, session):
    fn = calc_session_fractionation_rad if session else calc_DH_fractionations_rad
    kwargs = dict(ratio_names=['207Pb/206Pb'], build_plot=False, model='mean')
    result = fn(traces(), archive, **kwargs)
    assert '207Pb/206Pb' in result
    direct = build_standard_archive(measurements, include_derived=False)
    with pytest.raises(ValueError, match='IOLITE_WC_1.*207Pb/206Pb'):
        fn(traces(), direct, **kwargs)


@pytest.mark.parametrize('session', [False, True])
def test_tw_wc1_usable_and_missing_radiogenic_ratio(archive, session):
    fn = calc_session_fractionation_TW if session else calc_DH_fractionations_TW
    frames = (traces(), traces('NIST610'), traces('91500'))
    result = fn(*frames, archive, model='mean', build_plot=False)
    assert set(result) == {'206Pb/238U', '207Pb/206Pb', '208Pb/232Th'}
    missing = archive.drop(columns='207Pb/206Pb*')
    with pytest.raises(ValueError, match='NIST610.*207Pb/206Pb'):
        fn(*frames, missing, model='mean', build_plot=False)
    missing = archive.copy()
    missing.loc['IOLITE_WC_1', '207Pb/206Pb*'] = np.nan
    with pytest.raises(ValueError, match='IOLITE_WC_1.*207Pb/206Pb'):
        fn(*frames, missing, model='mean', build_plot=False)


@pytest.mark.parametrize('value', [0, -1, np.nan, np.inf, None])
@pytest.mark.parametrize('session', [False, True])
def test_nominal_primary_rejects_invalid_target(value, session):
    fn = calc_session_nominal_fractionation if session else calc_DH_nominal_fractionation
    with pytest.raises(ValueError, match='IOLITE_WC_1.*208Pb/232Th'):
        fn(value, traces(), '208Pb/232Th', build_plot=False)


@pytest.mark.parametrize('name', ['IOLITE_A_MAD', 'IOLITE_A_MCCLURE', 'IOLITE_Z_TEMORA2', 'IOLITE_Z_PLESOVICE'])
def test_removed_zero_th_pb_cannot_be_invented_from_age(archive, name):
    assert np.isnan(archive.loc[name, '208Pb/232Th*'])
    for fn in (calc_DH_fractionations_rad, calc_session_fractionation_rad):
        with pytest.raises(ValueError, match=name + '.*208Pb/232Th'):
            fn(traces(name), archive, ratio_names=['208Pb/232Th'], build_plot=False)
    # General age-derived targets for unaffected materials still work.
    assert require_reference_ratio(archive, 'LTSE', '208Pb/232Th*') > 0


def test_ltse_model_recomputed_from_repository_constants(archive, measurements):
    expected = stacey_kramers_common_pb(560.83)
    for quantity in ['206Pb/204Pb', '207Pb/204Pb', '208Pb/204Pb']:
        assert archive.loc['LTSE', quantity+'_i'] == float(expected[quantity])
    rows = measurements[measurements.standard.eq('LTSE') & measurements.role.eq('initial_ratio')]
    assert rows.status.eq('provisional').all()
    assert rows.source.str.contains('Stacey').all()
    assert not rows.notes.str.contains('column T').any()


def test_nist_legacy_ratios_and_fc1_citations(measurements, archive):
    for name, expected in [('NIST610', [.22370958918231776, 85.50646188410978, .4883756034543499, .9095870474804439]),
                           ('NIST612', [.25042034434466726, 94.91277198168774, .5348945725732973, .9073010515619186])]:
        quantities = ['206Pb/238U*', '207Pb/235U*', '208Pb/232Th*', '207Pb/206Pb*']
        assert archive.loc[name, quantities].tolist() == expected
        rows = measurements[measurements.standard.eq(name)].set_index('quantity')
        assert rows.loc[quantities[:3], 'source'].str.contains('Boise').all()
        assert 'Woodhead' in rows.loc[quantities[3], 'source']
        assert '419.19' in rows.loc[quantities[0], 'notes']
    rows = measurements[measurements.standard.eq('FC1')].set_index('quantity')
    assert 'derived' in rows.loc['206Pb/238U*', 'source_locator']
    assert 'Swanson-Hysell' in rows.loc['207Pb/206Pb_age', 'source']


def test_fc1_swanson_hysell_ratios_dates_and_basis(measurements, archive):
    from scipy.optimize import brentq
    from UPbRPy.constants import lambda_235, lambda_238

    rows = measurements[measurements.standard.eq('FC1')].set_index('quantity')
    ratios = rows[rows.role.eq('radiogenic_ratio')]
    expected = {
        '206Pb/238U*': (0.1852894162586702, 2.9057328949201066e-05),
        '207Pb/235U*': (1.944687832672765, 0.0005257706056556679),
        '207Pb/206Pb*': (0.07611928246989288, 9.657432370474284e-06),
    }
    assert set(ratios.index) == set(expected) | {'208Pb/232Th*'}
    for quantity, (value, error) in expected.items():
        assert (ratios.loc[quantity, 'value'], ratios.loc[quantity, 'uncertainty']) == (value, error)
        assert ratios.loc[quantity, 'uncertainty_type'] == '2sd'
        assert archive.loc['FC1', quantity] == value  # Direct data survive age/link derivation.
        assert 'not published mean ratios' in ratios.loc[quantity, 'source_locator']
        assert 'Th/U magma = 3' in ratios.loc[quantity, 'notes']
        assert '137.88' in ratios.loc[quantity, 'notes']
    for quantity, expected_age in [('206Pb/238U_age', (1095.81, 1.14, 'expanded_95')),
                                   ('207Pb/206Pb_age', (1098.21, 0.25, '2sd'))]:
        assert tuple(rows.loc[quantity, ['value', 'uncertainty', 'uncertainty_type']]) == expected_age
    assert '0.16/0.34/1.14' in rows.loc['206Pb/238U_age', 'notes']
    age68 = np.log1p(archive.loc['FC1', '206Pb/238U*']) / lambda_238 / 1e6
    ratio76 = archive.loc['FC1', '207Pb/206Pb*']
    age76 = brentq(lambda t: np.expm1(lambda_235*t*1e6) / np.expm1(lambda_238*t*1e6)
                  / 137.88 - ratio76, 100, 4000)
    assert age68 == pytest.approx(1095.81, abs=.02)
    assert age76 == pytest.approx(1098.21, abs=.01)
    # As for PL/KNW, independent means keep their source basis, without forced closure.
    assert accepted_dates(archive, ['FC1']).loc['FC1', '207Pb/206Pb'] == pytest.approx(1097.3094, abs=.001)
    assert 'concordia_age' not in rows.index
    th_pb = rows.loc['208Pb/232Th*']
    assert th_pb.value == pytest.approx(np.expm1(4.9475e-11 * 1095.81e6), rel=1e-14)
    assert (th_pb.role, th_pb.unit, th_pb.status) == ('radiogenic_ratio', 'ratio', 'provisional')
    assert np.isnan(th_pb.uncertainty) and th_pb.uncertainty_type == ''
    assert 'Swanson-Hysell' in th_pb.source
    assert 'not measured' in th_pb.notes and 'paces1993' in th_pb.notes
    assert archive.loc['FC1', '208Pb/232Th*'] == th_pb.value
    assert rows.loc[['29Si', '91Zr'], 'value'].tolist() == pytest.approx([151443.22960004435, 487760.24454904505], rel=1e-12, abs=0)
    assert rows.loc[['206Pb/204Pb_i', '207Pb/204Pb_i', '208Pb/204Pb_i'], 'value'].tolist() == [
        16.888369884, 15.46406677624024, 36.5397429652]


def test_fc1_primary_corrected_ratio_shift_is_applied_once(archive):
    from UPbRPy.fractionation import apply_DH_correction, apply_session_correction

    old = archive.copy(deep=True)
    old.loc['FC1', '206Pb/238U*'] = .18522
    raw = traces('FC1').drop(columns=[c for c in traces('FC1') if c.endswith('_DH_corrected')])
    corrected = []
    for library in (old, archive):
        options = dict(ratio_names=['206Pb/238U'], build_plot=False, model='mean')
        dh = calc_DH_fractionations_rad(raw, library, **options)
        after_dh = apply_DH_correction(raw, dh)
        session = calc_session_fractionation_rad(after_dh, library, **options)
        corrected.append(apply_session_correction(after_dh, session)['206Pb/238U_fractionation_corrected'])
    np.testing.assert_allclose(corrected[1] / corrected[0], 1.0003747773386795, rtol=1e-12)


def test_fc1_primary_calibrates_th_pb_without_missing_ratio_notice(archive):
    from UPbRPy.fractionation import apply_DH_correction, apply_session_correction

    raw = traces('FC1').drop(columns=[c for c in traces('FC1') if c.endswith('_DH_corrected')])
    notices = []
    options = dict(build_plot=False, model='mean', notices=notices)
    dh = calc_DH_fractionations_rad(raw, archive, **options)
    assert set(dh) == {'206Pb/238U', '207Pb/206Pb', '208Pb/232Th'}
    after_dh = apply_DH_correction(raw, dh)
    session = calc_session_fractionation_rad(after_dh, archive, **options)
    assert set(session) == set(dh)
    corrected = apply_session_correction(after_dh, session)
    target = require_reference_ratio(archive, 'FC1', '208Pb/232Th*')
    assert target == pytest.approx(0.0557118, abs=5e-8, rel=0)
    np.testing.assert_allclose(corrected['208Pb/232Th_fractionation_corrected'], target, rtol=1e-12)
    assert not any(notice.code == 'ratio_not_calibrated' for notice in notices)


@pytest.mark.parametrize('role', ['radiogenic_ratio', 'initial_ratio', 'isotope_ratio', 'total_ratio'])
@pytest.mark.parametrize('value', ['0', '-1', 'inf'])
def test_loader_rejects_nonpositive_or_nonfinite_ratios(tmp_path, role, value):
    (tmp_path/'library.toml').write_text('format_version=2\nsources="sources.toml"\nmaterial_files=["material.toml"]\n')
    (tmp_path/'sources.toml').write_text('format_version=2\n[sources.test]\ndisplay="Synthetic source"\nkind="test"\nno_doi_reason="Synthetic"\n')
    (tmp_path/'material.toml').write_text(f'''format_version=2
material="zircon"
[standards.SYNTHETIC]
[[standards.SYNTHETIC.measurements]]
role="{role}"
unit="ratio"
status="provisional"
source="test"
[standards.SYNTHETIC.measurements.values]
"207Pb/206Pb*"={value}
''')
    with pytest.raises(ValueError, match='finite and positive.*SYNTHETIC'):
        load_standard_measurements(tmp_path, overlay=None)


def test_unavailable_survives_merged_library_export(tmp_path, archive):
    base = os.environ.get('UPBRPY_AUDIT_LIBRARY')
    target = write_merged_library(tmp_path/'merged', base=base, overlay=None)
    restored = build_standard_archive(load_standard_measurements(target, overlay=None))
    assert restored.attrs['unavailable_ratios'] == archive.attrs['unavailable_ratios']
    assert restored.loc['IOLITE_A_MAD', '208Pb/232Th*'] is not None
    assert np.isnan(restored.loc['IOLITE_A_MAD', '208Pb/232Th*'])


@pytest.mark.parametrize('definition', ['["typo"]', '["208Pb/232Th*", "208Pb/232Th*"]', '"208Pb/232Th*"'])
def test_unavailable_schema_rejects_malformed_declarations(tmp_path, definition):
    shutil.copytree(ROOT/'UPbRPy/reference_materials', tmp_path/'library')
    path = tmp_path/'library/apatite/MAD.toml'
    path.write_text(path.read_text().replace('["208Pb/232Th*"]', definition, 1))
    with pytest.raises(ValueError, match='unavailable_ratios'):
        load_standard_measurements(tmp_path/'library', overlay=None)


def test_importer_skips_zeros_and_logs_without_moving_uncertainties(tmp_path, caplog):
    spec = importlib.util.spec_from_file_location('audit_iolite_import', ROOT/'scripts/import_iolite_reference_materials.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    path = tmp_path/'Z_Test.json'
    path.write_text(json.dumps({'Properties': {'Matrix': 'Zircon'}, 'Results': [
        {'Name': 'U', 'Value': 0, 'Uncertainty': 141, 'Units': 'ppm'},
        {'Name': '208Pb/232Th', 'Value': 0, 'Units': 'ratio'},
        {'Name': '206Pb/238U', 'Value': .1, 'Units': 'ratio'},
    ]}))
    filename, duplicates = module.convert_iolite_file(path, tmp_path/'out')
    assert duplicates == 0
    text = (tmp_path/'out'/filename).read_text()
    assert '141' not in text
    assert '"238U"' not in text
    assert '"208Pb/232Th*" =' not in text
    assert 'unavailable_ratios = ["208Pb/232Th*"]' in text
    assert caplog.text.count('skipped zero-valued iolite placeholder') == 2


@pytest.mark.parametrize('function', ['plot_tw_spot_mean_session_projection', 'plot_tw_standard_calibration'])
def test_tw_visualization_reports_unusable_reference_before_plotting(archive, function):
    from UPbRPy import visualization
    missing = archive.copy()
    missing.loc['IOLITE_WC_1', '207Pb/206Pb*'] = np.nan
    fn = getattr(visualization, function)
    if function == 'plot_tw_spot_mean_session_projection':
        args = (traces(), {"207Pb/206Pb": {}}, missing)
    else:
        args = (traces(), traces(), traces(), missing)
    with pytest.raises(ValueError, match='IOLITE_WC_1.*207Pb/206Pb'):
        fn(*args, standard='IOLITE_WC_1')


def test_overlay_keeps_other_unavailable_targets_and_replacement_can_supply_one(tmp_path, archive):
    overlay = tmp_path/'overlay'
    overlay.mkdir()
    (overlay/'library.toml').write_text('format_version=2\nsources="sources.toml"\nmaterial_files=["material.toml"]\nlab="Synthetic"\nreplaces=["IOLITE_A_MAD"]\n')
    (overlay/'sources.toml').write_text('format_version=2\n[sources.overlay_audit]\ndisplay="Synthetic audit overlay"\nkind="lab_compilation"\nno_doi_reason="Synthetic"\n')
    (overlay/'material.toml').write_text('''format_version=2
material="apatite"
[standards.IOLITE_A_MAD]
[[standards.IOLITE_A_MAD.measurements]]
role="radiogenic_ratio"
unit="ratio"
status="provisional"
source="overlay_audit"
[standards.IOLITE_A_MAD.measurements.values]
"208Pb/232Th*"=0.025
''')
    base = os.environ.get('UPBRPY_AUDIT_LIBRARY')
    merged = build_standard_archive(load_standard_measurements(base, overlay=overlay))
    assert 'IOLITE_A_MAD' not in merged.attrs['unavailable_ratios']
    assert require_reference_ratio(merged, 'IOLITE_A_MAD', '208Pb/232Th*') == .025
    assert merged.attrs['unavailable_ratios']['IOLITE_A_MCCLURE'] == ('208Pb/232Th*',)
    target = write_merged_library(tmp_path/'merged-overlay', base=base, overlay=overlay)
    restored = build_standard_archive(load_standard_measurements(target, overlay=None))
    assert restored.attrs['unavailable_ratios'] == merged.attrs['unavailable_ratios']


@pytest.mark.parametrize('function', ['plot_tw_spot_mean_session_projection', 'plot_tw_standard_calibration'])
def test_tw_visualization_accepts_wc1_age_derived_ratio(archive, function):
    from UPbRPy import visualization
    data = traces()
    for ratio in ['206Pb/238U', '207Pb/206Pb', '208Pb/232Th']:
        data[ratio + '_fractionation_corrected'] = data[ratio]
    fn = getattr(visualization, function)
    if function == 'plot_tw_spot_mean_session_projection':
        args = (data, {'207Pb/206Pb': {'predictor': lambda t: np.ones_like(t)}}, archive)
    else:
        args = (data, data, data, archive)
    assert fn(*args, standard='IOLITE_WC_1') is not None
