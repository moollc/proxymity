# Proxies, Audio Routing, R3D, and Resolve Integration

## Supported Formats and Encoders

All proxy outputs use QuickTime `.mov`, match the source's rational frame rate and start timecode, and carry one 16-bit 48 kHz mono PCM stream per original embedded audio channel (`proxymity/formats.py`):

| Format ID | Label | Codec / Pixel Format | Bitrate Setting |
|---|---|---|---|
| `h264_allI` (default) | `H.264 All-I (.mov)` | `libx264`, High profile, `yuv420p`, GOP 1, no B-frames | Uses `b24` (up to 30p, default `7777` kbps) and `b60` (50p/60p, default `9999` kbps) |
| `prores_422_proxy` | `ProRes 422 Proxy (.mov)` | `prores_ks` (`-vendor apl0`) or `prores_videotoolbox`, profile `0`, `yuv422p10le` | Intra-only variable bitrate (bitrate fields unused) |
| `prores_422_lt` | `ProRes 422 LT (.mov)` | `prores_ks` (`-vendor apl0`) or `prores_videotoolbox`, profile `1`, `yuv422p10le` | Intra-only variable bitrate (bitrate fields unused) |
| `dnxhr_lb` | `DNxHR LB (.mov)` | `dnxhd`, `dnxhr_lb`, `yuv422p` | Intra-only variable bitrate (bitrate fields unused) |

- **ProRes encoder**: `ffmpeg` (`prores_ks`, default) or `apple` (`prores_videotoolbox`, macOS only, offered only when a one-frame probe passes; otherwise falls back to `ffmpeg`).
- **Size presets**: `Quarter` (default), `Half`, `Full`. (`Fullsize Review` is a review profile, not a mastering format.)

## Frame Rates and Timecode

- **Supported rates**: `23.976`, `24`, `25`, `29.97`, `30`, `50`, `59.94`, and `60` fps. Clips at unsupported rates (such as `48` or `120` fps) are marked **Skipped** with the reason.
- **Drop-frame timecode**: preserved for `29.97` and `59.94` fps.
- **Clips without timecode** (such as phone or action-camera MP4s): not skipped; proxy timecode starts at `00:00:00:00`.

## Audio Routing and External Sync

- **Channel count rule**: Output channel count always equals the source file's embedded channel count so Resolve and NLEs accept the proxy for linking.
- **Media Pool flattening**: Resolve Media Pool channel mappings are flattened into output slots in order; muted/unconnected slots become silent; remaining unassigned slots retain camera channel identity.
- **Surplus tracks**: If Resolve maps more output tracks than the source has embedded channels, the surplus tracks are not carried and are noted in the clip card tooltip and run report (`audio_notes`).
- **External linked recordings**: Resolve's `linked_audio.offset` (in samples at the recording's sample rate) follows:
  `recording_time = clip_time + offset`
  Positive offset means the recorder started before the camera clip. Uncovered spans fall back to the corresponding camera channel.
- **Apply to**: `This clip` updates only the active clip; `Ticked clips` applies the routing to all ticked clips with matching channel layout and skips/counts mismatched layouts.

## Camera RAW and RED (R3D)

- **RED (R3D)**: Supported via `REDline` (`decode_quiet = true` default, passing `--useMeta --metaIgnoreFrameGuide` so picture matches Resolve without switching timelines or render queues). If `REDline` is unavailable, falls back to quiet frame-by-frame Resolve export (`ExportFrame`), or opt-in Resolve render queue (`decode_quiet = false`).
- **Hardware decoding (`hw_decode`)**: Off by default (macOS VideoToolbox only). Enabled per codec/pixel format only after proving the first 6 frames match CPU decode identically; lowers CPU load (~35-40%) but measured slower wall time on 4K XAVC-I.
- **Unsupported RAW formats**: Blackmagic RAW (`.braw`), ARRIRAW, Canon RAW, and ProRes RAW are not supported.

## Duplicates, Follow Bin, Saved Lists, and Reels

- **Duplicate Media Pool items**: When multiple selected items point to the same source file (`proxymity/duplicates.py`):
  - Identical audio mappings: one proxy is generated and linked to all copies.
  - Differing mappings where one item has the **standard** mapping (all embedded channels in camera order, unmuted, no linked audio): the standard item is rendered and linked to all copies.
  - Differing custom mappings with no standard item: tagged `Duplicate · audio differs` and refused before starting; untick all but one.
- **Follow bin**: Off by default. When off, the clip list stays frozen as loaded until **Refresh** is clicked; when on, refocusing the window refreshes from Resolve's current Media Pool selection.
- **Saved lists (`Lists...`)**: Store clip IDs/paths, ticked flags, routing, and settings in `saved-lists/`. Output folder is host-granted and not overwritten by a list. Removing a list moves it to `.removed/`.
- **Dailies Reel (`Make reel`)**:
  - Stream-copies proxy video (never re-encodes); aligns audio to Stereo or first 2/4/8/16 mono tracks, padding/rebuilding when part track counts differ.
  - Modes: **Proxies and reel** (reuses existing proxies, keeps new ones) or **Reel only** (keeps only the reel + `.csv` chapter/in-out table + CMX3600 `.edl`, cleaning temporary parts after verification).
  - MP4 reels use AAC audio and require H.264/HEVC video (ProRes in MP4 is refused).
  - Reels are review deliverables; Resolve does not link a concatenated reel back to individual camera originals.

## Resolve Linking and Playback Boundaries

- **Auto-link in Resolve** is **off** by default. Per-clip manual linking is available via right-click (`Link proxy in Resolve`).
- Safeguards before/after `MediaPoolItem.LinkProxyMedia`:
  1. Target project must match the run's project.
  2. Never runs while Resolve is rendering.
  3. Never overwrites a clip that already has a linked proxy.
  4. Verifies after linking that Resolve reports the expected proxy path and unchanged audio mapping; otherwise unlinks.
- **Resolve 21 Playback vs Deliver**: Playback uses linked proxies when enabled in Resolve's Playback menu, while Deliver defaults to original media unless **Use proxy media** is explicitly checked in Deliver render settings.
