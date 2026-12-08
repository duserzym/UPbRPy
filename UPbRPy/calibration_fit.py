"""Whole-primary-spot calibration jackknife, jointly refitting depth and drift.

Only marginal variances enter reports. Replicate fits retain the covariance
between the downhole curve and session normalization within each ratio.
"""
from __future__ import annotations

import hashlib
import pickle

import numpy as np
import pandas as pd

from .calibration import evaluate_correction_result
from .fractionation import (
    apply_DH_correction, calc_DH_fractionations_rad, calc_DH_fractionations_TW,
    calc_session_fractionation_rad, calc_session_fractionation_TW,
)
from .notices import ReductionNotice
from .ratios import aggregate_ratio
from .uncertainty import relative_time_by_spot


def jackknife_variance(values):
    """Absolute delete-one-group variance along axis zero (no missing replicates)."""
    values = np.asarray(values, dtype=float)
    n = len(values)
    return (n - 1) / n * np.sum((values - values.mean(axis=0)) ** 2, axis=0)


def _fit(pipeline, signal, plateau, *, fixed_downhole=None):
    config = pipeline.config
    names = (config.primary_68_standard, config.primary_76_standard,
             config.primary_82_standard)
    def primaries(frame):
        return [frame.loc[frame['sample'].eq(name)] for name in names]
    dh_options = dict(model=config.downhole.method, model_kwargs=config.downhole.options,
                      outlier_sigma=config.downhole.outlier_sigma,
                      ratio_aggregation=config.ratio_aggregation, build_plot=False)
    session_options = dict(config.session.options)
    degree = int(session_options.pop('degree', 2))
    f_options = dict(degree=degree, model=config.session.method,
                     model_kwargs=session_options, ratio_aggregation=config.ratio_aggregation,
                     build_plot=False)
    if config.common_pb_calibration == 'tera_wasserburg':
        dh = fixed_downhole if fixed_downhole is not None else calc_DH_fractionations_TW(
            *primaries(signal), pipeline.standard_archive, **dh_options)
        f = calc_session_fractionation_TW(
            *primaries(apply_DH_correction(plateau, dh)), pipeline.standard_archive, **f_options)
    else:
        dh = fixed_downhole if fixed_downhole is not None else calc_DH_fractionations_rad(
            primaries(signal)[0], pipeline.standard_archive,
            ratio_names=list(config.ratio_names), **dh_options)
        f = calc_session_fractionation_rad(
            apply_DH_correction(primaries(plateau)[0], dh), pipeline.standard_archive,
            ratio_names=list(config.ratio_names), **f_options)
    return dh, f


def _prediction_models(results):
    """Keep fitted evaluators, omitting pooled diagnostics from worker snapshots."""
    return {ratio: {key: value for key, value in result.items()
                    if key in {'predictor', 'interpolation', 'fit'}}
            for ratio, result in results.items()}


def calibration_fit_components(pipeline, downhole):
    """Return per-spot and per-signal-cycle absolute 1s jackknife components.

    Cache replicate models by primary data and calibration settings. Reporting choices and
    unknown-window changes do not require another primary calibration fit.
    A failed or undersized primary set yields NaN, never a partial jackknife.
    """
    config = pipeline.config
    raw = pipeline.run_ratios()
    ratios = list(downhole['correction_results'])
    standard_for = {r: config.primary_68_standard for r in ratios}
    if config.common_pb_calibration == 'tera_wasserburg':
        standard_for.update({'207Pb/206Pb': config.primary_76_standard,
                             '208Pb/232Th': config.primary_82_standard})
    primary_names = set(standard_for.values())
    signal = raw['signal'].loc[raw['signal']['sample'].isin(primary_names)]
    plateau = raw['plateau'].loc[raw['plateau']['sample'].isin(primary_names)]
    # Keep one session's replicate curves across edits to unknown windows and
    # reporting choices. Hash only primary inputs, references and fit settings.
    digest = hashlib.sha256()
    for frame in (signal, plateau, pipeline.standard_archive):
        digest.update(pd.util.hash_pandas_object(frame, index=False).values.tobytes())
        digest.update(str(tuple(frame.columns)).encode())
    digest.update(str(tuple(pipeline.standard_archive.index)).encode())
    digest.update(pickle.dumps((standard_for, config.downhole.to_dict(),
        config.session.to_dict(), config.common_pb_calibration, config.ratio_aggregation)))
    key = digest.hexdigest()
    cache = getattr(pipeline, '_calibration_fit_cache', {})
    pipeline._calibration_fit_cache = cache
    if key not in cache:
        groups = {}
        for standard in dict.fromkeys(standard_for.values()):
            names = signal.loc[signal['sample'].eq(standard), 'spot_name'].unique()
            names = [name for name in names if name in set(plateau['spot_name'])]
            replicates = []
            failure = None
            if len(names) >= 3:
                try:
                    for name in names:
                        s = signal.loc[signal['spot_name'].ne(name)]
                        p = plateau.loc[plateau['spot_name'].ne(name)]
                        dh, f = _fit(pipeline, s, p)
                        _, f_only = _fit(pipeline, s, p,
                                         fixed_downhole=downhole['correction_results'])
                        replicates.append(tuple(_prediction_models(models) for models in (dh, f, f_only)))
                except (ValueError, TypeError, RuntimeError, FloatingPointError, np.linalg.LinAlgError) as exc:
                    failure = f'{type(exc).__name__}: {exc}'
                    replicates = []
            else:
                failure = 'fewer than 3 primary spots'
            groups[standard] = dict(n=len(names), replicates=replicates, failure=failure)
        cache.clear()
        cache[key] = groups
    groups = cache[key]
    result = {'spot': {}, 'depth': {}, 'metadata': {}}
    for ratio in ratios:
        dependencies = [standard_for[ratio]]
        # Pb/Pb calibration also controls the TW projected Pb/U target.
        if config.common_pb_calibration == 'tera_wasserburg' and ratio == '206Pb/238U':
            dependencies = list(dict.fromkeys([*dependencies, config.primary_76_standard]))
        failures = [groups[s]['failure'] for s in dependencies if groups[s]['failure']]
        status = '; '.join(failures) if failures else 'ok'
        result['metadata'][ratio] = dict(method='delete-one-primary-spot jackknife',
            primary_counts={s: groups[s]['n'] for s in dependencies}, status=status,
            fallback=bool(failures), propagate_calibration_fit=True)
        if failures:
            pipeline.notices.append(ReductionNotice('session', 'calibration_fit_unavailable',
                f'{ratio}: calibration-fit uncertainty unavailable ({status}); '
                'using internal plus session scatter budget.'))
        for region, product in [('plateau', 'spot'), ('signal', 'depth')]:
            frame = raw[region]
            relative = relative_time_by_spot(frame)
            times = frame['Time'].to_numpy(dtype=float)
            values = frame[ratio].to_numpy(dtype=float)
            indices = frame.groupby('spot_name', sort=False).indices
            totals = {k: [] for k in ('joint', 'session_only', 'downhole_effect')}
            c0 = evaluate_correction_result(downhole['correction_results'][ratio], relative)
            for standard in dependencies:
                curves, factors, fixed_factors = [], [], []
                for dh, f, fo in groups[standard]['replicates']:
                    try:
                        c = evaluate_correction_result(dh[ratio], relative)
                        factor = evaluate_correction_result(f[ratio], times)
                        factor_only = evaluate_correction_result(fo[ratio], times)
                    except (ValueError, RuntimeError, FloatingPointError) as exc:
                        failures.append(f'replicate prediction failed: {exc}')
                        break
                    if not all(np.isfinite(x).all() for x in (c, c0, factor, factor_only)):
                        failures.append('nonfinite replicate calibration prediction')
                    curves.append(c)
                    factors.append(factor)
                    fixed_factors.append(factor_only)
                if not curves:
                    continue
                # Apply all alternative curves to the complete cycle array in
                # one broadcast, then aggregate spots across the replicate axis.
                joint = values[None, :] * np.stack(curves) * np.stack(factors)
                session_only = (values * c0)[None, :] * np.stack(fixed_factors)
                if product == 'spot':
                    joint = np.stack([aggregate_ratio(joint[:, ix], config.ratio_aggregation, axis=1)
                                      for ix in indices.values()], axis=1)
                    session_only = np.stack([aggregate_ratio(session_only[:, ix], config.ratio_aggregation, axis=1)
                                             for ix in indices.values()], axis=1)
                for component, samples in [('joint', joint), ('session_only', session_only),
                                           ('downhole_effect', joint - session_only)]:
                    totals[component].append(jackknife_variance(samples))
            size = len(indices) if product == 'spot' else len(frame)
            components = {k: (np.full(size, np.nan) if failures else np.sqrt(np.sum(v, axis=0)))
                          for k, v in totals.items()}
            if product == 'spot':
                components = {k: dict(zip(indices, v)) for k, v in components.items()}
            result[product][ratio] = components
        if failures and not result['metadata'][ratio]['fallback']:
            record = result['metadata'][ratio]
            record.update(status='; '.join(dict.fromkeys(failures)), fallback=True)
            for product in ('spot', 'depth'):
                for component in result[product][ratio].values():
                    if isinstance(component, dict):
                        component.update(dict.fromkeys(component, np.nan))
                    else:
                        component[:] = np.nan
            pipeline.notices.append(ReductionNotice('session', 'calibration_fit_unavailable',
                f"{ratio}: {record['status']}; using internal plus session scatter budget."))
    return result
