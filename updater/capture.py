"""Explicit guest-to-host review. No execution, deployment or pin changes."""
import hashlib
import os
import subprocess
import sys

from . import capture_policy, confirmation, discovery, mirror, paths, planner
from .guest_discovery import MAX_ENTRIES, MAX_TOTAL


def review(root, guest, policy, entries, budget):
    name = guest.name
    prefix = name + "/"
    seen = set()
    changes = []
    for entry in entries:
        if not entry.candidate:
            continue
        relative = prefix + entry.path
        seen.add(relative)
        if (entry.path.rpartition("/")[0] == policy.code_root[1:]
                and os.path.lexists(mirror.destination(root, prefix + entry.path.split("/")[-1]))):
            raise ValueError("Migrate flat copies first")
        old = mirror.read(root, relative)
        if old is not None and hashlib.sha256(old).hexdigest() == entry.sha256:
            continue
        budget[0] -= 1
        budget[1] -= entry.size + len(old or b"")
        if min(budget) < 0:
            raise ValueError("Review limit reached, select fewer guests")
        try:
            mirror.clean(root, relative, old)
            data = discovery.fetch(guest, policy, entry)
        except ValueError as exc:
            raise ValueError(f"{entry.path}  {exc}") from None
        changes.append(mirror.Change(relative, old, data))
    missing = []
    files = mirror.git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", name)
    for raw in files.split(b"\0"):
        if not raw:
            continue
        relative = raw.decode()
        if relative in seen or not relative.startswith(prefix):
            continue
        path = "/" + relative[len(prefix):]
        if policy.candidate(path):
            mirror.destination(root, relative)
            missing.append(relative)
    return changes, missing


def difference(old, new):
    """Locate the first edit in linear time without displaying file contents."""
    if old is None:
        return f"new  {len(new)} bytes"
    start = next((i for i, (a, b) in enumerate(zip(old, new)) if a != b), min(len(old), len(new)))
    line = old.count(b"\n", 0, start) + 1
    size = f"  {len(old)} → {len(new)} bytes" if len(old) != len(new) else ""
    return f"changed from line {line}{size}"


def describe(changes, missing):
    for item in changes:
        print(f"  {item.path}  {difference(item.before, item.after)}")
    for path in missing:
        print(f"  {path}  missing on guest (kept)")


def run(guests, targets, dry_run):
    if "host" in targets:
        raise ValueError("Capture accepts guests only")
    _, selected = planner.select(guests, targets)
    policies = capture_policy.load(guests)
    root = paths.MIRROR
    mirror.repository(root)
    changes, missing = [], []
    budget = [MAX_ENTRIES, MAX_TOTAL * 2]
    failed = False
    for guest in selected:
        policy = policies[guest.name]
        report = discovery.discover(guest, policy)
        if report.state != "complete":
            print(f"  {guest.name}  {report.state}", flush=True)
            failed |= report.state not in ("offline", "disabled")
            continue
        try:
            items, absent = review(root, guest, policy, report.entries, budget)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            reason = str(exc) if type(exc) is ValueError else "Check files and Git status"
            print(f"  {guest.name}  blocked  {reason}")
            failed = True
            continue
        changes.extend(items)
        missing.extend(absent)
        if not items and not absent:
            print(f"  {guest.name}  unchanged", flush=True)
    confirmation.show_details(lambda: describe(changes, missing))
    if failed:
        print("  Review incomplete. No files written.")
        return 1
    if changes and not dry_run:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise ValueError("Use --dry-run outside a terminal")
        noun = "file" if len(changes) == 1 else "files"
        if confirmation.confirm(f"Write {len(changes)} {noun} to the private mirror?", default_yes=False):
            mirror.apply(root, changes)
            print(f"  Review changes in {root} before committing.")
    return int(bool(missing))
