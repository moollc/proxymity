# Proposal: verified HEVC archive mode

Status: draft for implementation. Evidence captured on an Intel Mac on 19 December 2026. The proposal records completed experiments, a completed long-form archive validation, and the acceptance criteria for a production implementation. The remaining production batches were still running at the time of writing. Client names, source filenames and private disk paths have been omitted because this repository is public.

## Goal and relationship to the existing utility

Add a dedicated Archive mode that creates compact, source-resolution, verified HEVC access copies from a project or camera folder. Keep original camera media and project assets intact in their verified archive location. Archive outputs should be suitable for future viewing, retrieval and potential editorial reuse while taking substantially less space than the source originals.

The existing proxy generator creates editorial files with H.264 All-I, ProRes 422 Proxy/LT or DNxHR LB, optional burn-in, size reduction, mapped/rebuilt mono PCM tracks and optional Resolve proxy linking. The archive workflow has different defaults and validation. Retain the existing proxy workflow, formats, settings, manifests and linking behavior. Archive mode preserves original audio packets where the container supports it, disables overlays, preserves source resolution and timestamps, and never links output as Resolve proxy media automatically.

Use the existing host-selected file/folder grants, supervisor, worker, preflight, progress reporting, QA, no-replace publishing and run persistence where appropriate. An archive should be runnable from a drive or project without importing thousands of files into Resolve. Provide an explicit folder/file selection and support using the current Media Pool selection when useful. Use a structured CLI/API with the same implementation as the GUI for unattended jobs.

## Production evidence

### Environment and workflow

- Intel x86_64 Mac, macOS 15.6, FFmpeg 7.1.1 with VideoToolbox and libx265 built in.
- Three separate physical drives: a fast editor SSD, a 20 TB primary archive HDD and a secondary archive HDD. Original copies were verified before initiating any lossy archive encode. Cached full-content hashes were reused only when source identity, path, size and live modification metadata still agreed.
- The duplicate review of the SSD established 4,623 files and 1.573 TB of matching originals on the two archive drives. Reused full digests eliminated large unnecessary rereads. Missing or unmatched production assets were copied in a separate verified supplemental-backup job. The source tree was preserved, and incomplete or unreadable backup paths were reported.
- The archive job and the supplemental original backup use separate destination devices. The archive reads an already-verified source SSD and writes the secondary HDD, while the original backup uses the primary HDD. This avoids simultaneous long reads and writes against one spinning disk. The original backup is an independent dependency for any subsequent clearance.

These observations came from operational jobs with concurrent workloads. Actual parallel throughput varies by source bus, encoder, disk and codec. Controlled benchmarks will be needed for comparative speed claims.

### Prior 4K encoding study

The earlier offline comparison used two verified UHD ProRes 422 HQ masters (3840 × 2160, 23.976 fps, approximately 709–711 Mb/s source video), software libx265 medium, limited-range BT.709, HEVC Main 10, yuv420p10le, copied stereo 24-bit PCM, and matched source timecodes. The software prototype used ABR/VBV and short closed GOPs with scene cuts disabled. Tests measured every decoded frame for SSIM, PSNR and VMAF after converting the reference to the same 10-bit 4:2:0 grid. Native-pixel crops inspected skin, highlights, grain, edges and graphics. A Resolve Intel hardware All-I attempt failed at 16% with a 40-byte incomplete MOV. An FFmpeg-based implementation is viable, with a real encoder probe and clean fallback when the hardware path fails.

| UHD candidate | Measured video bitrate, Mb/s (two clips) | VMAF mean (two clips) | SSIM mean (two clips) | Projected shoot size with audio |
| --- | --- | --- | --- | --- |
| All-I 35 Mb/s | 34.96, 36.00 | 98.30, 99.50 | 0.9129, 0.9867 | 30.84 GB |
| GOP 6, 25 Mb/s | 25.46, 24.59 | 97.69, 98.76 | 0.9019, 0.9851 | 22.47 GB |
| GOP 12, 25 Mb/s | 24.89, 25.27 | 98.38, 98.78 | 0.9186, 0.9850 | 22.39 GB |
| GOP 12, 32 Mb/s | 31.86, 32.39 | 98.94, 99.31 | 0.9268, 0.9864 | 28.15 GB |

The source reference projection was about 583 GB for 1 h 49 min. This establishes 25 Mb/s as a useful UHD starting point, with exact frame/timecode/audio retention in the test. GOP length is the number of frames between keyframes. Bitrate is measured in megabits per second. The archival use case can use a longer GOP for efficient viewing and storage. Short GOP remains an option for editing responsiveness. The two reference clips provide quality measurements for their tested content. Real NLE playback and additional scenes require independent validation.

### Hardware archive tests on mixed camera media

FFmpeg's native VideoToolbox HEVC encoder succeeded on the same Intel Mac. The current camera samples used 25 Mb/s target bitrate, native resolution/frame rate, an 8-bit Main profile for an 8-bit AVC source and Main 10 for an existing 10-bit HEVC source. The samples used a 60-frame maximum GOP and no burn-in.

| Input / excerpt | Output | Actual file bytes | SSIM mean against source |
| --- | --- | ---: | ---: |
| UHD 29.97p AVC 8-bit camera, 8 s | UHD Main, 29.97p | 25,219,636 | 0.988434 |
| UHD 59.94p HEVC 10-bit camera, 8 s | UHD Main 10, 59.94p | 28,277,705 | 0.994511 |

These were short picture-only encodes. Their metrics used aligned excerpt timestamps and matching chroma grids, with no downscale. Record source/video metadata and actual packet/frame alignment in the automated comparison. Project-wide quality requires more representative validation than these short excerpt averages. Long-form audio retention is separately demonstrated below.

### Interlaced/segmented-frame long-form experiment

The live concert recordings were two 1920 × 1080 ProRes 4:2:2 10-bit files with 29.97 fps, a top-field-first container flag, embedded stereo 48 kHz 24-bit PCM, 6 h 18 min total duration and 136,122,325,200 original bytes. Field detection on three 6-second samples showed:

| Position | Multi-frame TFF / BFF / progressive / undetermined |
| --- | --- |
| Early | 0 / 0 / 180 / 1 |
| Middle | 0 / 0 / 181 / 0 |
| Near tail | 77 / 0 / 104 / 0 |

This mixed recording demonstrates the need to combine the container field-order flag with multi-position picture analysis. A mixed recording needs a deliberate treatment. For this access archive the operator chose top-field-first full-field-rate deinterlacing with `bwdif=mode=send_field:parity=tff:deint=all`, producing 59.94p, without discarding the original interlaced recordings. Test the actual source class and explicitly record the conversion. For verified progressive segmented-frame material, use an appropriate progressive treatment and preserve the source cadence. Offer a preview and a review hold for uncertain or unsupported cases.

A 12-second field-rate test near the tail compared 24 Mb/s and 12 Mb/s VideoToolbox Main 10 encodes, using the deinterlaced reference on the same 10-bit 4:2:0 sample grid:

| Video target | Output bytes incl. PCM | File duration | Output video frames | SSIM mean |
| --- | ---: | ---: | ---: | ---: |
| 24 Mb/s | 37,942,252 | 12.011317 s | 719 | 0.971599 |
| 12 Mb/s | 21,533,212 | 12.011317 s | 719 | 0.959603 |

A trim boundary can omit a field at the exact extraction boundary. Full-recording verification must use the actual source frame count. An initial progressive 20 Mb/s test on a different excerpt produced SSIM 0.958216 and successful hardware output. The multi-position field check subsequently established why the full archive needed a different cadence. The operator selected the roughly 25 Mb/s archive setting after comparing these options. It is compressed HEVC with original PCM audio and full-size originals separately retained.

**Completed long-form validation:** the shorter recording (23 min 4.216167 s, 8,255,962,076 original bytes, 41,485 source frames) was encoded with hardware HEVC Main 10 at 24 Mb/s video, 59.94p and original copied audio. It produced **4,543,705,594 bytes**, a 44.96% reduction, measured total bitrate 26.26 Mb/s. The output had exactly **82,970** video frames (twice the source count), matching source duration within the frame tolerance, matching original PCM audio track parameters and exactly matching whole-stream SHA-256 audio payload hash. The beginning, middle and tail decoded successfully. The full archive file was then sealed with SHA-256 before publication. The longer 5 h 55 min file was started only after this recording passed. The projected combined size of both recordings is approximately 74 GB. Their final total depends on terminal verification of the second recording.

The command structure used for the long-form case was:

```sh
ffmpeg -hide_banner -nostdin -i "$source" \
  -map 0:v:0 -map 0:a:0 \
  -vf 'bwdif=mode=send_field:parity=tff:deint=all,format=p010le' \
  -c:v hevc_videotoolbox -profile:v main10 \
  -b:v 24M -maxrate 36M -bufsize 48M -g 120 -tag:v hvc1 \
  -c:a copy -map_metadata 0 -map_chapters 0 \
  -color_primaries bt709 -color_trc bt709 -colorspace bt709 \
  -fps_mode passthrough -n "$partial_mov" \
  -map 0:a:0 -c:a copy -f hash -hash sha256 -n "$source_audio_hash"
```

The command is specific to the tested BT.709 interlaced source. Build the color, field order, stream selection and frame-rate arguments from each clip’s probed media. A second output computes the original audio hash during the same demux/encode pass, avoiding a separate full source read. For several audio streams, use a mapped `streamhash` output and compare each stream. For remux formats with differently chunked compressed audio, use a documented decoded-audio comparison when packet payload hashes cannot legitimately match. The original audio codec and channel layout should remain intact wherever the archive container permits.

### Project-scale estimate

One closed UHD production had 967 camera clips (AVC and HEVC, 8- and 10-bit, 29.97/59.94 fps and one vertical clip), 771.96 GB source bytes and 16.76 hours of footage. All camera originals were verified on the primary archive drive. An additional scan located project assets and graphics needing a separate verified original backup. The camera archive projection at 25 Mb/s plus source audio was approximately 212 GB. The larger set of footage including graphics/exports had 1,049 readable video files and 17.71 hours. Existing high-bitrate HEVC clips were above the 25 Mb/s target. Retaining them bit-for-bit would increase the secondary archive estimate. Offer the operator a choice between preserving already-HEVC files and intentional re-encoding after original verification.

The 25 Mb/s camera archive was projected within measured secondary-disk capacity after accounting for the long concert archive, audio, allocation rounding and headroom. A 32 Mb/s encode plus keeping all existing HEVC originals would exceed available space. The software must calculate the plan using actual stream durations and settings, report expected and conservative upper sizes, and recheck the space budget while running. Projects with unverified originals or ongoing edit dependencies should remain available for editing. Store explicit project status alongside duplicate evidence.

## Proposed Archive mode

### Planning and settings

1. Select source folders, camera clips or a Resolve selection. Choose a separate destination and optionally select a verified original-media location/report. Inventory open/read errors explicitly. Preserve relative folder structures with an optionally named project/card root. Include a collision-safe suffix while retaining the unmodified basename/timecode in the manifest.
2. Present media details, total footage duration, original bytes, expected output bytes, confidence and progress of backup verification, existing outputs and conflicts. Show separate output decisions for camera footage, proxy/cache files, project assets, audio-only assets and already-HEVC files. Respect explicit exclusions and require an intentional policy for graphics with alpha or other non-camera deliverables. Provide a manifest of skipped/unsupported files and where originals are retained.
3. The default Archive preset uses full source resolution, source frame rate and source audio with burn-in disabled. Use HEVC Main for eligible 8-bit input or Main 10 for eligible 10-bit input in a MOV with the `hvc1` tag for compatibility. Expose 25 Mb/s as a named, editable UHD target (separate HD and higher-frame-rate targets) with rate/quality and GOP controls. Offer a longer GOP for efficient viewing and an optional short GOP mode where editing responsiveness is desired. Display the nominal video bitrate, audio overhead, actual total bitrate and output size separately.
4. Expose field handling as preserve progressive cadence, verified full-field-rate deinterlace, or review unsupported/uncertain source. Analyze multiple source positions for interlace flags and actual field behavior. Report any intentional frame-rate or chroma change. Keep original metadata and source content even where the access copy requires a conversion.
5. Preserve source aspect ratio, dimensions including portrait footage, color range, primaries, transfer, matrix, HDR metadata and timecode as appropriate for the supported output. No automatic Rec.709 conversion or tone map on unrelated sources. Preserve existing timecode/drop-frame behavior and record absent source timecode explicitly. Support VFR only after verifying timestamp preservation. Clearly flag unhandled alpha, RAW, HDR, high chroma, special audio formats or unsupported timecode and hold publication for review.
6. Probe the actual encoder with representative arguments and a real small encode. macOS VideoToolbox HEVC is the demonstrated hardware path. Add platform-appropriate hardware probes on Windows, software libx265 fallback and a documented choice of hardware/quality. Fail transparently if the selected codec/profile cannot preserve the requested properties. Do not promise hardware availability solely because an encoder is listed. The previous Resolve hardware failure and subsequent FFmpeg hardware success make this especially important.
7. Record a stable source/destination volume identity, source relative path, byte length, high-resolution mtime and trusted digest. Reuse compatible existing checksums/MHL evidence only when the recorded identity and current metadata match. Do not claim an existing lossy output is a duplicate of its original. If original backup verification is requested, demonstrate it using compatible full digests and hold uncertain paths for review.

### Execution, capacity and recovery

- Stream from the selected verified original (SSD when available) and write to a separate physical destination. Avoid parallel work on the same spinning drive. Coordinate with other I/O jobs and expose down-throttling/pausing based on measured actual contention. Hardware decode/encode combinations require benchmark results before default selection because a hardware decoder can be slower even when CPU utilization is lower.
- Keep the source-tree plan in a durable manifest or structured request. Large selections must avoid per-file shell-argument expansion and preserve literal Unicode, spaces, semicolons and glob metacharacters. Original-media backups used bounded batches and their own verified manifests to prevent command-size failures and confirm every selected path.
- Schedule a useful short clip first where possible, preserving source layout regardless of execution order. The completed 23-minute recording demonstrated a full end-to-end quality and integrity check before committing to the 6-hour recording. Report the queue with per-clip and whole-job progress (frames, elapsed, ETA, bytes, encoder and destination). Use completion notifications for dependent jobs and user-visible state changes within the existing progress infrastructure.
- Use `ffmpeg -progress` structured updates for progress. Emit separate states for scanning, planning, encoding, audio verification, structural verification, sample/frame checks, full output hashing, publishing and failure. Report encoder errors with relevant stderr and require actual QA before declaring a file successful.
- Restrict all writes to approved destination/run state. Preserve sources, audio mappings, previous outputs and Resolve project state. Publish completed files with the current `publish_no_replace` mechanism, including the exFAT/NTFS/APFS behavior. Hidden partial files are not valid archives. Recheck volume identity, free space and source integrity before/after the operation and refuse mismatches. Leave a recoverable partial/receipt on cancellation or device failure and preserve previously published files.
- Persist an archive-specific run plan and per-file receipts. Retry failed files independently. Resume across process restarts, drive reconnects and canceled batches using source/destination identities and completed SHA-256 receipts. Revalidate existing outputs against the manifest (full digest when required). Use per-clip resume with safe re-encoding of unfinished clips and preservation of previously completed clips. In-file resume needs a segmented, frame-exact scheme with independent proof.
- Support capacity planning for long recordings and thousands of small clips, including exFAT allocation, sample/verification reads, log/manifest storage and any temporary staging. Reserve a configurable headroom and stop safely before writing into exhausted space. Allow explicit verified staging/copy to the final archive volume when local capacity requires it. A user-eject request must identify readers/writers, safely stop or finish dependent operations, then release the volume.

### Output QA and receipts

Reuse the existing source/encoder QA and publication checks, with archive-specific semantics:

- Verify HEVC codec/profile, measured bitrate, actual dimensions and aspect ratio, expected pixel format/color metadata and timecode. For progressive constant-frame-rate source require exact source/output video frame counts. For selected full-field-rate deinterlace require twice the source frame count and choose the corresponding rational output rate. Preserve overall duration and audio alignment within the defined timestamp/frame tolerance. Derive counts from trustworthy container metadata, falling back to counting decoded frames when inconsistent or absent. For VFR, compare and preserve the actual ordered timestamps.
- Map all required source audio streams and preserve codec, channels, channel layout, sample rate, sample count, start time and duration. Use packet-stream hash proof for stream-copy audio, with an appropriate decoded-audio hash when container packetization changes. Generate source audio digests as a second output of the same source read. A separately generated verification hash from the finished file must equal the original. This avoids the current proxy default's 16-bit conversion, mono splitting and linked-recorder routing. A deliberate audio conversion/remapping requires a separate selected policy and verification.
- Sample decode and compare the original and archive at source-relative head/mid/tail plus high-motion/hard scenes. Verify exact corresponding frame/field ordinal, color/chroma conversion used for comparison, expected overlay absence and representative visual fidelity. Calculate SSIM/PSNR and optional VMAF with the reference transformed onto the same grid. Report averages and per-frame minima and identify the portions sampled. Make native-pixel comparison/contact sheets available without reducing the display to thumbnails alone. For a full-decode validation option, decode every output frame and report it explicitly. Support head/middle/tail checks and streamed frame counts for multi-hour clips above the existing proxy burn-in QA cutoff of 300,000 frames. The longer concert output alone is expected to exceed 1.27 million frames. Avoid retaining per-frame video data in memory.
- Hash the entire finished archive with SHA-256, record actual bytes, source digest/identity and verified original location, normalized relative destination path, settings, stream proofs, QA details, exceptions and completion timestamp. Write an MHL and machine-readable per-file receipt plus a human-readable summary. Keep source MHL provenance separate from archive-output MHL because lossy outputs have their own file checksums. Source and output paths must resolve relative to the correct manifest when moved. Never overwrite or remove an original.
- Export status/evidence for DitCopy and Wrangler/media catalog integration using a stable manifest contract. A successful archive makes the output eligible for downstream review. Actual deletion, quarantine or clearance is an independent explicitly authorized workflow outside Proxymity. A failed/partial job must not approve downstream clearance.

## Development and acceptance plan

1. **Independent mode and CLI contract.** Add a dedicated archive settings and run type with validated input/output grants, manifest schema and source fingerprint strategy. Use a dry-run planner, format/profile/bitrate validation and actual encoder capability probe. Ensure existing H.264/ProRes/DNxHR proxy profiles, burn-in, linked audio, reels and auto-link controls retain existing behavior. Reuse process supervision and no-replace publishing, without imposing archive defaults on proxies.
2. **Media correctness fixtures.** Use reproducible generated fixtures: 8-bit AVC progressive, 10-bit HEVC progressive, 4K UHD and portrait, 29.97/59.94 rational rates, TFF and BFF interlace, mixed/PSF source, distinct mono and stereo/8-channel 24-bit PCM tones, AAC, multiple audio streams, known timecode including drop-frame, missing timecode, nonzero starts, BT.709 and relevant HDR/BT.2020 metadata. Verify exact expected counts, stream attributes, channel audio proof, output duration and no burn-in. Add explicit refusal coverage for unsupported media and color/alpha conversion.
3. **Filesystem and resilience.** Cover nested duplicate filenames, Unicode, spaces, exFAT allocation, unmounted or replaced source/destination, insufficient space, unreadable folders, source mutation, existing file conflicts, partial output or truncated MOV, a failing hardware probe and software fallback, cancellation at encode/verify/publication, restart and retry of a partially completed batch, stale manifest, stale cached hash, and safe resume with no replacement of completed files. Verify no source changes. Use current app API/host security boundaries and enforce the same invariants through native and CLI entry points.
4. **Performance and quality A/B.** Measure wall time, real output size, CPU load, hardware encoder/decoder mode and source/destination throughput across representative Mac and Windows fixtures. Compare software and available hardware encoders at the same measured bitrate, 8/10-bit output, alternate GOP choices and source-resolution output. Use the metrics and native crop evidence described above and target at least baseline quality for comparable samples. Document differences when hardware settings cannot match software. Test same-disk versus separate-disk scheduling, cached-digest reuse versus reread, and same-pass source-audio hashing. Do not claim gains from tasks with different inputs or verification scope.
5. **Operational validation.** Reproduce the 23-minute mixed-interlaced result with representative non-private media, including 2× field-rate frame count, full PCM hash and complete SHA-256 receipt. Validate at least one multi-hour file and a realistic batch of many camera clips. Report the actual results, failure/recovery cases, observed throughput and capacity accuracy. Test a real native window and API/CLI run on both platform paths where hardware exists. Confirm destination output can be viewed in a target NLE/QuickTime without proxy linking. Sample evidence does not substitute for terminal job receipts.
6. **Regression and documentation.** Run the repository's existing lint, unit/integration tests, smoke tests and platform release checks. Extend the automated UI regression to ensure Archive mode remains discoverable, source selection, encoder/profile controls, settings, capacity estimates, verification progress, file outcomes, cancellation and resume work. Preserve all existing proxy workflows. Update the Proxymity skill, user docs and release notes once implemented, with example 25 Mb/s archive recipes, source-specific field handling, supported codec/container limits and measurable QA criteria.

## Open implementation details

- Choose the default HD target, UHD target and optional quality/bitrate presets from further representative tests using the demonstrated 25 Mb/s profile as the reference.
- Evaluate whether archival long-GOP encoding and an edit-oriented short-GOP option need different hardware controls and test how each decodes in Resolve. Preserve existing short-GOP experimental results for comparison.
- Clarify HDR metadata and non-4:2:0 source support per host/encoder. For unsupported high-chroma content retain the original and expose a deliberate conversion choice.
- Assess safe in-file resumability for multi-hour recordings as a separate feature. A conservative first release resumes per clip, retaining completed files and re-encoding unfinished files without loss of originals.
- Provide source-class-specific quality/size projections and a completed-job API/event contract. An archive must only become eligible for downstream clearance when every requested output and its required original backup have a verified receipt.
