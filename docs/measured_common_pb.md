# Measured common Pb

Studio's session **Initial Pb** offers None, Stacey–Kramers, Assigned,
and Measured. The preferred correction branch remains a separate choice.
Assigned compositions take 206Pb/204Pb, 207Pb/204Pb and 208Pb/204Pb with absolute
one-sigma uncertainties. None disables model-based common-Pb corrections.
Existing sessions retain their Stacey–Kramers behavior unless changed.

Measured opens the same picker used by Review's **Measured common Pb** anchor
and Compile's **Fit options**. It starts with the current sample, puts the
analysed mineral first, and selects its last leach step (or newest unstepped
composition). Search finds other samples. Select several rows to combine them;
Clear selection also removes selected records from earlier searches.
The picker shows resolved ratios, one-sigma anchor uncertainty, composition
MSWD, absolute anchor overdispersion and relative composition overdispersion. Extra relative uncertainty is optional and is added
independently in quadrature to each correction ratio.

The picker reads `/v1/tims/pb-compositions` in 100-record pages on a worker.
The first page appears before further pages are requested; **Load more** is
explicit. It reuses Studio's authenticated, account/server-scoped ETag cache,
gzip transport, and separate connection/stall timeouts. On connection failure,
the last matching cached page is labelled **Offline**. Signing out clears the
transport cache. There is no request for every displayed record. Reopened pins
request superseded records in the same paged list; a loaded pin marked
superseded shows **newer revision available** without changing its values.
Revision status remains unknown until the page containing that pin is loaded.

## Values and provenance

`UPbRPy.common_pb_measured.MeasuredCommonPb(records, combine='single',
resolved={}, extra_rel_1s_pct=0)` validates the contract C snapshot. Each record
contains `revision_id`, `content_hash`, `label`, `sample_id`, positive `r64`,
`r74`, `r84`, and its symmetric positive-definite absolute one-sigma `cov` in
that order. `to_dict()` and `from_dict(value)` provide JSON-safe snapshots.
Resolved values are recomputed from pinned inputs rather than trusted as
independent measurements. Derived ratios use the covariance gradients:

- `r76 = r74 / r64`, gradient `(-r74/r64², 1/r64, 0)`.
- `r68 = r64 / r84`, gradient `(1/r84, 0, -r64/r84²)`.

Multiple compositions use iterated GLS at each relative dispersion and a
bounded scalar likelihood search. The covariance of the mean is the inverse
sum of weights at the optimum. Composition MSWD uses zero dispersion and
`3(n−1)` degrees of freedom. One record retains its covariance unchanged.

Session pipeline `common_pb_options` stores the complete measured snapshot,
including copied values and revision hashes. Review fit settings/records and
Compile's local fit record retain their selected snapshots. Publication
footnotes identify the measured basis and pinned revisions. Exports remain
data-only; this feature adds no fit export.

## Corrections

Both `isochron.apply_common_pb_corrections(data, *, common_pb_model='measured',
measured_common_pb=...)` and `apply_204pb_common_pb_correction` accept a
`MeasuredCommonPb` or its dictionary. The 204 correction propagates all three
sigmas and all three correlations. The 207 and 208 corrections use the
covariance-derived `r76` and `r68` sigmas. Extra relative uncertainty adds
diagonal variance for 204, and independent variance on each derived correction
ratio for 207/208. Stacey–Kramers and explicit-composition branches retain their
frozen pre-change numeric bytes.

## IsoplotR conventions

Synthetic references and their generating R scripts are in
`tests/fixtures/isoplotr/`; tests do not require R. They were generated with
IsoplotR 6.6 and the engine's decay constants.

For anchored TW fits, `ludwig(..., anchor=1)` uses propagated Wetherill
coordinates for models 1 and 3. Model 1 uses a Gaussian constraint when the
anchor sigma is positive. Model 2 fixes the common-Pb intercept regardless
of its sigma and uses the sample standard deviation of TW orthogonal
residuals. Model 3 interprets a positive sigma as fixed common-Pb dispersion;
with zero sigma it fits dispersion. UPbRPy follows these source conventions.
These choices change existing common-Pb-anchored TW fits. Wetherill model 2
uses the same TW estimator, so it also fixes common Pb regardless of sigma.
Unanchored, age and Stacey–Kramers fitting paths are retained. The engine reports model-1
sqrt(MSWD) uncertainty expansion where the existing homogeneity test calls
for it; raw `ludwig` returns unexpanded covariance. The public reference call
`concordia(d, type=2, show.age=model+1, anchor=1, oerr=1)` returns an `err`
matrix with row `s` and, when required, row `disp`. Tests compare UPbRPy's
reported uncertainty directly with the `disp` row when present, otherwise
with `s`; they do not divide away the expansion.

All six dispersed and six low-scatter synthetic anchored cases meet relative
parity of 1e-6 for age, common-Pb intercept, their public uncertainties and
MSWD. The maximum relative difference is 9.01e-7. R's L-BFGS-B uses five
correction vectors and clips numerical-gradient steps at bounds. UPbRPy uses
those settings and divides optimization gradients by the actual representable
plus/minus step distances; R uses nominal steps except when clipped. This
Python finite-difference choice resolves the previous near-zero model-3
discrepancy in the retained references. Numerical Hessian steps remain
unbounded, following R's reporting calculation. Six separate benchmark cases also meet strict 1e-6,
including fitted dispersion and its sigma. Only the six affected common-Pb
benchmark baselines were refreshed after independent R verification;
unanchored, age and Stacey–Kramers baselines remain unchanged.

The public `combine_univariate_isoplotr(values, sigmas)` reproduces actual
positive-input IsoplotR `weightedmean(random.effects=TRUE,
detect.outliers=FALSE, plot=FALSE)`: it fits log values with relative sigmas,
then returns the exponentiated mean and absolute one-sigma uncertainty and
overdispersion. The mean sigma includes dispersion. This differs from the
absolute normal model written in shared contract D.1; actual IsoplotR parity
is the chosen convention. Both numerical algorithms and separately labelled
R references are retained so the difference is explicit. IsoplotR exposes no
transformation argument for weightedmean. Multiple-record TW anchors use
this univariate result; three-ratio corrections use the multivariate result.
