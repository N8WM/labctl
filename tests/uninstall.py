"""Uninstall exercises a temporary host and a simulated service manager only."""
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import install as i, ownership, uninstall as u
from updater import cli, execution, monitor


class Removal(unittest.TestCase):
    def setUp(self):
        self.root = r = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        base = r/"opt/labctl"
        units = r/"etc/systemd/system"
        self.wants = units/"timers.target.wants"/i.TIMER.name
        self.wants.parent.mkdir(parents=True)
        (r/"usr/local/bin").mkdir(parents=True)
        (r/"run").mkdir()
        for key, path in dict(BASE=base, RELEASES=base/"releases", CURRENT=base/"current",
                              PREVIOUS=base/"previous", PUBLIC=r/"usr/local/bin/labctl",
                              SERVICE=units/i.UNIT, TIMER=units/i.TIMER.name,
                              OVERRIDE=units/(i.UNIT+".d")/"50-labctl.conf",
                              CONFIG=r/"etc/labctl/inventory.toml", HEALTH=r/"usr/local/bin/health",
                              LOCK=r/"run/maintenance.lock").items():
            self.enterContext(patch.object(i,key,path))
        self.enterContext(patch.object(u.monitoring,"STATE",r/"monitor.json"))
        self.enterContext(patch.object(u.single,"LOG_DIR",r/"logs"))
        self.enterContext(patch.object(u.notices,"CACHE",r/"cache"))
        self.session = self.enterContext(patch.object(u.sessions,"snapshot",return_value=None))
        self.enterContext(patch.object(i,"validate"))
        self.enterContext(patch.object(i,"read",side_effect=self.read))
        self.commands = self.enterContext(patch.object(i.subprocess,"run", side_effect=self.systemctl))
        self.monitor_timer = "inactive"
        self.monitor_worker = "inactive"
        self.active = "inactive"
        self.boot = "inactive"
        self.enterContext(patch.object(u,"is_root",return_value=True))
        self.out = self.enterContext(patch.object(sys,"stdout",io.StringIO()))
        self.enterContext(patch.object(sys,"stderr",io.StringIO()))
        self.enterContext(patch.object(sys.stdin,"isatty",return_value=True))
        self.enterContext(patch.object(self.out,"isatty",return_value=True))
        self.answer = self.enterContext(patch("builtins.input",return_value="y"))

    def read(self,*cmd):
        if "status" in cmd:
            return '{"session":null}'
        if "ExecStart" in cmd:
            return "/opt/labctl/current/bin/postboot --record"
        if "ActiveState" in cmd:
            return self.boot
        if "FragmentPath" in cmd:
            return ""
        timer, service, link = u.monitoring.paths()
        if cmd[2] in (timer.name, service.name):
            unit = timer.parent/cmd[2]
            active = self.monitor_timer if unit == timer else self.monitor_worker
            enabled = "enabled" if unit == timer and link.exists() else "disabled"
            return f"LoadState=loaded\nActiveState={active}\nFragmentPath={unit if unit.exists() else ''}\nUnitFileState={enabled}"
        unit = i.SERVICE if cmd[2] == i.UNIT else i.TIMER
        state = self.active if unit == i.TIMER else self.boot
        enabled = "enabled" if unit == i.TIMER and self.wants.exists() else "disabled"
        return f"LoadState=loaded\nActiveState={state}\nFragmentPath={unit if unit.exists() else ''}\nUnitFileState={enabled}"

    def systemctl(self, cmd, **kwargs):
        self.assertEqual(cmd[0], "systemctl")
        timer, _, link = u.monitoring.paths()
        if cmd[-1] == timer.name:
            if cmd[1] == "enable":
                link.symlink_to(timer)
            elif cmd[1] == "start":
                self.monitor_timer = "active"
            else:
                self.assertEqual(cmd[1], "stop")
                self.monitor_timer = "inactive"
            return
        if cmd[1]=="enable":
            self.wants.symlink_to(i.TIMER)
        elif cmd[1]=="disable":
            self.wants.unlink()
        elif cmd[1]=="stop":
            self.assertEqual(cmd[2],i.TIMER.name)
            self.active="inactive"
        else:
            self.assertEqual(cmd[1],"daemon-reload")

    def install(self, rev="a"):
        target = i.RELEASES/(rev*40)
        (target/"bin").mkdir(parents=True)
        (target/"REVISION").write_text(target.name)
        (target/"bin/labctl").write_text("fixture")
        (target/"bin/monitor").touch(mode=0o755)
        (target/"bin/monitor").chmod(0o755)
        (target/"systemd").mkdir()
        for unit in u.monitoring.paths()[:2]:
            (target/"systemd"/unit.name).write_bytes((ROOT/"systemd"/unit.name).read_bytes())
        with i.initialize(ROOT) as files:
            i.activate(target, new_release=target, created=files)
        self.commands.reset_mock()
        return target

    def invoke(self,*args):
        return cli.main(ROOT, ["self","uninstall",*args])

    def setup_monitor(self):
        self.install()
        u.monitoring.configure(True)
        monitor.save(monitor.load())
        self.commands.reset_mock()
        return u.monitoring.paths()

    def test_guest_directory_is_reported_without_contacting_guests(self):
        self.install()
        for args in (["--dry-run"], []):
            self.out.seek(0)
            self.out.truncate()
            self.assertEqual(self.invoke(*args), 0)
            self.assertIn("/usr/local/libexec/labctl/", self.out.getvalue())

    def test_capture_policy_is_retained(self):
        self.install()
        policy = i.CONFIG.parent/"footprint.toml"
        policy.write_text("[capture]")
        for args in (["--dry-run"], []):
            self.out.seek(0)
            self.out.truncate()
            self.assertEqual(self.invoke(*args), 0)
            self.assertIn(str(policy), self.out.getvalue())
            self.assertEqual(policy.read_text(), "[capture]")

    def test_monitor_status_and_busy(self):
        self.setup_monitor()
        self.assertEqual(monitor.status(), 0)
        self.assertIn("enabled (active)", self.out.getvalue())
        self.commands.assert_not_called()
        with execution.exclusive(i.LOCK):
            self.assertEqual(self.invoke(), 2)
        self.commands.assert_not_called()

    def test_monitor_lifecycle(self):
        timer, worker, link = self.setup_monitor()
        self.assertTrue(link.exists())
        self.assertTrue(u.monitoring.configure(False))
        self.assertFalse(u.monitoring.configure(False))
        self.assertFalse(link.exists())
        self.assertTrue(u.monitoring.STATE.exists())
        self.assertTrue(u.monitoring.configure(True))
        self.assertFalse(u.monitoring.configure(True))
        self.commands.reset_mock()
        self.assertEqual(self.invoke("--dry-run"), 0)
        self.answer.return_value = "n"
        self.assertEqual(self.invoke(), 1)
        self.commands.assert_not_called()
        self.monitor_worker = "activating"
        self.assertEqual(self.invoke(), 2)
        self.commands.assert_not_called()
        self.monitor_worker = "inactive"
        self.answer.return_value = "y"
        self.assertEqual(self.invoke(), 0)
        for path in (timer, worker, link, u.monitoring.STATE):
            self.assertFalse(os.path.lexists(path))
        self.assertEqual(self.invoke(), 0)
        self.install()
        self.assertFalse(timer.exists())

    def test_monitor_preserves_custom_files(self):
        timer, worker, link = self.setup_monitor()
        worker.write_text("custom")
        u.monitoring.STATE.write_text("local")
        self.assertEqual(self.invoke(), 2)
        self.commands.assert_not_called()
        self.monitor_timer = "inactive"
        link.unlink()
        self.assertEqual(self.invoke(), 0)
        for path in (timer, worker, u.monitoring.STATE):
            self.assertTrue(path.exists())
            self.assertIn(str(path), self.out.getvalue())

    def test_monitor_missing_ledger(self):
        timer, worker, link = self.setup_monitor()
        (i.BASE/ownership.LEDGER).unlink()
        with self.assertRaises(ValueError):
            u.monitoring.configure(True)
        self.assertEqual(self.invoke(), 2)
        self.commands.assert_not_called()
        self.assertTrue(link.exists())

    def test_preview_cancel_live_and_reinstall(self):
        first = self.install()
        second = self.install("b")
        i.CONFIG.write_text("private inventory")
        settings = i.CONFIG.parent/"config.toml"
        settings.write_text("[concurrency]\nupdates = 1\n")
        for path in (i.CONFIG.parent/"guests", u.single.LOG_DIR, u.notices.CACHE):
            path.mkdir()
            (path/"private").touch()
        self.active = "active"
        self.assertEqual(self.invoke("--dry-run"),0)
        self.assertFalse(i.LOCK.exists())
        self.commands.assert_not_called()
        self.answer.assert_not_called()
        self.answer.return_value = ""
        self.assertEqual(self.invoke(),1)
        self.assertIn("[y/N]",self.answer.call_args.args[0])
        self.assertTrue(i.PUBLIC.exists())
        self.assertEqual(self.active,"active")
        self.answer.return_value = "y"
        self.assertEqual(self.invoke(),0)
        self.assertEqual(self.active,"inactive")
        for path in (first,second,i.PUBLIC,i.PREVIOUS,i.CURRENT,i.TIMER,i.SERVICE,i.HEALTH,self.wants):
            self.assertFalse(os.path.lexists(path),path)
        for path in (i.CONFIG.parent/"guests", u.single.LOG_DIR, u.notices.CACHE):
            self.assertTrue((path/"private").exists())
        self.assertNotIn("private inventory",self.out.getvalue())
        self.assertIn("settings, inventory and guest captures",self.out.getvalue())
        self.assertEqual(settings.read_text(), "[concurrency]\nupdates = 1\n")
        self.assertIn(str(u.single.LOG_DIR), self.out.getvalue())
        self.assertEqual(self.invoke(),0)
        self.install()
        self.assertEqual(i.CONFIG.read_text(),"private inventory")
        self.assertTrue(i.PUBLIC.exists())

    def test_preserve_unmanaged_and_changed(self):
        i.HEALTH.write_text("custom")
        i.HEALTH.chmod(0o755)
        target = self.install()
        (target/"extra").write_text("local")
        self.assertEqual(self.invoke(),0)
        self.assertEqual(i.HEALTH.read_text(),"custom")
        self.assertTrue((target/"extra").exists())
        self.assertIn(str(i.HEALTH),self.out.getvalue())
        self.assertIn(str(i.RELEASES),self.out.getvalue())

    def test_partial_install_preserves_changed_health(self):
        target = self.install()
        i.HEALTH.write_text("edited")
        i.PUBLIC.unlink()
        self.assertEqual(self.invoke(),0)
        self.assertFalse(target.exists())
        self.assertEqual(i.HEALTH.read_text(),"edited")

    def test_modified_unit_or_missing_evidence(self):
        self.install()
        i.SERVICE.write_text("changed")
        self.assertEqual(self.invoke(),2)
        (i.BASE/ownership.LEDGER).unlink()
        self.assertEqual(self.invoke(),2)
        self.assertTrue(i.PUBLIC.exists())
        self.answer.assert_not_called()
        self.commands.assert_not_called()

    def test_disabled_legacy_units_are_preserved(self):
        target = self.install()
        (i.BASE/ownership.LEDGER).unlink()
        self.wants.unlink()
        self.assertEqual(self.invoke(),0)
        for path in (target,i.SERVICE,i.TIMER,i.HEALTH):
            self.assertTrue(path.exists())
        self.assertFalse(i.PUBLIC.is_symlink())
        self.commands.assert_not_called()

    def test_corrupt_record_and_failed_record_write(self):
        with patch.object(ownership, "record", side_effect=OSError("full")), self.assertRaises(OSError):
            self.install()
        self.assertFalse(os.path.lexists(i.PUBLIC))
        self.assertFalse(i.TIMER.exists())
        self.install("b")
        (i.BASE/ownership.LEDGER).write_text("{")
        self.assertEqual(self.invoke(),2)
        self.answer.assert_not_called()
        self.assertTrue(i.PUBLIC.exists())

    def test_active_reader(self):
        self.install()
        with patch.object(execution,"__file__",str(i.RELEASES/"mock/updater/execution.py")):
            with execution.deployment_guard(i.BASE):
                self.assertEqual(self.invoke(),2)
        self.answer.assert_not_called()

    def test_service_starts_during_timer_stop(self):
        self.install()
        self.active = "active"
        def start(cmd,**kwargs):
            self.systemctl(cmd,**kwargs)
            self.boot = "activating"
        self.commands.side_effect = start
        self.assertEqual(self.invoke(),2)
        self.assertTrue(i.PUBLIC.exists())
        self.assertTrue(i.TIMER.exists())

    def test_record_cannot_supply_deletion_paths(self):
        import json
        self.install()
        record = i.BASE/ownership.LEDGER
        data = json.loads(record.read_text())
        data["items"]["a"*40]["../../escape"] = [1,2,3,4]
        data["items"][str(i.CONFIG)] = ownership.fingerprint(i.CONFIG)
        record.write_text(json.dumps(data))
        self.assertEqual(self.invoke(),0)
        self.assertTrue(i.CONFIG.exists())
        self.assertTrue((i.RELEASES/("a"*40)).exists())

    def test_unmanaged_duplicate_health_and_legacy_release(self):
        target = self.install()
        copy = self.root/"copy"
        copy.write_bytes(i.HEALTH.read_bytes())
        copy.chmod(0o755)
        copy.replace(i.HEALTH)
        other = i.RELEASES/("b"*40)
        other.mkdir()
        (other/"REVISION").write_text(other.name)
        self.assertEqual(self.invoke(),0)
        self.assertFalse(target.exists())
        self.assertTrue(other.exists())
        self.assertTrue(i.HEALTH.exists())

    def test_busy(self):
        self.install()
        self.boot="activating"
        self.assertEqual(self.invoke(),2)
        self.boot="inactive"
        self.session.return_value={"phase":"confirm"}
        self.assertEqual(self.invoke(),2)
        self.session.return_value=None
        with execution.exclusive(i.LOCK):
            self.assertEqual(self.invoke(),2)
        self.assertTrue(i.PUBLIC.exists())
        self.answer.assert_not_called()

    def test_changed_after_prompt(self):
        self.install()
        def change(prompt):
            i.HEALTH.write_text("new")
            return "yes"
        self.answer.side_effect=change
        self.assertEqual(self.invoke(),2)
        self.assertTrue(i.PUBLIC.exists())
        self.assertTrue(self.wants.exists())
        self.commands.assert_not_called()

    def test_redirected_and_unexpected_link(self):
        self.install()
        self.out.isatty.return_value=False
        self.assertEqual(self.invoke(),2)
        self.out.isatty.return_value=True
        i.CURRENT.unlink()
        i.CURRENT.symlink_to(self.root)
        self.assertEqual(self.invoke(),2)
        self.answer.assert_not_called()
        self.assertTrue(i.CURRENT.is_symlink())

    def test_no_follow_inside_release(self):
        target=self.install()
        (target/"bin/labctl").unlink()
        (target/"bin/labctl").symlink_to(i.CONFIG)
        self.assertEqual(self.invoke(),0)
        self.assertTrue(i.CONFIG.exists())
        self.assertTrue((target/"bin/labctl").is_symlink())


if __name__ == "__main__":
    unittest.main()
