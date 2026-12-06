# Standards updates

Studio checks the public **upb-standards** library shortly after launch and every
six hours while open. Checks run in the background. Offline checks leave your
work uninterrupted. Turn off **Check standards automatically** in **Help > Check
for updates** to use manual checks only. **Check standards** remains available there.

## Review a change

When library data differs, Studio shows what changed and why. A named
**Standards update** button and a visible dot remain in the bottom-right status
bar; click either to reopen the notice. You can also open **Help > Check for
updates** (or click the version badge) and choose **Review standards update**.
Changes to the website, README or change summary alone never trigger a notice.

The notice starts with counts of calibration and documentation changes, and
names affected standards used in open sessions. Critical corrections come first,
then recommended updates, then documentation. Each standard has a compact old/new
table. Uncertainties use two significant figures, with values rounded to match;
values without an uncertainty use six significant figures. **Exact values** keeps
full precision available for selection and copying. **Notes & citations** holds
longer explanations and source details. Stored and exported values keep full precision.

Calibration corrections deserve review before your next reduction. Citation,
notes or status changes alone produce only a quiet notice once for that revision;
they do not require recomputing numerical results. **Later** keeps your current
standards and the status-bar button. Calibration notices return next launch,
including offline when the downloaded copy is available.

## Update and retain your results

Choose **Update standards**. Studio checks every downloaded file's integrity and
verifies the library together with your lab overlay before switching. If anything
fails, your active library and calculated results remain unchanged and Studio
explains what went wrong. **Check again** retries the check. Overlay conflicts
name the entries to review with your lab's library maintainer.

If you selected your own library, **Use public library** explicitly switches to
the downloaded library. **Keep custom library** leaves your selection alone.
Your custom file and lab overlay are never edited. An incompatible overlay blocks
the switch rather than dropping private assignments.

Open sessions keep the standards they were reduced with. After updating, Studio
lists open sessions using changed calibration targets, including initial Pb and
concentration targets. **Recompute affected sessions** recalculates calibration
and final review using the new standards. Your spot selections and reviewed
baseline windows stay the same; baseline calculations are rerun as needed.
Saved project files, previous exports and database runs are not overwritten.
**Keep current results** leaves those sessions as they are. You can reopen the
prompt during the same Studio session via **Review open sessions** in
**Help > Check for updates**. New sessions use the new active library.

To revert, open **Help > Check for updates** and click **Roll back standards**.
For a custom-library user this returns to the live custom file, including edits
made since switching. Otherwise Studio validates its saved copy of the previous
library. Rollback also verifies your current overlay and offers the same open-session
review. If validation fails, the current library is retained.

After an app update, a newer bundled reference library takes precedence over an
older downloaded selection, even offline or with automatic checks disabled.
The prior selection remains available for rollback.

## Updates requiring a newer app

If an update needs a newer Studio version or introduces fields this version
cannot read, a calm message explains the requirement and offers **Check for app
updates**. Your active library and results stay unchanged. Studio never loads an
unsupported library by skipping unknown fields.

See the [developer contract](../development/standards-updates.md) for implementation details.
