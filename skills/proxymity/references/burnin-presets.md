# Burn-In Presets and Resolve XML Import

Proxymity renders burn-ins directly in its own pipeline so previews, encoded proxies, and QA checks match pixel-for-pixel.

## Built-In Styles and Global Switch

- `burn_enabled` (boolean): master switch for the run. Turning it off disables all burn-in overlays without changing the selected preset.
- `burnin_style` (string): selects the active preset ID.
- Built-in styles (`proxymity/burnin_layout.py`):
  - `classic`: **Proxymity strip (classic)** (default bottom strip).
  - `dailies`: **Dailies: name, timecode, frame**.
  - `minimal`: **Minimal: name and timecode, bottom row**.
  - `resolve_like`: **Resolve look: timecode, name, frame along the bottom**.

## Custom Layout Editor Schema

User-created layouts (`origin: "created"`) and edited layouts use a normalized JSON schema (`burnin_create`, `burnin_update`):

```json
{
  "items": [
    {
      "field": "source_tc",
      "x": 0.021,
      "y": 0.889,
      "align": "left",
      "size": 0.046,
      "fg": [1, 1, 1],
      "bg": [0, 0, 0],
      "opacity": 0.5,
      "prefix": "TC ",
      "text": "",
      "font": "Open Sans"
    }
  ]
}
```

- `x`, `y`: normalized anchor coordinates (`0.0` to `1.0` of frame width/height; `y` is the top edge of the background box).
- `align`: `"left"`, `"center"`, or `"right"` (which edge of the box `x` anchors).
- `size`: font height as a fraction of frame height (minimum rendered floor `8` px).
- `fg`, `bg`: RGB arrays `[r, g, b]` in `0.0..1.0`.
- `opacity`: background box opacity (`0` = no box; text is always opaque).
- `prefix` and `text`: **maximum 200 characters each**. Exceeding 200 characters returns an error; text is never silently truncated.
- `font`: optional font family name (not a filesystem path).
- Empty `items: []` represents an intentionally blank layout.

### Supported Layout Fields

- Core fields: `clip_name`, `source_tc`, `source_frame`, `frame_rate`, `resolution`, `custom`
- Clip metadata fields (captured per clip in the job snapshot): `scene`, `take`, `shot`, `angle`, `camera`, `date_recorded`, `file_path`, `synced_audio_name`
- `synced_audio_name` is drawn only when exactly one linked recorder file is identifiable.
- Missing metadata draws nothing and records a single warning per clip.
- Imported `source_frame` starts at the source timecode frame; built-in presets retain their frame index behavior.

## Importing DaVinci Resolve Burn-In Presets

### From Resolve (`burnin_refresh` / `burnin_import_resolve`)
- Calls `GetBurnInPresetList` and `ExportBurnInPreset` on the Resolve application object without loading or modifying any Resolve preset.
- Presets whose exported XML has an empty item collection are excluded on refresh; direct import of an empty preset is refused.

### From an XML File (`burnin_import_file`)
- The page sends `burnin_import_file`. The native host intercepts it, opens an OS file chooser, reads at most **512 KiB (524,288 decoded bytes)**, and forwards a host-only `burnin_file` message (`name` + `xml_base64`) to the backend.
- Direct `burnin_import_file` without host interception is rejected (`"choose the file in the window"`). Canceling leaves state unchanged.
- The XML parser (`proxymity/burnin_resolve_parser.py`) rejects `DOCTYPE`/`ENTITY` declarations, null bytes, non-`FontRenderItemVec` roots, and files over 1 MiB or 128 items.

## Resolve Bitmask Field Codes

Verified against Resolve 21.2 single-field exports (`TYPE_TABLE` in `proxymity/burnin_resolve_parser.py`):

| Bitmask Code | Resolve Field | Proxymity Field | Notes |
|---|---|---|---|
| `1` | Record Timecode | Unsupported (omit) | No timeline context on source proxy |
| `2` | Record Frame Number | Unsupported (omit) | No timeline context on source proxy |
| `4` | Source Timecode | `source_tc` | Auto-recognised |
| `8` | Source Frame Number | `source_frame` | Auto-recognised |
| `32` | Source File Path | `file_path` | Auto-recognised |
| `128` | Custom Text | `custom` | Auto-recognised |
| `256` | Source Clip Name | `clip_name` | Auto-recognised |
| `2048` | Scene | `scene` | Auto-recognised |
| `4096` | Take | `take` | Auto-recognised |
| `8192` | Shot | `shot` | Auto-recognised |
| `16384` | Angle | `angle` | Auto-recognised |
| `65536` | Date Recorded | `date_recorded` | Auto-recognised |
| `262144` | Audio Timecode | Unsupported (omit) | Requires timeline/audio context |
| `524288` | Camera # | `camera` | Auto-recognised |
| `33554432` | Synced Audio File Name | `synced_audio_name` | Auto-recognised |
| `67108864` | Synced Audio Timecode | Unsupported (omit) | Requires timeline/audio context |

- **Manual mapping codes**: `2097152` and `4194304` (Feet+Frames variants) and `16`, `64`, `512`, `1024`, `32768`, `131072`, `1048576`, `8388608`, `16777216`, `134217728`, `268435456`, `536870912`, `1073741824`, `2147483648` remain unrecognised and require explicit user mapping or `omit` via `burnin_map`.
- Items with `IsFadeUp`, `IsFadeDown`, `Logo`, or `IsRenderTextPrefixed` are flagged `unsupported` and must be omitted.
- Right alignment, substituted fonts, and overlap-repositioned items are flagged `approximate` in diagnostics.

## Persistence, Diagnostics, and Editing Rules

- User presets are stored as versioned JSON (`<UUID>.json`, with ID `"user:<UUID>"`) in `Burn-in Presets/` inside the user data directory, preserving original Resolve XML (`sha256` + `xml_base64`), `mappings`, and `diagnostics`.
- Preset option status is `ready`, `needs_mapping`, or `unsupported`. A preset with unresolved or unsupported items cannot start a job until `unrecognised` items are mapped or omitted and `unsupported` items are explicitly set to `omit`.
- Imported presets become editable in Proxymity's editor only after all items are mapped or omitted; subsequent edits keep the original XML and warn that the layout was edited (remapping requires a fresh import).
- Removing a user preset (`burnin_remove`) moves it to the preset archive without deleting files.
