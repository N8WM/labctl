"""Exercise the actual guest CLI, scheduler, history and files with synthetic transports."""
from contextlib import ExitStack
import io
import json
import os
from pathlib import Path
import signal
import socket
import sys
import tempfile
from threading import Barrier, Event
from dataclasses import replace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from updater import apt_preview, cli, execution, history, inventory, jobs, pending, planner, preparation, sessions, single

ZERO = dict(added=0, upgraded=0, names=[], archive_bytes=0)
TOKEN = "f"*64


class GuestBatch(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.use = use = stack.enter_context
        self.limits = use(patch.object(single.settings, "limits", return_value=single.settings.Limits(updates=1)))
        work = Path(use(tempfile.TemporaryDirectory()))
        self.logs = work/"runs"
        use(patch.object(single, "LOG_DIR", self.logs))
        use(patch.object(jobs, "LOCK", work/"lock"))
        use(patch.object(history, "revision", return_value="fixture"))
        use(patch.dict(os.environ, TMUX="fixture"))
        use(patch.object(sessions, "snapshot", return_value=None))
        self.output = io.TextIOWrapper(io.BytesIO(), write_through=True)
        self.output.isatty = lambda: True
        use(patch.object(sys, "stdout", self.output))
        use(patch.object(sys.stdin, "isatty", return_value=True))
        self.answer = use(patch("builtins.input", return_value="y"))
        self.guests = [
            inventory.Guest("one",900,"lxc",fresh_preview=True, files={"update":"1"*64}),
            inventory.Guest("two",901,"ssh","demo","192.0.2.2"),
            inventory.Guest("three",902,"qga","admin"),
            inventory.Guest("parked",903,"lxc")]
        use(patch.object(inventory, "load", return_value=self.guests))
        node = socket.gethostname().split(".")[0]
        self.rows = [dict(name=g.name,vmid=g.id,node=node,type="lxc" if g.transport=="lxc" else "qemu",
                          status="stopped" if g.name=="parked" else "running") for g in self.guests]
        use(patch.object(planner, "resources", return_value=self.rows))
        from updater import review
        self.inspect = use(patch.object(review, "inspect", return_value=review.Result("a"*64, (), {})))
        self.fresh = use(patch.object(preparation, "fresh", return_value=(ZERO,TOKEN)))
        self.cached = use(patch.object(apt_preview, "probe", return_value=ZERO))
        self.observe = use(patch.object(pending, "observe", return_value=pending.unavailable()))
        self.verify = use(patch.object(jobs, "verify", return_value=0))
        self.clock = use(patch("updater.backoff.time"))
        self.elapsed = 0
        self.clock.monotonic.side_effect = lambda: self.elapsed
        def advance(seconds):
            self.elapsed += seconds
        self.clock.sleep.side_effect = advance
        self.health = use(patch("updater.health.status", return_value="ready"))
        self.mail = use(patch("updater.notifications.send"))
        self.upgrade = use(patch.object(jobs, "upgrade", return_value=0))

    def combined(self, flag=False):
        from updater import host, host_reboot
        self.use(patch.object(host, "local_node", return_value=True))
        self.prepare = self.use(patch.object(host, "prepare", return_value=(ZERO, {})))
        self.sim = self.use(patch.object(host, "preview", return_value=(ZERO, {})))
        self.stream = self.use(patch.object(execution, "stream", return_value=0))
        self.review = self.use(patch.object(host_reboot, "review", return_value="declined"))
        self.select = self.use(patch.object(single.reboots, "select", return_value=[]))
        self.observe.return_value = dict(flag=flag, boot="12345678-1234-1234-1234-123456789abc")

    def test_block_before_any_preparation(self):
        from updater import review
        self.combined()
        def inspect(g, *, resources):
            self.assertNotEqual(g.name, "parked")
            return review.Result(None, (("changed", "update"),), {})
        self.inspect.side_effect = inspect
        self.assertEqual(self.invoke(), 2)
        self.assertEqual(self.inspect.call_count, 3)
        for name in ("one", "two", "three"):
            self.assertIn(f"{name}  changed  update".encode(), self.output.buffer.getvalue())
        for action in (self.prepare, self.fresh, self.cached, self.answer, self.verify, self.upgrade):
            action.assert_not_called()

    def test_review_cancel_untracked(self):
        from updater import review
        self.inspect.return_value = review.Result("a"*64, (("untracked", "health"),), {})
        self.answer.return_value = ""
        self.assertEqual(self.invoke("two", "three"), 2)
        self.answer.assert_called_once()
        self.verify.assert_not_called()
        self.upgrade.assert_not_called()
        self.assertIn(b"two  untracked  health", self.output.buffer.getvalue())

    def test_combined_success(self):
        self.combined()
        def answer(prompt):
            self.assertIn("[y/N]", prompt)
            self.stream.assert_not_called()
            self.upgrade.assert_not_called()
            with execution.exclusive(jobs.LOCK):
                pass
            return "y"
        self.answer.side_effect = answer
        def run_host(argv, output, timeout):
            self.upgrade.assert_not_called()
            self.assertIsNone(timeout)
            self.assertEqual(argv[-1], "--prepared")
            with self.assertRaises(execution.LockBusy), execution.exclusive(jobs.LOCK):
                pass
            return 0
        self.stream.side_effect = run_host
        self.assertEqual(self.invoke(), 0)
        self.answer.assert_called_once()
        self.stream.assert_called_once()
        self.prepare.assert_called_once()
        self.sim.assert_called_once()
        self.fresh.assert_called_once()
        self.review.assert_not_called()
        self.assertEqual([c.args[0].name for c in self.upgrade.call_args_list], ["one","two","three"])
        self.assertEqual(self.upgrade.call_args_list[0].kwargs["receipt"],TOKEN)
        rows = self.records()
        self.assertEqual(set(rows), {"host","one","two","three"})
        for row in rows.values():
            self.assertGreaterEqual(row["preparation_seconds"], 0)
            self.assertGreaterEqual(row["duration_seconds"], 0)
        self.assertEqual(len({r["batch_id"] for r in rows.values()}), 1)
        self.assertIn(b"4/4 succeeded", self.output.buffer.getvalue())
        self.assertIn(b"APT MB", self.output.buffer.getvalue())
        from datetime import datetime, timezone
        from updater import retention
        folder = self.logs / (rows["host"]["run_id"]+".run")
        self.assertTrue(retention.inspect(folder,datetime.now(timezone.utc)).dispatched)
        self.assertNotIn(b"host  /  None", self.output.buffer.getvalue())

    def test_combined_host_only_if_all_parked(self):
        self.combined()
        for row in self.rows:
            row["status"] = "stopped"
        self.assertEqual(self.invoke(), 0)
        self.assertIn("host only", self.answer.call_args.args[0])
        self.fresh.assert_not_called()
        self.stream.assert_called_once()
        self.upgrade.assert_not_called()

    def test_combined_busy(self):
        self.combined()
        with execution.exclusive(jobs.LOCK):
            self.assertEqual(self.invoke(), 75)
        self.prepare.assert_not_called()
        self.upgrade.assert_not_called()

    def test_combined_eligibility_blocks_before_refresh(self):
        self.combined()
        self.rows[1]["lock"] = "backup"
        self.assertEqual(self.invoke(), 2)
        self.prepare.assert_not_called()
        self.upgrade.assert_not_called()

    def test_combined_details_decline(self):
        self.combined()
        self.answer.side_effect = ["d",""]
        self.assertEqual(self.invoke(), 2)
        self.prepare.assert_called_once()
        self.fresh.assert_called_once()
        self.verify.assert_not_called()
        self.stream.assert_not_called()
        self.upgrade.assert_not_called()

    def test_parallel_timings_ignore_display_and_confirmation(self):
        from threading import local
        self.combined()
        clock = local()
        together = Barrier(3)
        durations = {"host": 1, "one": 2, "two": 3, "three": 4}

        def advance(seconds):
            clock.now = getattr(clock, "now", 0) + seconds

        def estimate(guest, *args):
            together.wait(timeout=5)
            advance(durations[guest.name])
            if guest.name == "two":
                raise ValueError("cached estimate unavailable")
            return ZERO, TOKEN if guest.fresh_preview else None

        def prepare_host():
            advance(durations["host"])
            return ZERO, {}

        self.prepare.side_effect = prepare_host
        self.stream.side_effect = lambda *args: advance(7) or 0
        self.answer.side_effect = lambda prompt: advance(120) or "y"
        with patch.object(execution, "time") as timer, \
                patch.object(preparation, "_estimate", side_effect=estimate), \
                patch.object(preparation.dashboard.Dashboard, "preview",
                             side_effect=lambda *args: advance(10)):
            timer.monotonic.side_effect = lambda: getattr(clock, "now", 0)
            self.assertEqual(self.invoke(), 0)
        rows = self.records()
        self.assertEqual({n: r["preparation_seconds"] for n, r in rows.items()}, durations)
        self.assertEqual(rows["host"]["duration_seconds"], 7)
        for name in ("one", "two", "three"):
            self.assertEqual(rows[name]["duration_seconds"], 0)

    def test_combined_failed_preparation(self):
        self.combined()
        self.fresh.side_effect = ValueError("fixture")
        self.assertNotEqual(self.invoke(), 0)
        self.answer.assert_not_called()
        self.stream.assert_not_called()
        self.upgrade.assert_not_called()

    def test_combined_host_changed(self):
        self.combined()
        self.sim.return_value = (ZERO, {"changed":"version"})
        self.assertNotEqual(self.invoke(), 0)
        self.stream.assert_not_called()
        self.upgrade.assert_not_called()

    def test_combined_host_failure(self):
        self.check_host_failure()

    def check_host_failure(self):
        self.combined(True)
        self.stream.return_value = 100
        self.assertEqual(self.invoke(), 1)
        self.upgrade.assert_not_called()
        self.assertEqual(self.records()["one"]["status"], "not_started")
        self.review.assert_not_called()
        self.select.assert_not_called()

        self.health.assert_called_once()
        self.assertEqual(self.records()["host"]["post_health"]["status"], "passed")

    def test_parallel_host_failure_still_verifies(self):
        self.limits.return_value = single.settings.Limits()
        self.check_host_failure()

    def test_configuration_checked_before_work(self):
        self.limits.side_effect = ValueError("invalid concurrency")
        with patch.object(sys, "stderr", io.StringIO()), patch.object(planner, "resources") as query:
            for args in (["list","--json"], ["plan"], ["health"], ["preflight"],
                         ["update","host"], ["update","one"], ["update"]):
                self.assertEqual(cli.main(ROOT, args), 2, args)
            query.assert_not_called()
        self.answer.assert_not_called()
        self.upgrade.assert_not_called()

    def test_combined_interrupt_drains_host(self):
        self.combined(True)
        def running(argv, emit, timeout):
            signal.raise_signal(signal.SIGINT)
            emit(b"host completed after signal")
            return 0
        self.stream.side_effect = running
        self.assertEqual(self.invoke(), 1)
        self.assertEqual(self.records()["host"]["status"], "succeeded")
        self.assertNotIn(b"host completed after signal",self.output.buffer.getvalue())
        self.assertIn(b"host completed after signal",next(self.logs.glob("*.run/host/output.log")).read_bytes())
        self.upgrade.assert_not_called()
        self.review.assert_not_called()

    def test_combined_history_failure(self):
        self.combined(True)
        save = history.Record.save
        def fail(record, stage, **fields):
            if record.ids["job_id"] == "one" and stage == "finished":
                record.warning = True
            return save(record, stage, **fields)
        with patch.object(history.Record, "save", fail):
            self.assertEqual(self.invoke(), 1)
        self.upgrade.assert_called_once()
        self.assertEqual(self.records()["two"]["status"], "not_started")
        self.review.assert_not_called()
        self.select.assert_not_called()

    def test_combined_log_failure_during_guest(self):
        self.combined(True)
        original = single.GuestJob.emit
        def simulate_error(task, data, **kw):
            if data == b"write failure":
                task.logging_ok = False
            original(task, data, **kw)
        completed = []
        def update(g, emit, **kwargs):
            emit(b"write failure")
            completed.append(g.name)
            return 0
        self.upgrade.side_effect = update
        with patch.object(single.GuestJob, "emit", simulate_error):
            self.assertEqual(self.invoke(), 1)
        self.assertEqual(completed, ["one"])
        self.assertEqual(self.records()["two"]["status"], "not_started")
        self.review.assert_not_called()
        self.select.assert_not_called()

    def test_combined_known_failure(self):
        self.combined(True)
        self.upgrade.side_effect = [1,0,0]
        self.assertEqual(self.invoke(), 1)
        self.assertEqual(self.upgrade.call_count,3)
        self.review.assert_not_called()

    def test_combined_unknown(self):
        self.combined(True)
        self.upgrade.side_effect = [0,255]
        self.assertEqual(self.invoke(), 1)
        self.assertEqual(self.records()["three"]["status"], "not_started")
        self.review.assert_not_called()
        self.select.assert_not_called()

    def test_combined_reboot(self):
        self.combined(True)
        self.review.return_value = "requested"
        self.assertEqual(self.invoke(), 0)
        self.review.assert_called_once()
        self.select.assert_not_called()
        self.health.assert_not_called()

    def test_combined_unknown_request(self):
        self.combined(True)
        self.review.return_value = "unverified"
        self.assertEqual(self.invoke(), 1)
        self.select.assert_not_called()

    def test_combined_decline_host_reboot(self):
        self.combined(True)
        self.assertEqual(self.invoke(), 0)
        self.review.assert_called_once()
        self.assertEqual([t.guest.name for t in self.select.call_args.args[0]], ["one","two","three"])

    def test_post_health_after_declined_host_reboot(self):
        self.combined(True)
        self.assertEqual(self.invoke(), 0)
        self.assertCountEqual([c.args[0].name if c.args[0] else "host"
                               for c in self.health.call_args_list], ["host","one","two","three"])
        self.mail.assert_not_called()

    def test_post_health_only_remaining_targets(self):
        self.combined()
        def execute(tasks, cancel):
            tasks[0].recovery_status = "recovered"
            tasks[1].recovery_status = "unready"
            # Third guest deferred before dispatch.
            return 1
        self.select.side_effect = lambda tasks: tasks
        with patch.object(single.reboots, "execute", side_effect=execute):
            self.assertEqual(self.invoke(), 1)
        self.assertCountEqual([c.args[0].name if c.args[0] else "host"
                               for c in self.health.call_args_list], ["host","three"])
        self.mail.assert_not_called()

    def test_post_health_preserves_verdict_and_sends_one_summary(self):
        def probe(guest, report):
            if guest and guest.name == "three":
                return "basic"
            report(dict(version=1,ok=False,checks=[dict(name="web",ok=False,reason="timeout")]))
            return "failed"
        self.health.side_effect = probe
        with patch("updater.checks.guest_check",side_effect=AssertionError):
            self.assertEqual(self.invoke("guests"),1)
        self.mail.assert_called_once()
        message, = self.mail.call_args.args
        self.assertIn("2 targets",message["Subject"])
        for part in message.iter_parts():
            for text in ("Post-update health","one (900)","two (901)","web — timeout"):
                self.assertIn(text,part.get_content())
            self.assertNotIn("three",part.get_content())
        rows = self.records()
        self.assertEqual(rows["one"]["status"], "succeeded")
        self.assertEqual(rows["one"]["post_health"]["status"], "failed")
        self.assertEqual(rows["one"]["post_health"]["health"]["ok"], False)
        self.assertEqual(rows["three"]["post_health"]["status"], "basic")
        self.assertEqual(rows["one"]["findings"][-1]["severity"], "warning")

    def test_failed_update_still_checked_preflight_failure_skipped(self):
        self.check_preflight_and_failed_update()

    def test_parallel_preflight_and_failed_update(self):
        self.limits.return_value = single.settings.Limits()
        self.check_preflight_and_failed_update()

    def check_preflight_and_failed_update(self):
        self.verify.side_effect = lambda g, *a, **kw: int(g.name == "two")
        self.upgrade.side_effect = lambda g, *a, **kw: 17 if g.name == "one" else 0
        self.assertEqual(self.invoke("guests"), 1)
        self.assertCountEqual([c.args[0].name for c in self.health.call_args_list], ["one","three"])
        rows = self.records()
        self.assertEqual(rows["one"]["exit_code"], 17)
        self.assertEqual(rows["one"]["post_health"]["status"], "passed")
        self.assertNotIn("post_health", rows["two"])
        self.assertEqual(rows["two"]["last_stage"], "preflight_result")
        self.assertEqual(rows["two"]["status"], "failed")
        self.mail.assert_not_called()

    def test_only_unresolved_services_retry(self):
        times = {g.name: [] for g in self.guests}
        def probe(guest, report):
            times[guest.name].append(self.elapsed)
            if guest.name == "one" and self.elapsed < 95:
                report(dict(version=1, ok=False, checks=[dict(name="web",ok=False)]))
                return "failed"
            return "basic" if guest.name == "two" else "ready"
        self.health.side_effect = probe
        self.assertEqual(self.invoke("guests"), 0)
        self.assertEqual(times, dict(one=[0,5,15,35,65,95],two=[0],three=[0],parked=[]))
        self.assertEqual(self.upgrade.call_count,3)
        self.assertEqual(self.verify.call_count,3)
        evidence = self.records()["one"]["post_health"]
        self.assertEqual(evidence["attempts"],6)
        self.assertNotIn("health", evidence)
        self.mail.assert_not_called()

    def test_identity_change_during_backoff(self):
        def change(guest, report):
            if guest.name == "one":
                self.rows[0]["name"] = "replacement"
                return "failed"
            return "ready"
        self.health.side_effect = change
        self.assertEqual(self.invoke("guests"), 1)
        self.assertEqual(self.health.call_count, 3)
        self.assertEqual(self.elapsed, 5)
        self.assertEqual(self.records()["one"]["post_health"]["detail"], "guest state mismatch")
        self.mail.assert_called_once()

    def test_unsafe_script_never_retried(self):
        self.health.return_value = "unsafe"
        self.assertEqual(self.invoke("guests"), 1)
        self.assertEqual(self.health.call_count, 3)
        self.clock.sleep.assert_not_called()
        self.mail.assert_called_once()

    def test_parallel_post_health_rechecks_identity(self):
        self.limits.return_value = single.settings.Limits()
        self.check_post_health_identity()

    def test_post_health_rechecks_identity(self):
        self.check_post_health_identity()

    def check_post_health_identity(self):
        def change(tasks):
            self.rows[1]["name"] = "replacement"
            return []
        with patch.object(single.reboots, "select", side_effect=change):
            self.assertEqual(self.invoke("guests"),1)
        self.assertEqual(self.records()["two"]["post_health"]["status"], "unknown")
        self.clock.sleep.assert_not_called()
        self.assertCountEqual([c.args[0].name for c in self.health.call_args_list],["one","three"])
        self.mail.assert_called_once()

    def test_pending_warning_in_final_results(self):
        self.observe.return_value = dict(flag=True, reasons=["dbus"])
        with patch.dict(os.environ, TERM="xterm", COLUMNS="80", NO_COLOR=""):
            self.assertEqual(self.invoke("two", "three"), 0)
        live, results = self.output.buffer.getvalue().rsplit(b"2/2 succeeded",1)
        self.assertNotIn(b"UPDATER", live)
        self.assertNotIn(b"dbus", live)
        self.assertIn(b"Reboot required", results)
        self.assertNotIn(b"dbus", results)
        self.assertEqual(results.count(b"Reboot required"), 2)
        self.assertIn(b"\x1b[1;33m", results)
        for log in self.logs.glob("*.run/*/output.log"):
            self.assertNotIn(b"\x1b", log.read_bytes())
        self.answer.assert_called_once()

    def test_batch_reboot_review(self):
        from updater import reboots, recovery, pending_probe
        old = dict(flag=True, boot="12345678-1234-1234-1234-123456789abc", reasons=["dbus"])
        new = dict(flag=False, boot="abcd1234-1234-1234-1234-123456789abc")
        profiles = {g.name:dict(id=g.id,units=["test"]) for g in self.guests}
        self.observe.side_effect = [old]*6 + [old,new,new]*3
        self.answer.side_effect = ["yes","all"]
        with patch.object(recovery,"profiles",return_value=profiles), patch.object(
                recovery,"configuration",return_value=("hash",True)), patch.object(
                recovery,"ready",return_value=True), patch.object(pending_probe,"reboot",return_value=(True,["dbus"])), patch.object(
                reboots,"request",return_value=True) as request:
            self.assertEqual(self.invoke("guests"),0)
        self.assertEqual([c.args[0].name for c in request.call_args_list], ["one","two","three"])
        self.assertEqual(self.answer.call_count,2)
        self.health.assert_not_called()
        self.mail.assert_not_called()
        self.assertIn("[D]efer",self.answer.call_args.args[0])
        self.assertTrue(all(r["reboot_action"]=="recovered" for r in self.records().values()))

    def invoke(self, *names):
        return cli.main(ROOT, ["update", *names])

    def records(self):
        return {r["job_id"]:r for r in history.records(self.logs)}

    def test_cli_batch_isolated_and_one_prompt(self):
        def simulate(g, emit, **kwargs):
            self.assertEqual(kwargs, {"receipt":TOKEN if g.name=="one" else None, "snapshot":"a"*64})
            with self.assertRaises(BlockingIOError), execution.exclusive(jobs.LOCK):
                pass
            emit(f"output-only-{g.name}\n".encode())
            if g.name=="two":
                self.assertEqual(self.records()["one"]["status"],"succeeded")
            return 0
        self.upgrade.side_effect = simulate
        self.assertEqual(self.invoke("guests"),0)
        self.answer.assert_called_once()
        self.assertIn("[y/N]",self.answer.call_args.args[0])
        self.assertEqual([c.args[0].name for c in self.upgrade.call_args_list], ["one","two","three"])
        rows = self.records()
        self.assertEqual(set(rows), {"one","two","three"})
        self.assertEqual(len({r["batch_id"] for r in rows.values()}),1)
        for name,r in rows.items():
            path = self.logs/(r["run_id"]+".run")/name/"output.log"
            self.assertEqual(path.stat().st_mode & 0o777,0o600)
            self.assertEqual([x for x in path.read_text().splitlines() if x.startswith("output-only-")],
                             ["output-only-"+name])
        for path in self.logs.rglob("*"):
            if path.is_file():
                self.assertNotIn(TOKEN,path.read_text())
        self.assertEqual(self.observe.call_count,6)
        self.assertIn(b"parked",self.output.buffer.getvalue())
        self.assertNotIn(b"output-only-",self.output.buffer.getvalue())

    def test_parallel_batch(self):
        self.limits.return_value = single.settings.Limits()
        self.combined()
        pair = Barrier(2, timeout=5)
        third = Event()
        def work(g, emit, **kwargs):
            self.assertTrue(self.stream.called)
            emit(f"line-{g.name}\n".encode())
            if g.name == "three":
                third.set()
            else:
                pair.wait()
                if g.name == "one":
                    self.assertTrue(third.wait(5))
            return 17 if g.name == "two" else 0
        self.upgrade.side_effect = work
        self.assertNotEqual(self.invoke(), 0)
        self.answer.assert_called_once()
        self.assertIn("up to 2 at once", self.answer.call_args.args[0])
        rows = self.records()
        for name in ("one", "two", "three"):
            row = rows[name]
            self.assertEqual(row["exit_code"], 17 if name == "two" else 0)
            path = self.logs/(row["run_id"]+".run")/name/"output.log"
            self.assertEqual([x for x in path.read_text().splitlines() if x.startswith("line-")],
                             ["line-"+name])
        self.assertIn(b"exit 17", self.output.buffer.getvalue())

    def test_parallel_lost_ack_drains_running_job(self):
        self.limits.return_value = single.settings.Limits()
        pair = Barrier(2, timeout=5)
        finished = Event()
        original = single.GuestJob.finish
        def finish(task, row):
            original(task, row)
            if row["name"] == "two":
                finished.set()
        def work(g, emit, **kwargs):
            pair.wait()
            if g.name == "two":
                return 255
            self.assertTrue(finished.wait(5))
            return 0
        self.upgrade.side_effect = work
        with patch.object(single.GuestJob, "finish", finish):
            self.assertNotEqual(self.invoke("guests"), 0)
        rows = self.records()
        self.assertEqual([rows[n]["status"] for n in ("one","two","three")],
                         ["succeeded","unknown","not_started"])

    def test_uncertainty_during_peer_preflight(self):
        self.limits.return_value = single.settings.Limits()
        pair = Barrier(2, timeout=5)
        halted = Event()
        original = single.GuestJob.finish
        def finish(task, row):
            original(task, row)
            if row["status"] == "unknown":
                halted.set()
        def check(g, *args, **kwargs):
            pair.wait()
            if g.name == "one":
                self.assertTrue(halted.wait(5))
            return 0
        self.verify.side_effect = check
        self.upgrade.return_value = 255
        with patch.object(single.GuestJob, "finish", finish):
            self.assertNotEqual(self.invoke("guests"), 0)
        self.upgrade.assert_called_once()
        self.assertEqual(self.upgrade.call_args.args[0].name, "two")

        row = self.records()["one"]
        self.assertEqual(row["status"], "not_started")
        self.assertIsNone(row["exit_code"])
        self.assertEqual(row["last_stage"], "preflight_result")

    def test_parallel_log_failure_stops_queue_and_drains_peer(self):
        self.limits.return_value = single.settings.Limits()
        pair = Barrier(2, timeout=5)
        failed = Event()
        original = single.GuestJob.emit
        def emit(task, data):
            if data == b"simulate log failure":
                task.logging_ok = False
                failed.set()
            original(task, data)
        def work(g, write, **kwargs):
            pair.wait()
            if g.name == "one":
                write(b"simulate log failure")
            else:
                self.assertTrue(failed.wait(5))
            return 0
        self.upgrade.side_effect = work
        with patch.object(single.GuestJob, "emit", emit):
            self.assertNotEqual(self.invoke("guests"), 0)
        self.assertEqual(self.upgrade.call_count, 2)
        rows = self.records()
        self.assertEqual(rows["two"]["status"], "succeeded")
        self.assertEqual(rows["three"]["status"], "not_started")
        self.health.assert_not_called()

    def test_parallel_worker_exception(self):
        self.limits.return_value = single.settings.Limits()
        pair = Barrier(2, timeout=5)
        halted = Event()
        finish = single.GuestJob.finish
        def record(task, row):
            finish(task, row)
            if task.target.name == "one":
                halted.set()
        def work(g, emit, **kwargs):
            pair.wait()
            if g.name == "one":
                raise RuntimeError("unexpected worker error")
            self.assertTrue(halted.wait(5))
            return 0
        self.upgrade.side_effect = work
        with patch.object(single.GuestJob, "finish", record), self.assertRaisesRegex(
                RuntimeError, "unexpected worker error"):
            self.invoke("guests")
        rows = self.records()
        self.assertEqual([rows[n]["status"] for n in ("one","two","three")],
                         ["unknown","succeeded","not_started"])
        self.assertEqual(rows["two"]["exit_code"], 0)
        self.assertEqual(self.upgrade.call_count, 2)

    def test_serial_worker_exception(self):
        self.upgrade.side_effect = RuntimeError("unexpected worker error")
        with self.assertRaisesRegex(RuntimeError, "unexpected worker error"):
            self.invoke("guests")
        rows = self.records()
        self.assertEqual([rows[n]["status"] for n in ("one","two","three")],
                         ["unknown","not_started","not_started"])
        self.upgrade.assert_called_once()

    def test_dependencies_do_not_expand_selection(self):
        self.limits.return_value = single.settings.Limits()
        self.guests[0] = replace(self.guests[0], update_after=["two"])
        self.guests[2] = replace(self.guests[2], update_after=["parked"])
        self.upgrade.side_effect = lambda g,*a,**kw: 1 if g.name == "two" else 0
        self.assertNotEqual(self.invoke("guests"), 0)
        self.assertCountEqual([c.args[0].name for c in self.upgrade.call_args_list], ["two","three"])
        self.assertEqual(self.records()["one"]["status"], "blocked")

    def test_selection_order_and_binding(self):
        self.assertEqual(self.invoke("three","two"),0)
        self.assertEqual([c.args[0].name for c in self.upgrade.call_args_list],["two","three"])
        self.fresh.assert_not_called()
        self.cached.assert_called()
        self.answer.assert_called_once()

    def test_declined(self):
        self.answer.return_value=""
        self.assertEqual(self.invoke("guests"),2)
        self.verify.assert_not_called()
        self.upgrade.assert_not_called()
        self.assertFalse(self.logs.exists())

    def test_invalid_selection(self):
        for args in (("host","two"),("host","guests"),("guests","one"),("one","one"),("absent","three")):
            with patch.object(sys,"stderr",io.StringIO()):
                self.assertNotEqual(self.invoke(*args),0)
        self.fresh.assert_not_called()
        self.cached.assert_not_called()
        self.upgrade.assert_not_called()

    def test_busy(self):
        with execution.exclusive(jobs.LOCK):
            self.assertEqual(self.invoke("guests"),75)
        self.upgrade.assert_not_called()

    def test_known_failure_continues(self):
        self.upgrade.side_effect=[17,0,0]
        self.assertNotEqual(self.invoke("guests"),0)
        self.assertEqual(self.records()["one"]["exit_code"],17)
        self.assertEqual(self.records()["three"]["status"],"succeeded")

    def test_ssh_disconnect_halts(self):
        self.upgrade.side_effect=[0,255]
        self.assertNotEqual(self.invoke("guests"),0)
        rows=self.records()
        self.assertEqual(rows["two"]["status"],"unknown")
        self.assertEqual(rows["three"]["status"],"not_started")
        self.assertEqual(self.upgrade.call_count,2)

    def test_stop_after_current(self):
        def signal_stop(*args,**kwargs):
            signal.raise_signal(signal.SIGINT)
            return 0
        self.upgrade.side_effect=signal_stop
        self.assertNotEqual(self.invoke("guests"),0)
        self.upgrade.assert_called_once()
        rows=self.records()
        self.assertEqual(rows["one"]["status"],"succeeded")
        self.assertEqual(rows["two"]["status"],"not_started")

    def test_power_changes_never_enlarge_scope(self):
        def confirm(prompt):
            self.rows[1]["status"]="stopped"
            self.rows[3]["status"]="running"
            return "yes"
        self.answer.side_effect=confirm
        self.assertNotEqual(self.invoke("guests"),0)
        self.assertEqual([c.args[0].name for c in self.upgrade.call_args_list],["one","three"])
        self.assertEqual(self.records()["two"]["status"],"stopped")


if __name__=="__main__":
    unittest.main(verbosity=2)
