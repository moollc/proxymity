# Architecture and Security Boundaries

Proxymity separates UI rendering, OS file grants, Resolve communication, and media encoding across isolated processes.

## Process Model

1. **Native Host** (`native-host/ProxymityHost.m` on macOS using `WKWebView`; `Proxymity.exe` on Windows using WebView2):
   - Owns the single visible window, OS folder/file choosers, and the `proxymedia://` custom URL scheme (serves finished proxy files only).
   - Enforces the page Content Security Policy: `default-src 'none'; img-src data:; media-src proxymedia://*; style-src 'unsafe-inline'; script-src 'unsafe-inline'`.
2. **Page** (`native/Proxymity-page.html`):
   - Single-file UI inside the web view. Never receives raw filesystem paths or arbitrary host commands; communicates solely via structured JSON bridge actions.
3. **Supervisor** (`native/supervisor.py`):
   - Keeps the backend alive and shuts it down cleanly when the window closes.
4. **Backend** (`native/backend_prod.py`):
   - Runs under the configured Python environment with Resolve scripting access.
   - Serves clip snapshots, preview frames, audio waveforms/blocks, burn-in preset management, and console ring polling (`console_events.py`, capped at `2000` events, scrubbing home directories and sensitive path keys).
   - Exposes `state.job.summary` (`status`, `qa_verdict`, `made`, `failed`) for finished runs once the report is readable and no worker is busy.
5. **Guard and Worker** (`native/guard_prod.py`, `proxymity/production_worker.py`):
   - Guard launches the worker and verifies source file integrity.
   - Worker encodes one clip at a time via `proxymity/encode.py`, runs `proxymity/qa.py`, publishes via `publish_no_replace`, and optionally builds a dailies reel (`proxymity/reel.py`).

## Host-Mediated File Import Boundary

- When the page dispatches `{"action": "burnin_import_file", "payload": {}}`, the native host intercepts it before it reaches Python, displays an OS file dialog, reads at most **512 KiB (524,288 decoded bytes)**, and sends a host-only envelope:
  `{"kind": "burnin_file", "payload": {"name": "preset.xml", "xml_base64": "..."}}`
- `kind` is rejected on the page bridge, and an un-intercepted `burnin_import_file` is refused by the backend.

## Multi-Channel Audio Playback

- WebKit/WebView `<video>` elements play only one audio track at a time.
- Proxymity mutes the `<video>` element and uses a Web Audio mixer (`AU`) fed by 4-second 16 kHz 16-bit PCM blocks from the backend's `audio` action (using the exact active routing and linked-recording offsets).
- Rendered view slaves Web Audio to the video clock; Source view steps video frames to follow the sound clock.

## On-Disk Persistence Locations

- **User data directory** (`osdeps.user_data_dir()`):
  - macOS: `~/Library/Application Support/Proxymity`
  - Windows: `%APPDATA%\Proxymity`
- **Burn-in presets**: `<user_data_dir>/Burn-in Presets/<UUID>.json` (preset ID `"user:<UUID>"`; removed presets move to archive).
- **Default output folder** (`osdeps.default_output_dir()`): `~/Movies` on macOS, `%USERPROFILE%\Videos` on Windows.
- **Run artifacts**: `runs/production/<date>-<id>/` holding `request.json`, `progress.json`, `worker.json`, and per-clip `manifest.json`.
- **Saved lists**: `saved-lists/<slug>-<hash>.json` beside settings (removed lists move to `.removed/`).
- **Partial & unfinished files**: hidden `.<stem>.<run_id>.partial.mov` in the output folder during encode; stale partials moved to `.Proxymity-unfinished/` on retry.
- **Editorial transcript cache**: `~/.proxymity/cache` (override with `RESOLVE_TOOL_CACHE`).
