"""Host-only content selection. Never use this filter to authorize reads or execution."""
from dataclasses import dataclass
from fnmatch import fnmatchcase
import os
from pathlib import PurePosixPath
import re
import stat
import tomllib

from . import footprint, paths

LIMIT = 65536
ROOT_UID = 0


def _parts(value):
    if not isinstance(value, str) or not value.startswith("/") or len(value) > 4095:
        raise ValueError("expected an absolute guest path")
    parts = value[1:].split("/")
    if any(p in ("", ".", "..") or len(p) > 255 for p in parts):
        raise ValueError("invalid path component")
    return parts


def _pattern(value):
    if not isinstance(value, str) or not value or value.startswith("!"):
        raise ValueError("expected an exclusion pattern")
    if value.endswith("/"):
        value += "**/*"
    if not value.startswith("/"):
        value = "/**/" + value
    parts = _parts(value)
    if any(not re.fullmatch(r"[A-Za-z0-9_.@+*?~-]+", p) or ("**" in p and p != "**")
           for p in parts):
        raise ValueError("invalid exclusion pattern")
    return tuple(parts)


def _matches(pattern, parts):
    # Track reachable component offsets. Avoid recursive backtracking for **.
    offsets = {0}
    for token in pattern:
        if token == "**":
            offsets = range(min(offsets), len(parts) + 1)
        else:
            offsets = {i + 1 for i in offsets if i < len(parts) and fnmatchcase(parts[i], token)}
        if not offsets:
            return False
    return len(parts) in offsets


def _protected(parts):
    # A first filter only. Discovery must still check file safety and content.
    name = parts[-1].lower()
    return (parts[0] in {"dev", "proc", "sys", "run"} or
            any(p in {".git", ".ssh", ".gnupg"} for p in parts) or
            name in {"shadow", "shadow-", "gshadow", "gshadow-", "id_rsa", "id_ed25519"} or
            name.startswith(".env") or name.endswith((".key", ".pem", ".p12", ".pfx", ".env")))


@dataclass(frozen=True)
class Selection:
    code_root: str
    exact: frozenset[str]
    exclusions: frozenset[tuple[str, ...]]

    def candidate(self, path):
        """Exclude before requesting contents. A match alone never authorizes a copy."""
        parts = _parts(path)
        return ((path.startswith(self.code_root + "/") or path in self.exact)
                and not _protected(parts)
                and not any(_matches(rule, parts) for rule in self.exclusions))


def _rules(table):
    if type(table) is not dict or table.keys() - {"include", "exclude"}:
        raise ValueError("expected only include and exclude in capture")
    include, exclude = table.get("include", []), table.get("exclude", [])
    if type(include) is not list or type(exclude) is not list:
        raise ValueError("include and exclude must be arrays")
    for path in include:
        parts = _parts(path)
        if _protected(parts) or any(not re.fullmatch(r"[A-Za-z0-9_.@+~-]+", p) for p in parts):
            raise ValueError("protected or invalid include path")
    return frozenset(include), frozenset(map(_pattern, exclude))


def resolve(data, names):
    """Merge once per capture, validating every guest before any transport runs."""
    layout = footprint.load()
    names = set(names)
    if data.keys() - {"capture", "guests"}:
        raise ValueError("unknown site footprint field")
    overrides = data.get("guests", {})
    if type(overrides) is not dict or overrides.keys() - names:
        raise ValueError("unknown guest or invalid guests table")
    defaults, excluded = _rules(data.get("capture", {}))
    defaults = defaults | {layout.workflow, layout.sudoers}
    result = {}
    for name in names:
        guest = overrides.get(name, {})
        if type(guest) is not dict or guest.keys() - {"capture"}:
            raise ValueError("expected only capture in guest rules")
        extra, omit = _rules(guest.get("capture", {}))
        exact = defaults | extra
        files = {PurePosixPath(p) for p in exact}
        files.update(PurePosixPath(p) for p in (layout.update, layout.preflight, layout.health,
                                                layout.prepare, layout.probe))
        if any(files.intersection(p.parents) for p in files):
            raise ValueError("conflicting file and directory selections")
        result[name] = Selection(layout.code_root, exact, excluded | omit)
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
