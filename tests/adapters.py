"""Offline adapter integration. Production command endpoints are replaced here."""
import base64
import json
from pathlib import Path
import shlex
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from updater import footprint, execution, inventory, jobs, planner, qga

CT = inventory.Guest("container",901,"lxc")
SSH = inventory.Guest("remote",902,"ssh","tester","192.0.2.1")
VM = inventory.Guest("agent",903,"qga","operator")
GUESTS = [CT, SSH, VM]
ROWS = [dict(vmid=g.id, name=g.name, node=socket.gethostname().split(".")[0],
             type="lxc" if g==CT else "qemu", status="running") for g in GUESTS]


def reply(data, code="0"):
    return dict(exited=1, exitcode=0, **{"out-data":base64.b64encode(data).decode(),
                                         "err-data":f"{len(data)} {code}"})


class Adapters(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.out=[]
        self.patchers = [
            patch.object(jobs,"LOCK",self.root/"lock"),
            patch.object(planner,"resources",return_value=ROWS),
            patch.object(qga.time,"sleep",return_value=None),
        ]
        for p in self.patchers:
            p.start()
            self.addCleanup(p.stop)

    def test_attached_updates_have_no_kill_timer(self):
        with patch.object(jobs,"dispatch",return_value=0) as dispatch:
            for target in (None, CT, SSH, VM):
                jobs.upgrade(target, self.out.append)
        self.assertEqual([c.args[-1] for c in dispatch.call_args_list], [None,None,None,7200])

    def batch(self,targets=()):
        plan=planner.plan(GUESTS,list(targets))
        return execution.batch(plan,GUESTS,lock_path=jobs.LOCK,job=jobs.upgrade,
            emit=lambda n,data:self.out.append((n,data)),stop_requested=lambda:False,
            resources=planner.resources)

    def test_complete_fake_batch(self):
        # Run real pipe handling with fake local binaries, including qm JSON.
        shim=self.root/"fake"
        shim.write_text("""#!/usr/bin/python3
import sys,json
from pathlib import Path
with Path(__file__).with_name("calls").open("a") as out:
    print(json.dumps(sys.argv[1:]),file=out)
if sys.argv[1].endswith('/qm'):
    if 'poll' in sys.argv:
        print(json.dumps({'exited':1,'exitcode':0,'out-data':'b2sK','err-data':'3 0'}))
    else:
        print(json.dumps({'exited':1,'exitcode':0}))
else:
    print('ok')
""")
        shim.chmod(0o700)
        original=subprocess.Popen
        def substitute(argv,*args,**kwargs):
            return original([str(shim),*argv],*args,**kwargs)
        with patch.object(subprocess,"Popen",side_effect=substitute):
            result=self.batch()
        self.assertTrue(result["ok"])
        cmds=[json.loads(s) for s in (self.root/"calls").read_text().splitlines()]
        self.assertEqual([c[0] for c in cmds],["/bin/bash","/usr/sbin/pct","/usr/bin/ssh"]+["/usr/sbin/qm"]*3)
        self.assertEqual(cmds[0][1],str(jobs.HOST))
        self.assertEqual(cmds[1][1:],["exec","901","--",*jobs.trust.guard(CT,[footprint.load().update])])
        self.assertIn("-oServerAliveInterval=15",cmds[2])
        self.assertEqual(shlex.split(cmds[2][-1]),jobs.trust.guard(SSH,["/usr/bin/sudo","-n",footprint.load().update]))
        self.assertIn("/usr/bin/systemd-run",cmds[3])
        guarded = jobs.trust.guard(VM,jobs.update_argv(VM))
        self.assertEqual(cmds[3][-len(guarded):],guarded)
        self.assertIn("poll",cmds[4])
        self.assertIn("cleanup",cmds[5])
        self.assertEqual([n for n,data in self.out if data==b'ok\n'],["host","container","remote","agent"])

    def test_systemd_preserves_probe_shell_parameters(self):
        with patch.object(qga,"request",side_effect=[None,reply(b"ok"),dict(exitcode=0)]) as send:
            self.assertEqual(jobs.verify(VM,self.out.append),0)
        launch=send.call_args_list[0].args
        self.assertLess(launch.index("--expand-environment=no"),launch.index("/bin/sh"))
        self.assertIn(jobs.checks.PROBE,launch)

    def test_interrupt_releases_batch_lock(self):
        with patch.object(execution,"stream",side_effect=KeyboardInterrupt) as stream:
            with self.assertRaises(KeyboardInterrupt):
                self.batch(["guests"])
            stream.assert_called_once()
        with execution.exclusive(jobs.LOCK):
            pass

    def test_host_is_single_purpose(self):
        script=jobs.HOST.read_text()
        self.assertNotIn(footprint.load().update,script)
        subprocess.run(["/bin/bash","-n",jobs.HOST],check=True)
        # Replace the fixed PATH in a private copy. Never execute the stored script.
        script=script.replace("export PATH=/usr/sbin:/usr/bin:/sbin:/bin",f"export PATH={self.root}")
        self.assertIn(f"export PATH={self.root}",script)
        for tool in ["apt-get","dpkg"]:
            stub=self.root/tool
            stub.write_text(f'#!/bin/bash\necho "$*" >> "{self.root}/calls"\n')
            stub.chmod(0o700)
        subprocess.run(["/bin/bash","-c",script],check=True)
        calls=(self.root/"calls").read_text().splitlines()
        (self.root/"calls").unlink()
        subprocess.run(["/bin/bash","-c",script,"host","--prepared"],check=True)
        prepared=(self.root/"calls").read_text().splitlines()
        self.assertIn("update",calls[0].split())
        self.assertEqual(prepared,calls[1:])
        self.assertTrue(any("dist-upgrade" in c.split() for c in calls))

    def test_probe_only_trial(self):
        with patch.object(jobs,"dispatch",return_value=0) as dispatch, patch.object(jobs,"upgrade") as upgrade:
            result=jobs.trial(GUESTS,["guests"],emit=lambda *_:None,stop_requested=lambda:False)
        self.assertTrue(result["ok"])
        upgrade.assert_not_called()
        self.assertEqual(dispatch.call_count,3)
        for call in dispatch.call_args_list:
            self.assertEqual(call.args[1],jobs.checks.probe(call.args[0]))

    def test_qga_lost_ack_and_poll(self):
        a=reply(b'first','running')
        b=reply(b'last')
        b['err-data']='9 17'
        with patch.object(qga,'request',side_effect=[None,a,None,b,None]) as send:
            result=self.batch(["agent"])
        self.assertEqual(result["items"][0]["exit_code"],17)
        self.assertEqual(sum("/usr/bin/systemd-run" in c.args for c in send.call_args_list),1)
        self.assertEqual([c.args[-2] for c in send.call_args_list if 'poll' in c.args],['0','5','5'])
        self.assertIn(b"firstlast",b"".join(data for _,data in self.out))

    def test_bad_final_status(self):
        for last in [dict(exitcode=1),dict(reply(b"done"),**{"out-truncated":1}),reply(b"","300")]:
            with patch.object(qga,"request",side_effect=[dict(exitcode=0),last]) as send:
                result=self.batch(["agent"])
            self.assertEqual(result["items"][0]["status"],"unknown")
            self.assertEqual(send.call_count,2)

    def test_ssh_drop_stops_next_job(self):
        with patch.object(execution,'stream',return_value=255),patch.object(qga,'run') as agent:
            result=self.batch(["remote","agent"])
        agent.assert_not_called()
        self.assertEqual([r['status'] for r in result['items']],["unknown","not_started"])

    def test_false_success_split_across_chunks(self):
        def fake(argv,emit,timeout):
            for part in [b"output\nNo ",b"Example\x1b[3",b"1m Installa",b"tion Found!"]:
                emit(part)
            return 0
        with patch.object(execution,'stream',side_effect=fake):
            result=self.batch(["container"])
        self.assertEqual(result["items"][0]["status"],"failed")

if __name__=="__main__":
    unittest.main(verbosity=2)
