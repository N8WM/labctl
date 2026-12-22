"""Read-only guest code comparison. No Git, site writes or automatic enrollment."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import json

from . import capture_policy, dashboard, discovery, footprint, guest_discovery, planner


@dataclass(frozen=True)
class Result:
    snapshot: str | None
    findings: tuple
    observed: dict


def inspect(guest):
    layout = footprint.load()
    prefix = layout.code_root + "/"
    # Configuration captures and site exclusions do not define executable scope.
    policy = capture_policy.Selection(layout.code_root, frozenset(), ())
    report = discovery.discover(guest, policy)
    if report.state not in ("complete", "incomplete"):
        return Result(None, (("unverifiable", report.state),), {})

    pins = guest.pins()
    expected = {**pins, **{prefix + k: v for k, v in (guest.reviewed_files or {}).items()}}
    required = {layout.update, *expected}
    helpers = {layout.prepare, layout.probe} if guest.prepare_sha256 else set()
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
        if path not in pins:
            observed[name] = entry.sha256
        if path not in expected:
            findings.append(("untracked", name))
            # Fresh helpers execute before the prompt. Require review first.
            blocked |= path in helpers or guest.reviewed_files is not None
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
        def check(guest):
            board.set(guest.name, "checking")
            result = inspect(guest)
            board.set(guest.name, "ready" if result.snapshot else "failed")
            return result

        with ThreadPoolExecutor(max_workers=2) as pool:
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
    print("  Verify the guest files before editing inventory. Pins are omitted.")
    print("[guest.reviewed_files]")
    for path, digest in result.observed.items():
        print(f'{json.dumps(path, ensure_ascii=False)} = "{digest}"')
    return int(result.snapshot is None)
