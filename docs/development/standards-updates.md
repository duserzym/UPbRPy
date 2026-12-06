# Standards update implementation

`CHANGE_SUMMARY.md` at the upstream repository root contains one fenced
`upbrpy-standards-json` block with `schema = 1` (JSON spelling), a
`minimum_studio` version and append-only `entries`. Each entry has a unique
`id`, ISO `date`, `title`, short plain-language `reason`, optional longer `detail` (legacy `why` is accepted), canonical `standards` names and
`importance` (`critical`, `recommended`, `documentation`). Keep this metadata
outside all TOML loader schemas: the 0.1.14 loader rejects unknown keys. Its
snapshot checker already retains Markdown, so this extra file does not alter
old manifest containment or calibration. The bundled data-only snapshot remains
unchanged; fetched/managed snapshots retain the summary. A checked-in synthetic
fixture documents and tests the summary contract.

The active selection and one prior library live in the user's application-data
folder under `UPbRPy/standards-active`. Download caches live beside it under
`standards-snapshots`, or the configured `UPB_STANDARDS_DIR` snapshot location.
Automatic-check preference, last attempt and pending revision use Studio's
per-user QSettings. All historical reasons are suppressed when their
affected standards have not changed. Checks use one small Atom request and download a ZIP only
for an uncached revision; no API token, Git fetch or per-standard request is
needed. Downloads have size/expansion limits and a socket stall timeout.


Announcements are gated by the manifest-listed data digest, followed by a
semantic comparison. Git SHAs and Markdown do not determine data differences.
The base is validated without the lab overlay first; overlay composition is
checked separately and must pass strictly at activation. Unsupported schema
and overlay conflicts retain an actionable revision, even when comparison fails.
Documentation notices and validation warnings are acknowledged once per revision;
calibration notices return once per launch until adopted.

Selection writes use a process lock, fsynced files/directories and atomic JSON
replacement. Startup removes unpublished, unreferenced managed snapshots under that lock,
including interrupted validation stages. Corrupt selection JSON is preserved in
a diagnostic backup and treated as empty. The lock has no elapsed-time stale
limit; QLockFile detects dead owners. Concurrent publishers re-read the active
selection after acquiring the lock so rollback targets the immediately prior choice.

Startup compares UPSTREAM commit dates as timezone-aware timestamps. A later
bundled commit wins; an identical revision or data digest also supersedes the
managed selection. Different revisions at an identical timestamp are ambiguous
and do not imply ancestry, so they retain the managed selection. Invalid/missing
dates do not invent ordering. A retired selection remains as the rollback choice.
Custom rollback validates and reselects the live original, rather than its saved copy.

A bundle stamp records which bundled revision was present when the user made a
selection. This lets an explicit rollback stay selected; precedence is reconsidered
when a later app ships a different bundle, rather than undoing the user's rollback
at every startup. Scheduled checks retain the original no-argument callback API
and apply an automatic context before throttle/manual logic. The attempt threshold
allows 30 minutes of tolerance for a coarse six-hour timer.

Published library paths are retained in `selection.json`'s `recorded` list because
open sessions and saved projects can refer to them. Managed rollback reuses the
immutable prior directory rather than making another copy. Cleanup removes
interrupted/unpublished directories and unneeded backup copies, but deliberately
does not delete older published paths: the app cannot enumerate external saved
projects to prove those paths are unused. This is a conservative storage tradeoff.
