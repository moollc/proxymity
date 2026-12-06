# Troubleshooting and Limits

## Installation and Launch

- **Resolve does not list Proxymity or fails to connect**:
  - Confirm **DaVinci Resolve Studio 21+** (external scripting is disabled in the free edition).
  - Check **Preferences > System > General > External scripting using** is enabled when driving Resolve from CLI tools.
- **`ffmpeg` / `ffprobe` not found**:
  - Resolve launches scripts with a minimal `PATH`. On macOS, Proxymity also checks `/opt/homebrew/bin` and `/usr/local/bin`. On Windows, ensure `ffmpeg` and `ffprobe` (with `libx264`) are on system/user `PATH` (e.g., `winget install --id Gyan.FFmpeg -e`).
- **Windows SmartScreen warning**:
  - The Windows preview installer and `Proxymity.exe` are unsigned. Choose **More info > Run anyway**.
- **Windows path length failures (>260 chars)**:
  - Deep camera card folders can fail unless Win32 long paths are enabled in Windows Group Policy or registry (`HKLM\SYSTEM\CurrentControlSet\Control\FileSystem\LongPathsEnabled = 1`).
- **Windows WebView2 missing**:
  - Install Microsoft Edge WebView2 Runtime on older Windows 10 systems (pre-installed on Windows 11).

## Generation, Resume, and Drive Errors

- **exFAT / FAT32 `Errno 45` (`Operation not supported`)**:
  - External camera drives formatted as exFAT/FAT32 do not support hard links (`os.link`). Proxymity's `publish_no_replace` falls back to atomic rename (`os.replace`) while keeping non-overwrite checks. If publication fails mid-move, the verified `.partial.mov` file is preserved and reported; stale partial files are moved to `.Proxymity-unfinished/` on retry.
- **"Selection changed since this run started" / "Settings changed since this run started"**:
  - Resume checks both the selection snapshot fingerprint and run settings (including burn-in toggle and preset). To resume, keep the same selection and settings; otherwise start a new run (or use a fresh output folder).
  - Note: after a user **Cancel**, `state.job.can_resume` is `true` so the interrupted run can be resumed with identical settings.
- **"Duplicate · audio differs"**:
  - Two selected Media Pool items reference the same file with incompatible custom audio mappings and neither uses the standard camera-order mapping. Untick all but one copy before generating.
- **Same filename from different folders collides**:
  - Enable **Replicate source folders** (`1` or more levels) in Output settings so proxies from different camera rolls land in separate subfolders.
- **Clip marked `Skipped`**:
  - Usually an unsupported frame rate (supported: `23.976, 24, 25, 29.97, 30, 50, 59.94, 60`) or an unsupported RAW format (BRAW, ARRIRAW, Canon RAW, ProRes RAW).
- **R3D decode fails or is slow**:
  - Verify `REDline` is installed (or set `PROXYMITY_REDLINE`) and the source drive is mounted. Without `REDline`, quiet mode falls back to frame-by-frame Resolve export.

## Burn-In Preset Errors

- **Preset cannot be used to generate**:
  - Check diagnostics in the burn-in panel. Any `unrecognised` or `unsupported` item (such as Record Timecode or Audio Timecode) must be explicitly mapped or set to `omit` before Generate will accept it.
- **"burn-in text and prefix must be at most 200 characters"**:
  - Shorten custom text or prefix to `<= 200` characters.
- **"choose the file in the window"**:
  - `burnin_import_file` must originate from the native window's file chooser; direct backend calls without host interception are refused.

## Diagnostics, Self-Tests, and Uninstall

- **Console drawer**: Click **Console** in the app header to view live `user`, `job`, `worker`, `encoder`, `backend`, `resolve`, `page`, and `qa` events, filter by level/source, or **Copy** / **Save** logs.
- **Interface errors log**: Check `interface-errors.log` beside `settings.json` (inside the `data/` or `runs/production/` folder) for swallowed page or backend errors.
- **Windows self-tests**:
  - Window host: `"%LOCALAPPDATA%\Proxymity\app\native\Proxymity.exe" --selftest` (writes `selftest-result.json`).
  - Backend/OS checks: `"%LOCALAPPDATA%\Proxymity\venv\Scripts\python.exe" -m proxymity.windows_selftest`.
- **Uninstall (non-destructive)**:
  - macOS: run `bash uninstall.sh` from the installer folder.
  - Windows: run `Uninstall Proxymity.bat` (moves install + Resolve script to `%LOCALAPPDATA%\Proxymity-removed-<date>`).
