"""No network, host commands, or real guest updaters."""
from dataclasses import replace
import hashlib
import io
import os
import re
import threading
import json
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from updater import footprint, checks, inventory, transports, planner, cli, jobs, host, trust

LXC = inventory.Guest("example", 901, "lxc")
SSH = replace(LXC, transport="ssh", address="192.0.2.8", user="tester")
QGA = replace(LXC, transport="qga", user="tester")


def fixture(path, argv, owner=None):
    # Run the actual guard as an unprivileged test user in a synthetic tree.
    # Substitute only in the test process, never via a guest environment flag.
    args = list(argv)
    assert args[3] == trust.GUARD
    uid = os.getuid() if owner is None else owner
    args[3] = args[3].replace("owner = 0", f"owner = {uid}")
    args[4] = args[4].replace(footprint.load().code_root + "/", "./")
    if args[-1] == footprint.load().update:
        args[-1] = "./update"
    return subprocess.run(args, cwd=path, capture_output=True, timeout=5)


class Checks(unittest.TestCase):
    def render_health(self, states, width=90, verbose=False):
        items = [dict(name="guest"+str(i), id=i+100, transport=("lxc","ssh","qga","local")[i % 4], status=status,
                      detail=detail) for i,(status,detail) in enumerate(states)]
        items[0]["health"] = {"checks":[dict(name="Web", ok=True)]}
        report = dict(mode="check", node="demo", items=items, error=None)
        original = json.dumps(report)
        with patch.object(sys, "stdout", io.StringIO()) as output, patch.dict(os.environ, COLUMNS=str(width)):
            cli.display(report, verbose=verbose)
        self.assertEqual(json.dumps(report), original)
        return output.getvalue()

    def test_health_state_colors(self):
        states = [("passed",""), ("stopped",""), ("failed","check failed"), ("basic","no script")]
        for width in (90, 24):
            plain = self.render_health(states, width)
            with patch.object(cli.terminal, "color_enabled", return_value=True):
                colored = self.render_health(states, width)
            self.assertIn("\033[1;32mpass\033[0m", colored)
            self.assertIn("\033[1;31mfail\033[0m", colored)
            self.assertIn(" stopped\n", colored)
            self.assertIn("\033[1mguest0\033[0m", colored)
            for code, via in (("36","lxc"), ("35","ssh"), ("94","qga")):
                self.assertIn(f"\033[{code}m{via}\033[0m", colored)
            self.assertIn(" local", colored)
            self.assertNotIn("local\033", colored)
            self.assertIn("1 pass, 1 stopped, 1 fail, 1 basic", plain)
            self.assertNotIn("basic\033", colored)
            self.assertEqual(re.sub(r"\033\[[0-9;]*m", "", colored), plain)

    def test_compact_table(self):
        states = [("passed","service health passed"), ("stopped","no check run")]
        for width in (90, 30, 24):
            text = self.render_health(states, width)
            for phrase in ("result", "detail", "service health passed", "no check run"):
                self.assertNotIn(phrase, text.lower())
            self.assertIn("1 pass, 1 stopped", text)
        self.assertIn("PASS  Web", self.render_health(states, verbose=True))
        self.assertNotIn("DETAIL", self.render_health([("stopped","no check run")]))

    def test_mixed_health_details(self):
        states = [("passed","service health passed"), ("stopped","no check run"),
                  ("failed","unreachable"), ("basic","no script"), ("unknown","timeout")]
        for width in (90,24):
            text = self.render_health(states, width)
            self.assertIn("DETAIL" if width == 90 else "Detail", text)
            for phrase in ("unreachable","no script","timeout"):
                self.assertIn(phrase, text)
            self.assertNotIn("service health passed", text)
            self.assertNotIn("no check run", text)

    def test_health_completion_order(self):
        waiting = threading.Event()
        guests = [replace(LXC, name=n, id=i) for i,n in enumerate(("first","second","third"),901)]
        rows = [dict(name=g.name, status="planned") for g in guests]
        rows.append(dict(name="parked", status="stopped"))
        seen = []

        def probe(guest, report):
            if guest.name == "first":
                self.assertTrue(waiting.wait(5))
            if guest.name == "second":
                raise subprocess.TimeoutExpired("fixture", 1)
            return "failed" if guest.name == "third" else "ready"

        def tick(name, state):
            seen.append((name, state))
            if name == "second" and state == "unknown":
                waiting.set()

        with patch.object(checks, "guest_check", side_effect=AssertionError), patch.object(
                checks.health, "status", side_effect=probe):
            checks.apply(dict(items=rows), guests, services=True, progress=tick)
        self.assertLess(seen.index(("second","unknown")), seen.index(("first","passed")))
        for row in rows[:3]:
            self.assertEqual([s for name,s in seen if name == row["name"]], ["checking",row["status"]])
        self.assertEqual(len(seen),6)
        self.assertEqual([r["name"] for r in rows], ["first","second","third","parked"])
        self.assertEqual([r["status"] for r in rows], ["passed","unknown","failed","stopped"])

    def test_symlink_from_unrelated_directory(self):
        with tempfile.TemporaryDirectory() as path:
            link = Path(path) / "update"
            link.symlink_to(ROOT / "bin/labctl")
            result = subprocess.run([link, "list", "--json"], cwd="/",
                                    capture_output=True, check=True, timeout=5)
            self.assertEqual(json.loads(result.stdout)["mode"], "list")

    def test_standalone_preflight(self):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            wrapper = root/"update"
            wrapper.write_text("#!/bin/sh\ntouch updated\nexit 17\n")
            wrapper.chmod(0o700)
            digest = hashlib.sha256(wrapper.read_bytes()).hexdigest()
            hook = root/"preflight"

            def run(files, manual=True):
                guest = replace(LXC, files=files)
                result = fixture(path, checks.probe(guest, manual=manual))
                self.assertFalse((root/"updated").exists())
                return result.returncode

            pins = {"update": digest}
            self.assertEqual(run({}), checks.BASIC)
            self.assertEqual(run(pins), checks.BASIC)
            self.assertEqual(run(pins, False), 0)
            self.assertEqual(run({"update": "0"*64}), 44)
            self.assertEqual(run(dict(pins, backup=digest)), 41)
            self.assertEqual(run(dict(pins, preflight=digest)), 41)
            hook.write_text('#!/bin/sh\ntest "$#" = 0 || exit 1\necho checked >> calls\n')
            hook.chmod(0o700)
            pins["preflight"] = hashlib.sha256(hook.read_bytes()).hexdigest()
            for manual in (True, False):
                self.assertEqual(run({}, manual), 0)
                self.assertEqual(run(pins, manual), 0)
            self.assertEqual((root/"calls").read_text().splitlines(), ["checked"]*4)
            hook.write_text("#!/bin/sh\nexit 46\n")
            self.assertEqual(run(pins), 44)
            for manual in (True, False):
                self.assertEqual(run({}, manual), 47)
            hook.write_text("#!/bin/sh\nexec /bin/sleep 5\n")
            args = checks.probe(LXC)
            i = args.index(checks.PROBE)
            args[i] = checks.PROBE.replace("-k 5 300", "-k 1 0.1")
            self.assertEqual(fixture(path, args).returncode, 124)
            self.assertFalse((root/"updated").exists())
            hook.chmod(0o600)
            self.assertEqual(run({}), 41)
            hook.chmod(0o777)
            self.assertEqual(run({}, False), 45)
            hook.unlink()
            hook.symlink_to("missing")
            self.assertEqual(run({}), 45)
            hook.unlink()
            wrapper.chmod(0o600)
            self.assertEqual(run({}), 41)

    def test_vm_preflight_uses_exact_sudo_command(self):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            for name, text in {
                "update": "touch updated",
                "preflight": "touch checked",
                "id": "echo tester",
                "sudo": ('printf "%s\\n" "$*" >> commands\n'
                         'if [ "$2" = -l ]; then exit 0; fi\n'
                         'test "$*" = "-n -- ./preflight" || exit 1\n'
                         'exec "$3"'),
            }.items():
                (root/name).write_text("#!/bin/sh\n"+text+"\n")
                (root/name).chmod(0o700)
            for guest in (SSH, QGA):
                argv = checks.probe(guest)
                if guest == QGA:
                    self.assertEqual(argv[:4], ["/usr/sbin/runuser","-u","tester","--"])
                    argv = argv[4:]
                i = argv.index(checks.PROBE)
                argv[i] = checks.PROBE.replace("/usr/bin/sudo", "./sudo").replace("/usr/bin/id", "./id")
                self.assertEqual(fixture(path, argv).returncode, 0)
                self.assertTrue((root/"checked").exists())
                (root/"checked").unlink()
                self.assertFalse((root/"updated").exists())
            self.assertEqual((root/"commands").read_text().splitlines(),
                             ["-n -l ./update", "-n -- ./preflight"]*2)

    def test_guard_rejects_unsafe_paths_even_without_hashes(self):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            wrapper = root/"update"
            argv = trust.guard(LXC, ["/bin/echo", "dispatched"])
            def reject():
                result = fixture(path, argv)
                self.assertEqual(result.returncode, 45)
                self.assertFalse(result.stdout)
                self.assertNotIn(path.encode(), result.stderr)
            wrapper.mkdir()
            reject()
            wrapper.rmdir()
            os.mkfifo(wrapper)
            reject()
            wrapper.unlink()
            wrapper.touch(mode=0o700)
            self.assertEqual(fixture(path, argv).stdout, b"dispatched\n")
            self.assertEqual(fixture(path, argv, owner=os.getuid()+1).returncode, 45)
            for mode in (0o720, 0o702, 0o4700, 0o2700):
                wrapper.chmod(mode)
                reject()
            wrapper.chmod(0o700)
            root.chmod(0o770)
            reject()
            root.chmod(0o700)
            alias = root/"alias"
            os.link(wrapper, alias)
            reject()
            wrapper.unlink()
            wrapper.symlink_to(alias)
            reject()

    def test_incomplete_cutover_cannot_dispatch_old_wrapper(self):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            legacy = root/"legacy"
            legacy.mkdir()
            old = legacy/"update"
            old.write_text("#!/bin/sh\necho old\n")
            old.chmod(0o700)
            staged = root/"staged"
            staged.write_text("#!/bin/sh\necho new\n")
            staged.chmod(0o700)
            argv = trust.guard(LXC, [footprint.load().update])
            self.assertEqual(fixture(path, argv).returncode, 41)
            staged.rename(root/"update")
            self.assertEqual(fixture(path, argv).stdout, b"new\n")
            (root/"update").rename(staged)
            self.assertEqual(fixture(path, argv).returncode, 41)
            self.assertEqual(subprocess.check_output([old]), b"old\n")

    def test_declared_helper_checked_again_at_update(self):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            wrapper, helper = root/"update", root/"backup"
            for script in (wrapper, helper):
                script.write_text("#!/bin/sh\necho dispatched\n")
                script.chmod(0o700)
            digest = hashlib.sha256(wrapper.read_bytes()).hexdigest()
            guest = replace(LXC, files={"update": digest, "backup": digest})
            self.assertEqual(fixture(path, checks.probe(guest)).returncode, 0)
            with patch.object(jobs, "dispatch", return_value=0) as dispatch:
                jobs.upgrade(guest, None)
            argv = dispatch.call_args.args[1]
            self.assertEqual(fixture(path, argv).stdout, b"dispatched\n")
            helper.chmod(0o770)
            self.assertEqual(fixture(path, argv).returncode, 45)
            helper.chmod(0o700)
            helper.write_text("edited")
            result = fixture(path, argv)
            self.assertEqual(result.returncode, 44)
            self.assertFalse(result.stdout)

    def test_preparation_files_and_replacement(self):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            wrapper = root/"update"
            wrapper.write_text("approved")
            wrapper.chmod(0o700)
            digest = hashlib.sha256(wrapper.read_bytes()).hexdigest()
            guest = replace(LXC, fresh_preview=True, files={"update": digest})
            lib = root/"lib"
            lib.mkdir()
            helper = lib/"guest_prepare.py"
            helper.touch(mode=0o700)
            probe = lib/"apt_probe.py"
            probe.touch(mode=0o600)
            self.assertEqual(fixture(path, checks.probe(guest)).returncode, 0)
            with patch.object(jobs,"dispatch",return_value=0) as dispatch:
                jobs.upgrade(guest, None, receipt="a"*64)
            argv = dispatch.call_args.args[1]
            self.assertEqual(argv[5:], [footprint.load().update, "--prepared", "a"*64])
            safe = [*argv[:5], "/bin/echo", "dispatched"]
            self.assertEqual(fixture(path, safe).stdout,b"dispatched\n")
            probe.chmod(0o666)
            self.assertEqual(fixture(path, safe).returncode,45)
            probe.chmod(0o600)
            helper.chmod(0o600)
            self.assertEqual(fixture(path, safe).returncode,41)
            helper.chmod(0o700)
            lib.rename(root/"real")
            lib.symlink_to("real")
            self.assertEqual(fixture(path, safe).returncode,45)
            lib.unlink()
            (root/"real").rename(lib)
            new = root/"new"
            new.write_text("changed")
            new.chmod(0o700)
            new.replace(wrapper)
            result = fixture(path, safe)
            self.assertEqual(result.returncode,44)
            self.assertFalse(result.stdout)

    def test_preflight_scope_and_independent_health(self):
        reviewed = replace(QGA, name="box", id=902, files={"update": "a"*64})
        guests = [LXC, reviewed, replace(SSH, name="off", id=903, enabled=False)]
        rows = [dict(name=g.name, vmid=g.id, type="lxc" if g == LXC else "qemu",
                     status="running", node="local") for g in guests]
        def call(*args, expected=0):
            with patch.object(sys, "stdout", io.StringIO()) as output:
                self.assertEqual(cli.main(ROOT, [*args, "--json"]), expected)
                return json.loads(output.getvalue())

        with patch.object(inventory, "load", return_value=guests), patch.object(
                planner, "resources", return_value=rows), patch.object(
                planner.socket, "gethostname", return_value="local"), patch.object(
                host, "local_node", return_value=True) as local, patch.object(
                checks, "host_check", return_value=("passed", "clean")) as audit, patch.object(
                transports, "run", side_effect=lambda g, *_: checks.BASIC if g == LXC else 0) as run, patch.object(
                checks.health, "status", return_value="basic") as health, patch.object(
                subprocess, "Popen", side_effect=AssertionError):
            report = call("preflight")
            self.assertEqual(report["mode"], "preflight")
            self.assertEqual([r["status"] for r in report["items"]], ["passed","basic","passed","disabled"])
            audit.assert_called_once_with()
            health.assert_not_called()
            self.assertEqual(run.call_count, 2)
            run.reset_mock()
            run.side_effect = None
            run.return_value = 44
            failed = call("preflight", "--group", "vm", expected=1)["items"]
            self.assertEqual([r["status"] for r in failed], ["failed", "disabled"])
            self.assertIn("review required", failed[0]["detail"])
            run.assert_called_once()
            self.assertEqual(run.call_args.args[1], checks.probe(reviewed, manual=True))
            run.reset_mock()
            result = call("health", "box")
            self.assertEqual(result["mode"], "check")
            self.assertEqual(result["items"][0]["detail"], "reachable only")
            health.assert_called_once()
            run.assert_not_called()
            local.return_value = False
            self.assertEqual(call("preflight", "host", expected=1)["items"][0]["status"], "failed")
            audit.assert_called_once_with()

    def test_preflight_transport_failure_is_unknown(self):
        row = dict(name=SSH.name, status="planned")
        with patch.object(transports, "run", side_effect=transports.TransportError("offline")) as run:
            checks.apply(dict(items=[row]), [SSH])
        run.assert_called_once()
        self.assertEqual((row["status"], row["detail"]), ("unknown", "offline"))

    def test_update_rechecks_after_successful_manual_probe(self):
        guest = replace(SSH, files={"update": "b"*64})
        with patch.object(transports, "run", return_value=0) as direct, patch.object(
                jobs, "dispatch", return_value=44) as dispatch:
            self.assertEqual(checks.guest_check(guest)[0], "passed")
            log = []
            self.assertEqual(jobs.verify(guest, log.append), 44)
            dispatch.assert_called_once()
            self.assertEqual(direct.call_args.args[1], checks.probe(guest, manual=True))
            self.assertEqual(dispatch.call_args.args[1], checks.probe(guest))
            self.assertIn(b"review required", b"".join(log))

    def test_strict_review_precedes_manual_hook(self):
        from updater import review
        with patch.object(review, "inspect", return_value=review.Result(None, (), {})), \
                patch.object(transports, "run", side_effect=AssertionError):
            self.assertEqual(checks.guest_check(replace(LXC, integrity="strict"))[0], "failed")

    def test_invalid_review(self):
        for files in ({"backup":"0"*64},{"update":True},{"update":"0"*64,"../bad":"0"*64}):
            with self.assertRaises(ValueError):
                inventory.validate([inventory.from_row(dict(name="example",id=901,transport="lxc",check_files=files))])

    def test_transports(self):
        for guest in (LXC, SSH, QGA):
            args = checks.probe(guest)
            cmd = transports.command(guest, args, 20)
            if guest == SSH:
                self.assertIn("-oStrictHostKeyChecking=yes", cmd)
                self.assertEqual(shlex.split(cmd[-1]), args)
            else:
                self.assertEqual(cmd[cmd.index("--")+1:],args)
            if guest == QGA:
                self.assertEqual(args[:4],["/usr/sbin/runuser","-u","tester","--"])

    @patch.object(transports.subprocess, "run")
    def test_bad_qga(self, run):
        for reply in ({},{"exited":0},{"exited":1,"exitcode":0,"signal":9},
                      {"exited":1,"exitcode":0,"out-truncated":1},{"exited":1,"exitcode":False}):
            run.return_value = subprocess.CompletedProcess([],0,json.dumps(reply))
            with self.assertRaises(transports.TransportError):
                checks.guest_check(QGA)
        run.return_value = subprocess.CompletedProcess([],0,'{"exited":1,"exitcode":0}')
        self.assertEqual(checks.guest_check(QGA)[0],"passed")

    @patch.object(transports,"run")
    def test_skip(self, run):
        rows = [dict(name=LXC.name,status=status) for status in
                ("disabled","stopped","unknown","blocked","mismatch")]
        checks.apply(dict(items=rows), [LXC])
        run.assert_not_called()

    @patch.object(transports,"run")
    def test_failure_continues(self, run):
        def result(guest, argv, timeout):
            if guest.name == "one":
                raise subprocess.TimeoutExpired("x", 10)
            return 17 if guest.name == "two" else checks.BASIC
        run.side_effect = result
        guests=[replace(LXC,name=n,id=i) for i,n in enumerate(["one","two","three"],900)]
        rows=[dict(name=g.name,status="planned") for g in guests]
        checks.apply(dict(items=rows),guests)
        self.assertEqual([r["status"] for r in rows],["unknown","failed","basic"])
        self.assertEqual(run.call_count,3)

    @patch.object(checks.health,"fetch",return_value=(20,b""))
    @patch.object(cli,"display")
    def test_exit(self, display, host):
        self.assertEqual(cli.main(ROOT,["health","host"]),1)
        host.assert_called_once_with(None)

    def test_local_receipt(self):
        for code, data, expected in [(0,b"", "failed"),(21,b"", "failed"),(124,b"", "failed"),
                                     (0,b"bad", "failed"),(0,None,"passed"),(1,None,"failed")]:
            doc = dict(version=1, ok=code==0, checks=[dict(name="audit",ok=code==0)])
            raw = data if data is not None else json.dumps(doc).encode()
            row = dict(name="host",status="planned")
            with patch.object(checks,"host_check",side_effect=AssertionError), patch.object(
                    transports,"command",side_effect=AssertionError), patch.object(
                    subprocess,"run",return_value=subprocess.CompletedProcess([],code,raw)) as proc:
                checks.apply(dict(items=[row]),[],services=True)
                proc.assert_called_once()
            self.assertEqual(row["status"],expected)
            if data is None:
                self.assertEqual(row["health"],doc)

    @patch.object(transports,"run",return_value=0)
    def test_reviewed(self, run):
        self.assertEqual(checks.guest_check(replace(LXC, files={"update":"0"*64}))[0],"passed")
        run.assert_called_once()

if __name__ == "__main__":
    unittest.main(verbosity=2)
