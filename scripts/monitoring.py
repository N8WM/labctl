"""Optional host integration shared by scheduling and removal."""
import json
import os
from pathlib import Path
import subprocess

from scripts import install as site, ownership

STATE = Path("/var/lib/labctl-monitor.json")


def paths():
    timer = site.TIMER.with_name("labctl-monitor.timer")
    return timer, timer.with_suffix(".service"), timer.parent/"timers.target.wants"/timer.name


def verified(path, records):
    ownership.safe_parent(path)
    stamp = records.get(str(path))
    return bool(stamp and stamp == ownership.fingerprint(path))


def inspect_status():
    timer, service, link = paths()
    for path in (timer, service, link):
        ownership.safe_parent(path)
    info = site.unit_state(timer)
    worker = site.unit_state(service)
    for path, data in ((timer, info), (service, worker)):
        if data.get("DropInPaths") or data.get("FragmentPath") not in ("", None, str(path)):
            raise ValueError(f"Review custom unit {path.name}")
    if worker["ActiveState"] not in ("inactive", "failed"):
        raise ValueError("Scheduled health check in progress")
    if worker.get("UnitFileState") not in (None, "", "static", "disabled"):
        raise ValueError("Unexpected monitor service enablement")
    enabled = os.path.lexists(link)
    if enabled and (not link.is_symlink() or link.readlink() != timer
                    or link.lstat().st_uid != os.geteuid()):
        raise ValueError(f"Review timer link {link}")
    if (info["ActiveState"] not in ("inactive", "failed", "active")
            or info.get("UnitFileState") not in (("enabled",) if enabled else ("disabled", "", None))):
        raise ValueError("Review monitor timer state")
    return enabled, info, worker


def inspect_units():
    enabled, info, _ = inspect_status()
    return enabled, info["ActiveState"] == "active"


def configure(enable):
    timer, service, link = paths()
    enabled, active = inspect_units()
    records = ownership.load(site.BASE)
    missing = []
    for path in (service, timer):
        if os.path.lexists(path):
            if not verified(path, records):
                raise ValueError(f"Review unmanaged unit {path}")
        elif enable:
            missing.append((path, site.CURRENT/"systemd"/path.name, 0o644))
    if (enabled or active) and not timer.exists():
        raise ValueError("Review missing monitor timer")
    if not enable:
        if active:
            subprocess.run(["systemctl", "stop", timer.name], check=True, timeout=30)
        if enabled:
            link.unlink()
            subprocess.run(["systemctl", "daemon-reload"], check=True, timeout=30)
        return enabled or active
    if not site.release(site.CURRENT) or not os.access(site.CURRENT/"bin/monitor", os.X_OK):
        raise ValueError("Install a Labctl release with monitoring first")
    if missing:
        with site.initialize(site.CURRENT, files=missing) as created:
            ownership.record(site.BASE, None, created)
    if not enabled:
        subprocess.run(["systemctl", "enable", timer.name], check=True, timeout=30)
    if not active:
        subprocess.run(["systemctl", "start", timer.name], check=True, timeout=30)
    return not (enabled and active)


def next_check():
    """systemd reports next as an absolute timestamp in microseconds."""
    timer = paths()[0].name
    try:
        rows = json.loads(site.read("systemctl", "list-timers", "--all", "--no-pager",
                                    "--output=json", timer))
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict) and row.get("unit") == timer:
                    value = row.get("next")
                    if type(value) is int and 0 < value < 2**63:
                        return value // 1_000_000
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None
