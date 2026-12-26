"""Bounded scheduling with per-target identity and completion checks."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from threading import Event
from contextlib import contextmanager
from copy import deepcopy
import fcntl
import os
from pathlib import Path
import selectors
import signal
import subprocess
import time

from . import planner


@contextmanager
def deployment_guard(base, *, removing=False):
    """Keep an installed CLI or startup monitor alive between maintenance phases."""
    if not removing and not Path(__file__).resolve().is_relative_to(Path(base)/"releases"):
        yield
        return
    try:
        fd = os.open(base, os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        yield
        return
    try:
        try:
            fcntl.flock(fd, (fcntl.LOCK_EX if removing else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("Labctl is in use. Retry when it is idle.") from exc
        yield
    finally:
        os.close(fd)


class LockBusy(BlockingIOError):
    """Only the maintenance lock acquisition can signal contention."""


@contextmanager
def exclusive(path):
    """Keep the maintenance lock out of child processes."""
    with path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise LockBusy from exc
        yield


def stream(argv, emit, timeout):
    """Forward byte chunks without waiting for newlines. Bound local observation."""
    deadline = None if timeout is None else time.monotonic() + timeout
    with subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, start_new_session=True) as child:
        try:
            with selectors.DefaultSelector() as reader:
                reader.register(child.stdout, selectors.EVENT_READ)
                while True:
                    left = None if deadline is None else deadline - time.monotonic()
                    if (left is not None and left <= 0) or not reader.select(left):
                        raise subprocess.TimeoutExpired(argv[0], timeout)
                    data = os.read(child.stdout.fileno(), 65536)
                    if not data:
                        break
                    emit(data)
            return child.wait(timeout=None if deadline is None else max(0, deadline - time.monotonic()))
        finally:
            if child.poll() is None:
                # Terminate only our local observer. Remote state may be unknown.
                try:
                    os.killpg(child.pid, signal.SIGTERM)
                    child.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(child.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                except ProcessLookupError:
                    pass


class DispatchWithheld(Exception):
    """Preflight completed, but the updater was never launched."""


def uncertain(guest, code):
    return (type(code) is not int or not 0 <= code <= 255 or
            (guest is not None and guest.transport == "ssh" and code == 255))


def _timed(row, field, operation, *args):
    """Each worker owns its target row. Record elapsed time even on failure."""
    started = time.monotonic()
    try:
        return operation(*args)
    finally:
        row[field] = round(time.monotonic() - started, 3)


def prepare(row, probe, *args, progress=None):
    """Time just the preview, outside queue waits and progress callbacks."""
    if progress:
        progress(row["name"])
    result = _timed(row, "preparation_seconds", probe, *args)
    if progress:
        progress(row["name"], result[0])
    return result


def attempt(row, guest, node, job, emit, stop_requested, resources):
    """Resolve one planned target. Leave scheduling and persistence to the caller."""
    if row["name"] != "host":
        if not guest or (guest.id, guest.name, guest.transport) != (row["id"], row["name"], row["transport"]):
            row["status"] = "mismatch"
            return
        try:
            state = planner.decision(guest, resources(), node)
        except (OSError, ValueError, subprocess.SubprocessError):
            state = "unknown"
        if state != "planned":
            row["status"] = state
            return
    elif guest is not None or row["id"] is not None or row["transport"] != "local":
        raise ValueError("Invalid host identity")
    if stop_requested():
        row["status"] = "not_started"
        return
    try:
        code = _timed(row, "duration_seconds", job, guest, lambda chunk: emit(row["name"], chunk))
    except DispatchWithheld:
        row.update(status="not_started", exit_code=None)
        return
    except (OSError, subprocess.SubprocessError):
        code = None
    if uncertain(guest, code):
        row.update(status="unknown", exit_code=None)
    else:
        row.update(status="failed" if code else "succeeded", exit_code=code)


def batch(plan, guests, *, lock_path, job, emit, stop_requested, resources, finished=None, workers=1, halt_event=None):
    """Run the host alone, then ready guests in inventory priority order. Callers provide the job and status readers.

    job(guest_or_None, emit_bytes) returns a confirmed exit code or None if
    completion could not be verified. Raise DispatchWithheld if the queue
    stopped before handoff. Never dispatch a previously skipped guest.
    stop_requested() is cooperative and is checked between jobs.
    """
    if plan["mode"] != "plan":
        raise ValueError("Expected an unexecuted plan")
    by_name = {g.name: g for g in guests}
    report = deepcopy(plan)
    report["mode"] = "batch"
    items = report["items"]
    if len({row["name"] for row in items}) != len(items):
        raise ValueError("Duplicate targets")
    halt = halt_event if halt_event is not None else Event()
    if plan["error"]:
        halt.set()
    pending = {r["name"]: r for r in items if r["status"] == "planned"}
    selected = set(pending)
    completed = {}
    active = {}
    errors = []

    def stopped():
        # A confirmed host failure blocks guests but still allows host verification.
        return completed.get("host", "succeeded") != "succeeded" or halt.is_set() or stop_requested()

    def perform(row):
        try:
            attempt(row, by_name.get(row["name"]), plan["node"], job, emit,
                    stopped, resources)
        except Exception as error:
            halt.set()
            row.update(status="unknown", exit_code=None)
            return error
        if row["status"] in ("unknown", "not_started"):
            halt.set()

    def finish(row, error=None):
        # Only the coordinator publishes results. Drain peers before re-raising.
        if error is not None:
            errors.append(error)
        if finished:
            try:
                finished(row)
            except Exception as error:
                halt.set()
                errors.append(error)
        completed[row["name"]] = row["status"]

    with exclusive(lock_path), ThreadPoolExecutor(max_workers=workers) as pool:
        if "host" in pending and not stopped():
            primary = pending.pop("host")
            finish(primary, perform(primary))
        while pending or active:
            before = len(pending)
            if not stopped():
                for name, row in list(pending.items()):
                    if len(active) >= workers or stopped():
                        break
                    guest = by_name.get(name)
                    needs = selected.intersection(guest.update_after) if guest else set()
                    if not needs.issubset(completed):
                        continue
                    del pending[name]
                    if any(completed[n] != "succeeded" for n in needs):
                        row["status"] = "blocked"
                        finish(row)
                    elif workers == 1:
                        finish(row, perform(row))
                    else:
                        active[pool.submit(perform, row)] = row
            if active:
                done, _ = wait(active, return_when=FIRST_COMPLETED)
                for future in done:
                    finish(active.pop(future), future.result())
            elif stopped():
                break
            elif pending and len(pending) == before:
                raise ValueError("Circular update order")
        for row in pending.values():
            row["status"] = "not_started"
            finish(row)
    if errors:
        raise errors[0]
    report["ok"] = not report["error"] and all(
        row["status"] in ("succeeded", "disabled", "stopped") for row in items)
    return report
