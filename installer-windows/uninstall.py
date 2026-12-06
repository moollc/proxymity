#!/usr/bin/env python3
"""Proxymity Windows uninstall. Usage: python uninstall.py

Nothing is deleted. The install folder and the Resolve script are moved into one dated folder beside the install:
  <LOCALAPPDATA>\\Proxymity-removed-<stamp>\\   (holds "Proxymity" and "Proxymity.py")
Delete that folder yourself (Recycle Bin) when you are sure you do not need it.
When the launcher (roaming AppData) and the install folder (local AppData) are on different drives, a rename cannot cross them: the item is
copied, every file is checked (size and SHA-256), and the original is kept on its own drive under a dated "<name>-moved-<stamp>" name. Both
paths are reported.
"""
from __future__ import annotations

import errno
import hashlib
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import install as inst  # noqa: E402

say = inst.say


KEPT: list[tuple[Path, Path]] = []      # (copy that now sits in the removed folder, original kept under its "-moved" name)


def is_cross_volume(exc: OSError) -> bool:
    """A rename between two drives fails with EXDEV (errno 18) or Windows error 17 (ERROR_NOT_SAME_DEVICE)."""
    return exc.errno == errno.EXDEV or getattr(exc, "winerror", None) == 17


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def snapshot(root: Path) -> dict[str, tuple]:
    """Relative path -> ("dir",) | ("link", target) | ("file", size, sha256) for a file or a folder tree."""
    if root.is_symlink() or root.is_file():
        entries = [(Path("."), root)]
    else:
        entries = [(p.relative_to(root), p) for p in sorted(root.rglob("*"))]
        entries.append((Path("."), root))
    result: dict[str, tuple] = {}
    for rel, path in entries:
        if path.is_symlink():
            result[rel.as_posix()] = ("link", str(path.readlink()))
        elif path.is_file():
            result[rel.as_posix()] = ("file", path.stat().st_size, sha256(path))
        else:
            result[rel.as_posix()] = ("dir",)
    return result


def copy_across_volumes(src: Path, dest: Path) -> int:
    """0 copied, verified and the original renamed to <name>-moved-<stamp> on its own drive; 2 failed with the original untouched."""
    say("%s is on a different drive from %s, so it cannot be renamed there. Copying it and checking every file instead ..." % (src, dest.parent))
    try:
        if src.is_dir() and not src.is_symlink():
            shutil.copytree(src, dest, symlinks=True)
        else:
            shutil.copy2(src, dest, follow_symlinks=False)
        wanted, got = snapshot(src), snapshot(dest)
    except (OSError, shutil.Error) as exc:
        wanted, got = {}, {"?": ("error", str(exc))}
    if wanted != got or not wanted:
        bad = sorted(k for k in set(wanted) | set(got) if wanted.get(k) != got.get(k))[:3]
        say("The copy of %s could not be verified (%s). The original was not touched." % (src, ", ".join(bad) or "nothing copied"))
        if dest.exists() or dest.is_symlink():
            incomplete = inst.fresh_name(dest.parent, dest.name + "-incomplete")
            try:
                inst._rename(dest, incomplete)
                say("The unfinished copy was kept at: %s" % incomplete)
            except OSError:
                say("The unfinished copy is at: %s" % dest)
        return 2
    kept = inst.fresh_name(src.parent, "%s-moved-%s" % (src.name, time.strftime("%Y%m%d-%H%M%S")))
    try:
        inst._rename(src, kept)
    except OSError as exc:
        say("The copy at %s is verified, but the original %s could not be renamed (%s). Both still exist; close DaVinci Resolve and Proxymity." % (dest, src, exc))
        return 2
    KEPT.append((dest, kept))
    say("Copied %s to %s (%d items, sizes and SHA-256 match)." % (src, dest, len(wanted)))
    say("The original stays on its own drive, renamed to: %s" % kept)
    return 0


def move_into(src: Path, folder: Path) -> int:
    """0 moved, 1 nothing there, 2 failed."""
    if not (src.exists() or src.is_symlink()):
        return 1
    folder.mkdir(parents=True, exist_ok=True)
    dest = inst.fresh_name(folder, src.name)
    try:
        inst._rename(src, dest)
    except OSError as exc:
        if is_cross_volume(exc):
            return copy_across_volumes(src, dest)
        say("Could not move %s (%s). Close DaVinci Resolve and Proxymity and try again." % (src, exc))
        return 2
    say("Moved %s to %s" % (src, dest))
    return 0


def main(argv: list[str]) -> int:
    if argv:
        say("Usage: python uninstall.py")
        return 1
    if not inst.is_windows():
        say("This uninstaller only runs on Windows.")
        return 10
    cfg = inst.Config()
    base = cfg.prefix.parent / ("%s-removed-%s" % (cfg.prefix.name, time.strftime("%Y%m%d-%H%M%S")))
    n = 0
    while base.exists():
        n += 1
        base = cfg.prefix.parent / ("%s-removed-%s-%d" % (cfg.prefix.name, time.strftime("%Y%m%d-%H%M%S"), n))
    results = [move_into(cfg.prefix, base), move_into(cfg.launcher, base)]
    if cfg.scripts_dir.is_dir():
        for old in sorted(cfg.scripts_dir.glob(cfg.launcher.name + ".old-*")):
            results.append(move_into(old, base))
    if 2 in results:
        return 1
    if all(r == 1 for r in results):
        say("Nothing is installed, so nothing was moved.")
        return 0
    say("Nothing was deleted. Everything is in: %s" % base)
    for copy, original in KEPT:
        say("  copied from another drive: %s (the original is kept at %s)" % (copy, original))
    say("When you are sure you do not need it, delete that folder yourself (Recycle Bin).")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
