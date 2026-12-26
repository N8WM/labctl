"""Validate host and guest health executables. Never run a mirror on the host."""
import json
import subprocess
from pathlib import Path
from . import footprint, transports, trust

from .paths import MIRROR
# Exit codes belong to this adapter. Never interpret a service's own exit
# status as an absent check. Open once and execute the same verified inode.
PROBE_TIMEOUT = 70
HOST_HEALTH = "/usr/local/bin/health"
SCRIPT = trust.PARENTS + """
import subprocess, sys
path = Path(sys.argv[2])
try:
    if sys.argv[3] == "guest":
        check_parents(path, {})
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
except FileNotFoundError:
    sys.exit(20)
except OSError:
    sys.exit(21)
s = os.fstat(fd)
if (not stat.S_ISREG(s.st_mode) or s.st_uid != owner or s.st_mode & 0o6022
        or (sys.argv[3] == "guest" and s.st_nlink != 1)
        or not s.st_mode & 0o111 or not 0 < s.st_size <= 1048576):
    sys.exit(21)
if sys.argv[1] == "capture":
    with os.fdopen(fd, "rb") as f:
        import base64, hashlib
        data = f.read(1048577)
        if os.fstat(fd).st_ctime_ns != s.st_ctime_ns or len(data) != s.st_size:
            sys.exit(21)
        print(hashlib.sha256(data).hexdigest()+":"+base64.b64encode(data).decode("ascii"))
    sys.exit(0)
if sys.argv[1] != "check":
    sys.exit(21)
if len(sys.argv) == 5:
    import hashlib
    with os.fdopen(fd, "rb", closefd=False) as stream:
        actual = hashlib.sha256(stream.read(1048577)).hexdigest()
    if actual != sys.argv[4] or os.fstat(fd).st_ctime_ns != s.st_ctime_ns:
        sys.exit(21)
    os.lseek(fd, 0, os.SEEK_SET)
with subprocess.Popen(["/proc/self/fd/"+str(fd)], pass_fds=(fd,), cwd="/",
                      stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL) as child:
    data = child.stdout.read(3073)
    if len(data) > 3072:
        child.kill()
        sys.exit(22)
    code = child.wait()
if data.lstrip().startswith((b"{", b"[")):
    if code not in (0, 1):
        sys.exit(22)
    sys.stdout.buffer.write(data)
sys.exit(0 if code == 0 else 1)
"""


def command(guest, mode):
    argv = ["/usr/bin/timeout", "-k", "2", "55", "/usr/bin/python3", "-ISB", "-c", SCRIPT, mode,
            HOST_HEALTH if guest is None else footprint.load().health, "host" if guest is None else "guest"]
    if guest is not None and mode == "check":
        expected = guest.expected(footprint.load().health)
        if expected or guest.integrity == "strict":
            argv.append(expected or "unreviewed")
    if guest is not None and guest.transport == "qga":
        argv = ["/usr/sbin/runuser", "-u", guest.user, "--", *argv]
    return argv


def fetch(guest):
    argv = command(guest, "check")
    if guest is not None:
        argv = transports.command(guest, argv, 60)
    proc = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=PROBE_TIMEOUT)
    if guest is None:
        return proc.returncode, proc.stdout
    return transports.result(guest, proc)


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate property")
    return obj


def receipt(data, code):
    # Keep the serialized worker message plus boot markers within one pipe page.
    try:
        if len(data) > 3072 or code not in (0, 1):
            return None
        doc = json.loads(data.decode("utf-8"), object_pairs_hook=unique)
        if (not isinstance(doc, dict) or set(doc) != {"version", "ok", "checks"}
                or type(doc["version"]) is not int or doc["version"] != 1
                or doc["ok"] is not (code == 0) or len(json.dumps(doc)) > 3072):
            return None
        rows = doc["checks"]
        if not isinstance(rows, list) or not 1 <= len(rows) <= 32:
            return None
        names = set()
        for row in rows:
            if (not isinstance(row, dict) or set(row) - {"name", "ok", "reason"}
                    or type(row.get("ok")) is not bool):
                return None
            for key, limit in (("name", 64), ("reason", 160)):
                if key == "reason" and key not in row:
                    continue
                value = row.get(key)
                if (not isinstance(value, str) or not value.strip()
                        or len(value) > limit or not value.isprintable()):
                    return None
            if row["name"] in names:
                return None
            names.add(row["name"])
        if all(row["ok"] for row in rows) == doc["ok"]:
            return doc
    except (ValueError, RecursionError):
        pass
    return None


def failures(doc):
    failed = [r["name"] + (" (" + r["reason"] + ")" if "reason" in r else "")
              for r in doc.get("checks", []) if not r["ok"]]
    return ", ".join(failed[:2]) + (f" and {len(failed)-2} more" if len(failed)>2 else "")


def status(guest, report=None):
    code, data = fetch(guest)
    if guest is None and code in (0, 1) and not data.strip():
        return "invalid"
    if code == 22:
        return "invalid"
    if data.strip() and code in (0, 1):
        doc = receipt(data, code)
        if doc is None:
            return "invalid"
        if report is not None:
            report(doc)
    if code == 20:
        if guest is None or guest.expected(footprint.load().health) or any((MIRROR / guest.name / path).is_file()
                                for path in ("health", footprint.load().health[1:])):
            return "missing"
        return "basic"
    return {0:"ready", 21:"unsafe", 124:"timeout"}.get(code, "failed")
