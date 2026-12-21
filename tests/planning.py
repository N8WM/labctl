"""Offline planner contracts. No real guest calls."""
from dataclasses import replace
import io
import os
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from updater import cli, inventory, planner

G = inventory.Guest("example", 900, "lxc")
ROW = dict(name="example", vmid=900, type="lxc", node="local", status="running")


class CommandTests(unittest.TestCase):
    def test_help_offline(self):
        with patch.object(inventory, "load", side_effect=AssertionError), patch.object(
                cli.sessions, "start", side_effect=AssertionError):
            with patch.object(sys, "stdout", io.StringIO()) as out:
                self.assertEqual(cli.main(ROOT, []), 0)
                usage = out.getvalue()
            self.assertIn("host and all eligible guests", usage)
            for name in "update plan list health preflight pending history status attach".split():
                self.assertIn(name, usage)
                with self.subTest(name=name), patch.object(sys, "stdout", io.StringIO()) as out:
                    with self.assertRaises(SystemExit) as result:
                        cli.main(ROOT, [name, "--help"])
                    self.assertEqual(result.exception.code, 0)
                    self.assertIn("labctl " + name, out.getvalue().splitlines()[0])

    def test_invalid_modes_never_dispatch(self):
        with patch.object(sys, "stderr", io.StringIO()), patch.object(
                inventory, "load", side_effect=AssertionError), patch.object(
                cli.sessions, "start", side_effect=AssertionError):
            for line in ("--run demo", "--check", "check", "ru demo", "update demo --json",
                         "health --verb", "list --packages", "history --boots demo",
                         "history --boots --priority warning", "health -v --json", "attach demo",
                         "status --group vm", "update demo --group vm", "plan demo --group vm"):
                with self.subTest(line=line), self.assertRaises(SystemExit) as result:
                    cli.main(ROOT, line.split())
                self.assertEqual(result.exception.code, 2)

    def test_command_name_as_target(self):
        guests = [replace(G, name="health")]
        with patch.object(inventory, "load", return_value=guests), patch.object(
                cli.sessions, "start", return_value=0) as start:
            self.assertEqual(cli.main(ROOT, ["update","health"]),0)
            start.assert_called_once_with(ROOT, guests, "health")

    @patch("updater.notifications.send")
    def test_health_details_without_rechecking(self, send):
        doc = dict(version=1, ok=False, checks=[dict(name="web",ok=True),
                  dict(name="database",ok=False,reason="unreachable")])
        def probe(guest, report):
            report(doc)
            return "failed"
        with patch.object(inventory,"load",return_value=[G]), patch.object(
                planner,"resources",return_value=[ROW]), patch.object(
                planner.socket,"gethostname",return_value="local"), patch.object(
                cli.checks,"guest_check",side_effect=AssertionError), patch.object(
                cli.checks.health,"status",side_effect=probe) as check:
            for flag in ("", "-v", "--verbose", "--json"):
                check.reset_mock()
                with patch.object(sys,"stdout",io.StringIO()) as out:
                    self.assertEqual(cli.main(ROOT, ["health","example",*flag.split()]),1)
                    result = out.getvalue()
                check.assert_called_once()
                send.assert_not_called()
                if flag == "--json":
                    self.assertEqual(json.loads(result)["items"][0]["health"], doc)
                else:
                    self.assertIn("unreachable",result)
                    self.assertEqual("PASS  web" in result, bool(flag))
                    self.assertEqual("1/2 checks passed" in result, bool(flag))


class InventoryTests(unittest.TestCase):
    def test_reject_bad_entries(self):
        for change in (dict(name="host"), dict(id=True), dict(enabled="false"),
                       dict(name="../guest"), dict(transport="ssh"), dict(user="root"),
                       dict(transport="qga", user="-x"), dict(transport="http")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                inventory.validate([replace(G, **change)])

    def test_action_labels(self):
        for invalid in ("upgrade", {}, [True], [" "], ["a\nb"], ["\x1b[31m"], ["a"*161], ["a"]*21):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                inventory.validate([replace(G, actions=invalid)])

    def test_duplicates(self):
        for other in (replace(G,id=901), replace(G,name="two",enabled=False)):
            with self.assertRaises(ValueError):
                inventory.validate([G,other])

    def test_unknown_field(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"guests.toml"
            path.write_text('[[guest]]\nname="test"\nid=900\ntransport="lxc"\nenabeld=false')
            with self.assertRaises(ValueError):
                inventory.load(path)


class PlanningTests(unittest.TestCase):
    @patch.object(planner.socket, "gethostname", return_value="local")
    @patch.object(planner, "resources")
    def test_expected_work_only_on_eligible_targets(self, probe, hostname):
        guest = replace(G, actions=["Pull images", "Restart service"], impact="Dashboard")
        probe.return_value = [ROW]
        with patch.object(subprocess, "run", side_effect=AssertionError):
            report = planner.plan([guest], ["guests"])
        probe.assert_called_once()
        item, = report["items"]
        self.assertEqual(item["actions"], guest.actions)
        self.assertIn("Restart service", planner.scope(item))
        for change in (dict(status="stopped"), dict(lock="backup"), dict(name="other")):
            probe.return_value = [dict(ROW, **change)]
            item, = planner.plan([guest], ["guests"])["items"]
            self.assertEqual((item["actions"], item["impact"]), ([], ""))

    def test_unreported_work_is_not_an_empty_plan(self):
        row, = planner.plan([G], ["guests"], listing=True)["items"]
        self.assertIn("unreported", planner.scope(row))

    def test_read_only_groups(self):
        vm = inventory.Guest("box",901,"qga",user="admin")
        ssh = inventory.Guest("remote",902,"ssh",user="user",address="192.0.2.2",enabled=False)
        with patch.object(inventory,"load",return_value=[vm,G,ssh]), patch.object(
                planner,"resources",side_effect=AssertionError):
            for group,names in (("vm",["box","remote"]),("lxc",[G.name])):
                with patch.object(sys,"stdout",io.StringIO()) as out:
                    self.assertEqual(cli.main(ROOT,["list","--group",group,"--json"]),0)
                    items = json.loads(out.getvalue())["items"]
                    self.assertEqual([r["name"] for r in items],names)
                    if "remote" in names:
                        self.assertEqual(items[-1]["status"],"disabled")

    def test_empty_group_never_expands_to_host(self):
        with patch.object(inventory,"load",return_value=[G]), patch.object(
                planner,"resources",side_effect=AssertionError), patch.object(sys,"stdout",io.StringIO()) as out:
            self.assertEqual(cli.main(ROOT,["plan","--group","vm","--json"]),0)
            self.assertEqual(json.loads(out.getvalue())["items"],[])

    def test_group_cannot_start_jobs_or_mix_targets(self):
        with patch.object(sys,"stderr",io.StringIO()), patch.object(inventory,"load",side_effect=AssertionError):
            for args in (["update","demo"], ["attach"], ["history"], ["host"], ["plan","demo"]):
                with self.assertRaises(SystemExit):
                    cli.main(ROOT,[*args,"--group","vm"])

    def test_inventory_columns_and_narrow_terminal(self):
        g = replace(G,name="example-with-a-long-name",id=123456,impact="File sharing")
        for columns in ("40","100"):
            with patch.dict(os.environ, COLUMNS=columns), patch.object(
                    sys,"stdout",io.StringIO()) as out:
                cli.display(planner.plan([g],["guests"],listing=True))
                lines = out.getvalue().splitlines()
                self.assertTrue(all(len(line) <= int(columns) for line in lines))
                if columns == "100":
                    self.assertEqual(lines[1].index("ID")+2,lines[2].index("123456")+6)
                    self.assertEqual(lines[1].index("STATE"),lines[2].index("configured"))
                    self.assertEqual(lines[1].index("POSSIBLE"),lines[2].index("File sharing"))

    def test_selection(self):
        guests=[G,replace(G,name="other",id=901)]
        self.assertEqual(planner.select(guests,["other","example","example"]),(False,guests))
        self.assertEqual(planner.select(guests,["host"]),(True,[]))
        self.assertEqual(planner.select(guests,["guests"]),(False,guests))
        with self.assertRaises(ValueError):
            planner.select(guests,["not-found"])

    def test_status(self):
        for change,state in [({}, "planned"), (dict(status="stopped"), "stopped"),
                             (dict(status="paused"),"unknown"), (dict(node="elsewhere"),"mismatch"),
                             (dict(name="different"),"mismatch"), (dict(type="qemu"),"mismatch"),
                             (dict(lock="backup"),"blocked"),(dict(template=1),"blocked")]:
            with self.subTest(change=change):
                self.assertEqual(planner.decision(G,[dict(ROW,**change)],"local"),state)
        for rows in ([],[ROW,ROW]):
            self.assertEqual(planner.decision(G,rows,"local"),"unknown")

    @patch.object(planner, "resources",side_effect=AssertionError)
    def test_no_probe(self,probe):
        planner.plan([G],["host"])
        planner.plan([G],[],listing=True)
        result=planner.plan([replace(G,enabled=False)],["guests"])
        self.assertEqual(result["items"][0]["status"],"disabled")
        probe.assert_not_called()

    @patch.object(planner,"resources",side_effect=subprocess.TimeoutExpired("pvesh",12))
    def test_unavailable(self,probe):
        result=planner.plan([G,replace(G,id=901,name="other",enabled=False)],["guests"])
        self.assertTrue(result["error"])
        self.assertEqual([r["status"] for r in result["items"]],["unknown","disabled"])
        probe.assert_called_once()

    def test_cli(self):
        proc=subprocess.run([ROOT/"bin/labctl","list","--json","guests"],
                            capture_output=True,check=True,cwd="/")
        report=json.loads(proc.stdout)
        self.assertEqual(report["mode"],"list")
        self.assertTrue(report["items"])
        self.assertNotIn("host",[r["name"] for r in report["items"]])

    def test_unsupported_execution(self):
        for arg in ("--apply","--execute","--retry"):
            proc=subprocess.run([ROOT/"bin/labctl",arg],capture_output=True)
            self.assertEqual(proc.returncode,2)

if __name__ == "__main__":
    unittest.main(verbosity=2)
