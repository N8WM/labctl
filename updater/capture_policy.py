"""Host-only content selection. Never use this filter to authorize reads or execution."""
from dataclasses import dataclass
import os
from pathlib import PurePosixPath
import re
import stat
import tomllib

from . import footprint, paths
from .capture_patterns import matches, parts_of, pattern

LIMIT = 65536
ROOT_UID = 0


def _protected(parts):
    # A first filter only. Discovery must still check file safety and content.
    name = parts[-1].lower()
    return (parts[0] in {"dev", "proc", "sys", "run"} or
            any(p in {".git", ".ssh", ".gnupg"} for p in parts) or
            name in {"shadow", "shadow-", "gshadow", "gshadow-", "id_rsa", "id_ed25519"} or
            name.startswith(".env") or name.endswith((".key", ".pem", ".p12", ".pfx", ".env")))


@dataclass(frozen=True)
class Rules:
    include: frozenset[str]
    exclusions: frozenset[tuple[str, ...]]


@dataclass(frozen=True)
class Selection:
    code_root: str
    exact: frozenset[str]
    layers: tuple[Rules, ...]

    def candidate(self, path):
        """Exclude before requesting contents. A match alone never authorizes a copy."""
        parts = parts_of(path)
        if _protected(parts):
            return False
        for layer in self.layers:
            if any(matches(rule, parts) for rule in layer.exclusions):
                return False
            if path in layer.include:
                return True
        return path.startswith(self.code_root + "/")


def _rules(table):
    if type(table) is not dict or table.keys() - {"include", "exclude"}:
        raise ValueError("expected only include and exclude in capture")
    include, exclude = table.get("include", []), table.get("exclude", [])
    if type(include) is not list or type(exclude) is not list:
        raise ValueError("include and exclude must be arrays")
    for path in include:
        parts = parts_of(path)
        if _protected(parts) or any(not re.fullmatch(r"[A-Za-z0-9_.@+~-]+", p) for p in parts):
            raise ValueError("protected or invalid include path")
    return Rules(frozenset(include), frozenset(map(pattern, exclude)))


def resolve(data, names):
    """Merge once per capture, validating every guest before any transport runs."""
    layout = footprint.load()
    names = set(names)
    if data.keys() - {"capture", "guests"}:
        raise ValueError("unknown site footprint field")
    overrides = data.get("guests", {})
    if type(overrides) is not dict or overrides.keys() - names:
        raise ValueError("unknown guest or invalid guests table")
    shipped = Rules(frozenset((layout.workflow, layout.sudoers)), layout.exclusions)
    site = _rules(data.get("capture", {}))
    result = {}
    for name in names:
        guest = overrides.get(name, {})
        if type(guest) is not dict or guest.keys() - {"capture"}:
            raise ValueError("expected only capture in guest rules")
        layers = (_rules(guest.get("capture", {})), site, shipped)
        exact = frozenset().union(*(layer.include for layer in layers))
        files = {PurePosixPath(p) for p in exact}
        files.update(PurePosixPath(p) for p in (layout.update, layout.preflight, layout.health,
                                                layout.prepare, layout.probe))
        if any(files.intersection(p.parents) for p in files):
            raise ValueError("conflicting file and directory selections")
        result[name] = Selection(layout.code_root, exact, layers)
    return result


def _read(path):
    # Verify the entire host path before opening. Only genuine absence inherits defaults.
    try:
        for parent in reversed(path.parents):
            info = parent.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != ROOT_UID or info.st_mode & 0o022:
                raise ValueError("unsafe parent directory")
        before = path.lstat()
    except FileNotFoundError:
        return {}
    if (not stat.S_ISREG(before.st_mode) or before.st_uid != ROOT_UID or before.st_mode & 0o022
            or before.st_nlink != 1 or before.st_size > LIMIT):
        raise ValueError("expected a protected root-owned file up to 64 KiB")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        raw = stream.read(LIMIT + 1)
        after = os.fstat(fd)
        if (not os.path.samestat(before, after) or before.st_ctime_ns != after.st_ctime_ns
                or len(raw) != before.st_size or not os.path.samestat(after, path.lstat())):
            raise ValueError("site file changed while reading")
    return tomllib.loads(raw.decode("utf-8"))


def load(guests):
    path = paths.SITE / "footprint.toml"
    try:
        return resolve(_read(path), (guest.name for guest in guests))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError, RecursionError) as exc:
        raise ValueError(f"Cannot read {path}. Check permissions and TOML syntax.") from exc
    except ValueError as exc:
        raise ValueError(f"Invalid {path}: {exc}") from exc
