"""Read-only readiness probes. No shutdown or restart operations."""
import json
from pathlib import Path
import subprocess

from . import health, inventory, planner, transports

from .paths import CONFIG
ERRORS = (OSError, ValueError, subprocess.SubprocessError, transports.TransportError)


def profiles():
    return {g.name:g.profile() for g in inventory.load(CONFIG) if g.reboot}


def enrolled(guest, profile):
    return (guest.enabled and guest.name != "host" and isinstance(profile,dict)
            and guest.transport in ("lxc","ssh","qga") and profile.get("id")==guest.id)


def api(path, *args):
    result = subprocess.run(["/usr/bin/pvesh", "get", path, *args, "--output-format", "json"],
                            stdin=subprocess.DEVNULL, check=True, capture_output=True, timeout=12)
    return json.loads(result.stdout)


def configuration(guest, node):
    if planner.decision(guest, planner.resources(), node) != "planned":
        raise ValueError("identity or state")
    kind = "lxc" if guest.transport == "lxc" else "qemu"
    prefix = f"/nodes/{node}"
    if api(prefix + "/tasks", "--source", "active", "--vmid", str(guest.id)) != []:
        raise ValueError("active task")
    rows = api(f"{prefix}/{kind}/{guest.id}/pending")
    if not isinstance(rows, list) or any(not isinstance(r, dict) or "pending" in r
            or "delete" in r or r.get("key") in (None, "lock") for r in rows):
        raise ValueError("pending configuration")
    digests = [r.get("value") for r in rows if r["key"] == "digest"]
    if len(digests) != 1 or not isinstance(digests[0], str) or not digests[0]:
        raise ValueError("missing digest")
    return digests[0], any(r["key"] == "onboot" and r.get("value") == 1 for r in rows)


PROBE = """
import os, subprocess, sys
def read(*cmd):
    return subprocess.check_output(cmd, timeout=6, stderr=subprocess.DEVNULL, text=True).strip()
def require(value):
    if not value:
        sys.exit(1)
require(read('systemctl','is-system-running') == 'running')
if sys.argv[1] == 'before':
    require(not any(line.split()[1].startswith(('pts/', 'tty')) for line in read('who').splitlines()))
    locks = read('lslocks','--noheadings','--notruncate','--output','PATH').splitlines()
    require(not any(path.strip().endswith(('/dpkg/lock','/dpkg/lock-frontend','/apt/lists/lock',
                '/apt/archives/lock','-update.lock')) for path in locks))
    for name in os.listdir('/proc'):
        if name.isdecimal():
            try:
                with open('/proc/'+name+'/comm') as f:
                    require(f.read().strip() not in ('apt','apt-get','dpkg'))
            except (FileNotFoundError, ProcessLookupError, PermissionError):
                pass
"""


def ready(guest, profile, *, before, report=None):
    if not enrolled(guest, profile):
        return False
    argv = ["/usr/bin/timeout", "15", "/usr/bin/python3", "-IB", "-c", PROBE,
            "before" if before else "after"]
    # A reboot needs a working service check, even without the optional mirror.
    return transports.run(guest, argv, 20) == 0 and health.status(guest, report) == "ready"
