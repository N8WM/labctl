"""Interactive Proxmox-only maintenance. Separate opt-in reboot review."""
from contextlib import ExitStack
from dataclasses import dataclass
import os
from pathlib import Path
import socket
import subprocess
import sys

from . import postupdate, dashboard, apt_probe, checks, confirmation, execution, host_reboot, jobs, planner, retention, terminal
from .guest_job import MaintenanceJob


@dataclass(frozen=True)
class Host:
    actions: tuple
    name: str = "host"
    id: None = None
    transport: str = "local"
    impact: str = "Proxmox management services"


def local_node(node):
    return (os.geteuid() == 0 and socket.gethostname().split(".")[0] == node
            and Path("/etc/pve/local").resolve() == Path("/etc/pve/nodes") / node
            and Path("/etc/pve/local").is_dir() and Path("/usr/bin/pvesh").is_file())


def preview():
    try:
        estimate, versions = apt_probe.simulate(True, detailed=True)
        if "error" not in estimate and isinstance(versions, dict):
            return estimate, versions
    except (ImportError, KeyError, OSError, RuntimeError, TypeError, ValueError, subprocess.SubprocessError):
        pass
    raise ValueError("Cannot verify the guarded host simulation. No upgrade started.")


class HostJob(MaintenanceJob):
    def perform(self, output):
        self.record.save("preflight")
        code = jobs.verify(None, output)
        self.record.save("preflight_result", probe_exit=code)
        if code or self.stop or not local_node(self.node):
            output(b"Host preflight did not clear. No upgrade started.\n")
            return code or 1
        try:
            unchanged = preview() == self.approved
        except ValueError:
            unchanged = False
        self.record.save("eligibility", unchanged=unchanged)
        if not unchanged:
            output(b"Host package plan changed or unavailable. Review a new preview.\n")
            return 1
        if self.stop or not self.logging_ok or not self.connected or self.record.warning:
            return 1
        self.record.save("dispatch")
        if self.record.warning or self.stop:
            return 1
        # This process owns APT. Never apply a remote observer timeout to dpkg.
        self.dispatched = True
        self.board.set("host", "updating")
        return execution.stream([*jobs.update_argv(None), "--prepared"], output, None)


def prepare():
    """Caller owns the maintenance lock."""
    status, reason = checks.host_check()
    if status != "passed":
        raise ValueError(reason)
    subprocess.run(["/usr/bin/apt-get", "-o", "DPkg::Lock::Timeout=120",
                    "-o", "APT::Update::Error-Mode=any", "update"],
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, check=True, timeout=390)
    return preview()


def run(on_confirm=None):
    from . import single
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError("Host maintenance requires an interactive terminal")
    plan = planner.plan([], ["host"])
    node, row = plan["node"], plan["items"][0]
    if not local_node(node):
        raise ValueError("Run as root on the local Proxmox node")
    target = Host(tuple(row["actions"]))
    try:
        with execution.exclusive(jobs.LOCK):
            single.ensure_logs()
            confirmation.header(target, node)
            with dashboard.Dashboard(plan, "PREPARING") as board:
                approved = board.prepare("host", prepare)
            board.record_preparation(plan)
            confirmation.packages(approved[0], True)
            if not confirmation.confirm("Proceed?", default_yes=False):
                print("  Cancelled. No upgrade started.")
                return 2
            single.confirmed(on_confirm)
            with single.interrupt_guard() as stop, ExitStack() as stack:
                task = HostJob(target, None, approved[0], True, node, single.LOG_DIR, None, stack, stop)
                task.approved = approved
                with dashboard.updates(plan, {"host": task}, stop):
                    execution.attempt(row, None, node, task.run, lambda name,data: task.emit(data),
                                      lambda: bool(stop), planner.resources)
                    task.finish(row)
            decision = host_reboot.review(task)
            health_error = 0
            if (decision not in ("requested", "unverified") and not stop and task.connected
                    and task.logging_ok and not task.record.warning and row["status"] in ("succeeded", "failed")):
                health_error = postupdate.run([task])
    except execution.LockBusy:
        print("Maintenance lock busy. No preparation started.")
        return 75
    except KeyboardInterrupt:
        print("Host maintenance interrupted. Check history before retrying.")
        return 2
    if task.logging_ok and not task.record.warning and row["status"] in ("succeeded", "failed"):
        retention.automatic(single.LOG_DIR, jobs.LOCK)
    return task.outcome or int(decision == "unverified") or health_error
