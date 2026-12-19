"""Exercise real writer and retention only in private, disposable directories."""
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from updater import cli, execution, history, inventory, retention as r


class Retention(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.base = self.root/"runs"
        self.base.mkdir(mode=0o700)
        self.lock = self.root/"lock"
        self.policy = r.Policy(max_size_mb=1, min_runs=1)
        self.now = datetime(2026,12,16,12,tzinfo=timezone.utc)
        self.index = 0
        revision = patch.object(history, "revision", return_value="fixture")
        revision.start()
        self.addCleanup(revision.stop)

    def make(self, days, name="demo", vmid=901, status="succeeded", size=12, dispatched=True, batch_id=None):
        self.index += 1
        end = self.now - timedelta(days=days)
        folder = self.base/f"{end:%Y%m%dT%H%M%SZ}-{name}-fixture{self.index}.run"
        folder.mkdir(mode=0o700)
        guest = inventory.Guest(name,vmid,"lxc")
        with patch.object(history,"now",return_value=end.isoformat()):
            record = history.Record(folder,"node",guest,batch_id=batch_id)
            record.job.mkdir(mode=0o700)
            with open(record.job/"output.log","xb",opener=history.private) as f:
                f.truncate(size)
            record.save("confirmed",guest=guest)
            record.save("dispatch" if dispatched else "preflight_result")
            if status:
                code = {"succeeded":0,"failed":42,"unknown":None}[status]
                record.save("finished",result=dict(status=status,exit_code=code),log_complete=True)
            self.assertFalse(record.warning)
        return folder

    def clean(self, dry=False):
        return (r.plan if dry else r.cleanup)(self.base, self.policy, self.now)

    def test_age_and_failed_runs(self):
        old = self.make(30,status="failed")
        recent = self.make(29)
        self.make(0)
        self.assertEqual(self.clean()["remove"][0][1],"age")
        self.assertFalse(old.exists())
        self.assertTrue(recent.exists())
        self.assertFalse(self.clean()["remove"])

    def test_newest_batch_counts_as_one_session(self):
        self.policy = r.Policy(min_runs=2)
        oldest = self.make(90)
        prior = self.make(80)
        batch = [self.make(65-i,name,901+i,batch_id="a"*32)
                 for i,name in enumerate(("demo","second","third"))]
        self.clean()
        self.assertFalse(oldest.exists())
        self.assertTrue(prior.exists())
        self.assertTrue(all(path.exists() for path in batch))

    def test_mismatched_batch_id_never_pruned(self):
        old = self.make(95,batch_id="a"*32)
        self.make(0)
        for f in ("demo/result.json","summary.json"):
            path=old/f
            data=json.loads(path.read_text())
            data["batch_id"]="b"*32
            path.write_text(json.dumps(data))
        self.assertEqual(self.clean()["skipped"],1)
        self.assertTrue(old.exists())

    def test_protected_minimum(self):
        self.policy = r.Policy()
        runs = [self.make(n) for n in range(50,62)]
        self.assertEqual(len(self.clean()["remove"]),2)
        self.assertEqual([p.exists() for p in runs],[True]*10+[False]*2)

    def test_guest_last_dispatch_survives_preflight_and_size_pressure(self):
        old = self.make(91,"parked",902)
        last = self.make(90,"parked",902,size=1200000)
        failure = self.make(45,"parked",902,status="failed",dispatched=False)
        other = self.make(0)
        result = self.clean()
        self.assertTrue(result["over"])
        self.assertFalse(old.exists())
        self.assertTrue(all(p.exists() for p in [last,failure,other]))

    def test_size_oldest_first(self):
        newest = self.make(0,size=350000)
        oldest = self.make(2,size=350000)
        middle = self.make(1,size=350000)
        result = self.clean()
        self.assertEqual([(run.path,why) for run,why in result["remove"]],[(oldest,"size")])
        self.assertTrue(newest.exists() and middle.exists())

    def test_dry_run_matches_apply(self):
        old = self.make(40)
        self.make(2)
        preview = self.clean(True)
        self.assertTrue(old.exists())
        journal = self.base/"last-cleanup.json"
        self.assertFalse(journal.exists())
        self.assertEqual(preview,self.clean())
        self.assertFalse(old.exists())
        report=json.loads(journal.read_text())
        self.assertEqual(report["removed"][0]["run_id"],old.stem)
        self.assertEqual(report["bytes"],preview["total"]-preview["remaining"])

    def test_unverified_and_foreign_content(self):
        unknown = self.make(90,status="unknown")
        active = self.make(88,status=None)
        future = self.make(-2)
        damaged = self.make(86)
        (damaged/"summary.json").write_text("{")
        extra = self.make(85)
        (extra/"notes").write_text("private")
        legacy = self.base/"standalone.log"
        legacy.write_text("untouched")
        mismatch = self.make(84)
        (mismatch/"manifest.json").write_text("{}")
        self.make(0)
        self.assertEqual(self.clean()["skipped"],6)
        self.assertTrue(all(p.exists() for p in [unknown,active,future,damaged,extra,legacy,mismatch]))

    def test_linked_files_and_directories(self):
        outside = self.root/"backup"
        outside.write_text("untouched")
        outside.chmod(0o600)
        one = self.make(90)
        two = self.make(89)
        for folder in (one,two):
            log=folder/"demo/output.log"
            log.unlink()
            if folder==one:
                log.symlink_to(outside)
            else:
                log.hardlink_to(outside)
        (self.base/"20260101T000000Z-demo-short.run").symlink_to(one)
        self.make(0)
        self.assertEqual(self.clean()["skipped"],3)
        self.assertEqual(outside.read_text(),"untouched")
        self.assertTrue(one.exists() and two.exists())

    def test_changes_since_scan_abort(self):
        old = self.make(90)
        self.make(0)
        run,_ = self.clean(True)["remove"][0]
        (old/"extra").touch()
        with self.assertRaises(ValueError):
            r.remove_run(run,self.now)
        self.assertTrue((old/"demo/output.log").exists())

    def test_permissions(self):
        self.base.chmod(0o755)
        with self.assertRaises(ValueError):
            self.clean()

    def test_busy_lock_defers_until_next_completion(self):
        self.now = datetime.now(timezone.utc) - timedelta(minutes=1)
        old = self.make(90)
        for n in range(10):
            self.make(n)
        with patch.object(sys, "stderr", io.StringIO()) as err, patch.object(sys, "stdout", io.StringIO()) as out:
            with execution.exclusive(self.lock):
                r.automatic(self.base, self.lock)
            self.assertTrue(old.exists())
            r.automatic(self.base, self.lock)
            self.assertFalse(old.exists())
            self.assertEqual(out.getvalue() + err.getvalue(), "")

    def test_no_manual_controls(self):
        with patch.object(inventory, "load", side_effect=AssertionError), patch.object(sys, "stderr", io.StringIO()):
            for flag in ("--cleanup", "--dry-run"):
                with self.assertRaises(SystemExit) as caught:
                    cli.main(self.root, [flag])
                self.assertEqual(caught.exception.code, 2)


if __name__=="__main__":
    unittest.main(verbosity=2)
