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
Studio's **Propagate calibration-fit uncertainty** option adds them to the
session-inclusive budget when turned on. With it off, values and result columns
match 0.1.17, and no jackknife is computed. The `calibration_fit`, `session_fit`,
`downhole_fit` and `*_calibration_fit_fallback` columns are omitted entirely.
Older files open with it off. Schema 3 (0.1.18) files reset a saved ON to OFF
with a one-line notice; schema 4 onward preserves an explicit ON. Projects and
export metadata/README record the choice.

When the option is on, the session-inclusive 1s budget is
`sqrt(internal² + (R*sF/F)² + fit²)`. Whole-primary-spot deletion jointly refits
C(t) and F with the selected models, aggregation, rejection and weights.
Population scatter describes a spot about the calibration; fit SE describes the
calibration mean: prediction variance = scatter² + fit-SE². Internal errors and
sF are unchanged. Dates, selected totals and full systematics inherit the term
once through the session branch.

`R_2s_abs_calibration_fit` and `_2s_pct_calibration_fit` expose the joint term;
depth uses `R_fractionation_corrected`. `session_fit` (fixed C) and `downhole_fit`
(joint minus fixed-C replicate predictions with F refitted) are diagnostics,
not extra budget terms. Their covariance prevents adding their variances.
Fewer than three primaries or failed refits produce NaN, a fallback flag and a
warning; the old budget is retained. Primary counts/status are in the manifest.

See the [method and complete header contract](../uncertainty_and_publication_exports.md#calibration-fit-uncertainty).
