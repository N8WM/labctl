"""Only invoke the explicit check mode of reviewed wrappers. Never retry as an update."""
from concurrent.futures import ThreadPoolExecutor, as_completed
import subprocess
from . import backoff, health, transports

# The shell source is constant. Paths, hashes and account names are arguments.
PROBE = """
set -eu
test -f /usr/local/bin/update && test -x /usr/local/bin/update || exit 41
account=$1
mode=$2
shift 2
if [ "$account" != root ]; then
    test "$(id -un)" = "$account" || exit 42
    sudo -n -l /usr/local/bin/update >/dev/null 2>&1 || exit 43
fi
while [ "$#" -gt 0 ]; do
    actual=$(sha256sum "/usr/local/bin/$1") || exit 44
    test "${actual%% *}" = "$2" || exit 44
    shift 2
done
[ "$mode" = reviewed ] || exit 0
if [ "$account" = root ]; then
    exec /usr/bin/timeout 300 /usr/local/bin/update --check-only
fi
exec /usr/bin/timeout 300 sudo -n /usr/local/bin/update --check-only
"""


def probe(guest):
    account = guest.user if guest.transport != "lxc" else "root"
    # A fresh-preview pin verifies identity only. It never authorizes --check-only.
    mode = "reviewed" if guest.check_files else "basic"
    argv = ["/bin/sh", "-c", PROBE, "preflight", account, mode]
    if guest.prepare_sha256 and not guest.check_files:
        argv.extend(["update", guest.prepare_sha256])
    for name, digest in guest.check_files.items():
        argv.extend([name, digest])
    if guest.transport == "qga":
        argv = ["/usr/sbin/runuser", "-u", account, "--", *argv]
    return argv


def guest_check(guest):
    code = transports.run(guest, probe(guest), 320 if guest.check_files else 20)
    return guest_result(guest, code)


def guest_result(guest, code):
    if code:
        reason = {41: "missing or non-executable updater", 42: "unexpected account",
                  43: "sudo permission check failed", 44: "review required: changed or unreadable script",
                  124: "check timed out"}.get(code, f"preflight exited {code}")
        return "failed", reason
    if guest.check_files:
        return "passed", "wrapper check passed"
    return "basic", "updater accessible, no check-only run"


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
            row.update(status="unknown", detail="health check window elapsed")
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
    pool = ThreadPoolExecutor(max_workers=4)
    try:
        for job in as_completed([pool.submit(run, row) for row in planned]):
            job.result()
    finally:
        pool.shutdown(cancel_futures=True)
