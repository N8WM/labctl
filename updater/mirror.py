"""Private Git working tree. Never stage, commit or execute its contents."""
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
import os
import re
import stat
import subprocess
import tempfile

from . import guest_discovery as probe
from .capture_patterns import parts_of


@dataclass(frozen=True)
class Change:
    path: str
    before: bytes | None
    after: bytes


def check(path, directory=True):
    info = path.lstat()
    kind = stat.S_ISDIR(info.st_mode) if directory else (
        stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= probe.MAX_FILE)
    if not kind or info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise ValueError("Unsafe mirror path")


def repository(root):
    if root.resolve(strict=True) != root.absolute():
        raise ValueError("Unsafe mirror root")
    check(root)
    repo = root
    if root.name == "guests" and not os.path.lexists(root/".git"):
        repo = root.parent
        check(repo)
    check(repo/".git")


def git(root, *args, data=None):
    return subprocess.run(["git", "--no-optional-locks", "--literal-pathspecs",
                           "-C", str(root), *args], input=data, capture_output=True,
                          timeout=10, check=True).stdout


def destination(root, relative, create=False):
    parts = parts_of("/" + relative)
    if (len(parts) < 2 or not re.fullmatch(r"[a-z][a-z0-9_-]*", parts[0])
            or not relative.isprintable() or
            any(probe.protected(parts[1:i]) for i in range(2, len(parts)+1))):
        raise ValueError("Unsafe destination")
    current = root
    for part in parts[:-1]:
        current /= part
        if create:
            current.mkdir(mode=0o700, exist_ok=True)
        try:
            check(current)
        except FileNotFoundError:
            break
        if os.path.lexists(current/".git"):
            raise ValueError("Nested repository")
    return root/relative


def read(root, relative):
    path = destination(root, relative)
    try:
        check(path, False)
    except FileNotFoundError:
        return None
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        data = f.read(probe.MAX_FILE + 1)
    if len(data) > probe.MAX_FILE:
        raise ValueError("Oversized mirror file")
    return data


def clean(root, relative, before):
    if before is None:
        ignored = subprocess.run(["git", "-C", str(root), "check-ignore", "-q", "--", relative],
                                 capture_output=True, timeout=10)
        if ignored.returncode != 1:
            raise ValueError("Check Git ignore rules")
    if git(root, "status", "--porcelain", "--ignored", "--untracked-files=all", "--", relative):
        raise ValueError("Local edits or ignored destination")
    # Also catch assume-unchanged, filters and sparse checkouts.
    index = git(root, "ls-files", "--stage", "-z", "--", relative)
    if before is None:
        if not index:
            return
    elif index.count(b"\0") == 1 and index.split()[1] == git(
            root, "hash-object", "--stdin", data=before).strip():
        return
    raise ValueError("Mirror differs from index")


def apply(root, changes):
    """Prepare every file before publishing any. Atomic per destination."""
    repository(root)
    staged = []
    with ExitStack() as stack:
        for item in changes:
            path = destination(root, item.path, create=True)
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
                stack.callback(Path(f.name).unlink, missing_ok=True)
                f.write(item.after)
                f.flush()
                os.fsync(f.fileno())
            staged.append((item, f.name, path))
        for item, _, _ in staged:
            if read(root, item.path) != item.before:
                raise ValueError("Mirror changed during review")
            clean(root, item.path, item.before)
        for done, (item, temp, path) in enumerate(staged):
            try:
                if read(root, item.path) != item.before:
                    raise ValueError("Mirror changed during write")
                os.replace(temp, path)
            except (OSError, ValueError, KeyboardInterrupt) as exc:
                raise ValueError(f"Capture interrupted at {item.path}. "
                                 f"{done} of {len(staged)} replacements confirmed. "
                                 "Check git status before retrying.") from exc
