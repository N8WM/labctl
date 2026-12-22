"""Strict, ordered inventory."""
from dataclasses import dataclass, field
from graphlib import CycleError, TopologicalSorter
from ipaddress import IPv4Address
import re
import tomllib

from . import footprint


@dataclass(frozen=True)
class Guest:
    name: str
    id: int
    transport: str
    user: str = ""
    address: str = ""
    enabled: bool = True
    impact: str = ""
    check_files: dict[str, str] = field(default_factory=dict)
    actions: list[str] = field(default_factory=list)
    prepare_sha256: str = ""
    reboot_after: list[str] = field(default_factory=list)
    reboot: str = ""
    reviewed_files: dict[str, str] | None = None

    def pins(self):
        layout = footprint.load()
        pins = {layout.command(k): v for k, v in self.check_files.items()}
        if self.prepare_sha256:
            pins[layout.update] = self.prepare_sha256
        return pins

    def profile(self):
        return dict(id=self.id, parallel=self.reboot=="parallel")


def valid_actions(actions):
    return isinstance(actions, list) and len(actions) <= 20 and all(
        isinstance(a, str) and 0 < len(a) <= 160 and a == a.strip() and a.isprintable()
        for a in actions)


def validate(guests):
    names, ids, addresses = set(), set(), set()
    if not guests:
        raise ValueError("Empty guest inventory")
    for g in guests:
        if not isinstance(g.name, str) or not re.fullmatch(r"[a-z][a-z0-9_-]*", g.name):
            raise ValueError("Invalid guest name")
        if g.name in names or g.name in ("host", "guests", "sync", "add"):
            raise ValueError(f"Duplicate or reserved name {g.name}")
        if type(g.id) is not int or not 100 <= g.id <= 999999999 or g.id in ids:
            raise ValueError(f"{g.name}: duplicate or invalid ID")
        if not isinstance(g.check_files, dict) or (g.check_files and "update" not in g.check_files):
            raise ValueError(f"{g.name}: check_files requires an update digest")
        for filename, digest in g.check_files.items():
            if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", filename) or not (
                    isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest)):
                raise ValueError(f"{g.name}: invalid check file or SHA-256")
        if not isinstance(g.prepare_sha256, str) or (g.prepare_sha256 and (
                not re.fullmatch("[0-9a-f]{64}", g.prepare_sha256)
                or g.check_files.get("update", g.prepare_sha256) != g.prepare_sha256)):
            raise ValueError(f"{g.name}: invalid or conflicting preparation wrapper digest")
        if g.reviewed_files is not None:
            if not isinstance(g.reviewed_files, dict):
                raise ValueError(f"{g.name}: expected a reviewed_files table")
            root = footprint.load().code_root
            pins = g.pins()
            for path, digest in g.reviewed_files.items():
                if (not isinstance(path, str) or not path.isprintable()
                        or any(part in ("", ".", "..") for part in path.split("/"))
                        or root + "/" + path in pins or not isinstance(digest, str)
                        or not re.fullmatch("[0-9a-f]{64}", digest)):
                    raise ValueError(f"{g.name}: invalid or duplicate reviewed file")
        if not valid_actions(g.actions):
            raise ValueError(f"{g.name}: expected short printable action labels")
        names.add(g.name)
        ids.add(g.id)
        if g.transport not in ("lxc", "ssh", "qga") or type(g.enabled) is not bool:
            raise ValueError(f"{g.name}: invalid transport or enabled flag")
        if not all(isinstance(x, str) for x in (g.address, g.user, g.impact)) or any(
                not c.isprintable() for c in g.impact):
            raise ValueError(f"{g.name}: invalid inventory text")
        if g.transport == "lxc":
            if g.user:
                raise ValueError(f"{g.name}: LXC does not take a user")
        elif not re.fullmatch(r"[a-z_][a-z0-9_-]*", g.user):
            raise ValueError(f"{g.name}: missing or invalid user")
        if g.transport == "ssh":
            if str(IPv4Address(g.address)) in addresses:
                raise ValueError(f"{g.name}: duplicate SSH address")
            addresses.add(g.address)
        elif g.address:
            raise ValueError(f"{g.name}: unexpected address")
    for g in guests:
        if g.reboot not in ("", "serial", "parallel"):
            raise ValueError(f"{g.name}: invalid reboot setting")
        after = g.reboot_after
        if (not isinstance(after, list) or not all(isinstance(n, str) and n in names for n in after)
                or len(after) != len(set(after))):
            raise ValueError(f"{g.name}: expected unique inventory names in reboot_after")
    try:
        TopologicalSorter({g.name: g.reboot_after for g in guests}).prepare()
    except CycleError as exc:
        raise ValueError("Circular reboot_after settings") from exc
    return guests


def load(path):
    footprint.load()  # Validate before planning or contacting any guest.
    data = tomllib.loads(path.read_text())
    if set(data) != {"guest"} or not isinstance(data["guest"], list):
        raise ValueError("Expected [[guest]] entries")
    try:
        return validate([Guest(**row) for row in data["guest"]])
    except TypeError as error:
        raise ValueError(f"Invalid guest fields: {error}") from error
