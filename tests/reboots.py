"""Simulated guest operations only, with a deny-by-default subprocess boundary."""
from contextlib import ExitStack
import io
from pathlib import Path
from types import SimpleNamespace
import threading
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from updater import inventory, reboots as rb, recovery as rc
from updater.recovery import configuration

OLD = "11111111-1111-1111-1111-111111111111"
NEW = "22222222-2222-2222-2222-222222222222"
BEFORE = dict(boot=OLD, flag=True, reasons=["dbus"])
AFTER = dict(boot=NEW, flag=False)


class Reboots(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        use = stack.enter_context
        use(patch.object(sys, "stdout", io.StringIO()))
        self.command = use(patch.object(subprocess, "run", side_effect=AssertionError))
        self.resources = use(patch.object(rb.planner, "resources", return_value=[{}]))
        self.profiles = {n:dict(id=i,units=["example"],parallel=i!=903)
                         for i,n in enumerate(["alpha","beta","infra","gamma"],901)}
        use(patch.object(rc, "profiles", return_value=self.profiles))
        self.config = use(patch.object(rc, "configuration", return_value=("digest",True)))
        self.ready = use(patch.object(rc, "ready", return_value=True))
        self.observe = use(patch.object(rb.pending, "observe", return_value=BEFORE))
        self.lock = use(patch.object(rb.execution, "exclusive"))
        self.tasks = []
        for name,profile in self.profiles.items():
            guest = inventory.Guest(name,profile["id"],"lxc")
            self.tasks.append(SimpleNamespace(guest=guest, node="node", outcome=0, logging_ok=True,
                connected=True, record=Mock(warning=False), observations=dict(after=BEFORE)))
        use(patch.object(inventory, "load", return_value=[job.guest for job in self.tasks]))
        self.targets = [rb.candidate(t,self.profiles) for t in self.tasks]
        self.target = self.targets[0]

    def test_kernel_review_and_recovery(self):
        job = self.tasks[0]
        sample = dict(boot=OLD, flag=False, kernel=dict(state="newer", running="old", target="new"))
        job.observations["after"] = sample
        self.assertIsNone(rb.candidate(job, self.profiles))
        for transport in ("ssh", "qga"):
            job.guest = inventory.Guest("alpha", 901, transport)
            target = rb.candidate(job, self.profiles)
            self.assertIsNotNone(target)
            self.assertFalse(rb.requested(job.guest, dict(sample, flag=None)))
            self.observe.return_value = dict(sample, kernel=dict(sample["kernel"],target="other"))
            self.assertEqual(rb.run_one(target, False)[0], "deferred")
            for running, result in [("old", "kernel_mismatch"), ("new", "recovered")]:
                self.observe.return_value = dict(AFTER, kernel=dict(running=running))
                self.assertEqual(rb.recover(target), (result, NEW))
        self.command.assert_not_called()

    def test_deferral_default(self):
        with patch.object(rb.pending_probe,"reboot",return_value=(True,["dbus"])), patch.object(
                sys.stdin,"isatty",return_value=True), patch.object(sys.stdout,"isatty",return_value=True), patch(
                "builtins.input",return_value="") as prompt:
            self.assertEqual(rb.select(self.tasks),[])
            self.assertIn("[D]efer",prompt.call_args.args[0])
            self.assertIn("Proxmox",sys.stdout.getvalue())

    def test_no_unverified_or_failed_guests(self):
        self.tasks[0].outcome=1
        self.tasks[1].record.warning=True
        self.tasks[2].observations=dict(after=AFTER)
        self.profiles.pop("gamma")
        with patch.object(rb.reboot_review,"review",side_effect=AssertionError):
            self.assertFalse(rb.select(self.tasks))

    def test_recheck(self):
        for change in (AFTER, dict(BEFORE,boot=NEW), dict(BEFORE,reasons=["other"]), {}):
            self.observe.return_value=change
            self.assertEqual(rb.run_one(self.target,[])[0],"deferred")
        self.observe.return_value=BEFORE
        self.config.return_value=("changed",True)
        self.assertEqual(rb.run_one(self.target,[])[0],"deferred")
        self.command.assert_not_called()

    def test_no_history_no_request(self):
        self.target.job.record.reboot.side_effect=OSError()
        with self.assertRaises(OSError):
            rb.run_one(self.target,[])
        self.command.assert_not_called()

    def test_lost_reply_no_retry(self):
        self.observe.side_effect=[BEFORE,AFTER,AFTER]
        self.command.side_effect=subprocess.TimeoutExpired("fake",1)
        self.assertEqual(rb.run_one(self.target,[])[0],"recovered")
        self.command.assert_called_once()
        events = self.target.job.record.reboot.call_args_list
        self.assertEqual([e.args[0] for e in events],["intent","recovered"])
        self.assertFalse(events[-1].kwargs["acknowledged"])

    def test_receipts_before_and_after(self):
        doc = {"version":1,"ok":True,"checks":[{"name":"web","ok":True}]}
        def ready(*args, before, report):
            report(doc)
            return True
        self.ready.side_effect = ready
        self.observe.side_effect = [BEFORE, AFTER, AFTER]
        self.command.side_effect = subprocess.TimeoutExpired("fake",1)
        self.assertEqual(rb.run_one(self.target,[])[0],"recovered")
        events = self.target.job.record.save.call_args_list
        self.assertEqual([c.kwargs["phase"] for c in events],["before","after"])
        self.assertTrue(all(c.args == ("health",) and c.kwargs["health"] == doc for c in events))

    def test_delayed_boot_and_service(self):
        self.observe.side_effect=[{},BEFORE,AFTER,AFTER,AFTER]
        self.ready.side_effect=[False,True]
        with patch.object(rb.backoff.time, "sleep") as sleep:
            self.assertEqual(rb.recover(self.target),("recovered",NEW))
            self.assertEqual([c.args[0] for c in sleep.call_args_list], [5,10,20])

    def test_recovery_deadline_and_boot_evidence(self):
        now = [0]
        def sleep(seconds):
            now[0] += seconds
        self.observe.side_effect = [AFTER] + [{}]*5
        self.ready.return_value = False
        with patch.object(rb.backoff, "time") as clock:
            clock.monotonic.side_effect = lambda: now[0]
            clock.sleep.side_effect = sleep
            self.assertEqual(rb.recover(self.target, timeout=100), ("unready", NEW))
            self.assertEqual([c.args[0] for c in clock.sleep.call_args_list], [5,10,20,30,30,5])
            self.assertEqual(now[0], 100)

    def test_incomplete_recovery(self):
        for data, expected in [(BEFORE,"unverified"),(AFTER,"unready")]:
            self.observe.return_value=data
            self.ready.return_value=False
            with patch.object(rb.backoff.time,"monotonic",side_effect=[0,1,301]):
                self.assertEqual(rb.recover(self.target)[0],expected)
        self.ready.return_value=True
        self.observe.return_value=dict(AFTER,flag=True)
        self.assertEqual(rb.recover(self.target)[0],"flag_pending")

    def test_single_summary_for_parallel_and_serial_failures(self):
        outcomes = dict(alpha="unverified", beta="recovered", infra="kernel_mismatch",
                        gamma="flag_pending")
        def result(target):
            return outcomes[target.choice.name], NEW
        with patch.object(rb, "request", return_value=True), patch.object(
                rb, "recover", side_effect=result), patch.object(rb.notifications, "send") as send:
            self.assertEqual(rb.execute(self.targets, []), 1)
        send.assert_called_once()
        mail, = send.call_args.args
        self.assertEqual(mail["Subject"], "[Labctl] 3 guests need attention")
        body = mail.get_body(("plain",)).get_content()
        for text in ("3 of 4", "alpha (901)", "confirm a new boot", "infra (903)",
                     "different kernel", "gamma (904)", "still requests a reboot"):
            self.assertIn(text, body)
        self.assertNotIn("beta", body)

    def test_final_failed_receipt_in_mail(self):
        from email import policy
        from email.parser import BytesParser
        def ready(*args, before, report):
            if not before:
                report(dict(ok=False, checks=[dict(name="web", ok=False, reason="timeout"),
                                              dict(name="worker", ok=True)]))
            return before
        self.ready.side_effect = ready
        self.observe.side_effect = [BEFORE, AFTER]
        self.command.side_effect = None
        with patch.object(rb, "request", return_value=True), patch.object(rb.backoff, "time") as clock:
            clock.monotonic.side_effect = [0, 1, 302]
            self.assertEqual(rb.execute([self.target], []), 1)
        self.command.assert_called_once()
        args, kwargs = self.command.call_args
        self.assertEqual(args[0], ["/usr/sbin/sendmail", "-i", "root"])
        mail = BytesParser(policy=policy.default).parsebytes(kwargs["input"])
        self.assertEqual(mail["Subject"], "[Labctl] 1 guest needs attention")
        self.assertEqual(mail.get_content_type(), "multipart/alternative")
        self.assertEqual([p.get_content_type() for p in mail.iter_parts()], ["text/plain", "text/html"])
        for part in mail.iter_parts():
            self.assertIn("web — timeout", part.get_content())
            self.assertNotIn("worker", part.get_content())

    def test_transient_and_deferred_silent(self):
        def ready(*args, before, report):
            if before:
                return True
            ok = self.ready.call_count > 2
            report(dict(ok=ok, checks=[dict(name="web", ok=ok)]))
            return ok
        self.ready.side_effect = ready
        self.observe.side_effect = [BEFORE, AFTER, AFTER, AFTER]
        with patch.object(rb, "request", return_value=True) as request, patch.object(
                rb.backoff.time, "sleep"), patch.object(rb.notifications, "send") as send:
            self.assertEqual(rb.execute([self.target], []), 0)
            self.ready.side_effect = None
            self.ready.return_value = False
            self.assertEqual(rb.execute([self.target], []), 1)
        request.assert_called_once()
        send.assert_not_called()

    def test_cancel_preserves_prior_failure_and_mail_error_is_secondary(self):
        stop = []
        def result(target):
            stop.append(True)
            return "unverified", None
        with patch.object(rb, "request", return_value=True), patch.object(
                rb, "recover", side_effect=result), patch.object(rb.notifications, "send",
                side_effect=OSError) as send, patch.object(sys, "stderr", io.StringIO()) as err:
            self.assertEqual(rb.execute(self.targets[2:], stop), 1)
        send.assert_called_once()
        self.assertIn("infra", send.call_args.args[0].get_body(("plain",)).get_content())
        self.assertNotIn("gamma", send.call_args.args[0].get_body(("plain",)).get_content())
        self.assertIn("Could not submit", err.getvalue())

    def test_configured_limits_keep_serial_guests_alone(self):
        for count, expected in ((1,[1,1,1,1]), (3,[2,1,1])):
            with patch.object(rb.settings, "limits", return_value=rb.settings.Limits(reboots=count)):
                self.assertEqual([len(w) for w in rb.waves(self.targets)], expected)
        with patch.object(rb.settings, "limits", return_value=rb.settings.Limits(reboots=3)):
            self.assertEqual([len(w) for w in rb.waves(self.targets[:2]+self.targets[3:])], [3])

    def test_parallel_group_and_isolated_failure(self):
        gate=threading.Barrier(2,timeout=3)
        calls=[]
        def mock(t,stop):
            calls.append(t.choice.name)
            if t in self.targets[:2]:
                gate.wait()
            return ("unready","failed") if t==self.target else ("recovered","ready")
        with patch.object(rb,"run_one",side_effect=mock):
            self.assertEqual(rb.execute(self.targets,[]),1)
        self.assertEqual(sorted(calls[:2]),["alpha","beta"])
        self.assertEqual(calls[2:],["infra","gamma"])

    def test_shared_failure_and_cancel(self):
        self.assertEqual(rb.execute(self.targets,[True]),1)
        self.resources.return_value=[]
        with self.assertRaises(ValueError):
            rb.execute(self.targets,[])
        self.command.assert_not_called()

    def test_guest_commands_only(self):
        self.command.side_effect=None
        self.command.return_value.returncode=0
        for route in ("lxc","qga","ssh"):
            rb.request(inventory.Guest("example",901,route),OLD)
            argv=self.command.call_args.args[0]
            self.assertEqual(argv[:3],["/usr/sbin/pct","exec","901"] if route=="lxc"
                             else ["/usr/sbin/qm","reboot","901"])
            self.assertNotIn("--force"," ".join(argv))
            if route=="lxc":
                self.assertIn("systemd-detect-virt",argv[-3])

    def test_dependency_only_when_both_selected(self):
        a,b,c,d = self.targets
        b.job.guest.reboot_after.append("alpha")
        c.job.guest.reboot_after.append("beta")
        self.assertEqual(list(rb.waves([b])),[[b]])
        def result(target, stop):
            return ("unverified","unknown") if target is a else ("recovered","ok")
        with patch.object(rb,"run_one",side_effect=result) as run:
            self.assertEqual(rb.execute([c,b,a,d],[]),1)
            self.assertCountEqual([x.args[0].choice.name for x in run.call_args_list],["alpha","gamma"])
        for target in (b,c):
            self.assertEqual(target.job.record.reboot.call_args.args[0],"deferred")

    def test_dependency_validation(self):
        a,b = (job.guest for job in self.tasks[:2])
        for names in (["absent"], ["beta","beta"], ["alpha"], "beta"):
            object.__setattr__(a,"reboot_after",names)
            with self.assertRaises(ValueError):
                inventory.validate([a,b])
        object.__setattr__(a,"reboot_after",["beta"])
        b.reboot_after.append("alpha")
        with self.assertRaises(ValueError):
            inventory.validate([a,b])

    def test_config_guard(self):
        with patch.object(rb.planner,"decision",return_value="planned"), patch.object(rc,"api") as api:
            for changes in ({"pending":0},{"delete":1},{"key":"lock"}):
                api.side_effect=[[],[{"key":"digest","value":"abc"},dict({"key":"test"},**changes)]]
                with self.assertRaises(ValueError):
                    configuration(self.target.job.guest,"node")


if __name__=="__main__":
    unittest.main(verbosity=2)
