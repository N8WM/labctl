"""Guest-local checks before dispatch. Keep sudo grants tied to exact paths."""
import json

BIN = "/usr/local/libexec/labctl"
HEALTH = BIN + "/health"
UPDATER = BIN + "/update"
PREFLIGHT = BIN + "/preflight"
LIB = BIN + "/lib"
HELPER = LIB + "/guest_prepare.py"
APT_PROBE = LIB + "/apt_probe.py"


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

def check_parents(path, seen):
    for parent in reversed(path.parents):
        if parent in seen:
            continue
        s = parent.lstat()
        if not stat.S_ISDIR(s.st_mode) or s.st_uid != owner or s.st_mode & 0o022:
            raise PermissionError
        seen[parent] = s
"""

GUARD = PARENTS + """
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
        if (not stat.S_ISREG(s.st_mode) or s.st_uid != owner or s.st_mode & 0o6022
                or s.st_nlink != 1):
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


def guard(guest, argv, *, preflight=False):
    files = [(UPDATER, True, guest.prepare_sha256 or guest.check_files.get("update"))]
    files.extend((BIN + "/" + name, True, digest)
                 for name, digest in guest.check_files.items() if name != "update")
    if guest.prepare_sha256:
        files.extend([(HELPER, True, None), (APT_PROBE, False, None)])
    if preflight and "preflight" not in guest.check_files:
        files.append((PREFLIGHT, True, None))
    policy = json.dumps([files, ERRORS, PREFLIGHT if preflight else None])
    return ["/usr/bin/python3", "-ISB", "-c", GUARD, policy, *argv]
