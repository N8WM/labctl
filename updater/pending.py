"""Optional observations. No update, repair, or retry path."""
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess

from . import findings, lifecycle, planner, terminal, transports
from .pending_probe import LIMIT

TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+:~_-]{0,127}")
BOOT = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def tokens(values):
    return isinstance(values, list) and len(values) <= LIMIT and all(
        isinstance(v, str) and TOKEN.fullmatch(v) for v in values)


def valid_packages(data):
    if not isinstance(data, dict):
        return None
    count, total = data.get("count"), data.get("hold_count")
    newer, holds = data.get("newer"), data.get("holds")
    if not all(type(n) is int and 0 <= n <= 1000000 for n in (count, total)):
        return None
    if not tokens(holds) or len(holds) != min(total, LIMIT):
        return None
    if not isinstance(newer, list) or len(newer) != min(count, LIMIT):
        return None
    for item in newer:
        if (not isinstance(item, list) or len(item) != 4 or not tokens(item[:3])
                or type(item[3]) is not bool):
            return None
    return dict(count=count, newer=newer, holds=holds, hold_count=total)


RELEASE = re.compile(r"\d+\.\d+\.\d+(\+deb\d+|-\d+)-([a-z0-9][a-z0-9_-]*)", re.ASCII)


def kernel_state(system, running, images):
    result = dict(state="unknown")
    if not tokens([running]):
        return result
    result["running"] = running
    if not isinstance(system, dict) or system.get("id") not in ("ubuntu", "debian"):
        return result
    if not isinstance(images, dict):
        return result
    target, old, new = (images.get(k) for k in ("target", "current_version", "target_version"))
    if not tokens([target, old, new]) or not old[0].isdigit() or not new[0].isdigit():
        return result
    a, b = RELEASE.fullmatch(running), RELEASE.fullmatch(target)
    if not a or not b or a[2] != b[2] or a[1][0] != b[1][0]:
        return result
    if target == running and old == new:
        result["state"] = "current"
    elif target != running:
        try:
            import apt_pkg
            apt_pkg.init_system()
            if apt_pkg.version_compare(new, old) > 0 and apt_pkg.version_compare(target, running) > 0:
                result["state"] = "newer"
        except (ImportError, SystemError, ValueError):
            pass
    return dict(result, target=target, current_version=old, target_version=new)


def decode(output, *, host=False, vm=False):
    if len(output) > 32768:
        raise ValueError("Oversized observation")
    lines = output.splitlines()
    if len(lines) not in (1, 2):
        raise ValueError("Unexpected probe response")
    data = json.loads(lines[0])
    if not isinstance(data, dict):
        raise ValueError("Invalid marker")
    flag, reasons, boot = (data.get(k) for k in ("flag", "reasons", "boot"))
    packages = images = None
    if len(lines) == 2:
        try:
            extra = json.loads(lines[1])
            packages = valid_packages(extra)
            if isinstance(extra, dict):
                images = extra.get("images")
        except (ValueError, RecursionError):
            pass
    evidence = {}
    if vm and not host:
        evidence["kernel"] = kernel_state(data.get("os"), data.get("running"), images)
    return dict(**evidence, flag=flag if type(flag) is bool else None,
                reasons=reasons if flag is True and tokens(reasons) else None,
                boot=boot if isinstance(boot, str) and BOOT.fullmatch(boot) else None,
                packages=packages, lifecycle=lifecycle.assess(data.get("os"), host=host))


def unavailable():
    return dict(at=datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                flag=None, reasons=None, boot=None, packages=None, lifecycle=None)


def observe(guest, node=None):
    try:
        if guest and node and planner.decision(guest, planner.resources(), node) != "planned":
            return unavailable()
        source = Path(__file__).with_name("pending_probe.py").read_text()
        argv = ["/usr/bin/timeout", "25", "/usr/bin/python3", "-IB", "-c", source]
        vm = guest is not None and guest.transport in ("ssh", "qga")
        if vm:
            argv.append("vm")
        if guest:
            argv = transports.command(guest, argv, 30)
        proc = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=40)
        code, data = transports.result(guest, proc) if guest else (proc.returncode, proc.stdout)
        if code:
            return unavailable()
        return dict(at=datetime.now(timezone.utc).isoformat(timespec="milliseconds"), **decode(data, host=guest is None, vm=vm))
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError,
            transports.TransportError):
        return unavailable()


def change(before, after):
    old, new = (s.get("flag") if type(s.get("flag")) is bool else None
                for s in (before, after))
    if new is None:
        return "previously pending, unverified" if old else "unknown"
    if new:
        return {True: "still pending", False: "newly observed", None: "pending"}[old]
    return "cleared" if old else "absent"


def compare(before, after):
    a, b = before.get("boot"), after.get("boot")
    return dict(before=before, after=after, reboot=change(before, after),
                boot_id_changed=(a != b if a and b else None))


def package_counts(pkg):
    return "APT unknown" if pkg is None else (
        f"{pkg['count']} newer, {pkg['hold_count']} explicit holds")


def kernel_description(kernel):
    if not isinstance(kernel, dict):
        return ""
    running, target = kernel.get("running"), kernel.get("target")
    if not tokens([running]):
        return "Unverified"
    if kernel.get("state") == "current" and running == target:
        return running + " (current)"
    if kernel.get("state") == "newer" and tokens([target]):
        return f"{running} -> {target}"
    return running + " (comparison unavailable)"


def describe(sample):
    pkg = sample["packages"]
    lines = []
    kernel = kernel_description(sample.get("kernel"))
    if sample["flag"] is False and not findings.new_kernel(sample):
        lines.append(terminal.field("Reboot flag", "Absent") if kernel else
                     terminal.field("Reboot", "Not required"))
    else:
        lines.append(terminal.notice(findings.reboot_notice(sample, "unknown")))
    if kernel:
        if sample["flag"] is None and findings.new_kernel(sample):
            lines.append(terminal.field("Reboot flag", "Unknown"))
        lines.append(terminal.field("Kernel", kernel))
    lines.append(terminal.field("Packages", package_counts(pkg)))
    os_status = lifecycle.describe(sample.get("lifecycle"))
    lines.append(terminal.field("OS support", os_status or "Unknown"))
    if pkg:
        for name, current, candidate, held in pkg["newer"]:
            lines.append(f"    {name}  {current} -> {candidate}" + (" [held]" if held else ""))
        if pkg["count"] > LIMIT:
            lines.append(f"    ... {pkg['count'] - LIMIT} more")
        if pkg["holds"]:
            lines.append("    Explicit holds: " + ", ".join(pkg["holds"]) +
                         (" ..." if pkg["hold_count"] > LIMIT else ""))
    return "\n".join(lines)


def report(plan, guests, machine):
    by_name = {g.name: g for g in guests}
    plan["mode"] = "pending"
    for row in plan["items"]:
        name = row["name"]
        if row["status"] == "planned":
            sample = observe(None if name == "host" else by_name[name])
            row["observation"] = sample
            row["status"] = ("unknown" if sample["flag"] is None or sample["packages"] is None
                             else "observed")
            row["findings"] = findings.classify(name, sample)
            if not machine:
                level = findings.headline(row["findings"])
                title = name + ("  Urgent" if level == "URGENT" else "")
                color = {"URGENT": "1;31", "WARNING": "1;33"}.get(level, "1")
                print(terminal.style("  " + title, color))
                print(describe(sample), flush=True)
        elif not machine:
            print(terminal.field(name, row["status"]))
    if machine:
        print(json.dumps(plan, indent=2))
    return int(bool(plan["error"]) or any(r["status"] not in
               ("observed", "stopped", "disabled") for r in plan["items"]))
