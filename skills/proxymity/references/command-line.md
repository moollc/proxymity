# Command-Line Interface

Run Proxymity CLI tools with an interpreter that has Proxymity's dependencies (Pillow, NumPy) and `proxymity` on `PYTHONPATH`:

```bash
python -m proxymity <command> [options]
```

## Core Proxy Pipeline Subcommands

| Command | Purpose | Required / Key Options |
|---|---|---|
| `inventory` | Read-only `ffprobe` media inventory. | `--inputs <json>` (`items[]` and optional `output_root`), `[--out <path>]` |
| `plan` | Deterministic audio mapping plan for one clip. | `--inventory <path> --clip-id <id> --inputs <path> [--context source_media_pool\|selected_timeline_override] [--out <path>]` |
| `dry-run` | Config-derived job preview; never encodes. | `--inventory <path> --audio-plan <path> --config <path> --clip-id <id> [--out <path>]` |
| `fixture` | Build a small labelled synthetic mapping fixture. | `--out-dir <dir>` |
| `pilot` | Run 3 synthetic encode/QA/publish jobs. | `--out-dir <dir>` |
| `resume` | Resume a saved synthetic pilot after fingerprint/hash checks. | `--run-dir <dir>` |
| `encode` | Encode and QA one lab job spec. | `--spec <json> --run-dir <dir>` |
| `link` | Placeholder (`--project-id`, `--clip-ids`, `--manifest`, `--rollback`). | Refuses as unimplemented in standalone CLI; linking runs through the production app. |

## Editorial Suite Subcommands

All editorial commands require DaVinci Resolve Studio running with external scripting enabled:

```bash
python -m proxymity editorial <subcommand> [options]
```

### `index`
Update the native Resolve transcript search cache:
```bash
python -m proxymity editorial index [--force] [--coverage]
```
- `--force`: re-index every clip.
- `--coverage`: report transcript coverage of the existing index without indexing.

### `search`
Phrase search across indexed Resolve transcripts:
```bash
python -m proxymity editorial search "<words in order>" [--json] [--all-media] [--ext r3d mxf mov mp4]
```
- `--all-media`: include audio-only files (recorder WAVs).
- `--ext`: filter by file extension.

### `stringout`
Build a selects timeline from a dialogue phrase:
```bash
python -m proxymity editorial stringout "<query>" --timeline "<new-name>" [--mic-track N] [--speaker NAME] [--bin "A/B"] [--ext ...] [--pre-handle SEC] [--post-handle SEC] [--gap SEC] [--dry-run] [--ok-to-switch]
```
- `--timeline` must be a new timeline name (never overwrites an existing timeline).
- Run `--dry-run` first to verify matched ranges.

### `view`
Export timeline stills or contact sheets via `Timeline.ExportFrame` without changing the active page or playhead:
```bash
python -m proxymity editorial view --timeline "<name>" --frame 120 [--out /path/to/still.png] [--maxdim 960]
python -m proxymity editorial view --timeline "<name>" --frames 0 100 200 --contact-sheet [--out /path/to/sheet.png]
python -m proxymity editorial view --timeline "<name>" --contact-sheet
```
- Requires Pillow (`PIL`).

### `audio` (alias: `level`)
Audit or level clip loudness on the currently open timeline:
```bash
python -m proxymity editorial audio --timeline "<open-timeline>" [--tracks 1 2] [--target-lufs -16] [--max-peak -1.5] [--apply]
```
- Without `--apply`: read-only audit.
- `--apply` requires `--tracks` and `--target-lufs`, and reads back applied gains.

### `lint` (alias: `linter`)
Pre-flight validation for Resolve projects and timelines (offline media, V1 gaps, frame rate, tracks):
```bash
python -m proxymity editorial lint [--timeline "<name>"] [--all] [--json]
```

### `diff`
Structural diff of two timelines or a timeline against a saved JSON snapshot:
```bash
python -m proxymity editorial diff --left "<tl1>" --right "<tl2>" [--json]
python -m proxymity editorial diff --save-snapshot /path/to/snap.json [--timeline "<name>"]
python -m proxymity editorial diff --snapshot /path/to/snap.json [--timeline "<name>"] [--json]
```

### `audition`
- Not included in the standalone release bundle if `scipy` is absent (`'audition' is not part of this release (it needs scipy)`).

## Environment Variables

- `PROXYMITY_ROOT`: override Proxymity project/data root.
- `RESOLVE_TOOL_CACHE`: transcript cache directory (default `~/.proxymity/cache`).
- `PROXYMITY_REDLINE`: explicit path to `REDline` binary.
- `PROXYMITY_BURNIN_FONT`: override burn-in font path.
- `PROXYMITY_PYTHON`: override runner Python executable.
- `PROXYMITY_RESOLVE_MODULES` / `RESOLVE_SCRIPT_API` / `RESOLVE_SCRIPT_LIB`: Resolve Scripting API overrides.
- `SPEAK=0`: silence completion voice alerts in scripts/tests.
