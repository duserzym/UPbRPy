"""Release policy and publication contracts, using synthetic data and no secrets."""

import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from release_assets import asset_names, assemble_release, checksum_text
from release_body import contributor_commits, release_body
from release_build import signing_policy
from release_common import config, notes, releases, valid_sha, version
from release_plan import release_plan
from release_publish import prepare_release, verify_live


def plan(**overrides):
    values = dict(event="push", ref="refs/heads/main", dry_run="false", tag_exists=False, release=None)
    return release_plan(**(values | overrides))


def test_new_release_and_leftover_draft():
    assert plan() == {"build": True, "publish": True}
    assert plan(release={"draft": True}) == plan()


@pytest.mark.parametrize("existing", [{"tag_exists": True}, {"release": {"draft": False}}])
def test_existing_push_skips(existing):
    assert plan(**existing) == {"build": False, "publish": False}


@pytest.mark.parametrize("dry", ["true", "", None])
def test_dry_dispatch_builds_existing_version_on_any_branch(dry):
    assert plan(event="workflow_dispatch", ref="refs/heads/topic", dry_run=dry, tag_exists=True) == {
        "build": True, "publish": False}


def test_only_main_may_publish():
    with pytest.raises(ValueError, match="main"):
        plan(event="workflow_dispatch", ref="refs/heads/topic", tag_exists=True)
    with pytest.raises(ValueError, match="main"):
        plan(ref="refs/tags/v1.2.3")
    with pytest.raises(ValueError, match="event"):
        plan(event="pull_request")


def test_missing_updater_key_policy(capsys):
    assert not signing_policy("", False)
    assert "::warning::" in capsys.readouterr().out
    assert signing_policy("synthetic test secret", True)
    with pytest.raises(ValueError, match="TAURI_SIGNING_PRIVATE_KEY"):
        signing_policy("", True)


@pytest.mark.parametrize("signed", [True, False])
@pytest.mark.parametrize("fails", [True, False])
def test_build_keeps_smoke_tests_and_cleans_key(tmp_path, monkeypatch, signed, fails):
    import release_build
    settings = config()
    runner = tmp_path / "runner"
    runner.mkdir()
    monkeypatch.setenv("RUNNER_TEMP", str(runner))
    monkeypatch.setenv("PUBLISH", "false")
    monkeypatch.setenv("TAURI_SIGNING_PRIVATE_KEY", "synthetic secret" if signed else "")
    monkeypatch.setenv("PYTHONPATH", "must not reach frozen build")
    monkeypatch.setattr(release_build, "ROOT", tmp_path)
    monkeypatch.setattr(release_build, "version", lambda: "1.2.3")
    monkeypatch.setattr(release_build, "config", lambda: settings)
    monkeypatch.setattr(release_build.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(release_build.platform, "machine", lambda: "arm64")
    expected, _ = asset_names(settings, "1.2.3", signed=signed)
    checks, outputs = [], []
    monkeypatch.setattr(release_build, "assemble_release", lambda folder, **kw: checks.append(kw))
    monkeypatch.setattr(release_build, "output", lambda **kw: outputs.append(kw))
    def run(command, *, cwd, env, check):
        assert check and cwd == tmp_path
        assert "--archive" in command and "--smoke-test" in command
        assert "TAURI_SIGNING_PRIVATE_KEY" not in env and "PYTHONPATH" not in env
        assert env["TAURI_SIGNING_PRIVATE_KEY_PASSWORD"] == ""
        keyfile = runner / "release-updater.key"
        assert keyfile.exists() == signed
        if signed:
            assert command[-2:] == ["--sign-with", str(keyfile)]
            assert keyfile.stat().st_mode & 0o777 == 0o600
        if fails:
            raise subprocess.CalledProcessError(1, command)
        built = runner / "release-build/dist"
        built.mkdir(parents=True)
        for name in expected:
            (built / name).write_text("synthetic build output")
    monkeypatch.setattr(release_build.subprocess, "run", run)
    if fails:
        with pytest.raises(subprocess.CalledProcessError):
            release_build.main()
        assert not outputs
    else:
        release_build.main()
        assert {p.name for p in (tmp_path / "dist").iterdir()} == set(expected)
        assert checks == [{"signed": signed}] and outputs == [{"signed": signed}]
    assert not (runner / "release-updater.key").exists()


def author(login, kind="User"):
    return {"author": {"login": login, "type": kind}}


def test_body_filters_owner_bots_unknown_and_claude():
    commits = [author("owner"), author("OWNER"), author("claude"), author("CLAUDE"),
               author("build-bot"), author("bot"), author("bad[bot]"), author("robot", "Bot"),
               {"author": None}, {"author": {"login": "unknown"}}, author("bad name"),
               author("Zed"), author("amy"), author("Amy"), author("amy")]
    assert release_body("- Change.\n", commits, "owner") == (
        "- Change.\n\n**Contributors:** @amy, @Zed\n")
    assert release_body("Notes\n", [author("owner")], "owner") == "Notes\n"


@pytest.mark.parametrize("previous", [None, "v1.2.3"])
def test_contributors_page_since_previous_tag(previous):
    paths = []
    def request(path):
        paths.append(path)
        result = [author("one")] * 100 if len(paths) == 1 else [author("last")]
        return {"commits": result} if previous else result
    assert len(contributor_commits("a" * 40, previous, request)) == 101
    assert paths[0].endswith("per_page=100&page=1")
    assert paths[1].endswith("page=2")
    assert paths[0].startswith("compare/v1.2.3..." if previous else "commits?sha=")


def test_drafts_are_found_beyond_first_page(monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    calls = []
    def request(path, **kwargs):
        calls.append(path)
        if path.startswith("releases/tags/"):
            return None
        if path.endswith("page=1"):
            return [{"id": i, "draft": False, "tag_name": "v0.0.1"} for i in range(100)]
        return [{"id": 123, "draft": True, "tag_name": "v1.2.3"}]
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=128))
    mutations = []
    prepare_release("v1.2.3", "a" * 40, request=request, run=lambda *args: mutations.append(args))
    assert calls[-1].endswith("page=2")
    assert mutations == [("api", "--method", "DELETE", "repos/owner/repo/releases/123")]


def test_refuses_published_release_or_tag_at_different_sha(monkeypatch):
    with pytest.raises(ValueError, match="Published"):
        prepare_release("v1.2.3", "a" * 40, request=lambda *a, **kw: {"draft": False})
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout="b" * 40))
    with pytest.raises(ValueError, match="different commit"):
        prepare_release("v1.2.3", "a" * 40,
                        request=lambda path, **kw: None if "tags/" in path else [])


def test_live_feed_retries_network_and_stale_content():
    values = iter([OSError("offline"), b"old", b"wanted"])
    sleeps = []
    def fetch():
        result = next(values)
        if isinstance(result, Exception):
            raise result
        return result
    verify_live("unused", b"wanted", fetch=fetch, sleep=sleeps.append)
    assert sleeps == [10, 10]


def test_live_feed_retry_bound():
    calls, sleeps = [], []
    with pytest.raises(RuntimeError, match="do not recreate"):
        verify_live("unused", b"wanted", fetch=lambda: calls.append(1), sleep=sleeps.append)
    assert len(calls) == 12 and sleeps == [10] * 11


@pytest.mark.parametrize("text", ["", " \n", "a" * 601, "# Heading", "- Change\n" * 6])
def test_invalid_notes(tmp_path, text):
    (tmp_path / "release-notes").mkdir()
    (tmp_path / "release-notes/1.2.3.md").write_text(text)
    with pytest.raises(ValueError, match="Release notes"):
        notes(tmp_path, "1.2.3")


def test_valid_version_notes_and_sha():
    assert notes(ROOT, version()).strip()
    assert valid_sha("a" * 40) == "a" * 40
    for value in ["", "a" * 39, "a\n" * 40, "topic"]:
        with pytest.raises(ValueError):
            valid_sha(value)


def fixture(tmp_path, monkeypatch, signed=True):
    from labupdate_signing import public_key, sign
    settings = config()
    (tmp_path / ".github").mkdir()
    (tmp_path / ".github/release.json").write_text(json.dumps(settings))
    (tmp_path / "pyproject.toml").write_text('[project]\nversion = "1.2.3"\n')
    (tmp_path / "release-notes").mkdir()
    (tmp_path / "release-notes/1.2.3.md").write_text("- Synthetic change.\n")
    folder = tmp_path / "dist"
    folder.mkdir()
    names, checksummed = asset_names(settings, "1.2.3", signed=signed)
    zipper, archive = checksummed[:2]
    for name in (zipper, archive):
        (folder / name).write_bytes(b"synthetic bundle")
    if signed:
        updater = importlib.import_module(settings["updater_package"] + ".update_config")
        monkeypatch.setattr(updater, "PUBLIC_KEY", public_key())
        (folder / (archive + ".sig")).write_text(sign((folder / archive).read_bytes()))
        feed = importlib.import_module(settings["updater_package"] + ".labupdate.release").build_feed
        public = tmp_path / "synthetic.pub"
        public.write_text(public_key())
        feed(repo=settings["repo"], version="1.2.3", notes_file=tmp_path / "release-notes/1.2.3.md",
             archives={"darwin-aarch64": folder / archive}, pubkey_file=public, out=folder / "latest.json")
    if settings["zip_checksum"]:
        (folder / (zipper + ".sha256")).write_text(checksum_text(folder, [zipper]))
    (folder / "SHA256SUMS.txt").write_text(checksum_text(folder, checksummed))
    return folder, names, checksummed


@pytest.mark.parametrize("signed", [True, False])
def test_exact_assets_feed_and_checksum_scope(tmp_path, monkeypatch, signed):
    folder, names, checksummed = fixture(tmp_path, monkeypatch, signed)
    assert assemble_release(folder, signed=signed, root=tmp_path) == names
    assert len(checksummed) == (4 if signed else 2)
    assert len(names) == len(checksummed) + 1 + int(config()["zip_checksum"])


@pytest.mark.parametrize("damage", ["extra", "missing", "archive", "signature", "feed", "checksums"])
def test_asset_integrity_failures(tmp_path, monkeypatch, damage):
    folder, names, checksummed = fixture(tmp_path, monkeypatch)
    if damage == "extra":
        (folder / "extra.txt").write_text("extra")
    elif damage == "missing":
        (folder / names[0]).unlink()
    elif damage in {"archive", "signature", "feed"}:
        name = {"archive": checksummed[1], "signature": checksummed[2], "feed": "latest.json"}[damage]
        (folder / name).write_text("changed")
        # Even refreshed checksums cannot hide a bad signature or feed.
        (folder / "SHA256SUMS.txt").write_text(checksum_text(folder, checksummed))
    else:
        (folder / "SHA256SUMS.txt").write_text("wrong\n")
    with pytest.raises((ValueError, json.JSONDecodeError)):
        assemble_release(folder, root=tmp_path)
