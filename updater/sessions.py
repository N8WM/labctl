"""Interactive maintenance sessions. No session operation dispatches a guest."""
import json
import os
import re
import subprocess
import sys

TMUX = ["/usr/bin/tmux", "-L", "homelab-updater-dev", "-f", "/dev/null"]
NAME = "trial"
TARGET = "=" + NAME


def snapshot():
    # list-sessions returns no server when no managed session has been created.
    result = subprocess.run([*TMUX, "list-sessions", "-F",
        "#{session_name} #{@target} #{@phase} #{@result} #{session_attached}"],
        capture_output=True, text=True, timeout=5, env={**os.environ, "LC_ALL": "C"})
    if result.returncode:
        if "no server running" in result.stderr or "No such file or directory" in result.stderr:
            return None
        raise ValueError("Cannot query the Labctl tmux server")
    for line in result.stdout.splitlines():
        if not line.startswith(NAME + " "):
            continue
        _, guest, phase, code, count = line.split(" ")
        return dict(target=guest if re.fullmatch(r"[a-z][a-z0-9_-]*", guest) else None,
                    phase=phase if phase in ("confirm", "running", "finished") else "unknown",
                    exit_code=int(code) if re.fullmatch(r"[0-9]{1,3}", code) else None,
                    attached=int(count))
    return None


def status(machine):
    state = snapshot()
    if machine:
        print(json.dumps(dict(session=state)))
    elif state is None:
        print("No managed session. See labctl history for recorded runs.")
    else:
        print(f"{state['target'] or '?'}  {state['phase']}  attached clients {state['attached']}")
        if state["exit_code"] is not None:
            print(f"Run exit {state['exit_code']}")
        print("Use labctl attach from outside tmux to reconnect.")
    return 0


def interactive():
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError("Session requires an interactive terminal")


def attach():
    interactive()
    if os.environ.get("TMUX"):
        raise ValueError("Use labctl attach from outside tmux")
    if snapshot() is None:
        print("No managed session to attach to.", file=sys.stderr)
        return 1
    return client(["attach-session", "-t", TARGET])


def client(args):
    # The private server runs detach-client -E through its default shell.
    # A non-login shell would discard the worker's exit status.
    code = subprocess.call([*TMUX, *args], env={**os.environ, "SHELL": "/bin/sh"})
    # detach-client -E hands back the worker exit directly. A plain detach
    # returns zero, so only that case needs a lookup to distinguish a live job.
    if code:
        return code
    try:
        state = snapshot()
    except ValueError:
        # The last client may have raced server teardown. Retry only the
        # read, once. A persistent query failure must still surface.
        state = snapshot()
    if state is not None and state["phase"] != "finished":
        print("Session remains open. Use labctl status or labctl attach. Detaching does not confirm success.")
        return 75
    if state and state["exit_code"] is not None:
        return state["exit_code"]
    return code


def scope(names):
    return "combined" if not names else "guests" if len(names) > 1 else names[0]


def start(root, guests, *targets):
    from . import single
    interactive()
    names = list(targets)
    if names and names not in (["guests"], ["host"]):
        enabled = {g.name for g in guests if g.enabled}
        if len(names) != len(set(names)) or not set(names) <= enabled:
            raise ValueError("Select host, guests, or distinct enabled guest names")
    if os.environ.get("TMUX"):
        if snapshot() is not None:
            raise ValueError("A managed session exists. Use labctl attach from outside tmux")
        # Preserve the caller's own tmux session and the direct return code.
        return single.run_targets(guests, names)
    # -A resolves concurrent starts atomically, ignoring the new command if
    # that session exists. Pass argv directly, never a shell command string.
    return client(["new-session", "-A", "-s", NAME, "-n", scope(names),
                   "/usr/bin/python3", "-IB", str(root / "updater/sessions.py"), *names])


def phase(value, **fields):
    # Use the worker's own socket and session. Display metadata is advisory.
    args = ["/usr/bin/tmux"]
    for key, text in {**fields, "phase": value}.items():
        if len(args) > 1:
            args.append(";")
        args.extend(["set-option", "-t", NAME, "@" + key, str(text)])
    try:
        subprocess.run(args, timeout=5, check=True, capture_output=True)
    except (OSError, subprocess.SubprocessError):
        print("Warning: session status unavailable.", file=sys.stderr)


def worker(root, *names):
    from updater import cli
    if not os.environ.get("TMUX"):
        raise ValueError("Missing tmux context")
    phase("confirm", target=scope(names))
    code = cli.main(root, ["update", *names], managed=True)
    phase("finished", result=code)
    if code:
        print(f"  Session ended with exit {code}.")
    try:
        input("\n  Press Enter to close. ")
    except (EOFError, KeyboardInterrupt):
        pass
    # tmux normally returns the client status. Hand back the worker result
    # to attached terminals on dismissal, even if the original client left.
    if type(code) is int and 0 <= code <= 255:
        subprocess.run(["/usr/bin/tmux", "detach-client", "-s", NAME, "-E", f"exit {code}"],
                       capture_output=True, timeout=5)
    return code


if __name__ == "__main__":
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    sys.exit(worker(root, *sys.argv[1:]))
