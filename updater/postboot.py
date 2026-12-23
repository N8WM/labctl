"""Bounded, read-only checks for inventory guests expected after host startup."""
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time

from .paths import CONFIG
from . import backoff, reconcile, health, history, notifications, inventory, pending, planner, recovery, transports, settings

ROOT = Path(__file__).resolve().parents[1]
LOG = Path("/var/log/homelab-updater/boots")
STATES = {0:"ready", 10:"off at boot", 11:"not running", 12:"unreachable",
          13:"service check failed", 14:"health script missing", 15:"unsafe health script",
          16:"inventory mismatch", 17:"configuration unavailable", 18:"probe timed out", 19:"boot changed during checks", 20:"reachable", 21:"invalid health receipt"}
OK = {"ready", "reachable"}
DONE = OK | {"off at boot", "inventory mismatch", "unsafe health script"}


def boot_id(guest):
    cmd = transports.command(guest, ["/bin/cat", "/proc/sys/kernel/random/boot_id"], 10)
    result = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=15)
    code, data = transports.result(guest, result)
    value = data.decode("ascii").strip()
    if code or not pending.BOOT.fullmatch(value):
        raise ValueError("Missing guest boot identity")
    return value


def mark(value):
    print(value, flush=True)


def probe(guest, node):
    kind = "lxc" if guest.transport == "lxc" else "qemu"
    try:
        rows = recovery.api(f"/nodes/{node}/{kind}/{guest.id}/pending")
        if not isinstance(rows, list) or not rows or not all(isinstance(r,dict) and "key" in r for r in rows):
            return 17
        if not any(r["key"]=="digest" and r.get("value") for r in rows):
            return 17
        onboot = [r.get("value") for r in rows if r["key"]=="onboot"]
        if not onboot or onboot == [0]:
            return 10
        if onboot != [1]:
            return 17
        state = planner.decision(guest, planner.resources(), node)
        if state == "mismatch":
            return 16
        if state != "planned":
            return 11
    except recovery.ERRORS:
        return 17
    code = 12
    try:
        mark("running")
        before = boot_id(guest)
        mark(before)
        code = 13
        mark("services")
        result = health.status(guest, lambda doc: mark("receipt " + json.dumps(doc)))
        if result == "basic":
            return 20
        if result != "ready":
            return {"missing":14, "unsafe":15, "timeout":18, "invalid":21}.get(result,13)
        code = 12
        after = boot_id(guest)
        mark(after)
        return 0 if before == after else 19
    except recovery.ERRORS:
        return code


def launch(name):
    return subprocess.Popen([sys.executable, "-IB", str(ROOT/"bin/postboot"), "--probe", name],
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, start_new_session=True)


def cancel(process):
    if process.poll() is None:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    process.wait(timeout=2)


def evidence(row, process, code, elapsed):
    # A worker emits only stage markers, validated receipts and boot IDs. Retain
    # evidence even if a later probe times out or loses management access.
    with process.stdout as stream:
        lines = stream.read(4096).decode("ascii", errors="ignore").splitlines()
    ids = []
    for value in lines:
        if value == "running":
            row.setdefault("running_seen", elapsed)
        elif pending.BOOT.fullmatch(value):
            ids.append(value)
            row.setdefault("management_seen", elapsed)
            if row.get("boot") != value:
                if "boot" in row:
                    row["boot_changes"] = row.get("boot_changes", 0)+1
                row.pop("health", None)
                row["boot"] = value
        elif value.startswith("receipt ") and ids:
            doc = health.receipt(value[8:].encode(), 1 if code == 13 else code)
            if doc is not None:
                row["health"] = doc
            elif code == 0:
                return "invalid health receipt"
        elif value == "services":
            row.pop("health", None)
            row.setdefault("service_check_seen", elapsed)
    if code == 20 and not ids:
        return "management unverified"
    if code == 0 and (len(ids) != 2 or ids[0] != ids[1] or "services" not in lines):
        return "readiness unverified"
    if code == 18 and "services" in lines:
        return "service check timed out"
    return STATES.get(code,"probe failed")


def monitor(names, limit=backoff.LIMIT, start=launch, clock=time.monotonic, sleep=time.sleep, *, retry=True):
    began = clock()
    workers = settings.limits().health
    deadline = began + limit
    waiting = dict.fromkeys(names, began)
    results = {n:dict(state="not checked", attempts=0) for n in names}
    active = {}
    try:
        while active or waiting:
            now = clock()
            for name,(process,expires) in list(active.items()):
                code = process.poll()
                if code is None:
                    if now < expires:
                        continue
                    cancel(process)
                    code = 18
                del active[name]
                row = results[name]
                row["state"] = evidence(row, process, code, round(now-began,1))
                if retry and row["state"] not in DONE:
                    waiting[name] = now + backoff.delay(row["attempts"])
            if now >= deadline:
                break
            for name in sorted(waiting, key=waiting.get):
                if waiting[name] > now or len(active) >= workers:
                    break
                del waiting[name]
                results[name]["attempts"] += 1
                active[name] = (start(name), min(deadline, now+75))
            if active or waiting:
                delay = 0.25 if active else min(waiting.values())-now
                sleep(max(0,min(deadline-now,delay)))
    finally:
        for process,_ in active.values():
            cancel(process)
    return results


def summary(report):
    guests = report["guests"]
    lines = [f"Post-boot recovery   {sum(r['state']=='ready' for r in guests.values())}/{len(guests)} ready"]
    basic = [name for name,row in guests.items() if row["state"]=="reachable"]
    if basic:
        lines.append("  Reachable only   " + ", ".join(basic))
    if report.get("error"):
        lines.append(report["error"])
    for name,row in guests.items():
        if row["state"] in OK:
            continue
        progress = "boot seen" if "boot" in row else "running seen" if "running_seen" in row else ""
        lines.append(f"  {name}   {row['state']}" + (f" ({progress})" if progress else ""))
        detail = health.failures(row.get("health", {}))
        if detail:
            lines.append("    " + detail)
    return "\n".join(lines)


def files():
    return sorted((f for f in LOG.glob("*.json") if pending.BOOT.fullmatch(f.stem)
                   and not f.is_symlink() and f.is_file()),
                  key=lambda f:f.stat().st_mtime_ns,reverse=True)


def display(machine):
    rows = []
    for path in files()[:20]:
        if path.stat().st_size > 262144:
            raise ValueError("Oversized boot history")
        report = json.loads(path.read_bytes())
        if not isinstance(report, dict) or report.get("boot") != path.stem:
            raise ValueError("Boot history mismatch")
        rows.append(report)
    if machine:
        print(json.dumps(rows, indent=2))
    elif not rows:
        print("No boot reports recorded.")
    else:
        for report in rows:
            print(report["at"], summary(report), sep="  ")


def save(report):
    LOG.mkdir(mode=0o700, parents=True, exist_ok=True)
    if LOG.is_symlink() or LOG.stat().st_mode & 0o077 or LOG.stat().st_uid != os.geteuid():
        raise ValueError("Unsafe history directory")
    history.atomic(LOG/(report["boot"]+".json"),report)
    # Historical linkage is optional and must never change the startup verdict.
    try:
        reconcile.apply(LOG.parent)
    except (*reconcile.ERRORS, subprocess.SubprocessError) as exc:
        print(f"Host history reconciliation skipped ({type(exc).__name__}).", file=sys.stderr)
    for path in files()[20:]:
        path.unlink()


def notify(report, guests):
    ids = {g.name: g.id for g in guests}
    issues = []
    for name, row in report["guests"].items():
        if row["state"] in OK:
            continue
        title = f"{name} ({ids[name]})" if name in ids else name
        progress = ("Boot observed." if "boot" in row else
                    "Seen running." if "running_seen" in row else "")
        issues.append(notifications.Issue(title, row["state"],
                      notifications.failed_checks(row.get("health", {})), progress))
    notifications.send(notifications.recovery(socket.gethostname().split(".")[0],
                       len(report["guests"]), issues, startup=True, error=report.get("error")))


def run(record):
    began = time.monotonic()
    guests = []
    report = dict(at=history.now(),boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip(),guests={})
    try:
        guests = inventory.load(CONFIG)
        rows = monitor([g.name for g in guests if g.enabled], retry=record)
        report["guests"] = {n:r for n,r in rows.items() if r["state"]!="off at boot"}
    except (OSError,ValueError,subprocess.SubprocessError):
        report["error"] = "Startup checks could not finish. Check the service journal."
    report["seconds"] = round(time.monotonic()-began,1)
    if record:
        try:
            save(report)
        except (OSError,ValueError):
            report["error"] = "Could not save boot history. Check the service journal."
    message = summary(report)
    print(message, flush=True)
    failed = bool(report.get("error")) or any(r["state"] not in OK for r in report["guests"].values())
    if failed and record:
        notify(report, guests)
    return int(failed)


def main(args):
    if len(args)==2 and args[0]=="--probe":
        guests = inventory.load(CONFIG)
        guest = next((g for g in guests if g.name==args[1] and g.enabled),None)
        if guest is None:
            return 16
        return probe(guest,socket.gethostname().split(".")[0])
    if args in (["--check"],["--record"]):
        from .execution import deployment_guard
        with deployment_guard("/opt/labctl"):
            return run(args==["--record"])
    return 2
