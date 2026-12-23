"""Exercise activation against temporary links and fake systemd only."""
from pathlib import Path
import io
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import install as i


class Activation(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        root = Path(d.name).resolve()
        for name in ("RELEASES", "CURRENT", "PREVIOUS", "PUBLIC", "OVERRIDE"):
            obj = patch.object(i, name, root/name)
            obj.start()
            self.addCleanup(obj.stop)
        self.old, self.new = (i.RELEASES/(x*40) for x in "ab")
        for path in (self.old, self.new):
            (path/"bin").mkdir(parents=True)
            (path/"REVISION").write_text(path.name)
            (path/"bin/labctl").touch()
        i.point(i.CURRENT, self.old)
        i.OVERRIDE.write_bytes(i.CONTENT)
        i.PUBLIC.symlink_to(i.CURRENT/"bin/labctl")
        obj = patch.object(i,"read",side_effect=self.read)
        obj.start()
        self.addCleanup(obj.stop)

    def read(self,*args):
        if "status" in args:
            return '{"session":null}'
        if "ActiveState" in args:
            return "inactive"
        return "/opt/labctl/current/bin/postboot --record"

    def test_validation_summary(self):
        def suite(command, **kwargs):
            self.assertEqual(command, ["./tests/run"])
            self.assertEqual(kwargs["stdin"], i.subprocess.DEVNULL)
            kwargs["stdout"].write(b"Ran 3 tests in 0.1s\n")
            return i.subprocess.CompletedProcess(command, 0)

        for verbose in (False, True):
            with self.subTest(verbose=verbose), tempfile.TemporaryDirectory() as stage, patch.object(
                    i.subprocess, "run", side_effect=suite), patch.object(
                    i, "validate") as validate, patch.object(sys, "stdout", new_callable=io.StringIO) as out:
                source = i.build(Path(stage), (self.old, self.old.name, None), verbose=verbose)
                validate.assert_called_once_with(source)
                self.assertEqual("3 tests passed" in out.getvalue(), verbose)

    def test_incompatible_inventory(self):
        import subprocess
        with patch.object(i, "CONFIG",self.old), patch.object(Path, "is_file", return_value=True), \
                patch.object(i, "read", side_effect=subprocess.CalledProcessError(2, "list")):
            with self.assertRaisesRegex(SystemExit,"restore the saved compatible inventory"):
                i.validate(self.old)

    def test_rollback_preview(self):
        (self.old/"VERSION").write_text("v1.2.3")
        (self.new/"VERSION").write_text("v1.2.2")
        i.point(i.PREVIOUS, self.new)
        with patch.object(i.os, "geteuid", return_value=0), patch.object(
                i.os, "umask"), patch.object(i.shutil, "which", return_value=True), patch.object(
                i, "CONFIG", self.old/"VERSION"), patch.object(i, "validate") as validate, patch.object(
                i, "activate", side_effect=AssertionError), patch.object(
                sys, "stdout", new_callable=io.StringIO) as out:
            i.main(["--rollback", "--dry-run"])
        validate.assert_called_once_with(self.new)
        self.assertIn("v1.2.3 → v1.2.2", out.getvalue())
        self.assertIn("Validation passed", out.getvalue())
        self.assertNotIn("Rolled back", out.getvalue())
        self.assertNotIn(str(self.new), out.getvalue())

    def test_restore_failed_switch(self):
        with patch.object(i,"validate",side_effect=SystemExit("failed")), self.assertRaises(SystemExit):
            i.activate(self.new)
        self.assertEqual(i.release(i.CURRENT),self.old)
        self.assertIsNone(i.release(i.PREVIOUS))
        self.assertEqual(i.PUBLIC.resolve(),self.old/"bin/labctl")

    def test_switch_and_rollback(self):
        with patch.object(i,"validate"):
            i.activate(self.new)
            i.activate(self.new)
            self.assertEqual(i.release(i.PREVIOUS),self.old)
            i.activate(i.release(i.PREVIOUS))
            self.assertEqual(i.release(i.CURRENT),self.old)
            self.assertEqual(i.release(i.PREVIOUS),self.new)

    def test_native_service_needs_no_override(self):
        i.OVERRIDE.unlink()
        with patch.object(i, "validate"), patch.object(i.subprocess, "run") as run:
            i.activate(self.new)
            i.activate(self.old)
        run.assert_not_called()
        self.assertFalse(i.OVERRIDE.exists())

    def test_old_base_unit_retains_compatibility(self):
        i.OVERRIDE.unlink()
        def old_unit(*args):
            if "ExecStart" in args and not i.OVERRIDE.exists():
                return "/old/bin/postboot --record"
            return self.read(*args)
        with patch.object(i, "validate"), patch.object(i, "read", side_effect=old_unit), patch.object(
                i.subprocess, "run") as run:
            i.activate(self.new)
        self.assertEqual(i.OVERRIDE.read_bytes(), i.CONTENT)
        run.assert_called_once_with(["systemctl","daemon-reload"], check=True)

    def test_busy(self):
        with patch.object(i,"read",return_value='{"session":{}}'), self.assertRaises(SystemExit):
            i.activate(self.new)
        self.assertEqual(i.release(i.CURRENT), self.old)

    def test_foreign_command(self):
        i.PUBLIC.unlink()
        i.PUBLIC.write_text("unrelated")
        with self.assertRaises(SystemExit):
            i.activate(self.new)
        self.assertEqual(i.PUBLIC.read_text(),"unrelated")


class GitHubCLI(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.root.joinpath("sources.list.d").mkdir()
        self.key = b"test key"
        self.get = self.start("urllib.request.urlopen")
        self.get.return_value.__enter__.return_value.read.return_value = self.key
        self.start("GITHUB_CLI_KEYRING_DIGEST", i.hashlib.sha256(self.key).hexdigest())
        self.start("APT", self.root)
        self.start("read").return_value = "amd64"
        self.run = self.start("subprocess.run")
        self.start("gh_ready").return_value = True

    def start(self, name, *args):
        p = patch("scripts.install." + name, *args)
        self.addCleanup(p.stop)
        return p.start()

    def test_preview(self):
        i.setup_gh(True)
        self.get.assert_not_called()
        self.run.assert_not_called()
        self.assertEqual(len(i.gh_files("amd64")[1]), 3)

    def test_install_and_repeat(self):
        i.setup_gh(False)
        i.setup_gh(False)
        self.get.assert_called_once()
        self.assertEqual(self.run.call_count, 2)
        source, missing = i.gh_files("amd64")
        self.assertFalse(missing)
        self.assertIn("signed-by=", source.read_text())
        for call in self.run.call_args_list:
            self.assertIn(f"Dir::Etc::sourcelist={source}", call.args[0])
            self.assertIn("Dir::Etc::sourceparts=-", call.args[0])
        self.assertIn("--no-list-cleanup", self.run.call_args_list[0].args[0])
        self.assertEqual(self.run.call_args.args[0][-1], "gh")
        self.assertIn("--no-remove", self.run.call_args.args[0])

    def test_bad_key(self):
        self.get.return_value.__enter__.return_value.read.return_value = b"wrong"
        with self.assertRaises(SystemExit):
            i.setup_gh(False)
        self.run.assert_not_called()
        self.assertEqual(len(i.gh_files("amd64")[1]), 3)

    def test_existing_source(self):
        other = self.root/"sources.list.d/custom.sources"
        other.write_text("URIs: https://cli.github.com/packages\n")
        with self.assertRaises(SystemExit):
            i.setup_gh(False)
        self.get.assert_not_called()
        self.assertTrue(other.exists())

    def test_refresh_failure(self):
        self.run.side_effect = i.subprocess.CalledProcessError(1, ["apt-get"])
        with self.assertRaises(i.subprocess.CalledProcessError):
            i.setup_gh(False)
        self.assertEqual(len(i.gh_files("amd64")[1]), 3)


if __name__ == "__main__":
    unittest.main()
