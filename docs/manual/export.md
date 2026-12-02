# Export results

![Export results in UPbRPy Studio](../assets/screenshots/11-export-results.png)

## What this dialog does

Writes a publication table with explicit uncertainty branches and per-system
reference comparisons, with optional audit products for reproducibility.

## Controls

Choose **Export results…**, an output folder, a file stem and the formats
(the chips beside the file stem).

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

**Audit files and replay notebook** also writes the legacy publication workbook,
companion tables, selection windows, spot and depth results, reduction manifest
and a replay notebook. Calculation exclusions remain in the publication table
with an excluded note and are omitted from weighted means.

## What to check

Review the preview, reference assignments, exclusions, uncertainties and missing
metadata before writing. Retain audit products with the inputs. The public
screenshot uses the Table preview tab so acquisition metadata is not displayed.
See the [table contract](../export_table_spec.md) and
[export data model](../data-model/export-table.md) for exact quantities.
