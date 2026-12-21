"""Simulate scheduled rounds. Never query a host, send email or touch systemd."""
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from updater import monitor as m, health
from scripts import install as site, monitoring
from updater.transports import TransportError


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
