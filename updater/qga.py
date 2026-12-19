"""One transient unit per QGA job. Lost acknowledgements never resubmit work."""
import base64
import json
import re
import subprocess
import time
import uuid

from . import transports


def request(guest, *argv):
    try:
        proc = subprocess.run(transports.command(guest, argv, 15),
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=25)
    except subprocess.TimeoutExpired:
        return None
    if proc.returncode:
        return None
    reply = json.loads(proc.stdout)
    if not isinstance(reply, dict):
        raise ValueError("Invalid QGA reply")
    if reply.get("exited") != 1:
        return None
    if type(reply.get("exitcode")) is not int or reply.get("signal"):
        raise ValueError("Unconfirmed guest process exit")
    return reply


WORKER = """
umask 077
dir=$1
shift
mkdir "$dir" || exit 125
"$@" >"$dir/output" 2>&1
rc=$?
printf '%s' "$rc" >"$dir/result.tmp" && mv "$dir/result.tmp" "$dir/result"
exit "$rc"
"""
CHUNK = 192 * 1024
POLL = """
set -eo pipefail
test -f "$1/output" || exit 121
# Observe completion BEFORE measuring the file to include all final bytes.
rc=running
if test -f "$1/result"; then rc=$(cat "$1/result"); fi
size=$(stat -c %s "$1/output")
printf '%s %s' "$size" "$rc" >&2
if (( size > $2 )); then
    dd if="$1/output" iflag=skip_bytes,count_bytes skip="$2" count="$3" bs=65536 status=none | base64 -w0
fi
"""


def read_chunk(status, offset):
    if status.get('out-truncated') or status.get('err-truncated'):
        raise ValueError('Truncated guest output')
    match = re.fullmatch(r'([0-9]+) (running|[0-9]{1,3})', status.get('err-data', ''))
    if not match:
        raise ValueError('Invalid guest output header')
    size = int(match[1])
    code = None if match[2] == 'running' else int(match[2])
    if code is not None and code > 255:
        raise ValueError('Invalid worker exit status')
    chunk = base64.b64decode(status.get('out-data', ''), validate=True)
    # The running worker can append during dd. Use the actual byte count.
    if size < offset or not min(CHUNK, size - offset) <= len(chunk) <= CHUNK:
        raise ValueError('Inconsistent guest output length')
    if code is not None and offset + len(chunk) > size:
        raise ValueError('Guest output changed after completion')
    return chunk, code if offset + len(chunk) == size else None


def observe(guest, argv, emit, timeout):
    name = "guest-update-" + uuid.uuid4().hex
    folder = "/run/" + name
    emit(f"Observing {name}.service in VM {guest.id}\n".encode())
    # Leave shell parameter expressions intact, including the digest comparison.
    launch = request(guest, "/usr/bin/systemd-run", "--no-block", "--collect",
                     "--expand-environment=no", "--description=Maintenance " + name,
                     "--unit=" + name, "/bin/sh", "-c", WORKER, "worker", folder, *argv)
    if launch is not None and (launch.get("signal") or launch.get("exitcode") != 0):
        raise ValueError("Unit launch unconfirmed")
    # A lost start acknowledgement must never trigger a second launch.
    deadline = time.monotonic() + timeout
    offset = missing = 0
    delay = 0
    while time.monotonic() < deadline:
        time.sleep(delay)
        status = request(guest, '/bin/bash', '-c', POLL, 'poll', folder, str(offset), str(CHUNK))
        delay = 1
        if status is None:
            delay = 4
            continue
        if status.get('exitcode') == 121 and not offset and missing < 8:
            missing += 1
            delay = 4
            continue
        if status.get('exitcode') != 0 or status.get('signal'):
            raise ValueError(f'No readable output. Inspect {name}.service and {folder}')
        chunk, code = read_chunk(status, offset)
        if chunk:
            emit(chunk)
            offset += len(chunk)
        if code is not None:
            break
        if len(chunk) == CHUNK:
            delay = 0
    else:
        raise ValueError(f'Observation timed out. Check {name}.service before retrying')

    # A cleanup fault must not invalidate a verified result or cause a relaunch.
    try:
        cleaned = request(guest, "/bin/sh", "-c",
                          'unlink "$1/output" && unlink "$1/result" && rmdir "$1"',
                          "cleanup", folder)
    except (ValueError, OSError):
        cleaned = None
    if not cleaned or cleaned.get("exitcode") != 0:
        emit(f"Warning: inspect temporary output at {folder}\n".encode())
    return code


def run(guest, argv, emit, timeout=7200):
    try:
        return observe(guest, argv, emit, timeout)
    except (ValueError, TypeError, OSError, subprocess.SubprocessError):
        emit(b"Guest completion unverified. Inspect the unit before retrying.\n")
        return None
