"""Local evidence for a confirmed maintenance job. Never dispatches jobs."""
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import shutil
from pathlib import Path
import subprocess
import tempfile
import time

from . import reconcile, findings, inventory, lifecycle, pending, terminal

LAYOUT = "single-v1"
BATCH_ID = re.compile(r"[0-9a-f]{32}")


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def revision():
    root = Path(__file__).resolve().parents[1]
    if (root / "REVISION").is_file():
        return (root / "REVISION").read_text().strip()
    if not (root / ".git").exists():
        return None
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--verify", "HEAD"], cwd=root,
            stderr=subprocess.DEVNULL, timeout=2, text=True).strip()
    except (OSError, subprocess.SubprocessError):
        return None


def atomic(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        try:
            f.write(json.dumps(data, sort_keys=True).encode() + b"\n")
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)


class Record:
    def __init__(self, directory, node, guest, *, batch_id=None):
        self.start = time.monotonic()
        self.stage = "confirmed"
        self.directory = directory
        self.job = self.directory / guest.name
        self.ids = dict(schema=1, run_id=directory.stem, job_id=guest.name)
        if batch_id is not None:
            if not BATCH_ID.fullmatch(batch_id):
                raise ValueError("Invalid batch identifier")
            self.ids["batch_id"] = batch_id
        self.meta = dict(self.ids, started=now(), node=node, vmid=guest.id,
                         transport=guest.transport, layout=LAYOUT,
                         planned_actions=list(guest.actions), possible_interruption=guest.impact,
                         output=f"{directory.name}/{guest.name}/output.log")
        self.warning = False

    def reboot(self, status, **evidence):
        """Persist intent before dispatch, without rewriting the update verdict."""
        path = self.job / "result.json"
        result = json.loads(path.read_bytes())
        if (self.warning or result.get("status") != "succeeded"
                or result.get("run_id") != self.ids["run_id"]
                or result.get("job_id") != self.ids["job_id"]):
            raise ValueError("Unverified update")
        if status == "intent" and "reboot_action" in result:
            raise ValueError("Reboot already recorded")
        action = dict(status=status, at=now(), **evidence)
        result["reboot_action"] = action
        self._append_result(path, result, "reboot", action)

    def post_health(self, row):
        path = self.job / "result.json"
        result = json.loads(path.read_bytes())
        if (self.warning or result.get("status") not in ("succeeded", "failed")
                or any(result.get(k) != v for k, v in self.ids.items())
                or "post_health" in result):
            raise ValueError("Unverified or already checked run")
        evidence = dict(at=now(), status=row["status"], detail=row["detail"], attempts=row["attempts"])
        if "health" in row:
            evidence["health"] = row["health"]
        result["post_health"] = evidence
        if row["status"] not in ("passed", "basic"):
            result.setdefault("findings", []).append(dict(target=row["name"], category="post_health",
                                                      severity="warning", status=row["status"]))
        self._append_result(path, result, "post_health", evidence)

    def _append_result(self, path, result, stage, evidence):
        with open(self.directory / "events.jsonl", "a", opener=private) as stream:
            stream.write(json.dumps(dict(self.ids, stage=stage, **evidence)) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        atomic(path, result)
        atomic(self.directory / "summary.json", {**self.meta, **result})

    def save(self, stage, *, guest=None, result=None, **fields):
        # Keep the execution outcome independent from optional history I/O.
        previous = self.stage
        if stage not in ("before", "after"):
            self.stage = stage
        if self.warning:
            return
        try:
            if guest is not None:
                config = json.dumps(asdict(guest), sort_keys=True).encode()
                self.meta["revision"] = revision()
                key = "host_sha256" if guest.name == "host" else "guest_sha256"
                self.meta[key] = hashlib.sha256(config).hexdigest()
                atomic(self.directory / "manifest.json", self.meta)
            event = dict(self.ids, at=now(), stage=stage,
                         elapsed_seconds=round(time.monotonic()-self.start, 3), **fields)
            if result is not None:
                event.update(last_stage=previous, status=result["status"],
                             exit_code=result.get("exit_code"),
                             duration_seconds=result.get("duration_seconds"))
                if "preparation_seconds" in result:
                    event["preparation_seconds"] = result["preparation_seconds"]
                atomic(self.job / "result.json", event)
            with open(self.directory / "events.jsonl", "a", opener=private) as stream:
                stream.write(json.dumps(event) + "\n")
            if result is not None:
                # Last write publishes the completed run for retention.
                atomic(self.directory / "summary.json", {**self.meta, **event})
        except (OSError, ValueError, TypeError):
            self.warning = True


def private(path, flags):
    return os.open(path, flags | os.O_NOFOLLOW, 0o600)


def records(base):
    """Read small metadata files only. Missing final evidence is inconclusive."""
    if not base.exists():
        return
    if base.is_symlink() or base.stat().st_uid != os.geteuid() or base.stat().st_mode & 0o077:
        raise ValueError("Expected a private log directory owned by the caller")
    for directory in sorted(base.glob("*.run"), reverse=True):
        if directory.is_symlink() or not directory.is_dir():
            continue
        row = dict(run_id=directory.stem, status="unverified", exit_code=None)
        for filename in ("summary.json", "manifest.json"):
            path = directory / filename
            try:
                if path.is_symlink() or not path.is_file() or path.stat().st_size > 65536:
                    continue
                data = json.loads(path.read_bytes())
                if not isinstance(data, dict) or data.get("run_id") != directory.stem:
                    continue
                if data.get("schema") != 1:
                    row["status"] = "unsupported"
                    break
                if not isinstance(data.get("job_id"), str):
                    continue
                if filename == "summary.json":
                    status, code = data.get("status"), data.get("exit_code")
                    if status in ("succeeded", "failed"):
                        if type(code) != int or not 0 <= code <= 255 or (code == 0) != (status == "succeeded"):
                            continue
                    elif status not in ("busy", "unknown", "mismatch", "stopped", "disabled", "not_started", "blocked"):
                        continue
                    row.update(status=status, exit_code=code if type(code) is int else None)
                    if isinstance(data.get("post_health"), dict):
                        row["post_health"] = data["post_health"]
                    action = data.get("reboot_action")
                    if isinstance(action, dict) and action.get("status") in (
                            "intent", "requested", "deferred", "recovered", "unverified", "flag_pending", "kernel_mismatch", "unready"):
                        row["reboot_action"] = action["status"]
                        if data["job_id"] == "host" and action["status"] in ("intent", "requested"):
                            try:
                                row["reboot_recovery"] = reconcile.read(directory,data)
                            except reconcile.ERRORS:
                                pass
                    stage = data.get("last_stage")
                    if stage in ("confirmed", "preflight", "preflight_result", "eligibility", "dispatch"):
                        row["last_stage"] = stage
                    for key in ("duration_seconds", "preparation_seconds"):
                        duration = data.get(key)
                        if type(duration) in (int, float) and 0 <= duration < float("inf"):
                            row[key] = duration
                    if isinstance(data.get("findings"), list):
                        row["findings"] = data["findings"]
                    observations = data.get("observations")
                    if isinstance(observations, dict) and all(
                            isinstance(observations.get(k), dict) for k in ("before", "after")):
                        row["observations"] = observations
                row["job_id"] = data["job_id"]
                batch_id = data.get("batch_id")
                if isinstance(batch_id, str) and BATCH_ID.fullmatch(batch_id):
                    row["batch_id"] = batch_id
                actions = data.get("planned_actions")
                if inventory.valid_actions(actions):
                    row["planned_actions"] = actions
                impact = data.get("possible_interruption")
                if isinstance(impact, str) and impact.isprintable():
                    row["possible_interruption"] = impact
                break
            except (OSError, ValueError, RecursionError):
                continue
        yield row


def details(row):
    # Only render validated evidence. Never emit raw guest output or control codes.
    print(terminal.field("Run (UTC)", ascii(row["run_id"])[1:-1]))
    if row.get("batch_id"):
        print(terminal.field("Batch", row["batch_id"]))
    post = row.get("post_health", {})
    if post.get("status") in ("passed", "basic", "failed", "unknown"):
        state = post["status"]
        detail = post.get("detail")
        if state != "passed" and isinstance(detail, str) and detail.isprintable():
            state += "  " + detail
        print(terminal.field("Post-update", state, warning=post["status"] not in ("passed", "basic")))
    if row.get("reboot_action"):
        status = row["reboot_action"]
        proof = row.get("reboot_recovery")
        if proof:
            ready, total = proof["ready"], proof["total"]
            message = f"Observed, {ready}/{total} guests ready" if total else "Observed, no guest results"
            if proof["reachable"]:
                message += f", {proof['reachable']} reachable only"
            if proof["error"]:
                message += ", boot checks incomplete"
            print(terminal.field("Reboot", message, warning=proof["error"] or ready < total))
        else:
            print(terminal.field("Reboot", "unverified intent" if status == "intent" else status))
    obs = row.get("observations")
    if obs:
        before, after = (obs[k] for k in ("before", "after"))
        change = pending.change(before, after)
        if after.get("flag") is True:
            reasons = after.get("reasons")
            items = tuple(dict.fromkeys(reasons)) if pending.tokens(reasons) else ()
            print(terminal.notice(findings.Notice("Reboot required at update end", items)))
        elif findings.new_kernel(after):
            print(terminal.notice(findings.Notice("Reboot recommended at update end")))
        else:
            print(terminal.field("At update end" if row.get("reboot_action") else "Reboot", change))
        kernel = pending.kernel_description(after.get("kernel"))
        if kernel:
            print(terminal.field("Kernel", kernel))
        packages = pending.valid_packages(after.get("packages"))
        print(terminal.field("Packages", pending.package_counts(packages)))
        os_info = lifecycle.describe(after.get("lifecycle"))
        if os_info:
            print(terminal.field("OS support", os_info))


def display(base, machine, *, targets=(), priority=None):
    names = set(targets)
    rows, levels = [], []
    for row in records(base):
        if names and row.get("job_id") not in names:
            continue
        level = findings.headline(row.get("findings"))
        if priority and (level.lower() or "unclassified") != priority:
            continue
        rows.append(row)
        levels.append(level or "-")
    if machine:
        print(json.dumps(rows, indent=2))
        return
    if not rows:
        print("No matching runs." if names or priority else "No structured runs recorded.")
        return

    headings = ("TARGET", "STATUS", "EXIT", "LAST STAGE", "DURATION", "PRIORITY")
    cells = [(ascii(r.get("job_id", "?"))[1:-1], r["status"],
              str(r["exit_code"]) if r["exit_code"] is not None else "-",
              r.get("last_stage", "-"), f"{r['duration_seconds']}s" if "duration_seconds" in r else "-",
              level) for r, level in zip(rows, levels)]
    widths = [max(map(len, col)) for col in zip(headings, *cells)]
    width = max(24, shutil.get_terminal_size().columns - 1)
    stacked = sum(widths) + 2 * (len(widths)-1) > width

    def line(values):
        return "  ".join(value.rjust(size) if i in (2, 4) else value.ljust(size)
                         for i, (value, size) in enumerate(zip(values, widths))).rstrip()

    if not stacked:
        print(terminal.style(line(headings), "36"))
    for i, (row, values) in enumerate(zip(rows, cells)):
        if i:
            print()
        if stacked:
            for label, value in zip(headings, values):
                print(terminal.field(label.title(), value))
        else:
            print(line(values))
        details(row)
