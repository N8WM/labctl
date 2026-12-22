"""Release-owned guest layout. This file never reads site or guest configuration."""
from dataclasses import dataclass
from functools import cache
from pathlib import Path, PurePosixPath
import re
import tomllib

from .capture_patterns import pattern

MANIFEST = Path(__file__).with_name("footprint.toml")


@dataclass(frozen=True, slots=True)
class Footprint:
    code_root: str
    update: str
    preflight: str
    health: str
    prepare: str
    probe: str
    workflow: str
    sudoers: str
    exclusions: frozenset[tuple[str, ...]] = frozenset()

    def command(self, name):
        """Inventory keys for known commands are roles, other keys are basenames."""
        if name in ("update", "preflight", "health"):
            return getattr(self, name)
        return self.code_root + "/" + name


def _keys(table, section, *names):
    if type(table) is not dict or table.keys() != set(names):
        raise ValueError(f"missing or unknown fields in {section}")


def _path(value, *, absolute=False):
    # Check raw components before pathlib can normalize ambiguous spellings.
    if not isinstance(value, str) or value.startswith("/") != absolute:
        raise ValueError("wrong path type")
    parts = value.removeprefix("/").split("/")
    if not all(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,254}", p) for p in parts):
        raise ValueError("unsafe path component")
    return PurePosixPath(value)


def parse(data):
    data = data.copy()
    capture = data.pop("capture", {"exclude": []})
    _keys(capture, "capture", "exclude")
    if type(capture["exclude"]) is not list:
        raise ValueError("expected an array of default exclusions")
    exclusions = frozenset(map(pattern, capture["exclude"]))
    _keys(data, "manifest", "schema", "code_root", "commands", "apt", "configuration")
    if type(data["schema"]) is not int or data["schema"] != 1:
        raise ValueError("unsupported schema")
    commands, apt, config = data["commands"], data["apt"], data["configuration"]
    _keys(commands, "commands", "update", "preflight", "health")
    _keys(apt, "apt", "prepare", "probe")
    _keys(config, "configuration", "workflow", "sudoers")
    root = _path(data["code_root"], absolute=True)
    if root.parent != PurePosixPath("/usr/local/libexec"):
        raise ValueError("expected a dedicated directory under /usr/local/libexec")
    paths = {key: root / _path(value) for group in (commands, apt) for key, value in group.items()}
    for key, value in config.items():
        path = _path(value, absolute=True)
        if not path.is_relative_to("/etc") or len(path.parts) < 4:
            raise ValueError("expected an exact configuration path under /etc")
        paths[key] = path
    files = set(paths.values())
    if len(files) != len(paths) or any(files.intersection(p.parents) for p in files):
        raise ValueError("duplicate or overlapping file paths")
    return Footprint(str(root), exclusions=exclusions, **{key: str(path) for key, path in paths.items()})


@cache
def load():
    """Resolve once on first use so help and release repair remain available."""
    try:
        if MANIFEST.is_symlink() or not MANIFEST.is_file():
            raise ValueError("expected a regular manifest")
        with MANIFEST.open("rb") as stream:
            return parse(tomllib.load(stream))
    except (OSError, ValueError, RecursionError) as exc:
        raise ValueError(f"Invalid bundled guest footprint.toml ({exc}). Check the Labctl release.") from exc
