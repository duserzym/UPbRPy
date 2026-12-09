"""File choices and uncertainty budgets for portable reduction exports."""
from __future__ import annotations

from html import escape


EXPORT_FORMAT_HINTS = {
    "xlsx": "Final working table at full precision, with uncertainty budgets and footnotes.",
    "csv": "Table for scripts; rounded unless CSV full precision is on in Settings.",
    "md": "Readable summary at displayed precision, with numbered footnotes.",
    "si": "Five-sheet supplementary workbook at full precision; instrument logins removed.",
    "audit": "Spot means, sweep profiles, audit tables, provenance, and a replay notebook.",
}


def export_guide_html(file_stem: str) -> str:
    """Return the short, linked-dialog guide with escaped session filenames."""
    stem = escape(file_stem)
    return (
        f"<p>For final per-spot data, choose <b>{stem}.xlsx</b> (working table) or "
        f"<b>{stem}_SI.xlsx</b> (five-sheet supplementary workbook). Both keep full numeric precision.</p>"
        "<p><b>Read the budget:</b> ratio <b>±2s % internal</b> and date "
        "<b>±2s abs internal</b> exclude session scatter. Date <b>±2s-sys abs full systematic</b> "
        "adds session scatter, documented primary reference values, decay, applicable U isotope, "
        "and configured long-term terms. Preferred-date headings use the same definitions.</p>"
        "<p>The app's Horstwood table separates internal (analytical) from incl. session errors. "
        "These are budget definitions, not a recommendation to report internal errors alone.</p>"
        "<p><b>Optional downhole fit:</b> Propagate calibration-fit uncertainty adds separate "
        "<code>incl_session_downhole</code> errors: internal + session scatter + joint "
        "downhole/session fit. Formatted headings say <b>incl. session + downhole</b>. "
        "Existing incl. session, full systematic/selected totals and preferred-date errors "
        "stay unchanged and exclude this fit term. OFF omits the extra columns.</p>"
        "<p><b>Selected total:</b> by default no decay or U-ratio terms. With both switches on, "
        "session-inclusive selected totals include documented reference terms and equal the results "
        "table's ±2s-sys for matching long-term budgets. Preferred errors follow the engine's "
        "session-inclusion choice.</p>"
        f"<p><b>Scripts:</b> {stem}.csv uses rounded values unless <b>CSV full precision</b> "
        "is enabled in Settings. Markdown uses displayed precision.</p>"
        "<p><b>Caveats:</b> 206Pb/204Pb ±1s abs internal is one sigma. Audit aliases ending "
        "<code>_incl_session_legacy</code> include session scatter; depth-profile rows are sweeps, "
        "not spots. Averaging sweep errors does not reproduce a spot error.</p>"
        "<p>Every export folder has <b>README.md</b> with the full per-file and column guide.</p>"
    )


def export_folder_readme(file_stem: str) -> str:
    """Return deterministic Markdown using the session's selected file stem.

    No absolute paths, timestamps or runtime settings are embedded. The text
    describes optional products even when their formats are unselected.
    """
    return f"""# Export folder guide

## Which file should I use?

For final per-spot data, choose **`{file_stem}.xlsx`** as a working full-precision table, or **`{file_stem}_SI.xlsx`** for supplementary tables. Their corresponding per-spot cells use the same calibrated ratios, dates and uncertainty definitions; selected columns, row coverage and layout can differ. This is a guide to the app's budgets, not a recommendation to report internal errors alone.

The products below are optional: they are written only when their format or Audit files is selected and data are available. Re-exporting replaces matching names and retains other files, so use a new folder for a clean format set. The default stem is `<source-stem>_results_table` (`session_results_table` without a source); Studio can set a different stem.

## Formatted results table (`{file_stem}.xlsx`, `.csv`, `.md`)

- **Use for:** per-spot ratios, dates, trace elements, sample summaries and numbered footnotes. Unknowns, standards and concentration glasses are included; glass ratios/dates are blank. Column selection and availability control which quantities appear.
- **Precision:** XLSX keeps full numeric precision with display formats. CSV uses displayed values unless **CSV full precision** is enabled in **Settings**; its headers include groups and footnote numbers, with `{file_stem}_samples.csv` and `{file_stem}_footnotes.txt` companions. Markdown always uses displayed precision.
- **Workbook sheets:** Table and Reference materials, plus selectable README (metadata), Table S1 Methods, Table S3 Standard data and Table S4 QC. The workbook README is separate from this folder guide.
- **Internal budget:** `R ±2s % internal (%)` is relative ratio uncertainty; `R date ±2s abs internal (Ma)` and `Preferred date ±2s abs internal (Ma)` are absolute date uncertainty. Spot errors are two standard errors, with shared baseline uncertainty added once when enabled, plus applicable common-Pb terms. They exclude session scatter, even if the engine selects session-inclusive preferred errors.
- **Full budget:** `R date ±2s-sys abs full systematic (Ma)` and `Preferred date ±2s-sys abs full systematic (Ma)` add session primary-standard residual scatter, documented primary reference-value uncertainty, decay constants, applicable 238U/235U uncertainty, and configured long-term reproducibility in quadrature. These full columns include physical terms regardless of engine switches. Missing documented reference uncertainties contribute zero. U-isotope terms apply to 207Pb/235U and 207Pb/206Pb, and the 207Pb-corrected date, not ordinary 206Pb/238U or 208Pb/232Th dates.
- **One-sigma exception:** `206Pb/204Pb ±1s abs internal` is absolute **1s**, half the corresponding audit 2s error. Ratio/date uncertainties here do not describe elemental-concentration uncertainty.
- **Sample means:** the app weights included spots by internal variance and adds shared systematic terms once to the mean. Mixed preferred methods or dispersed samples do not receive a weighted mean. This describes implementation, not a universal reporting convention.

## SI workbook (`{file_stem}_SI.xlsx`)

Use for supplementary submission: five fixed sheets (README, Table S1 Methods, Table S2 Sample data, Table S3 Standard data, Table S4 QC), full numeric precision and the same per-spot uncertainty definitions as the formatted table. S2 lists unknowns; S3 lists standards. Recorded instrument logins are removed. Multi-session SI workbooks do not combine systematic uncertainties across sessions.

## Audit files (when selected)

Notation: `R` is an isotope ratio; `A` is `R_age` (publication depth tables use `R_date`). `abs` means ratio units or Ma for dates; `pct` means relative percent. `2s` is two sigma; `95ci` is a confidence interval, not automatically two sigma. Only available columns are written.

- **`spot_mean_results.csv`:** corrected plateau aggregates, one row per spot, for audit/scripts. `R_2s_abs_internal` / `A_2s_abs_internal` exclude session scatter; `R_2s_abs_incl_session` / `A_2s_abs_incl_session` add it. Corresponding `_2s_pct_...` columns are relative %. Duplicate aliases ending `_incl_session_legacy` have the same session-inclusive budget, without reference/physical terms. Auxiliary `206Pb/204Pb_2s_abs_internal` uses integrated ratio-of-means counting plus baseline; `206Pb/208Pb_2s_abs_internal` uses spot SE plus baseline. `R_session_correction_1s_abs_session_scatter` is correction-factor residual SD (`sF`), not ratio uncertainty: its ratio-space contribution is `R × sF/F`.
- **Calibration-fit components (only when enabled):** `R_2s_abs_calibration_fit` (and `_2s_pct_calibration_fit`) is the joint term included once only in the new `incl_session_downhole` branch. Existing session errors and all full/selected totals and preferred-date errors exclude it. `_session_fit` is the fixed-downhole jackknife; `_downhole_fit` is the jackknife of joint minus session-only replicate predictions, with normalization refitted. Their variances do not add to the joint variance because of covariance. Depth components use `R_fractionation_corrected`. NaN and `_calibration_fit_fallback = True` mean the old budget was used; status and primary counts are in the manifest.
- **`depth_profile_results.csv`:** one row per signal sweep, for zoning/inclusions/burn-through checks. Raw `R_2s_abs_internal` uses dwell-time Poisson counts plus enabled baseline-mean propagation; `R_baseline_2s_abs_baseline_only` is the baseline component. Corrected cycles use `R_fractionation_corrected_2s_abs_internal`, `_2s_abs_incl_session`, and `_2s_abs_incl_session_legacy`; dates use `R_age_2s_abs_...` (Ma), with relative `pct` variants. Averaging cycle errors or dividing session-inclusive errors by √n does not reproduce a spot error. Time is ablation time; measured depth requires a depth calibration.
- **`UPbRPy_publication_results.xlsx` and `UPbRPy_publication_results/*.csv`:** audit workbook and per-sheet companions. If XLSX support is unavailable, CSV tables are written in the export root instead.
  - **`results.csv`:** concise calibrated spot summary, not raw ratios. Includes available `R_2s_abs_internal`, `R_2s_abs_incl_session`, and `preferred_date_2s_abs_<budget>` (Ma), but no individual `R_age` columns. Preferred errors follow engine choices; by default they are `preferred_date_2s_abs_incl_session`, distinct from formatted Preferred date internal and full errors.
  - **`parallel_audit.csv`:** parallel spot branches plus common-Pb alternatives, with measured-ratio and assumed common-Pb uncertainties propagated. Selected date headers use `A_2s_abs_internal_selected_ref...` or `A_2s_abs_incl_session_selected_ref...`; the duplicate selected alias ends in `_legacy`. Enabled terms append `_decay`, `_u_ratio`, `_long_term` in that order. Component-only `A_2s_abs_decay_only`, `_u_ratio_only`, `_decay_u_ratio_only`, `_long_term_only` are diagnostics, not totals.
  - **`horstwood_table_4.csv`:** per-spot `R 2σ abs internal` and `R 2σ abs incl. session` are absolute ratio errors; `R date 2σ abs internal (Ma)` and `R date 2σ abs incl. session (Ma)` are date errors. The app calls the internal branch analytical and the session branch analytical plus session residual scatter. Selected headings start `R date 2σ abs selected total incl. session... (Ma)`; `Preferred date 2σ abs ... (Ma)` states its actual engine budget.
  - **`depth_profiles.csv`:** per-cycle publication companion, retaining corrected scientific columns and omitting raw ratio columns; `_age` becomes `_date`.
- **Selected versus full totals:** by default the engine's selected total has no decay or U-ratio terms and uses the session-inclusive branch. With decay and U-ratio switches on, session-inclusive selected totals include documented primary reference-value terms and equal the results table's **±2s-sys**, for matching long-term budgets. Preferred errors can instead use the internal branch if session inclusion is disabled. Selected terms follow switches; full formatted totals always include physical terms. An unavailable reference uncertainty contributes zero.
- **Session scatter:** primary-standard correction-factor residual SD, propagated as `R × sF/F`, with no subtraction of analytical variance to estimate excess variance and no division by √n. Downhole-fractionation and calibration-fit uncertainty are treated as systematic and are not propagated by default (`uncertainty.propagate_calibration_fit = false`), matching Studio 0.1.17 values and result columns. Turn on **Propagate calibration-fit uncertainty** to export separate `R_2s_abs_incl_session_downhole` / `_2s_pct_incl_session_downhole` and `R_age_2s_abs_incl_session_downhole` / `_2s_pct_incl_session_downhole` columns. Depth ratios use `R_fractionation_corrected`; applicable common-Pb errors use the same budget. These errors include internal + session scatter + joint fit uncertainty. Horstwood headings say **2σ abs incl. session + downhole**; formatted headings say **±2s abs incl. session + downhole** (or **±2s % incl. session + downhole**). All existing `incl_session` and `incl_session_legacy` columns, full systematic/selected totals and preferred-date errors stay unchanged; no downhole-inclusive totals are added. When off, no jackknife is computed and the `calibration_fit`, `session_fit`, `downhole_fit` and `*_calibration_fit_fallback` and `incl_session_downhole` columns are omitted. Whole-primary-spot deletion jointly refits downhole and session calibration. The calibration mean fit SE is distinct from population scatter: prediction variance = scatter² + fit-SE². Cross-ratio calibration covariance is not exported.
- **`reduction_manifest.json`:** software/Python and settings-schema versions, registered input hashes when hashing is enabled and files exist, reference-library identity, pipeline/export settings, exclusions, spot edits and laser summary. It is provenance, not a data table; it does not enumerate exported files.
- **`selection_windows.csv`:** reviewed baseline, plateau and signal windows per spot. **`UPbRPy_reproducible_workflow.ipynb`:** unexecuted notebook embedding settings and reviewed selections; replay needs the original raw inputs, reference library and compatible runtime. The bundle does not copy those inputs.
"""
