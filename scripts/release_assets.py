"""Verify the existing updater feed and preserve the local release asset recipe."""

import argparse
import hashlib
import importlib
import json
from pathlib import Path
import sys
import tempfile
from release_common import ROOT, config, notes, version


def asset_names(settings, value, *, signed=True):
    archive = f"{settings['archive_prefix']}-{value}-macOS-arm64.app.tar.gz"
    zipper = f"{settings['zip_prefix']}-{value}-{settings['zip_platform']}.zip"
    checksummed = [zipper, archive] + ([archive + ".sig", "latest.json"] if signed else [])
    assets = checksummed + ([zipper + ".sha256"] if settings["zip_checksum"] else [])
    return assets + ["SHA256SUMS.txt"], checksummed


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def checksum_text(folder, names):
    return "".join(f"{digest(folder / name)}  {name}\n" for name in names)


def assemble_release(folder, *, signed=True, root=ROOT):
    settings, value = config(root), version(root)
    expected, checksummed = asset_names(settings, value, signed=signed)
    actual = {path.name for path in folder.iterdir()}
    if actual != set(expected):
        raise ValueError(f"Asset mismatch: missing {set(expected) - actual}, extra {actual - set(expected)}")
    if any(not (folder / name).is_file() or (folder / name).stat().st_size == 0 for name in expected):
        raise ValueError("Every release asset must be a nonempty file")
    if (folder / "SHA256SUMS.txt").read_text() != checksum_text(folder, checksummed):
        raise ValueError("SHA256SUMS.txt differs from the local recipe")
    zipper, archive = checksummed[:2]
    if settings["zip_checksum"] and (folder / (zipper + ".sha256")).read_text() != checksum_text(folder, [zipper]):
        raise ValueError("ZIP checksum differs")
    if signed:
        sys.path.insert(0, str(root / settings["source_dir"]))
        build_feed = importlib.import_module(settings["updater_package"] + ".labupdate.release").build_feed
        public_key = importlib.import_module(settings["updater_package"] + ".update_config").PUBLIC_KEY
        # Existing feed generation verifies both minisign signatures with the committed public key.
        with tempfile.TemporaryDirectory() as temporary:
            pubkey, feed_path = Path(temporary) / "updater.pub", Path(temporary) / "latest.json"
            pubkey.write_text(public_key)
            feed = build_feed(repo=settings["repo"], version=value,
                              notes_file=root / f"release-notes/{value}.md",
                              archives={"darwin-aarch64": folder / archive}, pubkey_file=pubkey, out=feed_path)
        if feed != json.loads((folder / "latest.json").read_text()):
            raise ValueError("Feed differs from the existing verified feed generator")
        if set(feed["platforms"]) != {"darwin-aarch64"} or feed["notes"] != notes(root, value):
            raise ValueError("Feed platform or notes differ")
    return expected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--unsigned", action="store_true")
    parser.add_argument("--dist", type=Path, default=Path("dist"))
    args = parser.parse_args()
    print("Verified assets:", ", ".join(assemble_release(args.dist, signed=not args.unsigned)))


if __name__ == "__main__":
    main()
