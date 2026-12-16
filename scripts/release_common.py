"""Shared release configuration and bounded GitHub REST reads."""

import json
import os
from pathlib import Path
import re
import subprocess
try:
    import tomllib
except ModuleNotFoundError:  # The retained test workflow also imports tests on Python 3.10.
    import tomli as tomllib
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]


def config(root=ROOT):
    return json.loads((root / ".github/release.json").read_text())


def version(root=ROOT):
    value = tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]
    if not re.fullmatch(r"\d+\.\d+\.\d+", value):
        raise ValueError("Automatic releases require a stable x.y.z version")
    return value


def notes(root, value):
    text = (root / f"release-notes/{value}.md").read_text(encoding="utf-8")
    if (not text.strip() or len(text) > 600 or
            any(line.lstrip().startswith("#") for line in text.splitlines()) or
            sum(line.startswith("- ") for line in text.splitlines()) > 5):
        raise ValueError("Release notes: 1–600 characters, no headings, at most five bullets")
    return text


def valid_sha(value):
    if not re.fullmatch(r"[0-9a-f]{40}", value or ""):
        raise ValueError("Invalid release commit SHA")
    return value


def github(path, *, missing=False):
    repo = os.environ["GITHUB_REPOSITORY"]
    request = urllib.request.Request(f"https://api.github.com/repos/{repo}/{path}", headers={
        "Accept": "application/vnd.github+json",
        "Authorization": "Bearer " + os.environ["GH_TOKEN"],
        "X-GitHub-Api-Version": "2022-11-28",
    })
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        if missing and error.code == 404:
            return None
        raise RuntimeError(f"GitHub {error.code}: {error.read(300).decode(errors='replace')}") from error


def releases(request=github):
    result = []
    for page in range(1, 10001):
        batch = request(f"releases?per_page=100&page={page}")
        result.extend(batch)
        if len(batch) < 100:
            return result
    raise RuntimeError("Release pagination exceeded its safety bound")


def gh(*args):
    subprocess.run(["gh", *args], check=True, timeout=600)


def output(**values):
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as stream:
        for key, value in values.items():
            stream.write(f"{key}={str(value).lower() if isinstance(value, bool) else value}\n")
