"""Interactive, one-shot reboot review for a standalone Proxmox node."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys

from . import confirmation, pending, pending_probe, planner, recovery, terminal


class Blocked(Exception):
    pass


def snapshot(node, boot):
    if Path("/etc/pve/corosync.conf").exists():
        raise Blocked("Clustered node requires manual review")
    prefix = f"/nodes/{node}"

    def inspect(row):
        vmid, kind, lock = row["vmid"], row.get("type"), row.get("lock")
        if (row.get("node") != node or kind not in ("qemu", "lxc")
                or row.get("status") not in ("running", "stopped")):
            raise Blocked(f"Check guest {vmid}")
        if lock:
            raise Blocked(f"Guest {vmid} locked")
        if row["status"] == "stopped":
            return vmid, (kind, None, None)
        config = recovery.api(f"{prefix}/{kind}/{vmid}/config")
        if (not isinstance(config, dict) or config.get("lock") or not config.get("digest")
                or config.get("onboot", 0) not in (0, 1)):
            raise Blocked(f"Check guest {vmid} configuration")
        return vmid, (kind, bool(config.get("onboot")), config["digest"])

    rows = planner.resources()
    with ThreadPoolExecutor(max_workers=3) as pool:
        guests = dict(pool.map(inspect, rows))
    if len(guests) != len(rows):
        raise Blocked("Guest inventory inconsistent")
    # Proxmox reports the interactive node console itself as a task.
    tasks = recovery.api(prefix + "/tasks", "--source", "active")
    if not isinstance(tasks, list) or any(
            not isinstance(t, dict) or t.get("type") != "vncshell" for t in tasks):
        raise Blocked("Proxmox tasks active")
    if (pending_probe.reboot()[0] is not True
            or Path("/proc/sys/kernel/random/boot_id").read_text().strip() != boot):
        raise Blocked("Reboot state changed")
    return guests


def warn(text):
    print(terminal.style("  " + text, "1;33"), flush=True)


def review(task):
    """Called under the maintenance lock after the update verdict is durable."""
    after = task.observations.get("after", {})
    if (task.outcome != 0 or task.stop or task.record.warning or not task.logging_ok
            or not task.connected or after.get("flag") is not True
            or not sys.stdin.isatty() or not sys.stdout.isatty()):
        return
    boot = after.get("boot")
    if (not isinstance(boot, str) or not pending.BOOT.fullmatch(boot)
            or task.observations.get("boot_id_changed") is not False):
        warn("Verify boot state before restarting.")
        return
    try:
        with confirmation.progress("Checking guests..."):
            guests = snapshot(task.node, boot)
        if any(row[1] is not None for row in guests.values()):
            warn("Running guests will be interrupted.")
        manual = [str(i) for i in sorted(guests) if guests[i][1] is False]
        if manual:
            print(terminal.field("Autostart off", ", ".join(manual), warning=True))
        if not confirmation.confirm("Reboot Proxmox now?", default_yes=False, interrupt=True):
            return "declined"
        with confirmation.progress("Rechecking guests..."):
            if guests != snapshot(task.node, boot):
                raise Blocked("Guest state changed")
        task.record.reboot("intent", boot_before=boot)
    except Blocked as exc:
        warn(f"Reboot skipped. {exc}.")
        return
    except (OSError, ValueError, subprocess.SubprocessError, KeyboardInterrupt):
        warn("Reboot skipped. Check tasks, guest state and history.")
        return
    try:
        subprocess.run(["/usr/bin/systemctl", "--no-block", "reboot"],
                       stdin=subprocess.DEVNULL, check=True, timeout=15)
        task.record.reboot("requested", boot_before=boot)
        return "requested"
    except (OSError, ValueError, subprocess.SubprocessError, KeyboardInterrupt):
        warn("Reboot request unverified. Check Proxmox before retrying.")
        return "unverified"
