# Credits, provenance and licences

Tags (`CRED-1` to `CRED-6`) are used in file headers and comments. Upstream licence texts are in `LICENSES.txt` and must travel with any redistribution. See also `NOTICE`.

## Tag register

### CRED-1: moollc, in-house
- Proxymity core: proxy generation, REDline decoding, audio routing, burn-ins, dailies.
- Editorial tools in `proxymity/editorial/`: `index` and `search` (local transcript cache with coverage line), `stringout` (selects timelines), `view` (stills and contact sheets), `audio` (loudness audit and plan).

### CRED-2: mhadifilms/dvr, MIT
- Origin: https://github.com/mhadifilms/dvr (reviewed at commit dcc592b). Copyright (c) 2026 M Hadi.
- What we took: the idea of non-blocking pre-flight rules (`lint`) and of serialising a timeline then diffing it (`diff`).
- `resolve_linter.py` and `resolve_diff.py` were written against the Resolve API with some structure in common with upstream. A line comparison found 14% (lint) and 6% (diff) identical lines, mostly boilerplate. The upstream MIT licence and copyright notice are kept in `LICENSES.txt`.

### CRED-3: wassermanproductions/unofficial-davinci-mcp, Apache-2.0
- Origin: https://github.com/wassermanproductions/unofficial-davinci-mcp (engines/music_cut.py, engines/beat_grid.py). Copyright 2026 Sam Wasserman.
- `resolve_music_cut.py` is a modified derivative (header lists changes). Tracked in this repository; excluded from release packages. Full upstream notice in `THIRD_PARTY/unofficial-davinci-mcp/` and `NOTICE` section 1.

### CRED-4: samuelgursky/davinci-resolve-mcp, MIT, ideas only
- Origin: https://github.com/samuelgursky/davinci-resolve-mcp (reviewed at commit d32c850). Copyright (c) 2025-2026 DaVinci Resolve MCP Contributors and Bradford Operations LLC.
- Ideas adopted, no code copied: a tool finds takes but cannot judge performance, and first assemblies should run generous because trimming is fast and recovering discarded material is slow.
- Prior art not used: a media-analysis store with SQLite FTS5 tables for transcripts, markers and clips. Our transcript cache is plain SQLite tables.

### CRED-5: nishanthsr7-eng/framewright, MIT, reviewed only
- Origin: https://github.com/nishanthsr7-eng/framewright (reviewed at commit 7a1c764). Copyright (c) 2026 Nishanth S.
- Nothing adopted.

### CRED-6: Blackmagic Design, DaVinci Resolve scripting API
- `Timeline.ExportFrame` (including `encodedString` output), `TimelineItem.AnalyzeAudioLevels`, `TimelineItem.SetFades` and `MediaPoolItem.GetTranscription` are Resolve SDK features documented in the 21.1 `Developer/Scripting` README, CHANGELOG and `.pyi`.

## File mapping (proxymity/editorial/)
| File | Tag |
|---|---|
| `resolve_lib.py`, `resolve_indexer.py`, `resolve_search.py`, `resolve_stringout.py`, `resolve_viewer.py`, `resolve_audio_auditor.py`, `cli.py` | CRED-1 (+ CRED-6 for SDK calls) |
| `resolve_linter.py`, `resolve_diff.py` | CRED-1 implementation, CRED-2 concept and partial structure |
| `resolve_music_cut.py` | CRED-3 modified derivative (dev-only; not in release zips) |

## Redistribution checklist
1. Ship `LICENSES.txt`, `NOTICE` and this file.
2. Keep the dvr MIT notice in `LICENSES.txt` for CRED-2.
