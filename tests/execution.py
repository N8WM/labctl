"""Synthetic jobs only. Exercise the batch core without maintenance commands."""
from dataclasses import replace
from pathlib import Path
import socket
from threading import Barrier
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from updater import execution, inventory, planner, settings

NODE = socket.gethostname().split(".")[0]
VM = inventory.Guest("sandbox", 901, "ssh", "operator", "192.0.2.1")
CT = inventory.Guest("container", 902, "lxc")
QGA = inventory.Guest("agent", 903, "qga", "operator")


def resource(g, state="running", onboot=0):
    return dict(name=g.name, vmid=g.id, type="lxc" if g.transport=="lxc" else "qemu",
                node=NODE, status=state, onboot=onboot)


class BatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.lock = Path(tmp.name)/"lock"
        self.guests = [VM, CT, QGA]
        self.rows = [resource(g) for g in self.guests]
        self.job = Mock(return_value=0)
        self.output = []
        self.stop = False

    def simulate(self, targets=("guests",), refresh=None, workers=1):
        with patch.object(planner, "resources", return_value=self.rows):
            plan = planner.plan(self.guests, list(targets))
        return execution.batch(plan, self.guests, lock_path=self.lock, job=self.job,
            emit=lambda name,data:self.output.append((name,data)),
            stop_requested=lambda:self.stop, workers=workers, resources=refresh or (lambda:self.rows))

    def test_preview_timing_without_display_and_on_error(self):
        row = dict(name="host")
        probe = Mock(side_effect=[({"upgraded": 0}, {}), ValueError("failed")])
        with patch.object(execution, "time") as clock:
            clock.monotonic.side_effect = [10, 11.23456, 30, 34]
            self.assertEqual(execution.prepare(row, probe), ({"upgraded": 0}, {}))
            self.assertEqual(row["preparation_seconds"], 1.235)
            with self.assertRaisesRegex(ValueError, "failed"):
                execution.prepare(row, probe)
        self.assertEqual(row["preparation_seconds"], 4)
        self.assertEqual(probe.call_count, 2)

    def test_power_not_autostart(self):
        for onboot in (0,1):
            for state in ("running","stopped"):
                self.rows = [resource(VM,state,onboot)]
                self.job.reset_mock()
                r = self.simulate([VM.name])
                self.assertEqual(self.job.call_count, int(state=="running"))
                self.assertEqual(r["items"][0]["status"],"succeeded" if state=="running" else "stopped")
                self.assertTrue(r["ok"])

    def test_disabled(self):
        self.guests=[replace(VM,enabled=False)]
        self.assertEqual(self.simulate()["items"][0]["status"],"disabled")
        self.job.assert_not_called()

    def test_stale_plan(self):
        for rows,state in [([], "unknown"),([resource(VM,"stopped")],"stopped"),
                           ([dict(resource(VM), name="replacement")],"mismatch")]:
            r=self.simulate([VM.name],lambda:rows)
            self.assertEqual(r["items"][0]["status"],state)
        self.job.assert_not_called()

    def test_failure_preserves_order(self):
        self.job.side_effect=[0,17,0]
        r=self.simulate([QGA.name,VM.name,CT.name])
        self.assertEqual([c.args[0] for c in self.job.call_args_list],self.guests)
        self.assertEqual([i["exit_code"] for i in r["items"]],[0,17,0])
        self.assertFalse(r["ok"])

    def test_host_failure_stops(self):
        self.job.return_value=42
        r=self.simulate([])
        self.assertIsNone(self.job.call_args.args[0])
        self.assertEqual(self.job.call_count,1)
        self.assertEqual(r["items"][1]["status"],"not_started")

    def test_uncertain_completion_stops_without_retry(self):
        for code in (None,255,-15,False):
            self.job.reset_mock()
            self.job.return_value=code
            r=self.simulate()
            self.assertEqual(r["items"][0]["status"],"unknown")
            self.assertEqual(self.job.call_count,1)
            self.assertFalse(r["ok"])

    def test_stop_at_boundary(self):
        def first(g,emit):
            self.stop=True
            emit(b"finished")
            return 0
        self.job.side_effect=first
        r=self.simulate()
        self.assertEqual(self.output,[(VM.name,b"finished")])
        self.assertEqual([i["status"] for i in r["items"]],["succeeded","not_started","not_started"])

    def test_parallel_cancellation_drains_both_workers(self):
        barrier = Barrier(2, timeout=5)
        def work(g, emit):
            barrier.wait()
            self.stop = True
            emit(b"complete")
            return 0
        self.job.side_effect = work
        report = self.simulate(workers=2)
        self.assertEqual([i["status"] for i in report["items"]],
                         ["succeeded", "succeeded", "not_started"])
        self.assertCountEqual(self.output, [(VM.name,b"complete"),(CT.name,b"complete")])

    def test_dependency_chain_and_validation(self):
        for names in ([CT.name, CT.name], [VM.name], ["missing"], "name"):
            with self.assertRaises(ValueError):
                inventory.validate([replace(VM, update_after=names), CT])
        self.guests = inventory.validate([replace(VM, update_after=[CT.name]),
                                         replace(CT, update_after=[QGA.name]), QGA])
        self.assertTrue(self.simulate(workers=3)["ok"])
        self.assertEqual([c.args[0].name for c in self.job.call_args_list],
                         [QGA.name, CT.name, VM.name])
        self.job.return_value = 7
        self.job.reset_mock()
        report = self.simulate(workers=2)
        self.job.assert_called_once()
        self.assertEqual([i["status"] for i in report["items"]], ["blocked","blocked","failed"])

    def test_optional_limits(self):
        with patch.object(settings.paths, "SITE", self.lock.parent):
            settings.limits.cache_clear()
            self.addCleanup(settings.limits.cache_clear)
            config = self.lock.parent/"config.toml"
            self.assertEqual(settings.limits(), settings.Limits(2,4,4,2))
            self.assertFalse(config.exists())
            config.write_text("[concurrency]\nupdates = 1\nhealth = 3")
            self.assertEqual(settings.limits().updates, 2)
            settings.limits.cache_clear()
            self.assertEqual(settings.limits(), settings.Limits(1,4,3,2))
            for bad in ("updates=0","updates=true","updates=1.5","health=17",
                        "typo=1","reboots=-1","[extra]","broken"):
                settings.limits.cache_clear()
                config.write_text("[concurrency]\n"+bad)
                with self.assertRaises(ValueError):
                    settings.limits()

    def test_broken_settings_link_never_restores_parallel_defaults(self):
        with patch.object(settings.paths, "SITE", self.lock.parent):
            settings.limits.cache_clear()
            self.addCleanup(settings.limits.cache_clear)
            (self.lock.parent/"config.toml").symlink_to("missing")
            with self.assertRaisesRegex(ValueError, "Broken settings link"):
                settings.limits()

    def test_finalization_exception_still_drains_peers(self):
        with patch.object(planner, "resources", return_value=self.rows):
            plan = planner.plan(self.guests, ["guests"])
        for workers in (1, 2):
            seen = []
            gate = Barrier(workers, timeout=5)
            def job(g, emit):
                gate.wait()
                return 0
            def finish(row):
                seen.append(row["name"])
                if len(seen) == 1:
                    raise RuntimeError("finish error")
            with self.assertRaisesRegex(RuntimeError, "finish error"):
                execution.batch(plan, self.guests, lock_path=self.lock, job=job,
                    emit=lambda *_:None, stop_requested=lambda:False, resources=lambda:self.rows,
                    workers=workers, finished=finish)
            self.assertCountEqual(seen, [g.name for g in self.guests])

    def test_exclusive(self):
        with execution.exclusive(self.lock):
            with self.assertRaises(BlockingIOError):
                self.simulate()
        self.job.assert_not_called()
        self.assertTrue(self.simulate()["ok"])

    def test_live_bytes(self):
        # The helper requires acknowledgement of its first partial line to exit.
        ack=self.lock.parent/"ack"
        program="""import pathlib,sys,time,os
os.write(1,b'progress')
while not pathlib.Path(sys.argv[1]).exists(): time.sleep(.01)
os.write(2,b'!'*180000)
sys.exit(23)
"""
        chunks=[]
        def accept(chunk):
            chunks.append(chunk)
            ack.touch()
        self.assertEqual(execution.stream([sys.executable,"-c",program,str(ack)],accept,5),23)
        self.assertEqual(b"".join(chunks),b"progress"+b"!"*180000)

    def test_timeout_releases_lock(self):
        self.job.side_effect=lambda g,emit:execution.stream(["/bin/sleep","5"],emit,.1)
        r=self.simulate()
        self.assertEqual(r["items"][0]["status"],"unknown")
        self.job.assert_called_once()
        with execution.exclusive(self.lock):
            pass

if __name__=="__main__":
    unittest.main(verbosity=2)
