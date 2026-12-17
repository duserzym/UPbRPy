"""Desktop commands are mocked even when testing the headless guard."""

import subprocess
from threading import Event
from unittest.mock import Mock

import pytest

from GUI import reveal


@pytest.fixture
def desktop(monkeypatch):
    monkeypatch.delenv("UPBRPY_NO_REVEAL", raising=False)
    monkeypatch.delenv("QT_QPA_PLATFORM", raising=False)
    run = Mock()
    monkeypatch.setattr(reveal.subprocess, "run", run)
    # Run inline solely for command/error assertions. The nonblocking test
    # below exercises the real thread with a deliberately stalled subprocess.
    monkeypatch.setattr(reveal, "Thread", lambda *, target, **kw: Mock(start=target))
    return run


@pytest.mark.parametrize("platform", ["darwin", "win32", "linux"])
@pytest.mark.parametrize("folder", [False, True])
def test_reveal_command(desktop, monkeypatch, tmp_path, platform, folder):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(reveal.sys, "platform", platform)
    target = tmp_path / "session with spaces; $literal"
    target.mkdir() if folder else target.write_text("synthetic")
    reveal.reveal_output(target)
    expected = (["open", "-R", str(target)] if platform == "darwin" else
                ["explorer", f"/select,{target}"] if platform == "win32" else
                ["xdg-open", str(target if folder else target.parent)])
    desktop.assert_called_once_with(expected, check=True, timeout=15,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


@pytest.mark.parametrize("variable,value", [("UPBRPY_NO_REVEAL", "1"),
    ("PYTEST_CURRENT_TEST", "test_export"),
    ("QT_QPA_PLATFORM", "offscreen"), ("QT_QPA_PLATFORM", "offscreen:option"),
    ("QT_QPA_PLATFORM", "minimal")])
def test_headless_guard_never_spawns(desktop, monkeypatch, tmp_path, variable, value):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setenv(variable, value)
    thread = Mock()
    monkeypatch.setattr(reveal, "Thread", thread)
    reveal.reveal_output(tmp_path)
    desktop.assert_not_called()
    thread.assert_not_called()


@pytest.mark.parametrize("failure", [FileNotFoundError("missing browser"),
    subprocess.CalledProcessError(1, ["open"]), subprocess.TimeoutExpired(["open"], 15)])
def test_reveal_failures_are_logged_and_ignored(desktop, monkeypatch, tmp_path, caplog, failure):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    desktop.side_effect = failure
    reveal.reveal_output(tmp_path)
    assert "Could not reveal export" in caplog.text


def test_thread_start_failure_is_ignored(desktop, monkeypatch, tmp_path, caplog):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(reveal, "Thread", Mock(side_effect=RuntimeError("no thread")))
    reveal.reveal_output(tmp_path)
    assert "Could not start export reveal" in caplog.text
    desktop.assert_not_called()


def test_reveal_returns_while_subprocess_is_stalled(monkeypatch, tmp_path):
    monkeypatch.delenv("UPBRPY_NO_REVEAL", raising=False)
    monkeypatch.delenv("QT_QPA_PLATFORM", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    started, release, finished = Event(), Event(), Event()

    def stalled(*args, **kwargs):
        started.set()
        try:
            assert release.wait(120)
        finally:
            finished.set()

    monkeypatch.setattr(reveal.subprocess, "run", stalled)
    try:
        reveal.reveal_output(tmp_path)
        assert started.wait(120)
        assert not finished.is_set()
    finally:
        release.set()
        assert finished.wait(120)
