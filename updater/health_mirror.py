"""Explicit pull only. Review and commit captured scripts separately."""
import base64
import hashlib
import socket
import subprocess
import sys
from . import guest_discovery, capture_policy, footprint, health, mirror, inventory, planner, recovery, transports


def capture(guest):
    argv = transports.command(guest, health.command(guest, "capture"), 60)
    proc = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=70)
    code, data = transports.result(guest, proc)
    if code == 20:
        return None
    if code:
        raise ValueError("Guest health script unavailable or unsafe")
    digest, payload = data.strip().split(b":",1)
    source = base64.b64decode(payload, validate=True)
    if not 0 < len(source) <= 1048576 or hashlib.sha256(source).hexdigest().encode() != digest:
        raise ValueError("Incomplete capture")
    guest_discovery.screen(source)
    if not source.startswith(b"#!"):
        raise ValueError("Review script locally before capture")
    return source


def store(root, name, data):
    mirror.repository(root)
    flat = name + "/health"
    nested = name + footprint.load().health
    legacy = mirror.read(root, flat)
    current = mirror.read(root, nested)
    if legacy is not None and current is not None:
        raise ValueError("Resolve duplicate health copies")
    relative, old = (flat, legacy) if legacy is not None else (nested, current)
    if data is None:
        if old is not None:
            raise ValueError("Previously captured script missing")
        return "absent"
    if old == data:
        return "unchanged"
    guest_discovery.screen(data)
    mirror.apply(root, [mirror.Change(relative, old, data)])
    return "captured"


def main(names):
    if not names or "host" in names:
        print("Usage: bin/sync-health NAME ... | guests")
        return 2
    try:
        guests = inventory.load(recovery.CONFIG)
        _, selected = planner.select(guests, names)
        policies = capture_policy.load(guests)
    except (OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 2
    node = socket.gethostname().split(".")[0]
    failed = False
    for guest in selected:
        try:
            if not policies[guest.name].candidate(footprint.load().health):
                print(guest.name, "excluded", flush=True)
                continue
            state = planner.decision(guest, planner.resources(), node)
            if state == "planned":
                state = store(health.MIRROR,guest.name,capture(guest))
            elif state not in ("disabled","stopped"):
                failed = True
            print(guest.name, state, flush=True)
        except recovery.ERRORS:
            failed = True
            print(guest.name,"capture failed, check guest and local Git status",flush=True)
    return int(failed)
