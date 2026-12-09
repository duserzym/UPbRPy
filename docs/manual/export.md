# Export results

![Export results in UPbRPy Studio](../assets/screenshots/11-export-results.png)

## What this dialog does

Writes a publication table with explicit uncertainty branches and per-system
reference comparisons, with optional audit products for reproducibility.

Uncertainty headings state sigma, absolute/percent units and budget.
Internal and session-inclusive errors remain separate; selected systematic
errors include documented primary reference values. Full systematic totals
agree only when budgets match.

## Controls

Choose **Export results…**, an output folder, a file stem and the formats
(the chips beside the file stem).

**Folder** defaults to this session's data folder: the input folder itself,
or the folder containing a Rich CSV. A saved `.upbr` project uses its own
folder if the raw data folder is missing or not writable. For example,
`Data/Zircon_A/` and `Data/Zircon_B/` each receive their own results tables,
SI workbook and selected audit/replay products directly.
An edited Folder choice is remembered only for that session's resolved source
path. The old global export-folder preference is no longer used or changed.

If Studio has recorded exports from a different source in the chosen folder,
it uses a subfolder named after the current session and explains this in the
status message. For example, exporting Rich files `Data/A.csv` then
`Data/B.csv` writes the first session's files into `Data/` and the
second's into `Data/B/`. Choosing another session's data folder follows
the same rule. Bundle inputs use their recorded session name or key for the
subfolder; a conflicting subfolder name gets a stable suffix. Ownership is
stored in local Studio preferences, including when audit files are off; no
ownership files are added to the export. Folders without recorded ownership
are used directly, so exports made before these records or on another
computer cannot be identified automatically.

Re-exporting a session reuses its folder and replaces matching filenames;
other files already in that folder remain. Use a different output folder to
keep a complete earlier export. A different file stem preserves earlier
publication tables and SI workbooks; audit filenames and `README.md` stay the same.

After a successful export, Studio reveals the folder actually written in Finder on
macOS, selects it in Explorer on Windows, or opens it in the Linux file browser.
The separate **Export Reproducible Jupyter Notebook…** action reveals its saved
file. A file-browser failure is logged and does not affect the saved export.
Pytest and headless runs (`QT_QPA_PLATFORM=offscreen` or `minimal`) skip this step;
`UPBRPY_NO_REVEAL=1` disables it explicitly, including in automated tests.

The left side lists the column groups as cards, in four sections: core table,
trace elements, the thermometer for the session's mineral, and literature
indices. The thermometer and the literature indices appear only for zircon
sessions, except that rutile and titanite sessions get their own thermometer.

- **Workbook sheets.** The first Core table card selects README (metadata),
  Table S1 Methods, Table S3 Standard data and Table S4 QC for `<stem>.xlsx`.
  All four start selected. The SI workbook always contains all five SI sheets.
- **Card checkbox.** Selects all or none of a card's columns or workbook sheets.
- **Chips.** Each chip is one column or workbook sheet. Optional columns have a dotted border.
- **Chevron.** Opens a collapsed card.
- **Citation.** Each card names its source in a short form such as
  Grimes et al. (2015).
- **i button.** Shows the full reference, a DOI link, what the index is for,
  and its main caveat. [What the trace-element groups and thermometers are
  for](../guide/trace-element-indices.md) explains each one in plain terms.
- **Filter box.** Narrows the cards by column, group, author or DOI.
- **Presets.** **Publication** is the default selection, **Everything** adds
  every optional column, and **Minimal** keeps identifiers, U, Th, Th/U,
  ratios, dates and the preferred date. Any other choice shows as
  **Custom**. **Defaults** restores Publication and keeps the laboratory
  metadata. Every preset enables all workbook sheets; excluding a sheet shows
  **Custom**.

When a session has linked laser records, **Laser metadata** follows **Analysis**
in Core table. Expand it to select individual fields, or use its card checkbox
for all or none. Populated non-stage fields start selected, even if their value
is constant throughout the session. Publication includes these fields; Minimal
excludes them. Stage X, Y and Z start unticked. Selecting any stage chip enables
coordinate exports; clearing all three disables them. Everything explicitly
enables stage coordinates too. Missing ties give blank cells, and sessions
without laser data have no laser card. The source line and information button
identify the tied log.

The selected fields appear in XLSX Table, CSV, Markdown and the SI workbook's
sample and standard data sheets. A laser footnote records the log file name and
hash when available. The same stage opt-in controls coordinates in audit and
replay files, notebooks, manifests and exported project copies. Studio exports
existing tied values without fitting or calculating laser quantities. Accepted
laser field choices become Studio defaults
for sessions without a saved project choice; a project's saved choice wins.
Stage choices are saved only in the project, so new sessions always start
coordinate-free.

The thermometer card shows the calibration and the assumed values it needs:

| Mineral | Calibrations | Assumed values |
| --- | --- | --- |
| Zircon | Ferry and Watson (2007) | aSiO₂, aTiO₂ |
| Rutile | Kohn (2020) by default, or Ferry and Watson (2007) | P for Kohn (2020); aSiO₂ for Ferry and Watson (2007) |
| Titanite | Hayden et al. (2008) | aSiO₂, aTiO₂, P |

The tooltips give each formula and its constants. The footnote of the exported
file records the calibration and every assumed value.

The right side previews the export and has three tabs:

- **Columns & footnotes** updates as you choose. It lists the selected workbook
  sheets above the columns and the footnotes that go with them.
- **Table** shows headings, rows and sample summaries.
- **Settings** holds acquisition metadata, the table title, the discordance
  definition and threshold, and CSV precision. Enter only metadata supported
  by the acquisition record. Unavailable fields are identified as "not
  recorded" in footnotes.

Column, workbook-sheet, thermometer and setting choices persist in the project.

The default products are `<stem>.xlsx`, `<stem>_SI.xlsx`, `.csv` and `.md`.
The default Excel workbook contains README, Table S1 Methods, Table,
Table S3 Standard data, Table S4 QC and Reference materials, in that order.
Table is the selected sample data table and keeps full numeric precision with
publication display formats and grouped headings. The **SI workbook** format
starts selected and writes the complete five-sheet reference workbook: README,
Table S1 Methods, Table S2 Sample data, Table S3 Standard data and Table S4 QC.
Both workbooks use the same metadata and methods builder.
CSV uses displayed values unless **CSV full
precision** is selected, and has companion sample-summary and footnote files.
Markdown contains sample blocks and numbered footnotes.

**Audit files** also writes the legacy publication workbook,
companion tables, selection windows, spot and depth results, reduction manifest
and a replay notebook. Calculation exclusions remain in the publication table
with an excluded note and are omitted from weighted means.

## Which file should I use?

Use **`<stem>.xlsx`** for a final working table or **`<stem>_SI.xlsx`** for supplementary tables. Both keep full numeric precision and the same corresponding per-spot ratios, dates and uncertainty definitions. Their row coverage and selected columns can differ. The default stem is `<source-stem>_results_table`.

Use **`<stem>.csv`** for scripts/plotting with **CSV full precision** enabled in **Settings** when unrounded values are needed; otherwise values are rounded for display. Group names and footnote numbers appear in its headers, with `<stem>_samples.csv` and `<stem>_footnotes.txt` companions. **`<stem>.md`** always uses displayed precision. The five-sheet SI workbook separates unknowns (S2) from standards (S3), removes instrument logins, and does not combine systematic uncertainties between sessions.

Read uncertainty columns by their stated budget (`R` is an isotope ratio, `A` is `R_age`; absolute date errors are in Ma):

- **`R ±2s % internal (%)`**, **`R date ±2s abs internal (Ma)`** and **`Preferred date ±2s abs internal (Ma)`** exclude session scatter. Spot errors are two standard errors with enabled shared baseline and applicable common-Pb terms.
- **`R date ±2s-sys abs full systematic (Ma)`** and **`Preferred date ±2s-sys abs full systematic (Ma)`** add session residual scatter, documented primary reference-value uncertainty, decay constants, applicable U-isotope uncertainty and configured long-term terms. Physical terms are included regardless of engine switches; unavailable reference uncertainties contribute zero.
- The app's Horstwood table calls the internal budget analytical and separately reports **`R 2σ abs incl. session`** and **`R date 2σ abs incl. session (Ma)`**. These definitions do not recommend reporting internal errors alone for individual analyses. Sample means in the formatted table use internal variance for weighting and add shared terms once to the mean; this describes the app's implementation.
- **Selected total:** by default the engine's selected total has no decay or U-ratio terms and uses session-inclusive errors. With both switches on, session-inclusive selected totals include documented primary reference terms and equal the results table's **±2s-sys**, for matching long-term budgets. Preferred errors follow the engine's session-inclusion choice. Full and selected totals agree only when their budgets match.

Audit products serve different purposes:

- **`spot_mean_results.csv`** contains corrected plateau aggregates. `R_2s_abs_internal` / `A_2s_abs_internal` exclude session scatter; `_2s_abs_incl_session` adds it; `_2s_pct_...` is relative percent. Duplicate aliases ending `_incl_session_legacy` include session scatter without reference/physical terms. `R_session_correction_1s_abs_session_scatter` is correction-factor SD, not the uncertainty of `R`.
- **`depth_profile_results.csv`** and **`UPbRPy_publication_results/depth_profiles.csv`** have one row per signal sweep, not per spot. Averaging sweep errors does not reproduce spot errors. Time is ablation time; depth requires a depth calibration. Publication depth columns use `_date` instead of `_age` and omit raw ratio columns.
- **`UPbRPy_publication_results/results.csv`** is a calibrated spot summary, with no individual `R_age` columns. Its `preferred_date_2s_abs_<budget>` follows engine choices (default `incl_session`), unlike the formatted Preferred date internal/full columns.
- **`parallel_audit.csv`** includes common-Pb alternatives and selected date headers such as `A_2s_abs_incl_session_selected_ref_decay_u_ratio`. Component headers ending `_decay_only`, `_u_ratio_only`, `_decay_u_ratio_only`, or `_long_term_only` are diagnostics, not total errors. **`horstwood_table_4.csv`** states actual internal/session/selected budgets in its headers.
- **`206Pb/204Pb ±1s abs internal`** in formatted tables is one sigma, not two. Session scatter uses primary-standard correction-factor residual SD, without subtracting analytical variance to estimate excess variance or dividing by √n.
- **`reduction_manifest.json`**, **`selection_windows.csv`**, and **`UPbRPy_reproducible_workflow.ipynb`** record provenance/replay state. Replay needs original inputs, the reference library and a compatible runtime; these are not copied into the export folder.

Every export folder contains **`README.md`**, including when Audit files is off or only one format is selected. It explains each optional product using the chosen file stem. The dialog's **Which file should I use?** button opens a short version; hovering each format chip shows its purpose. See also [uncertainty and publication exports](../uncertainty_and_publication_exports.md).

## What to check

Review the preview, reference assignments, exclusions, uncertainties and missing
metadata before writing. Retain audit products with the inputs. The public
screenshot uses the Table preview tab so acquisition metadata is not displayed.
See the [table contract](../export_table_spec.md) and
[export data model](../data-model/export-table.md) for exact quantities.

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
