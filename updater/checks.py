"""Only invoke the explicit check mode of reviewed wrappers. Never retry as an update."""
from concurrent.futures import ThreadPoolExecutor, as_completed
import subprocess
from . import backoff, health, transports

# The shell source is constant. Paths, hashes and account names are arguments.
PROBE = """
set -eu
test -f /usr/local/bin/update && test -x /usr/local/bin/update || exit 41
account=$1
shift
if [ "$account" != root ]; then
    test "$(id -un)" = "$account" || exit 42
    sudo -n -l /usr/local/bin/update >/dev/null 2>&1 || exit 43
fi
if [ "$#" -eq 0 ]; then exit 0; fi
while [ "$#" -gt 0 ]; do
    actual=$(sha256sum "/usr/local/bin/$1") || exit 44
    test "${actual%% *}" = "$2" || exit 44
    shift 2
done
if [ "$account" = root ]; then
    exec /usr/bin/timeout 300 /usr/local/bin/update --check-only
fi
exec /usr/bin/timeout 300 sudo -n /usr/local/bin/update --check-only
"""


def probe(guest):
    account = guest.user if guest.transport != "lxc" else "root"
    argv = ["/bin/sh", "-c", PROBE, "preflight", account]
    for name, digest in guest.check_files.items():
        argv.extend([name, digest])
    if guest.transport == "qga":
        argv = ["/usr/sbin/runuser", "-u", account, "--", *argv]
    return argv


def guest_check(guest):
    code = transports.run(guest, probe(guest), 320 if guest.check_files else 20)
    if code:
        reason = {41: "missing or non-executable updater", 42: "unexpected account",
                  43: "sudo permission check failed", 44: "review required: changed or unreadable script",
                  124: "check timed out"}.get(code, f"preflight exited {code}")
        return "failed", reason
    if guest.check_files:
        return "passed", "wrapper check passed"
    return "basic", "connected, executable found"


def host_check():
    audit = subprocess.run(["/usr/bin/dpkg", "--audit"], capture_output=True, timeout=30)
    if audit.returncode or audit.stdout.strip() or audit.stderr.strip():
        return "failed", "inspect dpkg --audit on host"
    return "passed", "package audit clean"


def _check(row, by_name, services, *, post_update=False):
    """Each worker owns one result row. Only the caller writes to the terminal."""
    try:
        target = None if row["name"] == "host" else by_name[row["name"]]
        if post_update:
            # Maintenance already ran preflight. Probe service health only.
            check = ("basic", "")
        elif target is not None:
            check = guest_check(target)
        elif not services:
            check = host_check()
        else:
            # The host receipt already includes the package audit.
            check = ("basic", "")
        if services:
            state = health.status(target, lambda doc: row.update(health=doc))
            if post_update:
                row["health_state"] = state
            detail = health.failures(row.get("health", {}))
            if check[0] == "failed":
                row["status"] = "failed"
                row["detail"] = check[1] + (" - " + detail if detail else "")
                return
            if state == "ready":
                check = "passed", "service health passed"
            elif state == "basic":
                check = "basic", ("reachable only" if post_update else "preflight passed, no health script")
            else:
                check = "failed", "health script " + state + (" - " + detail if detail else "")
    except transports.TransportError as exc:
        check = "unknown", str(exc)
    except subprocess.TimeoutExpired:
        check = "unknown", "transport timeout, completion unverified"
    except OSError:
        check = "unknown", "could not launch local command"
    row["status"], row["detail"] = check


def apply(report, guests, *, services=False, progress=None, post_update=False, deadline=None):
    by_name = {g.name: g for g in guests}
    report["mode"] = "check"
    planned = []
    for row in report["items"]:
        if row["status"] == "planned":
            planned.append(row)
        else:
            row.setdefault("detail", "no check run")

    def run(row):
        if deadline is not None and backoff.expired(deadline):
            row.update(status="unknown", detail="health check window elapsed")
            return
        if progress:
            progress(row["name"], "checking")
        _check(row, by_name, services, post_update=post_update)
        if progress:
            progress(row["name"], row["status"])

    if not services or len(planned) < 2:
        for row in planned:
            run(row)
        return
    pool = ThreadPoolExecutor(max_workers=4)
    try:
        for job in as_completed([pool.submit(run, row) for row in planned]):
            job.result()
    finally:
        pool.shutdown(cancel_futures=True)
