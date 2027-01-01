# Releasing PIVOT and the auto-update chain

PIVOT updates itself the same way on every platform and channel. The app asks
GitHub for releases, picks the newest one on the selected channel that is newer
than what's running, downloads its archive, verifies it (SHA-256 and
signature), installs it alongside the current version, and switches to it on the
next restart. Stable builds and dev prereleases come from the same build action
and update the same way, so you can switch channels at any time (updates only
ever go up). All of this uses permissively licensed code (see
`THIRD-PARTY-LICENSES.md`).

## How the update chain works

1. The build (PyInstaller `--onedir`) is packaged as a portable archive
   (`PIVOT-Tactical-win64.zip` / `PIVOT-Tactical-linux-x86_64.tar.gz`). On
   Windows it is also wrapped in an Inno Setup installer
   (`PIVOT-Tactical-Setup.exe`) for a Start-menu entry and uninstaller. Asset
   names don't include the version, so `releases/latest/download/<name>` is a
   stable URL; the version lives in the tag, the release notes and the embedded
   build info.
2. Each portable archive gets a `.sha256` sidecar, and every published asset
   (archives and installer) gets a base64 ML-DSA-65 (FIPS 204) signature,
   `.mldsa.sig`, made by `packaging/sign_release.py sign`.
3. In the running app, **Settings → Updates** shows the channel-filtered list.
   **Download & install** (or auto-update) downloads the archive, checks its
   SHA-256 and its ML-DSA signature against the public key embedded in the
   app, extracts it to `versions/app-<tag>/`, and writes a pending marker.
4. On the next restart (the instructor can trigger one from the browser with
   **Restart server** / **Restart now to apply**) the `versions/current` link
   (a junction on Windows, a symlink on Linux) is re-pointed at the new folder.
   No running file is overwritten, so there is nothing locked to fight:
   - **Linux:** the systemd unit runs `ExecStartPre=… --apply-staged`, and
     `Restart=always` brings the service back.
   - **Windows:** a detached relauncher (`--relaunch-after <pid>`) waits for the
     old process to exit, flips the link and starts the app again. It logs to
     `data/relaunch.log`. A UAC prompt appears only for an all-users install
     whose version folder isn't writable; the default per-user install needs
     no admin rights.

   Older `app-<tag>` folders are kept for rollback (§3.7.7).

Because the release is chosen from the live GitHub list against the running
version, a dev tester on `1.1.0-dev.5` only moves to stable once a stable
≥ `1.1.0` ships. A lower stable is never offered.

## Offline import

**Settings → Updates → Import update from file** installs a release on a server
with no internet. The instructor picks the portable archive and its
`.mldsa.sig` together, and the update is staged like a downloaded one, ready for the next
restart. The `.sha256` file isn't needed.

- The signature is checked before the archive is opened. It is always required,
  so a fork with no embedded public key can't import.
- The version and platform come from `pivot-build.json`, which the build writes
  into the bundle, not from the file name. An archive without that file (any
  release before v1.1.4), one for the other platform, or the version already
  running is refused.
- An older version can be imported. The page warns about the database schema, as
  it does for any other downgrade.

## Downgrade and rollback

The last three installed versions stay under `versions/app-<tag>/`. There are
three ways back:

1. **Instant rollback** (Settings → Updates → Downgrade / recovery → Roll back):
   re-points `current` at the retained previous build with no download; takes
   effect on restart.
2. **Install an earlier release:** the same screen lists older releases and
   downloads and verifies the chosen one. Both options warn that a downgrade
   may cross a database schema change, so back up the data folder first.
3. **Out-of-band recovery** (when a bad update won't start): run
   `PIVOT-Tactical --rollback` (optionally `--rollback <tag>`) from the install
   folder, then start PIVOT normally. It switches to the retained version and
   exits.

## Tray and service

The server has no desktop GUI; everyone uses a browser.

- **Windows:** the packaged app hides its console and shows a system-tray icon
  (`server/pivot/win_tray.py`, pure ctypes). The menu offers Open PIVOT / Copy
  LAN address / Show log / Quit. `--no-tray` forces the console, `--tray` forces
  the tray.
- **Linux:** `install.sh` sets it up as a systemd service (logs go to the
  journal: `journalctl -u pivot-tactical -f`). It installs the bundle as
  `/opt/pivot-tactical/versions/app-<ver>/` and points `versions/current` at it,
  the same layout as Windows, and the service runs
  `versions/current/PIVOT-Tactical`. Re-running a newer `install.sh` upgrades in
  place and keeps older versions for rollback.

## One-off: mint the signing key

```bash
python packaging/sign_release.py keygen
```

This prints two base64 strings:

- **Private key:** store it as the GitHub Actions secret
  `PIVOT_MLDSA_PRIVATE_KEY` (Settings → Secrets and variables → Actions). Never
  commit it.
- **Public key:** paste it into `server/pivot/updates/signing.py` as
  `_EMBEDDED_MLDSA_PUBLIC_KEY`. `PIVOT_MLDSA_PUBLIC_KEY` overrides it at
  runtime, which is useful for a staging feed.

Add the secret before the public key reaches `main`: once the key is embedded, a
build that has the secret fails unless the two match.

The updater refuses any release asset that has no `.mldsa.sig` or whose
signature doesn't verify. Releases before v1.1.5 don't have one, so to go back to
one of those, use rollback or install it by hand. Only a fork that clears the key
drops back to SHA-256 checks alone.

v1.1.4 and older check only the Ed25519 `.sig` file, which v1.1.5 was the last
release to carry. They must update to v1.1.5 first, or install a newer version by
hand.

## Cutting a release

```bash
git tag v1.2.0
git push origin v1.2.0
```

The `Release` workflow and the per-PR prerelease build use the same composite
action (`.github/actions/build-pivot`), so they produce identical assets:

- the portable archive and its `.sha256`;
- on Windows, the Inno Setup installer, Authenticode-signed if the certificate
  secret is set;
- a `.mldsa.sig` for every asset if `PIVOT_MLDSA_PRIVATE_KEY` is set;
- a CycloneDX SBOM per platform (`PIVOT-Tactical-win64.cdx.json`,
  `PIVOT-Tactical-linux-x86_64.cdx.json`);
- GitHub build attestations for the archives, the installer and the SBOMs, with
  a copy of each platform's provenance attestation as
  `PIVOT-Tactical-<platform>.intoto.jsonl` (see
  [Verifying a download](#verifying-a-download));
- published to the GitHub Release for the tag, or as a `-dev.N` prerelease for a
  PR.

A PR prerelease is built only after every CI check and security scan has passed,
and only when the push changes the app or its build (`server/pivot/`,
`frontend/`, `packaging/`, `requirements.txt`, `pyproject.toml` or `package.json`). Pushes that only
touch docs, tests or workflows don't produce one.

Running the `Release` workflow manually (`workflow_dispatch`) builds and uploads
workflow artifacts without publishing anything. The build also succeeds without
the secrets, but the result is unsigned: the installer has no Authenticode
signature and there are no signature files, so the embedded-key updater will
refuse to install it.

### Version numbering and the dev counter

- **Stable releases** take their version from the tag (`v1.2.0` → `1.2.0`). A
  tester on `1.2.0-dev.N` is offered it as an upgrade, because a release
  outranks its own prereleases (`1.2.0-dev.68 < 1.2.0`).
- **Dev prereleases** are `<base>-dev.N`, where `<base>` is `__version__` in
  `server/pivot/version.py`. N restarts at 1 for each base and is
  `max(existing N for this base) + 1`, so it never reuses a number, even after
  pruning.
- **After a stable tag ships**, the `bump-version` job in `release.yml` bumps
  the patch version on `main` (`server/pivot/version.py`,
  `server/pyproject.toml` and `frontend/package.json`), so the next prerelease
  is `1.2.1-dev.1`. For a minor or major bump, edit those versions on `main` by
  hand.
- **Prerelease cleanup** keeps the newest 10 `-dev.N` prereleases. Stable
  releases are never pruned (the filter needs `prerelease == true` and a `-dev.`
  tag), so every shipped version stays available for rollback.

## Verifying a download

Every build, stable or prerelease, records two signed
[artifact attestations](https://docs.github.com/en/actions/security-for-github-actions/using-artifact-attestations)
for each archive and the installer. They are kept by GitHub and in the public
Sigstore log, and need no key of ours.

- **Build provenance** names the commit, workflow and run that built the file.
  It shows where a download came from. The `.mldsa.sig` is what the updater
  checks, and shows the file was signed with our key.
- **SBOM** ties the file to its CycloneDX list of components.

Check a download with the GitHub CLI:

```bash
gh attestation verify PIVOT-Tactical-win64.zip -R pivot-tactical/pivot-tactical
```

Add `--predicate-type https://cyclonedx.org/bom` to check the SBOM attestation
instead. To check without looking the attestation up on GitHub, download the
platform's `.intoto.jsonl` from the same release and add
`--bundle PIVOT-Tactical-win64.intoto.jsonl`. To check that it came from a stable release rather than a PR
prerelease, add `--source-ref refs/tags/v1.2.0`.

The SBOM is made by [Syft](https://github.com/anchore/syft) from the finished
bundle: the Python packages whose metadata `packaging/pivot.spec` copies in,
the bundled Python runtime, and the frontend's production npm packages from its
lockfile. Native libraries that carry no package metadata, such as libsndfile,
are not detected; `THIRD-PARTY-LICENSES.md` lists them. The build fails if the
SBOM lists fewer than 20 components, which would mean the scan missed the
bundle.

## Where the keys live

There are two kinds of signature (update and Authenticode), and no private key is stored in the
repository. Private keys live only in GitHub Actions encrypted secrets, injected
at build time and masked in logs. Only public material ships in the app or the
repo.

| Material | Purpose | Stored as | In the repo? |
| --- | --- | --- | --- |
| ML-DSA-65 private key | Signs every release asset the in-app updater trusts | Secret `PIVOT_MLDSA_PRIVATE_KEY` | Never |
| ML-DSA-65 public key | Verifies that signature in the running app | `server/pivot/updates/signing.py` (`_EMBEDDED_MLDSA_PUBLIC_KEY`) | Yes, public by design |
| Authenticode cert (.pfx) | Stops SmartScreen/UAC warning on the installer | Secrets `WINDOWS_CERTIFICATE` (base64) and `WINDOWS_CERTIFICATE_PASSWORD` | Never |

If the secrets are missing the workflow still succeeds and skips that
signature, so contributors can build without the keys. Only an official run
produces fully signed assets.

The app trusts one ML-DSA key at a time, so to rotate it: mint a new one, ship a
release signed with the old key that embeds the new public key, then switch the
secret. The build check above compares the two, so that one release has to be
signed by hand.

## One-off: configure Authenticode (optional)

Optional for internal LAN use, recommended for public distribution. Add two
repository secrets from your code-signing `.pfx`:

```bash
base64 -w0 your-cert.pfx        # -> paste as WINDOWS_CERTIFICATE
```

- `WINDOWS_CERTIFICATE`: base64 of the `.pfx`
- `WINDOWS_CERTIFICATE_PASSWORD`: its export password

The build then signs `PIVOT-Tactical-Setup.exe` with `signtool` (SHA-256 with an
RFC 3161 timestamp).

## Notes

- **Signing order matters:** Authenticode runs first because it rewrites the
  `.exe`; the update signatures are then computed over the signed bytes.
- **AppId:** the GUID in `packaging/pivot.iss` is the upgrade identity. Keep it
  constant so installers upgrade in place.
