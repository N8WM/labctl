"""Strict, ordered inventory."""
from dataclasses import dataclass, field
from graphlib import CycleError, TopologicalSorter
from ipaddress import IPv4Address
import re
import tomllib

from . import footprint, guest_discovery
from .capture_patterns import parts_of


@dataclass(frozen=True)
class Guest:
    name: str
    id: int
    transport: str
    user: str = ""
    address: str = ""
    enabled: bool = True
    impact: str = ""
    files: dict[str, str] = field(default_factory=dict)
    actions: list[str] = field(default_factory=list)
    fresh_preview: bool = False
    reboot_after: list[str] = field(default_factory=list)
    reboot: str = ""
    integrity: str = "warn"
    # Preserve the executable requirement for commands declared in v1.1.
    legacy_commands: tuple = field(default=(), repr=False)
    update_after: list[str] = field(default_factory=list)

    def pins(self):
        prefix = footprint.load().code_root + "/"
        return {prefix + name: digest for name, digest in self.files.items()}

    def expected(self, path):
        return self.files.get(path.removeprefix(footprint.load().code_root + "/"))

    def commands(self):
        layout = footprint.load()
        return {layout.update, layout.health, layout.preflight, layout.prepare,
                *self.legacy_commands}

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
        if type(g.fresh_preview) is not bool or g.integrity not in ("warn", "strict"):
            raise ValueError(f"{g.name}: expected fresh_preview boolean and integrity warn or strict")
        if not isinstance(g.files, dict) or len(g.files) > guest_discovery.MAX_ENTRIES:
            raise ValueError(f"{g.name}: invalid files table")
        for name, digest in g.files.items():
            path = footprint.load().code_root + "/" + name
            parts = parts_of(path)
            if (not path.isprintable() or any(guest_discovery.protected(parts[:i])
                    for i in range(1, len(parts)+1)) or not isinstance(digest, str)
                    or not re.fullmatch("[0-9a-f]{64}", digest)):
                raise ValueError(f"{g.name}: invalid reviewed path or SHA-256")
        if g.fresh_preview and not g.expected(footprint.load().update):
            raise ValueError(f"{g.name}: fresh_preview requires the reviewed update digest")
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
        for key in ("reboot_after", "update_after"):
            after = getattr(g, key)
            if (not isinstance(after, list) or not all(isinstance(n, str) and n in names for n in after)
                    or len(after) != len(set(after))):
                raise ValueError(f"{g.name}: expected unique inventory names in {key}")
    for key in ("reboot_after", "update_after"):
        try:
            TopologicalSorter({g.name: getattr(g, key) for g in guests}).prepare()
        except CycleError as exc:
            raise ValueError(f"Circular {key} settings") from exc
    return guests


def from_row(row):
    """Translate previous inventories in memory without rewriting the site."""
    if not isinstance(row, dict) or "legacy_commands" in row:
        raise ValueError("Invalid guest entry")
    if not row.keys() & {"check_files", "prepare_sha256", "reviewed_files"}:
        return Guest(**row)
    if row.keys() & {"files", "fresh_preview", "integrity"}:
        raise ValueError("Use either the old inventory fields or files, fresh_preview and integrity")
    row = row.copy()
    checked = row.pop("check_files", {})
    fresh = row.pop("prepare_sha256", "")
    reviewed = row.pop("reviewed_files", None)
    if (not isinstance(checked, dict) or (checked and "update" not in checked)
            or not isinstance(fresh, str) or (fresh and checked.get("update", fresh) != fresh)
            or (reviewed is not None and not isinstance(reviewed, dict))):
        raise ValueError("Invalid or conflicting legacy file settings")
    layout = footprint.load()
    files = {}
    for name, digest in checked.items():
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", name):
            raise ValueError("Invalid legacy command")
        files[layout.command(name).removeprefix(layout.code_root + "/")] = digest
    if fresh:
        files[layout.update.removeprefix(layout.code_root + "/")] = fresh
    if files.keys() & (reviewed or {}).keys():
        raise ValueError("Duplicate legacy file")
    return Guest(**row, files={**files, **(reviewed or {})}, fresh_preview=bool(fresh),
                 integrity="strict" if reviewed is not None else "warn",
                 legacy_commands=tuple(layout.command(k) for k in checked))


def load(path):
    footprint.load()  # Validate before planning or contacting any guest.
    data = tomllib.loads(path.read_text())
    if set(data) != {"guest"} or not isinstance(data["guest"], list):
        raise ValueError("Expected [[guest]] entries")
    try:
        return validate([from_row(row) for row in data["guest"]])
    except TypeError as error:
        raise ValueError(f"Invalid guest fields: {error}") from error
