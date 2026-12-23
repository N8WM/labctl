"""Fake time, fake probes, no live guests or outbound notifications."""
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock,patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from updater import postboot as boot

A = "11111111-1111-1111-1111-111111111111"
B = "22222222-2222-2222-2222-222222222222"


class Startup(unittest.TestCase):
    def setUp(self):
        self.time = 0
        self.calls = []
        self.queue = []
        self.g = boot.inventory.Guest("demo",901,"lxc")
        self.on = [dict(key="digest",value="d"),dict(key="onboot",value=1)]

    def start(self,name):
        self.calls.append((name,self.time))
        code,lines = self.queue.pop(0)
        return Mock(poll=Mock(return_value=code), stdout=io.BytesIO("\n".join(lines).encode()))

    def wait(self,sec):
        self.time += sec

    def run_checks(self, names, limit=300):
        return boot.monitor(names,limit,self.start,lambda:self.time,self.wait)

    def test_backoff_only_unready(self):
        self.queue=[(0,["running",A,"services",A]),(11,[]),(12,["running"]),
                    (13,["running",A,"services"]),(12,[]),(11,[]),(0,[B,"services",B])]
        rows=self.run_checks(["done","slow"])
        self.assertEqual(rows["done"]["attempts"],1)
        self.assertEqual(rows["slow"]["state"],"ready")
        self.assertEqual(rows["slow"]["boot_changes"],1)
        times=[t for name,t in self.calls if name=="slow"]
        self.assertEqual([b-a-0.25 for a,b in zip(times,times[1:])],[5,10,20,30,30])

    def test_manual_check_only_once(self):
        self.queue = [(12, [])]
        rows = boot.monitor(["demo"], 300, self.start, lambda:self.time, self.wait, retry=False)
        self.assertEqual(rows["demo"]["attempts"], 1)
        self.assertEqual(rows["demo"]["state"], "unreachable")

    def test_health_receipt(self):
        doc = {"version":1,"ok":False,"checks":[{"name":"db","ok":False,"reason":"offline"}]}
        self.queue=[(13,["running",A,"services","receipt "+boot.json.dumps(doc)])]
        rows=self.run_checks(["demo"],2)
        self.assertEqual(rows["demo"]["health"],doc)
        self.assertIn("db (offline)",boot.summary({"guests":rows}))

    def test_evidence_survives_management_loss(self):
        self.queue=[(13,["running",A,"services"]),(12,[])]
        row=self.run_checks(["slow"],10)["slow"]
        self.assertEqual(self.time,10)
        self.assertEqual(row["boot"],A)
        self.assertIn("service_check_seen",row)
        self.assertEqual(row["state"],"unreachable")

    def test_serial_health_respects_deadline(self):
        self.queue = [(None, ["running"])]
        with patch.object(boot.settings, "limits", return_value=boot.settings.Limits(health=1)), \
                patch.object(boot, "cancel"):
            rows = self.run_checks(["first","second"], 5)
        self.assertEqual(self.calls, [("first",0)])
        self.assertEqual(rows["second"]["attempts"], 0)
        self.assertEqual(self.time, 5)

    def test_hung_worker_and_deadline(self):
        self.queue=[(None,["running",A,"services"])]*16
        with patch.object(boot,"cancel") as cancel:
            rows=self.run_checks(["a","b","c","d"],300)
        self.assertEqual(self.time,300)
        self.assertEqual(cancel.call_count,16)
        self.assertEqual(rows["a"]["state"],"service check timed out")

    def test_changed_boot_never_passes(self):
        self.queue=[(0,[A,"services",B])]
        self.assertNotIn(self.run_checks(["demo"],1)["demo"]["state"],boot.OK)

    def test_terminal_result_requires_proof(self):
        self.queue=[(20,[])]
        self.assertNotIn(self.run_checks(["demo"],1)["demo"]["state"],boot.OK)

    def test_off_does_not_touch_guest(self):
        with patch.object(boot.recovery,"api",return_value=self.on[:1]),patch.object(
                boot,"boot_id",side_effect=AssertionError):
            self.assertEqual(boot.probe(self.g,"node"),10)

    def test_no_script_is_reachable_only(self):
        with patch.object(boot.recovery,"api",return_value=self.on),patch.object(
                boot.planner,"resources",return_value=[]),patch.object(boot.planner,"decision",return_value="planned"),patch.object(
                boot,"boot_id",return_value=A),patch.object(boot.health,"status",return_value="basic"):
            self.assertEqual(boot.probe(self.g,"node"),20)

    def test_summary_and_notification(self):
        with patch.object(boot,"save") as save, patch.object(boot.notifications,"send") as notify, patch.object(
                boot,"monitor") as monitor:
            monitor.return_value=dict(demo=dict(state="reachable"))
            self.assertEqual(boot.run(True),0)
            notify.assert_not_called()
            monitor.return_value=dict(a=dict(state="mount mismatch"), b=dict(state="unreachable"))
            self.assertEqual(boot.run(False),1)
            self.assertIs(monitor.call_args.kwargs["retry"], False)
            notify.assert_not_called()
            save.assert_called_once()
            self.assertEqual(boot.run(True),1)
            self.assertIs(monitor.call_args.kwargs["retry"], True)
            notify.assert_called_once()
            mail, = notify.call_args.args
            for part in mail.iter_parts():
                self.assertIn("Mount mismatch", part.get_content())
                self.assertIn("labctl history --boots", part.get_content())

    def test_startup_report_error_without_inventory(self):
        with patch.object(boot.inventory, "load", side_effect=ValueError), patch.object(
                boot, "save"), patch.object(boot.notifications, "send") as send:
            self.assertEqual(boot.run(True), 1)
            mail, = send.call_args.args
            self.assertNotIn("0 guests", mail["Subject"])
            for part in mail.iter_parts():
                self.assertIn("Startup checks could not finish", part.get_content())

    def test_shared_layout_escapes_receipt(self):
        row = dict(state="service check failed", boot=A,
                   health=dict(checks=[dict(name="web", ok=False, reason="<timeout> & offline")]))
        with patch.object(boot.notifications, "send") as send:
            boot.notify(dict(guests={"demo": row, "healthy": dict(state="ready")}), [self.g])
        mail, = send.call_args.args
        plain, rich = [p.get_content() for p in mail.iter_parts()]
        for body in (plain, rich):
            self.assertIn("demo (901)", body)
            self.assertIn("Boot observed", body)
            self.assertIn("1 of 2", body)
            self.assertNotIn("healthy", body)
        self.assertIn("<timeout> & offline", plain)
        self.assertIn("&lt;timeout&gt; &amp; offline", rich)
        self.assertNotIn("<timeout>", rich)

    @patch.object(boot.reconcile,"apply")
    def test_history(self, reconcile):
        with tempfile.TemporaryDirectory() as d, patch.object(boot,"LOG",Path(d)):
            for i in range(23):
                boot.save(dict(boot=f"{i:08d}"+A[8:],guests={}))
            self.assertEqual(len(boot.files()),20)
            self.assertEqual(boot.files()[0].stat().st_mode & 0o777,0o600)


if __name__=="__main__":
    unittest.main(verbosity=2)
