"""Opt-in simulations from cached indexes. Never used to authorize execution."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import subprocess

from . import transports, settings
from .apt_probe import LIMIT


def decode(data):
    if len(data) > 8192:
        raise ValueError("Oversized simulation response")
    row = json.loads(data)
    if not isinstance(row, dict):
        raise ValueError("Invalid simulation")
    if row.get("error") in ("simulation_failed", "simulation_warning", "no_indexes",
                            "missing_python_apt", "unverified"):
        return dict(error=row["error"])
    if set(row) != {"upgraded", "added", "names", "archive_bytes"}:
        raise ValueError("Unexpected simulation fields")
    for key, limit in (("added", 1000000), ("upgraded", 1000000), ("archive_bytes", 10**15)):
        if type(row[key]) is not int or not 0 <= row[key] <= limit:
            raise ValueError("Invalid count")
    names = row["names"]
    if (not isinstance(names, list) or len(names) != min(row["added"], LIMIT)
            or not all(isinstance(n, str) and re.fullmatch(r"[a-z0-9][a-z0-9.+:-]{0,159}", n) for n in names)
            or len(set(names)) != len(names)
            or bool(row["archive_bytes"]) != bool(row["upgraded"] + row["added"])):
        raise ValueError("Inconsistent simulation")
    return row


def probe(guest, source):
    argv = ["/usr/bin/timeout", "65", "/usr/bin/python3", "-IB", "-c", source,
            "guest" if guest else "host"]
    try:
        if guest:
            argv = transports.command(guest, argv, 70)
        proc = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=80)
        code, data = transports.result(guest, proc) if guest else (proc.returncode, proc.stdout)
        if not code:
            return decode(data)
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError, transports.TransportError):
        pass
    return dict(error="unavailable")


def apply(report, guests):
    source = Path(__file__).with_name("apt_probe.py").read_text()
    by_name = {g.name: g for g in guests}
    items = [item for item in report["items"] if item["status"] == "planned"]
    targets = [None if item["name"] == "host" else by_name[item["name"]] for item in items]
    report["apt_source"] = "cached_indexes"
    with ThreadPoolExecutor(max_workers=settings.limits().preparation) as pool:
        for item, result in zip(items, pool.map(lambda guest: probe(guest, source), targets)):
            item["apt"] = result
    verified = [item["apt"] for item in items if "error" not in item["apt"]]
    report["apt_totals"] = dict(verified=len(verified), eligible=len(items),
        **{key: sum(row[key] for row in verified) for key in ("upgraded", "added", "archive_bytes")})
    return len(verified) == len(items)


def describe(row):
    if "error" in row:
        return "Estimate unavailable (" + row["error"] + ")"
    return (f"{row['upgraded']} upgrade{'s' if row['upgraded'] != 1 else ''}, {row['added']} new, "
            f"{row['archive_bytes']/1_000_000:.2f} MB of archives")


def display(report):
    print("\nAPT simulation from cached indexes. Excludes cleanup and application downloads.")
    for item in report["items"]:
        if "apt" not in item:
            continue
        result = item["apt"]
        print(f"{item['name']:<21} {describe(result)}")
        if result.get("names"):
            suffix = " ..." if result["added"] > LIMIT else ""
            print("    New: " + ", ".join(result["names"]) + suffix)
    totals = report["apt_totals"]
    if totals["verified"]:
        print(f"Subtotal ({totals['verified']}/{totals['eligible']} eligible targets)  {describe(totals)}")
    print("Indexes may be stale. Locally cached archives can reduce downloads.")
