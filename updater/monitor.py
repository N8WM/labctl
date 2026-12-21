"""Scheduled observations are independent of manual and maintenance reports."""
from datetime import datetime
from pathlib import Path
import json
import os
import tempfile
import time

from scripts import install as site, monitoring, ownership
from . import checks, execution, inventory, notifications, planner, sessions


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
            data = load()
            guests = inventory.load(site.CONFIG)
            report = planner.plan(guests, [])
            if report["error"]:
                raise ValueError(report["error"])
            rows = [row for row in report["items"] if row["status"] == "planned"]
            checks.apply(report, guests, services=True, post_update=True)
            process(data, report["node"], rows, int(time.time()))
    except execution.LockBusy:
        return


def manage(operation):
    if os.geteuid():
        raise ValueError("Run monitor commands as root")
    try:
        with execution.exclusive(site.LOCK):
            return control(operation)
    except execution.LockBusy:
        raise ValueError("Maintenance or monitoring is in progress. Retry when idle.") from None


def control(operation):
    if operation == "disable":
        monitoring.configure(False)
        print("  Monitoring disabled.")
        return 0
    data = load()
    if operation == "enable":
        monitoring.configure(True)
        print("  Monitoring enabled.")
        return 0
    enabled, active = monitoring.inspect_units()
    print("  Timer", "enabled" if enabled else "disabled", "(active)" if active else "(inactive)")
    print("  Last check", datetime.fromtimestamp(data["checked"]) if data["checked"] else "never")
    for item in data["events"]:
        status = "down" if item["confirmed"] else "pending"
        since = datetime.fromtimestamp(item["since"])
        print(" ", status, title(item["key"]), "since", since, item["reason"])
    return 0
