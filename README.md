Proxymity

<p align="center"><img src="resources/proxymity-512.png" alt="Proxymity" width="160"></p>

<h1 align="center">Proxymity</h1>

Proxy builder and editorial tools for DaVinci Resolve Studio 21 or higher.

## Install

Build the macOS installer from this source tree. You need macOS 12 or later, Xcode Command Line Tools and Python 3.11 or later. For use in Resolve, you also need DaVinci Resolve Studio 21 or later, `ffmpeg` with `libx264` support and `ffprobe`.

From the project directory in Terminal, run:

```sh
python3 installer/build_release.py --out dist
version=$(cat VERSION)
cd "dist/Proxymity-$version"
bash install.sh
```

To check requirements before installing, run `bash install.sh --check` from the built folder. Once installed, open **Workspace > Scripts > Proxymity** in Resolve Studio.

For 64-bit Windows 10 or 11, see the [Windows beta build instructions](installer-windows/RELEASING-WINDOWS.md).

## Use Proxymity

Open the installed utility from **Workspace > Scripts > Proxymity**. Select Media Pool video clips, refresh, review channel routing, choose an output folder and profile, and generate. The ordinary right-click Generate Proxy Media action continues to use Resolve's own formats.

The window has named profiles, saved settings, editable 24p/60p bitrate targets, quarter/half/full size, filename and timecode burn-ins, progress and ETA, cancellation, resume, retry, QA reports and logs. It keeps the original embedded audio channel count while baking the Media Pool's boom/lav/camera mapping and sample offsets into separate PCM channels. Defaults are quarter size, 7,777/9,999 kbps, and both burn-ins on. Outputs keep the exact source frame rate and timecode, using H.264 all-I with no B-frames.

**Automatic linking is opt-in and off by default** ("Auto-link in Resolve", top right). It is made for linked-recorder clips. With any other mapping, play a linked proxy against its original before you rely on it. Existing media, routing, proxy links and prior outputs are preserved. The current-timeline routing comparison reports conflicts; export of chosen timeline variants is not implemented.

No encoder speedup is claimed. Encoding runs locally with no per-frame model calls.

ProRes proxies can use Apple's own ProRes encoder on a Mac that has it (setting: ProRes encoder); ffmpeg stays the default.

Data Burn-In offers four styles (classic strip, dailies, minimal and Resolve look) and lets you choose source name, timecode, frame number, frame rate, resolution and custom text. After encoding, QA checks burned text on sample frames, with limits described below.

## Burn-in presets and Console

Choose a built-in burn-in preset, create one in Proxymity's editor, import a saved Resolve burn-in preset or import a preset file through the native file chooser. The burn-in switch turns it off for a run. Removing your own preset moves it to a recoverable archive; it does not remove the original from Resolve. Resolve imports list and export presets through Resolve's read-only scripting API. Empty exported collections are excluded from the Resolve list, and a direct Resolve import of an empty preset is refused.

Supported fields include source timecode, source frame number, source clip name and file path, custom text, scene, take, shot, angle, camera and date recorded. A synced audio filename is available only when the clip has one identifiable linked recording. Metadata comes from the Media Pool snapshot; missing values are omitted and reported. Record timecode, record frame number and audio timecodes need timeline or audio context that a source proxy does not have, so they require omission. Unknown Resolve fields must be mapped or omitted explicitly. Font substitutions, layout adjustments and approximate alignment are reported; imported layouts are not a promise of pixel-identical Resolve rendering.

**Console** opens a docked drawer at the bottom without blocking the app. It shows activity, errors, issues, successes and user actions live; filter by level or source, and use Copy or Save. Run controls sit under Generate rather than in a separate bottom dock.

The Routing Details window and the Media Pool dropdown are deferred. Hardware decoding is available only on macOS. Windows cancellation is a hard stop; there is no ARM64 Windows package. Windows and Intel Mac installations still need independent machine testing.

## What the burn-in check does and does not prove
Each proxy's burned text is checked at three sample frames (head, middle and tail) after encoding, up to 300,000 frames (longer clips skip burn-in sampling and mark the check inconclusive rather than failing). When burn-in is on, QA compares each field and per-character cell against the expected overlay and reads digits in timecode and frame counters with a 0.85 score margin against the best-matching digit; when burn-in is off, it checks those three frames against neutral built-in preset layouts for unexpected overlays. What it does not prove: unsampled frames between head, middle and tail are not checked; static text (such as clip name) is verified by cell correlation rather than full OCR, and visually similar digits within the 0.85 margin can pass; heavy blur, 10-bit colour/luma shifts, very small glyphs or high-contrast backgrounds under translucent boxes can lower scores and cause false failures; and QA checks the encoded proxy against the expected overlay rather than comparing against the source camera picture.

## RED (R3D) decode
ffmpeg cannot read R3D. Proxymity decodes it with **REDline**, RED's command-line decoder that comes with REDCINE-X PRO (free from RED; RED's licence is business-use and forbids redistribution, so Proxymity only calls a copy you installed at `/Applications/REDCINE-X Professional/...`). It never touches your Resolve session and measured about 36 frames per second for the decode alone (Intel build under Rosetta). If REDline is missing or fails, Proxymity falls back to fetching frames from Resolve one at a time (slower, still quiet). Resolve's own render queue is only used if you untick "Quiet RED decode", and it switches your current timeline while it runs. Set `PROXYMITY_REDLINE=off` to switch the REDline route off, or to a path to use another copy.

## Frame rates and timecode
Supported: 23.976, 24, 25, 29.97 (drop-frame kept), 30, 50, 59.94 (drop-frame kept) and 60 fps. A proxy always keeps the frame rate of its clip, RED footage included. A source without timecode is not skipped: its proxy counts from 00:00:00:00, as Resolve treats such a clip. Clips at 23.976 to 30 fps use the "Up to 30p" bitrate, 50 to 60 fps the "50p / 60p" bitrate. One list in `proxymity/common.py` (`SUPPORTED_RATES`, `rate_bucket`, `GENERATED_TC`) drives the clip check, the encoder, the burn-in and the bitrate choice. Camera-raw formats (Blackmagic RAW, ARRIRAW, Canon RAW, ProRes RAW) are not supported and are skipped with that said plainly. Clips at 48 and 120 fps are skipped too. Convert variable-frame-rate phone footage to a constant frame rate first.

## Make reel
Join the ticked clips into one dailies file for review (picture copied, burn-ins kept, chapters per clip, CSV and EDL alongside). Choose the name, MOV or MP4, stereo or the first 2/4/8/16 mono channels, timecode start, order, and whether to keep the individual proxies or make only the reel.

## Editorial tools
`python -m proxymity editorial <command>` runs the Resolve editorial tools. All are read-only against Resolve unless they say otherwise.

| Command | What it does |
|---|---|
| `index` | Caches Resolve's native transcripts per project and reports coverage ("35 of 283 clips transcribed"). |
| `search` | Finds a phrase across the cached transcripts, including phrases split between segments. |
| `stringout` | Builds a selects timeline from the matches. Needs a mic track and speaker, never reuses a timeline name, and has a dry run. |
| `view` | Contact sheets and single frames from any timeline, without opening it. |
| `audio` | Loudness audit and per-clip gain plan. Applying gain needs explicit tracks and a target. |
| `lint` | Pre-flight checks: frame rate consistency, offline media, gaps on V1, empty tracks, mute/solo, colour science and render settings. |
| `diff` | Compares two timelines or a saved snapshot. |

Locations (all optional): `RESOLVE_TOOL_CACHE` for the transcript cache (default `~/.proxymity/cache`), `PROXYMITY_ROOT` to point the utility at this folder.

## Support Proxymity
Proxymity is free. If it saves you time, [a gift on Ko-fi](https://ko-fi.com/moollc) helps keep it working as Resolve changes.

## Credits and licences
See [LICENSE](LICENSE) for the project license status and [NOTICE](NOTICE), [CREDITS.md](CREDITS.md) and [LICENSES.txt](LICENSES.txt) for third-party notices.
