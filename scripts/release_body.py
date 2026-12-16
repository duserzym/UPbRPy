"""Append known GitHub contributors since the preceding version tag."""

import os
import re
import subprocess
from pathlib import Path
from urllib.parse import quote
from release_common import ROOT, github, notes, valid_sha, version


def release_body(text, commits, owner):
    names = {}
    for commit in commits:
        author = commit.get("author") or {}
        login = author.get("login", "")
        if (author.get("type") != "User" or
                not re.fullmatch(r"[a-z\d](?:[a-z\d-]*[a-z\d])?", login, re.I) or
                login.lower() in {owner.lower(), "claude"} or
                re.search(r"(?:^|-)bot$", login, re.I)):
            continue
        names.setdefault(login.lower(), login)
    contributors = ", ".join("@" + names[key] for key in sorted(names))
    return text.rstrip() + "\n" + (f"\n**Contributors:** {contributors}\n" if contributors else "")


def contributor_commits(sha, previous=None, request=github):
    result = []
    for page in range(1, 10001):
        path = (f"compare/{quote(previous, safe='')}...{sha}?per_page=100&page={page}" if previous
                else f"commits?sha={sha}&per_page=100&page={page}")
        response = request(path)
        batch = response["commits"] if previous else response
        result.extend(batch)
        if len(batch) < 100:
            return result
    raise RuntimeError("Contributor pagination exceeded its safety bound")


def main():
    sha = valid_sha(os.environ["RELEASE_SHA"])
    result = subprocess.run(["git", "describe", "--tags", "--match", "v*", "--abbrev=0", sha + "^"],
                            text=True, capture_output=True, check=False)
    if result.returncode not in (0, 128):
        raise RuntimeError(result.stderr)
    previous = result.stdout.strip() if result.returncode == 0 else None
    body = release_body(notes(ROOT, version()), contributor_commits(sha, previous),
                        os.environ["GITHUB_REPOSITORY"].split("/")[0])
    Path("release-body.md").write_text(body, encoding="utf-8")


if __name__ == "__main__":
    main()
