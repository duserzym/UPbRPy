# Uncertainty choices and publication exports

UPbRPy keeps analytical, calibration-inclusive, and optional systematic
uncertainties as separate result branches. The GUI and reproducibility
notebook serialize the same `UncertaintySettings`, so choosing an uncertainty
scope never changes the reported central ratio or date.

Studio's **Export results…** also writes a grouped publication table in XLSX,
CSV and Markdown. Its analytical ±2s and ±2s-sys columns have explicit,
separate definitions and numbered provenance footnotes. See the
[publication-table contract](export_table_spec.md) and
[export data model](data-model/export-table.md) for column sources, settings
and output files. The existing audit workbook remains available by default.
The default `<stem>.xlsx` includes README metadata, Table S1 Methods, the
selected Table, Table S3 Standard data, Table S4 QC and Reference materials.
The Workbook sheets card can omit rich sheets from this file. The SI workbook
format also starts selected and writes `<stem>_SI.xlsx` with all five SI sheets,
including Table S2 Sample data. Both workbooks share the metadata and methods
builder. SI workbooks can cover one or more sessions; they do not combine
systematic uncertainties between sessions.

## Portable uncertainty headers

Machine CSV headers and publication-workbook headers use
`<quantity>_<coverage>_<units>_<budget>`. Coverage is `2s` (two sigma),
`1s`, or `95ci` (a confidence interval, not automatically two sigma).
Units are `abs` (ratio units, Ma for dates, or the quantity's stated units)
or `pct` (percent of the quantity, including legacy discordance).

| Historical exported suffix | New exported suffix | Budget |
|---|---|---|
| `_2e_no_calibration`, `_2e_no_calibration%` | `_2s_abs_internal`, `_2s_pct_internal` | Within-analysis precision and applicable common-Pb terms |
| `_2e_with_calibration`, `_2e_with_calibration%` | `_2s_abs_incl_session`, `_2s_pct_incl_session` | Internal plus session residual scatter only (unchanged when calibration-fit propagation is ON) |
| Bare `_2e`, `_2e%` on calibrated spot ratios/dates and corrected cycles | `_2s_abs_incl_session_legacy`, `_2s_pct_incl_session_legacy` | Same session-inclusive budget; duplicate historical alias retained |
| Bare `_2e` on `206Pb/238U_207Pb_corrected` and `206Pb/238U_208Pb_corrected` (spot and depth) | `_2s_abs_incl_session_legacy` | Session-inclusive common-Pb alias; distinct from explicit `_2s_abs_internal` and `_2s_abs_incl_session` branches |
| Bare `_2e` on raw cycles or auxiliary 206Pb/204Pb and 206Pb/208Pb | `_2s_abs_internal` | Measurement/internal budget |
| `_baseline_2e`, `_counting_2e` | `_baseline_2s_abs_baseline_only`, `_counting_2s_abs_counting_only` | Component alone |
| `_2e_decay_constants`, `_2e_u238_u235`, `_2e_decay_and_u238_u235`, `_2e_long_term_reproducibility` | `_2s_abs_decay_only`, `_2s_abs_u_ratio_only`, `_2s_abs_decay_u_ratio_only`, `_2s_abs_long_term_only` | Component alone |
| `_session_correction_1s` | `_session_correction_1s_abs_session_scatter` | Absolute correction-factor residual SD |
| Element `_1s`, `_2s`, `_95CI` | `_1s_abs_internal`, `_2s_abs_internal`, `_95ci_abs_internal` | Concentration precision |
| `disc_2e%` | `disc_2s_pct_incl_session` | Relative discordance uncertainty using session-inclusive dates |

`preferred_date_2e` becomes `preferred_date_2s_abs_<budget>`, where
`<budget>` is `internal` or `incl_session`. When systematics are selected,
append `_selected_ref`, then `_decay`, `_u_ratio`, and `_long_term` for
each enabled component. For example,
`preferred_date_2s_abs_incl_session_selected_ref_decay` includes internal,
session, primary reference value and decay uncertainty. The same suffixes
replace `_2e_[no/with]_calibration_selected_systematic` on audit/date
columns. The bare selected-total alias also ends in `_legacy` so headers
remain unique. `ref` denotes the documented primary reference-value term;
an unavailable term contributes zero. Enabled terms can be zero for a
particular isotope system. Methods records the switches and values.

This naming applies to `spot_mean_results.csv`, `depth_profile_results.csv`,
and the machine tables in `UPbRPy_publication_results/` and its XLSX.
Publication depth tables still replace `_age` with `_date`. Selected
secondary weighted-mean errors use the preferred budget; accepted-date
errors use `reference`. Formatted tables and SI headings state `internal`
or `full systematic`; full means internal + session + documented reference
+ decay + applicable U-isotope + configured long-term terms. Sample-summary
CSV `2s`/`2s_sys` become `preferred_date_2s_abs_internal` /
`preferred_date_2s_abs_full_systematic`. Isochron fit headings state
`2s abs fit` (dates in Ma); their Point uncertainties and Model fields
specify the fit inputs and scatter model.

Renaming occurs only in writers. Engine DataFrames, `.upbr` projects,
results caches, saved column presets and replay settings keep their existing
keys. Projects and bundles replay raw inputs plus settings rather than
reading result CSV headers. The reproducibility notebook uses the same
writers. `UPbRPy.export_labels.restore_uncertainty_names(frame, *,
context="spot")` accepts explicit or historical headers; use `context="depth"`
for a raw depth table. Preferred-date selection and finalization accept both
spellings. Legacy calibrated aliases are retained as separate columns;
renaming alone does not change any numeric payload.

Common-Pb depth aliases ending in `_207Pb_corrected_2e` or
`_208Pb_corrected_2e` previously received `_2s_abs_internal`, colliding with
their `_2e_no_calibration` columns. They now end in
`_2s_abs_incl_session_legacy`, matching their spot counterparts and their
actual budget. The explicit internal and session-inclusive branch names are
unchanged. Restoration retains all three columns, their order and values;
readable Horstwood uncertainty headings also restore to their historical names.

## Analytical uncertainty

Poisson terms use integrated counts, `Y * dwell`, never the cps value
itself (see [Counting dwell](data-model/acquisition-model.md#counting-dwell));
using cps as counts understates sweep errors by `1 / sqrt(dwell)`.
Raw isotope-ratio errors include Poisson counting statistics and the
uncertainty of each spot's measured baseline mean. The baseline component is
shared by all sweeps from that spot, so it is added once to a spot-mean
uncertainty rather than divided by the square root of the number of on-peak
sweeps. The mass-204 path also propagates uncertainty in the baseline-derived
204Hg/202Hg scale.

The `_2e_no_calibration` branch contains analytical uncertainty. The
`_2e_with_calibration` branch additionally contains the residual session
calibration scatter only. The optional joint whole-primary-spot refit is exported
separately in `incl_session_downhole` for each depth cycle and spot mean.

## Optional systematic date components

The decay-constant and 238U/235U switches are independent. Their individual
2-sigma contributions and their combined contribution are retained in named
columns. When either switch is enabled, the selected-total uncertainty adds
that component and the documented primary reference-value term in quadrature
to the requested analytical or calibration-inclusive branch. Both engine
selected totals and formatted full totals obtain reference uncertainties from
`primary_reference_terms(pipeline)`: only library uncertainties matching the
active archive value are used, with the same coverage conversion and local
ratio-to-date derivative. Missing documented values contribute zero.

Formatted full totals always include the physical terms; selected totals
include only enabled physical/long-term terms. Thus default preferred errors
still differ from formatted full errors. On the synthetic `Unknown_3`
example, the default remains 49.789701283 Ma. Enabling decay and U-isotope
propagation gives 49.794458092 Ma in selected total, preferred date and
formatted full total (previous selected total: 49.794307015 Ma). The formatted
full result is unchanged.

The default 238U/235U value is 137.818 ± 0.045 (2SD; Hiess et al., 2012,
https://doi.org/10.1126/science.1215507). The uranium decay constants are
lambda-238 = 1.55125e-10 yr-1 ± 0.11% (2SD) and lambda-235 = 9.8485e-10
yr-1 ± 0.14% (2SD; Jaffey et al., 1971,
https://doi.org/10.1103/PhysRevC.4.1889). The thorium decay constant is
lambda-232 = 4.9475e-11 yr-1 ± 0.042e-11 yr-1 (2SD; Le Roux and Glendenin,
1963). The publication workbook records
the central values, one-sigma uncertainties, and references in its Methods
worksheet even when the corresponding systematic uncertainty is not selected.

Long-term reproducibility is entered as relative 1SD in calibrated-ratio
space, then converted to date units with the local ratio--date derivative. A
user may supply a laboratory long-term value. The secondary-standard option
uses the largest absolute weighted-mean offset from the accepted date as a
conservative session proxy; it should not be represented as a true long-term
estimate unless it is based on repeated measurements across many sessions.

## Initial common-Pb model uncertainty

Stacey and Kramers (1975,
https://doi.org/10.1016/0012-821X(75)90088-6) define a two-stage composition
model, but do not prescribe a universal uncertainty or covariance for that
model. UPbRPy therefore labels every convention explicitly:

| Preset | Relative 1SD for 206/204, 207/204, 208/204 | Correlations | Meaning |
| --- | --- | --- | --- |
| Boise working | 0.61%, 0.52%, 0.63% | 0.98 for each pair | Laboratory working convention supplied by M. Schmitz; not a literature default |
| Horstwood example | 0.80%, 0.32%, 0.74% | not specified; stored as zero | Values printed for the common/blank Pb example in Horstwood et al. (2016), not a universal Stacey--Kramers uncertainty |
| ET_Redux default | 1%, 1%, 1% | 0.5 for each pair | Generic editable software defaults |

The full 206/204--207/204--208/204 covariance matrix is propagated into the
derived common 207/206 and 206/208 compositions used by the conventional 207-
and 208-method corrections. A separately measured cogenetic common-Pb
composition should use its measured uncertainties and correlations instead of
a generic preset.

## Horstwood Table 4-style export

The publication workbook contains grouped headers, isotope-aware number
formats, frozen identifiers, screening flags, separate uncertainty branches,
a methods/provenance sheet, and detailed footnotes. A separate optional spot
concentration sheet places isotope-agnostic elemental concentrations beside
single-analysis dates. The depth-profile sheet can independently include or
omit sweep-wise concentrations.

Single-analysis results are called **dates** in publication-facing tables and
GUI result views. Legacy `*_age` field names remain only in the parallel audit
data for notebook compatibility. Concordia graphics use true 2-sigma ellipse
semiaxes; for a bivariate normal distribution this is about 86.5% joint
coverage, not a 95% joint-confidence ellipse.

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

The delete-one-group jackknife omits each whole primary-RM spot, refits both
C(t) and session F using the selected models, aggregation, rejection and weights,
and re-corrects the measured cycles. Spot replicates aggregate the corrected
plateau; depth replicates retain each signal cycle. For N primary spots,
`fit_1s² = (N−1)/N Σ(R_leave_j − mean(R_leave))²`. TW uses each ratio's own
primary set; Pb/U also includes the independent Pb/Pb-primary contribution
because it controls the projected target. Shared primary sets are deleted once.

With the option on, the separate `incl_session_downhole` budget is `sqrt(internal_1s² + (R*sF/F)² + fit_1s²)`.
`sF/F` is population scatter of a spot about the calibration; the jackknife
estimates uncertainty of the calibration mean curve itself. Prediction variance
is **scatter² + fit-SE²**. Neither internal precision nor the calculation of
sF changes. Dates use the existing ratio-to-date mapping. Existing full systematic,
selected total, preferred-date and Horstwood session errors exclude the joint term
and remain unchanged. Only the explicitly named additional columns include it.

Audit components use the portable grammar `<quantity>_2s_<abs|pct>_<budget>`:
`calibration_fit` is the joint component included only in `incl_session_downhole`; `session_fit`
is the jackknife with C(t) fixed; `downhole_fit` is the jackknife of the difference
between joint and fixed-C(t) predictions, allowing F to refit in both. The latter
two are diagnostic components and their variances **do not sum** to the joint
variance: covariance can cancel or reinforce them. Depth quantities use
`R_fractionation_corrected`, spot quantities use `R`. Absolute values are two
sigma in ratio units; `pct` is relative percent. Engine suffixes are
`_2e_calibration_fit`, `_2e_session_fit`, `_2e_downhole_fit` (and `%`).

Fewer than three available primary spots, or a failed/nonfinite replicate,
produces NaN components, a warning and a `_calibration_fit_fallback` flag.
The reported budget then uses internal plus session scatter. Primary counts,
status and fallback are in manifest metadata. No partial-replicate estimate is
used. Cross-ratio calibration covariances and cross-spot covariance matrices
are not exported; the diagnostic components are not extra budget terms.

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
