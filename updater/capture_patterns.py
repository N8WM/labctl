"""Shared guest POSIX path and exclusion syntax for shipped and site rules."""
from fnmatch import fnmatchcase
import re


def parts_of(value):
    if not isinstance(value, str) or not value.startswith("/") or len(value) > 4095:
        raise ValueError("expected an absolute guest path")
    parts = value[1:].split("/")
    if any(p in ("", ".", "..") or len(p) > 255 for p in parts):
        raise ValueError("invalid path component")
    return parts


def pattern(value):
    if not isinstance(value, str) or not value or value.startswith("!"):
        raise ValueError("expected an exclusion pattern")
    if value.endswith("/"):
        value += "**/*"
    if not value.startswith("/"):
        value = "/**/" + value
    parts = parts_of(value)
    if any(not re.fullmatch(r"[A-Za-z0-9_.@+*?~-]+", p) or ("**" in p and p != "**")
           for p in parts):
        raise ValueError("invalid exclusion pattern")
    return tuple(parts)


def matches(pattern, parts):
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
