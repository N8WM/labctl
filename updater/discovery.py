"""Read-only evidence and separate, explicit content transfers."""
from dataclasses import dataclass
import base64
import hashlib
import json
from pathlib import Path
import re
import socket
import subprocess

from . import execution, footprint, guest_discovery as probe, planner, transports, trust
from .capture_patterns import parts_of

REQUEST_LIMIT = 64 * 1024
REPLY_LIMIT = 512 * 1024
TIMEOUT = 30


@dataclass(frozen=True)
class Entry:
    path: str
    state: str
    candidate: bool
    mode: int | None = None
    size: int | None = None
    sha256: str | None = None


@dataclass(frozen=True)
class Report:
    state: str
    entries: tuple[Entry, ...] = ()


def _command(guest, root, exact, fetch=False):
    request = json.dumps([root, sorted(exact), fetch], ensure_ascii=True)
    if len(request) > REQUEST_LIMIT or len(exact) > probe.MAX_ENTRIES:
        raise probe.Limit
    source = trust.PARENTS + Path(probe.__file__).read_text() + """
import json, sys, base64
root, exact, fetch = json.loads(sys.argv[1])
data = bytearray() if fetch else None
result = scan(root, set(exact), safe_directory, safe_file, data)
if fetch:
    if result[0] != "done" or result[1][0][1][0] != "ok":
        sys.exit(1)
    screen(data)
    print(json.dumps([result, base64.b64encode(data).decode()]))
else:
    print(json.dumps(result))
"""
    args = ["/usr/bin/timeout", "-k", "2", str(TIMEOUT), "/usr/bin/python3", "-ISB",
            "-c", source, request]
    if guest.transport == "qga":
        args = ["/usr/sbin/runuser", "-u", guest.user, "--", *args]
    return transports.command(guest, args, TIMEOUT + 5)


def _decode(raw, policy, root, exact, commands):
    doc = json.loads(raw.decode("utf-8"))
    if doc == ["limit", []]:
        return Report("limit")
    if (type(doc) is not list or len(doc) != 2 or doc[0] != "done"
            or type(doc[1]) is not list or len(doc[1]) > probe.MAX_ENTRIES):
        raise ValueError
    result = {}
    total = 0
    for row in doc[1]:
        if type(row) is not list or len(row) != 2:
            raise ValueError
        path, evidence = row
        if (not isinstance(path, str) or not path.isprintable() or path in result
                or not (path in exact or path == root or path.startswith(root + "/"))
                or type(evidence) is not list or not evidence):
            raise ValueError
        parts = parts_of("/" + path)
        state = evidence[0]
        if state == "ok":
            _, mode, size, digest = evidence
            if (path == root or type(mode) is not int or not 0 <= mode <= 0o777
                    or mode & 0o022 or type(size) is not int or not 0 <= size <= probe.MAX_FILE
                    or not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest)
                    or probe.protected(parts)):
                raise ValueError
            total += size
            if total > probe.MAX_TOTAL:
                raise ValueError
            if not mode & 0o400 or (path in commands and not mode & 0o100):
                result[path] = Entry(path, "unsafe", False, mode, size)
            else:
                result[path] = Entry(path, state, policy.candidate("/" + path), mode, size, digest)
        elif len(evidence) == 1 and state in ("absent", "excluded", "unsafe", "changed", "inaccessible"):
            result[path] = Entry(path, state, False)
        else:
            raise ValueError
    if not exact.issubset(result):
        raise ValueError
    complete = all(e.state in ("ok", "absent", "excluded") for e in result.values())
    return Report("complete" if complete else "incomplete", tuple(result[k] for k in sorted(result)))


def discover(guest, policy):
    """Pass a Selection from capture_policy.load(full_inventory)[guest.name]."""
    if not guest.enabled:
        return Report("disabled")
    layout = footprint.load()
    if policy.code_root != layout.code_root:
        raise ValueError("Capture policy does not match the release")
    root = layout.code_root[1:]
    commands = {layout.update, layout.health, layout.preflight, layout.prepare}
    commands.update(layout.command(name) for name in guest.check_files)
    paths = policy.exact | commands | {layout.probe}
    exact = set()
    for path in paths:
        parts_of(path)
        exact.add(path[1:])
    reply = _exchange(guest, root, exact)
    if isinstance(reply, Report):
        return reply
    try:
        return _decode(reply, policy, root, exact, {p[1:] for p in commands})
    except (ValueError, RecursionError):
        return Report("invalid")


def fetch(guest, policy, entry):
    """Reopen one approved file and bind its bytes to the earlier scan."""
    path = "/" + entry.path
    parts_of(path)
    if (not entry.candidate or entry.state != "ok" or not policy.candidate(path)
            or not entry.path.isprintable() or not guest.enabled):
        raise ValueError("Ineligible capture")
    root = policy.code_root[1:]
    exact = {entry.path}
    reply = _exchange(guest, root, exact, fetch=True)
    try:
        if isinstance(reply, bytes):
            doc, payload = json.loads(reply)
            report = _decode(json.dumps(doc).encode(), policy, root, exact, set())
            data = base64.b64decode(payload, validate=True)
            if (report.entries == (entry,) and len(data) == entry.size
                    and hashlib.sha256(data).hexdigest() == entry.sha256):
                probe.screen(data)
                return data
    except (TypeError, RecursionError, ValueError):
        pass
    raise ValueError("Check access, content safety and transfer integrity")


def _exchange(guest, root, exact, fetch=False):
    limit = 2 * probe.MAX_FILE if fetch else REPLY_LIMIT
    buf = bytearray()

    def collect(data):
        if len(buf) + len(data) > limit:
            raise probe.Limit
        buf.extend(data)

    try:
        state = planner.decision(guest, planner.resources(), socket.gethostname().split(".")[0])
        if state != "planned":
            return Report("offline" if state == "stopped" else state)
        cmd = _command(guest, root, exact, fetch)
        code = execution.stream(cmd, collect, TIMEOUT + 10)
        code, raw = transports.result(guest, subprocess.CompletedProcess(cmd, code, bytes(buf)))
        if code:
            return Report("timeout" if code == 124 else "unavailable")
        return raw
    except probe.Limit:
        return Report("limit")
    except subprocess.TimeoutExpired:
        return Report("timeout")
    except (OSError, subprocess.SubprocessError, transports.TransportError):
        return Report("unavailable")
    except (ValueError, RecursionError):
        return Report("invalid")
