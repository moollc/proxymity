# Releasing the Windows zip

The Windows x64 zip is about 62 MB (the macOS zip is much smaller). GitHub Pages is the site, not the file store: **the zip is a GitHub Release asset**, and only `get.ps1` (2 KB) goes on Pages. Do these steps only after the PC test (`PC-SMOKE-TEST.md`) has passed. Windows release assets go in `moollc/proxymity-releases`; the site serves `get.ps1` separately.

## Release gate: what blocks a release
A release is **blocked** until all four of these are true. `push-checks-windows.sh` without `--smoke` enforces the first and last; you prove the middle two in steps 4-5.
1. A real GitHub repository is given with `--release-repo moollc/proxymity-releases` when the zip is built (the default `OWNER/REPO` is a placeholder that makes `get.ps1` download from a URL that does not exist; only `--smoke` accepts it, for a zip carried by hand).
2. The zip is uploaded as an asset of the release `vVERSION` of that repository.
3. The asset downloaded back from the public URL has the same SHA-256 as the `$ExpectedSha256` baked into `get.ps1` (step 5).
4. `requirements.txt` has exact `==` pins (always checked, also with `--smoke`) **and** `--hash=sha256:` lines for every package (checked without `--smoke`): see "Dependency hashes".

## URL scheme
- Zip: `https://github.com/moollc/proxymity-releases/releases/download/v<VERSION>/Proxymity-<VERSION>-Windows-x64.zip`
- Script: `https://proxymity.moo.llc/get.ps1` (from `docs/get.ps1`); it downloads the zip above, checks the SHA-256 baked into it, unpacks it to a temp folder and runs `Install Proxymity.bat`. `PROXYMITY_ZIP_URL` overrides the zip address (for tests).
- Keep release archives out of the source tree. Publish tested archives as release assets.

## Steps (from the dev tree `proxymity/`)
Set `VERSION` to the intended release version and `SITE_DIR` to the release site's `docs` directory. For a rehearsal, point both outputs at scratch directories. Nothing in steps 1-3 publishes externally.

Before every commit or upload, run `tools/lint.sh --package <zip>` on each built zip and `tools/lint.sh --staged` on the repo; both must report zero findings.
1. Publish the window (self-contained folder, no single file, no extraction step):
   ```
   export DOTNET_ROOT=/opt/homebrew/opt/dotnet/libexec DOTNET_CLI_TELEMETRY_OPTOUT=1 DOTNET_NOLOGO=1 DOTNET_ROLL_FORWARD=Major
   dotnet publish winhost-cs/Host/Proxymity.csproj -c Release -r win-x64 -o winhost-cs/dist/release-x64
   ```
   (`win-arm64` builds the same way but is not packaged or promised.)
2. Build the zip and `get.ps1`:
   ```
   VERSION=0.9.3  # set to the release version
   SITE_DIR=/path/to/release-site/docs  # use a scratch directory for rehearsal
   python3 installer-windows/build_release_windows.py --version "$VERSION" --out dist-windows \
       --host winhost-cs/dist/release-x64 --release-repo moollc/proxymity-releases --publish "$SITE_DIR"
   ```
   This writes `dist-windows/Proxymity-VERSION-Windows-x64.zip` and `$SITE_DIR/get.ps1` only (no Windows zip under the site directory).
3. Check the actual outputs with the strict checker and push gate (no `--smoke`):
   ```
   python3 installer-windows/check_release_windows.py "dist-windows/Proxymity-$VERSION-Windows-x64.zip" "$SITE_DIR/get.ps1"
   sh installer-windows/push-checks-windows.sh "dist-windows/Proxymity-$VERSION-Windows-x64.zip" "$SITE_DIR/get.ps1"
   ```
   Both refuse a `get.ps1` that still says OWNER/REPO.
4. Create the release and upload the asset (this is the first step that publishes anything):
   ```
   gh release create "v$VERSION" "dist-windows/Proxymity-$VERSION-Windows-x64.zip" --repo moollc/proxymity-releases \
       --title "Proxymity $VERSION for Windows (test build)" --notes "Unsigned. 64-bit Windows 10/11, DaVinci Resolve Studio 21+. SHA-256 is in get.ps1."
   ```
5. Prove the asset is the file you built: `curl -L -o /tmp/p.zip "https://github.com/moollc/proxymity-releases/releases/download/v$VERSION/Proxymity-$VERSION-Windows-x64.zip" && shasum -a 256 /tmp/p.zip` must equal the `$ExpectedSha256` in `$SITE_DIR/get.ps1`.
6. Commit `docs/get.ps1` (and the site text) with the repo's identity, run `~/code/git-hygiene/precheck.sh`, then push. `get.ps1` goes live with the push; do not push it before step 5 passes, or it points at a file that is missing or different.

## Dependency hashes
Dev `requirements.txt` already pins `pillow`, `numpy`, `av` and `psutil` with SHA-256 hashes for the Windows x64 wheels for Python 3.11, 3.12, 3.13 and 3.14. Pip uses hash-checking mode. The strict checker requires exact pins and at least one hash per package; it does not prove every supported Python has a matching wheel.

At release time, keep the pins and hashes if the dependencies and supported Python versions are unchanged. If a pin changes or support is extended to another Python, download and hash the matching `win_amd64` wheels for every supported Python, update the pins and hashes, and test installation on a Windows PC. Run both strict checks again and carry out the Windows PC test. The zip is authenticated by the SHA-256 in `get.ps1`; the script itself is delivered by the HTTPS site.

## What the scripts do on failure
- `get.ps1`: every failure (download, hash, unpack, installer) throws an error and sets `$LASTEXITCODE` non-zero (the installer's own exit code when it ran); it never calls `exit`, so `irm ... | iex` does not close the window. `PROXYMITY_NO_PAUSE` is put back as it was. The temp folder is kept, renamed `...-done`, and its path is printed. Check it on both Windows PowerShell 5.1 and PowerShell 7 (`pwsh`) on the PC: `$LASTEXITCODE` and `$?` after a good and a bad run.
- Install: the new app and venv are built and checked in `staging-<stamp>` first, then swapped in by renames; a failure puts every rename back. See `install.py`'s docstring.

## Notes
- Unsigned: SmartScreen may warn on the zip, `Install Proxymity.bat` and `Proxymity.exe` ("More info", then "Run anyway"). Code signing is a separate decision.
- A new version means a new tag and a new asset; never replace an asset of a published tag (the checksum in an old `get.ps1` would stop matching).
