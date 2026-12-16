#!/usr/bin/env bash
# Check both the build product and the symlink-preserving updater payload.
set -euo pipefail
test "$(uname -m)" = arm64
app_name=$(python -c 'from scripts.release_common import config; print(config()["app"])')
executable=$(python -c 'from scripts.release_common import config; print(config()["executable"])')
archive=$(python -c 'from scripts.release_common import config,version; print(config()["archive_prefix"] + "-" + version() + "-macOS-arm64.app.tar.gz")')
verify_app() {
  local app="$1"
  codesign --verify --deep --strict "$app"
  test "$(/usr/libexec/PlistBuddy -c 'Print CFBundleShortVersionString' "$app/Contents/Info.plist")" = "$RELEASE_VERSION"
  test "$(/usr/libexec/PlistBuddy -c 'Print CFBundleVersion' "$app/Contents/Info.plist")" = "$RELEASE_VERSION"
  if test "$SIGNING_IDENTITY" != '-'; then
    codesign -dv --verbose=4 "$app" 2>&1 | grep -Fx 'Authority=UPb Lab Code Signing'
    codesign -dr - "$app" 2>&1 | grep -Ei 'certificate root = H"27c0e699[0-9a-f]*"$' || {
      echo '::error::Designated requirement differs from installed apps (certificate root 27c0e699...).'
      exit 1
    }
  fi
}
app="$RUNNER_TEMP/release-build/dist/$app_name.app"
verify_app "$app"
mkdir "$RUNNER_TEMP/release-unpacked"
tar -xzf "dist/$archive" -C "$RUNNER_TEMP/release-unpacked"
unpacked="$RUNNER_TEMP/release-unpacked/$app_name.app"
verify_app "$unpacked"
cmp "$app/Contents/MacOS/$executable" "$unpacked/Contents/MacOS/$executable"
