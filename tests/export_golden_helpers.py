"""Portable export snapshots captured before laser catalogue expansion."""

import json
from pathlib import Path
import re
import zipfile
from xml.etree import ElementTree as ET

from UPbRPy.reproducibility import export_reduction_bundle
from test_export_table import synthetic_pipeline
from test_laser_exports import laser_pipeline
from UPbRPy.pipeline import PipelineStage
from UPbRPy.export_table import _git_commit


GOLDENS = Path(__file__).parent / "fixtures/export_golden"
NS = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
COMMIT = _git_commit()


def normalize(text):
    if COMMIT and COMMIT != "not recorded":
        text = text.replace(COMMIT, "<COMMIT>")
    text = re.sub(r"((?:Data-reduction date|Export date): )\d{4}-\d{2}-\d{2}", r"\1<DATE>", text)
    text = re.sub(r"\b[0-9a-f]{40}\b", "<COMMIT>", text)
    for root in (str(Path(__file__).resolve().parents[1]), str(Path.home())):
        text = text.replace(root, "<PATH>")
    return text


def workbook_cells(path):
    with zipfile.ZipFile(path) as archive:
        shared = (ET.fromstring(archive.read("xl/sharedStrings.xml"))
                  if "xl/sharedStrings.xml" in archive.namelist() else ())
        strings = ["".join(node.itertext()) for node in shared]
        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        relationships = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
        targets = {r.attrib["Id"]: r.attrib["Target"] for r in relationships}
        sheets = {}
        for sheet in workbook.find("s:sheets", NS):
            rid = sheet.attrib["{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"]
            target = targets[rid]
            target = target.lstrip("/") if target.startswith("/") else "xl/" + target
            xml = ET.fromstring(archive.read(target))
            cells = []
            for cell in xml.findall(".//s:sheetData/s:row/s:c", NS):
                value = cell.find("s:v", NS)
                if cell.attrib.get("t") == "s":
                    text = strings[int(value.text)]
                elif cell.attrib.get("t") == "inlineStr":
                    text = "".join(cell.find("s:is", NS).itertext())
                else:
                    text = value.text if value is not None else ""
                cells.append([cell.attrib["r"], normalize(text)])
            sheets[sheet.attrib["name"]] = cells
        return sheets


def golden_pipeline(laser=False):
    pipeline = laser_pipeline() if laser else synthetic_pipeline()
    frame = pipeline.run_finalize().parallel_results.copy()
    pipeline.cache.set(PipelineStage.SPOT_MEANS, frame)
    pipeline.cache.set(PipelineStage.DEPTH_PROFILE, frame.copy())
    return pipeline


def compact_workbook(sheets):
    """Intern repeated cell text losslessly to keep text fixtures small."""
    strings, indices = [], {}
    def intern(value):
        if value not in indices:
            indices[value] = len(strings)
            strings.append(value)
        return indices[value]
    cells = [[name, [[address, intern(value)] for address, value in sheet]]
             for name, sheet in sheets.items()]
    return {"strings": strings, "sheets": cells}


def bundle_snapshot(pipeline, directory, settings=None):
    bundle = export_reduction_bundle(pipeline, directory, export_settings=settings)
    assert not bundle.warnings
    snapshot = {}
    for path in sorted(bundle.files):
        name = path.relative_to(directory).as_posix()
        if path.suffix == ".xlsx":
            snapshot[name] = compact_workbook(workbook_cells(path))
        elif path.suffix in {".csv", ".md", ".txt"}:
            snapshot[name] = normalize(path.read_bytes().decode("utf-8"))
    return json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")) + "\n"
