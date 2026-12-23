"""Read-only guest code comparison. No Git, site writes or automatic enrollment."""
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
import json
from threading import Lock

from . import capture_policy, dashboard, discovery, footprint, guest_discovery, planner, settings


@dataclass(frozen=True)
class Result:
    snapshot: str | None
    findings: tuple
    observed: dict


def _review_resources():
    """Join only overlapping inventory reads within this review."""
    lock = Lock()
    current = None

    def read():
        nonlocal current
        with lock:
            leader = current is None or current.done()
            if leader:
                current = Future()
            request = current
        if leader:
            try:
                request.set_result(planner.resources())
            except BaseException as error:
                request.set_exception(error)
                raise
        return request.result()

    return read


def inspect(guest, *, resources=None):
    layout = footprint.load()
    prefix = layout.code_root + "/"
    # Configuration captures and site exclusions do not define executable scope.
    policy = capture_policy.Selection(layout.code_root, frozenset(), ())
    report = discovery.discover(guest, policy, resources=resources)
    if report.state not in ("complete", "incomplete"):
        return Result(None, (("unverifiable", report.state),), {})

    expected = guest.pins()
    required = {layout.update, *expected}
    helpers = {layout.prepare, layout.probe} if guest.fresh_preview else set()
    required.update(helpers)
    entries = {"/" + e.path: e for e in report.entries}
    findings, observed, rows = [], {}, []
    blocked = report.state != "complete"
    for path in sorted(required | entries.keys()):
        entry = entries.get(path)
        name = path.removeprefix(prefix)
        if entry is None or entry.state == "absent":
            if path in required:
                findings.append(("missing", name))
                blocked = True
            continue
        if entry.state == "excluded" and path not in required:
            continue
        if entry.state != "ok":
            findings.append(("unverifiable", name))
            blocked = True
            continue
        rows.append((entry.path, ("ok", entry.mode, entry.size, entry.sha256)))
        observed[name] = entry.sha256
        if path not in expected:
            findings.append(("untracked", name))
            # Fresh helpers execute before the prompt. Require review first.
            blocked |= path in helpers or guest.integrity == "strict"
        elif expected[path] != entry.sha256:
            findings.append(("changed", name))
            blocked = True
    return Result(None if blocked else guest_discovery.fingerprint(rows), tuple(findings), observed)


def display(name, result):
    for status, path in result.findings:
        print(f"  {name}  {status}  {path}")


def gate(plan, selected):
    """Finish the entire review before even the first package refresh."""
    if not selected:
        return {}
    with dashboard.Dashboard(plan, "CHECKING FILES") as board:
        resources = _review_resources()

        def check(guest):
            board.set(guest.name, "checking")
            result = inspect(guest, resources=resources)
            board.set(guest.name, "ready" if result.snapshot else "failed")
            return result

        with ThreadPoolExecutor(max_workers=settings.limits().preparation) as pool:
            results = dict(zip((g.name for g in selected), pool.map(check, selected)))
    for name, result in results.items():
        display(name, result)
    if any(not r.snapshot for r in results.values()):
        raise ValueError("Review blocked. Run labctl review NAME before retrying.")
    return results


def show(guests, name):
    if name in ("guests", "host"):
        raise ValueError("Select one guest")
    guest, = planner.select(guests, [name])[1]
    result = inspect(guest)
    display(name, result)
    if any(state in ("unverifiable", "missing") for state, _ in result.findings):
        return 1
    print(f"  {name}  {footprint.load().code_root}")
    print("  Verify the guest files before editing inventory.")
    print("[guest.files]")
    for path, digest in result.observed.items():
        print(f'{json.dumps(path, ensure_ascii=False)} = "{digest}"')
    return int(result.snapshot is None)
