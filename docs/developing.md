# Development

## Automatic releases

Enable the `release` workflow once in GitHub Actions if it is disabled.
Prepare the version in the repository's existing version locations and add
`release-notes/<version>.md`: 1–600 characters, no headings, at most five
`- ` bullets. Keep bundled notes and documentation consistent. Run the full
test tier and version/documentation checks, then push the changes to `main`.
Only pushes changing `release-notes/` start the release workflow. Ordinary
pushes and pull requests do not start it.

The workflow freezes the exact commit SHA, runs the full test tier and builds
macOS arm64 in parallel. It uses Python 3.14.6 and
`.github/release-constraints.txt` (the local build/test dependency snapshot).
It invokes the existing PyInstaller recipe directly, without local watchdogs,
and runs its frozen smoke tests. No Windows or Intel macOS build is added.
The application and unpacked updater must pass strict codesign and version
checks. Signed builds require `Authority=UPb Lab Code Signing` and the
installed app's designated requirement certificate root prefix `27c0e699`.
The existing feed generator verifies updater signatures against the committed
public key; the canonical/vendored updater packages are unchanged.

Configure these three repository Actions secrets:

- `APPLE_CERTIFICATE`: base64 p12 containing the certificate and private key
  for the existing `UPb Lab Code Signing` identity.
- `APPLE_CERTIFICATE_PASSWORD`: password for that p12.
- `TAURI_SIGNING_PRIVATE_KEY`: this repository's updater key, matching its
  committed public key; its password must be empty.

Certificate import uses a temporary keychain, trusts the self-signed identity
for code signing and deletes the temporary signing material even on failure.
Publishing requires all three secrets. No private paths or keys belong in
source control.

To dry-run, select Actions → release → Run workflow, leave `dry_run` checked,
or run `gh workflow run release.yml --ref main -f dry_run=true`.
A dry run builds existing versions too and creates no release or tag.
Missing certificate secrets produce a warning and ad hoc signing. Missing
updater signing key produces a warning: all tests, builds, frozen smoke tests,
archives and codesign checks still run; only updater signatures, verified feed
and the checksum entries for those absent files are omitted. The uploaded
artifact clearly contains the resulting unsigned subset. With all secrets,
it contains the exact complete release asset set and checksums.

Publishing needs successful full tests and the macOS build. It stages every
asset in a draft at the frozen SHA, then publishes as latest and verifies
live `latest.json` with 12 bounded attempts. Notes gain known contributor
GitHub logins since the preceding version tag, excluding owner, bots, unknown
accounts and `claude`. Pushes for an existing tag or published release skip
cleanly. Leftover drafts are found through the paginated release list and can
be replaced on retry. If live verification fails after publication, inspect
the existing release instead of recreating it.

For manual publication use
`gh workflow run release.yml --ref main -f dry_run=false`.
Publishing dispatches from other branches are rejected. Tests and Pages
workflows remain separate; a tag/release cannot start a second publisher.
The existing local build and release recipes remain a fallback.

### Release asset contract

- `UPbRPy-Studio-<version>-macOS-arm64.app.tar.gz`
- `UPbRPy-Studio-<version>-macOS-arm64.app.tar.gz.sig`
- `UPbRPy-Studio-<version>-macOS-arm64.zip`
- `latest.json`
- `SHA256SUMS.txt`

`SHA256SUMS.txt` contains exactly the zip, updater tarball, tarball signature
and `latest.json`, in that order. It does not hash itself.
`latest.json` contains only `darwin-aarch64`, with a versioned GitHub
release-download URL for the updater tarball and the verified signature.
