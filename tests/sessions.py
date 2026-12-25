"""Disposable tmux server and fake trials. Never contact guests."""
import errno
import io
import json
import os
from pathlib import Path
import pty
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from updater import cli, inventory, sessions

class SessionTests(unittest.TestCase):
    def test_no_noninteractive_fallback(self):
        with patch.object(sys.stdin, "isatty", return_value=False), patch.object(sessions, "client") as client:
            with self.assertRaises(ValueError):
                sessions.start(ROOT, [inventory.Guest("demo", 900, "lxc")], "demo")
            client.assert_not_called()

    def test_status_offline(self):
        with patch.object(inventory, "load", side_effect=AssertionError), patch.object(
                sessions, "snapshot", return_value=None), patch.object(sys, "stdout", io.StringIO()) as out:
            self.assertEqual(cli.main(ROOT, ["status", "--json"]), 0)
            self.assertIsNone(json.loads(out.getvalue())["session"])

    def test_attach_cannot_launch(self):
        with patch.object(sessions, "interactive"), patch.dict(os.environ, TMUX=""), patch.object(
                sessions, "snapshot", return_value=None), patch.object(sessions, "client") as client:
            self.assertEqual(sessions.attach(), 1)
            client.assert_not_called()

    def test_unknown_target(self):
        with patch.object(sessions, "interactive"), patch.object(sessions, "client") as client:
            with self.assertRaises(ValueError):
                sessions.start(ROOT, [], "unknown")
            client.assert_not_called()

    def test_nonzero_handoff_does_not_query_exiting_server(self):
        with patch.object(subprocess, "call", return_value=17) as client, patch.object(
                sessions, "snapshot", side_effect=AssertionError):
            self.assertEqual(sessions.client(["attach-session"]), 17)
            client.assert_called_once()

    def test_clean_detach_rechecks_only_the_snapshot(self):
        for state, expected in ((None, 0), (dict(phase="running"), 75),
                                (dict(phase="finished", exit_code=17), 17)):
            with patch.object(subprocess, "call", return_value=0) as client, patch.object(
                    sessions, "snapshot", side_effect=[ValueError("server exiting"), state]):
                self.assertEqual(sessions.client(["attach-session"]), expected)
                client.assert_called_once()
        with patch.object(subprocess, "call", return_value=0), patch.object(
                sessions, "snapshot", side_effect=ValueError("unavailable")) as query:
            with self.assertRaises(ValueError):
                sessions.client(["attach-session"])
            self.assertEqual(query.call_count, 2)

    def test_real_detach_reconnect_and_finish(self):
        self.reconnect(("demo",), "demo")

    def test_combined_detach(self):
        self.reconnect((), "combined")

    def test_host_detach_keeps_original_selection(self):
        self.reconnect(("host",), "host")

    def test_batch_detach_keeps_original_selection(self):
        self.reconnect(("other","demo"), "guests")

    def reconnect(self, names, expected):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        work = Path(tmp.name)
        cmd = ["/usr/bin/tmux", "-S", str(work/"socket"), "-f", "/dev/null"]
        def tmux(*args):
            return subprocess.run([*cmd, *args], capture_output=True, timeout=5)
        self.addCleanup(tmux, "kill-server")
        def wait_for(predicate):
            end = time.monotonic() + 6
            while time.monotonic() < end:
                if predicate():
                    return
                time.sleep(.05)
            self.fail((sessions.snapshot(), tmux("capture-pane", "-p").stdout))
        # Override only the worker body. A real client and server handle the pty.
        (work/"updater").mkdir()
        (work/"updater/sessions.py").write_text(f"""
import sys
from pathlib import Path
sys.path.insert(0, {str(ROOT)!r})
from updater import cli, sessions
def fake(root, args, managed):
    assert managed and args[0] == "update"
    with open({str(work/'starts')!r}, 'a') as f:
        print(*args[1:], file=f)
    input('confirm')
    sessions.phase('running')
    input('finish')
    return 17
cli.main = fake
sys.exit(sessions.worker(None, *sys.argv[1:]))
""")
        def connect(*targets, attach=False):
            pid, fd = pty.fork()
            if pid == 0:
                try:
                    os.environ["TERM"] = "xterm"
                    guests = [inventory.Guest(n, i, "lxc") for i,n in enumerate(("demo","other"),900)]
                    args = ["attach"] if attach else ["update", *targets]
                    with patch.object(inventory, "load", return_value=guests):
                        rc = cli.main(work, args)
                    os._exit(rc)
                except BaseException:
                    os._exit(99)
            self.addCleanup(os.close, fd)
            return pid, fd
        def joined(client, expected):
            pid, fd = client
            statuses = []
            # Drain the pseudo-terminal as a real terminal would, including
            # while the client flushes its final screen on exit.
            os.set_blocking(fd, False)
            output = b""
            def done():
                nonlocal output
                try:
                    output = (output + os.read(fd, 8192))[-1024:]
                except OSError as error:
                    # No data yet, or the peer has closed the terminal.
                    if error.errno not in (errno.EAGAIN, errno.EIO):
                        raise
                child, status = os.waitpid(pid, os.WNOHANG)
                if child:
                    statuses.append(os.waitstatus_to_exitcode(status))
                return child
            wait_for(done)
            if statuses != [expected]:
                self.fail(f"client exit {statuses}, expected {expected}, PTY {output!r}")
        with patch.object(sessions, "TMUX", cmd), patch.dict(
                os.environ, TMUX="", HOME=tmp.name, SHELL="/usr/bin/false"):
            self.assertIsNone(sessions.snapshot())
            a = connect(*names)
            wait_for(lambda: (sessions.snapshot() or {}).get("phase") == "confirm" and (work/"starts").exists())
            tmux("send-keys","Enter")
            wait_for(lambda: sessions.snapshot()["phase"] == "running")
            tmux("detach-client","-s","trial")
            joined(a, 75)
            self.assertEqual(sessions.snapshot()["attached"],0)
            b = connect("other")
            wait_for(lambda: sessions.snapshot()["attached"] == 1)
            self.assertEqual(sessions.snapshot()["target"],expected)
            tmux("send-keys","Enter")
            wait_for(lambda: sessions.snapshot()["phase"] == "finished")
            self.assertEqual(sessions.snapshot()["exit_code"],17)
            tmux("detach-client","-s","trial")
            joined(b, 17)
            c = connect(attach=True)
            wait_for(lambda: sessions.snapshot()["attached"] == 1)
            tmux("send-keys","Enter")
            joined(c, 17)
            wait_for(lambda: sessions.snapshot() is None)
            self.assertEqual((work/"starts").read_text().splitlines(), [" ".join(names)])

if __name__ == "__main__":
    unittest.main(verbosity=2)
