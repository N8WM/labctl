"""Run discovery on synthetic trees with no live transports or maintenance."""
from dataclasses import replace
from threading import Barrier
import io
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
from updater import review, capture, health, health_mirror, mirror, paths, capture_policy, discovery, footprint, guest_discovery as probe, inventory, trust


class Fixture(unittest.TestCase):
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


class Discovery(Fixture):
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


class Review(Fixture):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(discovery.execution, "stream", side_effect=self.fixture))
        self.enterContext(patch.object(mirror, "git", side_effect=AssertionError))
        self.dirty = self.base/"dirty"
        self.dirty.mkdir()
        self.enterContext(patch.object(paths, "MIRROR", self.dirty))
        (self.dirty/"update").write_text("private changes")

    def test_overlapping_review_reads(self):
        guests = [replace(self.guest, name=f"web{i}", id=901+i) for i in range(4)]
        rows = [dict(self.rows[0], name=g.name, vmid=g.id) for g in guests]
        plan = dict(node=rows[0]["node"], items=[
            dict(name=g.name, id=g.id, transport=g.transport, status="planned") for g in guests])
        # Keep the first query open until all peers have joined, without sleeps.
        joined = Barrier(len(guests), timeout=5)
        class Request(review.Future):
            def result(self, timeout=None):
                if not self.done():
                    joined.wait()
                return super().result(timeout=5)

        def read():
            joined.wait()
            return rows

        with patch.object(review, "Future", Request), patch.object(
                review.planner, "resources", side_effect=read) as query, patch.object(
                sys, "stdout", io.StringIO()), patch.object(
                review.settings, "limits", return_value=review.settings.Limits(preparation=4)):
            results = review.gate(plan, guests)
            query.assert_called_once()
            self.assertEqual(set(results), {g.name for g in guests})
            self.assertEqual(discovery.execution.stream.call_count, 4)

            rows[1]["name"] = "replacement"
            rows[2]["status"] = "stopped"
            with self.assertRaisesRegex(ValueError, "Review blocked"):
                review.gate(plan, guests)
            self.assertEqual(query.call_count, 2)
            self.assertEqual(discovery.execution.stream.call_count, 6)

            def unavailable():
                joined.wait()
                raise OSError("unavailable")
            query.side_effect = unavailable
            with self.assertRaisesRegex(ValueError, "Review blocked"):
                review.gate(plan, guests)
            self.assertEqual(query.call_count, 3)
            self.assertEqual(discovery.execution.stream.call_count, 6)

    def test_finished_reads_expire_even_within_review(self):
        read = review._review_resources()
        stopped = [dict(self.rows[0], status="stopped")]
        with patch.object(review.planner, "resources",
                          side_effect=[self.rows, stopped, OSError("offline"), self.rows]) as query:
            def inspect():
                return review.inspect(self.guest, resources=read)
            self.assertIsNotNone(inspect().snapshot)
            self.assertIsNone(inspect().snapshot)
            self.assertIsNone(inspect().snapshot)
            self.assertIsNotNone(inspect().snapshot)
            self.assertEqual(query.call_count, 4)
            self.assertEqual(discovery.execution.stream.call_count, 2)

    def test_optional_then_strict(self):
        first = review.inspect(self.guest)
        self.assertIsNotNone(first.snapshot)
        self.assertEqual(first.findings, (("untracked", "update"),))
        enrolled = replace(self.guest, files=first.observed, integrity="strict")
        self.assertEqual(review.inspect(enrolled).findings, ())
        self.assertEqual((self.dirty/"update").read_text(), "private changes")
        (self.tree/"new").write_text("new")
        result = review.inspect(enrolled)
        self.assertIsNone(result.snapshot)
        self.assertIn(("untracked", "new"), result.findings)
        self.update.unlink()
        self.assertIn(("missing", "update"), review.inspect(enrolled).findings)

    def test_pins_and_helpers(self):
        pins = review.inspect(self.guest).observed
        pinned = replace(self.guest, files=pins)
        with self.assertRaises(ValueError):
            inventory.from_row(dict(name="web",id=901,transport="lxc",check_files=pins,files=pins))
        self.assertEqual(review.inspect(pinned).observed, pins)
        (self.tree/"lib").mkdir()
        for name in (self.layout.prepare, self.layout.probe):
            file = self.base/name[1:]
            file.write_text("helper")
            file.chmod(0o755)
        fresh = replace(pinned, fresh_preview=True)
        result = review.inspect(fresh)
        self.assertIsNone(result.snapshot)
        enrolled = replace(fresh, files=result.observed)
        self.assertIsNotNone(review.inspect(enrolled).snapshot)
        self.update.write_text("different")
        changed = review.inspect(enrolled)
        self.assertIn(("changed", "update"), changed.findings)
        self.assertIsNone(changed.snapshot)

    def test_review_ignores_capture_exclusions_on_each_route(self):
        digest = review.inspect(self.guest).observed
        self.update.write_text("modified")
        for route in ("lxc", "ssh", "qga"):
            self.rows[0]["type"] = "lxc" if route == "lxc" else "qemu"
            guest = replace(self.guest, transport=route, user="operator", address="192.0.2.1",
                            files=digest)
            with patch.object(capture_policy, "load", side_effect=AssertionError):
                result = review.inspect(guest)
            self.assertIsNone(result.snapshot)
            self.assertIn(("changed", "update"), result.findings)
            self.assertEqual(guest.files, digest)

    def test_review_command(self):
        import tomllib
        with patch("sys.stdout", new=io.StringIO()) as out:
            self.assertEqual(review.show([self.guest], "web"), 0)
        text = out.getvalue()
        self.assertNotIn("never-run", text)
        table = tomllib.loads(text[text.index("[guest.files]"):])
        self.assertEqual(table["guest"]["files"], review.inspect(self.guest).observed)

    def test_unverifiable(self):
        self.update.chmod(0o777)
        result = review.inspect(self.guest)
        self.assertIsNone(result.snapshot)
        self.assertIn(("unverifiable", "update"), result.findings)
        self.rows[0]["status"] = "stopped"
        self.assertIsNone(review.inspect(self.guest).snapshot)

    def test_recheck_inside_dispatch(self):
        # Run only the real guard followed by a harmless program in a temporary tree.
        snap = review.inspect(self.guest).snapshot
        args = trust.guard(self.guest, ["/bin/echo", "ready"], snapshot=snap)
        args[0] = sys.executable
        args[3] = args[3].replace("owner = 0", f"owner = {os.getuid()}")
        args[3] = args[3].replace('BASE = "/"', f"BASE = {str(self.base)!r}")
        args[5] = args[5].replace(self.layout.code_root + "/", "./")
        def run():
            return subprocess.run(args, cwd=self.tree, capture_output=True, timeout=5)
        self.assertEqual(run().stdout, b"ready\n")
        (self.tree/"extra").write_text("new")
        self.assertEqual(run().returncode, 44)
        (self.tree/"extra").unlink()
        self.update.chmod(0o700)
        self.assertEqual(run().returncode, 44)
        self.update.chmod(0o755)
        self.update.write_text("changed")
        self.assertEqual(run().returncode, 44)
        self.update.unlink()
        self.assertEqual(run().returncode, 44)


class Capture(Fixture):
    def setUp(self):
        super().setUp()
        self.archive = self.base/"private/guests"
        self.archive.mkdir(parents=True)
        self.git("init")
        self.dest = self.archive/"web"/self.root
        self.enterContext(patch.object(paths, "MIRROR", self.archive))
        self.enterContext(patch.object(capture_policy, "load", return_value={"web":self.policy}))
        self.stream = self.enterContext(patch.object(discovery.execution, "stream", side_effect=self.fixture))
        self.output = self.enterContext(patch("sys.stdout", new=io.StringIO()))
        self.enterContext(patch.object(self.output, "isatty", return_value=True))
        self.enterContext(patch("sys.stdin.isatty", return_value=True))
        self.enterContext(patch.dict(os.environ, TERM="dumb"))
        self.confirm = self.enterContext(patch.object(capture.confirmation, "confirm", return_value=True))

    def git(self, *args):
        return mirror.git(self.archive, "-c", "user.email=fixture@example.invalid",
                          "-c", "user.name=fixture", *args)

    def commit(self):
        self.git("add", ".")
        self.git("commit", "-m", "fixture")

    def pull(self, dry=False):
        return capture.run([self.guest], [] if dry else ["web"], dry)

    def test_capture_shipped_helpers(self):
        for path in (self.layout.prepare, self.layout.probe):
            src = Path(probe.__file__).parent/Path(path).name
            dest = self.base/path[1:]
            dest.parent.mkdir(exist_ok=True)
            dest.write_bytes(src.read_bytes())
            dest.chmod(0o755 if path == self.layout.prepare else 0o644)
        self.assertEqual(self.pull(), 0)
        for path in (self.layout.prepare, self.layout.probe):
            self.assertEqual((self.archive/"web"/path[1:]).read_bytes(),
                             (self.base/path[1:]).read_bytes())

    def test_excluded_unreadable_config(self):
        path = self.base/self.layout.sudoers[1:]
        path.parent.mkdir(parents=True)
        path.touch(mode=0)
        site = {"capture":{"include":[self.layout.sudoers]}}
        if os.getuid() != 0:
            policy = capture_policy.resolve(site, ["web"])["web"]
            self.assertEqual(discovery.discover(self.guest, policy).state, "incomplete")
        site["capture"]["exclude"] = [self.layout.sudoers]
        policy = capture_policy.resolve(site, ["web"])["web"]
        report = discovery.discover(self.guest, policy)
        self.assertEqual(report.state, "complete")
        self.assertNotIn(self.layout.sudoers[1:], [e.path for e in report.entries])

    def test_partial_receipt(self):
        (self.tree/"extra").write_text("additional")
        real = os.replace
        def replace_once(src, dest):
            if dest.name == "update":
                raise OSError("interrupted")
            real(src, dest)
        with patch.object(mirror.os, "replace", side_effect=replace_once):
            with self.assertRaisesRegex(ValueError, "1 of 2 replacements confirmed"):
                self.pull()
        self.assertEqual((self.dest/"extra").read_text(), "additional")
        self.assertFalse((self.dest/"update").exists())

    def test_sensitive_assignments(self):
        for text in (b'password="example"', b'export API_KEY=value', b'{"token":"example"}',
                     b'token=secrets.token_hex(32) + "example"', b'PRIVATE KEY-----'):
            with self.assertRaises(ValueError):
                probe.screen(text)

    def test_review_and_missing(self):
        (self.tree/"lib").mkdir()
        (self.tree/"lib/helper").write_text("hello")
        (self.base/"etc/labctl").mkdir(parents=True)
        (self.base/"etc/labctl/workflow.toml").write_text("version = 1")
        self.assertEqual(self.pull(True), 0)
        self.confirm.assert_not_called()
        self.assertFalse(self.dest.exists())
        self.confirm.return_value = False
        self.assertEqual(self.pull(), 0)
        self.assertFalse(self.dest.exists())
        self.confirm.return_value = True
        self.assertEqual(self.pull(), 0)
        self.assertNotIn("never-run", self.output.getvalue())
        self.assertEqual((self.dest/"lib/helper").read_text(), "hello")
        self.assertTrue((self.archive/"web/etc/labctl/workflow.toml").exists())
        self.assertEqual(self.git("diff", "--cached"), b"")
        self.commit()
        self.stream.reset_mock()
        self.assertEqual(self.pull(), 0)
        self.assertEqual(self.stream.call_count, 1)
        (self.tree/"lib/helper").unlink()
        self.assertEqual(self.pull(), 1)
        self.assertIn("missing on guest", self.output.getvalue())
        self.assertTrue((self.dest/"lib/helper").exists())

    def test_legacy(self):
        old = self.archive/"web/health"
        old.parent.mkdir()
        old.write_bytes(self.update.read_bytes())
        self.commit()
        (self.tree/"health").write_bytes(old.read_bytes())
        (self.tree/"health").chmod(0o755)
        self.assertEqual(self.pull(), 1)
        self.dest.mkdir(parents=True)
        self.git("mv", "web/health", "web/"+self.root+"/health")
        self.commit()
        self.assertEqual(len(self.git("log", "--follow", "--oneline", "--",
                                      "web/"+self.root+"/health").splitlines()), 2)
        self.assertEqual(self.pull(), 0)
        with patch.object(health, "MIRROR", self.archive), patch.object(health, "fetch", return_value=(20,b"")):
            self.assertEqual(health.status(self.guest), "missing")
        self.assertEqual(health_mirror.store(self.archive, "web", b"#!/bin/sh\n"), "captured")
        self.assertFalse(old.exists())

    def test_transfer_integrity(self):
        report = discovery.discover(self.guest, self.policy)
        entry, = [e for e in report.entries if e.candidate]
        self.update.write_text("changed")
        with self.assertRaises(ValueError):
            discovery.fetch(self.guest, self.policy, entry)
        self.stream.side_effect = lambda cmd, emit, timeout: emit(b'["short"') or 0
        with self.assertRaises(ValueError):
            discovery.fetch(self.guest, self.policy, entry)

    def test_protected(self):
        self.update.write_text('{"password": "sentinel-value"}')
        self.assertEqual(self.pull(), 1)
        self.assertNotIn("sentinel-value", self.output.getvalue())
        self.assertFalse(self.dest.exists())
        self.rows[0]["status"] = "stopped"
        self.stream.reset_mock()
        self.assertEqual(self.pull(), 0)
        self.stream.assert_not_called()

    def test_conflicts(self):
        (self.archive/"web").symlink_to(self.base)
        self.assertEqual(self.pull(), 1)
        (self.archive/"web").unlink()
        self.assertEqual(self.pull(), 0)
        self.commit()
        path = self.dest/"update"
        self.update.write_text("different")
        def edit(*args, **kwargs):
            path.write_text("private")
            return True
        self.confirm.side_effect = edit
        with self.assertRaises(ValueError):
            self.pull()
        self.assertEqual(self.pull(), 1)
        self.assertEqual(path.read_text(), "private")

    def test_parent_repository_and_same_size_edit(self):
        (self.archive/".git").rename(self.archive.parent/".git")
        self.assertEqual(self.pull(), 0)
        self.commit()
        self.update.write_text(self.update.read_text().replace("echo", "true"))
        self.assertEqual(self.pull(True), 0)
        self.assertIn("changed from line 2", self.output.getvalue())
        self.assertEqual(self.git("status", "--porcelain"), b"")

    def test_vm_routes(self):
        self.rows[0]["type"] = "qemu"
        for route in ("ssh", "qga"):
            self.guest = replace(self.guest, transport=route, user="operator", address="192.0.2.1")
            self.assertEqual(self.pull(True), 0)

    def test_ignored(self):
        (self.archive/".gitignore").write_text("web/\n")
        self.assertEqual(self.pull(), 1)
        self.assertFalse(self.dest.exists())

    def test_interrupted(self):
        self.assertEqual(self.pull(), 0)
        self.commit()
        original = self.update.read_bytes()
        self.update.write_text("different")
        with patch.object(mirror.os, "fsync", side_effect=OSError):
            with self.assertRaises(OSError):
                self.pull()
        self.assertEqual((self.dest/"update").read_bytes(), original)
        self.assertEqual(self.git("status", "--porcelain"), b"")


if __name__ == "__main__":
    unittest.main()
