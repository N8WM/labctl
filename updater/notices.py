"""Best-effort interactive release notices. Only the child contacts GitHub."""
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bootstrap import UPSTREAM, version
from updater import terminal

CACHE = Path("/var/cache/labctl")
DAY = 86400
RETRY = 3600
TIMEOUT = 5


def read(name):
    try:
        state = json.loads((CACHE / name).read_bytes())
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def write(name, data):
    with tempfile.TemporaryDirectory(dir=CACHE) as tmp:
        path = Path(tmp) / name
        path.write_text(json.dumps(data) + "\n")
        path.replace(CACHE / name)


def lock(name):
    CACHE.mkdir(mode=0o700, exist_ok=True)
    if CACHE.is_symlink() or CACHE.stat().st_uid != os.geteuid() or CACHE.stat().st_mode & 0o022:
        raise ValueError("Unsafe Labctl cache directory")
    fd = os.open(CACHE / name, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    handle = os.fdopen(fd, "r+")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        raise
    return handle


def recent(timestamp, seconds):
    return isinstance(timestamp, (float, int)) and 0 <= time.time() - timestamp < seconds


def valid(tag):
    try:
        version(tag)
        return True
    except (ValueError, TypeError):
        return False


def due(state):
    return not (recent(state.get("attempt"), RETRY) or
                (valid(state.get("latest")) and recent(state.get("checked"), DAY)))


def refresh(force):
    from bootstrap import release_tag
    with lock("refresh.lock"):
        state = read("release.json")
        if not force and not due(state):
            return
        # Record the attempt first so even a DNS stall or killed child backs off.
        state["attempt"] = time.time()
        write("release.json", state)
        tag = release_tag(UPSTREAM, None)
        write("release.json", dict(latest=tag, checked=time.time()))
        if force:
            print(tag)


def worker(force=False):
    command = [sys.executable, "-IB", str(Path(__file__).resolve()),
               "check" if force else "refresh"]
    opts = dict(stdin=subprocess.DEVNULL, cwd="/", start_new_session=True,
                env={"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8"})
    if not force:
        subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **opts)
        return
    result = subprocess.run(command, capture_output=True, text=True, timeout=TIMEOUT+1, **opts)
    if result.returncode == -signal.SIGALRM:
        raise ValueError(f"Release check timed out after {TIMEOUT} seconds")
    if result.returncode:
        raise ValueError(result.stderr.strip() or "Release check failed")
    tag = result.stdout.strip()
    version(tag)
    return tag


def current(root):
    marker = root / "VERSION"
    if marker.is_file():
        tag = marker.read_text().strip()
        version(tag)
        return tag
    return None


def notify(installed, latest, *, explicit=False):
    if not installed or not valid(latest) or version(latest) <= version(installed):
        return
    if not explicit or interactive_terminal():
        try:
            with lock("notice.lock"):
                state = read("notice.json")
                if not explicit and state.get("version") == latest and recent(state.get("shown"), DAY):
                    return
                write("notice.json", dict(version=latest, shown=time.time()))
        except (OSError, ValueError):
            if not explicit:
                return
    if not explicit:
        print()
    print(terminal.style(f"  Labctl {installed} → {latest} available", "36"))
    print("  Run " + terminal.style("labctl self update", "1") + " to upgrade.")


def check(root):
    installed = current(root)
    latest = worker(force=True)
    if installed and version(installed) < version(latest):
        notify(installed, latest, explicit=True)
    else:
        print("  Installed  " + (installed or "development (unversioned)"))
        print("  Latest     " + latest)
        if installed == latest:
            print("  Up to date.")
    return 0


def interactive_terminal():
    return not os.geteuid() and all(s.isatty() for s in (sys.stdin, sys.stdout, sys.stderr))


def begin(root, opt, managed):
    # Help has no parsed options. Release operations either do their own
    # lookup or can invalidate the installed version during the command.
    if opt and opt.action == "self" and opt.operation in ("check", "update", "rollback", "uninstall"):
        return None
    if (managed or getattr(opt, "json", False)
            or os.environ.get("LABCTL_NO_UPDATE_CHECK") or not interactive_terminal()):
        return None
    installed = current(root)
    if installed and due(read("release.json")):
        worker()
    return installed


def interactive(root, opt, managed, run):
    # Neither hook may mask the actual command's result or exception.
    try:
        installed = begin(root, opt, managed)
    except Exception:
        installed = None
    result = run()
    if installed:
        try:
            notify(installed, read("release.json").get("latest"))
        except Exception:
            pass
    return result


if __name__ == "__main__":
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.alarm(TIMEOUT)
    try:
        refresh(sys.argv[1] == "check")
    except BlockingIOError:
        sys.exit("A release check is already in progress")
    except Exception as exc:
        sys.exit(f"Could not check {UPSTREAM} releases ({exc})")
