# Session fractionation correction

![Session fractionation correction in UPbRPy Studio](../assets/screenshots/08-session-fractionation-correction.png)

## What this step does

Fits the primary-standard ratios through session time after downhole correction
and applies the resulting drift model to the acquisitions.

## Controls

Run **Session fractionation correction**. Use the **Session** plot and the
Calibration inspector to choose the model and its options. The zircon preset
starts with a degree-two polynomial. Other available models include pointwise
mean, interpolation, linear, exponential, spline and running mean.

## What to check

Check how standards bracket samples and how the fit behaves at both session
ends. Review outliers and gaps in acquisition time. A flexible model is not
a substitute for appropriate standards. Compare secondary-reference results
with their accepted values after finalization and retain the calibration
uncertainty in the interpretation.

Downhole-fractionation and calibration-fit uncertainty are treated as systematic
and are not propagated by default, matching 0.1.17 values and result columns.
In the uncertainty controls, **Propagate calibration-fit uncertainty** adds them
in separate `incl_session_downhole` errors when turned on. It jointly refits downhole and
session calibration while leaving out whole primary spots; internal errors stay
unchanged. No jackknife or fit-component columns are produced when it is off.
Projects from 0.1.18 reopen with it off; new saves preserve an explicit ON.
When enabled, fewer than three primaries or a failed refit retain the previous
budget with a warning and NaN audit components.
See [the uncertainty budget](../uncertainty_and_publication_exports.md#calibration-fit-uncertainty).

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
