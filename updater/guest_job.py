"""Shared maintenance evidence and guest execution. The scheduler owns ordering, cancellation and locking."""
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import tempfile

from . import execution, findings, history, jobs, pending, planner, terminal


class MaintenanceJob:
    def __init__(self, target, guest, estimate, fresh, node, base, batch_id, stack, stop):
        self.target, self.guest = target, guest
        self.stop, self.node = stop, node
        self.observations = {}
        self.dispatched = False
        self.recovery_status = None
        self.logging_ok = True
        self.outcome = None
        self.alerts = []
        self.board = None
        self.batch = batch_id is not None
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        name = self.target.name
        folder = Path(tempfile.mkdtemp(prefix=f"{stamp}-{name}-", suffix=".run", dir=base))
        self.record = history.Record(folder, node, self.target, batch_id=batch_id)
        self.record.job.mkdir(mode=0o700)
        self.log = stack.enter_context(open(self.record.job/"output.log", "xb", opener=history.private))
        ident = self.target.id if guest is not None else "-"
        self.log.write(f"{stamp}  {node}  {name}  {ident}  {self.target.transport}\n".encode())
        self.log.flush()
        self.record.save("confirmed", guest=self.target, apt_preview=estimate,
                         apt_source="refreshed" if fresh else "cached")

    @property
    def connected(self):
        return self.board is None or self.board.connected

    def emit(self, data):
        if data and self.board is not None:
            self.board.activity(self.target.name)
        if self.logging_ok:
            try:
                self.log.write(data)
                self.log.flush()
            except OSError:
                self.logging_ok = False

    def run(self, target, output):
        if target != self.guest:
            raise ValueError("Unexpected target")
        ident = self.target.id if self.guest else self.node
        label = f"\n  {self.target.name}  /  {ident}\n" if self.batch else "\n"
        self.board.set(self.target.name, "preflight")
        self.emit(label.encode())
        before = pending.observe(target)
        self.record.save("before", observation=before)
        try:
            if self.stop or not self.connected or not self.logging_ok:
                return 1
            code = self.perform(output)
            if self.guest is not None and execution.uncertain(self.guest, code):
                self.halt_queue()
            return code
        except Exception:
            if self.guest is not None:
                self.halt_queue()
            raise
        finally:
            self.board.set(self.target.name, "verifying")
            after = pending.observe(target, self.node)
            self.observations = pending.compare(before, after)
            self.record.save("after", observation=after)

    def finish(self, row):
        code = row.get("exit_code")
        name = self.target.name
        message = row["status"].replace("_", " ")
        if code:
            message += f"  (exit {code})"
        if "duration_seconds" in row:
            message += f"  {row['duration_seconds']:.1f}s"
        if row["status"] == "unknown":
            message += "\n  Inspect target state before retrying. Completion unverified."
        if self.stop and row["status"] != "not_started":
            message += "\n  Interrupt received. No further work will be started."
        saved = []
        if self.observations:
            after = self.observations["after"]
            saved = findings.classify(name, after)
            self.alerts = findings.alerts(saved, after, self.observations["reboot"])
        named = f"  {name}  {message}"
        plain = "\n\n" + named + "\n"
        for alert in self.alerts:
            plain += "\n" + terminal.notice(alert, plain=True) + "\n"
        self.emit(plain.encode())
        try:
            self.log.close()
        except OSError:
            self.logging_ok = False
        self.outcome = 0 if row["status"] == "succeeded" and self.logging_ok else (code or 1)
        self.record.save("finished", result=row, observations=self.observations, findings=saved,
                         stop_requested=bool(self.stop), log_complete=self.logging_ok,
                         terminal_connected=self.connected)
        self.board.set(name, row["status"], duration=row.get("duration_seconds"),
                       value=f"(exit {code})" if code else "")


class GuestJob(MaintenanceJob):
    def __init__(self, item, node, base, batch_id, stack, stop, *, halt_queue, stop_dispatch):
        super().__init__(item.guest, item.guest, item.estimate, bool(item.receipt),
                         node, base, batch_id, stack, stop)
        self.receipt = item.receipt
        self.snapshot = item.snapshot
        self.halt_queue = halt_queue
        self.stop_dispatch = stop_dispatch

    def check_queue(self, output):
        if self.stop_dispatch():
            output(b"Queue halted before dispatch. No upgrade started.\n")
            raise execution.DispatchWithheld

    def perform(self, output):
        self.record.save("preflight")
        code = jobs.verify(self.guest, output, snapshot=self.snapshot)
        self.record.save("preflight_result", probe_exit=code)
        if code != 0:
            output(b"Preflight did not clear. No upgrade started.\n")
            return code
        self.check_queue(output)
        try:
            current = planner.decision(self.guest, planner.resources(), self.node)
        except (ValueError, OSError, subprocess.SubprocessError):
            current = "unknown"
        if current == "unknown":
            self.halt_queue()
        self.record.save("eligibility", observed=current)
        if current != "planned":
            output(b"Final eligibility check failed. No upgrade started.\n")
            return 1
        self.check_queue(output)
        self.record.save("dispatch")
        self.check_queue(output)
        self.dispatched = True
        self.board.set(self.target.name, "updating")
        return jobs.upgrade(self.guest, output, receipt=self.receipt, snapshot=self.snapshot)
