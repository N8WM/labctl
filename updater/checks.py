"""Shared maintenance readiness and independent service checks."""
from concurrent.futures import ThreadPoolExecutor, as_completed
import subprocess
from . import backoff, footprint, health, transports, trust, settings

# A manual probe distinguishes basic readiness. Jobs only accept exit zero.
BASIC = 46
PROBE = """
set -eu
account=$1
basic=$2
wrapper=$3
if [ "$account" != root ]; then
    test "$(/usr/bin/id -un)" = "$account" || exit 42
    /usr/bin/sudo -n -l "$wrapper" >/dev/null 2>&1 || exit 43
fi
[ "$#" -eq 4 ] || exit "$basic"
hook=$4
set -- "$hook"
if [ "$account" != root ]; then
    set -- /usr/bin/sudo -n -- "$hook"
fi
# Keep hook exit codes separate from guard and discovery results.
/usr/bin/timeout -k 5 300 "$@" </dev/null || {
    rc=$?
    [ "$rc" -ne 124 ] || exit 124
    exit 47
}
"""


def probe(guest, *, manual=False, snapshot=None):
    account = guest.user if guest.transport != "lxc" else "root"
    args = ["/bin/sh", "-c", PROBE, "preflight", account, str(BASIC if manual else 0), footprint.load().update]
    argv = trust.guard(guest, args, preflight=True, snapshot=snapshot)
    if guest.transport == "qga":
        argv = ["/usr/sbin/runuser", "-u", account, "--", *argv]
    return argv


def guest_check(guest):
    snapshot = None
    if guest.integrity == "strict":
        from . import review
        snapshot = review.inspect(guest).snapshot
        if not snapshot:
            return "failed", "guest file review required"
    code = transports.run(guest, probe(guest, manual=True, snapshot=snapshot), 320)
    return guest_result(code)


def guest_result(code):
    if code == BASIC:
        return "basic", "updater accessible, no preflight script"
    if code:
        reason = {**trust.ERRORS, 42: "unexpected account",
                  43: "sudo permission check failed",
                  47: "guest preflight failed, check prerequisites and execution permissions",
                  124: "check timed out"}.get(code, f"preflight exited {code}")
        return "failed", reason
    return "passed", "guest preflight passed"


def host_check():
    audit = subprocess.run(["/usr/bin/dpkg", "--audit"], capture_output=True, timeout=30)
    if audit.returncode or audit.stdout.strip() or audit.stderr.strip():
        return "failed", "inspect dpkg --audit on host"
    return "passed", "package audit clean"


def service_check(target, row):
    state = health.status(target, lambda doc: row.update(health=doc))
    row["health_state"] = state
    if state == "ready":
        return "passed", "service health passed"
    if state == "basic":
        return "basic", "reachable only"
    detail = health.failures(row.get("health", {}))
    return "failed", "health script " + state + (" - " + detail if detail else "")


def _check(row, by_name, services, node):
    """Each worker owns one result row. Only the caller writes to the terminal."""
    try:
        target = None if row["name"] == "host" else by_name[row["name"]]
        if services:
            check = service_check(target, row)
        elif target is not None:
            check = guest_check(target)
        else:
            from .host import local_node
            check = host_check() if local_node(node) else ("failed", "run as root on the local Proxmox node")
    except transports.TransportError as exc:
        check = "unknown", str(exc)
    except subprocess.TimeoutExpired:
        check = "unknown", "transport timeout, completion unverified"
    except OSError:
        check = "unknown", "could not launch local command"
    row["status"], row["detail"] = check


def apply(report, guests, *, services=False, progress=None, deadline=None):
    by_name = {g.name: g for g in guests}
    report["mode"] = "check" if services else "preflight"
    planned = []
    for row in report["items"]:
        if row["status"] == "planned":
            planned.append(row)
        else:
            row.setdefault("detail", "no check run")

    def run(row):
        if deadline is not None and backoff.expired(deadline):
            row.update(status="unknown", detail="health check window elapsed", deferred=True)
            return
        if progress:
            progress(row["name"], "checking")
        _check(row, by_name, services, report.get("node"))
        if progress:
            progress(row["name"], row["status"])

    if len(planned) < 2:
        for row in planned:
            run(row)
        return
    pool = ThreadPoolExecutor(max_workers=settings.limits().health)
    try:
        for job in as_completed([pool.submit(run, row) for row in planned]):
            job.result()
    finally:
        pool.shutdown(cancel_futures=True)
