"""Simulate scheduled rounds. Never query a host, send email or touch systemd."""
from pathlib import Path
import io
import json
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from updater import monitor as m, health
from scripts import install as site, monitoring
from updater.transports import TransportError


REAL_UNIT_STATE = site.unit_state


def units(active):
    return active, dict(ActiveState="active" if active else "inactive"), dict(ActiveState="inactive")


class Rounds(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(site, "BASE", base))
        self.enterContext(patch.object(site, "LOCK", base/"lock"))
        self.enterContext(patch.object(monitoring, "STATE", base/"state"))
        self.mail = self.enterContext(patch.object(m.notifications, "send"))
        self.enterContext(patch.object(m.sessions, "snapshot", return_value=None))
        self.enterContext(patch.object(site, "unit_state", return_value={"ActiveState": "inactive"}))
        self.enterContext(patch.object(m.inventory, "load", return_value=[]))
        self.plan = self.enterContext(patch.object(m.planner, "plan"))
        self.fetch = self.enterContext(patch.object(health, "fetch"))
        self.time = self.enterContext(patch.object(m.time, "time", return_value=1000))

    def cycle(self, **checks):
        self.time.return_value += 300
        self.plan.return_value = dict(node="node", error="", items=[
            dict(name="host", id=None, status="planned"),
            dict(name="offline", id=42, status="stopped")])
        if checks:
            ok = all(checks.values())
            doc = dict(version=1, ok=ok, checks=[
                dict(name=name, ok=value, reason="<slow>") for name, value in checks.items()])
            self.fetch.return_value = (int(not ok), json.dumps(doc).encode())
        m.scheduled()

    def test_outage_deduplication_mixed_recovery_and_second_outage(self):
        self.cycle(web=False)
        self.cycle(web=True)
        self.cycle(web=False)
        self.mail.assert_not_called()
        self.cycle(web=False, db=False)
        self.mail.assert_called_once()
        mail = self.mail.call_args.args[0]
        self.assertEqual(mail["Subject"], "[Labctl] 1 outage")
        self.assertIn("&lt;slow&gt;", mail.get_body(("html",)).get_content())
        self.assertIn("host / web", mail.get_body(("plain",)).get_content())
        self.cycle(web=True, db=False)
        mail = self.mail.call_args.args[0]
        self.assertEqual(mail["Subject"], "[Labctl] 1 outage, 1 recovery")
        self.assertIn("10 min", mail.get_body(("plain",)).get_content())
        self.cycle(db=False)
        self.cycle(web=False)
        self.assertEqual(self.mail.call_count, 2)
        self.cycle(web=False)
        self.assertEqual(self.mail.call_count, 3)
        self.cycle(web=True, db=True)
        self.cycle(web=True, db=True)
        self.assertEqual(self.mail.call_count, 4)
        self.assertEqual(self.mail.call_args.args[0]["Subject"], "[Labctl] 2 recoveries")
        self.assertEqual(m.load()["events"], [])
        self.assertEqual(monitoring.STATE.stat().st_mode & 0o777, 0o600)

    def test_probe_is_independent_and_omissions_do_not_recover(self):
        for _ in range(2):
            self.cycle(web=False)
        self.fetch.side_effect = TransportError("offline")
        self.cycle()
        self.cycle()
        self.fetch.side_effect = None
        self.fetch.return_value = (0, b"{}")
        self.cycle()
        self.assertEqual(self.mail.call_count, 2)
        self.cycle(db=True)
        self.assertEqual(len(m.load()["events"]), 1)
        self.assertEqual(m.load()["events"][0]["key"][-1], "web")
        self.cycle(web=True)
        self.assertEqual(m.load()["events"], [])

    def test_skips_busy_and_unplanned_targets(self):
        with m.execution.exclusive(site.LOCK):
            self.cycle(web=False)
        m.sessions.snapshot.return_value = {}
        self.cycle(web=False)
        m.sessions.snapshot.return_value = None
        site.unit_state.return_value = {"ActiveState": "activating"}
        self.cycle(web=False)
        self.fetch.assert_not_called()
        site.unit_state.return_value = {"ActiveState": "inactive"}
        self.cycle(web=False)
        self.fetch.assert_called_once_with(None)
        self.mail.assert_not_called()

    def test_independent_guest_identity_and_skipped_round(self):
        rows = [dict(name=name, id=index, health_state="failed")
                for index, name in enumerate(("a", "b"))]
        for now in (100, 400):
            m.process(m.load(), "node", rows, now)
        self.assertEqual(len(m.load()["events"]), 2)
        m.process(m.load(), "node", [], 700)
        self.mail.assert_called_once()
        m.process(m.load(), "node", [dict(rows[0], health_state="ready")], 1000)
        self.assertEqual(m.load()["events"][0]["key"][0], "b")

    def command(self, action):
        with patch.object(m, "os", wraps=m.os) as os_mock, patch.object(
                sys, "stdout", io.StringIO()) as out, patch.object(sys, "stderr", io.StringIO()) as err:
            os_mock.geteuid.return_value = 0
            code = m.manage(action)
        return code, out.getvalue(), err.getvalue()

    def test_invalid_settings_block_enable_but_allow_repair(self):
        with patch.object(m.settings, "limits", side_effect=ValueError("invalid concurrency")), \
                patch.object(monitoring, "configure", return_value=False) as configure, \
                patch.object(monitoring, "inspect_status", return_value=units(False)):
            with self.assertRaisesRegex(ValueError, "invalid concurrency"):
                self.command("enable")
            configure.assert_not_called()
            with self.assertRaisesRegex(ValueError, "invalid concurrency"):
                m.scheduled()
            self.plan.assert_not_called()
            self.assertIn("invalid concurrency", self.command("status")[1])
            self.assertEqual(self.command("disable")[0], 0)
            configure.assert_called_once_with(False)
            self.mail.assert_not_called()

    def test_test_mail_is_independent(self):
        with patch.object(m, "load") as load, patch.object(monitoring, "configure") as configure:
            self.assertEqual(self.command("test"), (0, "  Test email submitted.\n", ""))
            message = self.mail.call_args.args[0]
            self.assertIn("test", message["Subject"])
            for kind in ("plain", "html"):
                self.assertIn("Test only", message.get_body((kind,)).get_content())
            self.mail.side_effect = subprocess.TimeoutExpired("sendmail", 10)
            rc, out, err = self.command("test")
            self.assertEqual((rc, out), (1, ""))
            self.assertIn("Could not submit", err)
            load.assert_not_called()
            configure.assert_not_called()
            self.plan.assert_not_called()

    def test_cli_test_is_explicit(self):
        from updater import cli
        opt = cli.build_parser().parse_args(["monitor", "test"])
        self.assertEqual(opt.operation, "test")

    def test_confirm_only_changes(self):
        with patch.object(monitoring, "configure", side_effect=[True, False, True, False]), patch.object(
                m, "next_time", return_value="tomorrow"):
            for action in ("enable", "disable"):
                expected = (0, f"  Monitoring {action}d.\n", "")
                self.assertEqual(self.command(action), expected)
                self.assertEqual(self.command(action), expected)
        self.assertEqual(self.mail.call_count, 2)
        enabled, disabled = [c.args[0] for c in self.mail.call_args_list]
        self.assertIn("tomorrow", enabled.get_body(("plain",)).get_content())
        self.assertIn("stopped", disabled.get_body(("html",)).get_content())

    def test_timer_failure_and_delivery_failure(self):
        with patch.object(monitoring, "configure", side_effect=ValueError("timer")):
            with self.assertRaisesRegex(ValueError, "timer"):
                self.command("disable")
        self.mail.assert_not_called()
        self.mail.side_effect = OSError("mail")
        with patch.object(monitoring, "configure", return_value=True), patch.object(
                monitoring, "next_check", return_value=None):
            for action in ("enable", "disable"):
                self.assertEqual(self.command(action), (0, f"  Monitoring {action}d.\n",
                    "  Warning: Could not send confirmation email.\n"))

    def test_timer_schedule(self):
        row = {"unit": "labctl-monitor.timer", "next": 1234567890}
        with patch.object(site, "read", return_value=json.dumps([row])):
            self.assertEqual(monitoring.next_check(), 1234)
        for bad in ("", "[]", "{}", "null", "bad", json.dumps([dict(row, next=2**64-1)])):
            with patch.object(site, "read", return_value=bad):
                self.assertIsNone(m.next_time())
        with patch.object(site, "read", side_effect=OSError()):
            self.assertIsNone(m.next_time())

    def test_status(self):
        with patch.object(monitoring, "inspect_status", return_value=units(True)), patch.object(
                monitoring, "next_check", return_value=None):
            out = self.command("status")[1]
            self.assertIn("never", out)
            self.assertIn("unavailable", out)
            self.cycle(web=False)
            self.cycle(web=False, db=False)
            data = m.load()
            self.assertGreaterEqual(data["duration"], 0)
            out = self.command("status")[1]
            self.assertIn("1 confirmed, 1 pending", out)
            self.assertIn(f"({data['duration']:.1f}s)", out)
        with patch.object(monitoring, "inspect_status", return_value=units(False)), patch.object(
                m, "load", return_value=dict(checked=1000, events=[])):
            out = self.command("status")[1]
            self.assertNotIn("Next check", out)
            self.assertNotIn("0.0s", out)
            self.assertIn("none", out)

    def test_status_reports_failed_worker_even_with_recent_data(self):
        self.cycle(web=True)
        timer = site.BASE/"labctl-monitor.timer"
        service, link = timer.with_suffix(".service"), site.BASE/"link"
        def show(*args):
            if "list-timers" in args:
                return "[]"
            self.assertIn("Result", args[-1])
            if args[2] == service.name:
                return "ActiveState=failed\nResult=timeout\nLoadState=loaded"
            return "ActiveState=active\nLoadState=loaded\nActiveEnterTimestampMonotonic=1"
        with patch.object(monitoring, "paths", return_value=(timer, service, link)), \
                patch.object(site, "read", side_effect=show), \
                patch.object(site, "unit_state", REAL_UNIT_STATE):
            out = self.command("status")[1]
        self.assertIn("Service failed (timeout)", out)
        self.assertIn("journalctl", out)
        self.mail.assert_not_called()

    def test_stale_only_after_active_grace_period(self):
        _, timer, worker = units(True)
        data = dict(checked=None)
        timer["ActiveEnterTimestampMonotonic"] = "1000000"
        self.time.return_value = 10000
        with patch.object(m.time, "monotonic", return_value=1200) as clock:
            def warnings():
                return " ".join(m.round_warnings(data, timer, worker))
            self.assertFalse(warnings())
            data["checked"] = 1
            self.assertFalse(warnings())
            clock.return_value += 1
            self.assertIn("20 minutes", warnings())
            data["checked"] = None
            self.assertIn("20 minutes", warnings())
            data["checked"] = 9999
            self.assertFalse(warnings())
            data["checked"] = 10001
            self.assertIn("future", warnings())
            data["checked"] = 1
            timer["ActiveState"] = "inactive"
            self.assertFalse(warnings())
            timer["ActiveState"] = "failed"
            self.assertEqual(warnings(), "Timer failed")

    def test_rollback_completion_supersedes_partial_round(self):
        partial = dict(at=900, missed=1, total=2, next="web")
        data = dict(checked=1000, partial=partial)
        _, timer, worker = units(True)
        self.assertIsNone(m.current_partial(data))
        self.assertNotIn("Deferred", " ".join(m.round_warnings(data, timer, worker)))
        data["checked"] = None
        self.assertEqual(m.current_partial(data), partial)

    def test_unusable_timer_start_never_implies_a_missed_check(self):
        _, timer, worker = units(True)
        with patch.object(m.time, "monotonic", return_value=2000):
            for stamp in ("", "invalid", "0", "3000000000"):
                with self.subTest(stamp=stamp):
                    timer["ActiveEnterTimestampMonotonic"] = stamp
                    warnings = list(m.round_warnings({}, timer, worker))
                    self.assertEqual(len(warnings), 1)
                    self.assertIn("start time unavailable", warnings[0])

    def test_dispatch_budget_fits_service_timeout(self):
        from configparser import ConfigParser
        unit = ConfigParser()
        unit.read(ROOT / "systemd/labctl-monitor.service")
        timeout = unit["Service"]["TimeoutStartSec"]
        seconds = int(timeout[:-3]) * 60 if timeout.endswith("min") else int(timeout.removesuffix("s"))
        self.assertEqual(seconds, m.UNIT_TIMEOUT)
        self.assertGreater(m.DISPATCH_WINDOW, 0)
        self.assertLess(m.DISPATCH_WINDOW + health.PROBE_TIMEOUT +
                        m.notifications.SEND_TIMEOUT, m.UNIT_TIMEOUT)

    def test_incomplete_round_keeps_evidence_and_rotates(self):
        from types import SimpleNamespace
        guest = SimpleNamespace(name="web")
        m.inventory.load.return_value = [guest]
        self.cycle(http=False)
        previous = m.load()
        def plan(*args):
            return dict(node="node", error="", items=[
                dict(name="host", id=None, status="planned"),
                dict(name="web", id=1, status="planned")])
        self.plan.side_effect = plan
        self.time.return_value += 300
        with patch.object(m.settings, "limits", return_value=m.settings.Limits(health=1)), \
                patch.object(m.checks.backoff, "expired", side_effect=[False, True, False, True]), \
                patch.object(sys, "stderr", io.StringIO()) as log:
            m.scheduled()
            first = m.load()
            self.assertIn("Deferred 1 of 2", log.getvalue())
            self.assertEqual(first["checked"], previous["checked"])
            self.assertEqual(first["duration"], previous["duration"])
            self.assertEqual(first["partial"]["next"], "web")
            self.assertEqual(len(first["events"]), 1)
            self.mail.assert_called_once()
            self.fetch.return_value = (0, b"")
            m.scheduled()
            self.fetch.assert_called_with(guest)
            self.assertEqual(m.load()["events"], first["events"])
            self.mail.assert_called_once()
        with patch.object(monitoring, "inspect_status", return_value=units(True)), \
                patch.object(monitoring, "next_check", return_value=None):
            self.assertIn("Deferred 1 of 2", self.command("status")[1])
            m.scheduled()
            self.assertNotIn("partial", m.load())
            self.assertNotIn("Deferred", self.command("status")[1])
            self.assertEqual(m.load()["checked"], self.time.return_value)

    def test_no_fabricated_failures_when_budget_exhausted(self):
        with patch.object(m.checks.backoff, "expired", return_value=True), \
                patch.object(sys, "stderr", io.StringIO()):
            self.cycle(web=False)
            self.cycle(web=False)
        self.assertIsNone(m.load()["checked"])
        self.assertEqual(m.load()["events"], [])
        self.fetch.assert_not_called()
        self.mail.assert_not_called()

    def test_shared_email_components(self):
        n = m.notifications
        issues = [n.Issue("web <one>", "check failed")]
        for mail in (n.monitoring("node", issues), n.recovery("node", 1, issues),
                     n.recovery("node", 1, issues, startup=True),
                     n.recovery("node", 1, issues, post_update=True)):
            self.assertEqual(mail["To"], "root")
            self.assertIn("web <one>", mail.get_body(("plain",)).get_content())
            self.assertIn("web &lt;one&gt;", mail.get_body(("html",)).get_content())

    def test_delivery_retry_and_unverified_state(self):
        self.cycle(web=False)
        for ok in (False, True):
            self.mail.side_effect = OSError("unavailable")
            with self.assertRaises(OSError):
                self.cycle(web=ok)
            self.mail.side_effect = None
            self.cycle(web=ok)
        self.assertEqual(m.load()["events"], [])
        self.assertEqual(self.mail.call_count, 4)
        monitoring.STATE.write_text("custom")
        with self.assertRaisesRegex(ValueError, "unverified"):
            self.cycle(web=False)
        self.assertEqual(monitoring.STATE.read_text(), "custom")


if __name__ == "__main__":
    unittest.main()
