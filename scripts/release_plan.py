"""Freeze the release SHA and reject publication outside main."""

import os
from release_common import ROOT, config, github, notes, output, valid_sha, version


def release_plan(*, event, ref, dry_run, tag_exists, release):
    if event not in {"push", "workflow_dispatch"}:
        raise ValueError("Unsupported release event")
    dry = event == "workflow_dispatch" and dry_run != "false"
    if not dry and ref != "refs/heads/main":
        raise ValueError("Publishing must run from main")
    exists = tag_exists or (release is not None and not release["draft"])
    return {"build": bool(dry or not exists), "publish": bool(not dry and not exists)}


def main():
    value = version()
    notes(ROOT, value)
    if os.environ["GITHUB_REPOSITORY"] != config()["repo"]:
        raise ValueError("Repository does not match the committed updater feed")
    sha = valid_sha(os.environ["GITHUB_SHA"])
    plan = release_plan(event=os.environ["GITHUB_EVENT_NAME"], ref=os.environ["GITHUB_REF"],
                        dry_run=os.environ.get("DRY_RUN", "true"),
                        tag_exists=github(f"git/ref/tags/v{value}", missing=True) is not None,
                        release=github(f"releases/tags/v{value}", missing=True))
    output(version=value, sha=sha, **plan)
    print(f"Version {value}, commit {sha}: {plan}")


if __name__ == "__main__":
    main()
