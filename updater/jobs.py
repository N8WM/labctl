"""Batch adapters. Confirmed guest maintenance through the CLI."""
from pathlib import Path
import re

from . import checks, execution, planner, qga, transports

LOCK = Path("/run/home-server-update.lock")
HOST = Path(__file__).resolve().with_name("host.sh")
UPDATER = "/usr/local/bin/update"
ANSI = re.compile(rb'\x1b\[[0-9;?]*[ -/]*[@-~]')
MISSING = re.compile(rb"No .+ Installation Found!")


VERIFY_PREPARED = """
set -eu
expected=$1
shift
digest=$(/usr/bin/sha256sum /usr/local/bin/update) || exit 44
if [ "${digest%% *}" != "$expected" ]; then
    echo 'Guest wrapper changed after preview. No upgrade started.' >&2
    exit 44
fi
exec "$@"
"""


def update_argv(guest, executable=UPDATER):
    if guest is None:
        return ["/bin/bash", str(HOST)]
    if guest.transport == "lxc":
        return [executable]
    if guest.transport == "ssh":
        return ["/usr/bin/sudo", "-n", executable]
    if guest.transport == "qga":
        return ["/usr/sbin/runuser", "-u", guest.user, "--", "/usr/bin/sudo", "-n", executable]
    raise ValueError("Unsupported guest type")


def dispatch(guest, argv, emit, timeout):
    if guest is not None:
        if guest.transport == "qga":
            return qga.run(guest, argv, emit, timeout)
        argv = transports.command(guest, argv, timeout)
    return execution.stream(argv, emit, timeout)


def upgrade(guest, emit, *, receipt=None):
    # Preserve the missing-installation guard across chunk boundaries.
    tail = b""
    missing = False

    def observe(data):
        nonlocal tail, missing
        emit(data)
        if not missing:
            window = tail + data
            missing = bool(MISSING.search(ANSI.sub(b"", window)))
            tail = window.rsplit(b"\n", 1)[-1][-8192:]

    argv = update_argv(guest)
    if guest and guest.prepare_sha256:
        if not isinstance(receipt, str) or not re.fullmatch("[a-f0-9]{64}", receipt):
            raise ValueError("Missing preparation receipt")
        if guest.transport == "lxc":
            argv = [*argv, "--prepared", receipt]
        else:
            # Keep sudo permissions exact and receipts out of sudo command logs.
            argv = ["/bin/sh", "-c", 'proof=$1; shift; echo "$proof" | "$@"',
                    "prepared", receipt, *argv, "--prepared"]
        argv = ["/bin/sh", "-c", VERIFY_PREPARED, "verify", guest.prepare_sha256, *argv]
    elif receipt is not None:
        raise ValueError("Unexpected preparation receipt")
    # Only the detached QGA spool has a separate observer. Do not put a kill
    # timer on an attached update process. SSH still detects lost connections.
    timeout = 7200 if guest is not None and guest.transport == "qga" else None
    code = dispatch(guest, argv, observe, timeout)
    if code == 0 and missing:
        emit(b"\nERROR: missing installation reported despite exit 0.\n")
        return 1
    return code


def verify(guest, emit):
    """Exercise the same job transports with check-only payloads, never upgrade."""
    if guest is None:
        status, message = checks.host_check()
        if status != "passed":
            emit(("  " + message + "\n").encode())
        return 0 if status == "passed" else 1
    code = dispatch(guest, checks.probe(guest), emit, 360 if guest.check_files else 30)
    if code:
        _, reason = checks.guest_result(guest, code)
        emit((reason + "\n").encode())
    return code


def trial(guests, targets, *, emit, stop_requested):
    """Internal check-only rehearsal. Revalidate identity immediately before each job."""
    plan = planner.plan(guests, targets)
    return execution.batch(plan, guests, lock_path=LOCK, job=verify, emit=emit,
                           stop_requested=stop_requested, resources=planner.resources)
