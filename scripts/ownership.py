"""Installer evidence. Records never supply paths to remove."""
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile

LEDGER = ".managed-v1.json"


def safe_parent(path):
    for parent in reversed(path.parents):
        try:
            info = parent.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, os.geteuid()) or (
                info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX):
            raise ValueError(f"Review unsafe parent {parent}")


def fingerprint(path):
    """Include identity and metadata so identical replacements are not adopted."""
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_mode & 0o022 or info.st_nlink != 1 or info.st_size > 64*1024*1024):
        return None
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return [info.st_dev, info.st_ino, info.st_mode, info.st_gid, digest]


def tree(root, expected=None):
    """Only walk real private release directories. Never follow unexpected entries."""
    entries = {}

    def visit(path):
        key = str(path.relative_to(root))
        if expected is not None and key not in expected:
            return False
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            if (info.st_uid != os.geteuid() or info.st_mode & 0o022 or path.is_mount()
                    or info.st_dev != root.parent.stat().st_dev):
                return False
            entries[key] = [info.st_dev, info.st_ino, info.st_mode, info.st_gid]
            if expected is not None and entries[key] != expected[key]:
                return False
            return all(visit(child) for child in sorted(path.iterdir()))
        entries[key] = fingerprint(path)
        return entries[key] is not None

    if visit(root) and (expected is None or entries == expected):
        return entries
    return None


def load(base):
    path = base / LEDGER
    safe_parent(path)
    if not os.path.lexists(path):
        return {}
    if not fingerprint(path):
        raise ValueError(f"Unsafe ownership record {path}")
    data = json.loads(path.read_bytes())
    if not isinstance(data, dict) or data.get("format") != 1 or not isinstance(data.get("items"), dict):
        raise ValueError(f"Invalid ownership record {path}")
    return data["items"]


def record(base, release, created):
    items = load(base)
    if release:
        entries = tree(release)
        if not entries:
            raise ValueError("Cannot record an unsafe release tree")
        items[release.name] = entries
    for path in created:
        items[str(path)] = fingerprint(path)
    with tempfile.TemporaryDirectory(dir=base) as work:
        tmp = Path(work)/"record"
        tmp.write_text(json.dumps(dict(format=1, items=items), sort_keys=True))
        os.replace(tmp, base/LEDGER)
