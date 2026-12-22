"""Guest-local checks before dispatch. Keep sudo grants tied to exact paths."""
import json

from pathlib import Path

from . import footprint, guest_discovery


class TrustError(ValueError):
    pass


ERRORS = {
    41: "Missing or inaccessible guest file. Check installation and read/execute permissions.",
    44: "Script review required. Check readability and compare the reviewed digests.",
    45: "Unsafe guest path. Check root ownership, write permissions and links up to /.",
}

# Sent as constant source, never loaded from the guest site directory. Check
# from / down before opening anything. Exact sudo paths preclude fd execution.
PARENTS = """
import os, stat
from pathlib import Path

owner = 0

def safe_directory(s):
    return stat.S_ISDIR(s.st_mode) and s.st_uid == owner and not s.st_mode & 0o022

def safe_file(s):
    return (stat.S_ISREG(s.st_mode) and s.st_uid == owner
            and not s.st_mode & 0o6022 and s.st_nlink == 1)

def check_parents(path, seen):
    for parent in reversed(path.parents):
        if parent in seen:
            continue
        s = parent.lstat()
        if not safe_directory(s):
            raise PermissionError
        seen[parent] = s
"""

RECHECK = """
import json, sys
root, expected = json.loads(sys.argv.pop(1))
state, rows = scan(root, set(), safe_directory, safe_file)
if state != "done" or fingerprint(rows) != expected:
    print("Guest files changed or unavailable. Review before retrying.", file=sys.stderr)
    sys.exit(44)
"""

DISPATCH = """
import hashlib, json, sys

def reject(code):
    print(messages[str(code)], file=sys.stderr)
    sys.exit(code)

files, messages, preflight = json.loads(sys.argv[1])
argv = sys.argv[2:]
seen = {}
try:
    for name, executable, digest in files:
        path = Path(name)
        check_parents(path, seen)
        try:
            s = path.lstat()
        except FileNotFoundError:
            # Only an unpinned, absent hook is optional. lstat sees dangling links.
            if name == preflight and digest is None:
                continue
            raise
        if not safe_file(s):
            reject(45)
        if not s.st_mode & 0o400 or (executable and not s.st_mode & 0o100):
            reject(41)
        seen[path] = s
        if digest:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                if not os.path.samestat(s, os.fstat(fd)):
                    reject(45)
                h = hashlib.sha256()
                for chunk in iter(lambda: stream.read(65536), b""):
                    h.update(chunk)
                if h.hexdigest() != digest:
                    reject(44)
    for path, old in seen.items():
        now = path.lstat()
        if (not os.path.samestat(old, now) or old.st_mode != now.st_mode
                or old.st_uid != now.st_uid or (stat.S_ISREG(old.st_mode)
                and old.st_ctime_ns != now.st_ctime_ns)):
            reject(45)
except FileNotFoundError:
    reject(41)
except OSError:
    reject(45)
if preflight and Path(preflight) in seen:
    argv.append(preflight)
os.execv(argv[0], argv)
"""


GUARD = PARENTS + DISPATCH


def guard(guest, argv, *, preflight=False, snapshot=None):
    layout = footprint.load()
    pins = guest.pins()
    files = [(layout.update, True, pins.get(layout.update))]
    commands = guest.commands()
    helpers = (layout.prepare, layout.probe) if guest.fresh_preview else ()
    for path in dict.fromkeys((*pins, *helpers)):
        if path != layout.update:
            files.append((path, path in commands, pins.get(path)))
    if preflight and layout.preflight not in pins:
        files.append((layout.preflight, True, None))
    policy = json.dumps([files, ERRORS, layout.preflight if preflight else None])
    source = GUARD
    args = []
    if snapshot is not None:
        source = Path(guest_discovery.__file__).read_text() + PARENTS + RECHECK + DISPATCH
        args.append(json.dumps([layout.code_root[1:], snapshot]))
    return ["/usr/bin/python3", "-ISB", "-c", source, *args, policy, *argv]
