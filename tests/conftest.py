"""Test-session switches.

Qt settings are redirected to a temporary INI folder for the whole run, so
tests never read or write the user's real UPbRPy Studio preferences (window
geometry, panel widths, servers).

``UPBRPY_BLOCK_IMPORTS=requests,keyring`` makes those packages unimportable
for the whole run, so the suite can be checked "with the [database] extra
absent" in an environment that has it installed::

    UPBRPY_BLOCK_IMPORTS=requests,keyring QT_QPA_PLATFORM=offscreen python -m pytest tests -q
"""

from __future__ import annotations

import importlib.abc
import json
import os
import operator
import sys
import tempfile
from pathlib import Path

import pytest


def pytest_addoption(parser):
    """Allow a collected file to be split between independent processes."""
    parser.addoption("--shard-index", type=int, default=0, help="Zero-based collection shard")
    parser.addoption("--shard-count", type=int, default=1, help="Number of collection shards")


def pytest_configure(config):
    index, count = config.getoption("shard_index"), config.getoption("shard_count")
    if count < 1 or not 0 <= index < count:
        raise pytest.UsageError("require --shard-count >= 1 and 0 <= --shard-index < --shard-count")


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items):
    """Keep modulo positions after normal collection and marker filtering."""
    index, count = config.getoption("shard_index"), config.getoption("shard_count")
    kept, removed = [], []
    for position, item in enumerate(items):
        (kept if position % count == index else removed).append(item)
    items[:] = kept
    if removed:
        config.hook.pytest_deselected(items=removed)


def pytest_collection_finish(session):
    """Let the runner audit exact shard coverage, including parametrized IDs."""
    report = os.environ.get("UPBRPY_TEST_COLLECTION")
    if report:
        Path(report).write_text(json.dumps([item.nodeid for item in session.items]))


# Install before collection, including GUI modules with import-time defaults.
os.environ.setdefault("UPBRPY_LAB_STANDARDS", "none")
_autosave_folder = tempfile.TemporaryDirectory(prefix="upbrpy-test-autosave-")
os.environ["UPBRPY_AUTOSAVE_DIR"] = _autosave_folder.name
_results_folder = tempfile.TemporaryDirectory(prefix="upbrpy-test-results-")
os.environ["UPBRPY_RESULTS_CACHE_DIR"] = _results_folder.name
_lab_inbox_folder = tempfile.TemporaryDirectory(prefix="upbrpy-test-lab-inbox-")
os.environ["UPBRPY_LAB_INBOX_DIR"] = _lab_inbox_folder.name
# Windows start a background standards check that runs `git fetch` in the
# shared checkout (~/UPbRPy/upb-standards). Tests must not reach the network or
# write refs into the user's checkout, and a check still running when its
# window is collected aborts Qt. Point it at an empty folder and block the
# snapshot HTTP transport below. Tests can still inject their own responses.
_standards_folder = tempfile.TemporaryDirectory(prefix="upbrpy-test-standards-")
os.environ.setdefault("UPB_STANDARDS_DIR", str(Path(_standards_folder.name) / "absent"))


class _BlockedImports(importlib.abc.MetaPathFinder):
    def __init__(self, names: set[str]) -> None:
        self.names = names

    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".", 1)[0] in self.names:
            raise ModuleNotFoundError(
                f"{fullname} is blocked by UPBRPY_BLOCK_IMPORTS", name=fullname
            )
        return None


_blocked = {
    name.strip()
    for name in os.environ.get("UPBRPY_BLOCK_IMPORTS", "").split(",")
    if name.strip()
}
if _blocked:
    for _name in list(sys.modules):
        if _name.split(".", 1)[0] in _blocked:
            del sys.modules[_name]
    sys.meta_path.insert(0, _BlockedImports(_blocked))


def _isolate_qt_settings() -> Path | None:
    try:
        from PySide6 import QtCore
    except ImportError:
        return
    import tempfile

    folder = tempfile.mkdtemp(prefix="upbrpy-test-settings-")
    QtCore.QSettings.setDefaultFormat(QtCore.QSettings.Format.IniFormat)
    for scope in (QtCore.QSettings.Scope.UserScope, QtCore.QSettings.Scope.SystemScope):
        QtCore.QSettings.setPath(QtCore.QSettings.Format.IniFormat, scope, folder)

    class IsolatedQSettings(QtCore.QSettings):
        """Redirect the organization-name overload, which always uses native settings."""

        def __init__(self, *args, **kwargs):
            if args and isinstance(args[0], str) and (len(args) < 2 or isinstance(args[1], str)):
                super().__init__(self.Format.IniFormat, self.Scope.UserScope, *args, **kwargs)
            else:
                super().__init__(*args, **kwargs)

    # Install before collection imports any GUI modules. Explicit format and
    # file-name overloads still go through to Qt unchanged; enums are inherited.
    QtCore.QSettings = IsolatedQSettings
    return Path(folder)


_qt_settings_folder = _isolate_qt_settings()


@pytest.fixture(autouse=True)
def offline_standards(monkeypatch):
    """Background standards checks never use the network in the test suite."""
    from GUI import standards_updates
    from urllib.error import URLError

    def offline(*args, **kwargs):
        raise URLError("Offline test transport")

    monkeypatch.setattr(standards_updates, "urlopen", offline)


@pytest.fixture(autouse=True)
def stages_in_thread(monkeypatch):
    """Existing service monkeypatches must remain visible to worker calls."""
    monkeypatch.setenv("UPBRPY_STAGE_PROCESS", "0")


@pytest.fixture(autouse=True)
def isolate_selection_autosaves(tmp_path, monkeypatch):
    """Keep recoverable projects local to each test, including its windows."""
    monkeypatch.setenv("UPBRPY_AUTOSAVE_DIR", str(tmp_path / "autosave"))


@pytest.fixture
def qt_settings_folder() -> Path:
    """Return the temporary settings root installed before test collection."""
    if _qt_settings_folder is None:
        pytest.skip("PySide6 is unavailable")
    return _qt_settings_folder


class _OpenAuditSink:
    """Route open audits to Python while handling other events in C.

    The bound object.__setattr__ method is the audit callback. The open
    descriptor invokes the recorder; frequent reflection audits use a C no-op.
    Unknown event names retain only their latest arguments until a file boundary.
    """

    __slots__ = ("_callback", "__dict__")

    def __init__(self, callback):
        self._callback = callback

    def _opened(self, args):
        self._callback("open", args)

    open = property(fset=_opened)


for _audit_event in ("object.__getattr__", "object.__setattr__", "object.__delattr__", "sys._getframe"):
    setattr(_OpenAuditSink, _audit_event, property(fset=operator.is_))


class TestMapRecorder:
    """Record file-level Python execution and repository opens with stdlib hooks."""

    def __init__(self, root: Path, folder: Path):
        import time

        self.root = root.resolve()
        self.prefix = str(self.root) + os.sep
        self.source_prefixes = tuple(self.prefix + name + os.sep for name in ("GUI", "UPbRPy", "scripts"))
        self.folder = folder
        self.pid = os.getpid()
        self.current = None
        self.records = {}
        self.code_paths = {}
        self.open_paths = {}
        self.callback_seconds = 0.0
        self.clock = time.perf_counter
        self.started = self.clock()
        self.active = True
        monitoring = sys.monitoring
        self.tool = next((tool for tool in (monitoring.COVERAGE_ID, monitoring.PROFILER_ID, *range(6)) if monitoring.get_tool(tool) is None), None)
        if self.tool is None:
            raise RuntimeError("No free sys.monitoring tool ID for the test map")
        monitoring.use_tool_id(self.tool, "upbrpy-test-map")
        monitoring.register_callback(self.tool, monitoring.events.PY_START, self.on_start)
        monitoring.set_events(self.tool, monitoring.events.PY_START)
        # Audit hooks cannot be removed; active=False makes this inert on finish.
        self.audit_sink = _OpenAuditSink(self.on_audit)
        sys.addaudithook(self.audit_sink.__setattr__)

    def start_file(self, path):
        before = self.clock()
        relative = self.repository_path(os.fspath(path))
        if relative != self.current:
            self.audit_sink.__dict__.clear()
            self.current = relative
            if relative:
                self.records.setdefault(relative, {"functions": set(), "files": set()})
            sys.monitoring.restart_events()
        self.callback_seconds += self.clock() - before

    def repository_path(self, path):
        if not isinstance(path, (str, bytes, os.PathLike)):
            return None
        path = os.fsdecode(path)
        if not os.path.isabs(path):
            path = os.path.abspath(path)
        if not path.startswith(self.prefix):
            return None
        # Resolve symlinks and '..' before admitting a repository path.
        try:
            relative = Path(path).resolve().relative_to(self.root)
        except (ValueError, OSError):
            return None
        if ".git" in relative.parts or "__pycache__" in relative.parts:
            return None
        return relative.as_posix()

    def on_start(self, code, offset):
        before = self.clock()
        if self.current:
            filename = code.co_filename
            if filename not in self.code_paths:
                self.code_paths[filename] = self.repository_path(filename) if filename.startswith(self.source_prefixes) else None
            path = self.code_paths[filename]
            if path:
                self.records[self.current]["functions"].add((path, code.co_qualname))
        self.callback_seconds += self.clock() - before
        return sys.monitoring.DISABLE

    def on_audit(self, event, args):
        if event != "open" or not self.active or not self.current:
            return
        before = self.clock()
        path = args[0]
        # Relative opens depend on cwd, so cache only absolute names.
        if isinstance(path, (str, bytes)) and os.path.isabs(path):
            if path not in self.open_paths:
                self.open_paths[path] = self.repository_path(path)
            relative = self.open_paths[path]
        else:
            relative = self.repository_path(path)
        if relative:
            self.records[self.current]["files"].add(relative)
        self.callback_seconds += self.clock() - before

    def finish(self):
        self.active = False
        self.audit_sink.__dict__.clear()
        sys.monitoring.set_events(self.tool, 0)
        sys.monitoring.register_callback(self.tool, sys.monitoring.events.PY_START, None)
        sys.monitoring.free_tool_id(self.tool)
        if os.getpid() != self.pid:
            return
        self.folder.mkdir(parents=True, exist_ok=True)
        record = {test: {key: sorted(values) for key, values in entry.items()} for test, entry in self.records.items()}
        (self.folder / f"{self.pid}.json").write_text(json.dumps(record) + "\n")
        (self.folder / f"{self.pid}.stats").write_text(json.dumps({"callback_seconds": self.callback_seconds, "session_seconds": self.clock() - self.started}) + "\n")


_recorder = None


def pytest_sessionstart(session):
    global _recorder
    folder = os.environ.get("UPBRPY_TEST_MAP_DIR")
    if folder:
        _recorder = TestMapRecorder(Path(__file__).resolve().parents[1], Path(folder))


@pytest.hookimpl(wrapper=True)
def pytest_make_collect_report(collector):
    """Include imports and data reads during each test module's collection."""
    if _recorder is not None and isinstance(collector, pytest.Module):
        _recorder.start_file(collector.path)
    return (yield)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_protocol(item, nextitem):
    current = os.environ.get("UPBRPY_TEST_CURRENT")
    if current:
        Path(current).write_text(item.nodeid + " (setup/call/teardown)")
    if _recorder is not None:
        _recorder.start_file(item.path)
    return (yield)


def pytest_sessionfinish(session, exitstatus):
    global _recorder
    current = os.environ.get("UPBRPY_TEST_CURRENT")
    if current:
        path = Path(current)
        previous = path.read_text() if path.exists() else "unknown"
        path.write_text("session teardown after " + previous)
    # The app's quit path waits for update/standards threads (aboutToQuit),
    # but tests never run app.exec(). PySide's exit cleanup can then destroy
    # a still-running QThread before GUI.updater's atexit wait, and Qt aborts
    # the process after every test passed. Wait here, while Qt is alive.
    updater = sys.modules.get("GUI.updater")
    if updater is not None:
        updater._wait_for_running_threads()
    if _recorder is not None:
        _recorder.finish()
        _recorder = None
