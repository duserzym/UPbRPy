"""Synthetic checks of whole-primary-spot joint calibration propagation."""
from dataclasses import replace
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from UPbRPy.calibration_fit import jackknife_variance
from UPbRPy.export_labels import export_uncertainty_frame, restore_uncertainty_names
from UPbRPy.pipeline import PipelineConfig, FitSettings, ReductionPipeline, PipelineStage, pipeline_config_from_dict
from UPbRPy.standards import build_standard_archive, load_standard_measurements

standard_archive = build_standard_archive(load_standard_measurements(overlay=None))
from UPbRPy.uncertainty import UncertaintySettings
from test_counting_dwell import _synthetic_spot, CHANNELS

R = '206Pb/238U'


def synthetic_session(n_primary=4, n_unknown=1, cycles=30, enabled=None, tw=False):
    dwell = dict(zip(CHANNELS, (.02, .02, .075, .07, .05, .015, .03)))
    dwell['29Si'] = .01
    channels = (*CHANNELS, '29Si')
    records = [('S513', i) for i in range(n_primary)]
    if tw:
        records += [(s, i) for s in ('NIST612', '91500') for i in range(n_primary)]
    records += [('Unknown', i) for i in range(n_unknown)]
    windows, frames = [], []
    for i, (sample, number) in enumerate(records):
        _, frame, _ = _synthetic_spot(dwell, n_sweeps=cycles, seed=7+i)
        start, name = i * (cycles+80.), f'{sample}_{i}'
        frame['sample'], frame['spot_name'] = sample, name
        t = frame['Time'].to_numpy() - 5
        on = t >= 0
        frame.loc[on, '206Pb'] *= (1 + .012 * np.sin(number + 1)) / (1 + .0015*t[on] + .0004*np.cos(number)*(t[on]-cycles/2))
        rng = np.random.default_rng(100+i)
        frame['29Si'] = np.r_[np.zeros(5), rng.poisson(2000., cycles)] / dwell['29Si']
        for channel in channels:
            frame[channel] += rng.poisson(5., len(frame)) / dwell[channel]
        frame['Time'] += start
        frames.append(frame)
        windows.append(dict(spot_names=name, sample=sample, spot_starting_times=start,
            baseline_start_times=start, baseline_end_times=start+5,
            signal_start_times=start+5, signal_end_times=start+cycles+4,
            plateau_start_times=start+(5+cycles//2 if sample == 'Unknown' else 5),
            plateau_end_times=start+cycles+5))
    experiment = pd.DataFrame(windows)
    experiment.attrs['counting_dwell'] = {'dwell_s': dwell, 'source': dict.fromkeys(channels, 'synthetic')}
    config = PipelineConfig(primary_channel='29Si', primary_68_standard='S513',
        primary_76_standard='NIST612' if tw else 'S513', primary_82_standard='91500' if tw else 'S513',
        common_pb_calibration='tera_wasserburg' if tw else 'radiogenic',
        downhole=FitSettings(method='linear', outlier_sigma=None), session=FitSettings(method='mean'),
        uncertainty=UncertaintySettings() if enabled is None else UncertaintySettings(propagate_calibration_fit=enabled))
    return ReductionPipeline(experiment, pd.concat(frames, ignore_index=True), channels,
        standard_archive, config, build_diagnostic_plots=False)


@pytest.mark.parametrize('tw', [False, True])
def test_joint_jackknife_matches_independent_full_pipeline_refits(tw):
    pipeline = synthetic_session(n_primary=3 if tw else 4, tw=tw, enabled=True)
    means = pipeline.run_spot_means().set_index('spot_name')
    depth = pipeline.run_depth_profile()
    unknown = means.index[-1]
    mean_variances, cycle_variances = [], []
    dependencies = pipeline.run_session()['calibration_fit']['metadata'][R]['primary_counts']
    for standard in dependencies:
        names = pipeline.experiment.loc[lambda x: x['sample'].eq(standard), 'spot_names']
        predictions, cycles = [], []
        for omitted in names:
            experiment = pipeline.experiment.loc[pipeline.experiment['spot_names'].ne(omitted)].copy()
            data = pipeline.total_data.loc[pipeline.total_data['spot_name'].ne(omitted)].copy()
            replica = ReductionPipeline(experiment, data, pipeline.channels, standard_archive,
                replace(pipeline.config, uncertainty=UncertaintySettings(propagate_calibration_fit=False)),
                build_diagnostic_plots=False)
            predictions.append(replica.run_spot_means().set_index('spot_name').loc[unknown, R])
            cycles.append(replica.run_session()['signal_corrected'].loc[lambda x: x.spot_name.eq(unknown), R+'_fractionation_corrected'].to_numpy())
        mean_variances.append(jackknife_variance(predictions))
        cycle_variances.append(jackknife_variance(cycles))
    assert means.loc[unknown, R+'_2e_calibration_fit'] == pytest.approx(2*np.sqrt(np.sum(mean_variances)), rel=1e-11)
    np.testing.assert_allclose(depth.loc[depth.spot_name.eq(unknown), R+'_fractionation_corrected_2e_calibration_fit'],
                               2*np.sqrt(np.sum(cycle_variances, axis=0)), rtol=1e-11)


def assert_existing_columns_identical(off, on):
    pd.testing.assert_frame_equal(on[list(off)], off, check_exact=True)
    assert on[list(off)].to_csv(index=False).encode() == off.to_csv(index=False).encode()
    # Also check raw IEEE bytes, including signed zeros and NaN payloads.
    for column in off.select_dtypes(include='number'):
        assert on[column].to_numpy().tobytes() == off[column].to_numpy().tobytes(), column


def test_on_preserves_every_existing_column_adds_joint_once_and_maps_dates():
    off, on = synthetic_session(enabled=False), synthetic_session(enabled=True)
    a, b = off.run_spot_means(), on.run_spot_means()
    assert_existing_columns_identical(a, b)
    for ratio in off.config.ratio_names:
        np.testing.assert_allclose(b[ratio+'_2e_with_calibration_downhole']**2,
            a[ratio+'_2e_with_calibration']**2 + b[ratio+'_2e_calibration_fit']**2, rtol=1e-13)
    from UPbRPy.constants import lambda_238
    derivative = 1 / (lambda_238 * (1+b[R]) * 1e6)
    np.testing.assert_allclose(b[R+'_age_2e_with_calibration_downhole']**2-a[R+'_age_2e_with_calibration']**2,
        (b[R+'_2e_calibration_fit']*derivative)**2, rtol=1e-12)
    d0, d1 = off.run_depth_profile(), on.run_depth_profile()
    base = R+'_fractionation_corrected'
    assert_existing_columns_identical(d0, d1)
    np.testing.assert_allclose(d1[base+'_2e_with_calibration_downhole']**2,
        d0[base+'_2e_with_calibration']**2 + d1[base+'_2e_calibration_fit']**2)
    pd.testing.assert_series_equal(d0[base+'_2e_no_calibration'], d1[base+'_2e_no_calibration'], check_exact=True)


def test_too_few_primaries_falls_back_with_nan_and_notice():
    on, off = synthetic_session(n_primary=2, enabled=True), synthetic_session(n_primary=2, enabled=False)
    a, b = off.run_spot_means(), on.run_spot_means()
    assert b[R+'_2e_calibration_fit'].isna().all()
    assert b[R+'_calibration_fit_fallback'].all()
    pd.testing.assert_series_equal(a[R+'_2e_with_calibration'], b[R+'_2e_with_calibration'], check_exact=True)
    da, db = off.run_depth_profile(), on.run_depth_profile()
    pd.testing.assert_series_equal(da[R+'_fractionation_corrected_2e_with_calibration'],
        db[R+'_fractionation_corrected_2e_with_calibration'], check_exact=True)
    assert any('fewer than 3' in n.message for n in on.notices)
    assert on.manifest()['metadata']['calibration_fit'][R]['fallback']


def test_tw_uses_separate_primary_sets():
    pipeline = synthetic_session(n_primary=3, tw=True, enabled=True)
    means = pipeline.run_spot_means()
    metadata = pipeline.run_session()['calibration_fit']['metadata']
    assert metadata[R]['primary_counts'] == {'S513': 3, 'NIST612': 3}
    assert metadata['207Pb/206Pb']['primary_counts'] == {'NIST612': 3}
    assert metadata['208Pb/232Th']['primary_counts'] == {'91500': 3}
    assert np.isfinite(means[R+'_2e_calibration_fit']).all()


def test_headers_settings_old_project_default_and_curve_cache():
    pipeline = synthetic_session(enabled=True)
    for context, frame in [('spot', pipeline.run_spot_means()), ('depth', pipeline.run_depth_profile())]:
        portable = export_uncertainty_frame(frame, context=context)
        assert portable.columns.is_unique
        assert any(c.endswith('_2s_abs_calibration_fit') for c in portable)
        pd.testing.assert_frame_equal(restore_uncertainty_names(portable, context=context), frame, check_exact=True)
    saved = pipeline.config.to_dict()
    saved['uncertainty'].pop('propagate_calibration_fit')
    assert not pipeline_config_from_dict(saved).uncertainty.propagate_calibration_fit
    saved['uncertainty']['propagate_calibration_fit'] = False
    assert not pipeline_config_from_dict(saved).uncertainty.propagate_calibration_fit
    cached = next(iter(pipeline._calibration_fit_cache.values()))
    for group in cached.values():
        for replicate in group['replicates']:
            for models in replicate:
                for model in models.values():
                    assert set(model) <= {'predictor', 'interpolation', 'fit'}
    experiment = pipeline.experiment.copy()
    experiment.loc[experiment['sample'].eq('Unknown'), 'plateau_start_times'] += 1
    pipeline.update_experiment(experiment)
    pipeline.run_spot_means()
    assert next(iter(pipeline._calibration_fit_cache.values())) is cached


def numeric_bits(frame):
    return {c: [float(x).hex() for x in frame[c]] for c in frame.select_dtypes(include='number')}


def test_default_matches_017_numerical_golden_without_jackknife(monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail('default OFF must not compute the jackknife')
    monkeypatch.setattr('UPbRPy.calibration_fit.calibration_fit_components', fail)
    pipeline = synthetic_session()
    assert not pipeline.config.uncertainty.propagate_calibration_fit
    expected = json.loads((Path(__file__).parent/'fixtures/calibration_fit_off.json').read_text())
    actual = pipeline.run_spot_means().select_dtypes(include='number')
    assert list(actual) == list(expected['spot'])
    for column, values in expected['spot'].items():
        # Decode the unchanged hexadecimal golden; allow only numerical roundoff.
        np.testing.assert_allclose(actual[column], [float.fromhex(v) for v in values],
                                   rtol=1e-12, atol=1e-14, err_msg=column)
    # The numeric companion is authenticated by the original raw IEEE digest.
    import hashlib
    spot = pipeline.run_spot_means().copy()
    spot['Th/U'] = .5  # synthetic input for optional common-Pb finalization
    pipeline.cache.set(PipelineStage.SPOT_MEANS, spot)
    for frame in (spot, pipeline.run_depth_profile(),
                  pipeline.run_finalize().parallel_results):
        assert not any(token in c for c in frame for token in
                       ('calibration_fit', 'session_fit', 'downhole_fit', 'with_calibration_downhole'))
    assert 'calibration_fit' not in pipeline.run_session()
    depth = pipeline.run_depth_profile().select_dtypes(include='number')
    with np.load(Path(__file__).parent/'fixtures/calibration_fit_off_depth.npz') as reference:
        values = reference['values']
        assert hashlib.sha256(values.tobytes()).hexdigest() == expected['depth_sha256']
        assert list(depth) == list(reference['columns'])
        np.testing.assert_allclose(depth.to_numpy(), values, rtol=1e-12, atol=1e-14)


def test_linear_jackknife_matches_analytic_coefficient_covariance():
    # Independent spot offsets shared across all cycles yield a linear fit whose
    # mean-curve intercept SE is exactly the ordinary least-squares mean SE.
    from UPbRPy.fractionation import calc_DH_dynamic_fractionation
    n, t = 20, np.arange(12.)
    offsets = .01*np.sin(np.arange(n))
    slopes = .0002*np.cos(np.arange(n))
    def fit(indices):
        frames = [pd.DataFrame(dict(spot_name=f'RM_{i}', sample='S513', Time=100*i+t,
            relative_time=t, measured=np.ones(len(t)), target=1+(.002+slopes[i])*t+offsets[i])) for i in indices]
        return calc_DH_dynamic_fractionation(pd.concat(frames), 'measured', 'target',
            return_metadata=True, correction_model='linear', outlier_sigma=None, build_plot=False)[1](t)
    predictions = [fit([i for i in range(n) if i != omitted]) for omitted in range(n)]
    design = np.column_stack([np.ones(len(t)), t])
    coefficient_covariance = np.cov(np.stack([offsets, slopes]), ddof=1)/n
    expected = np.einsum('ij,jk,ik->i', design, coefficient_covariance, design)
    np.testing.assert_allclose(jackknife_variance(predictions), expected, rtol=1e-10)


@pytest.mark.parametrize('method,options', [('mean', {}), ('linear', {}),
    ('polynomial', {'degree': 2}), ('orthogonal_polynomial', {'degree': 2}),
    ('exponential', {}), ('spline', {}), ('running_mean', {})])
@pytest.mark.parametrize('aggregation', ['arithmetic', 'logratio'])
def test_model_and_aggregation_settings_are_used(method, options, aggregation):
    pipeline = synthetic_session(n_primary=5, enabled=True)
    pipeline.update_config(replace(pipeline.config, ratio_aggregation=aggregation,
        downhole=FitSettings(method=method, options=options, outlier_sigma=5.),
        session=FitSettings(method='linear')), invalidate_from=PipelineStage.DOWNHOLE)
    means = pipeline.run_spot_means()
    assert np.isfinite(means[R+'_2e_calibration_fit']).all()


def custom_linear(x, slope, intercept):
    return slope*x + intercept


def test_callable_models_and_failed_refit_fallback(monkeypatch):
    pipeline = synthetic_session(enabled=True)
    pipeline.update_config(replace(pipeline.config,
        downhole=FitSettings(method=custom_linear), session=FitSettings(method=custom_linear)),
        invalidate_from=PipelineStage.DOWNHOLE)
    assert np.isfinite(pipeline.run_spot_means()[R+'_2e_calibration_fit']).all()
    failed = synthetic_session(enabled=True)
    def fail(*args, **kwargs):
        raise ValueError('synthetic refit failure')
    monkeypatch.setattr('UPbRPy.calibration_fit._fit', fail)
    means = failed.run_spot_means()
    assert means[R+'_calibration_fit_fallback'].all()
    assert 'synthetic refit failure' in failed.manifest()['metadata']['calibration_fit'][R]['status']


@pytest.mark.parametrize('enabled', [False, True])
def test_project_and_gui_setting_persistence(tmp_path, enabled):
    from GUI.state import ReductionSession
    from GUI.services import pipeline_config_from_session
    from GUI.workflows import get_workflow_preset
    from UPbRPy.project import write_reduction_project, read_reduction_project
    pipeline = synthetic_session(enabled=enabled)
    pipeline.source_directory = tmp_path
    path = write_reduction_project(pipeline, tmp_path/'calibration.upbr')
    document = read_reduction_project(path)
    restored = pipeline_config_from_dict(document['pipeline']['config'],
        saved_schema=document['pipeline']['settings_schema'])
    assert restored.uncertainty.propagate_calibration_fit is enabled
    session = ReductionSession(propagate_calibration_fit=enabled)
    config = pipeline_config_from_session(session, get_workflow_preset('zircon'))
    assert config.uncertainty.propagate_calibration_fit is enabled
    assert ReductionSession().propagate_calibration_fit is False


def test_joint_term_only_in_explicit_publication_columns_leaves_totals_unchanged():
    from UPbRPy.export_table import build_export_table
    from UPbRPy.results import build_publication_tables
    outputs = []
    for enabled in (False, True):
        p = synthetic_session(enabled=enabled)
        p.update_config(replace(p.config,
            uncertainty=replace(p.config.uncertainty, propagate_decay_constants=True, propagate_u238_u235=True),
            decision=replace(p.config.decision, age_transition_ma=1e9)), invalidate_from=PipelineStage.SESSION)
        frame = p.run_spot_means().copy()
        # An explicit synthetic Th/U supplies the optional common-Pb branches;
        # no concentration measurements or database are involved in this test.
        frame['Th/U'] = .5
        p.cache.set(PipelineStage.SPOT_MEANS, frame)
        finalized = p.run_finalize()
        outputs.append((p, finalized.parallel_results, build_export_table(p), build_publication_tables(finalized)))
    off, on = outputs
    a, b = off[1], on[1]
    assert_existing_columns_identical(a, b)
    for name in off[3]:
        if name == 'Methods':
            continue  # records the setting, not result columns
        assert_existing_columns_identical(off[3][name], on[3][name])
    for name in ('Parallel audit',):
        np.testing.assert_array_equal(on[3][name][R+'_2e_with_calibration_downhole'],
                                      b[R+'_2e_with_calibration_downhole'])
        assert R+'_2e_calibration_fit' in on[3][name]
    np.testing.assert_array_equal(on[3]['Horstwood Table 4'][R+' 2σ incl. session + downhole'],
                                  b[R+'_2e_with_calibration_downhole'])
    assert_existing_columns_identical(off[2].rows, on[2].rows)
    assert_existing_columns_identical(off[2].sample_summaries, on[2].sample_summaries)
    from UPbRPy.export_table import column_heading
    old_headers = [column_heading(replace(c, footnotes=()), ()) for c in off[2].columns]
    headers = [column_heading(replace(c, footnotes=()), ()) for c in on[2].columns]
    assert set(old_headers).issubset(headers)
    new_headers = [column_heading(replace(c, footnotes=()), ()) for c in on[2].columns
                   if c.key not in {old.key for old in off[2].columns}]
    assert len(new_headers) == len(set(new_headers))
    assert not set(new_headers).intersection(old_headers)
    assert any('incl. session + downhole' in h for h in headers)
    for key in set(b) - set(a):
        assert any(token in key for token in ('with_calibration_downhole', 'calibration_fit', 'session_fit', 'downhole_fit'))


@pytest.mark.parametrize('tw', [False, True])
@pytest.mark.parametrize('method', ['none', '204', '207', '208'])
def test_all_result_csv_columns_unchanged_with_option_on(tw, method):
    from UPbRPy.results import build_publication_tables
    outputs = []
    for enabled in (False, True):
        p = synthetic_session(enabled=enabled, tw=tw, n_primary=3)
        p.update_config(replace(p.config, decision=replace(p.config.decision, common_pb_method=method)),
                        invalidate_from=PipelineStage.FINALIZE)
        frame = p.run_spot_means().copy()
        frame['Th/U'] = .5
        p.cache.set(PipelineStage.SPOT_MEANS, frame)
        finalized = p.run_finalize()
        outputs.append({'spot': frame, 'depth': p.run_depth_profile(),
            **build_publication_tables(finalized, depth_profile=p.run_depth_profile())})
    for name, off in outputs[0].items():
        if name == 'Methods':
            continue
        on = outputs[1][name]
        assert_existing_columns_identical(off, on)
        context = 'depth' if name in ('depth', 'Depth profiles') else 'spot'
        assert_existing_columns_identical(export_uncertainty_frame(off, context=context),
                                          export_uncertainty_frame(on, context=context))


def test_nonfinite_prediction_is_a_reported_fallback(monkeypatch):
    import UPbRPy.calibration_fit as module
    original = module._fit
    def nonfinite(*args, **kwargs):
        dh, f = original(*args, **kwargs)
        f[R]['predictor'] = lambda t: np.full(np.shape(t), np.nan)
        return dh, f
    monkeypatch.setattr(module, '_fit', nonfinite)
    pipeline = synthetic_session(enabled=True)
    means = pipeline.run_spot_means()
    assert means[R+'_2e_calibration_fit'].isna().all()
    assert pipeline.manifest()['metadata']['calibration_fit'][R]['fallback']
    assert any('nonfinite' in notice.message for notice in pipeline.notices)


def test_every_workflow_preset_and_new_gui_state_default_off():
    from GUI.state import ReductionSession
    from GUI.services import pipeline_config_from_session
    from GUI.workflows import WORKFLOW_PRESETS

    assert not UncertaintySettings().propagate_calibration_fit
    assert not PipelineConfig().uncertainty.propagate_calibration_fit
    for preset in WORKFLOW_PRESETS.values():
        session = ReductionSession()
        assert not session.propagate_calibration_fit
        assert not pipeline_config_from_session(session, preset).uncertainty.propagate_calibration_fit


@pytest.mark.parametrize('depth', [False, True])
def test_derived_inclusive_errors_and_percent_units(depth):
    p = synthetic_session(enabled=True)
    frame = p.run_depth_profile() if depth else p.run_spot_means()
    suffix = '_fractionation_corrected' if depth else ''
    ratios = ('206Pb/238U', '207Pb/206Pb')
    new = '_2e_with_calibration_downhole'
    base = '207Pb/235U' + suffix
    added = sum((frame[r+suffix+'_2e_calibration_fit']/frame[r+suffix])**2 for r in ratios)
    np.testing.assert_allclose(frame[base+new]**2,
        frame[base+'_2e_with_calibration']**2 + frame[base]**2*added, rtol=1e-13)
    np.testing.assert_allclose(frame['238U/206Pb'+suffix+new],
        frame[R+suffix+new]/frame[R+suffix]**2, rtol=1e-13)
    for c in frame:
        if c.endswith(new):
            quantity = c.removesuffix(new)
            np.testing.assert_allclose(frame[c+'%'], frame[c]/frame[quantity]*100)


def test_common_pb_explicit_date_uses_inclusive_ratio_errors():
    from UPbRPy.isochron import apply_common_pb_corrections, age_207_corrected_uncertainty
    frame = synthetic_session(enabled=True).run_spot_means().copy()
    frame['Th/U'] = .5
    result = apply_common_pb_corrections(frame)
    for i, row in result.iterrows():
        expected = 2 * age_207_corrected_uncertainty(
            row['207Pb_corrected_age'], row[R], row[R+'_2e_with_calibration_downhole']/2,
            row['207Pb/206Pb'], row['207Pb/206Pb_2e_with_calibration_downhole']/2,
            row['207Pb_correction_common_207Pb/206Pb'], .001)
        assert row['207Pb_corrected_age_2e_with_calibration_downhole'] == pytest.approx(expected)


def test_inclusive_date_error_retains_negative_apparent_dates():
    from UPbRPy.calibration_fit import _append_downhole_budget
    from UPbRPy.age import calc_68_date, calc_68_date_uncertainty
    frame = pd.DataFrame({R: [-.01], R+'_age': calc_68_date([-.01]),
        R+'_2e_with_calibration': [.001], R+'_2e_calibration_fit': [.002]})
    result = _append_downhole_budget(frame)
    expected = calc_68_date_uncertainty([-.01], [np.hypot(.001, .002)])
    np.testing.assert_allclose(result[R+'_age_2e_with_calibration_downhole'], expected)
