"""Per-analysis laser catalogue, provenance and pre-change export goldens."""

from dataclasses import replace
import json
import hashlib

import pandas as pd
import pytest

from UPbRPy.export_table import (
    LASER_METADATA_COLUMNS, ExportSettings, build_export_table, build_footnotes,
    export_column_preset, matching_column_preset, update_export_settings,
)
from export_golden_helpers import GOLDENS, bundle_snapshot, golden_pipeline, workbook_cells
from test_export_table import synthetic_pipeline
from test_laser_exports import laser_pipeline
from UPbRPy.laser_exports import STAGE_COLUMNS


def laser_columns(table):
    return tuple(c for c in table.columns if c.group == "Laser metadata")


@pytest.mark.parametrize("laser", [False, True], ids=["no_laser", "laser_excluded"])
def test_pre_change_export_goldens(tmp_path, laser, monkeypatch):
    # This comparison guards the export layout and data, across releases.
    # Freeze the original synthetic software identity, not the standards or
    # any calculated quantities. Live software provenance has separate tests.
    monkeypatch.setattr("UPbRPy.pipeline.package_version", lambda: "0.1.12")
    monkeypatch.setattr("UPbRPy.export_table._git_commit", lambda: "38fc4cc37c79")
    settings = ExportSettings(excluded_columns=tuple(c.key for c in LASER_METADATA_COLUMNS)) if laser else None
    actual = bundle_snapshot(golden_pipeline(laser), tmp_path, settings)
    expected = (GOLDENS / ("laser_excluded.json" if laser else "no_laser.json")).read_text()
    # Compare parsed objects for a useful path/sheet/cell-level assertion diff.
    assert json.loads(actual) == json.loads(expected)
    # Frozen from Studio 0.1.17 (157e800), before calibration-fit propagation.
    # Metadata may change; every result CSV must retain its original bytes.
    digest = hashlib.sha256()
    result_csvs = {name: text for name, text in json.loads(expected).items()
                   if name.endswith('.csv') and not name.endswith(('/methods.csv', '/table_notes.csv'))}
    assert len(result_csvs) == 12
    for name, text in sorted(result_csvs.items()):
        data = (tmp_path / name).read_bytes()
        assert data == text.encode('utf-8'), name
        digest.update(name.encode('utf-8') + b'\0' + data)
    assert digest.hexdigest() == 'e30a3e030b3d2c0cf698714a9d67970371c9d91a09348a12d03b2c62b17a412b'


@pytest.mark.parametrize("source", ["lase", "manifest"])
def test_constant_fields_default_on_and_missing_records_blank(source):
    pipeline = laser_pipeline(source)
    if source == "lase":
        rows = dict(pipeline.laser_tie.rows)
        missing = next(iter(rows))
        rows[missing] = replace(rows[missing], status="unlinked")
        pipeline.laser_tie = replace(pipeline.laser_tie, rows=rows)
    else:
        missing = pipeline.session_manifest.acquisitions[0].label
        pipeline.session_manifest = replace(pipeline.session_manifest, acquisitions=tuple(
            replace(row, laser=None) if row.label == missing else row for row in pipeline.session_manifest.acquisitions))
    table = build_export_table(pipeline)
    columns = laser_columns(table)
    assert {c.key for c in columns} >= {"laser_spot_um", "laser_fluence_j_cm2", "laser_rep_rate_hz",
        "laser_shot_count", "laser_output_pct", "laser_spot_shape"}
    assert all((c in table.visible_columns()) == (c.key not in STAGE_COLUMNS) for c in columns)
    assert all(not c.optional for c in columns)
    groups = list(dict.fromkeys(c.group for c in table.columns))
    assert groups[:3] == ["Analysis", "Laser metadata", "Composition"]
    rows = table.rows.set_index("spot_name")
    assert all(pd.isna(rows.loc[missing, c.key]) for c in columns)
    assert set(rows.laser_spot_um.dropna()) == {20.}
    assert set(rows.laser_shot_count.dropna()) == {100}
    assert set(rows.laser_spot_shape.dropna()) == {"Circle"}


def test_only_populated_fields_and_no_laser_no_group():
    pipeline = laser_pipeline()
    pipeline.laser_tie = replace(pipeline.laser_tie, rows={label: replace(row, shot_count=None,
        spot_shape="", output_pct=None) for label, row in pipeline.laser_tie.rows.items()})
    table = build_export_table(pipeline)
    keys = {c.key for c in laser_columns(table)}
    assert not keys.intersection({"laser_shot_count", "laser_spot_shape", "laser_output_pct"})
    assert not laser_columns(build_export_table(synthetic_pipeline()))
    pipeline.laser_tie = replace(pipeline.laser_tie, rows={})
    assert not laser_columns(build_export_table(pipeline))


def test_subset_none_presets_old_settings_and_footnote():
    pipeline = laser_pipeline()
    table = build_export_table(pipeline, ExportSettings.from_dict({"operator": "Old settings"}))
    keys = {c.key for c in laser_columns(table)}
    notes = [n for n in build_footnotes(table, pipeline) if n.id == "laser"]
    assert len(notes) == 1
    assert all(value in notes[0].text for value in (".lase log tied by spot number", "synthetic.lase", "a" * 64))
    subset = update_export_settings(table, replace(table.settings, excluded_columns=("laser_fluence_j_cm2",)))
    assert "laser_fluence_j_cm2" not in {c.key for c in subset.visible_columns()}
    assert "laser_spot_um" in {c.key for c in subset.visible_columns()}
    none = update_export_settings(table, replace(table.settings, excluded_columns=tuple(keys)))
    assert not any(c.group == "Laser metadata" for c in none.visible_columns())
    assert "laser" not in {n.id for n in build_footnotes(none, pipeline)}
    assert matching_column_preset(table, table.settings) == "publication"
    for name in ("publication", "everything", "minimal"):
        optional, excluded = export_column_preset(table, name)
        assert keys.issubset(excluded) if name == "minimal" else not keys.intersection(excluded)
        settings = replace(table.settings, optional_columns=optional, excluded_columns=excluded,
            include_stage_coordinates=name == "everything")
        assert matching_column_preset(table, settings) == name
        selected = {c.key for c in update_export_settings(table, settings).visible_columns()}
        assert set(STAGE_COLUMNS).issubset(selected) if name == "everything" else not selected.intersection(STAGE_COLUMNS)


def test_existing_tie_timing_and_manifest_timestamps_are_not_recomputed():
    pipeline = laser_pipeline()
    pipeline.laser_tie = replace(pipeline.laser_tie, rows={label: replace(row,
        laser_on=1.25, laser_off=11.25, duration=10., scan_position=i + 1)
        for i, (label, row) in enumerate(pipeline.laser_tie.rows.items())})
    table = build_export_table(pipeline)
    assert table.rows.laser_on_s.eq(1.25).all()
    assert table.rows.laser_duration_s.eq(10.).all()
    pipeline = laser_pipeline("manifest")
    from datetime import datetime, timezone
    start = datetime(2030, 1, 2, 10, 0, tzinfo=timezone.utc)
    pipeline.session_manifest = replace(pipeline.session_manifest, acquisitions=tuple(
        replace(row, laser=replace(row.laser, laser_on_at=start)) for row in pipeline.session_manifest.acquisitions))
    table = build_export_table(pipeline)
    assert table.rows.laser_start.eq(start.isoformat()).all()


def test_all_table_products_share_laser_catalogue(tmp_path):
    from UPbRPy.reproducibility import export_reduction_bundle
    pipeline = golden_pipeline(True)
    table = build_export_table(pipeline)
    bundle = export_reduction_bundle(pipeline, tmp_path, table=table)
    assert not bundle.warnings
    csv = (tmp_path / "session_results_table.csv").read_text(encoding="utf-8-sig")
    markdown = (tmp_path / "session_results_table.md").read_text()
    assert "Laser metadata: Spot size" in csv and "Spot size" in markdown
    for filename, sheets in (("session_results_table.xlsx", ("Table", "Table S3 Standard data")),
                             ("session_results_table_SI.xlsx", ("Table S2 Sample data", "Table S3 Standard data"))):
        cells = workbook_cells(tmp_path / filename)
        for sheet in sheets:
            text = " ".join(value for _, value in cells[sheet])
            assert "Laser metadata" in text and "Spot size" in text and "20" in text


def test_conditional_laser_catalogue_documented():
    from test_data_model_docs import DOCS, pipe_table
    documented = pipe_table(DOCS / "export-table.md", "Laser metadata columns")
    assert {row["Key"] for row in documented} == {c.key for c in LASER_METADATA_COLUMNS}
    for column in LASER_METADATA_COLUMNS:
        row = next(row for row in documented if row["Key"] == column.key)
        assert (row["Group"], row["Label"], row["Unit"], row["Footnote ids"]) == (
            column.group, column.label, column.unit, "laser")


def test_mixed_session_si_laser_order_choices_and_glass(tmp_path):
    from UPbRPy.supplement import supplement_session, write_supplement_xlsx
    from test_supplement import WorkbookXML
    sessions = [supplement_session(synthetic_pipeline(), label="No log"),
        supplement_session(laser_pipeline(), ExportSettings(excluded_columns=("laser_spot_um",)), label="Hidden"),
        supplement_session(laser_pipeline(), label="Selected")]
    # Concentration glasses carry their tied acquisition metadata too.
    sessions[-1].table.rows.loc[sessions[-1].table.rows.index[0], "role"] = "glass"
    xml = WorkbookXML(write_supplement_xlsx(sessions, tmp_path / "mixed.xlsx"))
    for sheet in (2, 3):
        rows = xml.rows(sheet)
        groups = [value for value in rows[1].values() if value]
        assert groups[:3] == ["Analysis", "Laser metadata", "Composition"]
        spot_col = next(key for key, value in rows[2].items() if value.startswith("Spot size"))
        records = [row for row in rows[3:] if row.get("B") in {"No log", "Hidden", "Selected"}]
        assert records
        for row in records:
            assert row.get(spot_col, "") == ("20" if row["B"] == "Selected" else "")
    glass = sessions[-1].table.rows.iloc[0].spot_name
    assert any(row.get("C") == glass and row.get(spot_col) == "20" for row in xml.rows(3))


def test_existing_synthetic_lase_parser_and_spot_number_tie(tmp_path):
    from test_laserlog import SETTINGS, scan_row, write_lase, firing
    from test_laser_tie import acquisitions
    from UPbRPy.laserlog import read_lase
    from UPbRPy.laser_tie import tie_laser_log
    pipeline = synthetic_pipeline()
    log = read_lase(write_lase(tmp_path, [scan_row(i, description=f"Unrelated name {90 + i}",
        ablation=SETTINGS.replace("25µm", f"{20 + i}µm"), data=firing(minute=i)) for i in range(7)]))
    acqs = [replace(acq, label=label) for acq, label in zip(acquisitions(log, (3600.,) * 7),
        pipeline.experiment.spot_names)]
    pipeline.laser_tie = tie_laser_log(log, acqs)
    table = build_export_table(pipeline)
    for i, label in enumerate(pipeline.experiment.spot_names):
        row = table.rows.set_index("spot_name").loc[label]
        assert row.laser_spot_um == 20 + i
        assert row.laser_scan_position == i + 1
        assert row.laser_on_s == pipeline.laser_tie.rows[label].laser_on
