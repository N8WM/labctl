"""Link recorded host reboot decisions to adjacent boots, never dispatch anything."""
from datetime import datetime
import json
from pathlib import Path
import socket
import subprocess
from uuid import UUID

from . import pending

# journal timestamps are microseconds since the epoch. Bound the window so an
# abandoned intent cannot silently claim a later routine maintenance reboot.
WINDOW = 15 * 60 * 1_000_000
ERRORS = (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError)


def timestamp(value):
    date = datetime.fromisoformat(value)
    if date.tzinfo is None:
        raise ValueError("Missing timestamp offset")
    return int(date.timestamp() * 1_000_000)


def transitions():
    proc = subprocess.run(["/usr/bin/journalctl", "--list-boots", "-n", "21",
                           "--output=json", "--no-pager"], stdin=subprocess.DEVNULL,
                          capture_output=True, check=True, timeout=5)
    boots = json.loads(proc.stdout)
    if not isinstance(boots, list) or not all(isinstance(b, dict) for b in boots):
        raise ValueError("Invalid journal boot list")
    ids = [str(UUID(str(b["boot_id"]))) for b in boots]
    current = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    if not ids or ids[-1] != current or len(set(ids)) != len(ids):
        raise ValueError("Ambiguous journal boot list")
    pairs = {}
    for i, (a,b) in enumerate(zip(boots, boots[1:])):
        if (a["index"] != i+1-len(ids) or b["index"] != a["index"]+1
                or not all(type(v) is int for v in (a["first_entry"],a["last_entry"],b["first_entry"]))
                or not a["first_entry"] <= a["last_entry"] < b["first_entry"]):
            continue
        pairs[ids[i]] = (ids[i+1], a["first_entry"], a["last_entry"], b["first_entry"])
    return pairs


def valid(data, proof):
    """Match the evidence to this specific host action before displaying it."""
    action = data.get("reboot_action")
    if not isinstance(action,dict) or not isinstance(proof,dict):
        return False
    if set(proof) != {"schema","run_id","action_at","boot_before","boot_after","report_at",
                      "ready","reachable","total","error"}:
        return False
    if not 0 < timestamp(proof["report_at"]) - timestamp(proof["action_at"]) <= 2*WINDOW:
        return False
    before, after = proof.get("boot_before"), proof.get("boot_after")
    return (data.get("job_id") == "host" and data.get("transport") == "local"
            and data.get("status") == "succeeded" and data.get("exit_code") == 0
            and proof.get("schema") == 1 and proof.get("run_id") == data.get("run_id")
            and action.get("status") in ("intent","requested")
            and proof.get("action_at") == action.get("at") and before == action.get("boot_before")
            and all(isinstance(v,str) and pending.BOOT.fullmatch(v) for v in (before,after))
            and before != after and type(proof.get("error")) is bool
            and all(type(proof.get(k)) is int for k in ("ready","reachable","total"))
            and min(proof["ready"], proof["reachable"]) >= 0
            and proof["ready"] + proof["reachable"] <= proof["total"])


def evidence(data, report, pair):
    after, first, last, start = pair
    action = data["reboot_action"]
    when = timestamp(action["at"])
    observed = timestamp(report["at"])
    if (not first <= timestamp(data["at"]) <= when <= last
            or not when < start <= when + WINDOW
            or not start <= observed <= start + WINDOW or report["boot"] != after):
        raise ValueError("Unmatched boot report")
    guests = report["guests"]
    if not isinstance(guests,dict) or not all(isinstance(r,dict) for r in guests.values()):
        raise ValueError("Invalid guest list")
    states = [row["state"] for row in guests.values()]
    proof = dict(schema=1,run_id=data["run_id"],action_at=action["at"],
                 boot_before=action["boot_before"],boot_after=after,report_at=report["at"],
                 ready=states.count("ready"),reachable=states.count("reachable"),
                 total=len(states),error=bool(report.get("error")))
    if not valid(data,proof):
        raise ValueError("Invalid host evidence")
    return proof


def match(base, pairs, node):
    from . import retention
    retention.checked(base, True)
    retention.checked(base/"boots", True)
    candidates = {}
    for folder in base.glob("*-host-*.run"):
        try:
            retention.checked(folder, True)
            data = retention.metadata(folder/"summary.json")
            action = data.get("reboot_action")
            if (not isinstance(action,dict) or action.get("status") not in ("intent","requested")
                    or data.get("node") != node or data.get("job_id") != "host"):
                continue
            before = action["boot_before"]
            if before in pairs:
                candidates.setdefault(before, []).append((folder, data))
        except ERRORS:
            continue
    for before, choices in candidates.items():
        if len(choices) != 1:
            continue
        folder, data = choices[0]
        try:
            job = folder/"host"
            retention.checked(job, True)
            path = job/"recovery.json"
            if path.is_symlink() or path.exists():
                continue
            meta = retention.metadata(folder/"manifest.json")
            result = retention.metadata(job/"result.json")
            obs = result["observations"]
            if (not isinstance(obs,dict) or data != {**meta, **result}
                    or any(d["run_id"] != folder.stem or d["job_id"] != "host" or d["schema"] != 1
                           for d in (meta,result)) or result["stage"] != "finished"
                    or result["log_complete"] is not True or result["stop_requested"] is not False
                    or obs["before"]["boot"] != before or obs["after"]["boot"] != before
                    or obs["after"]["flag"] is not True):
                continue
            pair = pairs[before]
            source = base/"boots"/(pair[0]+".json")
            if retention.checked(source).st_size > 262144:
                continue
            report = json.loads(source.read_bytes())
            yield path, evidence(data, report, pair)
        except ERRORS:
            continue


def read(folder, data):
    from . import retention
    retention.checked(folder, True)
    retention.checked(folder/"host", True)
    proof = retention.metadata(folder/"host"/"recovery.json")
    if not valid(data, proof):
        raise ValueError("Invalid recovery evidence")
    return proof


def apply(base):
    from . import history, execution, jobs
    pairs = transitions()
    with execution.exclusive(jobs.LOCK):
        matches = list(match(base,pairs,socket.gethostname().split(".")[0]))
        for path, proof in matches:
            history.atomic(path,proof)
        return [proof["run_id"] for _,proof in matches]
