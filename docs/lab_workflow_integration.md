# UPbRPy Studio in the lab workflow: database mode

**Status:** implemented 2026-11-03 (steps 1 to 5 of section 4: commits
44f9104, 8fcd4a7, cca3195, 21bf44f), verified end to end on macOS against a
local UPbDB with the full 197-spot `Apatite_20Mar25` session (link with
handoff code, fetch, auto-pick, reduce, submit, prefer; preferred dates equal
to UPbDB's own script reduction of the same bundle). The Windows
registration (`--register-url-scheme`) and a frozen-app launch by a real
`upbr://` click are not yet tried on a machine. Part of the cross-repository
contract `upblab/docs/WORKFLOW.md` v1 (sections 3.2, 3.3 and 4), which wins
where the two differ; UPbDB's `docs/workflow_api.md` gives the server's
exact shapes. `GUI/roadmap.md` keeps the architecture of Studio itself.

## 1. What changes and what does not

UPbRPy Studio stays a native PySide6 + pyqtgraph application, and the engine
in `UPbRPy/` stays free of Qt, HTTP and database code. Standalone use is
unchanged: open a Qtegra export directory or a `.upbr`, reduce, export the
reduction bundle. **Database mode** adds one optional way in and one way out:

- **In:** open a session from a UPbDB server. Studio fetches the
  *session bundle* (`raw/` CSVs byte-identical, `session_manifest.toml`, a
  pre-filled `.upbr` with an `origin` block) and opens it exactly as a local
  folder. It arrives through a link, `upbr://session/<id>?server=&code=`,
  from UPb Studio or a browser, or through **File > Open from database…**.
- **Out:** **Submit to database** posts the *reduction bundle* that
  `export_reduction_bundle` already writes to the session's origin server,
  and records the returned run id in the `.upbr`. **Mark as preferred** calls
  the server once more.

A user without the database can receive a session bundle as a zip and send a
reduction bundle back as a zip; the files are identical to what database mode
moves over HTTP.

## 2. Pieces

| Piece | Where | Notes |
| --- | --- | --- |
| `[database]` extra | `pyproject.toml` | `requests` (or `httpx`) and `keyring`; the GUI imports them lazily and shows the two database actions disabled with a one-line reason when the extra is missing |
| client | `UPbRPy/integration/upbdb.py` | thin, typed, no Qt: `exchange_code`, `fetch_session_bundle`, `submit_reduction`, `prefer_run`, `whoami`; bearer token per server stored in the OS keychain (`keyring`, service `UPbRPy`), never in files; errors mapped to messages the GUI can show |
| `origin` in the project | `UPbRPy/project.py` | format version 2, additive: `origin { server, session_id, session_key, export_sha256, exported_at, run_id? }`; version 1 files still load |
| manifest provenance | `UPbRPy/pipeline.py` `manifest()` | `hash_inputs=True` by default in `export_reduction_bundle`; `reference_library_version` from `library.toml`; `metadata.origin` echoing the project's origin (UPbDB plan section 8.3) |
| session manifest | `UPbRPy/io.py` | `read_experiment_data` accepts `session_manifest.toml` beside `raw/` for sample aliases, separator and optional laser data; the GUI also pre-fills the reference-material plan |
| URL scheme | `GUI/main.py`, `packaging/UPbRPyStudio.spec`, installer | `--open` accepts a directory, a `.upbr`, a session-bundle zip, or a `upbr://` URL; macOS `CFBundleURLTypes` for `upbr` in the spec and a `QFileOpenEvent` handler; Windows registry entry `HKCU\Software\Classes\upbr` written by the installer (and offered on first run of a portable build); a second launch hands the URL to the running instance (local socket) |
| database mode UI | `GUI/` | a "Database" group in the File menu: Open from database… (server URL and sign-in: password, or ORCID through the system browser returning to `upbr://auth/callback?code=`), Submit to database, Mark as preferred; the origin shown in the window title and the project panel; a status row with the run id after a submit |
| cache | `~/UPbRPy/sessions/<session_key>/` | one folder per fetched session; the bundle hash tells Studio whether a re-fetch is needed; the user may move it |
| tests | `tests/` | a pytest fixture that serves a fake UPbDB (`http.server` in a thread) with the export, exchange, import and prefer routes; project format v2 round trip; `--open upbr://` parsing; manifest provenance |

## 3. The exchange

When `session_manifest.toml` declares a top-level `format`, it must be
`"upbdb-session-bundle"` or the legacy `"laicpmsdb-session-bundle"`.
Manifests without that optional field still load.

```text
browser or UPb Studio ── upbr://session/<id>?server=S&code=C ──> Studio
Studio ── POST S/v1/auth/exchange {code} ──> bearer token (keychain)
Studio ── GET  S/v1/sessions/<id>/export/upbrpy ──> zip ──> ~/UPbRPy/sessions/<key>/
Studio opens <key>/<key>.upbr (origin set) ── reduce locally ── export_reduction_bundle
Studio ── POST S/v1/sessions/<id>/runs/import (multipart zip) ──> {run_id, counts, quarantine}
Studio ── POST S/v1/sessions/<id>/runs/<run_id>/prefer ──> ok
```

Without `code`, Studio uses the keychain token for `S`, else asks to sign
in. Every request carries `User-Agent: UPbRPy-Studio/<version>`.

## 4. Order of work

1. Project format v2 with `origin`; manifest provenance; `session_manifest.toml`
   in the reader (engine only, no GUI).
2. The client module and the fake-server tests.
3. `--open` of `.upbr`, zips and `upbr://` URLs; the scheme registration in
   the PyInstaller spec and installer; single-instance hand-off.
4. The File > Database actions and the sign-in dialog.
5. End-to-end against a local UPbDB with the fixture session
   `Apatite_20Mar25`: open through the link, reduce, submit, prefer, and
   compare the preferred ages with the frozen publication tables.

Done when a session page in UPbDB launches Studio on a Mac and on
Windows, the reduction appears in the database, and the standalone test
suite still passes with the `[database]` extra absent.

## 5. Choices made while implementing

- `origin.export_sha256` is the SHA-256 of `session_manifest.toml` (the
  server's `X-Export-SHA256`), not of the zip, which is streamed and not
  reproducible. Studio verifies each distinct raw file once and revalidates
  an intact cached bundle with `If-None-Match`. A 304, or a 200 with the same manifest
  hash, reuses the folder without reading the response body. A damaged cache
  triggers a full download. Zip downloads are streamed, hashed in chunks and
  extracted once into staging before installation. An equal hash keeps the
  cached folder, saved project included; a different one moves it aside as `<key>.superseded-<UTC time>`.
- `origin.server` is replaced by the base URL Studio actually used, since the
  keychain token belongs to that URL.
- The reduction zip has its files at the top level and includes
  `<session_key>.upbr`; a resubmission sends `supersedes=<previous run_id>`.
- `upbr://run/<id>` opens a cached `.upbr` whose `origin.run_id` matches, else
  asks `GET /v1/runs/{id}` for the session and fetches it.
- A session manifest's `sep` and `[samples]` win over a mineral preset's
  defaults in Studio (explicit project settings still win), and only `raw/*.csv`
  are hashed as inputs.

### On-behalf submission (ADR-0007 step 6, 2026-11-18)

Opening another person's session uses the existing handoff and the signed-in
account's token. The server decides whether a write requires oversight consent.
An explicit Write or Admin role is ordinary collaboration and needs no oversight
header or additional prompt.

`submit_reduction(server, session_id, bundle_dir, *, supersedes=None,
idempotency_key=None, on_behalf=False)` and
`prefer_run(server, session_id, run_id, *, idempotency_key=None, on_behalf=False)`
send `X-UPbDB-Oversight: on-behalf` only when `on_behalf=True`. A 403 with
`code="oversight_confirm"` raises
`OversightConfirmationRequired(owner: str, *, details: str = "")`, a
`PermissionDenied` subclass with `.owner`, `.status=403` and
`.code="oversight_confirm"`. Other 403 replies remain `PermissionDenied`.

When submission receives this error, Studio asks: “This session belongs to
&lt;owner&gt;. Submit this run on their behalf? It will be recorded as your run on
their session.” Confirming resends the prepared bundle once with the header;
Cancel stops the action and sends no further request. The original
`Idempotency-Key` and multipart bytes are reused for confirmation and any later
network retry. A lost response can therefore be replayed without creating a
second run. Consent belongs to this one action; a later submission asks again.
Repeated oversight errors are shown without another automatic resend.

Submission never marks a run preferred. **Mark as preferred** remains a separate
action with separate consent. If its request receives `oversight_confirm`, Studio
asks: “Also mark it as the preferred run for &lt;owner&gt;'s session?” Only Yes resends
that action with `on_behalf=True`; submission consent does not authorize it.
The first request identifies the oversight requirement and is rejected without
changing the preferred run. The server records `run_by` as the signed-in account
and `on_behalf_of` as the session owner; Studio does not change ownership fields.
No oversight state is saved in the project or applied to another tab.

## 6. Qtegra input layer for UPbDB

The UPbRPy input layer was implemented on 2026-11-04 and updated 2026-11-05.
The UPbDB `POST /v1/sessions/ingest` endpoint and watcher should import
these readers
rather than maintain another parser. The Rich single CSV is the canonical
record; a per-spot folder supplies companion metadata and remains an
accepted standalone input. Y-only exports are unsupported because they have
no time information. The export and storage contract is
[`qtegra_export_formats.md`](qtegra_export_formats.md), especially
[Where it lands](qtegra_export_formats.md#where-it-lands). The storage changes
below describe the UPbDB integration contract.

### Changed 2026-11-05

For UPbDB ingest callers:

- Removed `read_upbr_csv(path, *, cycle_time_s=None, acquisition_gap_s=0.0)`
  and `Acquisition.start_offset_s`.
- Removed `acquisition_gap_s`; Y-only exports no longer have nominal timing.
- Milestone 2 adds reduced Rich support to
  `read_rich_csv(path, *, cycle_time_s=None)` and
  `open_qtegra(path, *, cycle_time_s=None)`, and restores keyword-only
  `cycle_time_s=None` and the reconstructed-times `UserWarning` in
  `read_experiment_data`. This keyword now controls only Rich sweep timing
  when StartTime exists and Time rows do not; recorded Time and per-spot
  input ignore it.
- Rich capabilities now reflect optional row groups. Minimum: two headers,
  MainRuns Y for every channel, and MainRuns Time or StartTime. Merge requires
  Rich StartTime; reconstructed times are retained without comparing them
  to recorded companion times.
- Removed the `"upbr"` result from `detect_format`, session formats and
  source formats. Added exported `UnsupportedQtegraFormat(ValueError)` for
  single CSVs with MainRuns Y but no Time or StartTime.
- Without StartTime a Rich session carries the warning "No StartTime row:
  acquisitions are placed back to back on the session time axis;
  time-dependent drift corrections are approximate."
- `read_rich_csv` and `detect_format` reject a file without header row 2
  ("Missing acquisition label row (header row 2) ...").
- Reference library: `zircon/S513.toml` and `zircon/LTSE.toml` added (51
  material files); `sources.toml` entries now require `kind` and accept
  `no_doi_reason`, `status` and kind `lab_compilation`; new
  `UPbRPy.standards.check_reference_sources(path=None) -> list[str]`.
- No engine symbols were renamed. `times_reconstructed`,
  `nominal_cycle_time_s` and `DEFAULT_CYCLE_TIME_S` remain available.
- Studio (GUI only): new `GUI.studio_window.StudioWindow`; `MainWindow` is one
  tab. Signals `next_window_requested`, `open_project_in_new_window_requested`
  and `open_experiment_in_new_window_requested` are replaced by
  `next_tab_requested`, `open_project_requested(str)` and
  `open_source_requested(str)`; `StudioWindowController.create_window` returns a
  `StudioWindow`.

### Reader API: `UPbRPy.qtegra`

These declarations give the current constants, dataclass fields and public
signatures; method bodies are omitted. `np` is numpy, `Path` is
`pathlib.Path`, `datetime` is `datetime.datetime`, and `dataclass` and `field`
come from `dataclasses`.

```python
CAPABILITIES = frozenset({
    "timestamps", "stop_times", "per_channel_time", "analog_counter", "mass",
    "dwell_xcal", "instrument_state", "sequence_fields", "user",
})
COUNTER_SATURATED = -33.0
DEFAULT_CYCLE_TIME_S = 0.4255

class UnsupportedQtegraFormat(ValueError): ...

@dataclass(frozen=True)
class Channel:
    name: str
    mass: float | None = None
    dwell_s: float | None = None
    xcal: float | None = None

@dataclass
class Acquisition:
    label: str
    sequence_index: int
    channels: tuple[Channel, ...]
    y: np.ndarray
    time: np.ndarray | None
    analog: np.ndarray | None = None
    counter: np.ndarray | None = None
    start_text: str | None = None
    start: datetime | None = None
    stop_text: str | None = None
    stop: datetime | None = None
    tune_name: str | None = None
    tune_settings: dict[str, float | str] = field(default_factory=dict)
    readbacks: dict[str, float | str] = field(default_factory=dict)
    sequence_fields: dict[str, str] = field(default_factory=dict)
    user: str | None = None
    spot_number: int | None = None
    source_path: Path | None = None
    _data_dtypes: dict[str, str] = field(default_factory=dict, repr=False)

    @property
    def channel_names(self) -> tuple[str, ...]: ...
    @property
    def n_sweeps(self) -> int: ...
    @property
    def sweep_time(self) -> np.ndarray | None: ...
    @property
    def time_per_channel(self) -> bool: ...
    def channel_index(self, name) -> int: ...

@dataclass(frozen=True)
class SourceFile:
    path: Path
    sha256: str
    format: str

@dataclass
class QtegraSession:
    acquisitions: list[Acquisition]
    format: str
    capabilities: frozenset[str]
    sources: tuple[SourceFile, ...]
    software: str | None = None
    machine: str | None = None
    pulse_counting_threshold: float | None = None
    clock_offset_hours: float | None = None
    clock_offset_seconds_median: float | None = None
    times_reconstructed: bool = False
    nominal_cycle_time_s: float | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def channel_names(self) -> tuple[str, ...]: ...
    @property
    def labels(self) -> list[str]: ...
    def acquisition(self, label) -> Acquisition: ...
    def has(self, capability) -> bool: ...

def read_rich_csv(path, *, cycle_time_s=None) -> QtegraSession: ...
def read_spot_folder(path) -> QtegraSession: ...
def read_spot_file(path) -> Acquisition: ...
def merge(rich: QtegraSession, folder: QtegraSession, *, rtol=1e-12) -> QtegraSession: ...
def recover_xcal(session_or_acquisition) -> dict[str, float]: ...
def detect_format(path) -> str: ...
def open_qtegra(path, *, cycle_time_s=None) -> QtegraSession: ...
```

`y`, `analog` and `counter` have shape `(n_sweeps, n_channels)` in instrument
channel order; missing cells stay NaN, and counter saturation stays `-33`.
Recorded Rich `time` has the same shape; reconstructed Rich and per-spot
`time` have shape `(n_sweeps,)`. `sweep_time` selects the first channel when
time is per channel. Trailing sweeps with no Y are dropped; interior missing cells stay
missing. `_data_dtypes` is internal compatibility metadata for experiment
tables; ingest need not store it.

Single CSV acquisitions retain sequence order. Per-spot acquisitions are
sorted by start time, with file-name ties; `sequence_index` is one-based.
`read_spot_file` returns one acquisition with `sequence_index=0`.
`SourceFile.format` is `"rich"` or `"spot"`; `QtegraSession.format`
is `"rich"`, `"spot_folder"` or `"rich+spot_folder"`. Each source
has a SHA-256 of the original file bytes.

`detect_format` returns `"rich"`, `"spot"`, `"spot_folder"` or
`"folder"`, or raises `ValueError`. `open_qtegra` reads a file directly;
for a folder it discovers Rich in that folder and per-spot files there or
in one immediate companion subfolder. It merges companions by label,
skips Y-only exports with the warning `Ignored <name>: no time information
(Y-only export).`, and rejects multiple Rich files or ambiguous companions.
If no usable export exists, it raises the unsupported-file error. Direct
Y-only file detection and opening raise `UnsupportedQtegraFormat` with a
message starting `Unsupported Qtegra export: no time information` and export
instructions. A Time row in the first channel block or StartTime in the
footer identifies time information. Reduced Rich reading needs the two
headers, MainRuns Y for every channel, and Time or StartTime; other groups
are optional. The footer scan handles any number of metadata rows and no
footer at all.

`merge` returns a new session, validating channel order, Y, NaN masks and
first-channel times (`rtol=1e-12`, `atol=0`). StartTime is needed for every
Rich acquisition, otherwise merge raises ValueError. Reconstructed Rich
times are retained and skip the companion-time equality check.
Every Rich label must have a companion; extras produce a warning. It takes
dwell/xcal, software, machine
and pulse-counting threshold from the folder, fills empty Rich instrument
state dictionaries, and retains both sources. `recover_xcal` returns each
channel's median `y / analog` on saturated sweeps with finite Y and finite,
nonzero analog; channels without such sweeps are absent.

### Experiment adapter and detector calibration

Import the adapter from `UPbRPy.io`:

```python
def experiment_from_session(session, sep="_", sample_aliases=None): ...

def read_experiment_data(
    directory, primary_channel='29Si', baseline_sweep_n=10, peak_sweep_n=20,
    threshold=0.1, filter_percentile=70, baseline_offset=2, plateau_offset=2,
    sep=None, sample_aliases=None, selection_channels=None,
    selection_method='threshold', selection_fallback_methods=(),
    selection_options=None, signal_duration_limit_seconds=None,
    session_manifest=None, *, detector_calibration=None, cycle_time_s=None,
    restored_selections=None, laser_qc_threshold_s=DEFAULT_LASER_QC_THRESHOLD_S,
    signal_duration_limit_source="fixed", laser_tie=None,
    laser_tie_confirmed=False,
): ...
```

`experiment_from_session` returns `(experiment, element_channels, total_data)`
before automatic window selection; `read_experiment_data` also initializes
selections. `experiment` contains `spot_names`, `sample`, `spot_paths`,
`spot_starting_times` in session seconds, and the six initially empty
baseline/plateau/signal start/end columns. `total_data` contains `Time` in
session seconds (using each acquisition's first-channel sweep time), Y
columns, `spot_name` and `sample`. Samples are the first label component
split at `sep`, with case-insensitive aliases applied. JSON-safe input
provenance is in `experiment.attrs["qtegra"]`: `format`, `capabilities`,
`sources`, `times_reconstructed`, `nominal_cycle_time_s`,
`clock_offset_hours`, `software`, `machine`, `warnings`.

Import detector calibration from `UPbRPy.calibration`:

```python
@dataclass
class ChannelCrossCalibration:
    channel: str
    qtegra_factor: float | None
    factor: float
    factor_se: float
    intercept: float
    intercept_se: float
    n_points: int
    n_acquisitions: int
    times_s: np.ndarray | None = None
    factors: np.ndarray | None = None
    factors_se: np.ndarray | None = None
    raw_factors: np.ndarray | None = None
    acquisition_labels: list[str] = field(default_factory=list)

    def factor_at(self, t_s) -> np.ndarray: ...

@dataclass
class CrossCalibration:
    mode: str
    on: str
    window: tuple[float, float]
    channels: dict[str, ChannelCrossCalibration]
    primary_standard: str | None = None
    smoothing_s: float = 1800.0
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict: ...

def fit_cross_calibration(session, channel=None, window=(1e5, 2.4e6),
                          on="all", mode="constant", *, primary_standard=None,
                          sep="_", smoothing_s=1800.0) -> CrossCalibration: ...
def apply_cross_calibration(session, calibration) -> QtegraSession: ...
```

`channel` is a name, a list of names, or `None` for all eligible channels.
`mode` is `"qtegra"`, `"constant"` or `"drift"`; `on` is `"all"` or
`"primary_standard"`. The latter requires `primary_standard` and matches
the first label component case-insensitively. Constant and drift require
`analog_counter`; Qtegra mode records exported/recovered factors without
fitting and applies an unchanged copy.

The constant fit is OLS `counter = factor * analog + intercept`, with
finite, positive analog and valid counter inside the inclusive window.
Standard errors use residual variance with `n-2` degrees of freedom. Drift
fits per-acquisition slopes with at least five overlap points, holding the
constant fit's intercept fixed (`n-1` degrees of freedom). It smooths them
with a Gaussian kernel in session seconds, bandwidth `smoothing_s` and
inverse slope-variance weights. `times_s` are mean overlap-point times;
drift arrays and `acquisition_labels` are chronological. In drift mode
`factor` is the inverse-variance weighted mean of the raw slopes;
`factor_at` interpolates the smoothed factors linearly and holds endpoint
values outside their time range. Without qualifying drift fits it retains
the constant fit and records a warning. Errors are one standard error.

`apply_cross_calibration` returns a deep copy, replacing saturated Y with
`analog * factor_at(session_time)` only for calibrated channels with finite
analog. The intercept is reported but not applied; other Y cells and source
measurements are retained. `to_dict()` returns JSON-safe settings, warnings
and channel diagnostics (including drift arrays in drift mode); unknown or
nonfinite numbers become `None`.

### Capabilities, clocks and precision

| Session | Capabilities |
| --- | --- |
| Full Rich | `timestamps`, `stop_times`, `per_channel_time`, `analog_counter`, `mass`, `instrument_state`, `sequence_fields`, `user` |
| Reduced Rich | Only capabilities supplied by exported row groups; never `dwell_xcal` |
| Per-spot folder | `timestamps`, `instrument_state`, `dwell_xcal` |
| Rich + per-spot folder | Union of the Rich and folder capabilities |

Both recorded clocks are naive. Rich start/stop text is ISO 8601 with seven
fractional digits; parsing truncates to six fractional digits (microseconds)
while `start_text` and `stop_text` keep the original strings. Per-spot
`start_text` keeps its `MM/DD/YYYY hh:mm:ss AM/PM` timestamp and
`sequence_fields["spot_file_start_text"]` keeps the complete first line
without its terminator, also retained after merge. In this session the
per-spot clock is 7 h ahead of Rich and has only whole seconds. Merge never
shifts either clock: `clock_offset_hours` is the median folder-minus-Rich
offset rounded to the nearest 0.25 h (7.0 here), and
`clock_offset_seconds_median` stores the unrounded median. Store both
original texts and use the session's time-zone setting to resolve aware UTC
instants; never silently reinterpret the clocks.

Without MainRuns Time rows, Rich StartTime supplies calendar acquisition
starts and sweep offsets are `np.arange(n_sweeps) * cycle_time_s` (1-D).
None uses `DEFAULT_CYCLE_TIME_S` (0.4255 s, the Boise median sweep spacing);
explicit spacing must be finite and positive. StopTime includes overhead
and is never used to estimate spacing. `times_reconstructed=True` and
`nominal_cycle_time_s` record this choice in the session and experiment attrs.
The reader adds one session warning and `read_experiment_data` emits one
UserWarning mentioning reconstructed timing. With recorded Time rows these
fields remain False and None, and `cycle_time_s` is ignored; per-spot input
also ignores it. In-memory sessions retain their existing times.

With Time but no StartTime, experiment import uses a continuous axis in
sequence order: the next acquisition starts after the previous last sweep
by its median sweep spacing. Calendar gaps cannot be recovered.

Optional groups set `mass` (X [u]), `instrument_state` (TuneSettings or
StatusReport), `user` (Info/UserName), `timestamps` (StartTime), `stop_times`
(StopTime), and `sequence_fields` (BrigidMS or PMIAnalyteLaser, any subset).
Time rows set `per_channel_time`. Both Analog and Counter are needed for
`analog_counter`; an unpaired group is ignored with a session warning naming
the missing one. Absent fields remain None or empty dictionaries.

Rich prints Y with 17 significant digits, sufficient to round-trip a
double; per-spot CSVs print 15. For example, Rich
`449124.38355127671` becomes `449124.383551277` per spot. Keep Rich precision
and validate companions with the merge tolerance, not bitwise equality.

### What UPbDB should store

- Accept a Rich file, a per-spot folder, or both at ingest and in the
  watcher. Preserve the Rich CSV as a `RawAsset`, like each per-spot file,
  with original bytes and source SHA-256. Reject Y-only exports without time
  information. Keep full analytical files outside this code repository.
- Extend the Parquet sweep schema with nullable `analog`, `counter` and
  per-channel `time` columns. Preserve missing values and the counter
  saturation sentinel; reduction uses `y`.
- Store `Acquisition.channels` in instrument order with mass, dwell and
  xcal when known. Keep the session software, machine and pulse-counting
  threshold, and the two flat dictionaries `tune_settings` and `readbacks`
  in `instrument_state` (plus the tune name). Empty state values are
  omitted by the readers.
- Add acquisition `sequence_fields` JSON (original strings, including
  empty values) and a session-level `capabilities` list. Retain user,
  sequence index, original start/stop texts, clock-offset metadata,
  reconstruction flags and warnings. Labels join acquisitions to samples
  and spots using the session separator/aliases. Store Rich's
  `Laser Scan Position Number` as `spot_number` and check it against the
  trailing label number; the reader warns on a mismatch.
- Keep detector calibration as reduction provenance alongside raw Y. In
  UPbRPy the applied record is `experiment.attrs["detector_calibration"]`
  and the top-level `detector_calibration` in `reduction_manifest.json`;
  `PipelineConfig.detector_calibration` and the `.upbr` retain the choice,
  and publication-table settings report the mode and per-channel factors.
  Store each calibration choice with its reduction run and preserve raw assets.

UPb Studio needs only the file types its shell opens. Bracketeer's
sample-list columns correspond to Rich's `BrigidMS`/`PMIAnalyteLaser` rows,
which reconcile the planned sequence with acquired labels.

## Laser logs (Chromium `.lase`)

Studio can upload a loaded local log with **File > Upload laser log to UPbDB…**,
or **Also upload to UPbDB** in the fresh-import offer. The upload confirmation
shows the original filename, size, server, lab and editable IANA time zone.
Accounts with several labs must choose one; accounts without a lab cannot upload.
The session's recorded zone is preferred, otherwise the system zone is used.
No upload happens until confirmed. The original bytes must still match the
loaded tie's SHA-256; changed or missing files must be loaded again. The limit is
20 MB. Studio remains usable without a database installation or sign-in.

A successful upload shows **Uploaded** (201) or **Already in UPbDB** (200), with
the log id. Uploading does not tie it. A linked database session offers a separate
**Tie to this session in UPbDB…** step: preview Position matches at 30 s, review
linked/doubtful/unlinked counts, then confirm saving that revision. HTTP 409
requires a refreshed preview and another confirmation. Other sessions can be
tied in UPb Lab's Laser logs page. These server writes do not replace local
laser timing, selections or reduction results. Servers returning 404/405 on
upload disable the action for that server until Studio restarts, without probes.

The optional client API in `UPbRPy.integration.upbdb` is:

```python
upload_laser_log(server, path, *, lab_id=None, time_zone=None) -> dict
preview_laser_log_tie(server, log_id, session_id) -> dict
tie_laser_log(server, log_id, session_id, *, revision) -> dict
laser_upload_availability(server) -> tuple[bool, str]
```

Upload returns server log detail plus `status_code`. Its file digest and options
produce a stable Idempotency-Key; the multipart boundary is deterministic so
retry bodies also match. Different labs or zones use distinct request keys.
The caller must verify the file against the loaded tie before calling this API;
Studio rechecks it before upload and sends a verified snapshot. Preview requests
one row and uses the server's complete session counts, avoiding acquisition-sized
downloads. Network operations run in workers and use connect/stall timeouts.


UPbRPy reads UPbDB's version-2 `session_manifest.toml` laser metadata.
Optional top-level `[[laser_log]]` rows carry identity, SHA-256, instrument,
time zone, `spot_key`, `has_laser_times`, clock offset/spread and link counts;
`[[laser_setting]]` rows group distinct ablation settings by `log_sha256`.
There is no single `[laser]` table. Only linked `[[acquisition]]` rows carry
`laser_log_sha256`, `laser_scan_position`, `laser_on_at`/`laser_off_at`,
ablation settings, `laser_stage_um` and `laser_link_method`. See
[Projects and bundles](data-model/project-and-bundle.md#session-bundle)
for all keys and types. Omit unavailable values and empty laser tables.
Settings-only logs have `has_laser_times=false`, `offset_pairs=0` and no
clock offset or firing times; incomplete firings may omit either endpoint.

UPbDB supplies zone-corrected, aware UTC laser times and an aware acquisition
`started_at`. The acquisition-clock instant is **laser time +
`clock_offset_s`**; subtract that acquisition's `started_at` to obtain its
relative firing window. `clock_offset_s` is the median acquisition-start
minus laser-on difference; `clock_offset_spread_s` is its median absolute
deviation and `offset_pairs` is the pair count. UPbRPy normalizes times to
UTC (tolerating naive values as UTC), drops invalid optional laser values
with row/key warnings, and ignores unknown keys and tables. Missing clock
evidence prevents timing guidance but does not prevent reading settings.

The reported transport delay is the median **data-detected onset minus
clock-corrected laser-on**, requiring at least three successful spot pairs.
With fewer pairs it is unknown. Because the clock offset aligns median
laser-on with median acquisition start, this delay also absorbs Qtegra's
start-to-fire interval: it is a combined shift, not a pure transport time.
Studio's **Laser Δ (s)** QC column shows the onset residual after subtracting that
delay; `laser_onset_flag` marks absolute residuals strictly above the
default 3 s limit (`laser_qc_threshold_s`, set by
`UPbRPy.laser_guidance.DEFAULT_LASER_QC_THRESHOLD_S`). QC is informational and does not
change reduction. Onsets are detected independently of guided selections.

Projects store independent QC onsets in a compact `laser_qc` block. Cold reopen
restores them and recomputes delay/residuals/flags. Complete successful threshold
records use a one-spot template with QC disabled; other records use ordinary
full selection, following the same checks as non-laser projects. Temporary QC
from those picks is discarded. Older projects without this block show empty QC and **QC
onsets are not computed**. Use **Compute laser QC** in the auto-pick panel to
run the optional onset pass in a worker. It retains reviewed windows, manual
flags and cached reductions; save the project to retain the computed onsets.
Valid local cached results still take the existing warm restore path.

**Laser-guided** (`laser_guided`) selection is off by default. When chosen,
it uses laser-on/off plus the session delay; unknown delay uses zero and is
recorded in diagnostics. Missing on allows configured detector fallbacks;
missing off uses ordinary washout detection. The separate **Laser-on
duration** source (`signal_duration_limit_source="laser"`) uses off minus
on as the signal-duration limit, falling back to the fixed limit when that
duration is unavailable. See the
[acquisition model](data-model/acquisition-model.md#optional-laser-guidance).

For standalone use, **File > Load laser log…** previews a `.lase` beside an
open session. Position matches the acquisition spot number to scan index + 1
by default; Description number is the analyst's alternative. The fitted
clock absorbs the difference between the two local clocks. Matches more
than 30 s from that clock are doubtful by default and excluded from timing.
Settings-only ties require confirmation. Unlike UPbDB, standalone loading
has no time fallback for unmatched numbers. See
[standalone session ties](laser_log_format.md#standalone-session-ties)
for matching, review and project persistence.

After importing a fresh session, Studio offers laser data once when it is
available. A saved project never triggers this check, and sessions with manifest
or loaded laser data are skipped. For a database origin, Studio checks only when
signed in to that server: tied logs with times take priority over the single
nearby `.lase` found by the File-menu lookup. The database check and paged fetch
run in workers, revalidating cached responses with ETag. Older servers without
the laser indicators or route are skipped silently. Database ties use their
saved clock offsets without repeating the standalone 30 s matching rule.
For local sessions without a manifest instant, naive acquisition starts use the
database session's IANA `timezone`, with `fold=0` at a repeated local time.
Aware starts retain their instants. A naive clock without a valid zone suppresses
the offer and logs the reason. Corrected laser-on times over one hour from the
acquisition start are dropped and counted as `clock_mismatch`; if more than half
the timed links fail this check, Studio leaves the tie unapplied and reports a
clock or zone mismatch.
Opening a database bundle's empty export project counts as a fresh import;
its prefilled import settings are retained. Saved selections, workspace state
or a reduction-run origin identify existing work and suppress the offer.

**Import…** opens the ordinary preview for a local log or loads the saved
database tie. **Not now** keeps the session as imported and saves
`workspace.laser_offer_declined=true` with the project. File > Load laser log…
remains available. Importing laser data preserves default selections and
reduction numbers; a laser method or duration source remains an explicit choice.

Exports prefill empty laser-system, diameter, repetition-rate and fluence
fields, preserving analyst entries. Varying numeric settings show ranges
and per-spot columns; constant settings need no extra columns. Stage
coordinates may be stored and displayed, but appear in no export—tables,
footnotes, CSV/XLSX, project-export side files or manifests—unless **Include
stage coordinates in exports** (`include_stage_coordinates`) is enabled.
It defaults off, including for old projects. With laser data,
`reduction_manifest.json` gains a `laser` object recording log/clock
provenance, delay, QC, selection choices and ablation combinations; coordinates
require the same opt-in. Studio exports data only and never fits during
export. See [laser export metadata](data-model/export-table.md#laser-metadata).

Sessions without laser data, version-1 bundles and projects saved before L3
keep their existing default selections and reduction numbers.


## Saved compilations in Studio (2026-11-30)

`upbr://compilation/<id>?server=<URL>[&code=<one-time-code>][&via=upblab]`
opens a read-only compilation window. Existing session/run links keep their
behaviour. The usual Studio sign-in is reused; an optional one-time handoff
code is exchanged before any compilation read. No bearer token is in the link.

Studio reads `GET /v1/compilations/{id}`, including its resolution notes, and
then stored session/sample result tables or bulk TIMS date revision details.
The TIMS reader prefers `GET /v1/tims/reduction/date-revisions/details?ids=…`
and falls back to the read-only POST twin only for HTTP 404/405. Pinned date
revisions are not replaced by a newer revision. TIMS run references resolve
through the acquisition's linked fraction and its stored current/latest date.
Missing, invisible and changed sources leave notes while other sources load.

Source reads run on workers. First pages appear progressively; **Load more
results** follows `X-Next-Cursor` on demand. Reads send `limit=200`, reuse the
existing account/server ETag cache and connect/stall timeouts, and clear cached
responses on sign-out. Closing/reopening the view revalidates its sources.
The server must implement limits and cursors on LA session/sample result routes;
older servers return a whole table even when a limit is requested. TIMS details
are requested in batches of at most 200 ids, with no request per analysis.
The status line reports request count and elapsed request time.

Every row keeps a dataset key, source session/run, original point id, method,
analysis date, instrument, sample and recorded basis. Unrecorded metadata stays
explicitly unknown. Dataset toggles, saved colours/markers/dashes and editable
view styles distinguish LA spots and TIMS fractions. Selection and hover identify
the source. Fits use only explicit stored uncertainty branches at the chosen
level. Missing components are never silently substituted. Reference-material,
decay-constant and uncertainty differences require acknowledgement before
pooling. Weighted means and concordia fits use the existing numerical routines;
the view lists the exact source points and uncertainty level for each fit.
No raw data are fetched or reduced by this view.

CSV exports contain stored data only, with all four isotope ages, 207- and
208-method corrected ages and stored preferred dates, including blank columns
when an age was not stored. Every dataset has source/method/filter and recorded
basis footnotes. No fit records, fit tables or fit rows are exported. The
preferred-date rule remains the fixed 1000 Ma transition.
