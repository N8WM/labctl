#!/usr/bin/python3 -IB
"""Guest-side refresh receipt. Install alongside apt_probe.py only on enrolled guests."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys

STATE = Path("/run/homelab-apt-preparation")
# Standalone guest install, with both probes under lib/ beside the wrapper directory.
LIB = Path(__file__).resolve().parent
WRAPPER = LIB.parent / "update"
PROBE = LIB / "apt_probe.py"
CONFIG = (Path("/etc/apt"), Path("/etc/machine-id"), Path("/proc/sys/kernel/random/boot_id"),
          WRAPPER, PROBE, Path(__file__).resolve())
INPUTS = (Path("/var/lib/apt/lists"), Path("/var/lib/dpkg/status"),
          Path("/var/lib/dpkg/updates"), Path("/var/lib/apt/extended_states"))


def fingerprint(paths):
    # No package index reads or secret contents. Replacements and in-place
    # changes update inode metadata. Fail closed on unsupported layouts.
    digest = hashlib.sha256()
    def visit(path):
        if path.is_symlink():
            raise ValueError("Unsupported linked APT input")
        s = path.stat()
        if stat.S_ISDIR(s.st_mode):
            for child in sorted(path.iterdir()):
                if path == Path("/var/lib/apt/lists") and child.name in ("lock", "partial"):
                    continue
                visit(child)
        elif stat.S_ISREG(s.st_mode):
            digest.update(repr((str(path), s.st_dev, s.st_ino, s.st_size,
                                s.st_mtime_ns, s.st_ctime_ns)).encode())
        else:
            raise ValueError("Unexpected APT input")
    for path in paths:
        if path == Path("/var/lib/apt/extended_states") and not path.exists():
            continue
        visit(path)
    return digest.hexdigest()


@contextmanager
def locked():
    STATE.mkdir(mode=0o700, exist_ok=True)
    s = STATE.lstat()
    if not stat.S_ISDIR(s.st_mode) or s.st_uid != os.geteuid() or s.st_mode & 0o077:
        raise ValueError("Unsafe preparation directory")
    with (STATE/"lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield STATE/"receipt"


def refresh():
    subprocess.run(["/usr/bin/apt-get", "-o", "APT::Update::Error-Mode=any", "update"],
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, check=True, timeout=300)


def simulate():
    response = subprocess.check_output(["/usr/bin/python3", "-IB", str(PROBE), "guest"],
                                       stdin=subprocess.DEVNULL, timeout=65)
    result = json.loads(response)
    if not isinstance(result, dict) or "error" in result:
        raise ValueError("Guest simulation unavailable")
    return result


def prepare(expected):
    with locked() as path:
        path.unlink(missing_ok=True)
        if hashlib.sha256(WRAPPER.read_bytes()).hexdigest() != expected:
            raise ValueError("Wrapper changed")
        config = fingerprint(CONFIG)
        refresh()
        inputs = fingerprint(INPUTS)
        estimate = simulate()
        if config != fingerprint(CONFIG) or inputs != fingerprint(INPUTS):
            raise ValueError("Inputs changed during preparation")
        result = dict(token=secrets.token_hex(32), estimate=estimate)
        with path.open("x") as f:
            json.dump([hashlib.sha256(result["token"].encode()).hexdigest(), config, inputs], f)
        return result


def consume(token):
    with locked() as path:
        saved, config, inputs = json.loads(path.read_bytes())
        if not re.fullmatch("[a-f0-9]{64}", token) or not secrets.compare_digest(saved, hashlib.sha256(token.encode()).hexdigest()):
            raise ValueError("Unknown preparation")
        path.unlink()
        if config != fingerprint(CONFIG) or inputs != fingerprint(INPUTS):
            raise ValueError("Inputs changed after preparation")


def main(args):
    if os.geteuid() != 0:
        return 1
    os.umask(0o077)
    os.environ.clear()
    os.environ.update(PATH="/usr/sbin:/usr/bin:/sbin:/bin", HOME="/root",
                      LANG="C.UTF-8", DEBIAN_FRONTEND="noninteractive")
    try:
        if len(args) == 2 and args[0] == "prepare":
            print(json.dumps(prepare(args[1])))
        elif len(args) == 2 and args[0] == "consume":
            consume(args[1])
        else:
            return 2
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        print("APT preparation unavailable or changed. Start a new run.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
