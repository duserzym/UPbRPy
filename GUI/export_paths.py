"""Session-local export defaults and ownership; engine writers are unchanged."""

import hashlib
import os
from pathlib import Path
import sys
from threading import Lock

from PySide6 import QtCore


_ownership_lock = Lock()


def _identity(source: str | Path) -> str:
    return os.path.normcase(str(Path(source).resolve()))


def _key(group: str, identity: str) -> str:
    return group + "/" + hashlib.sha256(os.fsencode(identity)).hexdigest()


def default_export_directory(source: str | Path, *, project_path: str | Path | None = None,
                             settings: QtCore.QSettings) -> Path:
    """Use this source's remembered choice, else its data folder or project folder."""
    remembered = settings.value(_key("publication_export_folders", _identity(source)))
    if remembered:
        return Path(remembered)
    source = Path(source)
    folder = source
    if not source.is_dir() and (source.is_file() or source.suffix.lower() == ".csv"):
        folder = source.parent
    if project_path and (not folder.is_dir() or not os.access(folder, os.W_OK | os.X_OK)):
        return Path(project_path).parent
    return folder


def remember_export_directory(source: str | Path, directory: str | Path,
                              *, settings: QtCore.QSettings) -> None:
    """Remember an edited Folder field for this resolved source only."""
    settings.setValue(_key("publication_export_folders", _identity(source)), str(Path(directory).resolve()))


def session_export_directory(directory: str | Path, source: str | Path,
                             *, session_name: str | None = None,
                             settings: QtCore.QSettings | None = None) -> Path:
    """Use the chosen folder directly unless another source owns its exports.

    A conflict uses a session-named child, with a stable suffix if needed.
    Ownership stays in QSettings, including for exports without audit files.
    """
    source = Path(source)
    name = session_name or (source.stem if not source.is_dir() and source.suffix.lower() == ".csv" else source.name)
    if not name.strip() or name in {".", ".."} or any(c in name for c in '/\\\0'):
        raise ValueError("The session export folder must be a single folder name")
    identity = _identity(source)
    digest = hashlib.sha256(os.fsencode(identity)).hexdigest()[:12]
    settings = settings if settings is not None else QtCore.QSettings("UPbRPy", "Studio")
    directory = Path(directory).resolve()
    target = directory
    index = 0
    # Export workers from different tabs must not claim the same folder.
    with _ownership_lock:
        settings.sync()
        while True:
            key_path = str(target.resolve())
            if sys.platform in {"darwin", "win32"}:
                key_path = key_path.casefold()
            key = _key("publication_export_sessions", key_path)
            owner = settings.value(key)
            if owner in (None, identity) and (not target.exists() or target.is_dir()):
                target.mkdir(parents=True, exist_ok=True)
                settings.setValue(key, identity)
                settings.sync()
                if settings.status() != QtCore.QSettings.Status.NoError:
                    raise OSError("Could not save export folder ownership in Studio preferences")
                return target
            if target == directory and target.exists() and not target.is_dir():
                raise NotADirectoryError(str(target))
            suffix = "" if index == 0 else f"-{digest}" + (f"-{index}" if index > 1 else "")
            target = directory / (name + suffix)
            index += 1
