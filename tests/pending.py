"""Offline observations, no dependency on host package versions or boot state."""
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from updater import findings, inventory, pending, pending_probe as probe


def alerts(sample, label):
    return findings.alerts(findings.classify("demo", sample), sample, label)


class Observations(unittest.TestCase):
    def test_marker_and_optional_reasons(self):
        with tempfile.TemporaryDirectory() as d:
            flag = Path(d)/"reboot-required"
            reasons = Path(str(flag)+".pkgs")
            self.assertEqual(probe.reboot(d), (False, None))
            flag.touch()
            self.assertEqual(probe.reboot(d), (True, None))
            reasons.write_text("dbus\ndbus\nlinux-base\n")
            self.assertEqual(probe.reboot(d), (True, ["dbus", "linux-base"]))
            reasons.write_text("x"*5000)
            self.assertEqual(probe.reboot(d), (True, None))
            reasons.chmod(0)
            self.assertEqual(probe.reboot(d), (True, None))
            with patch.object(probe.os, "stat", side_effect=PermissionError):
                self.assertEqual(probe.reboot(d), (None, None))

    def test_transitions(self):
        for a,b,label in [(True,True,"still pending"), (True,False,"cleared"),
                          (False,True,"newly observed"), (False,False,"absent"),
                          (True,None,"previously pending, unverified"),
                          (None,None,"unknown"), (None,True,"pending")]:
            result = pending.compare(dict(flag=a,boot="a"),dict(flag=b,boot="b"))
            self.assertEqual(result["reboot"],label)
            self.assertIs(result["boot_id_changed"],True)
        self.assertIsNone(pending.compare(dict(flag=True),dict(flag=False))["boot_id_changed"])

    def test_holds_independent_of_candidates(self):
        def pkg(name, old, new, hold):
            return NS(name=name, architecture="amd64", selected_state=hold,
                      current_ver=NS(ver_str=old), candidate=NS(ver_str=new))
        cache = NS(packages=[pkg("same","2","2",2),pkg("later","1","3",1),
                             pkg("held","1","2",2),pkg("older","3","2",1)])
        result=probe.collect(cache, NS(get_candidate_ver=lambda p:p.candidate),
                             NS(SELSTATE_HOLD=2,version_compare=lambda a,b:int(a)-int(b)))
        self.assertEqual(result["holds"],["held:amd64","same:amd64"])
        self.assertEqual(result["newer"],[["held:amd64","1","2",True],["later:amd64","1","3",False]])
        self.assertEqual(pending.valid_packages(result),result)

    def test_bad_package_data_preserves_marker(self):
        for value in (b"null", b"invalid", b"{}", b'{"count":false}'):
            data=pending.decode(b'{"flag":true}\n'+value)
            self.assertTrue(data["flag"])
            self.assertIsNone(data["packages"])

    def test_terminal_text_is_validated(self):
        pkg=dict(count=1,hold_count=0,newer=[["bad\x1b[31m","1","2",False]],holds=[])
        self.assertIsNone(pending.valid_packages(pkg))
        data=pending.decode(json.dumps(dict(flag=True,reasons=["\n"])).encode())
        self.assertIsNone(data["reasons"])

    def test_lost_transport_and_missing_python(self):
        guest=inventory.Guest("demo",901,"ssh",user="guest",address="192.0.2.1")
        for code in (255,127):
            with patch.object(subprocess,"run",return_value=NS(returncode=code,stdout=b"")) as run:
                data=pending.observe(guest)
                self.assertIsNone(data["flag"])
                self.assertIsNone(data["packages"])
                run.assert_called_once()
        with patch.object(subprocess,"run",side_effect=subprocess.TimeoutExpired("test",40)):
            self.assertIsNone(pending.observe(None)["flag"])

    def test_truncated_agent_output(self):
        guest=inventory.Guest("demo",901,"qga",user="guest")
        reply={"exited":1,"exitcode":0,"out-data":'{"flag":false}',"out-truncated":True}
        with patch.object(subprocess,"run",return_value=NS(returncode=0,stdout=json.dumps(reply))):
            self.assertIsNone(pending.observe(guest)["flag"])

    def test_ineligible_skipped(self):
        items=[dict(name="demo",status=s) for s in ("stopped","mismatch","disabled","blocked")]
        with patch.object(pending,"observe") as observe, patch.object(sys,"stdout",io.StringIO()):
            pending.report(dict(items=items,error=None),[],False)
            observe.assert_not_called()

    def test_identity_changed(self):
        guest=inventory.Guest("demo",901,"lxc")
        with patch.object(pending.planner,"resources",return_value=[]), patch.object(subprocess,"run") as run:
            self.assertIsNone(pending.observe(guest,"node")["flag"])
            run.assert_not_called()


    def test_standalone_report_classifies_once(self):
        guest = inventory.Guest("demo", 901, "lxc")
        plan = dict(items=[dict(name="demo", status="planned")], error=None)
        sample = dict(flag=False, reasons=None, lifecycle=dict(status="expiring", days_left=142),
                      packages=dict(count=0, hold_count=0, newer=[], holds=[]))
        with patch.object(pending,"observe",return_value=sample) as probe, \
             patch.object(findings,"classify",wraps=findings.classify) as classify, \
             patch.object(sys,"stdout",io.StringIO()) as out:
            self.assertEqual(pending.report(plan,[guest],True),0)
            row=json.loads(out.getvalue())["items"][0]
        probe.assert_called_once_with(guest)
        classify.assert_called_once()
        self.assertEqual(row["observation"],sample)
        self.assertEqual(findings.headline(row["findings"]),"WARNING")
        by_category={item["category"]: item for item in row["findings"]}
        self.assertEqual(by_category["os_lifecycle"],
                         dict(target="demo",category="os_lifecycle",severity="warning",
                              status="expiring",days_remaining=142))
        self.assertEqual(by_category["reboot"]["severity"],"info")
        self.assertEqual(by_category["packages"]["severity"],"info")

    def test_headline_ignores_unknown_values(self):
        self.assertEqual(findings.headline([dict(severity="warning"),dict(severity="urgent")]),"URGENT")
        self.assertEqual(findings.headline([None,dict(severity="\x1b[31m")]),"")

    def test_priorities(self):
        sample = dict(flag=False, packages=dict(count=0, hold_count=0, newer=[], holds=[]))
        for status, level in [("supported", None), ("lts_only", None),
                              ("expiring", "WARNING"), ("unknown", "WARNING"),
                              ("expired", "URGENT")]:
            sample["lifecycle"] = dict(status=status)
            messages = alerts(sample, "absent")
            self.assertEqual([m.severity.upper() for m in messages], [level] if level else [])
        sample["lifecycle"] = dict(status="supported", freshness="unknown")
        self.assertEqual(len(alerts(sample, "absent")), 1)

    def test_partial_alerts(self):
        sample = dict(flag=True, reasons=["dbus"], lifecycle=dict(status="supported"),
                      packages=dict(count=0, newer=[], hold_count=1, holds=["test:amd64"]))
        messages = alerts(sample, "still pending")
        self.assertEqual(len(messages), 2)
        self.assertIn("dbus", messages[0].items)
        self.assertIn("test:amd64", messages[1].title)
        missing = alerts(pending.unavailable(), "previously pending, unverified")
        self.assertEqual(len(missing), 1)
        self.assertIn("unverified", missing[0].title)

if __name__=="__main__":
    unittest.main(verbosity=2)
