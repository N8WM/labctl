"""Explicit pull only. Review and commit captured scripts separately."""
import base64
import hashlib
import os
import re
import socket
import subprocess
import sys
import tempfile
from . import capture_policy, footprint, health, inventory, planner, recovery, transports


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
    text = source.decode("utf-8")
    if not text.startswith("#!") or "\x00" in text or re.search(
            r"(?im)PRIVATE KEY-----|^\s*(?:export\s+)?\w*(password|secret|token|api_key)\s*=", text):
        raise ValueError("Review script locally before capture")
    return source


def store(root, name, data):
    folder = root/name
    path = folder/"health"
    if root.is_symlink() or not ((root/".git").is_dir() or (root.name == "guests" and (root.parent/".git").is_dir())) or folder.is_symlink() or path.is_symlink():
        raise ValueError("Unsafe archive")
    if data is None:
        if path.exists():
            raise ValueError("Previously captured script missing")
        return "absent"
    if path.is_file() and path.read_bytes() == data:
        return "unchanged"
    status = subprocess.check_output(["git","-C",str(root),"status","--porcelain","--ignored",
                                      "--untracked-files=all","--",name+"/health"], timeout=10)
    if status:
        raise ValueError("Local edits")
    folder.mkdir(mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as f:
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name,path)
        finally:
            if os.path.exists(f.name):
                os.unlink(f.name)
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
