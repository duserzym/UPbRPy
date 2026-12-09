# Downhole correction

![Downhole correction in UPbRPy Studio](../assets/screenshots/07-downhole-correction.png)

## What this step does

Stacks primary-standard ratios by position in the ablation and estimates their
within-spot fractionation trend. This correction precedes the session drift fit.

## Controls

Confirm the primary references for Pb/U, Pb/Pb and Th/Pb in **Calibration**.
Run **Downhole correction** and inspect the **Downhole** view. The fit selector
offers pointwise mean, interpolated, linear, exponential, cubic spline,
running mean and polynomial methods. Method-specific controls include window
length and polynomial degree; the outlier threshold controls fit rejection.

## What to check

Use an appropriate primary reference measured during the session. Compare the
fit with the observed sweeps, including the start and end of the selected
interval. A curve that follows isolated spikes or extrapolates poorly calls
for reviewing the windows or model. Keep secondary references independent for
later assessment.

## Calibration-fit uncertainty

Downhole-fractionation and calibration-fit uncertainty are treated as systematic
and are not propagated by default (`uncertainty.propagate_calibration_fit = false`).
Studio's **Propagate calibration-fit uncertainty** option exports them in separate
`incl_session_downhole` errors when turned on. With it off, values and result columns
match 0.1.17, and no jackknife is computed. The `calibration_fit`, `session_fit`,
`downhole_fit`, `*_calibration_fit_fallback` and all `incl_session_downhole`
columns are omitted entirely.
Older files open with it off. Schema 3 (0.1.18) files reset a saved ON to OFF
with a one-line notice; schema 4 onward preserves an explicit ON. Projects and
export metadata/README record the choice.

When the option is on, the new `incl_session_downhole` 1s budget is
`sqrt(internal² + (R*sF/F)² + fit²)`. Whole-primary-spot deletion jointly refits
C(t) and F with the selected models, aggregation, rejection and weights.
Population scatter describes a spot about the calibration; fit SE describes the
calibration mean: prediction variance = scatter² + fit-SE². Internal errors and
sF are unchanged. Existing `incl_session` errors, selected totals, full systematic
totals and preferred-date errors exclude the fit term and remain unchanged.

`R_2s_abs_calibration_fit` and `_2s_pct_calibration_fit` expose the joint term;
depth uses `R_fractionation_corrected`. `session_fit` (fixed C) and `downhole_fit`
(joint minus fixed-C replicate predictions with F refitted) are diagnostics,
not extra budget terms. Their covariance prevents adding their variances.
Fewer than three primaries or failed refits produce NaN, a fallback flag and a
warning; the old budget is retained. Primary counts/status are in the manifest.

See the [method and complete header contract](../uncertainty_and_publication_exports.md#calibration-fit-uncertainty).

The explicit extra budget uses engine suffixes
`_2e_with_calibration_downhole` and `_2e_with_calibration_downhole%`, exported as
`_2s_abs_incl_session_downhole` and `_2s_pct_incl_session_downhole`.
Spot quantities are `R` and `R_age`; depth quantities are
`R_fractionation_corrected` and `R_age`. Ratio absolute errors are dimensionless;
date absolute errors are Ma; `pct` is relative percent. Derived 207Pb/235U and
reciprocal 238U/206Pb ratios and applicable common-Pb-corrected ratios/dates use
the same explicit suffix. Cross-ratio calibration covariance is not available;
derived errors retain the existing independent-ratio approximation.
Horstwood headings say **2σ abs incl. session + downhole**; formatted headings
say **±2s abs incl. session + downhole** (or **±2s % incl. session + downhole**).
Existing `incl_session` / `incl_session_legacy`, Horstwood **incl. session**,
formatted **±2s-sys full systematic**, selected totals and preferred-date errors
keep their 0.1.17 meaning and values even when the option is ON. No additional
full/selected totals or preferred errors are introduced: use the new explicitly
named ratio/date errors to report the optional fit term. A fallback retains
internal plus session scatter in the new columns and flags the unavailable fit.
