"""Run the proven local build without watchdogs or owner-specific key paths."""

import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
from release_assets import asset_names, assemble_release
from release_common import ROOT, config, output, version


def signing_policy(key, publish):
    if not key and publish:
        raise ValueError("Publishing requires TAURI_SIGNING_PRIVATE_KEY with an empty password")
    if not key:
        print("::warning::TAURI_SIGNING_PRIVATE_KEY is missing; building and testing all bundles, skipping updater signing and feed generation.", flush=True)
    return bool(key)


def main():
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        raise ValueError("Release builds require macOS arm64")
    # Remove the secret before launching PyInstaller or smoke-test subprocesses.
    key = os.environ.pop("TAURI_SIGNING_PRIVATE_KEY", "")
    signed = signing_policy(key, os.environ.get("PUBLISH") == "true")
    settings, value = config(), version()
    temporary = Path(os.environ["RUNNER_TEMP"])
    keyfile = temporary / "release-updater.key"
    build_root = temporary / "release-build"
    built = build_root / "dist"
    destination = ROOT / "dist"
    environment = os.environ.copy()
    environment.pop("PYTHONPATH", None)
    environment[settings["build_root_env"]] = str(build_root)
    environment["TAURI_SIGNING_PRIVATE_KEY_PASSWORD"] = ""
    command = [sys.executable, "scripts/build_desktop.py", "--archive", "--smoke-test"]
    if settings["explicit_build_dirs"]:
        command += ["--dist-dir", str(built), "--work-dir", str(build_root / "work")]
    try:
        if signed:
            descriptor = os.open(keyfile, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "w") as stream:
                stream.write(key)
            command += ["--sign-with", str(keyfile)]
        del key
        subprocess.run(command, cwd=ROOT, env=environment, check=True)
        assets, _ = asset_names(settings, value, signed=signed)
        destination.mkdir(exist_ok=False)
        for name in assets:
            shutil.copy2(built / name, destination / name)
        assemble_release(destination, signed=signed)
        output(signed=signed)
    finally:
        keyfile.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
