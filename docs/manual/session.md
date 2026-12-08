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

Calibration-fit uncertainty is on by default. In the uncertainty controls,
**Propagate calibration-fit uncertainty** jointly refits downhole and session
calibration while leaving out whole primary spots. It adds calibration-mean
fit variance to the session scatter variance; internal errors stay unchanged.
Disable it to reproduce 0.1.17 values. With fewer than three primaries or a failed
refit the previous budget is used with a warning and NaN audit components.
See [the uncertainty budget](../uncertainty_and_publication_exports.md#calibration-fit-uncertainty).
