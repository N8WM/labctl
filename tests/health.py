"""Exercise discovery with fixture scripts, no access to live guests."""
import base64
import json
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from updater import footprint, health, health_mirror, inventory, recovery, transports, trust


class Health(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.file=self.root/"health"
        self.guest=inventory.Guest("demo",901,"lxc")

    def invoke(self,mode="check"):
        code = health.SCRIPT.replace("owner = 0", f"owner = {os.getuid()}")
        return subprocess.run([sys.executable, "-ISB", "-c", code, mode,
                               str(self.file.relative_to(self.root)), "guest"],
                              cwd=self.root, capture_output=True, timeout=4)

    def test_host_and_guest_paths_are_distinct(self):
        self.assertEqual(health.command(None, "check")[-2], "/usr/local/bin/health")
        for route in ("lxc", "ssh", "qga"):
            guest = inventory.Guest("demo", 901, route)
            for mode in ("capture", "check"):
                args = health.command(guest, mode)
                self.assertEqual(args[-3:], [mode, footprint.load().health, "guest"])
                self.assertNotIn(health.HOST_HEALTH, args)

    def test_no_legacy_fallback_during_cutover(self):
        self.file.write_text("#!/bin/sh\necho legacy\n")
        self.file.chmod(0o755)
        self.file = self.root/"labctl"/"health"
        self.assertEqual(self.invoke().returncode, 20)
        self.file.parent.mkdir()
        self.file.write_text("#!/bin/sh\nexit 0\n")
        self.file.chmod(0o755)
        self.assertEqual(self.invoke().returncode, 0)
        self.file.parent.chmod(0o777)
        self.assertEqual(self.invoke().returncode, 21)
        self.file.parent.rename(self.root/"elsewhere")
        self.file.parent.symlink_to("elsewhere")
        self.assertEqual(self.invoke("capture").returncode, 21)

    def test_discovery(self):
        self.assertEqual(self.invoke().returncode,20)
        self.file.write_text("#!/bin/sh\necho private\nexit 0\n")
        self.file.chmod(0o755)
        result=self.invoke()
        self.assertEqual((result.returncode,result.stdout),(0,b""))
        for code in (1,20,21,124):
            self.file.write_text(f"#!/bin/sh\nexit {code}\n")
            self.assertEqual(self.invoke().returncode,1)

    def test_reject_unsafe(self):
        self.file.write_text("#!/bin/sh\nexit 0\n")
        for mode in (0o777,0o644,0o4755):
            self.file.chmod(mode)
            self.assertEqual(self.invoke().returncode,21)
        self.file.unlink()
        self.file.symlink_to("/usr/bin/true")
        self.assertEqual(self.invoke().returncode,21)

    def test_inventory_without_mirror(self):
        from dataclasses import replace
        from updater import checks, monitor
        guest = replace(self.guest, files={"health":"a"*64})
        with patch.object(health,"MIRROR",self.root), patch.object(health,"fetch",return_value=(20,b"")):
            row = {}
            self.assertEqual(checks.service_check(guest,row)[0], "failed")
            self.assertFalse(list(monitor.observations(row))[0][2])
            self.assertEqual(health.status(replace(self.guest, files={"update":"b"*64})), "basic")

    def test_health_digest_checks_same_descriptor(self):
        from dataclasses import replace
        self.file.write_text("#!/bin/sh\necho ran\n")
        self.file.chmod(0o755)
        def run(guest):
            args = health.command(guest, "check")
            code = health.SCRIPT.replace("owner = 0", f"owner = {os.getuid()}")
            return subprocess.run([sys.executable,"-ISB","-c",code,"check","health",*args[args.index("guest"):]],
                                  cwd=self.root, capture_output=True, timeout=5).returncode
        self.assertEqual(run(replace(self.guest, files={"health":"a"*64})), 21)
        self.assertEqual(run(replace(self.guest, integrity="strict")), 21)
        self.assertEqual(run(replace(self.guest, files={"update":"c"*64})), 0)
        digest = hashlib.sha256(self.file.read_bytes()).hexdigest()
        self.assertEqual(run(replace(self.guest, files={"health":digest,"update":"c"*64})), 0)

    def test_missing_vs_new(self):
        with patch.object(health,"MIRROR",self.root),patch.object(health,"fetch",return_value=(20,b"")):
            self.assertEqual(health.status(self.guest),"basic")
            (self.root/"demo").mkdir()
            (self.root/"demo/health").touch()
            self.assertEqual(health.status(self.guest),"missing")

    def test_capture_never_executes(self):
        self.file.write_text("#!/bin/sh\ntouch "+str(self.root/"ran")+"\n")
        self.file.chmod(0o755)
        proc=self.invoke("capture")
        with patch.object(subprocess,"run",return_value=proc):
            self.assertEqual(health_mirror.capture(self.guest),self.file.read_bytes())
            proc.stdout=b"bad:Zm9v"
            with self.assertRaises(ValueError):
                health_mirror.capture(self.guest)
        self.assertFalse((self.root/"ran").exists())

    def test_mirror(self):
        def git(*args):
            subprocess.run(["git","-C",str(self.root),*args],check=True,capture_output=True)
        git("init")
        data=b"#!/bin/sh\nexit 0\n"
        (self.root/"demo").mkdir()
        (self.root/"demo/health").write_bytes(b"old")
        git("add","demo/health")
        git("-c","user.email=fixture@example.invalid","-c","user.name=fixture","commit","-m","legacy")
        store=health_mirror.store
        self.assertEqual(store(self.root,"demo",data),"captured")
        self.assertEqual(store(self.root,"demo",data),"unchanged")
        with self.assertRaises(ValueError):
            store(self.root,"demo",b"edited")
        git("add","demo/health")
        git("-c","user.email=fixture@example.invalid","-c","user.name=fixture","commit","-m","fixture")
        self.assertEqual(store(self.root,"demo",b"edited"),"captured")
        with self.assertRaises(ValueError):
            store(self.root,"demo",None)
        self.assertEqual((self.root/"demo/health").read_bytes(),b"edited")

    def test_no_implicit_reboot(self):
        with patch.object(health,"status",return_value="basic"),patch.object(transports,"run",return_value=0):
            self.assertFalse(recovery.ready(self.guest,self.guest.profile(),before=True))

    def test_activity_probe_arguments(self):
        def fake(g, argv, timeout):
            script = argv[argv.index("-c")+1]
            stub = "def read(*args): return 'running' if 'is-system-running' in args else ''\n"
            script = script.replace("require(read('systemctl'",stub+"require(read('systemctl'")
            script = script.replace("os.listdir('/proc')","[]")
            return subprocess.run([sys.executable,"-IB","-c",script,argv[-1]],timeout=3).returncode
        with patch.object(transports,"run",side_effect=fake),patch.object(health,"status",return_value="ready"):
            for before in (False,True):
                self.assertTrue(recovery.ready(self.guest,self.guest.profile(),before=before))

    def test_receipts(self):
        rows = [{"name":"web","ok":False,"reason":"HTTP unavailable"}, {"name":"db","ok":True}]
        doc = {"ok":False,"version":1,"checks":rows}
        raw = json.dumps(doc).encode()
        seen = []
        with patch.object(health,"fetch",return_value=(1,raw)):
            self.assertEqual(health.status(self.guest,seen.append),"failed")
        self.assertEqual(seen,[doc])
        self.assertEqual(health.failures(doc),"web (HTTP unavailable)")
        for data in (raw,b"{",b"[]",b"x"*3073, b"["*2500):
            self.assertIsNone(health.receipt(data,0))
        for bad in ([],rows*2,[{"name":"x","ok":0}],[dict(rows[0],reason="bad\ntext")],
                    [dict(rows[0],raw="private")],[rows[1]]):
            self.assertIsNone(health.receipt(json.dumps(dict(doc,checks=bad)).encode(),1))

    def test_forwarding(self):
        self.file.write_text("""#!/bin/sh
echo '{"version":1,"checks":[{"name":"db","ok":true}],"ok":true}'
echo private >&2
""")
        self.file.chmod(0o755)
        result = self.invoke()
        self.assertTrue(health.receipt(result.stdout,result.returncode)["ok"])
        self.assertFalse(result.stderr)
        self.file.write_text("#!/bin/sh\nhead -c 4096 /dev/zero\n")
        self.assertEqual(self.invoke().returncode,22)

    def test_routes(self):
        for route in ("lxc","ssh","qga"):
            g=inventory.Guest("demo",901,route,"tester")
            argv=health.command(g,"check")
            self.assertEqual(argv[-3],"check")
            self.assertEqual("tester" in argv,route=="qga")
            self.assertNotIn("sudo",argv)

if __name__=="__main__":
    unittest.main(verbosity=2)
