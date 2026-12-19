"""Synthetic local records and journal metadata only."""
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from updater import history, host, jobs, postboot, reconcile as r, retention

A = "11111111-1111-1111-1111-111111111111"
B = "22222222-2222-2222-2222-222222222222"
C = "33333333-3333-3333-3333-333333333333"
AT = "2026-12-18T12:00:00+00:00"
T = r.timestamp(AT)


class Reboot(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.base = Path(work.name)
        self.boots = self.base/"boots"
        self.boots.mkdir(mode=0o700)
        self.pairs = {A:(B,T-1000000,T+10000000,T+60000000)}
        self.report = dict(boot=B,at="2026-12-18T12:02:00+00:00",guests=dict(web=dict(state="ready")))
        self.source = self.boots/(B+".json")
        history.atomic(self.source,self.report)
        self.now = datetime(2026,12,19,tzinfo=timezone.utc)
        for obj,attr,value in ((history,"revision",lambda:"fixture"),(history,"now",lambda:AT),
                (jobs,"LOCK",self.base/"lock"),(r.socket,"gethostname",lambda:"node"),
                (postboot,"LOG",self.boots)):
            p=patch.object(obj,attr,value)
            p.start()
            self.addCleanup(p.stop)

    def make(self, status="intent", suffix="demo", node="node"):
        folder=self.base/("20261218T120000Z-host-"+suffix+".run")
        folder.mkdir(mode=0o700)
        target=host.Host(())
        record=history.Record(folder,node,target,batch_id="a"*32)
        record.job.mkdir(mode=0o700)
        (record.job/"output.log").touch(mode=0o600)
        record.save("confirmed",guest=target)
        record.save("dispatch")
        sample=dict(boot=A,flag=True)
        record.save("finished",result=dict(status="succeeded",exit_code=0),log_complete=True,
                    stop_requested=False,observations=dict(before=sample,after=sample))
        record.reboot(status,boot_before=A)
        return folder

    def match(self):
        return list(r.match(self.base,self.pairs,"node"))

    def test_preserve_and_repeat(self):
        folder=self.make()
        files={p:p.read_bytes() for p in folder.rglob("*") if p.is_file()}
        with patch.object(r,"transitions",return_value=self.pairs):
            self.assertEqual(r.apply(self.base),[folder.stem])
            self.assertEqual(r.apply(self.base),[])
        self.assertTrue(all(p.read_bytes()==v for p,v in files.items()))
        self.source.unlink()
        row=next(history.records(self.base))
        self.assertEqual(row["reboot_action"],"intent")
        self.assertEqual(row["reboot_recovery"]["boot_after"],B)
        self.assertEqual(row["reboot_recovery"]["ready"],1)
        with patch.object(sys,"stdout",io.StringIO()) as out:
            history.display(self.base,False)
            self.assertIn("1/1 guests ready",out.getvalue())
            self.assertNotIn("unverified intent",out.getvalue())
        run=retention.inspect(folder,self.now)
        retention.remove_run(run,self.now)
        self.assertFalse(folder.exists())

    def test_automatic_requested_partial_recovery(self):
        folder=self.make("requested")
        self.report["guests"].update(db=dict(state="unreachable"),api=dict(state="reachable"))
        with patch.object(r,"transitions",return_value=self.pairs):
            postboot.save(self.report)
        row=next(history.records(self.base))
        proof=row["reboot_recovery"]
        self.assertEqual((proof["ready"],proof["reachable"],proof["total"]),(1,1,3))
        with self.assertRaises(ValueError):
            retention.inspect(folder,self.now)

    def test_stale_or_wrong_boot(self):
        self.make()
        for pair in [(B,T-1,T+1,T+r.WINDOW+1),(A,T-1,T+1,T+1000),
                     (C,T-1,T+1,T+1000),(B,T-1,T-1,T+1000)]:
            self.pairs[A]=pair
            self.assertFalse(self.match())

    def test_ambiguous(self):
        self.make()
        self.make("requested","second")
        self.assertFalse(self.match())

    def test_wrong_node(self):
        self.make(node="other")
        self.assertFalse(self.match())

    def test_deferred(self):
        self.make("deferred")
        self.assertFalse(self.match())

    def test_untrusted_or_missing_report(self):
        self.make()
        for report in [dict(self.report,boot=C),dict(self.report,at=AT),{},None]:
            history.atomic(self.source,report)
            self.assertFalse(self.match())
        self.source.unlink()
        self.assertFalse(self.match())
        history.atomic(self.base/"other",self.report)
        self.source.symlink_to(self.base/"other")
        self.assertFalse(self.match())

    def test_mismatched_proof(self):
        folder=self.make()
        path,proof=self.match()[0]
        history.atomic(path,dict(proof,run_id="wrong"))
        self.assertNotIn("reboot_recovery",next(history.records(self.base)))
        with self.assertRaises(ValueError):
            retention.inspect(folder,self.now)

    def test_journal_pairing(self):
        rows=[dict(index=-1,boot_id=A.replace("-",""),first_entry=T-1,last_entry=T+1),
              dict(index=0,boot_id=B.replace("-",""),first_entry=T+10,last_entry=T+100)]
        with patch.object(r.subprocess,"run") as cmd, patch.object(Path,"read_text",return_value=B):
            cmd.return_value.stdout=json.dumps(rows)
            self.assertEqual(r.transitions(),{A:(B,T-1,T+1,T+10)})
            rows[0]["index"]=-2
            cmd.return_value.stdout=json.dumps(rows)
            self.assertEqual(r.transitions(),{})
            rows[1]["boot_id"]=C
            cmd.return_value.stdout=json.dumps(rows)
            with self.assertRaises(ValueError):
                r.transitions()

    def test_unavailable_journal_does_not_break_report(self):
        self.make()
        with patch.object(r,"transitions",side_effect=subprocess.TimeoutExpired("fixture",5)):
            postboot.save(self.report)
        self.assertEqual(json.loads(self.source.read_text()),self.report)
        self.assertNotIn("reboot_recovery",next(history.records(self.base)))


if __name__=="__main__":
    unittest.main(verbosity=2)
