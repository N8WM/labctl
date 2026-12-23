"""Isolated receipt, transport and wrapper contract tests."""
from contextlib import ExitStack
import hashlib
import io
import threading
import json
import runpy
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from updater import footprint, guest_prepare as helper, inventory, jobs, preparation, planner, execution, trust

LAYOUT = footprint.load()
ZERO = dict(added=0, upgraded=0, names=[], archive_bytes=0)
TOKEN = "a"*64


class Receipts(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.base = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.wrapper = self.base/"update"
        self.wrapper.write_text("fixture")
        self.digest = hashlib.sha256(self.wrapper.read_bytes()).hexdigest()
        self.lists = self.base/"lists"
        self.lists.mkdir()
        self.state = self.base/"state"
        for k,v in dict(CONFIG=(self.wrapper,), INPUTS=(self.lists,), WRAPPER=self.wrapper, STATE=self.state).items():
            stack.enter_context(patch.object(helper,k,v))
        self.refresh = stack.enter_context(patch.object(helper,"refresh"))
        self.simulate = stack.enter_context(patch.object(helper,"simulate",return_value=ZERO))

    def test_round_trip_through_real_host_and_guest_logic(self):
        guest = inventory.Guest("demo", 991, "lxc", fresh_preview=True, files={"update": self.digest})
        calls = []
        def transport(argv, **kwargs):
            self.assertEqual(argv[-3:], [LAYOUT.prepare,"prepare",self.digest])
            calls.append("prepare")
            reply = helper.prepare(argv[-1])
            return subprocess.CompletedProcess(argv,0,json.dumps(reply).encode())
        def dispatch(target, argv, emit, timeout):
            self.assertEqual(target,guest)
            self.assertEqual(argv[-3:-1],[LAYOUT.update,"--prepared"])
            helper.consume(argv[-1])
            calls.append("application")
            return 0
        with patch.object(subprocess,"run",side_effect=transport), patch.object(jobs,"dispatch",side_effect=dispatch):
            estimate, token = preparation.fresh(guest)
            self.assertEqual(estimate,ZERO)
            self.assertEqual(jobs.upgrade(guest,lambda data:None,receipt=token),0)
            self.assertFalse((self.state/"receipt").exists())
            self.assertEqual(calls,["prepare","application"])
            self.refresh.assert_called_once()
            self.simulate.assert_called_once()

    def test_wrapper_refresh_count_across_phases(self):
        log = self.base/"actions"
        consumer = self.base/"consume.py"
        consumer.write_text(f"""import sys
from pathlib import Path
sys.path.insert(0, {str(ROOT)!r})
from updater import guest_prepare as helper
base = Path(__file__).parent
helper.STATE = base/'state'
helper.WRAPPER = base/'update'
helper.CONFIG = (helper.WRAPPER,)
helper.INPUTS = (base/'lists',)
helper.consume(sys.argv[2])
""")
        snippet = (ROOT/"updater/guest/refresh.sh").read_text()
        self.assertIn(LAYOUT.prepare, snippet)
        self.wrapper.write_text('set -euo pipefail\n'
                                'apt_command() { echo "${!#}" >> "$LOG"; }\n'
                                + snippet.replace(LAYOUT.prepare, '"$PYTHON" -IB "$CONSUMER"')
                                + '\napt_command upgrade\n')
        digest = hashlib.sha256(self.wrapper.read_bytes()).hexdigest()
        self.refresh.side_effect = lambda: log.write_text(log.read_text()+"update\n")
        def run(*args):
            return subprocess.run(["/bin/bash", str(self.wrapper), *args],
                                  env=dict(LOG=str(log), PYTHON=sys.executable, CONSUMER=str(consumer)),
                                  input=b"", capture_output=True, timeout=10)
        for mode in ("standalone", "cached", "fresh"):
            with self.subTest(mode=mode):
                log.write_text("")
                args = ()
                if mode == "cached":
                    helper.simulate()
                if mode == "fresh":
                    args = ("--prepared", helper.prepare(digest)["token"])
                    self.assertEqual(log.read_text(), "update\n")
                result = run(*args)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(log.read_text(), "update\nupgrade\n")
        self.assertNotEqual(run(*args).returncode, 0)
        self.assertNotEqual(run("--prepared", "invalid").returncode, 0)
        self.assertEqual(log.read_text(), "update\nupgrade\n")

    def test_only_once(self):
        ticket = helper.prepare(self.digest)
        self.assertNotIn(ticket["token"], (self.state/"receipt").read_text())
        helper.consume(ticket["token"])
        with self.assertRaises(FileNotFoundError):
            helper.consume(ticket["token"])
        self.refresh.assert_called_once()
        self.simulate.assert_called_once()

    def test_failed_refresh_revokes_previous(self):
        ticket = helper.prepare(self.digest)
        self.refresh.side_effect = subprocess.CalledProcessError(100,"fixture")
        with self.assertRaises(subprocess.CalledProcessError):
            helper.prepare(self.digest)
        with self.assertRaises(FileNotFoundError):
            helper.consume(ticket["token"])
        self.simulate.assert_called_once()

    def test_wrong_revision(self):
        with self.assertRaises(ValueError):
            helper.prepare("0"*64)
        self.refresh.assert_not_called()

    def test_changed_after_confirmation(self):
        for file in (self.lists/"newindex",self.wrapper):
            ticket = helper.prepare(self.digest)
            file.write_text("changed")
            with self.assertRaises(ValueError):
                helper.consume(ticket["token"])
            self.assertFalse((self.state/"receipt").exists())

    def test_changed_during_simulation(self):
        self.simulate.side_effect = lambda: (self.lists/"new").touch()
        with self.assertRaises(ValueError):
            helper.prepare(self.digest)
        self.assertFalse((self.state/"receipt").exists())

    def test_old_session_cannot_consume_new_receipt(self):
        old = helper.prepare(self.digest)
        new = helper.prepare(self.digest)
        with self.assertRaises(ValueError):
            helper.consume(old["token"])
        helper.consume(new["token"])

    def test_private_state_required(self):
        self.state.mkdir()
        self.state.chmod(0o755)
        with self.assertRaises(ValueError):
            helper.prepare(self.digest)
        self.refresh.assert_not_called()


class BatchPreview(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        lock = Path(stack.enter_context(tempfile.TemporaryDirectory()))/"lock"
        stack.enter_context(patch.object(jobs,"LOCK",lock))
        self.out = stack.enter_context(patch.object(sys,"stdout",io.StringIO()))
        stack.enter_context(patch.object(sys.stdin,"isatty",return_value=True))
        stack.enter_context(patch.object(self.out,"isatty",return_value=True))
        self.answer = stack.enter_context(patch("builtins.input",return_value=""))
        self.guests = [inventory.Guest(f"demo{i}",900+i,"lxc",actions=["Refresh app"],
                                      fresh_preview=i==0, files={"update":"1"*64} if i==0 else {})
                       for i in range(4)]
        node = planner.socket.gethostname().split(".")[0]
        rows = [dict(vmid=g.id,name=g.name,node=node,type="lxc",status="running") for g in self.guests]
        self.resources = stack.enter_context(patch.object(planner,"resources",return_value=rows))
        self.plan = planner.plan(self.guests,["guests"])
        from updater import review
        self.inspect = stack.enter_context(patch.object(review, "inspect", return_value=review.Result("a"*64, (), {})))
        self.fresh = stack.enter_context(patch.object(preparation,"fresh",return_value=(ZERO,TOKEN)))
        self.cached = stack.enter_context(patch.object(preparation.apt_preview,"probe",return_value=ZERO))
        stack.enter_context(patch.object(jobs,"dispatch",side_effect=AssertionError))

    def review(self):
        return preparation.review_batch(self.plan,self.guests)

    def test_redirected_input_never_prepares(self):
        with patch.object(sys.stdin,"isatty",return_value=False), self.assertRaises(ValueError):
            self.review()
        self.fresh.assert_not_called()
        self.cached.assert_not_called()
        self.answer.assert_not_called()

    def test_details_reuse_the_same_preview(self):
        self.answer.side_effect = ["d", ""]
        self.assertEqual(self.review(), [])
        self.assertEqual(self.answer.call_count, 2)
        self.fresh.assert_called_once()
        self.assertEqual(self.cached.call_count, 3)
        self.assertIn("APT archives", self.out.getvalue())
        self.assertNotIn(TOKEN, self.out.getvalue())

    def test_compact_counts_and_shared_scope(self):
        self.cached.return_value = dict(ZERO, upgraded=5, added=2, names=["a", "b"])
        self.review()
        text = self.out.getvalue()
        self.assertEqual(text.count("Refresh app"), 1)
        self.assertIn("~5 +2", text)
        self.assertNotIn("APT archives", text)

    def test_batch_defaults_to_no(self):
        self.assertEqual(self.review(),[])
        self.answer.assert_called_once()
        self.assertIn("[y/N]",self.answer.call_args.args[0])
        self.assertNotIn(TOKEN,self.out.getvalue())
        self.fresh.assert_called_once()
        self.assertEqual(self.cached.call_count,3)

    def test_skipped_guests_excluded_from_one_batch_decision(self):
        self.plan["items"][1]["status"]="stopped"
        self.plan["items"][3]["status"]="disabled"
        self.answer.side_effect = ["invalid","y"]
        approved=self.review()
        self.assertEqual([r.guest.name for r in approved],["demo0","demo2"])
        self.assertIn("[y/N]",self.answer.call_args.args[0])
        self.assertEqual(self.answer.call_count,2)
        self.fresh.assert_called_once()
        self.cached.assert_called_once()
        self.assertEqual(approved[0].receipt,TOKEN)
        self.assertNotIn(TOKEN,repr(approved))
        self.assertIn("Refresh app",self.out.getvalue())

    def test_one_confirmation_covers_all_eligible_guests(self):
        calls = []
        def answer(prompt):
            self.assertIn("[y/N]",prompt)
            self.assertIn("4 guests",prompt)
            for g in self.guests:
                self.assertIn(g.name, self.out.getvalue())
            return "yes"
        self.answer.side_effect = answer
        approved = self.review()
        def simulate(guest, emit):
            calls.append(guest)
            return 0
        result = execution.batch(self.plan, [item.guest for item in approved],
                                 lock_path=jobs.LOCK, job=simulate, emit=lambda *_: None,
                                 stop_requested=lambda: False, resources=self.resources)
        self.assertTrue(result["ok"])
        self.assertEqual(calls, self.guests)
        self.answer.assert_called_once()

    def test_batch_with_one_eligible_guest_still_defaults_to_no(self):
        for item in self.plan["items"][1:]:
            item["status"]="stopped"
        self.assertEqual(self.review(),[])
        self.answer.assert_called_once()
        self.assertIn("1 guest)",self.answer.call_args.args[0])
        self.assertIn("[y/N]",self.answer.call_args.args[0])

    def test_empty_batch_does_not_prompt(self):
        for item in self.plan["items"]:
            item["status"]="stopped"
        self.assertEqual(self.review(),[])
        self.answer.assert_not_called()

    def test_busy_or_bad_plan_never_prepares(self):
        with execution.exclusive(jobs.LOCK), self.assertRaises(BlockingIOError):
            self.review()
        self.plan["items"][-1]["status"]="unknown"
        with self.assertRaises(ValueError):
            self.review()
        self.fresh.assert_not_called()
        self.cached.assert_not_called()
        self.answer.assert_not_called()

    def test_review_inventory_never_authorizes_fresh_refresh(self):
        def inspect(g, *, resources):
            from updater import review
            self.assertEqual(planner.decision(g, resources(), self.plan["node"]), "planned")
            if g.fresh_preview:
                self.resources.return_value = [dict(r, name="replacement") if r["vmid"] == g.id else r
                                               for r in self.resources.return_value]
            return review.Result("a"*64, (), {})
        self.inspect.side_effect = inspect
        with self.assertRaisesRegex(ValueError, "preparation incomplete"):
            self.review()
        self.fresh.assert_not_called()
        self.answer.assert_not_called()

    def test_changed_eligibility_blocks_confirmation(self):
        self.resources.return_value[0]["status"]="stopped"
        with self.assertRaises(ValueError):
            self.review()
        self.fresh.assert_not_called()
        self.answer.assert_not_called()
        self.assertIn("Failed or unverified",self.out.getvalue())

    def test_concurrent_workers_and_release_before_prompt(self):
        gate = threading.Barrier(2,timeout=5)
        def estimate(g,node,snapshot):
            gate.wait()
            return ZERO, TOKEN if g.fresh_preview else None
        def answer(prompt):
            with execution.exclusive(jobs.LOCK):
                return "yes"
        self.answer.side_effect=answer
        with patch.object(preparation,"_estimate",side_effect=estimate), patch.object(
                preparation,"ThreadPoolExecutor",wraps=preparation.ThreadPoolExecutor) as pool:
            self.assertEqual([r.guest for r in self.review()],self.guests)
            pool.assert_called_once_with(max_workers=4)


class Routing(unittest.TestCase):
    def test_staged_helper_binds_to_its_own_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            final = base/"labctl"
            stage = base/"staging"
            (stage/"lib").mkdir(parents=True)
            path = stage/"lib"/"guest_prepare.py"
            path.write_bytes(Path(helper.__file__).read_bytes())
            stage.rename(final)
            installed = runpy.run_path(str(final/"lib"/path.name))
            self.assertEqual(installed["WRAPPER"], final/"update")
            self.assertEqual(installed["PROBE"], final/"lib"/"apt_probe.py")
            self.assertIn(final/"update", installed["CONFIG"])
            self.assertIn(installed["PROBE"], installed["CONFIG"])
            self.assertIn(final/"lib"/path.name, installed["CONFIG"])

    def test_all_routes_use_only_the_guest_tree(self):
        for route in ("lxc", "ssh", "qga"):
            for enrolled in (False, True):
                guest = inventory.Guest("demo", 991, route, user="tester",
                                        files={"update":"a"*64, "backup":"b"*64} if enrolled else {},
                                        fresh_preview=enrolled)
                expected = [LAYOUT.update]
                if enrolled:
                    expected += [LAYOUT.code_root+"/backup", LAYOUT.prepare, LAYOUT.probe]
                with patch.object(jobs, "dispatch", return_value=0) as dispatch:
                    jobs.upgrade(guest, None, receipt=TOKEN if enrolled else None)
                for argv in (jobs.checks.probe(guest), dispatch.call_args.args[1]):
                    files, _, hook = json.loads(argv[argv.index(trust.GUARD)+1])
                    self.assertEqual([row[0] for row in files], expected + ([LAYOUT.preflight] if hook else []))
                    self.assertIn("/usr/local/libexec/labctl/update", argv)
                    self.assertNotIn("/usr/local/bin/update", " ".join(argv))

    def test_prepare_is_a_different_executable(self):
        for route in ("lxc","ssh","qga"):
            guest=inventory.Guest("demo",991,route,user="account" if route!="lxc" else "",
                                  address="192.0.2.1" if route=="ssh" else "",fresh_preview=True, files={"update":"1"*64})
            reply=json.dumps(dict(estimate=ZERO,token=TOKEN))
            if route=="qga":
                reply=json.dumps({"exited":1,"exitcode":0,"out-data":reply})
            with patch.object(subprocess,"run",return_value=subprocess.CompletedProcess([],0,reply.encode())) as run:
                self.assertEqual(preparation.fresh(guest),(ZERO,TOKEN))
                argv=run.call_args.args[0]
                self.assertIn(LAYOUT.prepare," ".join(argv))
                self.assertIn(jobs.trust.GUARD.splitlines()[1]," ".join(argv))
                self.assertNotIn(LAYOUT.update,argv[-3:])
                self.assertEqual("sudo" in " ".join(argv),route!="lxc")
            with patch.object(jobs,"dispatch",return_value=0) as dispatch:
                jobs.upgrade(guest,lambda b:None,receipt=TOKEN)
                argv = dispatch.call_args.args[1]
                if route == "lxc":
                    self.assertEqual(argv[-3:], [LAYOUT.update,"--prepared",TOKEN])
                else:
                    self.assertEqual(argv[-2:], [LAYOUT.update,"--prepared"])
                    self.assertNotIn(TOKEN,argv[argv.index("/usr/bin/sudo"):])
                    # Substitute a harmless reader for the privileged command.
                    pipe = argv[argv.index("prepared")-3:argv.index("prepared")+2]
                    self.assertEqual(subprocess.check_output([*pipe, "/bin/cat"]), (TOKEN+"\n").encode())

    def test_reject_invalid_or_missing_proof(self):
        guest=inventory.Guest("demo",991,"lxc",fresh_preview=True)
        with patch.object(jobs,"dispatch") as call:
            for receipt in (None,"", "abc", "0"*65):
                with self.assertRaises(ValueError):
                    jobs.upgrade(guest,None,receipt=receipt)
            call.assert_not_called()
        with patch.object(subprocess,"run", return_value=subprocess.CompletedProcess([],0,b"{}")) as run:
            with self.assertRaises(ValueError):
                preparation.fresh(guest)
            run.assert_called_once()

    def test_dispatch_into_refresh_snippet(self):
        snippet = (ROOT/"updater/guest/refresh.sh").read_text().replace(LAYOUT.prepare,"check_receipt")
        src = 'set -eu\ncheck_receipt() { test "$1" = consume && test "$2" = "$EXPECTED"; }\n' + snippet
        for route in ("lxc", "ssh", "qga"):
            guest = inventory.Guest("demo",991,route,user="operator",fresh_preview=True,files={"update":"b"*64})
            with patch.object(jobs, "dispatch", return_value=0) as dispatch:
                jobs.upgrade(guest, None, receipt=TOKEN)
            argv = dispatch.call_args.args[1]
            wrapper = ["/bin/bash","-c",src,"update"]
            if route == "lxc":
                command = wrapper + argv[-2:]
            else:
                pos = argv.index("prepared")
                command = argv[pos-3:pos+2] + wrapper + [argv[-1]]
            result = subprocess.run(command, stdin=subprocess.DEVNULL, env={"EXPECTED":TOKEN},
                                    capture_output=True, timeout=5)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_wrapper_refresh_step(self):
        # Exercise only the development snippet with stub commands.
        snippet=(ROOT/"updater/guest/refresh.sh").read_text().replace(LAYOUT.prepare,"check_receipt")
        src = """set -euo pipefail
apt_command() { echo refresh; }
check_receipt() { echo consume; test "$2" = "$EXPECTED"; }
""" + snippet + '\necho application'
        # An absent VM receipt is EOF, even when the installer has a live terminal.
        for args, data, code, lines in [
            ([], "", 0, ["refresh", "application"]),
            (["--prepared", TOKEN], "", 0, ["consume", "application"]),
            (["--prepared", "0"*64], "", 1, ["consume"]),
            (["--prepared"], TOKEN + "\n", 0, ["consume", "application"]),
            (["--prepared"], "", 2, []),
            (["--prepared"], "\n", 2, []),
            (["--bad"], "", 2, []),
        ]:
            with self.subTest(args=args, data=data):
                result = subprocess.run(["/bin/bash", "-c", src, "fixture", *args],
                                        env={"EXPECTED": TOKEN}, input=data,
                                        capture_output=True, text=True, timeout=5)
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertEqual(result.stdout.splitlines(), lines)

if __name__=="__main__":
    unittest.main(verbosity=2)
