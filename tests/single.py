"""No live commands. Simulate the interactive trial at the CLI boundary."""
import io
import os
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from updater import cli, execution, findings, history, inventory, jobs, pending, planner, single


class Trial(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base=Path(tmp.name)
        self.g=inventory.Guest("demo",901,"lxc")
        self.row=dict(vmid=901,name="demo",node=socket.gethostname().split(".")[0],
                      type="lxc",status="running")
        self.logs=self.base/"logs"
        self.out=io.TextIOWrapper(io.BytesIO(),write_through=True)
        self.out.isatty=lambda: True
        def apply(p):
            self.addCleanup(p.stop)
            return p.start()
        apply(patch.dict(os.environ, TMUX="fixture"))
        apply(patch.object(cli.sessions, "snapshot", return_value=None))
        apply(patch.object(sys,"stdout",self.out))
        apply(patch.object(sys.stdin,"isatty",return_value=True))
        apply(patch.object(inventory,"load",return_value=[self.g]))
        apply(patch.object(single,"LOG_DIR",self.logs))
        apply(patch.object(jobs,"LOCK",self.base/"lock"))
        from updater import review
        self.inspect = apply(patch.object(review, "inspect", return_value=review.Result("a"*64, (), {})))
        self.preview=apply(patch.object(single.preparation,"preview",return_value=({"error":"unavailable"},None)))
        self.answer=apply(patch("builtins.input",return_value="y"))
        self.rows=apply(patch.object(planner,"resources",return_value=[self.row]))
        self.observe=apply(patch.object(pending,"observe",return_value=pending.unavailable()))
        self.verify=apply(patch.object(jobs,"verify",return_value=0))
        self.clock = apply(patch("updater.backoff.time"))
        self.elapsed = 0
        self.clock.monotonic.side_effect = lambda: self.elapsed
        def advance(seconds):
            self.elapsed += seconds
        self.clock.sleep.side_effect = advance
        self.health = apply(patch("updater.health.status", return_value="ready"))
        self.mail = apply(patch("updater.notifications.send"))
        self.upgrade=apply(patch.object(jobs,"upgrade",return_value=0))

    def invoke(self):
        return cli.main(ROOT,["update","demo"])

    def host_fixture(self):
        from updater import host
        def mock(obj,name,**opts):
            p = patch.object(obj,name,**opts)
            self.addCleanup(p.stop)
            return p.start()
        self.local = mock(host,"local_node",return_value=True)
        self.audit = mock(host.checks,"host_check",return_value=("passed","clean"))
        self.estimate = dict(upgraded=1,added=0,names=[],archive_bytes=1000)
        self.sim = mock(host.apt_probe,"simulate",return_value=(self.estimate,{"pkg":"1"}))
        self.refresh = mock(host.subprocess,"run",return_value=None)
        self.stream = mock(execution,"stream",return_value=0)
        mock(history,"revision",return_value="fixture")
        mock(single.reboots,"select",side_effect=AssertionError)
        self.rows.side_effect = AssertionError
        self.upgrade.side_effect = AssertionError
        self.preview.side_effect = AssertionError
        return lambda: cli.main(ROOT,["update","host"])

    def test_host_success(self):
        from datetime import datetime, timezone
        from updater import retention
        invoke = self.host_fixture()
        def dispatch(argv,emit,timeout):
            self.assertEqual(argv,["/bin/bash",str(jobs.HOST),"--prepared"])
            self.assertIsNone(timeout)
            with self.assertRaises(execution.LockBusy), execution.exclusive(jobs.LOCK):
                pass
            emit(b"fixture output")
            return 0
        self.stream.side_effect=dispatch
        self.assertEqual(invoke(),0)
        self.refresh.assert_called_once()
        argv = self.refresh.call_args.args[0]
        self.assertEqual(argv[0],"/usr/bin/apt-get")
        self.assertEqual(argv[-1],"update")
        self.assertIn("APT::Update::Error-Mode=any",argv)
        self.assertEqual(self.sim.call_count,2)
        self.assertEqual(self.observe.call_count,2)
        self.assertTrue(all(c.args[0] is None for c in self.observe.call_args_list))
        self.stream.assert_called_once()
        folder,=self.logs.glob("*.run")
        self.assertNotIn(b"fixture output", self.out.buffer.getvalue())
        self.assertIn(b"fixture output",(folder/"host/output.log").read_bytes())
        row=json.loads((folder/"summary.json").read_bytes())
        self.health.assert_called_once()
        self.assertIsNone(self.health.call_args.args[0])
        self.assertEqual(row["post_health"]["status"], "passed")
        self.assertEqual(row["job_id"],"host")
        self.assertEqual(row["transport"],"local")
        self.assertEqual(row["status"],"succeeded")
        self.assertIsNone(row["vmid"])
        self.assertIn("after",row["observations"])
        self.assertTrue(retention.inspect(folder,datetime.now(timezone.utc)).dispatched)
        saved = next(history.records(self.logs))
        self.assertEqual(saved["job_id"], "host")
        self.assertGreaterEqual(saved["preparation_seconds"], 0)

    def test_zero_table_and_reboot_report(self):
        invoke = self.host_fixture()
        self.sim.return_value = (dict(upgraded=0, added=0, names=[], archive_bytes=0), {})
        self.observe.return_value = dict(flag=True, reasons=["dbus", "kernel-test", "dbus"],
            lifecycle=dict(status="supported"), packages=dict(count=0, hold_count=0, newer=[], holds=[]))
        with patch.dict(os.environ, NO_COLOR="1", COLUMNS="90"):
            self.assertEqual(invoke(),0)
        text = self.out.buffer.getvalue().decode()
        for phrase in ("Upgrades", "New packages", "APT archives", "0.00 MB", "Reboot required"):
            self.assertIn(phrase,text)
        for phrase in ("UPDATER", "WARNING", "Detach", "Rejoin", "Ctrl+", "Scope", "Cleanup", "exit 0"):
            self.assertNotIn(phrase,text)
        self.assertIn("Proxmox host", text)
        self.assertNotIn("host", self.answer.call_args.args[0].lower())
        self.assertIn("  Update succeeded", text)
        self.assertNotIn("host  succeeded", text)
        self.assertNotIn("dbus", text)
        self.assertNotIn("kernel-test", text)
        self.assertNotIn("──", text)
        self.assertTrue(all(line.startswith("  ") for line in text.splitlines() if line.strip("─ ")))
        log = next(self.logs.rglob("output.log")).read_text()
        self.assertIn("dbus", log)
        self.assertNotIn("──", log)

    def reboot_fixture(self):
        invoke = self.host_fixture()
        self.observe.return_value = dict(flag=True, boot="12345678-1234-1234-1234-123456789abc",
                                         reasons=["kernel-test"])
        return invoke

    def test_reboot_default_no(self):
        invoke = self.reboot_fixture()
        self.answer.side_effect = ["y", ""]
        with patch("updater.host_reboot.snapshot", return_value={101: ("lxc", False, "cfg")}):
            self.assertEqual(invoke(), 0)
        self.assertIn("Reboot Proxmox now? [y/N]", self.answer.call_args.args[0])
        self.assertIn(b"Autostart off", self.out.buffer.getvalue())
        self.refresh.assert_called_once()

    def test_reboot_confirmed_once(self):
        invoke = self.reboot_fixture()
        self.answer.side_effect = ["yes", "yes"]
        with patch("updater.host_reboot.snapshot", return_value={}) as check:
            self.assertEqual(invoke(), 0)
        self.assertEqual(check.call_count, 2)
        self.assertEqual(self.refresh.call_count, 2)
        self.assertEqual(self.refresh.call_args.args[0], ["/usr/bin/systemctl", "--no-block", "reboot"])
        self.assertEqual(next(history.records(self.logs))["reboot_action"], "requested")

    def test_changed_reboot_scope(self):
        invoke = self.reboot_fixture()
        with patch("updater.host_reboot.snapshot", side_effect=[{}, {101: ("qemu",True,"cfg")}] ):
            self.assertEqual(invoke(), 0)
        self.refresh.assert_called_once()
        self.assertIn(b"Guest state changed", self.out.buffer.getvalue())

    def test_failed_host_suppresses_reboot(self):
        invoke = self.reboot_fixture()
        self.stream.return_value = 1
        with patch("updater.host_reboot.snapshot", side_effect=AssertionError):
            self.assertNotEqual(invoke(), 0)
        self.answer.assert_called_once()
        self.refresh.assert_called_once()

    def test_reboot_intent_failure(self):
        invoke = self.reboot_fixture()
        with patch("updater.host_reboot.snapshot", return_value={}), patch.object(
                history.Record, "reboot", side_effect=OSError):
            self.assertEqual(invoke(), 0)
        self.refresh.assert_called_once()

    def test_console_allowed_but_migration_blocks(self):
        from updater import host_reboot as rb
        console = dict(type="vncshell")
        with patch.object(rb.Path, "exists", return_value=False), patch.object(
                rb.planner, "resources", return_value=[]), patch.object(
                rb.Path, "read_text", return_value="boot"), patch.object(
                rb.pending_probe, "reboot", return_value=(True, [])), patch.object(
                rb.recovery, "api", side_effect=[[console], [console, dict(type="qmigrate")]]):
            self.assertEqual(rb.snapshot("node", "boot"), {})
            with self.assertRaisesRegex(rb.Blocked, "tasks active"):
                rb.snapshot("node", "boot")

    def test_host_tasks_and_locks(self):
        from updater import host_reboot as rb
        guest = dict(vmid=901, node="node", type="lxc", status="running")
        with patch.object(rb.Path, "exists", return_value=False), patch.object(
                rb.planner, "resources", return_value=[guest]), patch.object(
                rb.recovery, "api", side_effect=[dict(digest="test"), ["task"]]):
            with self.assertRaisesRegex(rb.Blocked, "tasks active"):
                rb.snapshot("node", "boot")
            guest["lock"] = "backup"
            with self.assertRaisesRegex(rb.Blocked, "locked"):
                rb.snapshot("node", "boot")
            guest.update(status="stopped", lock="mounted")
            with self.assertRaisesRegex(rb.Blocked, "locked"):
                rb.snapshot("node", "boot")

    def test_host_decline(self):
        invoke=self.host_fixture()
        self.answer.return_value=""
        self.assertEqual(invoke(),2)
        self.assertIn("[y/N]", self.answer.call_args.args[0])
        self.assertFalse(list(self.logs.glob("*.run")))
        self.stream.assert_not_called()

    def test_host_guard_and_lock(self):
        invoke=self.host_fixture()
        self.local.return_value=False
        self.assertEqual(invoke(),2)
        self.local.return_value=True
        with execution.exclusive(jobs.LOCK):
            self.assertEqual(invoke(),75)
        self.audit.return_value=("failed","dirty")
        self.assertEqual(invoke(),2)
        self.refresh.assert_not_called()
        self.stream.assert_not_called()

    def test_host_stale_plan_same_counts(self):
        invoke=self.host_fixture()
        self.sim.side_effect=[(self.estimate,{"pkg":"1"}),(self.estimate,{"pkg":"2"})]
        self.assertEqual(invoke(),1)
        self.stream.assert_not_called()
        self.assertEqual(next(history.records(self.logs))["status"],"failed")

    def test_host_unavailable_preview(self):
        invoke=self.host_fixture()
        self.sim.return_value={"error":"simulation_failed"}
        self.assertEqual(invoke(),2)
        self.answer.assert_not_called()
        self.stream.assert_not_called()

    def test_host_refresh_failure(self):
        import subprocess
        invoke=self.host_fixture()
        self.refresh.side_effect=subprocess.CalledProcessError(100,"fixture")
        self.assertEqual(invoke(),2)
        self.answer.assert_not_called()
        self.stream.assert_not_called()

    def test_host_final_audit_failure(self):
        invoke=self.host_fixture()
        self.verify.return_value=1
        self.assertEqual(invoke(),1)
        self.stream.assert_not_called()

    def test_host_failure_and_uncertain_outcome(self):
        invoke=self.host_fixture()
        self.stream.side_effect=[100, None]
        self.assertEqual(invoke(),100)
        self.assertNotEqual(invoke(),0)
        self.assertEqual({r["status"] for r in history.records(self.logs)},{"failed","unknown"})
        self.assertEqual(self.stream.call_count,2)

    def test_no_implicit_run(self):
        with self.assertRaises(SystemExit) as error:
            cli.main(ROOT,["demo"])
        self.assertEqual(error.exception.code,2)
        self.answer.assert_not_called()
        self.upgrade.assert_not_called()

    def test_invalid_targets(self):
        for name in ("host","guests","other"):
            with self.assertRaises(ValueError):
                single.run([self.g],name)
        self.upgrade.assert_not_called()

    def test_preview_before_confirmation_and_offline_history(self):
        self.g.actions.append("Refresh application")
        def confirm(prompt):
            self.assertIn(b"Refresh application", self.out.buffer.getvalue())
            self.verify.assert_not_called()
            self.upgrade.assert_not_called()
            return "yes"
        self.answer.side_effect = confirm
        self.assertEqual(self.invoke(), 0)
        self.answer.assert_called_once()
        self.g.actions.clear()
        row, = history.records(self.logs)
        self.assertEqual(row["planned_actions"], ["Refresh application"])
        self.assertEqual(row["last_stage"], "dispatch")
        self.assertGreaterEqual(row["duration_seconds"], 0)
        self.assertGreaterEqual(row["preparation_seconds"], 0)

    def test_prepared_once_before_confirmation(self):
        estimate=dict(upgraded=0,added=0,archive_bytes=0,names=[])
        token="b"*64
        self.preview.return_value=(estimate,token)
        def confirm(prompt):
            self.preview.assert_called_once_with(self.g,self.row["node"], "a"*64)
            self.upgrade.assert_not_called()
            return "Y"
        self.answer.side_effect=confirm
        self.assertEqual(self.invoke(),0)
        self.upgrade.assert_called_once()
        self.assertEqual(self.upgrade.call_args.kwargs["receipt"],token)
        folder,=self.logs.glob("*.run")
        events=(folder/"events.jsonl").read_text()
        self.assertNotIn(token,events)
        self.assertEqual(json.loads(events.splitlines()[0])["apt_preview"],estimate)

    def test_failed_preparation_never_dispatches(self):
        self.preview.side_effect=ValueError("failed preparation")
        self.assertEqual(self.invoke(),2)
        self.answer.assert_not_called()
        self.upgrade.assert_not_called()

    def test_terminal_styles_preserve_plain_text_layout(self):
        import re
        from updater import confirmation as ui
        def sample(term="xterm-256color", no_color="", tty=True):
            with patch.dict(os.environ, TERM=term, NO_COLOR=no_color), patch.object(
                    sys,"stdout",io.StringIO()) as out, patch.object(out,"isatty",return_value=tty):
                ui.header(self.g, "fixture")
                ui.packages(dict(upgraded=8, added=0, names=[], archive_bytes=2710000), True)
                print(ui.prompt("Proceed with maintenance?", default_yes=False))
                return out.getvalue()
        for columns in ("40", "80"):
            with patch.dict(os.environ, COLUMNS=columns):
                styled = sample()
                self.assertIn("\x1b[", styled)
                plain = re.sub(r"\x1b\[[0-9;]+m", "", styled)
                self.assertEqual(plain, sample(no_color="1"))
                self.assertEqual(plain, sample(term="dumb"))
                self.assertEqual(plain, sample(tty=False))

    def test_compact_confirmation(self):
        self.preview.return_value = (dict(upgraded=8, added=0, archive_bytes=2710000, names=[]), "a"*64)
        self.answer.return_value = "n"
        self.assertEqual(self.invoke(), 2)
        text = self.out.buffer.getvalue().decode()
        self.assertIn("CT 901", text)
        self.assertNotIn("APT indexes", text)
        self.assertNotIn("Package counts may change", text)
        self.assertIn("2.71 MB", text)
        self.assertIn("[Y/n]", self.answer.call_args.args[0])
        self.upgrade.assert_not_called()

    def test_narrow_preview_preserves_actions_and_impact(self):
        from dataclasses import replace
        self.g = replace(self.g, actions=["Application backup", "Recreate services"],
                         impact="VPN connectivity")
        self.preview.return_value = (dict(upgraded=1, added=1, names=["firmware"],
                                          archive_bytes=1250000), None)
        self.answer.return_value = "N"
        with patch.object(inventory, "load", return_value=[self.g]), patch.dict(os.environ, COLUMNS="40"):
            self.assertEqual(self.invoke(), 2)
        text = self.out.buffer.getvalue().decode()
        for value in ("Application backup", "Recreate services", "VPN connectivity",
                      "Package counts", "1.25 MB", "firmware"):
            self.assertIn(value,text)
        self.assertTrue(all(len(line)<=40 for line in text.splitlines()))
        self.upgrade.assert_not_called()

    def test_missing_estimate_not_rendered_as_zero(self):
        self.answer.return_value = "n"
        self.assertEqual(self.invoke(), 2)
        text = self.out.buffer.getvalue().decode()
        self.assertIn("Unavailable", text)
        self.assertNotIn("0.00 MB", text)
        self.upgrade.assert_not_called()

    def test_untracked_requires_explicit_yes(self):
        from updater import review
        self.inspect.return_value = review.Result("a"*64, (("untracked", "update"),), {})
        self.answer.return_value = ""
        self.assertEqual(self.invoke(), 2)
        self.assertIn("[y/N]", self.answer.call_args.args[0])
        self.verify.assert_not_called()
        self.upgrade.assert_not_called()

    def test_standard_default_runs_once(self):
        self.answer.return_value = ""
        self.assertEqual(self.invoke(), 0)
        self.assertIn("[Y/n]", self.answer.call_args.args[0])
        self.upgrade.assert_called_once()

    def test_interruption_note_does_not_change_default(self):
        from dataclasses import replace
        self.g = replace(self.g, impact="VPN routing")
        with patch.object(inventory, "load", return_value=[self.g]):
            self.answer.return_value = ""
            self.assertEqual(self.invoke(), 0)
            self.assertIn("[Y/n]", self.answer.call_args.args[0])
            self.assertIn(b"VPN routing", self.out.buffer.getvalue())
            self.upgrade.assert_called_once()

    def test_invalid_answer_only_repeats_prompt(self):
        self.answer.side_effect = ["demo", " ", "maybe", "no"]
        self.assertEqual(self.invoke(), 2)
        self.assertEqual(self.answer.call_count, 4)
        self.preview.assert_called_once()
        self.verify.assert_not_called()
        self.upgrade.assert_not_called()

    def test_prompt_interrupted(self):
        for error in (EOFError, KeyboardInterrupt):
            self.answer.side_effect = error
            self.assertEqual(self.invoke(), 2)
        self.verify.assert_not_called()
        self.upgrade.assert_not_called()

    def test_package_columns_align(self):
        import re
        from updater import confirmation as ui
        for columns in ("48", "80", "184"):
            with patch.dict(os.environ, COLUMNS=columns, TERM="xterm-256color"), patch.object(
                    sys, "stdout", io.StringIO()) as out, patch.object(out, "isatty", return_value=True):
                ui.packages(dict(upgraded=1234, added=1, names=["example"], archive_bytes=2710000),True)
                lines = re.sub(r"\x1b\[[0-9;]+m", "", out.getvalue()).splitlines()
                idx = next(i for i,line in enumerate(lines) if "Upgrades" in line)
                def right_edges(line):
                    return [m.end() for m in re.finditer(r"\S+(?: \S+)*", line)]
                self.assertEqual(len(right_edges(lines[idx])), 3)
                self.assertEqual(right_edges(lines[idx]),right_edges(lines[idx+1]))

    def test_terminal(self):
        with patch.object(sys.stdin,"isatty",return_value=False),self.assertRaises(ValueError):
            single.run([self.g],"demo")
        self.upgrade.assert_not_called()

    def test_busy(self):
        with execution.exclusive(jobs.LOCK):
            self.assertEqual(self.invoke(),75)
        self.upgrade.assert_not_called()

    def test_state_change(self):
        self.rows.side_effect=[[self.row],[dict(self.row,status="stopped")]]
        self.assertNotEqual(self.invoke(),0)
        self.verify.assert_not_called()
        self.upgrade.assert_not_called()

    def test_preflight(self):
        self.verify.return_value=44
        self.assertEqual(self.invoke(),44)
        self.upgrade.assert_not_called()

    def test_stream_and_log(self):
        def simulate(g,emit,**kwargs):
            self.assertEqual(g,self.g)
            emit(b"sample output")
            self.assertNotIn(b"sample output",self.out.buffer.getvalue())
            return 0
        self.upgrade.side_effect=simulate
        self.assertEqual(self.invoke(),0)
        self.verify.assert_called_once()
        self.upgrade.assert_called_once()
        log,=self.logs.glob("*.run/demo/output.log")
        self.assertEqual(log.stat().st_mode & 0o777,0o600)
        self.assertIn("sample output",log.read_text())
        self.assertNotIn("UPDATER",log.read_text())
        self.assertIn("demo  succeeded",log.read_text())
        self.assertNotIn(b"demo  succeeded",self.out.buffer.getvalue())
        self.assertNotIn("\x1b",log.read_text())
        self.assertIn("succeeded",log.read_text())

    def test_changed_during_preflight(self):
        self.rows.side_effect=[[self.row],[self.row],[dict(self.row,name="other")]]
        self.assertNotEqual(self.invoke(),0)
        self.verify.assert_called_once()
        self.upgrade.assert_not_called()

    def test_interrupt_preflight(self):
        def interrupt(g,emit,**kwargs):
            single.signal.raise_signal(single.signal.SIGINT)
            return 0
        self.verify.side_effect=interrupt
        self.assertNotEqual(self.invoke(),0)
        self.upgrade.assert_not_called()

    def test_interrupt_during_update(self):
        def finish(g,emit,**kwargs):
            single.signal.raise_signal(single.signal.SIGINT)
            emit(b"completed")
            return 0
        self.upgrade.side_effect=finish
        self.assertEqual(self.invoke(),0)
        self.assertIn(b"Interrupt received",self.out.buffer.getvalue())
        self.upgrade.assert_called_once()

    def test_exit(self):
        self.upgrade.return_value=17
        self.assertEqual(self.invoke(),17)
        self.upgrade.assert_called_once()

    def test_post_health_probe_time_counts_toward_deadline(self):
        def probe(guest, report):
            self.elapsed += 301
            return "failed"
        self.health.side_effect = probe
        self.assertEqual(self.invoke(), 1)
        self.health.assert_called_once()
        self.clock.sleep.assert_not_called()
        self.mail.assert_called_once()

    def test_post_health_timeout_and_mail_failure(self):
        self.health.side_effect = subprocess.TimeoutExpired("fixture", 10)
        self.mail.side_effect = OSError("mail unavailable")
        with patch.object(sys, "stderr", io.StringIO()) as err:
            self.assertEqual(self.invoke(), 1)
            self.assertIn("Could not submit", err.getvalue())
        self.mail.assert_called_once()
        row, = history.records(self.logs)
        self.assertEqual(row["status"], "succeeded")
        self.assertEqual(row["post_health"]["status"], "unknown")
        self.assertEqual(self.elapsed, 300)
        self.assertEqual(row["post_health"]["attempts"], self.health.call_count)
        self.upgrade.assert_called_once()

    def test_history_artifacts(self):
        self.assertEqual(self.invoke(),0)
        folder,=self.logs.glob("*.run")
        def read(name):
            return json.loads((folder/name).read_text())
        manifest=read("manifest.json")
        summary=read("summary.json")
        result=read("demo/result.json")
        self.assertEqual(manifest["schema"],1)
        self.assertEqual(summary["run_id"],folder.stem)
        self.assertEqual(result["status"],"succeeded")
        self.assertEqual(result["exit_code"],0)
        self.assertTrue((self.logs/manifest["output"]).is_file())
        events=[json.loads(x) for x in (folder/"events.jsonl").read_text().splitlines()]
        self.assertEqual([e["stage"] for e in events].count("dispatch"),1)
        self.assertEqual(events[-1]["stage"], "post_health")
        self.assertEqual(events[-1]["status"], "passed")
        self.assertEqual(summary["post_health"], result["post_health"])
        self.assertEqual(events[-2], {k:v for k,v in result.items() if k != "post_health"})
        for path in folder.rglob("*"):
            self.assertFalse(path.stat().st_mode & 0o077)

    def test_history_optional(self):
        with patch.object(history,"atomic",side_effect=OSError("full")):
            self.assertEqual(self.invoke(),0)
        self.upgrade.assert_called_once()
        self.assertIn(b"incomplete run history",self.out.buffer.getvalue())
        self.assertEqual(list(history.records(self.logs))[0]["status"],"unverified")

    def test_history_interrupted(self):
        self.upgrade.side_effect=KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.invoke()
        record,=history.records(self.logs)
        self.assertEqual(record["status"],"unverified")
        self.upgrade.assert_called_once()

    def test_history_preflight_failure(self):
        self.verify.return_value=41
        self.assertEqual(self.invoke(),41)
        row,=history.records(self.logs)
        self.assertEqual((row["status"],row["exit_code"]),("failed",41))
        self.assertEqual(row["last_stage"], "preflight_result")
        self.upgrade.assert_not_called()
        folder,=self.logs.glob("*.run")
        self.assertNotIn('"dispatch"',(folder/"events.jsonl").read_text())

    def test_history_unknown(self):
        self.upgrade.return_value=None
        self.assertNotEqual(self.invoke(),0)
        record,=history.records(self.logs)
        self.assertEqual(record["status"],"unknown")
        self.assertIsNone(record["exit_code"])

    def test_history_offline(self):
        self.assertEqual(cli.main(ROOT,["history","--json"]),0)
        self.assertEqual(json.loads(self.out.buffer.getvalue()),[])
        self.assertFalse(self.logs.exists())
        self.rows.assert_not_called()
        self.upgrade.assert_not_called()

    def test_history_versions_and_damage(self):
        self.logs.mkdir(mode=0o700)
        folder=self.logs/"old.run"
        folder.mkdir()
        summary=folder/"summary.json"
        data=dict(schema=1,run_id="old",job_id="demo",status="succeeded",exit_code=0,extra=True)
        def status():
            row,=history.records(self.logs)
            return row["status"]
        summary.write_text(json.dumps(data))
        self.assertEqual(status(),"succeeded")
        summary.write_text(json.dumps(dict(data, last_stage="bad\n", duration_seconds=-1,
                                           planned_actions=["bad\x1b"], possible_interruption="bad\r")))
        row, = history.records(self.logs)
        for key in ("planned_actions", "possible_interruption", "duration_seconds", "last_stage"):
            self.assertNotIn(key, row)
        summary.write_text(json.dumps(dict(data,schema=2)))
        self.assertEqual(status(),"unsupported")
        summary.write_text(json.dumps(dict(data,exit_code=42)))
        self.assertEqual(status(),"unverified")
        summary.write_text("{")
        self.assertEqual(status(),"unverified")

    def test_history_legacy_log(self):
        self.logs.mkdir(mode=0o700)
        (self.logs/"old.log").write_text("succeeded")
        self.assertEqual(list(history.records(self.logs)),[])

    def test_confirmed_reboot_and_history(self):
        from updater import reboots, recovery, pending_probe
        old=dict(flag=True,boot="a"*8+"-aaaa-aaaa-aaaa-"+"a"*12,reasons=["dbus"])
        new=dict(flag=False,boot="b"*8+"-bbbb-bbbb-bbbb-"+"b"*12)
        self.observe.side_effect=[old,old,old,new,new]
        self.answer.side_effect=["y","y"]
        with patch.object(recovery,"profiles",return_value={"demo":dict(id=901,units=["example"])}), patch.object(
                recovery,"configuration",return_value=("hash",True)), patch.object(
                recovery,"ready",return_value=True), patch.object(pending_probe,"reboot",return_value=(False,None)), patch.object(
                reboots,"request",return_value=True) as request:
            self.assertEqual(self.invoke(),0)
        request.assert_called_once_with(self.g,old["boot"])
        self.health.assert_not_called()
        self.mail.assert_not_called()
        record,=history.records(self.logs)
        self.assertEqual(record["reboot_action"],"recovered")
        self.assertEqual(record["status"],"succeeded")
        self.assertEqual(self.answer.call_count,2)

    def test_pending_does_not_change_success(self):
        pkg=dict(count=1,newer=[["demo:amd64","1","2",False]],hold_count=0,holds=[])
        self.observe.side_effect=[dict(flag=False),dict(flag=True,reasons=["dbus"],packages=pkg)]
        self.assertEqual(self.invoke(),0)
        row,=history.records(self.logs)
        self.assertEqual(row["observations"]["reboot"],"newly observed")
        self.assertIn(b"demo:amd64",self.out.buffer.getvalue())
        self.assertEqual(cli.main(ROOT,["history"]),0)
        self.assertIn(b"1 newer",self.out.buffer.getvalue())
        self.upgrade.assert_called_once()

    def test_pending_lost_after_failure(self):
        self.observe.side_effect=[dict(flag=True),pending.unavailable()]
        self.upgrade.return_value=23
        self.assertEqual(self.invoke(),23)
        row,=history.records(self.logs)
        self.assertEqual(row["observations"]["reboot"],"previously pending, unverified")
        self.assertEqual(row["exit_code"],23)
        self.upgrade.assert_called_once()

    def test_pending_pure_read(self):
        self.assertEqual(cli.main(ROOT,["pending","demo","--json"]),1)
        result=json.loads(self.out.buffer.getvalue())
        self.assertEqual(result["items"][0]["status"],"unknown")
        self.assertFalse(self.logs.exists())
        self.verify.assert_not_called()
        self.upgrade.assert_not_called()

    def test_expired_release_remains_informational(self):
        sample = dict(pending.unavailable(), lifecycle=dict(
            id="ubuntu", version="25.04", status="expired",
            phase="standard", end="2026-01-15", source_version="test"))
        self.observe.side_effect = [sample, sample]
        self.assertEqual(self.invoke(), 0)
        self.upgrade.assert_called_once()
        row, = history.records(self.logs)
        self.assertEqual(row["status"], "succeeded")
        self.assertEqual(row["observations"]["after"]["lifecycle"], sample["lifecycle"])
        self.assertIn(b"Ubuntu 25.04 expired", self.out.buffer.getvalue())
        with patch.object(pending.lifecycle, "provenance", side_effect=AssertionError):
            self.assertEqual(cli.main(ROOT, ["history"]), 0)
        self.assertEqual(self.out.buffer.getvalue().count(b"Ubuntu 25.04 expired"), 2)

    def test_history_filters_use_saved_evidence_only(self):
        rows = [dict(run_id="old",job_id="archived",status="failed",exit_code=42),
                dict(run_id="recent",job_id="demo",status="succeeded",exit_code=0,
                     findings=[dict(severity="warning"),dict(severity="urgent")])]
        with patch.object(history,"records",return_value=rows), patch.object(
                inventory,"load",side_effect=AssertionError), patch.object(
                findings,"classify",side_effect=AssertionError):
            for args, expected in [(["archived"],[rows[0]]), (["--priority","urgent","demo"],[rows[1]]),
                                   (["--priority","warning"],[]), (["--priority","unclassified"],[rows[0]]),
                                   (["--priority","urgent","archived"],[])]:
                with patch.object(sys,"stdout",io.StringIO()) as out:
                    self.assertEqual(cli.main(ROOT,["history","--json",*args]),0)
                    self.assertEqual(json.loads(out.getvalue()),expected)
        self.rows.assert_not_called()
        self.observe.assert_not_called()

    def test_history_heading_alignment(self):
        rows = [dict(run_id="a",job_id="demo",status="failed",exit_code=100,
                     last_stage="preflight_result",duration_seconds=123.4),
                dict(run_id="b",job_id="longer-name",status="succeeded",exit_code=0,
                     last_stage="dispatch",duration_seconds=2)]
        with patch.object(history,"records",return_value=rows), patch.dict(os.environ,COLUMNS="100"), patch.object(
                sys,"stdout",io.StringIO()) as out:
            history.display(self.logs,False)
        lines=out.getvalue().splitlines()
        for tag, data in (("STATUS","succeeded"),("LAST STAGE","dispatch")):
            self.assertEqual(lines[0].index(tag),next(x for x in lines if "longer-name" in x).index(data))
        for tag, data in (("EXIT","100"),("DURATION","123.4s")):
            self.assertEqual(lines[0].index(tag)+len(tag),lines[1].index(data)+len(data))

    def test_history_filter_cannot_launch(self):
        with patch.object(sys,"stderr",io.StringIO()), self.assertRaises(SystemExit):
            cli.main(ROOT,["update","demo","--priority","urgent"])
        self.preview.assert_not_called()
        self.upgrade.assert_not_called()

    def test_history_reuses_stored_findings(self):
        sample = dict(pending.unavailable(), lifecycle=dict(status="expired", days_left=-5))
        self.observe.return_value = sample
        with patch.object(findings, "classify", wraps=findings.classify) as classify:
            self.assertEqual(self.invoke(), 0)
            classify.assert_called_once()
        self.assertEqual(self.observe.call_count, 2)
        self.observe.reset_mock()
        self.rows.reset_mock()
        with patch.object(findings, "classify", side_effect=AssertionError), \
             patch.object(pending.lifecycle, "provenance", side_effect=AssertionError), \
             patch.object(pending.lifecycle, "releases", side_effect=AssertionError):
            self.assertEqual(cli.main(ROOT, ["history"]), 0)
            with patch.object(sys, "stdout", io.StringIO()) as out:
                self.assertEqual(cli.main(ROOT, ["history","--json"]), 0)
                record, = json.loads(out.getvalue())
        self.observe.assert_not_called()
        self.rows.assert_not_called()
        self.assertEqual(findings.headline(record["findings"]), "URGENT")
        self.assertEqual(record["observations"]["after"], sample)
        folder, = self.logs.glob("*.run")
        for path in (folder/"summary.json", folder/"demo/result.json"):
            self.assertEqual(json.loads(path.read_text())["findings"], record["findings"])

    def test_routine_observations_only_in_requested_report(self):
        sample = dict(flag=False, reasons=None,
                      packages=dict(count=0, hold_count=0, newer=[], holds=[]),
                      lifecycle=dict(id="debian", version="13", status="supported",
                                     phase="standard", end="2028-08-09"))
        self.observe.return_value = sample
        self.assertEqual(self.invoke(), 0)
        output = self.out.buffer.getvalue()
        self.assertIn(b"succeeded", output)
        self.assertNotIn(b"WARNING", output)
        self.assertNotIn(b"Debian 13", output)
        self.assertNotIn(b"0 newer", output)
        self.assertEqual(cli.main(ROOT, ["history"]), 0)
        self.assertIn(b"Debian 13 supported", self.out.buffer.getvalue())
        self.assertIn(b"0 newer", self.out.buffer.getvalue())

    def test_end_to_end_retention_on_fake_updates(self):
        with patch.object(history, "now", return_value="2000-01-01T00:00:00+00:00"):
            self.assertEqual(self.invoke(), 0)
        first, = self.logs.glob("*.run")
        for _ in range(9):
            self.assertEqual(self.invoke(), 0)
        self.assertTrue(first.exists())
        self.assertEqual(self.invoke(), 0)
        self.assertFalse(first.exists())
        self.assertEqual(len(list(self.logs.glob("*.run"))), 10)
        self.assertEqual(self.upgrade.call_count, 11)
        self.assertEqual(self.answer.call_count, 11)
        self.assertTrue((self.logs/"last-cleanup.json").is_file())

    def test_automatic_cleanup_after_confirmation_only(self):
        with patch.object(single.retention,"automatic") as clean:
            self.assertEqual(self.invoke(),0)
            clean.assert_called_once()
            clean.reset_mock()
            self.upgrade.return_value=None
            self.assertNotEqual(self.invoke(),0)
            clean.assert_not_called()
            self.answer.return_value="no"
            self.assertEqual(self.invoke(),2)
            clean.assert_not_called()

    def test_cleanup_failure_cannot_retry_or_mask_result(self):
        for code in (0,17):
            self.upgrade.reset_mock()
            self.upgrade.return_value=code
            with patch.object(single.retention,"cleanup",side_effect=OSError("full")), \
                 patch.object(sys,"stderr",io.StringIO()) as err:
                self.assertEqual(self.invoke(),code)
                self.assertIn("cleanup incomplete",err.getvalue())
                self.upgrade.assert_called_once()

if __name__=="__main__":
    unittest.main(verbosity=2)
