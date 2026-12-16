"""Publish a complete draft at the frozen SHA, then verify the live feed."""

import os
from pathlib import Path
import subprocess
import time
import urllib.error
import urllib.request
from release_assets import assemble_release
from release_common import config, gh, github, releases, valid_sha, version


def prepare_release(tag, sha, *, request=github, run=gh):
    if request(f"releases/tags/{tag}", missing=True) is not None:
        raise ValueError("Published release exists; refusing to overwrite it")
    # The tag endpoint hides drafts. Walk the release list, including older pages.
    for release in releases(request):
        if release["draft"] and release["tag_name"] == tag:
            run("api", "--method", "DELETE", f"repos/{os.environ['GITHUB_REPOSITORY']}/releases/{release['id']}")
    result = subprocess.run(["git", "rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}"],
                            capture_output=True, text=True, check=False)
    if result.returncode == 0 and result.stdout.strip() != sha:
        raise ValueError("Existing tag points to a different commit")
    if result.returncode not in (0, 128):
        raise RuntimeError(result.stderr)


def verify_live(url, wanted, *, fetch=None, sleep=time.sleep):
    def download():
        request = urllib.request.Request(url, headers={"Cache-Control": "no-cache"})
        with urllib.request.urlopen(request, timeout=45) as response:
            return response.read()
    for attempt in range(12):
        try:
            if (fetch or download)() == wanted:
                return
        except (OSError, urllib.error.URLError):
            pass
        if attempt < 11:
            sleep(10)
    raise RuntimeError("Published release, but live latest.json did not match in 12 attempts; inspect GitHub, do not recreate it")


def main():
    if os.environ.get("GITHUB_REF") != "refs/heads/main":
        raise ValueError("Publishing must run from main")
    value, settings = version(), config()
    sha = valid_sha(os.environ["RELEASE_SHA"])
    if sha != valid_sha(os.environ["GITHUB_SHA"]):
        raise ValueError("Release SHA differs from workflow SHA")
    assets = assemble_release(Path("dist"))
    tag = "v" + value
    prepare_release(tag, sha)
    gh("release", "create", tag, "--repo", settings["repo"], "--draft", "--target", sha,
       "--title", f"{settings['title']} {value}", "--notes-file", "release-body.md",
       *(str(Path("dist") / name) for name in assets))
    gh("release", "edit", tag, "--repo", settings["repo"], "--draft=false", "--latest")
    verify_live(f"https://github.com/{settings['repo']}/releases/latest/download/latest.json",
                Path("dist/latest.json").read_bytes())
    print(f"Published {tag}; live latest.json is identical")


if __name__ == "__main__":
    main()
