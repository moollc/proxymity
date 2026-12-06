"""Settings and named profile management for DaVinci Resolve Proxymity."""
from __future__ import annotations
import json
import os
import uuid
from pathlib import Path
from typing import Any
from .common import StageError
from .formats import DEFAULT_FORMAT, DEFAULT_PRORES_ENCODER, validate_format, validate_prores_encoder
from .burnin_layout import CLASSIC as DEFAULT_BURNIN_STYLE, validate_style_reference as validate_style
from .luts import validate_lut_id
from . import osdeps

DEFAULT_SETTINGS: dict[str, Any] = {
    'output': str(osdeps.default_output_dir()),
    'b24': 7777,
    'b60': 9999,
    'size': 'Quarter',
    'burn_enabled': True,
    'burnname': True,
    'burntc': True,
    'burn_frame': True,
    'burn_rate': True,
    'burn_res': False,
    'burn_custom': '',
    'verify_full_hash': False,
    'active_profile': 'Default (Quarter 7777/9999)',
    'format': DEFAULT_FORMAT,
    'prores_encoder': DEFAULT_PRORES_ENCODER,   # ProRes formats only: 'ffmpeg' (prores_ks, the default) or 'apple' (Apple's own encoder via VideoToolbox, when this Mac has it)
    'lut_id': '',
    'replicate': False,        # put proxies in a copy of the source folder names below the output folder
    'replicate_levels': 1,     # how many source folders (0-8); 0 means straight into the output folder
    'burnin_style': DEFAULT_BURNIN_STYLE,   # which burn-in layout is drawn (classic strip, dailies, ...)
    'hw_decode': False,        # opt-in: decode on the Mac's media engine when proven identical to the CPU decoder. Measured: identical output, ~35-40% less CPU, but NOT faster in wall time on a 4K XAVC-I clip (7 Nov 2026), so off by default
    'decode_quiet': True,      # RED: True (default) = REDline when installed, else frame by frame; Resolve's timeline and render queue untouched; False = opt-in Resolve render queue (faster, but switches the user's current timeline while it runs)
}

BUILTIN_PROFILES: dict[str, dict[str, Any]] = {
    'Default (Quarter 7777/9999)': {
        'b24': 7777,
        'b60': 9999,
        'size': 'Quarter',
        'burnname': True,
        'burntc': True,
    },
    'Half-Res Dailies': {
        'b24': 7777,
        'b60': 9999,
        'size': 'Half',
        'burnname': True,
        'burntc': True,
    },
    'Fullsize Review': {
        'b24': 15000,
        'b60': 20000,
        'size': 'Full',
        'burnname': True,
        'burntc': True,
    },
    'Clean Review (No Burn)': {
        'b24': 7777,
        'b60': 9999,
        'size': 'Quarter',
        'burnname': False,
        'burntc': False,
    },
}

def default_settings_path() -> Path:
    workflow_root = Path(__file__).resolve().parents[1]
    return workflow_root / 'runs' / 'production' / 'settings.json'

def default_profiles_path() -> Path:
    workflow_root = Path(__file__).resolve().parents[1]
    return workflow_root / 'runs' / 'production' / 'profiles.json'

def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.next")
    with temp.open('w', encoding='utf-8') as stream:
        stream.write(text)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, path)

def validate_bitrate(value: Any, label: str = 'Video') -> int:
    try:
        cleaned = str(value).strip()
        num = int(float(cleaned))
    except (ValueError, TypeError):
        raise StageError(f"{label} bitrate must be a whole number in kbps.")
    if not (100 <= num <= 200000):
        raise StageError(f"{label} bitrate must be between 100 and 200000 kbps.")
    return num

def validate_scale(value: Any) -> tuple[int, str]:
    cleaned = str(value).strip().lower()
    mapping = {
        'quarter': (4, 'Quarter'),
        'half': (2, 'Half'),
        'full': (1, 'Full'),
        '4': (4, 'Quarter'),
        '2': (2, 'Half'),
        '1': (1, 'Full'),
        '1/4': (4, 'Quarter'),
        '1/2': (2, 'Half'),
        '1/1': (1, 'Full'),
        'quarter (1/4)': (4, 'Quarter'),
        'half (1/2)': (2, 'Half'),
        'full (1/1)': (1, 'Full'),
    }
    if cleaned in mapping:
        return mapping[cleaned]
    raise StageError('Size must be Quarter, Half or Full.')

def validate_levels(value: Any) -> int:
    """Folder levels to replicate: a whole number 0-8 (numeric text accepted)."""
    if isinstance(value, bool):
        raise StageError('Folder levels must be a whole number from 0 to 8.')
    try:
        n = int(str(value).strip()) if not isinstance(value, int) else value
    except ValueError:
        raise StageError('Folder levels must be a whole number from 0 to 8.')
    if not 0 <= n <= 8:
        raise StageError('Folder levels must be a whole number from 0 to 8.')
    return n

def validate_burn_custom(value: Any) -> str:
    if type(value) is not str:
        raise StageError('Custom burn-in text must be text.')
    if any(ord(ch) < 32 or 0x7F <= ord(ch) <= 0x9F for ch in value):
        raise StageError('Custom burn-in text cannot contain control characters.')
    cleaned = value.strip(' ')
    if len(cleaned) > 60:
        raise StageError('Custom burn-in text must be at most 60 characters.')
    return cleaned


def migrate_burnin_keys(raw: dict[str, Any]) -> dict[str, Any]:
    """Derive new burn-in keys from legacy burnname/burntc when migrating older settings/profiles/lists."""
    is_legacy = isinstance(raw, dict) and ('burnname' in raw or 'burntc' in raw)
    burnname = bool(raw.get('burnname', DEFAULT_SETTINGS['burnname'])) if is_legacy else DEFAULT_SETTINGS['burnname']
    burntc = bool(raw.get('burntc', DEFAULT_SETTINGS['burntc'])) if is_legacy else DEFAULT_SETTINGS['burntc']
    return {
        'burn_frame': bool(raw['burn_frame']) if 'burn_frame' in raw else (burntc if is_legacy else DEFAULT_SETTINGS['burn_frame']),
        'burn_rate': bool(raw['burn_rate']) if 'burn_rate' in raw else ((burnname or burntc) if is_legacy else DEFAULT_SETTINGS['burn_rate']),
        'burn_res': bool(raw['burn_res']) if 'burn_res' in raw else DEFAULT_SETTINGS['burn_res'],
        'burn_custom': raw['burn_custom'] if 'burn_custom' in raw else DEFAULT_SETTINGS['burn_custom'],
    }


def validate_profile_data(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        data = {}
    validated = {}
    try:
        validated['b24'] = validate_bitrate(data.get('b24', DEFAULT_SETTINGS['b24']), '24p')
    except StageError:
        validated['b24'] = DEFAULT_SETTINGS['b24']
    try:
        validated['b60'] = validate_bitrate(data.get('b60', DEFAULT_SETTINGS['b60']), '60p')
    except StageError:
        validated['b60'] = DEFAULT_SETTINGS['b60']
    try:
        _, canonical_size = validate_scale(data.get('size', DEFAULT_SETTINGS['size']))
        validated['size'] = canonical_size
    except StageError:
        validated['size'] = DEFAULT_SETTINGS['size']
    validated['burn_enabled'] = bool(data.get('burn_enabled', DEFAULT_SETTINGS['burn_enabled']))
    validated['burnname'] = bool(data.get('burnname', DEFAULT_SETTINGS['burnname']))
    validated['burntc'] = bool(data.get('burntc', DEFAULT_SETTINGS['burntc']))
    migrated = migrate_burnin_keys(data)
    validated['burn_frame'] = migrated['burn_frame']
    validated['burn_rate'] = migrated['burn_rate']
    validated['burn_res'] = migrated['burn_res']
    try:
        validated['burn_custom'] = validate_burn_custom(migrated['burn_custom'])
    except StageError:
        validated['burn_custom'] = DEFAULT_SETTINGS['burn_custom']
    validated['verify_full_hash'] = bool(data.get('verify_full_hash', False))
    validated['decode_quiet'] = bool(data.get('decode_quiet', True))
    validated['hw_decode'] = bool(data.get('hw_decode', False))
    try:
        validated['format'] = validate_format(data.get('format', DEFAULT_FORMAT))
    except StageError:
        validated['format'] = DEFAULT_FORMAT
    try:
        validated['prores_encoder'] = validate_prores_encoder(data.get('prores_encoder', DEFAULT_PRORES_ENCODER))
    except StageError:
        validated['prores_encoder'] = DEFAULT_PRORES_ENCODER
    try:
        validated['burnin_style'] = validate_style(data.get('burnin_style', DEFAULT_BURNIN_STYLE))
    except StageError:
        validated['burnin_style'] = DEFAULT_BURNIN_STYLE
    try:
        validated['lut_id'] = validate_lut_id(data.get('lut_id', ''))
    except StageError:
        validated['lut_id'] = ''
    validated['replicate'] = bool(data.get('replicate', False))
    try:
        validated['replicate_levels'] = validate_levels(data.get('replicate_levels', DEFAULT_SETTINGS['replicate_levels']))
    except StageError:
        validated['replicate_levels'] = DEFAULT_SETTINGS['replicate_levels']
    return validated

def load_settings(path: Path | None = None) -> dict[str, Any]:
    target = path or default_settings_path()
    try:
        content = target.read_text(encoding='utf-8')
        raw = json.loads(content)
        if not isinstance(raw, dict):
            raw = {}
    except (OSError, ValueError):
        raw = {}

    settings = dict(DEFAULT_SETTINGS)
    out = raw.get('output')
    if isinstance(out, str) and out.strip():
        settings['output'] = out.strip()

    try:
        settings['b24'] = validate_bitrate(raw.get('b24', DEFAULT_SETTINGS['b24']), '24p')
    except StageError:
        settings['b24'] = DEFAULT_SETTINGS['b24']

    try:
        settings['b60'] = validate_bitrate(raw.get('b60', DEFAULT_SETTINGS['b60']), '60p')
    except StageError:
        settings['b60'] = DEFAULT_SETTINGS['b60']

    try:
        _, canonical = validate_scale(raw.get('size', DEFAULT_SETTINGS['size']))
        settings['size'] = canonical
    except StageError:
        settings['size'] = DEFAULT_SETTINGS['size']

    settings['burn_enabled'] = bool(raw.get('burn_enabled', DEFAULT_SETTINGS['burn_enabled']))
    settings['burnname'] = bool(raw.get('burnname', DEFAULT_SETTINGS['burnname']))
    settings['burntc'] = bool(raw.get('burntc', DEFAULT_SETTINGS['burntc']))
    migrated = migrate_burnin_keys(raw)
    settings['burn_frame'] = migrated['burn_frame']
    settings['burn_rate'] = migrated['burn_rate']
    settings['burn_res'] = migrated['burn_res']
    try:
        settings['burn_custom'] = validate_burn_custom(migrated['burn_custom'])
    except StageError:
        settings['burn_custom'] = DEFAULT_SETTINGS['burn_custom']
    settings['verify_full_hash'] = bool(raw.get('verify_full_hash', False))
    settings['decode_quiet'] = bool(raw.get('decode_quiet', True))
    settings['hw_decode'] = bool(raw.get('hw_decode', False))
    try:
        settings['format'] = validate_format(raw.get('format', DEFAULT_FORMAT))
    except StageError:
        settings['format'] = DEFAULT_FORMAT
    try:
        settings['prores_encoder'] = validate_prores_encoder(raw.get('prores_encoder', DEFAULT_PRORES_ENCODER))
    except StageError:
        settings['prores_encoder'] = DEFAULT_PRORES_ENCODER
    try:
        settings['burnin_style'] = validate_style(raw.get('burnin_style', DEFAULT_BURNIN_STYLE))
    except StageError:
        settings['burnin_style'] = DEFAULT_BURNIN_STYLE
    try:
        settings['lut_id'] = validate_lut_id(raw.get('lut_id', ''))
    except StageError:
        settings['lut_id'] = ''
    settings['replicate'] = bool(raw.get('replicate', False))
    try:
        settings['replicate_levels'] = validate_levels(raw.get('replicate_levels', DEFAULT_SETTINGS['replicate_levels']))
    except StageError:
        settings['replicate_levels'] = DEFAULT_SETTINGS['replicate_levels']
    active = raw.get('active_profile')
    if isinstance(active, str) and active.strip():
        settings['active_profile'] = active.strip()
    return settings

def save_settings(data: dict[str, Any], path: Path | None = None) -> dict[str, Any]:
    target = path or default_settings_path()
    sanitized = load_settings(path)
    if 'output' in data and isinstance(data['output'], str):
        sanitized['output'] = data['output'].strip()
    if 'b24' in data:
        sanitized['b24'] = validate_bitrate(data['b24'], '24p')
    if 'b60' in data:
        sanitized['b60'] = validate_bitrate(data['b60'], '60p')
    if 'size' in data:
        _, canonical = validate_scale(data['size'])
        sanitized['size'] = canonical
    if 'burn_enabled' in data:
        sanitized['burn_enabled'] = bool(data['burn_enabled'])
    if 'burnname' in data:
        sanitized['burnname'] = bool(data['burnname'])
    if 'burntc' in data:
        sanitized['burntc'] = bool(data['burntc'])
    if 'burn_frame' in data:
        sanitized['burn_frame'] = bool(data['burn_frame'])
    if 'burn_rate' in data:
        sanitized['burn_rate'] = bool(data['burn_rate'])
    if 'burn_res' in data:
        sanitized['burn_res'] = bool(data['burn_res'])
    if 'burn_custom' in data:
        sanitized['burn_custom'] = validate_burn_custom(data['burn_custom'])
    if 'verify_full_hash' in data:
        sanitized['verify_full_hash'] = bool(data['verify_full_hash'])
    if 'decode_quiet' in data:
        sanitized['decode_quiet'] = bool(data['decode_quiet'])
    if 'hw_decode' in data:
        sanitized['hw_decode'] = bool(data['hw_decode'])
    if 'format' in data:
        sanitized['format'] = validate_format(data['format'])
    if 'prores_encoder' in data:
        sanitized['prores_encoder'] = validate_prores_encoder(data['prores_encoder'])
    if 'burnin_style' in data:
        sanitized['burnin_style'] = validate_style(data['burnin_style'])
    if 'lut_id' in data:
        sanitized['lut_id'] = validate_lut_id(data['lut_id'])
    if 'replicate' in data:
        sanitized['replicate'] = bool(data['replicate'])
    if 'replicate_levels' in data:
        sanitized['replicate_levels'] = validate_levels(data['replicate_levels'])
    if 'active_profile' in data and isinstance(data['active_profile'], str):
        sanitized['active_profile'] = data['active_profile'].strip()

    atomic_write_text(target, json.dumps(sanitized, ensure_ascii=False, indent=2) + '\n')
    return sanitized

def load_profiles(path: Path | None = None) -> dict[str, dict[str, Any]]:
    target = path or default_profiles_path()
    profiles: dict[str, dict[str, Any]] = {k: dict(v) for k, v in BUILTIN_PROFILES.items()}
    try:
        content = target.read_text(encoding='utf-8')
        raw = json.loads(content)
        if isinstance(raw, dict):
            for name, val in raw.items():
                if isinstance(name, str) and name.strip() and isinstance(val, dict):
                    profiles[name.strip()] = validate_profile_data(val)
    except (OSError, ValueError):
        pass
    return profiles

def save_profile(name: str, profile_data: dict[str, Any], path: Path | None = None) -> dict[str, dict[str, Any]]:
    clean_name = str(name).strip()
    if not clean_name:
        raise StageError("Profile name cannot be empty.")
    target = path or default_profiles_path()
    current = load_profiles(target)
    validated = validate_profile_data(profile_data)
    current[clean_name] = validated
    # Only serialize custom profiles (or all) to disk
    atomic_write_text(target, json.dumps(current, ensure_ascii=False, indent=2) + '\n')
    return current

def delete_profile(name: str, path: Path | None = None) -> bool:
    clean_name = str(name).strip()
    if clean_name in BUILTIN_PROFILES:
        raise StageError(f"Cannot delete built-in profile '{clean_name}'.")
    target = path or default_profiles_path()
    current = load_profiles(target)
    if clean_name in current:
        del current[clean_name]
        atomic_write_text(target, json.dumps(current, ensure_ascii=False, indent=2) + '\n')
        return True
    return False

def reset_settings(path: Path | None = None) -> dict[str, Any]:
    target = path or default_settings_path()
    atomic_write_text(target, json.dumps(DEFAULT_SETTINGS, ensure_ascii=False, indent=2) + '\n')
    return dict(DEFAULT_SETTINGS)
