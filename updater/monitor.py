"""Scheduled observations are independent of manual and maintenance reports."""
from datetime import datetime
from pathlib import Path
import json
import os
import socket
import subprocess
import sys
import tempfile
import time

from scripts import install as site, monitoring, ownership
from . import checks, execution, inventory, notifications, planner, sessions, settings, terminal


def observations(row):
    state = row.get("health_state")
    if state is None:
        yield "probe", "", False, "Could not complete the health probe"
        return
    valid = state in ("ready", "failed", "basic")
    yield "probe", "", valid, "" if valid else "Health probe " + state
    if not valid or state == "basic":
        return
    if "health" in row:
        for check in row["health"]["checks"]:
            yield "service", check["name"], check["ok"], check.get("reason", "")
    else:
        yield "script", "", state == "ready", ""


def title(key):
    name, vmid, kind, service = key
    target = name if vmid is None else f"{name} ({vmid})"
    return target + " / " + (service or {"probe": "health probe", "script": "health script"}[kind])


def load():
    path = monitoring.STATE
    ownership.safe_parent(path)
    if not os.path.lexists(path):
        return {"version": 1, "checked": None, "events": []}
    if not monitoring.verified(path, ownership.load(site.BASE)):
        raise ValueError(f"Review unverified monitoring state at {path}")
    data = json.loads(path.read_bytes())
    if data.get("version") != 1:
        raise ValueError("Unsupported monitoring state")
    return data


def save(data):
    path = monitoring.STATE
    with tempfile.TemporaryDirectory(dir=path.parent) as work:
        tmp = Path(work)/"state"
        tmp.write_text(json.dumps(data))
        tmp.chmod(0o600)
        os.replace(tmp, path)
    ownership.record(site.BASE, None, [path])


def process(data, node, rows, now):
    events = {tuple(item["key"]): item for item in data["events"]}
    changes = {}
    for row in rows:
        for kind, service, ok, reason in observations(row):
            key = row["name"], row["id"], kind, service
            item = events.get(key)
            if ok:
                if item and item["sent"]:
                    minutes = max(0, now - item["since"]) // 60
                    changes[key] = notifications.Issue(title(key), "recovered",
                                                       progress=f"Down for about {minutes} min.")
                else:
                    events.pop(key, None)
            elif not item:
                events[key] = dict(key=key, since=now, confirmed=False, sent=False, reason=reason)
            else:
                item.update(confirmed=True, reason=reason)
                if not item["sent"]:
                    changes[key] = notifications.Issue(title(key), "check failed", progress=reason)

    data.update(checked=now, events=list(events.values()))
    save(data)
    if changes:
        notifications.send(notifications.monitoring(node, changes.values()))
        for key in changes:
            if events[key]["sent"]:
                del events[key]
            else:
                events[key]["sent"] = True
        data["events"] = list(events.values())
        save(data)


def scheduled():
    try:
        with execution.deployment_guard(site.BASE), execution.exclusive(site.LOCK):
            session = sessions.snapshot()
            if session is not None and session.get("phase") != "finished":
                return
            if site.unit_state(site.SERVICE)["ActiveState"] not in ("inactive", "failed"):
                return
            settings.limits()
            data = load()
            start = time.monotonic()
            guests = inventory.load(site.CONFIG)
            report = planner.plan(guests, [])
            if report["error"]:
                raise ValueError(report["error"])
            rows = [row for row in report["items"] if row["status"] == "planned"]
            checks.apply(report, guests, services=True)
            data["duration"] = time.monotonic() - start
            process(data, report["node"], rows, int(time.time()))
    except execution.LockBusy:
        return


def manage(operation):
    if os.geteuid():
        raise ValueError("Run monitor commands as root")
    if operation == "test":
        return notify(operation)
    if operation not in ("enable", "disable", "status"):
        raise ValueError("Unknown monitor command")
    try:
        with execution.exclusive(site.LOCK):
            if operation == "status":
                return status()
            if operation == "enable":
                settings.limits()
                load()  # Avoid enabling with an invalid incident record.
            changed = monitoring.configure(operation == "enable")
            print("  Monitoring enabled." if operation == "enable" else "  Monitoring disabled.",
                  flush=True)
    except execution.LockBusy:
        raise ValueError("Maintenance or monitoring is in progress. Retry when idle.") from None
    # Slow mail delivery should not hold the maintenance lock.
    return notify(operation) if changed else 0


def next_time():
    stamp = monitoring.next_check()
    if stamp is None or stamp < int(time.time()):
        return None
    try:
        return datetime.fromtimestamp(stamp).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
    except (ValueError, OverflowError, OSError):
        return None


def notify(operation):
    try:
        node = socket.gethostname().split(".")[0]
        scheduled = next_time() if operation == "enable" else None
        notifications.send(notifications.monitor_notice(node, operation, scheduled))
    except (OSError, ValueError, subprocess.SubprocessError):
        if operation == "test":
            print("  Could not submit test email.", file=sys.stderr)
            return 1
        print(terminal.style("  Warning: Could not send confirmation email.", "33",
                             stream=sys.stderr), file=sys.stderr)
    else:
        if operation == "test":
            print("  Test email submitted.")
    return 0


def status():
    data = load()
    enabled, active = monitoring.inspect_units()
    timer = ("enabled" if enabled else "disabled") + (" (active)" if active else " (inactive)")
    print(terminal.field("Timer", timer, warning=enabled != active))
    try:
        settings.limits()
    except ValueError as error:
        print(terminal.field("Settings", str(error), warning=True))
    last = "never"
    if data["checked"]:
        last = str(datetime.fromtimestamp(data["checked"]))
        if "duration" in data:
            last += f" ({data['duration']:.1f}s)"
    print(terminal.field("Last check", last))
    if active:
        print(terminal.field("Next check", next_time() or "unavailable"))
    if not data["checked"] and not data["events"]:
        return 0
    down = sum(item["confirmed"] for item in data["events"])
    pending = len(data["events"]) - down
    counts = []
    if down:
        counts.append(f"{down} confirmed")
    if pending:
        counts.append(f"{pending} pending")
    print(terminal.field("Incidents", ", ".join(counts) or "none", warning=bool(counts)))
    for item in data["events"]:
        label = "down" if item["confirmed"] else "pending"
        since = datetime.fromtimestamp(item["since"])
        print(" ", label, title(item["key"]), "since", since, item["reason"])
    return 0
