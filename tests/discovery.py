"""Run discovery on synthetic trees with no live transports or maintenance."""
from dataclasses import replace
import json
import os
from pathlib import Path
import shlex
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from updater import capture_policy, discovery, footprint, guest_discovery as probe, inventory, trust


class Discovery(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.layout = footprint.load()
        self.root = self.layout.code_root[1:]
        self.tree = self.base/self.root
        self.tree.mkdir(parents=True)
        self.update = self.tree/"update"
        self.update.write_text("#!/bin/sh\necho never-run > marker\n")
        self.update.chmod(0o755)
        self.guest = inventory.Guest("web", 901, "lxc")
        self.policy = capture_policy.resolve({}, ["web"])["web"]
        self.rows = [dict(vmid=901, name="web", node=socket.gethostname().split(".")[0],
                          type="lxc", status="running")]
        self.enterContext(patch.object(discovery.planner, "resources", return_value=self.rows))
        self.enterContext(patch.object(probe, "BASE", str(self.base)))
        self.rules = {}
        exec(trust.PARENTS, self.rules)
        self.rules["owner"] = os.getuid()

    def scan(self, extra=()):
        state, rows = probe.scan(self.root, set(extra), self.rules["safe_directory"], self.rules["safe_file"])
        return state, dict(rows)

    def fixture(self, cmd, emit, timeout):
        if cmd[0].endswith("ssh"):
            argv = shlex.split(cmd[-1])
        else:
            argv = cmd[cmd.index("--")+1:]
        agent = cmd[0].endswith("qm")
        if agent:
            self.assertEqual(argv[:4], ["/usr/sbin/runuser", "-u", "operator", "--"])
            argv = argv[4:]
        self.assertNotIn("/usr/bin/sudo", argv)
        code, request = argv[-2:]
        code = code.replace("owner = 0", f"owner = {os.getuid()}")
        code = code.replace('BASE = "/"', f"BASE = {str(self.base)!r}")
        proc = subprocess.run([sys.executable, "-ISB", "-c", code, request], cwd=self.base,
                              capture_output=True, timeout=5, check=True)
        self.assertNotIn(b"never-run", proc.stdout)
        payload = proc.stdout
        if agent:
            payload = json.dumps({"exited":1,"exitcode":0,"out-data":payload.decode()}).encode()
        emit(payload[:10])
        emit(payload[10:])
        return 0

    def test_routes_and_scope(self):
        (self.tree/"cache").mkdir()
        (self.tree/"cache/job").write_text("helper")
        (self.tree/".env").write_text("never-run")
        (self.base/"etc").mkdir()
        (self.base/"etc/other").write_text("never-run")
        (self.base/"etc/extra").write_text("setting")
        config = {"capture":{"include":["/etc/extra"],"exclude":["cache/", "update"]},
                  "guests":{"web":{"capture":{"include":[self.layout.code_root+"/cache/job"]}}}}
        policy = capture_policy.resolve(config, ["web"])["web"]
        for route in ("lxc", "ssh", "qga"):
            guest = replace(self.guest, transport=route, user="operator", address="192.0.2.1")
            self.rows[0]["type"] = "lxc" if route == "lxc" else "qemu"
            with patch.object(discovery.execution, "stream", self.fixture):
                report = discovery.discover(guest, policy)
            self.assertEqual(report.state, "complete")
            entries = {e.path:e for e in report.entries}
            self.assertEqual(list(entries), sorted(entries))
            self.assertNotIn("etc/other", entries)
            self.assertTrue(entries["etc/extra"].candidate)
            self.assertTrue(entries[self.root+"/cache/job"].candidate)
            self.assertFalse(entries[self.root+"/update"].candidate)
            self.assertEqual(entries[self.root+"/update"].mode, 0o755)
            self.assertEqual(len(entries[self.root+"/update"].sha256), 64)
            self.assertEqual(entries[self.root+"/.env"].state, "excluded")
            self.assertIsNone(entries[self.root+"/.env"].sha256)
            self.assertEqual(entries[self.root+"/health"].state, "absent")
            self.assertFalse((self.base/"marker").exists())

    def test_missing_root_and_exact_directories(self):
        self.tree.rename(self.base/"parked")
        (self.base/"etc").mkdir()
        (self.base/"etc/child").touch()
        _, rows = self.scan(["etc", self.root+"/update"])
        self.assertEqual(rows["etc"], ["unsafe"])
        self.assertNotIn("etc/child", rows)
        self.assertEqual(rows[self.root+"/update"], ["absent"])

    def test_non_executable_and_private(self):
        self.update.chmod(0o644)
        (self.tree/".ssh").mkdir()
        (self.tree/".ssh/config").touch()
        with patch.object(discovery.execution, "stream", self.fixture):
            report = discovery.discover(self.guest, self.policy)
        entries = {e.path:e for e in report.entries}
        self.assertEqual(report.state, "incomplete")
        self.assertEqual(entries[self.root+"/update"].state, "unsafe")
        self.assertNotIn(self.root+"/.ssh/config", entries)

    def test_unsafe(self):
        (self.tree/"link").symlink_to(self.base)
        os.mkfifo(self.tree/"pipe")
        (self.tree/"bad").mkdir()
        (self.tree/"bad").chmod(0o777)
        (self.tree/"bad"/"nested").touch()
        os.link(self.update, self.tree/"alias")
        (self.base/"external").symlink_to(self.tree)
        with patch.object(discovery.execution, "stream", self.fixture):
            report = discovery.discover(self.guest, self.policy)
        self.assertEqual(report.state, "incomplete")
        _, rows = self.scan(["external/update", self.root+"/bad/nested"])
        for name in ("link", "pipe", "update", "alias", "bad", "bad/nested"):
            self.assertEqual(rows[self.root+"/"+name], ["unsafe"])
        self.assertEqual(rows["external/update"], ["unsafe"])
        self.rules["owner"] += 1
        self.assertEqual(self.scan()[1][self.root], ["unsafe"])

    def test_changed_and_denied(self):
        real = probe.digest
        def swap(*args):
            self.update.rename(self.base/"old")
            self.update.write_text("replacement")
            return real(*args)
        with patch.object(probe, "digest", side_effect=swap):
            self.assertEqual(self.scan()[1][self.root+"/update"], ["changed"])
        with patch.object(probe, "digest", side_effect=PermissionError):
            self.assertEqual(self.scan()[1][self.root+"/update"], ["inaccessible"])

    def test_limits(self):
        (self.tree/"second").write_text("another")
        for limit in ("MAX_FILE", "MAX_TOTAL", "MAX_ENTRIES", "MAX_DEPTH"):
            with patch.object(probe, limit, 0):
                self.assertEqual(self.scan(), ("limit", {}))

    def test_untrusted_reply(self):
        path = self.root+"/update"
        row = [path, ["ok", 0o755, 15, "0"*64]]
        for rows in ([row, row], [row, ["etc/other", ["absent"]]],
                     [[path, ["ok", 0o755, 15, "secret"]]], [[path, ["ok", 0o777, 15, "a"*64]]]):
            with self.assertRaises(ValueError):
                discovery._decode(json.dumps(["done", rows]).encode(), self.policy,
                                  self.root, {path}, {path})

    def test_offline_and_truncation(self):
        with patch.object(discovery.execution, "stream") as stream:
            self.rows[0]["status"] = "stopped"
            self.assertEqual(discovery.discover(self.guest, self.policy).state, "offline")
            stream.assert_not_called()
            self.rows[0]["status"] = "running"
            for data, expected in [(b'["done",', "invalid"), (b'["done",[]]', "invalid"),
                                   (b'["done",[["../file",["absent"]]]]', "invalid"),
                                   (b"x"*(discovery.REPLY_LIMIT+1), "limit")]:
                stream.side_effect = lambda cmd, emit, timeout: emit(data) or 0
                self.assertEqual(discovery.discover(self.guest, self.policy).state, expected)
            stream.side_effect = subprocess.TimeoutExpired("probe", 1)
            self.assertEqual(discovery.discover(self.guest, self.policy).state, "timeout")
            self.rows[0]["type"] = "qemu"
            stream.side_effect = lambda cmd, emit, timeout: emit(
                b'{"exited":1,"exitcode":0,"out-truncated":true}') or 0
            self.assertEqual(discovery.discover(replace(self.guest, transport="qga"), self.policy).state,
                             "unavailable")


if __name__ == "__main__":
    unittest.main()
