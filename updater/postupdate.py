"""Bounded service checks after maintenance and any guest recovery."""
import subprocess
import sys

from . import backoff, checks, dashboard, notifications, planner, terminal


def run(tasks):
    pending = {t.target.name: t for t in tasks if t.dispatched and t.recovery_status is None}
    if not pending:
        return 0
    node = next(iter(pending.values())).node
    guests = [t.guest for t in pending.values() if t.guest]
    rows = [dict(name=t.target.name, id=t.target.id, transport=t.target.transport,
                 status="planned") for t in pending.values()]
    with dashboard.Dashboard(dict(node=node, items=rows), "HEALTH") as board:
        def progress(name, status):
            # Keep transient failures active until the retry window closes.
            if status in ("checking", "passed", "basic"):
                board.set(name, status)

        deadline = backoff.deadline()
        waiting = rows
        for attempt in backoff.attempts(deadline):
            try:
                resources = planner.resources() if any(r["id"] is not None for r in waiting) else []
            except (OSError, ValueError, subprocess.SubprocessError):
                resources = []
            for row in waiting:
                name = row["name"]
                guest = pending[name].guest
                state = planner.decision(guest, resources, node) if guest else "planned"
                # Never attach a previous attempt's failed receipt to a later result.
                row.pop("health", None)
                row.pop("health_state", None)
                row.update(status=state, attempts=attempt)
                if state != "planned":
                    row["detail"] = "guest state " + state
                    board.set(name, "checking")
            checks.apply(dict(items=waiting), guests, services=True, post_update=True,
                         progress=progress, deadline=deadline)
            retry = []
            for row in waiting:
                state = row["status"]
                if state in ("mismatch", "disabled") or row.get("health_state") == "unsafe":
                    board.set(row["name"], state)
                elif state not in ("passed", "basic"):
                    retry.append(row)
            if not retry:
                break
            waiting = retry

    passed = basic = 0
    issues = []
    for row in rows:
        name = row["name"]
        if row["status"] not in ("passed", "basic", "failed"):
            row["status"] = "unknown"
        try:
            pending[name].record.post_health(row)
        except (OSError, ValueError):
            print(terminal.field(name, "Could not save health result", warning=True))
        if row["status"] == "passed":
            passed += 1
        elif row["status"] == "basic":
            basic += 1
            print(terminal.field(name, "Reachable only"))
        else:
            print(terminal.field(name, row["detail"], warning=True))
            failures = notifications.failed_checks(row.get("health", {}))
            title = f"{name} ({row['id']})" if row["id"] is not None else name
            issues.append(notifications.Issue(title, "service check failed" if failures else
                                              row["detail"], failures))

    counts = [f"{passed} passed"]
    if basic:
        counts.append(f"{basic} reachable only")
    if issues:
        counts.append("1 needs attention" if len(issues) == 1 else f"{len(issues)} need attention")
    print(terminal.field("Health", ", ".join(counts), warning=bool(issues)))
    if issues:
        try:
            notifications.send(notifications.recovery(node, len(rows), issues, post_update=True))
        except (OSError, ValueError, subprocess.SubprocessError):
            print("  Could not submit post-update health email.", file=sys.stderr)
    return int(bool(issues))
