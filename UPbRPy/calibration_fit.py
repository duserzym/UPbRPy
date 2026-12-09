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


def _append_downhole_budget(frame, *, depth=False):
    """Append an opt-in budget without changing any session-only result.

    The joint jackknife includes downhole and session fit covariance within
    each ratio. Derived 207/235 errors retain the independent cross-ratio
    approximation; cross-ratio calibration covariance is not available.
    Nonfinite fit estimates contribute zero and retain their fallback flags.
    """
    from .age import (calc_68_date_uncertainty, calc_75_date_uncertainty,
                      calc_76_date_uncertainty, calc_82_date_uncertainty,
                      propagate_reciprocal_uncertainty)

    suffix = "_fractionation_corrected" if depth else ""
    extra = {}
    errors = {}
    for ratio in ("206Pb/238U", "207Pb/206Pb", "208Pb/232Th"):
        base = ratio + suffix
        component = base + "_2e_calibration_fit"
        if component not in frame:
            continue
        fit = frame[component].to_numpy(dtype=float)
        fit = np.where(np.isfinite(fit), fit, 0.)
        errors[ratio] = np.sqrt(frame[base + "_2e_with_calibration"]**2 + fit**2)
    if not errors:
        return frame
    if {"206Pb/238U", "207Pb/206Pb"}.issubset(errors):
        added = sum(
            (np.where(np.isfinite(frame[r + suffix + "_2e_calibration_fit"]),
                      frame[r + suffix + "_2e_calibration_fit"], 0.)
             / frame[r + suffix])**2
            for r in ("206Pb/238U", "207Pb/206Pb"))
        base = "207Pb/235U" + suffix
        errors["207Pb/235U"] = np.sqrt(
            frame[base + "_2e_with_calibration"]**2 + frame[base]**2 * added)
        errors["238U/206Pb"] = propagate_reciprocal_uncertainty(
            frame["206Pb/238U" + suffix], errors["206Pb/238U"])
    date_functions = {"206Pb/238U": calc_68_date_uncertainty,
                      "207Pb/235U": calc_75_date_uncertainty,
                      "207Pb/206Pb": calc_76_date_uncertainty,
                      "208Pb/232Th": calc_82_date_uncertainty}
    for ratio, error in errors.items():
        base = ratio + suffix
        key = base + "_2e_with_calibration_downhole"
        extra[key] = error
        extra[key + "%"] = error / frame[base] * 100
        age = ratio + "_age"
        if age not in frame or ratio not in date_functions:
            continue
        values = frame[base].to_numpy(dtype=float)
        valid = np.isfinite(values)
        if ratio == "207Pb/206Pb":
            valid &= values > 0
        date_error = np.full(len(frame), np.nan)
        date_error[valid] = date_functions[ratio](values[valid], np.asarray(error)[valid])
        key = age + "_2e_with_calibration_downhole"
        extra[key] = date_error
        extra[key + "%"] = date_error / frame[age] * 100
    result = pd.concat([frame, pd.DataFrame(extra, index=frame.index)], axis=1)
    result.attrs = dict(frame.attrs)
    return result


def _common_pb_downhole_budget(data, options):
    """Propagate the explicit extra budget with the same common-Pb equations.

    Evaluate the session-only result first, then retain only new uncertainty
    columns from the independent downhole-inclusive calculation. No values,
    flags, selected totals or preferred errors are replaced.
    """
    from .isochron import apply_common_pb_corrections

    token = "_2e_with_calibration_downhole"
    columns = [c for c in data if token in c]
    session_only = data.drop(columns=columns)
    result = apply_common_pb_corrections(session_only, **options)
    inclusive = session_only.copy()
    for column in columns:
        legacy = column.replace(token, "_2e_with_calibration")
        inclusive[legacy] = data[column]
        # 207/208-method solvers consume the historical session alias.
        alias = column.replace(token, "_2e")
        if alias in inclusive:
            inclusive[alias] = data[column]
    propagated = apply_common_pb_corrections(inclusive, **options)
    extra = {c: data[c] for c in columns}
    for column in propagated:
        if "_2e_with_calibration" not in column or column in session_only:
            continue
        new = column.replace("_2e_with_calibration", token)
        extra[new] = propagated[column]
        if not column.endswith("%"):
            base = column.removesuffix("_2e_with_calibration")
            extra[new + "%"] = propagated[column] / propagated[base] * 100
    output = pd.concat([result, pd.DataFrame(extra, index=data.index)], axis=1)
    output.attrs = dict(result.attrs)
    return output
