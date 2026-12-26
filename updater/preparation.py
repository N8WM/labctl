"""Prepare guest previews. Never send preparatory arguments to an installed updater."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import json
import re
import subprocess
import sys
from pathlib import Path

from . import (apt_preview, confirmation, dashboard, execution, footprint, host, inventory, settings,
               jobs, planner, review, transports, trust)


def fresh(guest, snapshot=None):
    if not guest.fresh_preview:
        raise ValueError("Guest is not enrolled for fresh previews")
    # Retain the same transport account and sudo boundary, with a distinct
    # executable. Older wrappers can treat unrecognized flags as upgrades.
    argv = [*jobs.update_argv(guest, footprint.load().prepare), "prepare", guest.expected(footprint.load().update)]
    try:
        proc = subprocess.run(transports.command(guest, trust.guard(guest, argv, snapshot=snapshot), 390), stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=405)
        code, data = transports.result(guest, proc)
        if code in trust.ERRORS:
            raise trust.TrustError(trust.ERRORS[code])
        if code or len(data) > 10000:
            raise ValueError
        response = json.loads(data)
        if not isinstance(response, dict) or set(response) != {"token", "estimate"}:
            raise ValueError
        token = response["token"]
        estimate = apt_preview.decode(json.dumps(response["estimate"]))
        if ("error" in estimate or not isinstance(token, str)
                or not re.fullmatch("[a-f0-9]{64}", token)):
            raise ValueError
        return estimate, token
    except trust.TrustError:
        raise
    except (ValueError, OSError, RecursionError, subprocess.SubprocessError, transports.TransportError):
        raise ValueError("Fresh preview failed or could not be verified. No upgrade started.") from None


def _estimate(guest, node, snapshot=None):
    if guest.fresh_preview:
        if planner.decision(guest, planner.resources(), node) != "planned":
            raise ValueError("Guest eligibility changed before preparation")
        return fresh(guest, snapshot)
    source = Path(__file__).with_name("apt_probe.py").read_text()
    return apt_preview.probe(guest, source), None


def preview(guest, node, snapshot=None):
    if not guest.fresh_preview:
        return _estimate(guest, node, snapshot)
    try:
        with execution.exclusive(jobs.LOCK):
            return _estimate(guest, node, snapshot)
    except execution.LockBusy:
        raise ValueError("Maintenance lock busy. No preparation started.") from None


@dataclass(frozen=True)
class Prepared:
    guest: inventory.Guest | host.Host
    estimate: dict
    receipt: str | None = field(repr=False)
    versions: dict | None = field(default=None, repr=False)
    snapshot: str | None = field(default=None, repr=False)


def review_batch(plan, guests, *, combined=False):
    """Prepare the host when requested and eligible guests before one approval."""
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError("Guest review requires an interactive terminal")
    if plan["mode"] != "plan" or plan["error"]:
        raise ValueError("Expected a valid guest plan")
    by_name = {g.name: g for g in inventory.validate(guests)}
    selected = []
    seen = set()
    rows = plan["items"]
    if combined:
        first, *rows = rows
        if (first["name"] != "host" or first["status"] != "planned"
                or not host.local_node(plan["node"])):
            raise ValueError("Combined maintenance requires the local Proxmox node")
    for row in rows:
        guest = by_name.get(row["name"])
        if (not guest or guest.id in seen or (guest.id, guest.transport) != (row["id"], row["transport"])):
            raise ValueError("Unexpected or duplicate target")
        seen.add(guest.id)
        if row["status"] in ("disabled", "stopped"):
            continue
        if row["status"] != "planned" or not guest.enabled:
            raise ValueError("Resolve blocked or unknown guests before preparation")
        selected.append(row)
    if not selected and not combined:
        return []

    results = review.gate(plan, [by_name[row["name"]] for row in selected])

    def collect(row):
        guest = by_name[row["name"]]
        snapshot = results[guest.name].snapshot
        try:
            data = execution.prepare(row, _estimate, guest, plan["node"], snapshot,
                                     progress=board.preview)
            return Prepared(guest, *data, snapshot=snapshot)
        except trust.TrustError as exc:
            board.set(guest.name, "failed")
            return Prepared(guest, dict(error=str(exc)), None)
        except (ValueError, OSError, subprocess.SubprocessError):
            board.set(guest.name, "failed" if guest.fresh_preview else "unavailable")
            return Prepared(guest, dict(error="preparation_failed"), None, snapshot=snapshot)

    # Hold one lock across preparation, never while waiting for a human.
    with execution.exclusive(jobs.LOCK), dashboard.Dashboard(plan, "PREPARING") as board:
        if combined:
            estimate, versions = execution.prepare(first, host.prepare, progress=board.preview)
        with ThreadPoolExecutor(max_workers=settings.limits().preparation) as pool:
            prepared = list(pool.map(collect, selected))

    blocked = [i for i in prepared if i.guest.fresh_preview and not i.receipt]
    if blocked:
        for item in blocked:
            reason = item.estimate.get("error")
            print(confirmation.field(item.guest.name, reason if reason in trust.ERRORS.values()
                                     else "Failed or unverified", warning=True))
        raise ValueError("Batch preparation incomplete. No upgrades authorized.")

    count = len(prepared)
    if combined:
        prepared.insert(0, Prepared(host.Host(tuple(first["actions"])), estimate, None, versions))

    def details():
        for item in prepared:
            confirmation.header(item.guest, plan["node"])
            confirmation.packages(item.estimate, item.versions is not None or bool(item.receipt))

    confirmation.batch_preview(prepared, plan["node"])
    scope = f"{count} guest{'s' if count != 1 else ''}"
    if combined:
        scope = f"host and {scope}" if count else "host only"
    limit = min(settings.limits().updates, count)
    if limit > 1:
        scope += f", up to {limit} at once"
    question = f"Proceed with batch ({scope})?"
    if not confirmation.confirm(question, default_yes=False, details=details):
        return []
    return prepared
