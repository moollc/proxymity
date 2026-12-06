"""Checkout paths for unit tests (release repo or proxymity dev tree)."""
from __future__ import annotations

import os
import uuid
from pathlib import Path


def checkout_root() -> Path:
    """Top of the proxymity checkout (parent of tests/)."""
    return Path(__file__).resolve().parents[1]


def fixture_workdir(name: str = "work") -> Path:
    base = checkout_root() / "tests" / "fixtures" / name
    base.mkdir(parents=True, exist_ok=True)
    slot = base / uuid.uuid4().hex
    slot.mkdir(parents=True, exist_ok=True)
    return slot


def burnin_sample_dir() -> Path:
    path = checkout_root() / "tests" / "fixtures" / "resolve-burnin-sample"
    if not path.is_dir():
        raise FileNotFoundError("missing tests/fixtures/resolve-burnin-sample")
    return path


def mac_release_root() -> Path | None:
    root = checkout_root()
    if (root / "installer" / "build_release.py").is_file():
        return root
    return None


def optional_integration_media_dir() -> Path | None:
    raw = os.environ.get("PROXYMITY_INTEGRATION_MEDIA_DIR", "").strip()
    if not raw:
        return None
    path = Path(raw).expanduser()
    return path if path.is_dir() else None