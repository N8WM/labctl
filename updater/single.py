"""Guest confirmation and shared approved-run coordinator."""
from contextlib import contextmanager, ExitStack
import os
from pathlib import Path
import signal
from threading import Event
import subprocess
import sys
import uuid

from . import settings, review, host, host_reboot, postupdate, confirmation, preparation, execution, jobs, planner, retention, dashboard, reboots
from .guest_job import GuestJob

LOG_DIR = Path("/var/log/homelab-updater")


@contextmanager
def interrupt_guard():
    # Do not kill a running package manager on Ctrl-C or SSH disconnect.
    requested = []
    def defer(sig, frame):
        if not requested:
            requested.append(sig)
    previous = {sig: signal.signal(sig, defer)
                for sig in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM)}
    try:
        yield requested
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def run(guests, name, *, on_confirm=None):
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError("Maintenance requires an interactive terminal")
    selected = [g for g in guests if g.name == name]
    if len(selected) != 1 or name in ("host", "guests"):
        raise ValueError("Select exactly one named guest")
    guest = selected[0]
    plan = planner.plan(selected, [name])
    state = plan["items"][0]["status"]
    if state != "planned":
        print(f"{name}: {state}. No update started.")
        return 1
    confirmation.header(guest, plan["node"])
    try:
        result = review.gate(plan, selected)[name]
        with dashboard.Dashboard(plan, "PREPARING") as board:
            estimate, receipt = execution.prepare(
                plan["items"][0], preparation.preview, guest, plan["node"], result.snapshot,
                progress=board.preview)
        confirmation.packages(estimate, bool(receipt))
        if not confirmation.confirm("Proceed?", default_yes=not result.findings):
            print("  Cancelled. No update started.")
            return 2
    except (EOFError, KeyboardInterrupt):
        print("\nCancelled. No update started.")
        return 2

    approved = preparation.Prepared(guest, estimate, receipt, snapshot=result.snapshot)
    return execute(plan, [approved], on_confirm=on_confirm, batch=False)


def run_targets(guests, names, *, on_confirm=None):
    """Omitting targets selects a combined, default-no batch."""
    # Validate inside the worker so an existing session remains attachable.
    settings.limits()
    if names == ["host"]:
        return host.run(on_confirm)
    combined = not names
    if "host" in names or len(names) != len(set(names)):
        raise ValueError("Expected distinct guest names or guests")
    if len(names) == 1 and names != ["guests"]:
        return run(guests, names[0], on_confirm=on_confirm)
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError("Batch maintenance requires an interactive terminal")
    plan = planner.plan(guests, names)
    count = 0
    for row in plan["items"]:
        if row["status"] == "planned":
            count += 1
        else:
            print(f"  {row['name']}  {row['status']}")
    if plan["error"] or any(row["status"] not in ("planned","disabled","stopped")
                            for row in plan["items"]):
        raise ValueError("Resolve unavailable or blocked guests before starting a batch")
    if not count:
        print("No eligible guests.")
        return 0
    try:
        approved = preparation.review_batch(plan, guests, combined=combined)
    except execution.LockBusy:
        print("Maintenance lock busy. No preparation started.")
        return 75
    except KeyboardInterrupt:
        print("\nPreparation interrupted. No upgrades started.")
        return 2
    if not approved:
        print("  Cancelled. No upgrades started.")
        return 2
    return execute(plan, approved, on_confirm=on_confirm, batch=True)


def confirmed(on_confirm):
    if on_confirm:
        on_confirm()


def ensure_logs():
    LOG_DIR.mkdir(mode=0o700, exist_ok=True)
    if LOG_DIR.is_symlink() or LOG_DIR.stat().st_uid != os.geteuid() or LOG_DIR.stat().st_mode & 0o077:
        raise ValueError("Expected a private log directory owned by the caller")


def execute(plan, approved, *, on_confirm, batch):
    planned = [(r["name"], r["id"], r["transport"]) for r in plan["items"] if r["status"]=="planned"]
    combined = bool(approved and isinstance(approved[0].guest, host.Host))
    guest_items = approved[1:] if combined else approved
    guests = [a.guest for a in guest_items]
    if (not approved or plan["error"] or (not batch and len(guests) != 1)
            or (combined and (not batch or approved[0].versions is None))
            or planned != [(a.guest.name,a.guest.id,a.guest.transport) for a in approved]
            or any(not item.snapshot for item in guest_items)
            or any(g.name == "host" or not g.enabled for g in guests)):
        raise ValueError("Approved guest list does not match plan")
    confirmed(on_confirm)
    ensure_logs()
    batch_id = uuid.uuid4().hex if batch else None
    with interrupt_guard() as stop, ExitStack() as stack:
        tasks = {}
        if combined:
            item = approved[0]
            primary = host.HostJob(item.guest, None, item.estimate, True, plan["node"],
                                   LOG_DIR, batch_id, stack, stop)
            primary.approved = (item.estimate, item.versions)
            tasks["host"] = primary
        halt = Event()

        def stopped():
            return halt.is_set() or bool(stop) or any(
                not t.logging_ok or (batch and t.record.warning) or not t.connected
                for t in tasks.values())

        for item in guest_items:
            tasks[item.guest.name] = GuestJob(item, plan["node"], LOG_DIR, batch_id, stack, stop,
                                              halt_queue=halt.set, stop_dispatch=stopped)

        def job(guest, output):
            return tasks[guest.name if guest else "host"].run(guest, output)

        with dashboard.updates(plan, tasks, stop):
            try:
                report = execution.batch(plan, guests, lock_path=jobs.LOCK, job=job,
                                         emit=lambda name,data: tasks[name].emit(data),
                                         stop_requested=stopped, resources=planner.resources,
                                         finished=lambda row: tasks[row["name"]].finish(row),
                                         workers=settings.limits().updates if batch else 1,
                                         halt_event=halt)
            except execution.LockBusy:
                for task in tasks.values():
                    task.finish(dict(status="busy",exit_code=75))
                return 75
    if any(t.logging_ok and not t.record.warning for t in tasks.values()) and any(
            row["status"] in ("succeeded","failed") for row in report["items"]):
        retention.automatic(LOG_DIR, jobs.LOCK)
    code = int(any(t.outcome != 0 for t in tasks.values())) if batch else tasks[guests[0].name].outcome
    if stopped() or any(row["status"] == "unknown" for row in report["items"]):
        return code or int(batch and any(t.record.warning or not t.logging_ok for t in tasks.values()))
    try:
        review_guests = not combined or not primary.outcome
        if combined and review_guests and primary.observations.get("after", {}).get("flag") is True:
            if code:
                print("  Host reboot deferred. Review incomplete targets first.")
            else:
                with execution.exclusive(jobs.LOCK):
                    decision = host_reboot.review(primary)
                if decision in ("requested", "unverified"):
                    return int(decision == "unverified")
                review_guests = decision == "declined"
        selected = reboots.select([tasks[g.name] for g in guests]) if review_guests else []
        if selected:
            with interrupt_guard() as cancel:
                result = reboots.execute(selected, cancel)
            code = code or result
            if cancel:
                return code or 1
        with execution.exclusive(jobs.LOCK):
            health_error = postupdate.run(tasks.values())
        return code or health_error
    except KeyboardInterrupt:
        print("Post-update review interrupted.")
    except (OSError, ValueError, subprocess.SubprocessError):
        print("Post-update workflow interrupted. Inspect history and guest state before proceeding.")
    return code or 1
