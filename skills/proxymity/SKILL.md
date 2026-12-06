---
name: proxymity
description: Install, run, configure, automate, and troubleshoot Proxymity, the native proxy and dailies utility for DaVinci Resolve Studio 21+ (Workspace > Scripts > Proxymity).
---

# Proxymity

Proxymity is a standalone native utility launched from DaVinci Resolve Studio 21+ (`Workspace > Scripts > Proxymity`) that creates edit-ready proxies and dailies with sample-accurate multi-channel audio, customizable burn-ins, and verified QA without interrupting Resolve's timeline or render queue.

## Requirements and Installation

### Requirements
- **DaVinci Resolve Studio 21 or higher** (external scripting requires Studio, not the free edition).
- **Python 3.11 or newer** (with Pillow and NumPy in the Resolve/utility environment).
- **ffmpeg and ffprobe** on `PATH` with `libx264` support.
- **macOS 12+** or **Windows 10/11 (x64)** with Microsoft Edge WebView2 runtime.
- **Optional**: `REDline` (from REDCINE-X PRO) for quiet RED (R3D) decoding.

### Install
- **macOS**:
  - Build the installer from source as described in the project README. Open `Install Proxymity` or run `bash install.sh` in the built folder.
  - Installs into `~/Library/Application Support/Proxymity` (`app/`, `venv/`, `data/`, `runs/`, and `Burn-in Presets/`) and registers `Proxymity.py` in `~/Library/Application Support/Blackmagic Design/DaVinci Resolve/Fusion/Scripts/Utility/`.
- **Windows (preview build)**:
  - Build the x64 package using the Windows build guide. Unzip the package and run `Install Proxymity.bat` (pass `--check` to dry-run). Unsigned binaries can trigger SmartScreen.
  - Installs into `%LOCALAPPDATA%\Proxymity` and registers `Proxymity.py` in `%APPDATA%\Blackmagic Design\DaVinci Resolve\Support\Fusion\Scripts\Utility\`.
  - Self-test: `"%LOCALAPPDATA%\Proxymity\app\native\Proxymity.exe" --selftest` and `python -m proxymity.windows_selftest`.

## Core Workflow in the Window

1. Select video clips in Resolve's Media Pool and open **Workspace > Scripts > Proxymity**.
2. Click **Refresh** (or enable **Follow bin**, off by default, to track Resolve selection on window focus).
3. Inspect the clip list:
   - Check per-clip audio routing (`Media Pool` default or `Custom`), waveform, and **Hear** toggles.
   - Switch **Src / Ren** in the viewer to preview original frames vs rendered proxies.
   - Use **Lists...** to save or recall clip selections with their settings and routing.
4. Configure **Output settings**:
   - **Output folder** (host-granted destination; never overwritten).
   - **Format**: `H.264 All-I (.mov)` (default, editable bitrates `7,777` kbps up to 30p and `9,999` kbps for 50p/60p), `ProRes 422 Proxy (.mov)`, `ProRes 422 LT (.mov)`, or `DNxHR LB (.mov)`.
   - **Size**: `Quarter` (default), `Half`, or `Full`.
   - **Burn-in**: On/off switch plus preset selector (`Proxymity strip (classic)` default, `Dailies`, `Minimal`, `Resolve look`, custom layouts, or imported Resolve presets).
   - **Replicate source folders**: optional (`0` to `8` levels) to avoid filename collisions across folders.
5. Click **Generate** (or **Make reel** to assemble proxies into a chaptered MOV/MP4 review reel with CSV/EDL).
6. Use **Pause**, **Cancel**, **Resume**, or **Retry failed** under Generate when needed.
7. Open **Console** at the bottom for a non-modal live log with level/source filters, **Copy**, and **Save**.

## Hard Rules and Safe Defaults

- **Never delete or overwrite**: Originals, existing proxies, Resolve timelines, and existing audio mappings are never deleted or overwritten. Publishing uses `publish_no_replace` (hard link on APFS/NTFS, rename fallback on exFAT/FAT) from a hidden `.name.<id>.partial.mov`.
- **Non-blocking by default**:
  - **Media Pool is read-only by default**: Clicking **Generate** takes a snapshot of the selected clips and never modifies Resolve's Media Pool, timelines, or audio mappings unless **Auto-link in Resolve** is explicitly enabled.
  - **Auto-link in Resolve** is **off** by default. When enabled, `MediaPoolItem.LinkProxyMedia` runs one clip at a time only in the run's project, never while rendering, never overwriting an existing proxy, and rolls back if the proxy path or audio mapping changes unexpectedly.
  - **Quiet RED decode** (`decode_quiet`) is **on** by default (uses REDline if installed, else frame-by-frame export; Resolve's render queue is opt-in only).
  - **Hardware decoding** (`hw_decode`) is **off** by default (macOS VideoToolbox only; lower CPU usage, slower measured wall time on 4K XAVC-I).
  - **Verify full hash** is **off** by default (cached source fingerprints are reused by path, size, and timestamps unless forced).
- **Audio channel parity**: Every proxy has the exact embedded channel count of its source file. Surplus Resolve-mapped tracks are omitted and reported rather than changing channel count.
- **Linked audio offset**: External recorder offset uses `recording_time = clip_time + offset` (in samples at the recorder's rate).
- **One visible window**: Only one Proxymity window runs at a time; closing during an active job cancels and waits for worker cleanup.

## Reference Guides

Read the relevant reference file when working on a specific area:

- [Burn-in presets and Resolve XML import](references/burnin-presets.md) - Built-in styles, custom layout editor schema, Resolve `GetBurnInPresetList` / `ExportBurnInPreset` import, proven Resolve bitmask codes, and diagnostics.
- [Command-line interface](references/command-line.md) - `python -m proxymity` subcommands (`inventory`, `plan`, `dry-run`, `fixture`, `pilot`, `resume`, `encode`) and `editorial` tools (`index`, `search`, `stringout`, `view`, `audio`, `lint`, `diff`).
- [Proxies, audio routing, R3D, and Resolve integration](references/proxies-in-resolve.md) - Formats, frame rates, audio mapping, duplicate clip rules, reels, auto-link safeguards, and Resolve 21 playback vs Deliver behavior.
- [Troubleshooting and limits](references/troubleshooting.md) - Install, SmartScreen, Windows long paths, exFAT errors, resume/selection refusals, console drawer, self-tests, and uninstall.
- [Architecture and security boundaries](references/architecture.md) - Host/page/supervisor/backend/worker split, CSP and path isolation, host-mediated file import, Web Audio playback, and on-disk state paths.
