"""Only synthetic layouts and local files. No live guest or package operations."""
from dataclasses import FrozenInstanceError
import json
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from updater import checks, footprint, health, inventory, jobs, trust


class Layout(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.source = footprint.MANIFEST.read_text()
        footprint.load.cache_clear()
        self.addCleanup(footprint.load.cache_clear)

    def test_migrate_inventory_without_writes(self):
        path = self.tmp/"inventory.toml"
        digest = "a"*64
        seed = '[[guest]]\nname="web"\nid=901\ntransport="lxc"\n'
        old = seed + f'prepare_sha256="{digest}"\n[guest.check_files]\nupdate="{digest}"\nbackup="{digest}"\n'
        path.write_text(old)
        legacy, = inventory.load(path)
        self.assertEqual(path.read_text(), old)
        self.assertTrue(legacy.fresh_preview)
        self.assertEqual(legacy.integrity,"warn")
        self.assertIn(footprint.load().command("backup"),legacy.commands())
        path.write_text(seed + f'fresh_preview=true\n[guest.files]\nupdate="{digest}"\nbackup="{digest}"\n')
        current, = inventory.load(path)
        self.assertEqual(current.pins(), legacy.pins())
        path.write_text(seed)
        bare, = inventory.load(path)
        self.assertFalse(bare.fresh_preview)
        self.assertEqual(bare.integrity, "warn")
        for invalid in ('fresh_preview=true', 'integrity="maybe"', 'fresh_preview="true"',
                        'integrity="warn"\n[guest.check_files]', '[guest.files]\n"../bad"="'+digest+'"'):
            path.write_text(seed + invalid)
            with self.assertRaises(ValueError):
                inventory.load(path)

    def test_defaults(self):
        layout = footprint.load()
        self.assertIs(layout, footprint.load())
        with self.assertRaises(FrozenInstanceError):
            layout.update = "other"
        self.assertEqual(layout.command("backup"), layout.code_root + "/backup")
        self.assertEqual(layout.workflow, "/etc/labctl/workflow.toml")
        self.assertEqual(layout.sudoers, "/etc/sudoers.d/labctl")
        self.assertEqual(health.command(None, "check")[-2], "/usr/local/bin/health")
        guest = inventory.Guest("web", 991, "lxc")
        self.assertEqual(jobs.update_argv(guest), [layout.update])
        policy = json.loads(trust.guard(guest, ["/bin/true"])[4])
        self.assertEqual(policy[0], [[layout.update, True, None]])

    def test_alternate_release_layout(self):
        path = self.tmp/"footprint.toml"
        root = "/usr/local/libexec/example"
        path.write_text(self.source.replace("/usr/local/libexec/labctl", root)
                        .replace('preflight = "preflight"', 'preflight = "ready"'))
        with patch.object(footprint, "MANIFEST", path):
            for route in ("lxc", "ssh", "qga"):
                guest = inventory.Guest("web", 991, route, user="operator",
                                        files={"update":"a"*64, "ready":"b"*64},
                                        fresh_preview=True)
                self.assertEqual(jobs.update_argv(guest)[-1], root+"/update")
                self.assertEqual(health.command(guest, "capture")[-2], root+"/health")
                args = checks.probe(guest)
                files, _, hook = json.loads(args[args.index(trust.GUARD)+1])
                self.assertEqual(hook, root+"/ready")
                self.assertEqual([row[0] for row in files], [root+"/"+name for name in
                                 ("update", "ready", "lib/guest_prepare.py", "lib/apt_probe.py")])

    def test_bad_schema(self):
        for section in (None, "commands", "apt", "configuration"):
            for extra in (False, True):
                data = tomllib.loads(self.source)
                target = data[section] if section else data
                if extra:
                    target["unknown"] = "value"
                else:
                    target.pop(next(iter(target)))
                with self.assertRaises(ValueError):
                    footprint.parse(data)
        for key, value in (("schema", True), ("schema", 2), ("schema", "1"),
                           ("commands", []), ("apt", None), ("configuration", False)):
            with self.assertRaises(ValueError):
                footprint.parse(dict(tomllib.loads(self.source), **{key:value}))

    def test_paths(self):
        for key, values in {
            "code_root": ["/", "/etc", "/usr/local", "local", "/usr/local/libexec/../bad"],
            "commands.update": ["", False, "/bin/sh", "../update", "./update", "a//b",
                                "a/", "a b", "a\nb", "x*", "$X", "preflight", "lib", "health/x"],
            "apt.prepare": ["update", "lib/apt_probe.py", "lib/../tool"],
            "configuration.workflow": ["etc/example", "/etc", "/etc/passwd", "/etc/sudoers.d/labctl",
                                       "/etc/sudoers.d/labctl/data", "/usr/local/libexec/labctl"]
        }.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    data = tomllib.loads(self.source)
                    section, _, name = key.rpartition(".")
                    (data[section] if section else data)[name] = value
                    footprint.parse(data)

    def test_invalid_before_contact(self):
        path = self.tmp/"footprint.toml"
        with patch.object(footprint, "MANIFEST", path):
            for content in (None, b"schema=1\nschema=2", b"invalid", b"\xff"):
                if content is not None:
                    path.write_bytes(content)
                with self.assertRaisesRegex(ValueError, "footprint.toml"):
                    inventory.load(self.tmp/"not-read")
            path.unlink()
            path.symlink_to(ROOT/"updater/footprint.toml")
            with self.assertRaises(ValueError):
                footprint.load()

    def test_installed_copy_and_help(self):
        release = self.tmp/"release"
        shutil.copytree(ROOT/"updater", release/"updater", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(ROOT/"bootstrap.py", release)
        (release/"REVISION").write_text("demo")
        launcher = release/"labctl"
        (release/"bin").mkdir()
        launcher.symlink_to(shutil.copy(ROOT/"bin/labctl", release/"bin"))
        def run(*args):
            return subprocess.run([sys.executable, "-IB", *args], cwd=self.tmp,
                                  capture_output=True, timeout=8)
        code = ("import sys; sys.path.insert(0,sys.argv[1]); from updater.footprint import load;"
                "print(load().code_root)")
        self.assertEqual(run("-c", code, str(release)).stdout.strip(), footprint.load().code_root.encode())
        (release/"updater/footprint.toml").unlink()
        self.assertEqual(run(launcher, "--help").returncode, 0)
        self.assertEqual(run(launcher, "self", "version").returncode, 0)
        result = run(launcher, "list")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"footprint.toml", result.stderr)

    def test_standalone_apt_layout(self):
        layout = footprint.load()
        target = self.tmp/layout.prepare.lstrip("/")
        target.parent.mkdir(parents=True)
        shutil.copy(ROOT/"updater/guest_prepare.py", target)
        guest = runpy.run_path(str(target))
        self.assertEqual(guest["WRAPPER"], self.tmp/layout.update.lstrip("/"))
        self.assertEqual(guest["PROBE"], self.tmp/layout.probe.lstrip("/"))
        self.assertIn(layout.prepare + ' consume ', (ROOT/"updater/guest/refresh.sh").read_text())


if __name__ == "__main__":
    unittest.main()
