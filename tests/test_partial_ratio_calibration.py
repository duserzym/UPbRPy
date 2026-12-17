"""Unavailable primary targets omit only their own calibration system."""
from dataclasses import replace
from pathlib import Path
import json
import tomllib

import numpy as np
import pandas as pd
import pytest

from UPbRPy.fractionation import (
    apply_DH_correction, apply_session_correction,
    calc_DH_fractionations_rad, calc_session_fractionation_rad,
)
from UPbRPy.pipeline import FitSettings, PipelineConfig, PipelineStage, ReductionPipeline
from UPbRPy.standards import build_standard_archive, load_standard_measurements

RATIOS = ['206Pb/238U', '207Pb/206Pb', '208Pb/232Th']
# Captured with git show cf48c1e:UPbRPy/fractionation.py, requesting the two
# supported systems. These outputs pin the numerical implementation before
# reference-target validation; generation evidence is in the follow-up report.
PRE_AUDIT = json.loads((Path(__file__).parent / 'fixtures/partial_ratio_pre_audit.json').read_text())
STANDARDS = ['IOLITE_Z_PLESOVICE', 'IOLITE_Z_TEMORA2', 'IOLITE_A_MAD', 'IOLITE_A_MCCLURE']


@pytest.fixture(scope='module')
def archive():
    return build_standard_archive(load_standard_measurements(overlay=None))


def traces(name=STANDARDS[0]):
    """Four synthetic spots with distinct session drift and downhole shape."""
    frame = pd.DataFrame(dict(
        sample=name, spot_name=[f'{name}_{i // 6}' for i in range(24)],
        Time=np.tile(np.arange(6.), 4) + np.repeat(np.arange(4) * 20., 6),
    ))
    for ratio, value in zip(RATIOS, [.045, .08, .015]):
        frame[ratio] = value * (1 + np.tile(np.arange(6) * .01, 4)) * np.repeat([.98, 1, 1.03, 1.01], 6)
    return frame


@pytest.mark.parametrize('name', STANDARDS)
@pytest.mark.parametrize('aggregation', ['arithmetic', 'logratio'])
@pytest.mark.parametrize('model', ['mean', 'linear', 'polynomial'])
def test_missing_th_pb_preserves_other_calibrations(archive, name, aggregation, model):
    raw = traces(name)
    notices = []
    options = dict(build_plot=False, model=model, ratio_aggregation=aggregation)
    dh = calc_DH_fractionations_rad(raw, archive, notices=notices, **options)
    expected_dh = calc_DH_fractionations_rad(raw, archive, ratio_names=RATIOS[:2], **options)
    assert list(dh) == RATIOS[:2]
    corrected_dh = apply_DH_correction(raw, dh)
    pd.testing.assert_frame_equal(corrected_dh, apply_DH_correction(raw, expected_dh), check_exact=False, rtol=1e-12, atol=0)
    session = calc_session_fractionation_rad(corrected_dh, archive, notices=notices, **options)
    expected_session = calc_session_fractionation_rad(corrected_dh, archive, ratio_names=RATIOS[:2], **options)
    assert list(session) == RATIOS[:2]
    corrected = apply_session_correction(corrected_dh, session)
    pd.testing.assert_frame_equal(corrected, apply_session_correction(corrected_dh, expected_session), check_exact=False, rtol=1e-12, atol=0)
    for ratio in RATIOS[:2]:
        assert np.isfinite(corrected[ratio + '_fractionation_corrected']).all()
        np.testing.assert_allclose(
            corrected[ratio + '_fractionation_corrected'].to_numpy(),
            PRE_AUDIT['|'.join((name, aggregation, model))][ratio], rtol=1e-12, atol=0,
        )
    assert '208Pb/232Th_DH_corrected' not in corrected
    assert '208Pb/232Th_fractionation_corrected' not in corrected
    # Measured Th-Pb remains available; it is never presented as calibrated.
    np.testing.assert_array_equal(corrected['208Pb/232Th'], raw['208Pb/232Th'])
    assert [notice.stage for notice in notices] == ['downhole', 'session']
    for notice in notices:
        assert notice.code == 'ratio_not_calibrated'
        assert notice.standard == name
        assert name in notice.message and '208Pb/232Th*' in notice.message
        assert 'not calibrated' in notice.message


@pytest.mark.parametrize('session', [False, True])
@pytest.mark.parametrize('missing', ['nan', 'absent', 'unavailable'])
def test_primary_without_any_requested_target_errors(archive, session, missing):
    archive = archive.copy(deep=True)
    name = STANDARDS[0]
    if missing == 'nan':
        archive.loc[name, [ratio + '*' for ratio in RATIOS]] = np.nan
    elif missing == 'absent':
        archive = archive.drop(columns=[ratio + '*' for ratio in RATIOS])
    else:
        archive.attrs['unavailable_ratios'] = {name: tuple(ratio + '*' for ratio in RATIOS)}
    fn = calc_session_fractionation_rad if session else calc_DH_fractionations_rad
    with pytest.raises(ValueError, match=name + '.*any requested system') as error:
        fn(traces(name), archive, build_plot=False)
    for ratio in RATIOS:
        assert ratio + '*' in str(error.value)


@pytest.mark.parametrize('session', [False, True])
def test_direct_call_warns_and_does_not_hide_fit_errors(archive, session):
    frame = traces()
    if session:
        for ratio in RATIOS[:2]:
            frame[ratio + '_DH_corrected'] = frame[ratio]
    fn = calc_session_fractionation_rad if session else calc_DH_fractionations_rad
    with pytest.warns(UserWarning, match=STANDARDS[0] + r'.*208Pb/232Th\*.*not calibrated'):
        assert set(fn(frame, archive, build_plot=False)) == set(RATIOS[:2])
    with pytest.raises(KeyError, match='206Pb/238U'):
        fn(frame.drop(columns='206Pb/238U_DH_corrected' if session else '206Pb/238U'),
           archive, ratio_names=RATIOS[:2], build_plot=False)


def test_pipeline_notices_aggregation_and_correction_plots(archive):
    from UPbRPy.visualization import inline_correction_plots
    raw = traces()
    experiment = raw[['spot_name', 'sample']].drop_duplicates().rename(columns={'spot_name': 'spot_names'})
    pipeline = ReductionPipeline(experiment, raw, (), archive,
        PipelineConfig(primary_68_standard=STANDARDS[0], session=FitSettings(method='mean')),
        build_diagnostic_plots=True)
    pipeline.cache.set(PipelineStage.RATIOS, {'signal': raw, 'plateau': raw})
    means = pipeline.run_spot_means()
    assert '208Pb/232Th' not in means
    assert '208Pb/232Th_age' not in means
    assert np.isfinite(means[RATIOS[:2]].to_numpy()).all()
    assert [notice.stage for notice in pipeline.notices] == ['downhole', 'session']
    pipeline.run_spot_means()
    assert len(pipeline.notices) == 2
    for run in (pipeline.run_downhole(), pipeline.run_session()):
        assert set(inline_correction_plots(run['correction_results'])) == set(RATIOS[:2])


@pytest.mark.parametrize('missing', ['absent', 'nan'])
def test_export_and_visualization_with_missing_th_pb(archive, tmp_path, missing):
    from test_export_table import synthetic_pipeline
    from UPbRPy.export_table import build_export_table, write_export_csv
    from UPbRPy.visualization import plot_series
    pipeline = synthetic_pipeline()
    pipeline.config = replace(pipeline.config, primary_68_standard=STANDARDS[0],
        primary_76_standard=STANDARDS[0], primary_82_standard=STANDARDS[0])
    final = pipeline.run_finalize()
    for frame in (final.parallel_results, final.selected_results):
        columns = [column for column in frame if column.startswith('208Pb/232Th')]
        if missing == 'absent':
            for column in columns:
                del frame[column]
        else:
            frame[columns] = np.nan
    table = build_export_table(pipeline)
    th_columns = [column for column in table.rows if column.startswith('208Pb/232Th')]
    assert table.rows[th_columns].isna().all().all()
    paths = write_export_csv(table, tmp_path / 'partial.csv')
    for path in paths:
        if path.suffix == '.csv':
            text = path.read_text()
            assert 'nan' not in text.lower()
    # A missing result is displayed as an empty series, not as zero-valued data.
    data = pd.DataFrame({'Time': [0., 1.], '208Pb/232Th': [np.nan, np.nan]})
    plot = plot_series([dict(data=data, y='208Pb/232Th')])
    assert not np.isfinite(plot.renderers[0].data_source.data['208Pb/232Th']).any()


def test_zimmer_citation_is_bundled():
    path = Path(__file__).parents[1] / 'UPbRPy/reference_materials/sources.toml'
    source = tomllib.loads(path.read_text())['sources']['zimmer2014']
    assert source['doi'] == '10.3390/min4020541'
    assert 'Kinman' in source['display'] and '541-552' in source['display']
