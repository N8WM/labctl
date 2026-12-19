"""Local single-run retention. Never contact a guest or follow a stored path."""
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import stat
import sys

from . import execution, history, reconcile

RUN = re.compile(r"[0-9]{8}T[0-9]{6}Z-([a-z][a-z0-9_-]*)-[a-z0-9_]+[.]run")


@dataclass(frozen=True)
class Policy:
    max_age_days: int = 30
    max_size_mb: int = 250
    min_runs: int = 10


@dataclass(frozen=True)
class Run:
    path: Path
    guest: str
    vmid: int | None
    finished: datetime
    size: int
    dispatched: bool
    identity: tuple
    session: str
    attempted: bool


def checked(path, directory=False):
    s = path.lstat()
    kind = stat.S_ISDIR(s.st_mode) if directory else stat.S_ISREG(s.st_mode) and s.st_nlink == 1
    if not kind or s.st_uid != os.geteuid() or s.st_mode & 0o077:
        raise ValueError("Unexpected history ownership, type or permissions")
    return s


def metadata(path):
    if checked(path).st_size > 65536:
        raise ValueError("Oversized metadata")
    data = json.loads(path.read_bytes())
    if not isinstance(data, dict):
        raise ValueError("Unexpected metadata")
    return data


def inspect(folder, now):
    """Require the exact writer layout, matching IDs and a final confirmed result."""
    match = RUN.fullmatch(folder.name)
    if not match:
        raise ValueError("Unrecognized run")
    name = match[1]
    job = folder / name
    root_stat = checked(folder, True)
    checked(job, True)
    top = {"manifest.json", "events.jsonl", "summary.json"}
    files = {"output.log", "result.json"}
    linked = name == "host" and (job / "recovery.json").is_file()
    if linked:
        files.add("recovery.json")
    if set(os.listdir(folder)) != top | {name} or set(os.listdir(job)) != files:
        raise ValueError("Incomplete or unexpected run contents")
    size = sum(checked(folder / key).st_size for key in top)
    size += sum(checked(job / key).st_size for key in files)
    manifest = metadata(folder / "manifest.json")
    result = metadata(job / "result.json")
    summary = metadata(folder / "summary.json")
    ids = dict(schema=1, run_id=folder.stem, job_id=name)
    valid_id = type(manifest.get("vmid")) is int
    if name == "host":
        valid_id = (manifest.get("transport") == "local" and "vmid" in manifest
                    and manifest["vmid"] is None)
    if (manifest.get("layout") != history.LAYOUT or not valid_id
            or manifest.get("output") != f"{folder.name}/{name}/output.log"
            or any(d.get(k) != v for d in (manifest, result) for k, v in ids.items())
            or summary != {**manifest, **result} or result.get("stage") != "finished"
            or result.get("log_complete") is not True):
        raise ValueError("Unverified run")
    action = result.get("reboot_action")
    if linked:
        proof = reconcile.read(folder,summary)
        if proof["error"] or not proof["total"] or proof["ready"] != proof["total"]:
            raise ValueError("Incomplete recovery")
    elif action is not None and (not isinstance(action, dict)
            or action.get("status") not in ("recovered", "deferred", "flag_pending", "kernel_mismatch", "unready")):
        raise ValueError("Unverified reboot")
    session = manifest.get("batch_id")
    if "batch_id" in manifest or "batch_id" in result:
        if (not isinstance(session, str) or not history.BATCH_ID.fullmatch(session)
                or session != result.get("batch_id")):
            raise ValueError("Invalid batch identity")
    skipped = (session is not None and result.get("last_stage") == "confirmed"
               and result.get("status") in ("not_started", "mismatch", "blocked", "disabled", "stopped")
               and result.get("exit_code") is None)
    code = result.get("exit_code")
    if not skipped and (type(code) is not int or not 0 <= code <= 255 or
            result.get("status") != ("failed" if code else "succeeded")):
        raise ValueError("Unconfirmed outcome")
    start = datetime.fromisoformat(manifest["started"])
    end = datetime.fromisoformat(result["at"])
    if not start <= end <= now:
        raise ValueError("Invalid run times")
    return Run(folder, name, manifest["vmid"], end, size,
               result.get("last_stage") == "dispatch", (root_stat.st_dev, root_stat.st_ino),
               session or folder.stem, not skipped)


def plan(base, policy, now):
    runs, skipped = [], 0
    if base.is_symlink():
        raise ValueError("Refusing linked history root")
    if base.exists():
        checked(base, True)
        for folder in base.iterdir():
            if not folder.name.endswith(".run"):
                continue
            try:
                runs.append(inspect(folder, now))
            except (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
                skipped += 1
    runs.sort(key=lambda r: (r.finished, r.path.name), reverse=True)
    recent = set(list(dict.fromkeys(r.session for r in runs))[:policy.min_runs])
    keep = {r for r in runs if r.session in recent}
    latest, dispatched = {}, {}
    for run in runs:
        if not run.attempted:
            continue
        # A newer failed preflight must not displace the last actual update.
        guest = run.guest, run.vmid
        latest.setdefault(guest, run)
        if run.dispatched:
            dispatched.setdefault(guest, run)
    keep.update(latest.values())
    keep.update(dispatched.values())
    limit = policy.max_size_mb * 1_000_000
    total = remaining = sum(r.size for r in runs)
    remove = []
    for run in reversed(runs):
        if run in keep:
            continue
        expired = (now - run.finished).days >= policy.max_age_days
        if expired or remaining > limit:
            remove.append((run, "age" if expired else "size"))
            remaining -= run.size
    return dict(completed=len(runs), protected=len(keep), skipped=skipped,
                total=total, remaining=remaining, over=remaining > limit, remove=remove)


def remove_run(run, now):
    # Only unlink known files under private directories. No recursive deletion.
    if inspect(run.path, now) != run:
        raise ValueError("Run changed during cleanup")
    job = run.path / run.guest
    if run.guest == "host" and (job / "recovery.json").is_file():
        (job / "recovery.json").unlink()
    (job / "output.log").unlink()
    (job / "result.json").unlink()
    job.rmdir()
    for name in ("events.jsonl", "summary.json", "manifest.json"):
        (run.path / name).unlink()
    run.path.rmdir()


def cleanup(base, policy, now):
    result = plan(base, policy, now)
    removed = []
    try:
        for run, why in result["remove"]:
            remove_run(run, now)
            removed.append(dict(run_id=run.path.stem, reason=why, bytes=run.size))
    finally:
        if removed:
            history.atomic(base / "last-cleanup.json", dict(
                schema=1, at=now.isoformat(), removed=removed,
                bytes=sum(item["bytes"] for item in removed)))
    return result


def automatic(base, lock):
    # A completed update keeps its exit code even if housekeeping fails.
    try:
        with execution.exclusive(lock):
            report = cleanup(base, Policy(), datetime.now(timezone.utc))
        if report["over"]:
            print("WARNING  Protected runs exceed the retention size limit.", file=sys.stderr)
    except BlockingIOError:
        return  # Another update has priority. Retry on the next completion.
    except Exception as exc:
        try:
            print(f"WARNING  History cleanup incomplete ({type(exc).__name__}). "
                  "Will retry after the next completed run.", file=sys.stderr)
        except OSError:
            pass
