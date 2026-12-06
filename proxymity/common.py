from __future__ import annotations

import hashlib
import os
import uuid
from functools import lru_cache
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any


class StageError(RuntimeError):
    pass


def canonical_hash(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return hashlib.sha256(payload).hexdigest()


def check_cancel(cancel_file: str | None = None) -> None:
    flag = cancel_file or os.environ.get("PROXYMITY_CANCEL_FILE")
    if flag and Path(flag).exists():
        raise KeyboardInterrupt("cancel requested")


def run_json(argv: list[str], cancel_file: str | None = None) -> dict[str, Any]:
    check_cancel(cancel_file)
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        while True:
            try:
                stdout, stderr = proc.communicate(timeout=0.25)
                break
            except subprocess.TimeoutExpired:
                check_cancel(cancel_file)
        check_cancel(cancel_file)
    except BaseException:
        if proc.poll() is None:
            proc.terminate()
            try: proc.communicate(timeout=3)
            except subprocess.TimeoutExpired: proc.kill(); proc.communicate()
        raise
    if proc.returncode:
        raise StageError(f"command failed ({proc.returncode}): {argv[0]}: {stderr.decode('utf-8', 'replace')[-2000:]}")
    try:
        return json.loads(stdout)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise StageError(f"invalid JSON from {argv[0]}: {exc}") from exc


def ffprobe(path: str | Path, cancel_file: str | None = None) -> dict[str, Any]:
    return run_json(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)], cancel_file)


@lru_cache(maxsize=4)
def tool_version(binary: str) -> str:
    path = shutil.which(binary)
    if not path: return "unavailable"
    check_cancel()
    proc = subprocess.Popen([path, "-version"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        while True:
            try: out, err = proc.communicate(timeout=0.25); break
            except subprocess.TimeoutExpired: check_cancel()
    except BaseException:
        if proc.poll() is None:
            proc.terminate()
            try: proc.communicate(timeout=3)
            except subprocess.TimeoutExpired: proc.kill(); proc.communicate()
        raise
    return (out or err).decode("utf-8", "replace").splitlines()[0] if proc.returncode == 0 else "unknown"


def identity(path: str | Path) -> dict[str, Any]:
    p = Path(path).expanduser().resolve(strict=True); st = p.stat()
    return {"path": str(p), "device": st.st_dev, "inode": st.st_ino, "size_bytes": st.st_size,
            "mtime_ns": st.st_mtime_ns, "ctime_ns": st.st_ctime_ns}


def evidence(path: str | Path, field: str, acquire, *, verify_full: bool = False) -> Any:
    """Versioned cache; reject a file changing during evidence acquisition."""
    before = identity(path)
    version = {"schema": 1, "ffprobe": tool_version("ffprobe"), "ffmpeg": tool_version("ffmpeg")}
    key = canonical_hash({"identity": before, "versions": version})
    root = Path(os.environ.get("PROXYMITY_EVIDENCE_CACHE", str(Path(__file__).resolve().parents[1] / "runs" / "evidence-cache-v1")))
    cache = root / (key + ".json")
    data = {}
    try:
        data = json.loads(cache.read_text(encoding="utf-8"))
        if data.get("identity") != before or data.get("versions") != version: data = {}
    except (OSError, ValueError, TypeError): data = {}
    check_cancel()
    if field in data.get("values", {}) and not verify_full:
        value = data["values"][field]
    else:
        value = acquire()
        if identity(path) != before: raise StageError(f"source changed during {field}: {path}")
        data = {"identity": before, "versions": version, "values": {**data.get("values", {}), field: value}}
        root.mkdir(parents=True, exist_ok=True)
        temp = root / (key + "." + uuid.uuid4().hex + ".next")
        temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, cache)
    if identity(path) != before: raise StageError(f"source changed during cached {field}: {path}")
    return value

def rational(value: str | None) -> tuple[int, int] | None:
    if not value or value in {"0/0", "N/A"}:
        return None
    try:
        left, right = value.split("/", 1)
        numerator, denominator = int(left), int(right)
        if denominator == 0 or numerator <= 0:
            return None
        return numerator, denominator
    except (ValueError, AttributeError):
        return None


def fraction_seconds(value: dict[str, Any], *, where: str) -> tuple[int, int]:
    unit = value.get("unit")
    numerator = value.get("numerator")
    denominator = value.get("denominator")
    if unit == "samples":
        sample_rate = value.get("sample_rate")
        if not isinstance(sample_rate, int) or sample_rate <= 0:
            raise StageError(f"{where}: sample basis requires a positive integer sample_rate")
        numerator = numerator
        denominator = sample_rate
    elif unit != "rational_seconds":
        raise StageError(f"{where}: offset unit must be rational_seconds or samples")
    if not isinstance(numerator, int) or not isinstance(denominator, int) or denominator <= 0:
        raise StageError(f"{where}: offset needs an integer numerator and positive denominator")
    return numerator, denominator


# ---- frame rates the encoder, burn-in and clip check accept (one list, used everywhere) ----
from fractions import Fraction as _Fraction
SUPPORTED_RATES = (_Fraction(24), _Fraction(24000, 1001), _Fraction(25), _Fraction(30), _Fraction(30000, 1001), _Fraction(50), _Fraction(60), _Fraction(60000, 1001))
RATES_TEXT = "23.976, 24, 25, 29.97, 30, 50, 59.94 or 60"
GENERATED_TC = "00:00:00:00"   # a clip with no timecode counts from here (Resolve also treats such a clip as starting at 00:00:00:00)


def rate_bucket(rate) -> str | None:
    """Which bitrate setting a frame rate uses: '24p' (23.976 to 30 fps) or '60p' (50 to 60 fps); None if the rate is not supported."""
    try:
        r = _Fraction(rate)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    if r not in SUPPORTED_RATES:
        return None
    return '24p' if r <= 30 else '60p'
