"""Exercise the real CLI entry point with synthetic inventory and no live jobs."""
import json
import os
from pathlib import Path
import pty
import runpy
import socket
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def fixture():
    sys.path.insert(0, str(ROOT))
    from updater import checks, history, inventory, pending, planner, postboot, sessions, single

    def forbidden(*args, **kwargs):
        raise AssertionError("unexpected dispatch or external command")

    subprocess.Popen = sessions.client = single.run_targets = forbidden
    sessions.snapshot = lambda: dict(target="demo", phase="running", attached=1, exit_code=None)
    history.records = lambda base: []
    postboot.files = lambda: []
    pending.observe = lambda guest: dict(pending.unavailable(), at="2025-01-01T00:00:00+00:00")
    checks._check = lambda row, *a, **kw: row.update(status="passed")
    inventory.load = lambda path: [inventory.Guest("demo", 900, "lxc")]
    planner.resources = lambda: [dict(vmid=900, name="demo", type="lxc",
                                      node=socket.gethostname().split(".")[0], status="running")]
    del sys.argv[1]
    runpy.run_path(str(ROOT/"bin/labctl"), run_name="__main__")


def invoke(*args, stdout=subprocess.PIPE, stdin=None):
    return subprocess.run([sys.executable, "-IB", __file__, "--fixture", *args],
                          input=b"y\n" if stdin is None else None, stdin=stdin,
                          stdout=stdout, stderr=subprocess.PIPE, timeout=10,
                          env=dict(PATH="/usr/bin:/bin", TERM="xterm", LABCTL_NO_UPDATE_CHECK="1"))


class OutputTests(unittest.TestCase):
    def test_reports(self):
        for args in (["list"], ["plan"], ["preflight"], ["health"], ["pending"], ["history"],
                     ["history", "--boots"], ["status"]):
            for flags in ([], ["--json"]):
                with self.subTest(args=args, flags=flags), tempfile.TemporaryFile() as output:
                    piped = invoke(*args, *flags)
                    saved = invoke(*args, *flags, stdout=output)
                    output.seek(0)
                    self.assertEqual(output.read(), piped.stdout)
                    for result in (piped, saved):
                        self.assertEqual(result.returncode, int(args == ["pending"]), result.stderr)
                        self.assertEqual(result.stderr, b"")
                    self.assertTrue(piped.stdout.strip())
                    self.assertNotIn(b"\x1b", piped.stdout)
                    self.assertNotIn(b"\r", piped.stdout)
                    if flags:
                        json.loads(piped.stdout)

    def test_diagnostic_is_separate(self):
        result = invoke("plan", "unknown", "--json")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, b"")
        self.assertIn(b"unknown", result.stderr.lower())

    def test_closed_reader(self):
        # Close before launching so the result cannot depend on pipe capacity.
        for args in (["status", "--json"], ["pending"], ["--help"]):
            with self.subTest(args=args):
                reader, writer = os.pipe()
                os.close(reader)
                with os.fdopen(writer, "wb") as pipe:
                    result = invoke(*args, stdout=pipe)
                self.assertEqual(result.stderr, b"")
                self.assertEqual(result.returncode, 141)

    def test_redirected_confirmation_or_output_cannot_start_or_attach(self):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        for args in (["update"], ["update", "demo"], ["attach"]):
            for streams in (dict(stdout=slave), dict(stdin=slave)):
                with self.subTest(args=args, streams=streams):
                    result = invoke(*args, **streams)
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn(b"interactive terminal", result.stderr)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--fixture"]:
        fixture()
    else:
        unittest.main()
