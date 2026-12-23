"""Remove only verified host artifacts. No guest access or package operations."""
from contextlib import contextmanager
from dataclasses import dataclass, field
import fcntl
import os
import re
import subprocess
import sys

from scripts import install as site, monitoring, ownership
from updater import execution, notices, sessions, single, footprint


def guest_note():
    try:
        root = footprint.load().code_root + "/"
    except ValueError:
        root = "guest scripts (manifest unavailable)"
    return f"  Guests untouched    {root} and guest sudo rules"


@dataclass
class Plan:
    files: dict = field(default_factory=dict)
    links: dict = field(default_factory=dict)
    releases: dict = field(default_factory=dict)
    keep: dict = field(default_factory=dict)
    blocked: list = field(default_factory=list)
    stop_timer: bool = False
    stop_monitor: bool = False
    ledger: bool = False

    def retained(self):
        for path, description in self.keep.items():
            print(f"  {path}  ({description})")

    def preview(self, detailed):
        print("  Labctl  /  Uninstall" + ("  (dry run)" if detailed else ""))
        if self.ledger and detailed:
            print(f"  Remove  {site.BASE/ownership.LEDGER}")
        if self.stop_monitor:
            print("  Stop monitoring timer")
        if self.stop_timer:
            print("  Stop startup timer")
        if self.releases and not detailed:
            count = len(self.releases)
            print(f"  Remove  {count} managed release{'s' if count != 1 else ''} in {site.RELEASES}")
        paths = [*self.links, *self.files]
        if detailed:
            paths.extend(self.releases)
        for path in paths:
            print(f"  Remove  {path}")
        if self.keep and (detailed or self.blocked):
            print("\n  Keep")
            self.retained()
        elif self.keep:
            print("  Keep    Site data and unverified files")
        print(guest_note())
        for reason in self.blocked:
            print("  Review  " + reason, file=sys.stderr)


def idle():
    if sessions.snapshot() is not None:
        raise ValueError("Finish the managed Labctl session first")
    service = site.unit_state(site.SERVICE)
    if service["ActiveState"] not in ("inactive", "failed"):
        raise ValueError("Startup checks are in progress")
    return service


def plan():
    p = Plan()
    service = idle()
    timer = site.unit_state(site.TIMER)
    for path in (site.BASE, site.RELEASES):
        ownership.safe_parent(path)
        if os.path.lexists(path) and (path.is_symlink() or not path.is_dir()):
            raise ValueError(f"Unsafe installation directory {path}")
    records = ownership.load(site.BASE)
    p.ledger = (site.BASE/ownership.LEDGER).exists()
    ownership.safe_parent(site.RELEASES/"entry")
    for path, reason in ((site.CONFIG.parent, "settings, inventory and guest captures"),
                         (single.LOG_DIR, "history and logs"), (notices.CACHE, "update cache")):
        if os.path.lexists(path):
            p.keep[path] = reason

    policy = site.CONFIG.parent / "footprint.toml"
    if os.path.lexists(policy):
        p.keep[policy] = "site capture rules"

    for path in (site.HEALTH, site.OVERRIDE, site.SERVICE, site.TIMER):
        ownership.safe_parent(path)
        if not os.path.lexists(path):
            continue
        stamp = records.get(str(path))
        if stamp and stamp == ownership.fingerprint(path):
            p.files[path] = stamp
        else:
            p.keep[path] = "custom or ownership unverified"

    for unit, info in ((site.SERVICE, service), (site.TIMER, timer)):
        fragment = info.get("FragmentPath")
        if fragment and fragment != str(unit):
            p.blocked.append(f"Unexpected unit at {fragment}")
        override = str(site.OVERRIDE) if unit == site.SERVICE and site.OVERRIDE in p.files else ""
        if info.get("DropInPaths", "") not in ("", override):
            p.blocked.append(f"Custom drop-ins for {unit.name}")
    # Never disable older or customized units on the operator's behalf.
    unmanaged = any(path in p.keep for path in (site.SERVICE, site.TIMER, site.OVERRIDE))
    if unmanaged:
        if (timer["ActiveState"] != "inactive" or timer.get("UnitFileState") not in ("disabled", "")
                or service.get("UnitFileState") not in ("static", "disabled", "")):
            p.blocked.append("Review and disable unmanaged startup integration before retrying")
        for path in (site.SERVICE, site.TIMER, site.OVERRIDE):
            if path in p.files:
                del p.files[path]
                p.keep[path] = "part of customized startup integration"
    if service.get("UnitFileState") not in ("static", "disabled", ""):
        p.blocked.append("Unexpected startup service enablement")
    if timer["ActiveState"] == "active" and site.TIMER in p.files:
        p.stop_timer = True
    elif not unmanaged and timer["ActiveState"] not in ("inactive", "failed"):
        p.blocked.append("Startup timer is busy or unmanaged")
    enabled = site.TIMER.parent/"timers.target.wants"/site.TIMER.name
    ownership.safe_parent(enabled)
    if not unmanaged and os.path.lexists(enabled):
        if site.TIMER in p.files and enabled.is_symlink() and enabled.readlink() == site.TIMER:
            p.links[enabled] = site.TIMER
        else:
            p.blocked.append(f"Review timer enablement at {enabled}")
    if not unmanaged and (timer.get("UnitFileState") not in ("enabled", "disabled", "") or
                          (timer.get("UnitFileState") == "enabled" and enabled not in p.links)):
        p.blocked.append("Unexpected startup timer enablement")

    monitor_plan(p, records)
    for link in (site.PUBLIC, site.PREVIOUS, site.CURRENT):
        ownership.safe_parent(link)
        if not os.path.lexists(link):
            continue
        target = link.readlink() if link.is_symlink() else None
        if link == site.PUBLIC:
            managed = target == site.CURRENT/"bin/labctl"
        else:
            managed = target and target.parent == site.RELEASES and re.fullmatch("[0-9a-f]{40}", target.name)
        if managed and link.lstat().st_uid == os.geteuid():
            p.links[link] = target
        else:
            p.blocked.append(f"Unexpected path {link}")

    if site.RELEASES.is_dir():
        for path in sorted(site.RELEASES.iterdir()):
            expected = records.get(path.name)
            if (re.fullmatch("[0-9a-f]{40}", path.name) and isinstance(expected, dict)
                    and expected and not path.is_symlink() and path.is_dir()
                    and ownership.tree(path, expected)):
                p.releases[path] = expected
            else:
                p.keep[site.RELEASES] = "modified or untracked content"
    return p


def monitor_plan(p, records):
    timer, service, link = monitoring.paths()
    path = monitoring.STATE
    ownership.safe_parent(path)
    if os.path.lexists(path):
        if monitoring.verified(path, records):
            p.files[path] = records[str(path)]
        else:
            p.keep[path] = "unverified monitoring state"
    if not any(os.path.lexists(unit) for unit in (timer, service, link)):
        return
    enabled, active = monitoring.inspect_units()
    existing = [unit for unit in (timer, service) if os.path.lexists(unit)]
    if timer not in existing or not all(monitoring.verified(unit, records) for unit in existing):
        for unit in existing:
            p.keep[unit] = "custom or unverified monitoring integration"
        if active or enabled:
            p.blocked.append("Review and disable unmanaged monitoring before retrying")
        return
    if enabled:
        p.links[link] = timer
    p.stop_monitor = active
    for unit in existing:
        p.files[unit] = records[str(unit)]


def apply(p):
    timer, service, link = monitoring.paths()
    if p.stop_monitor:
        subprocess.run(["systemctl", "stop", timer.name], check=True, timeout=30)
        p.stop_monitor = False
    if p.stop_timer:
        subprocess.run(["systemctl", "stop", site.TIMER.name], check=True, timeout=30)
        if site.unit_state(site.TIMER)["ActiveState"] != "inactive":
            raise ValueError("Startup timer did not stop")
        p.stop_timer = False
    if plan() != p:
        raise ValueError("Host state changed during removal")
    for link, target in p.links.items():
        if link.readlink() != target:
            raise ValueError(f"Link changed during removal: {link}")
    for path, stamp in p.files.items():
        if ownership.fingerprint(path) != stamp:
            raise ValueError(f"File changed during removal: {path}")
    # Remove boot integration before the command or its target.
    for path in p.links:
        if path.name in (site.TIMER.name, timer.name):
            path.unlink()
    units = (timer, service, site.TIMER, site.OVERRIDE, site.SERVICE)
    for path in units:
        if path in p.files:
            path.unlink()
    if any(unit in p.files for unit in units):
        subprocess.run(["systemctl", "daemon-reload"], check=True, timeout=30)
    if monitoring.STATE in p.files:
        monitoring.STATE.unlink()
    if site.HEALTH in p.files:
        site.HEALTH.unlink()
    for link in (site.PUBLIC, site.PREVIOUS, site.CURRENT):
        if link in p.links:
            link.unlink()
    for root, expected in p.releases.items():
        entries = ownership.tree(root, expected)
        if not entries:
            raise ValueError(f"Release changed during removal: {root}")
        # Only paths enumerated from the actual tree, in child-before-parent order.
        for name in reversed(entries):
            path = root/name
            if path.is_dir():
                path.rmdir()
            else:
                path.unlink()
    if p.ledger:
        (site.BASE/ownership.LEDGER).unlink()


@contextmanager
def guard(preview):
    with execution.deployment_guard(site.BASE, removing=True):
        try:
            lock = site.LOCK.open("rb" if preview else "ab")
        except FileNotFoundError:
            if not preview:
                raise
            yield
            return
        with lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError("Maintenance is in progress") from exc
            yield


def is_root():
    return os.geteuid() == 0


def run(dry_run):
    if not is_root():
        raise ValueError("Run uninstall as root on the Proxmox host")
    with guard(True):
        proposed = plan()
    proposed.preview(dry_run)
    if proposed.blocked:
        return 2
    if not (proposed.links or proposed.files or proposed.releases or proposed.ledger):
        if not dry_run:
            proposed.retained()
        print("  No managed files to remove.")
        return 0
    if dry_run:
        return 0
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError("Use an interactive terminal or --dry-run")
    try:
        if input("\n  Uninstall Labctl? [y/N] ").strip().lower() not in ("y", "yes"):
            print("  Cancelled.")
            return 1
    except EOFError:
        return 1
    with guard(False):
        if plan() != proposed:
            raise ValueError("Installation changed. Review a new preview.")
        try:
            apply(proposed)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            raise ValueError(f"Removal incomplete. Run a new preview. {exc}") from exc
    print("\n  Labctl removed.")
    print(guest_note())
    if proposed.keep:
        print("  Kept on this host")
        proposed.retained()
    return 0
