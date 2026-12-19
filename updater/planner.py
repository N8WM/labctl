"""Plan from Proxmox metadata only. No transports or updater execution."""
import json
import socket
import subprocess


def resources():
    result = subprocess.run(
        ["/usr/bin/pvesh", "get", "/cluster/resources", "--type", "vm",
         "--output-format", "json"], capture_output=True, timeout=12, check=True)
    rows = json.loads(result.stdout)
    if not isinstance(rows, list) or not all(isinstance(r, dict) and
            type(r.get("vmid")) is int for r in rows):
        raise ValueError("Invalid Proxmox VM inventory")
    return rows


GROUPS = {
    "lxc": lambda g: g.transport == "lxc",
    "vm": lambda g: g.transport in ("ssh", "qga"),
}


def select(guests, targets):
    if not targets:
        return True, guests
    if targets == ["host"]:
        return True, []
    if targets == ["guests"]:
        return False, guests
    unknown = set(targets) - {g.name for g in guests}
    if unknown:
        raise ValueError("Unknown or mixed targets: " + ", ".join(sorted(unknown)))
    return False, [g for g in guests if g.name in targets]


def decision(g, rows, node):
    if not g.enabled:
        return "disabled"
    matches = [r for r in rows if r["vmid"] == g.id]
    if len(matches) != 1:
        return "unknown"
    r = matches[0]
    expected = "lxc" if g.transport == "lxc" else "qemu"
    if (r.get("name"), r.get("type"), r.get("node")) != (g.name, expected, node):
        return "mismatch"
    if r.get("template") or r.get("lock"):
        return "blocked"
    return {"running": "planned", "stopped": "stopped"}.get(r.get("status"), "unknown")


def scope(item):
    return " / ".join(item["actions"]) or "Maintenance scope unreported"


def plan(guests, targets, listing=False):
    host, selected = select(guests, targets)
    node = socket.gethostname().split(".")[0]
    rows, error = [], None
    if not listing and any(g.enabled for g in selected):
        try:
            rows = resources()
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            error = f"Cannot read Proxmox status: {exc}"
    items = []
    if host:
        items.append(dict(name="host", id=None, transport="local",
                          status="configured" if listing else "planned", impact="",
                          actions=["Guarded APT dist-upgrade", "Package checks and cleanup"]))
    for g in selected:
        state = ("configured" if g.enabled else "disabled") if listing else decision(g, rows, node)
        items.append(dict(name=g.name, id=g.id, transport=g.transport, status=state,
                          impact=g.impact if state in ("configured", "planned") else "",
                          actions=g.actions if state in ("configured", "planned") else []))
    return dict(schema_version=1, mode="list" if listing else "plan", node=node,
                items=items, error=error)
