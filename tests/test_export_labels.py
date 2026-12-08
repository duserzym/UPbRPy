"""Explicit portable uncertainty names, compatibility and unchanged payloads."""
from dataclasses import replace
import io

import numpy as np
import pandas as pd
import pytest

from UPbRPy.export_labels import (
    export_uncertainty_frame, restore_uncertainty_names, uncertainty_export_name,
)
from UPbRPy.export_table import build_export_table, _primary_terms
from UPbRPy.pipeline import PipelineStage
from UPbRPy.results import assign_preferred_age, build_horstwood_table4
from UPbRPy.uncertainty import (
    UncertaintySettings, append_systematic_date_uncertainties, primary_reference_terms,
)
from test_export_table import synthetic_pipeline


@pytest.mark.parametrize('old,new,context', [
    ('206Pb/238U_2e', '206Pb/238U_2s_abs_incl_session_legacy', 'spot'),
    ('206Pb/238U_2e', '206Pb/238U_2s_abs_internal', 'depth'),
    ('206Pb/204Pb_2e', '206Pb/204Pb_2s_abs_internal', 'spot'),
    ('206Pb/238U_2e_no_calibration%', '206Pb/238U_2s_pct_internal', 'spot'),
    ('206Pb/238U_age_2e_with_calibration', '206Pb/238U_age_2s_abs_incl_session', 'spot'),
    ('206Pb/238U_fractionation_corrected_2e%', '206Pb/238U_fractionation_corrected_2s_pct_incl_session_legacy', 'depth'),
    ('206Pb/238U_207Pb_corrected_2e', '206Pb/238U_207Pb_corrected_2s_abs_incl_session_legacy', 'depth'),
    ('206Pb/238U_208Pb_corrected_2e', '206Pb/238U_208Pb_corrected_2s_abs_incl_session_legacy', 'depth'),
    ('206Pb/238U_baseline_2e', '206Pb/238U_baseline_2s_abs_baseline_only', 'depth'),
    ('disc_2e%', 'disc_2s_pct_incl_session', 'spot'),
    ('preferred_date_2e', 'preferred_date_2s_abs_incl_session', 'spot'),
    ('206Pb/238U_age_2e_decay_constants', '206Pb/238U_age_2s_abs_decay_only', 'spot'),
    ('U_95CI', 'U_95ci_abs_internal', 'spot'),
    ('U_2s', 'U_2s_abs_internal', 'depth'),
    ('206Pb/238U_session_correction_1s', '206Pb/238U_session_correction_1s_abs_session_scatter', 'spot'),
])
def test_names(old, new, context):
    assert uncertainty_export_name(old, context=context) == new


def test_selected_preferred_names_state_actual_budget():
    frame = pd.DataFrame({'preferred_date_2e': [2.]})
    frame.attrs = dict(reduction_decision={'include_calibration_uncertainty': False},
                       preferred_uses_selected_systematics=True,
                       uncertainty_settings=UncertaintySettings(propagate_decay_constants=True).to_dict())
    assert list(export_uncertainty_frame(frame)) == ['preferred_date_2s_abs_internal_selected_ref_decay']


@pytest.mark.parametrize('context', ['spot', 'depth'])
@pytest.mark.parametrize('method', ['207', '208'])
def test_common_pb_alias_and_both_budgets_round_trip(context, method):
    base = f'206Pb/238U_{method}Pb_corrected'
    frame = pd.DataFrame({base + '_2e' + suffix: [value, -0., np.nan, np.inf]
        for suffix, value in [('', 4.), ('_no_calibration', 2.), ('_with_calibration', 4.)]})
    exported = export_uncertainty_frame(frame, context=context)
    assert list(exported) == [base + '_2s_abs_' + budget
        for budget in ['incl_session_legacy', 'internal', 'incl_session']]
    assert exported.to_numpy().tobytes() == frame.to_numpy().tobytes()
    # No attrs or private rename map is needed to restore file headers.
    exported.attrs = {}
    pd.testing.assert_frame_equal(restore_uncertainty_names(exported, context=context), frame,
                                  check_exact=True)


@pytest.mark.parametrize('context', ['spot', 'depth'])
def test_round_trip_keeps_legacy_names_and_payload_bytes(context):
    columns = ['206Pb/238U_2e', '206Pb/238U_2e_no_calibration',
               '206Pb/238U_2e_with_calibration', '206Pb/238U_age_2e',
               '206Pb/238U_age_2e_no_calibration', '206Pb/238U_age_2e_with_calibration',
               '206Pb/204Pb_2e', 'preferred_date_2e', 'U_95CI', 'U_1s', 'U_2s']
    if context == 'depth':
        columns.remove('206Pb/238U_2e_no_calibration')
        columns.remove('206Pb/238U_2e_with_calibration')
    frame = pd.DataFrame({c: [1.234567890123456, -0., np.nan, np.inf] for c in columns})
    exported = export_uncertainty_frame(frame, context=context)
    # Compare the exact CSV payload, including NaN/inf and signed zero.
    assert exported.to_csv(index=False).split('\n', 1)[1] == frame.to_csv(index=False).split('\n', 1)[1]
    assert exported.to_numpy().tobytes() == frame.to_numpy().tobytes()
    pd.testing.assert_frame_equal(restore_uncertainty_names(exported, context=context), frame)
    pd.testing.assert_frame_equal(restore_uncertainty_names(frame, context=context), frame)


def test_preferred_reader_accepts_old_and_new_headers():
    old = pd.DataFrame({'206Pb/238U_age': [550.], '207Pb/206Pb_age': [560.],
                        '206Pb/238U_age_2e_with_calibration': [4.],
                        '207Pb/206Pb_age_2e_with_calibration': [5.]})
    new = pd.read_csv(io.StringIO(export_uncertainty_frame(old).to_csv(index=False)))
    expected = assign_preferred_age(old)
    pd.testing.assert_frame_equal(assign_preferred_age(new), expected)
    mixed = old.assign(**{'206Pb/238U_age_2s_abs_incl_session': 999.})
    assert assign_preferred_age(mixed).preferred_date_2e.iloc[0] == 4.


def test_selected_total_and_formatted_systematic_use_same_reference():
    pipeline = synthetic_pipeline()
    settings = UncertaintySettings(propagate_decay_constants=True, propagate_u238_u235=True,
        long_term_reproducibility_mode='user', long_term_reproducibility_relative_1s=.001)
    pipeline.config = replace(pipeline.config, uncertainty=settings)
    old_table = build_export_table(pipeline)
    original = pipeline.run_finalize().parallel_results
    reference = {k: v['relative_ratio_1s'] for k, v in primary_reference_terms(pipeline).items()}
    assert _primary_terms is primary_reference_terms
    result = append_systematic_date_uncertainties(original, settings, primary_reference_relative_1s=reference)
    without_reference = append_systematic_date_uncertainties(original, settings)
    for system in reference:
        base = system + '_age'
        chosen = old_table.rows[base + '_2e_sys'].notna()
        expected = result.set_index('spot_name')[base + '_2e_selected_systematic']
        np.testing.assert_allclose(expected.loc[old_table.rows.loc[chosen, 'spot_name']], old_table.rows.loc[chosen, base + '_2e_sys'])
        assert (result[base + '_2e_selected_systematic'] >= without_reference[base + '_2e_selected_systematic']).all()
    finalized = pipeline.run_finalize()
    finalized.parallel_results = assign_preferred_age(result, use_selected_systematics=True)
    finalized.selected_results = finalized.parallel_results.copy()
    pipeline.cache.set(PipelineStage.FINALIZE, finalized)
    new_table = build_export_table(pipeline)
    for system in reference:
        np.testing.assert_array_equal(new_table.rows[system + '_age_2e_sys'], old_table.rows[system + '_age_2e_sys'])
    horstwood = build_horstwood_table4(finalized)
    np.testing.assert_array_equal(horstwood['206Pb/238U date 2σ selected total (Ma)'], result['206Pb/238U_age_2e_selected_systematic'])
    np.testing.assert_array_equal(horstwood['Preferred date 2σ (Ma)'], finalized.parallel_results.preferred_date_2e)


@pytest.mark.parametrize('mode', ['none', 'user', 'secondary'])
def test_pipeline_supplies_shared_primary_terms_to_finalization_and_depth(mode, monkeypatch):
    pipeline = synthetic_pipeline()
    frame = pipeline.run_finalize().parallel_results.copy()
    frame["207Pb_corrected_age"] = np.nan
    frame["208Pb_corrected_age"] = np.nan
    pipeline.update_config(replace(pipeline.config, uncertainty=UncertaintySettings(
        propagate_decay_constants=True, long_term_reproducibility_mode=mode),
        concentration_standards=()),
        invalidate_from=PipelineStage.FINALIZE)
    # Keep this integration check over fixed synthetic spot results while
    # exercising the actual pipeline and finalization wiring for every mode.
    pipeline.run_spot_means = lambda: frame.copy()
    pipeline.run_session = lambda: {'plateau_corrected': frame.assign(Time=np.arange(len(frame)) * 10.), 'signal_corrected': frame, 'correction_results': {}}
    monkeypatch.setattr('UPbRPy.reduction.calc_depth_profile', lambda *args: frame.copy())
    actual = pipeline.run_finalize().parallel_results
    reference = {k: v['relative_ratio_1s'] for k, v in primary_reference_terms(pipeline).items()}
    expected = append_systematic_date_uncertainties(actual, pipeline.config.uncertainty,
        long_term_relative_1s=actual.attrs.get('long_term_reproducibility_relative_1s_used'),
        primary_reference_relative_1s=reference)
    np.testing.assert_array_equal(actual['206Pb/238U_age_2e_selected_systematic'],
                                  expected['206Pb/238U_age_2e_selected_systematic'])
    depth = pipeline.run_depth_profile()
    np.testing.assert_array_equal(depth['206Pb/238U_age_2e_selected_systematic'],
                                  actual['206Pb/238U_age_2e_selected_systematic'])


def test_missing_reference_does_not_invent_uncertainty():
    pipeline = synthetic_pipeline()
    pipeline.standard_archive = pipeline.standard_archive.copy()
    pipeline.standard_archive.loc['S513', '206Pb/238U*'] *= 1.01
    pipeline.standard_archive.loc['S513', '206Pb/238U_age'] *= 1.01
    terms = primary_reference_terms(pipeline)
    assert not terms['206Pb/238U']['available']
    assert terms['206Pb/238U']['relative_ratio_1s'] == 0.


def test_horstwood_labels_are_unique_and_idempotent():
    finalized = synthetic_pipeline().run_finalize()
    frame = build_horstwood_table4(finalized)
    explicit = export_uncertainty_frame(frame)
    assert explicit.columns.is_unique
    pd.testing.assert_frame_equal(export_uncertainty_frame(explicit), explicit)
    assert 'Preferred date 2σ abs incl. session (Ma)' in explicit


def test_reference_term_does_not_change_secondary_long_term_estimator():
    from UPbRPy.results import finalize_reduction_results

    pipeline = synthetic_pipeline()
    frame = pipeline.run_finalize().parallel_results.copy()
    frame['207Pb_corrected_age'] = np.nan
    frame['208Pb_corrected_age'] = np.nan
    extra = frame.loc[frame['sample'].eq('91500')].copy()
    extra['spot_name'] = '91500_extra'
    extra['206Pb/238U_age'] = 900.
    frame = pd.concat([frame, extra], ignore_index=True)
    settings = UncertaintySettings(propagate_decay_constants=True,
                                    long_term_reproducibility_mode='secondary')
    kwargs = dict(uncertainty_settings=settings, secondary_standard_names=('91500',),
                  accepted_secondary_ages={'91500': 1062.4})
    reference = {k: v['relative_ratio_1s'] for k, v in primary_reference_terms(pipeline).items()}
    before = finalize_reduction_results(frame, **kwargs)
    after = finalize_reduction_results(frame, primary_reference_relative_1s=reference, **kwargs)
    key = 'long_term_reproducibility_relative_1s_used'
    assert after.parallel_results.attrs[key] == before.parallel_results.attrs[key]
    column = '206Pb/238U_age_2e_selected_systematic'
    assert (after.parallel_results[column] > before.parallel_results[column]).all()


def test_formatted_discordance_error_is_absolute_percentage_points():
    from UPbRPy.export_table import column_heading

    table = build_export_table(synthetic_pipeline())
    column = next(c for c in table.columns if c.key == 'disc_2s_pct')
    assert '±2s abs internal (%)' in column_heading(column, ())
