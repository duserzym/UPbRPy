"""Reference update comparisons and transactional per-user library selection.

No Git executable is needed. Downloaded data remains inert until the real
loader, including the private overlay, has accepted an immutable local copy.
"""
from contextlib import contextmanager
from datetime import datetime
from dataclasses import dataclass
import copy
from importlib.resources import files
from pathlib import Path
import hashlib
import json
import math
import os
import re
import shutil
import tempfile
import tomllib
import uuid

from UPbRPy.standards import (
    _load_toml_measurements, build_standard_archive, load_standard_measurements,
    default_lab_overlay_path, reference_library_info,
)
from GUI.labupdate.manifest import compare_versions
from GUI.standards_updates import _app_data_snapshots

SUMMARY_FILE = "CHANGE_SUMMARY.md"
SUMMARY_MARKER = "upbrpy-standards-json"
TARGET_FIELDS = ("value", "uncertainty", "uncertainty_type", "unit", "role", "aliases", "material")


class NeedsNewerStudio(ValueError):
    """A downloaded library uses a schema this application cannot interpret."""


def _root(path):
    root = Path(path) if path else Path(str(files("UPbRPy") / "reference_materials"))
    return root.parent if root.name == "library.toml" else root


def read_summary(path):
    """Read the versioned JSON block in loader-ignored Markdown; fail closed."""
    file = _root(path) / SUMMARY_FILE
    if not file.exists():
        return {"schema": 1, "entries": []}
    if file.stat().st_size > 256 * 1024:
        raise ValueError("Standards change summary exceeds the size limit.")
    blocks = re.findall(r"```" + SUMMARY_MARKER + r"\s*\n(.*?)\n```", file.read_text(encoding="utf-8"), re.S)
    if len(blocks) != 1:
        raise ValueError("Standards change summary must contain one versioned JSON block.")
    summary = json.loads(blocks[0])
    if not isinstance(summary, dict) or summary.get("schema") != 1 or not isinstance(summary.get("entries"), list):
        raise ValueError("Unsupported standards change-summary schema.")
    minimum = summary.get("minimum_studio")
    if minimum is not None:
        if not isinstance(minimum, str):
            raise ValueError("minimum_studio must be a version string.")
        compare_versions(minimum, "0.0.0")
    seen = set()
    for entry in summary["entries"]:
        if not isinstance(entry, dict):
            raise ValueError("Invalid standards change-summary entry.")
        for key in ("id", "date", "title", "importance"):
            if not isinstance(entry.get(key), str) or not entry[key].strip():
                raise ValueError(f"Change-summary entry needs {key}.")
        if (entry["id"] in seen or entry["importance"] not in {"critical", "recommended", "documentation"}
                or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", entry["date"])
                or not isinstance(entry.get("standards"), list) or not entry["standards"]
                or not all(isinstance(s, str) and s.strip() for s in entry["standards"])):
            raise ValueError("Invalid or duplicate standards change-summary entry.")
        if (not isinstance(entry.get("reason", entry.get("why")), str) or not entry.get("reason", entry.get("why", "")).strip()):
            raise ValueError("Change-summary entry needs a short reason.")
        if "detail" in entry and not isinstance(entry["detail"], str):
            raise ValueError("Change-summary detail must be text.")
        seen.add(entry["id"])
    return summary


class OverlayConflict(ValueError):
    """A private overlay cannot be composed with a validated public base."""


def validate_library(path, version, *, overlay="auto"):
    """Validate the base first; classify schema and private-overlay failures."""
    try:
        summary = read_summary(path)
    except ValueError as exc:
        if "Unsupported" in str(exc):
            raise NeedsNewerStudio(f"This reference-library update needs a newer Studio version (you are running {version}). Update Studio first. Detail: {exc}") from exc
        raise
    minimum = summary.get("minimum_studio")
    def newer(detail):
        requirement = f"Studio {minimum} or newer" if minimum and compare_versions(minimum, version) > 0 else "a newer Studio version"
        return NeedsNewerStudio(f"This reference-library update needs {requirement} (you are running {version}). Update Studio first. Detail: {detail}")
    if minimum and compare_versions(minimum, version) > 0:
        raise newer("declared minimum version")
    try:
        manifest = tomllib.loads((_root(path) / "library.toml").read_text())
        from GUI.standards_updates import MINERALS
        unknown = sorted({Path(n).parts[0] for n in manifest.get("material_files", [])
                          if len(Path(n).parts) > 1 and Path(n).parts[0] not in MINERALS})
        if unknown:
            raise newer("unsupported mineral folder: " + ", ".join(unknown))
        base = build_standard_archive(load_standard_measurements(path, overlay=None))
    except ValueError as exc:
        if isinstance(exc, NeedsNewerStudio):
            raise
        if any(t in str(exc) for t in ("unsupported", "format_version", "missing required columns")):
            raise newer(str(exc)) from exc
        raise
    if overlay is None:
        return base
    overlay_path = default_lab_overlay_path() if overlay == "auto" else overlay
    if overlay_path is None:
        return base
    try:
        return build_standard_archive(load_standard_measurements(path, overlay=overlay_path))
    except (ValueError, OSError) as exc:
        # The loader reports the offending replacement/alias/source. Include all
        # declared entries too, since composition can stop at its first conflict.
        entries = []
        try:
            root = _root(overlay_path)
            doc = tomllib.loads((root / "library.toml").read_text())
            entries = doc.get("replaces", [])
            for name in doc.get("material_files", []):
                entries += list(tomllib.loads((root / name).read_text()).get("standards", {}))
        except (ValueError, OSError):
            pass
        names = ", ".join(dict.fromkeys(entries)) or "see detail below"
        raise OverlayConflict(f"Your lab overlay conflicts with this update: {overlay_path}. "
            f"Overlay entries to review: {names}. Ask your lab's library maintainer to update the replacement names, aliases or source records, "
            f"or choose a compatible overlay in the library settings, then check again. Detail: {exc}") from exc


def _value(value):
    if isinstance(value, float) and math.isnan(value):
        return None
    return value.item() if hasattr(value, "item") else value


@dataclass(frozen=True)
class LibraryChange:
    standard: str
    quantity: str
    before: dict | None
    after: dict | None
    calibration: bool
    derived: bool = False


@dataclass(frozen=True)
class LibraryDiff:
    changes: tuple[LibraryChange, ...]
    added: tuple[str, ...]
    removed: tuple[str, ...]
    reasons: tuple[dict, ...]

    @property
    def has_changes(self):
        return bool(self.changes or self.added or self.removed)

    @property
    def calibration_standards(self):
        return frozenset(c.standard for c in self.changes if c.calibration) | frozenset(self.added + self.removed)


def compare_libraries(active, downloaded):
    """Exact stored values/uncertainties, metadata and effective derived targets.

    Normalize source records without the new semantic positivity check so an
    older library's zero placeholders can be explained accurately, then use
    the same archive builder as reduction for effective target comparisons.
    """
    old, _ = _load_toml_measurements(_root(active))
    new, _ = _load_toml_measurements(_root(downloaded))
    def rows(table):
        return {(r["standard"], r["quantity"]): {k: _value(v) for k, v in r.items()}
                for r in table.to_dict("records")}
    a, b = rows(old), rows(new)
    changes = []
    for standard, quantity in sorted(a.keys() | b.keys()):
        left, right = a.get((standard, quantity)), b.get((standard, quantity))
        if left == right:
            continue
        targets = left is None or right is None or any(left.get(k) != right.get(k) for k in TARGET_FIELDS)
        changes.append(LibraryChange(standard, quantity, left, right, targets))
    aa, bb = build_standard_archive(old), build_standard_archive(new)
    for standard in sorted(set(aa.index) | set(bb.index)):
        for quantity in sorted((set(aa.columns) | set(bb.columns)) - {"material"}):
            left = _value(aa.loc[standard, quantity]) if standard in aa.index and quantity in aa else None
            right = _value(bb.loc[standard, quantity]) if standard in bb.index and quantity in bb else None
            stored_left = a.get((standard, quantity))
            stored_right = b.get((standard, quantity))
            already_shown = ((None if stored_left is None else stored_left["value"]) == left
                             and (None if stored_right is None else stored_right["value"]) == right)
            if left != right and not already_shown:
                changes.append(LibraryChange(standard, quantity,
                    None if left is None else {"value": left}, None if right is None else {"value": right}, True, True))
    # Include metadata discarded by the normalized measurement loader and source
    # registry details beyond the display citation (DOI, notes, locator, etc.).
    def metadata(root):
        manifest = tomllib.loads((root / "library.toml").read_text())
        sources = tomllib.loads((root / manifest["sources"]).read_text())["sources"]
        result = {}
        for name in manifest["material_files"]:
            doc = tomllib.loads((root / name).read_text())
            for standard, definition in doc["standards"].items():
                source_ids = {g["source"] for g in definition["measurements"]}
                for g in definition["measurements"]:
                    source_ids.update(v["source"] for v in g["values"].values() if isinstance(v, dict) and "source" in v)
                result[standard] = {k: v for k, v in definition.items() if k != "measurements"}
                result[standard]["sources"] = {s: sources[s] for s in sorted(source_ids)}
        return result
    ma, mb = metadata(_root(active)), metadata(_root(downloaded))
    for standard in sorted(ma.keys() & mb.keys()):
        for key in sorted(ma[standard].keys() | mb[standard].keys()):
            left, right = ma[standard].get(key), mb[standard].get(key)
            if left != right:
                changes.append(LibraryChange(standard, key, {"value": left}, {"value": right}, key in {"unavailable_ratios", "aliases", "material"}))
    previous = {e["id"] for e in read_summary(active)["entries"]}
    changed_standards = {c.standard for c in changes}
    reasons = tuple(e for e in read_summary(downloaded)["entries"] if e["id"] not in previous
                    and changed_standards.intersection(e["standards"]))
    return LibraryDiff(tuple(changes), tuple(sorted(set(bb.index) - set(aa.index))),
                       tuple(sorted(set(aa.index) - set(bb.index))), reasons)


def _verify_recorded_checksums(root):
    metadata_file = root / "UPSTREAM.toml"
    if not metadata_file.is_file():
        return
    metadata = tomllib.loads(metadata_file.read_text())
    for name in metadata.get("files", []):
        file = (root / name).resolve()
        if (not file.is_relative_to(root.resolve()) or not file.is_file()
                or hashlib.sha256(file.read_bytes()).hexdigest() != metadata.get("sha256", {}).get(name)):
            raise ValueError(f"Standards snapshot checksum failed: {name}")


def _fsync_directory(path):
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _fsync_tree(root):
    for file in root.rglob("*"):
        if file.is_file():
            with file.open("rb") as stream:
                os.fsync(stream.fileno())
    for folder in sorted((p for p in root.rglob("*") if p.is_dir()), reverse=True):
        _fsync_directory(folder)
    _fsync_directory(root)


def _bundle_stamp(info=None):
    try:
        info = reference_library_info(None, overlay=None) if info is None else info
        return info.get("revision", "") + ":" + info["sha256"]
    except (ValueError, OSError):
        return ""


class LibraryStore:
    """Immutable snapshots and a single atomically replaced selection record."""

    def __init__(self, root=None):
        self.root = Path(root) if root is not None else _app_data_snapshots().parent / "standards-active"

    def state(self):
        try:
            state = json.loads((self.root / "selection.json").read_text())
            if (not isinstance(state, dict) or any(k in state and not isinstance(state[k], str)
                    for k in ("active", "previous", "custom_path", "previous_custom_path", "bundled_at_selection"))
                    or not isinstance(state.get("recorded", []), list)
                    or not all(isinstance(path, str) for path in state.get("recorded", []))):
                raise ValueError("The saved standards selection is invalid.")
            return state
        except FileNotFoundError:
            return {}
        except (ValueError, TypeError):
            # Preserve evidence for diagnosis while allowing a clean selection.
            try:
                os.replace(self.root / "selection.json", self.root / ("selection-corrupt-" + uuid.uuid4().hex + ".json"))
            except FileNotFoundError:
                pass
            return {}

    def is_managed(self, path):
        return bool(path and Path(path).resolve().is_relative_to(self.root.resolve()))

    @contextmanager
    def _transaction(self):
        # QLockFile coordinates app processes and recovers locks after a crash.
        from PySide6.QtCore import QLockFile
        self.root.mkdir(parents=True, exist_ok=True)
        lock = QLockFile(str(self.root / ".selection.lock"))
        # A live process may legitimately validate a large library for >30 s.
        lock.setStaleLockTime(0)
        if not lock.tryLock(30000):
            raise ValueError("Another Studio process is updating standards. Try again when it finishes.")
        try:
            yield
        finally:
            lock.unlock()

    def _cleanup(self, state):
        keep = {state.get(k) for k in ("active", "previous")} | set(state.get("recorded", []))
        for path in self.root.iterdir():
            if (path.name.startswith(("library-", ".validate-")) and str(path) not in keep
                    and path.is_dir() and not path.is_symlink()):
                shutil.rmtree(path)

    def selected(self, custom_path="", *, bundled=None):
        with self._transaction():
            state = self.state()
            self._cleanup(state)
            if self.is_managed(custom_path):
                custom_path = state.get("custom_path", "")
            # A later explicit library choice always wins.
            if custom_path and custom_path != state.get("custom_path", ""):
                return custom_path
            if state.get("active") and not state.get("suspended"):
                try:
                    shipped = reference_library_info(bundled, overlay=None)
                    managed = reference_library_info(state["active"], overlay=None)
                    def date(info):
                        return datetime.fromisoformat(info["commit_date"].replace("Z", "+00:00"))
                    supersedes = (state.get("bundled_at_selection") != _bundle_stamp(shipped) and (shipped.get("revision") == managed.get("revision")
                                  or shipped["sha256"] == managed["sha256"]
                                  or date(shipped) > date(managed)))
                except (KeyError, ValueError, OSError, TypeError):
                    supersedes = False
                if supersedes:
                    # Keep the retired managed copy for one-step rollback.
                    state = {**state, "previous": state["active"], "active": "",
                             "suspended": True, "bundled_selected": True,
                             "recorded": list(dict.fromkeys([*state.get("recorded", []), state["active"]]))}
                    self._write(state)
                    self._cleanup(state)
            if state.get("bundled_selected"):
                return None
            return (None if state.get("suspended") else state.get("active")) or custom_path or None

    def use_custom(self):
        """A library-chooser action suspends an existing managed selection."""
        # Choosing a local library needs no managed storage when none exists.
        if not (self.root / "selection.json").is_file():
            return
        with self._transaction():
            state = self.state()
            if state:
                self._write({**state, "suspended": True, "bundled_selected": False})

    def _write(self, state):
        state = dict(state)
        if self.is_managed(state.get("active")):
            state["recorded"] = list(dict.fromkeys([*state.get("recorded", []), state["active"]]))
        self.root.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".selection-", dir=self.root)
        try:
            with os.fdopen(fd, "w") as stream:
                json.dump(state, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, self.root / "selection.json")
            # Publication has completed; a directory-sync failure must not
            # make the caller delete files now referenced by selection.json.
            try:
                _fsync_directory(self.root)
            except OSError:
                pass
        finally:
            Path(name).unlink(missing_ok=True)

    def activate(self, snapshot, active, *, version, custom_path="", allow_custom=False, before_publish=None):
        with self._transaction():
            old = self.state()
            self._cleanup(old)
            # A second process may have published while this process waited.
            if old.get("active") and not old.get("suspended"):
                active = old["active"]
            result = self._activate(snapshot, active, version=version, custom_path=custom_path,
                                    allow_custom=allow_custom, before_publish=before_publish)
            self._cleanup(self.state())
            return result

    def _activate(self, snapshot, active, *, version, custom_path="", allow_custom=False, before_publish=None):
        """Validate a private copy before publishing; retain one rollback choice."""
        old = self.state()
        if self.is_managed(custom_path):
            custom_path = old.get("custom_path", "")
        if custom_path and not allow_custom:
            raise ValueError("Your custom library is selected. Choose to use the downloaded library; your custom file will be kept.")
        self.root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".validate-", dir=self.root) as temporary:
            stage = Path(temporary) / "library"
            source = _root(snapshot)
            # Copy only contained data/Markdown selected by the safe fetcher.
            from GUI.standards_updates import MINERALS, MAX_EXPANDED
            selected = {}
            size = 0
            for file in source.rglob("*"):
                relative = file.relative_to(source)
                if file.is_symlink():
                    raise ValueError("Standards snapshot contains a symbolic link.")
                if file.is_file() and (relative.as_posix() in {"library.toml", "sources.toml", "UPSTREAM.toml", "LICENSE"}
                        or file.suffix == ".md" or (len(relative.parts) == 2 and not relative.parts[0].startswith(".") and file.suffix == ".toml")):
                    size += file.stat().st_size
                    if size > MAX_EXPANDED or len(selected) >= 4096:
                        raise ValueError("Standards snapshot exceeds the size limit.")
                    selected[relative.as_posix()] = file.read_bytes()
            if not {"library.toml", "sources.toml", "UPSTREAM.toml"} <= selected.keys():
                raise ValueError("The downloaded standards snapshot is incomplete. Check standards again and retry.")
            manifest = tomllib.loads(selected["library.toml"].decode())
            if manifest.get("sources") != "sources.toml" or not all(
                    n in selected and len(Path(n).parts) == 2 and not Path(n).parts[0].startswith(".")
                    and ".." not in Path(n).parts for n in manifest.get("material_files", [])):
                raise ValueError("Standards manifest refers outside the data snapshot.")
            metadata = tomllib.loads(selected["UPSTREAM.toml"].decode())
            if (set(metadata.get("files", [])) != set(selected) - {"UPSTREAM.toml"}
                    or set(metadata.get("sha256", {})) != set(metadata.get("files", []))):
                raise ValueError("Standards snapshot checksum manifest is incomplete.")
            for name in metadata["files"]:
                if name not in selected or hashlib.sha256(selected[name]).hexdigest() != metadata.get("sha256", {}).get(name):
                    raise ValueError(f"Standards snapshot checksum failed: {name}")
            stage.mkdir()
            for name, data in selected.items():
                file = stage / name
                file.parent.mkdir(parents=True, exist_ok=True)
                with file.open("wb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
            archive = validate_library(stage, version)
            if before_publish is not None:
                before_publish(stage, archive)
            target = self.root / ("library-" + uuid.uuid4().hex)
            _fsync_tree(stage)
            stage.rename(target)
            _fsync_directory(self.root)
            original = _root(active)
            reuse_previous = self.is_managed(active) and str(original) == old.get("active") and not old.get("suspended")
            previous = original if reuse_previous else self.root / ("library-" + uuid.uuid4().hex)
            try:
                if not reuse_previous:
                    previous.mkdir()
                    prior_manifest = tomllib.loads((original / "library.toml").read_text())
                    prior_files = ["library.toml", prior_manifest["sources"], *prior_manifest["material_files"]]
                    prior_files += [n for n in ("UPSTREAM.toml", "LICENSE", ".upbrpy-merged-library", SUMMARY_FILE) if (original / n).is_file()]
                    if (original / "UPSTREAM.toml").is_file():
                        prior_files += tomllib.loads((original / "UPSTREAM.toml").read_text()).get("files", [])
                    for name in dict.fromkeys(prior_files):
                        source_file = (original / name).resolve()
                        if not source_file.is_relative_to(original.resolve()):
                            raise ValueError("Previous library refers outside its directory.")
                        destination = previous / name
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(source_file, destination)
                _verify_recorded_checksums(previous)
                validate_library(previous, version)
                _fsync_tree(previous)
                _fsync_directory(self.root)
            except Exception:
                if not reuse_previous:
                    shutil.rmtree(previous, ignore_errors=True)
                shutil.rmtree(target)
                raise
            # Published paths can be recorded by open sessions and .upbr files.
            # Retain those references rather than invalidating saved projects.
            recorded = list(dict.fromkeys([*old.get("recorded", []), *([str(original)] if reuse_previous else [])]))
            state = {"active": str(target), "previous": str(previous),
                     "custom_path": custom_path, "recorded": recorded, "bundled_at_selection": _bundle_stamp(), "previous_custom_path": (custom_path if custom_path and _root(active).resolve() == _root(custom_path).resolve()
                                              else "") }
            try:
                self._write(state)
            except Exception:
                shutil.rmtree(target)
                if not reuse_previous:
                    shutil.rmtree(previous)
                raise
            return target, archive

    def rollback(self, *, version, custom_path=None, before_publish=None):
        """Return to a validated live custom file, or the preserved prior base."""
        with self._transaction():
            state = self.state()
            previous = state.get("previous_custom_path") or state.get("previous")
            if not previous:
                raise ValueError("No previous standards library is available.")
            live_custom = bool(state.get("previous_custom_path"))
            if not live_custom:
                _verify_recorded_checksums(Path(previous))
            archive = validate_library(previous, version)
            if before_publish is not None:
                before_publish(previous, archive)
            self._write({"active": previous, "previous": state.get("active", ""),
                         "custom_path": previous if live_custom else (state.get("custom_path", "") if custom_path is None else custom_path),
                         "suspended": live_custom, "previous_custom_path": "", "recorded": state.get("recorded", []), "bundled_at_selection": _bundle_stamp()})
            self._cleanup(self.state())
            return Path(previous), archive


def managed_selection_active():
    """Whether project restore must retain the per-user managed selection."""
    try:
        state = LibraryStore().state()
        return bool(state.get("active") and not state.get("suspended"))
    except (OSError, ValueError):
        return False


def standard_names(session):
    """Standards used by the open session, with their scientific roles."""
    roles = {}
    config = getattr(getattr(session, "pipeline", None), "config", None)
    for attr, role in (("primary_68_standard", "primary U/Pb"), ("primary_76_standard", "primary Pb/Pb"),
                       ("primary_82_standard", "primary Th/Pb"), ("concentration_standards", "concentration"),
                       ("secondary_standards", "secondary")):
        values = getattr(session, attr, ()) or getattr(config, attr, ()) or ()
        if isinstance(values, str):
            values = (values,)
        for name in values:
            prior = roles.get(str(name), "").split(", ") if str(name) in roles else []
            roles[str(name)] = ", ".join(dict.fromkeys([*prior, role]))
    return roles


def affected_standards(session, difference, new_archive):
    """Compare recorded effective targets, including aliases and overrides.

    A digest identifies the actual old archive. Per-standard comparison avoids
    false alarms from overlay-only differences or unrelated library revisions.
    """
    pipeline = getattr(session, "pipeline", None)
    if pipeline is None:
        return ()
    old = pipeline.standard_archive
    candidate = copy.copy(pipeline)
    candidate.standard_archive = new_archive
    new_archive = candidate.standard_archive
    identity = pipeline.reference_library_identity()
    if not identity.get("sha256"):
        return tuple(standard_names(session))  # provenance unknown: request review
    aliases = old.attrs.get("standard_aliases", {})
    def key(s):
        return "".join(c for c in s.casefold() if c.isalnum())
    alias_map = {key(alias): canonical for canonical, names in aliases.items() for alias in names}
    for canonical in old.index:
        alias_map[key(str(canonical))] = canonical
    affected = []
    for name in standard_names(session):
        canonical = alias_map.get(key(name), name)
        if canonical not in old.index or canonical not in new_archive.index:
            affected.append(name)
            continue
        # All numeric targets include initial Pb, concentration and reference
        # ages, as well as radiogenic targets. Metadata alone is excluded.
        for quantity in (set(old.columns) | set(new_archive.columns)) - {"material"}:
            left = _value(old.loc[canonical, quantity]) if quantity in old else None
            right = _value(new_archive.loc[canonical, quantity]) if quantity in new_archive else None
            if left != right:
                affected.append(name)
                break
        else:
            overlay = new_archive.attrs.get("overlay", {})
            same_overlay = overlay.get("sha256") and overlay.get("sha256") == old.attrs.get("overlay", {}).get("sha256")
            privately_replaced = same_overlay and canonical in overlay.get("standards", [])
            if canonical in difference.calibration_standards and not privately_replaced:
                # Changes to target uncertainties also warrant recomputation.
                affected.append(name)
    return tuple(affected)
