"""Offline release tests. Only temporary local repositories and fake systemd."""
import os
import io
import json
import hashlib
import argparse
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import bootstrap as b
from scripts import install as i
from updater import cli


class Launcher(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.launcher = (ROOT/"install.sh").read_text()
        self.payload = self.work/"payload"
        self.payload.write_bytes((ROOT/"bootstrap.py").read_bytes())
        self.env = dict(PATH=f"{self.work}:/usr/bin:/bin", HOME=str(self.work),
                        PAYLOAD=str(self.payload), LC_ALL="C.UTF-8")
        curl = self.work/"curl"
        curl.write_text("""#!/bin/bash
set -eu
[[ "$*" == *https://raw.githubusercontent.com/*/labctl/main/bootstrap.py* ]]
[[ "${@: -2:1}" == -o ]]
cp "$PAYLOAD" "${@: -1}"
exit "${FAIL_DOWNLOAD:-0}"
""")
        curl.chmod(0o755)

    def pipe(self, *args):
        return subprocess.run(["bash", "-s", "--", *args], input=self.launcher, text=True,
                              cwd=self.work, capture_output=True, env=self.env, timeout=10)

    def fixture(self):
        digest = hashlib.sha256(self.payload.read_bytes()).hexdigest()
        self.payload.write_text("import os,sys\nprint('fixture',os.getcwd(),sys.argv[1:])\n"
                                "if '--dry-run' not in sys.argv: print('answered', input())\n")
        self.launcher = self.launcher.replace(digest, hashlib.sha256(self.payload.read_bytes()).hexdigest())

    def test_pinned_bootstrap_and_checkout(self):
        result = self.pipe("--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--repo", result.stdout)
        local = subprocess.check_output([ROOT/"install.sh", "--help"], cwd=self.work, text=True)
        self.assertIn("--init", local)

    def test_dry_run_without_tty(self):
        self.fixture()
        result = self.pipe("--dry-run", "--tag", "v1.2.3")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("['--dry-run', '--tag', 'v1.2.3']", result.stdout)
        self.assertFalse(Path(result.stdout.split()[1]).exists())

    def test_no_unattended_install(self):
        result = self.pipe()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("interactive terminal", result.stderr)

    def test_truncated_launcher(self):
        self.fixture()
        self.launcher = self.launcher.rsplit("\nfi", 1)[0]
        result = self.pipe("--dry-run")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("fixture", result.stdout)

    def test_bad_download(self):
        self.fixture()
        self.env["FAIL_DOWNLOAD"] = "18"
        result = self.pipe("--dry-run")
        self.assertEqual(result.returncode, 18)
        self.assertNotIn("fixture", result.stdout)
        del self.env["FAIL_DOWNLOAD"]
        self.payload.write_text("print('tampered')")
        result = self.pipe("--dry-run")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("checksum mismatch", result.stderr)
        self.assertNotIn("tampered", result.stdout)

    def test_prompt_reads_controlling_terminal(self):
        self.fixture()
        (self.work/"launcher").write_text(self.launcher)
        result = subprocess.run(["script", "-qec", "cat launcher | bash", "/dev/null"],
                                input="n\n", text=True, capture_output=True,
                                cwd=self.work, env=self.env, timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("answered n", result.stdout)


class Init(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        for name,filename in (("CONFIG","site/inventory.toml"),("HEALTH","bin/health"),
                              ("SERVICE","system/homelab-postboot.service"),("TIMER","system/homelab-postboot.timer")):
            self.enterContext(patch.object(i,name,self.base/filename))
        self.enterContext(patch.object(i,"read",return_value=""))
        self.commands = self.enterContext(patch.object(i.subprocess,"run"))

    def test_fresh(self):
        self.assertEqual(len(i.initial_files(ROOT)),4)
        self.assertFalse(i.CONFIG.exists())
        with i.initialize(ROOT):
            self.assertIn("enabled = false",i.CONFIG.read_text())
            self.assertEqual(i.CONFIG.stat().st_mode & 0o777,0o600)
            self.assertEqual(i.HEALTH.stat().st_mode & 0o777,0o755)
            self.assertTrue(i.SERVICE.exists())
        self.assertEqual([c.args[0][1] for c in self.commands.call_args_list],["daemon-reload","enable"])

    def test_repeat_preserves_configuration(self):
        with i.initialize(ROOT):
            pass
        i.CONFIG.write_text("custom")
        self.commands.reset_mock()
        with i.initialize(ROOT):
            self.assertEqual(i.CONFIG.read_text(),"custom")
        self.commands.assert_not_called()

    def test_failure_preserves_site(self):
        i.CONFIG.parent.mkdir()
        i.CONFIG.write_text("preserve")
        with self.assertRaises(RuntimeError), i.initialize(ROOT):
            raise RuntimeError("activation failed")
        self.assertEqual(i.CONFIG.read_text(),"preserve")
        for path in (i.HEALTH,i.SERVICE,i.TIMER):
            self.assertFalse(path.exists())
        self.assertNotIn("--now",str(self.commands.call_args_list))

    def test_foreign_unit(self):
        i.SERVICE.parent.mkdir()
        i.SERVICE.write_text("unmanaged")
        with self.assertRaises(SystemExit), i.initialize(ROOT):
            self.fail()
        self.assertFalse(i.CONFIG.exists())
        self.commands.assert_not_called()

    def test_symlink(self):
        i.CONFIG.parent.mkdir()
        i.CONFIG.symlink_to(self.base/"missing")
        with self.assertRaises(SystemExit):
            i.initial_files(ROOT)

    def test_cli_routing(self):
        with patch.object(cli.inventory,"load",side_effect=AssertionError), patch(
                "bootstrap.update", return_value=0) as install:
            self.assertEqual(cli.main(ROOT,["self","update","--dry-run","--tag","v2.0.0"]),0)
            self.assertTrue(install.call_args.args[0].dry_run)
            self.assertEqual(install.call_args.args[0].tag,"v2.0.0")
            self.commands.return_value.returncode = 0
            self.assertEqual(cli.main(ROOT,["self","rollback","--dry-run"]),0)
            self.assertEqual(self.commands.call_args.args[0][-2:],["--rollback","--dry-run"])
            self.assertEqual(cli.main(ROOT, ["self", "rollback", "-v"]), 0)
            self.assertEqual(self.commands.call_args.args[0][-2:], ["--rollback", "--verbose"])


class Attestations(unittest.TestCase):
    commit = "a"*40

    def setUp(self):
        d = b
        self.d = d
        self.enterContext(patch.object(os, "geteuid", return_value=0))
        self.enterContext(patch.object(d, "CURRENT", Path("/nonexistent")))
        self.enterContext(patch.object(d, "gh_ready", return_value=True))
        self.enterContext(patch.object(b, "preflight"))
        self.stage = self.enterContext(patch.object(b, "stage"))
        self.resolve_original = d.revision
        self.resolve = self.enterContext(patch.object(d, "revision", return_value=self.commit))
        self.verify = self.enterContext(patch.object(subprocess, "run"))
        self.fetch = self.enterContext(patch.object(d, "fetch"))
        self.release = b'{"tag_name":"v1.2.3","published_at":"now","draft":false,"prerelease":false}'
        self.fetch.side_effect = [self.release, self.archive(), b"test bundle"]

    def archive(self, name="labctl-v1.2.3/VERSION", data=b"v1.2.3\n", link=False):
        import io
        import tarfile
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as t:
            item = tarfile.TarInfo(name)
            if link:
                item.type = tarfile.SYMTYPE
                item.linkname = "/tmp"
            else:
                item.size = len(data)
            t.addfile(item, io.BytesIO(data))
        return buf.getvalue()

    def invoke(self, *extra):
        return cli.main(ROOT, ["self", "update", "--dry-run", "--repo", "owner/project", *extra])

    def installed(self, tag="v1.2.3"):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        release = root/"releases"/self.commit
        release.mkdir(parents=True)
        (release/"VERSION").write_text(tag)
        (release/"REVISION").write_text(self.commit+"\n")
        (root/"current").symlink_to(release)
        self.enterContext(patch.object(b, "CURRENT", root/"current"))
        return release.resolve()

    def test_current_release_skips_all_install_work(self):
        release = self.installed()
        rollback = release.parent.parent/"previous"
        rollback.symlink_to(release.parent/("b"*40))
        target = rollback.readlink()
        for dry in ([], ["--dry-run"]):
            for tag in ([], ["--tag", "v1.2.3"]):
                with self.subTest(dry=dry, tag=tag), patch.object(
                        sys, "stdout", new_callable=io.StringIO) as out, patch.object(
                        b, "confirm", side_effect=AssertionError), patch.object(
                        b, "gh_ready", side_effect=AssertionError):
                    self.fetch.reset_mock()
                    self.resolve.reset_mock()
                    self.fetch.side_effect = [self.release]
                    self.assertEqual(cli.main(ROOT, ["self", "update", *dry, *tag]), 0)
                    self.assertIn("Up to date", out.getvalue())
                    self.fetch.assert_called_once()
                    endpoint = "tags/v1.2.3" if tag else "latest"
                    self.assertTrue(self.fetch.call_args.args[0].endswith("/releases/"+endpoint))
                    self.resolve.assert_called_once()
                    self.assertEqual(rollback.readlink(), target)
        self.verify.assert_not_called()
        self.stage.assert_not_called()

    def test_current_user_preview_skips_verification(self):
        self.installed()
        self.fetch.side_effect = [self.release]
        with patch.object(os, "geteuid", return_value=1000):
            self.assertEqual(self.invoke(), 0)
        self.fetch.assert_called_once()
        self.verify.assert_not_called()
        self.stage.assert_not_called()

    def test_current_version_requires_successful_lookup(self):
        self.installed()
        self.fetch.side_effect = [OSError("offline"), self.release]
        self.resolve.side_effect = ValueError("Cannot resolve release tag")
        with patch.object(sys, "stdout", new_callable=io.StringIO) as out:
            self.assertEqual(self.invoke(), 2)
            self.assertEqual(self.invoke(), 2)
            self.assertNotIn("Up to date", out.getvalue())
        self.stage.assert_not_called()

    def test_inconsistent_revision_is_not_current(self):
        (self.installed()/"REVISION").write_text("b"*40)
        self.fetch.side_effect = [self.release]
        self.assertEqual(self.invoke(), 2)
        self.stage.assert_not_called()

    def test_newer_release_still_verifies_and_stages(self):
        previous = self.installed("v1.2.2")
        self.resolve.return_value = "c"*40
        with patch.object(b, "confirm", return_value=True):
            self.assertEqual(cli.main(ROOT, ["self", "update"]), 0)
        self.verify.assert_called_once()
        self.stage.assert_called_once()
        self.assertEqual(self.stage.call_args.args[1:], ("c"*40, previous, []))

    def test_initial_setup_still_runs_for_current_release(self):
        self.installed()
        with patch.object(sys, "argv", ["bootstrap.py", "--dry-run"]):
            self.assertEqual(b.entry(), 0)
        self.verify.assert_called_once()
        self.stage.assert_called_once()

    def test_concise_preview(self):
        self.installed("v1.2.2")
        self.resolve.return_value = "c"*40
        with patch.object(sys, "stdout", new_callable=io.StringIO) as out:
            self.assertEqual(self.invoke(), 0)
        text = out.getvalue()
        self.assertIn("v1.2.2 → v1.2.3", text)
        self.assertIn("https://github.com/owner/project/releases/tag/v1.2.3", text)
        self.assertIn("Release verified", text)
        for hidden in ("c"*40, "/opt/labctl", "\033"):
            self.assertNotIn(hidden, text)
        self.assertTrue(self.verify.call_args.kwargs["capture_output"])

    def test_verbose_preview(self):
        with patch.object(sys, "stdout", new_callable=io.StringIO) as out:
            self.assertEqual(self.invoke("-v"), 0)
        self.assertIn(self.commit, out.getvalue())
        self.assertIn("/opt/labctl", out.getvalue())
        self.assertFalse(self.verify.call_args.kwargs["capture_output"])
        self.assertIn("--verbose", self.stage.call_args.args[3])

    def test_verification_diagnostic_without_verbose(self):
        self.verify.side_effect = subprocess.CalledProcessError(
            1, "gh", stderr=b"Signer did not match")
        with patch.object(sys, "stdout", new_callable=io.StringIO) as out, patch.object(
                sys, "stderr", new_callable=io.StringIO) as err, patch.object(
                b, "confirm", side_effect=AssertionError):
            self.assertEqual(self.invoke(), 2)
        self.assertIn("Signer did not match", err.getvalue())
        self.assertNotIn("Release verified", out.getvalue())
        self.stage.assert_not_called()

    def test_alternate_source_shown_before_confirmation(self):
        with patch.object(sys, "stdout", new_callable=io.StringIO) as out, patch.object(
                sys.stdout, "isatty", return_value=True), patch.object(
                sys.stdin, "isatty", return_value=True), patch.dict(
                os.environ, TERM="xterm", NO_COLOR="1"), patch("builtins.input", return_value="") as prompt:
            self.assertEqual(cli.main(ROOT, ["self", "update", "--repo", "owner/project"]), 1)
        self.assertIn("owner/project", out.getvalue())
        self.assertNotIn("\033[32m", out.getvalue())
        self.assertIn("[y/N]", prompt.call_args.args[0])
        self.stage.assert_not_called()

    def test_verbose_handoff(self):
        with patch.object(os, "geteuid", return_value=1000), patch.object(
                b, "confirm", return_value=True), patch.object(b, "elevate", return_value=0) as elevated:
            self.assertEqual(cli.main(ROOT, ["self", "update", "--verbose"]), 0)
        _, plan, data, proof = elevated.call_args.args
        self.assertEqual(self.admin(plan, data+proof), 0)
        self.assertEqual(self.verify.call_count, 2)
        for call in self.verify.call_args_list:
            self.assertFalse(call.kwargs["capture_output"])
        self.assertEqual(self.stage.call_args.args[3], ["--verbose"])

    def test_verified_dry_run(self):
        self.assertEqual(self.invoke("--tag", "v1.2.3"), 0)
        self.assertTrue(self.fetch.call_args_list[0].args[0].endswith("/releases/tags/v1.2.3"))
        self.assertTrue(self.fetch.call_args.args[0].endswith("/labctl-v1.2.3.tar.gz.json"))
        cmd = self.verify.call_args.args[0]
        for flag, expected in (("--repo", "owner/project"), ("--source-digest", self.commit),
                               ("--source-ref", "refs/tags/v1.2.3"),
                               ("--signer-workflow", "owner/project/.github/workflows/release.yml")):
            self.assertEqual(cmd[cmd.index(flag)+1], expected)
        self.assertIn("--deny-self-hosted-runners", cmd)
        self.assertIn("--bundle", cmd)
        self.assertNotIn("GH_TOKEN", self.verify.call_args.kwargs["env"])
        self.assertEqual(self.stage.call_args.args[3], ["--dry-run"])
        directory, commit, previous = self.stage.call_args.args[:3]
        self.assertEqual(commit, self.commit)
        self.assertFalse(directory.exists())

    def test_curl_uses_same_verification(self):
        with patch.object(sys, "argv", ["bootstrap.py", "--dry-run"]):
            self.assertEqual(b.entry(), 0)
        self.assertIn("--signer-workflow", self.verify.call_args.args[0])
        self.assertEqual(self.stage.call_args.args[3], ["--init", "--dry-run"])

    def test_no_activation_on_decline(self):
        with patch.object(b, "confirm", return_value=False):
            self.assertEqual(b.update(argparse.Namespace(tag=None, repo=b.UPSTREAM, dry_run=False)), 1)
        self.verify.assert_called_once()
        self.stage.assert_not_called()

    def test_user_preview_never_elevates(self):
        with patch.object(os, "geteuid", return_value=1000), patch.object(b, "elevate") as elevate:
            self.assertEqual(self.invoke(), 0)
        elevate.assert_not_called()
        self.stage.assert_not_called()

    def test_temporary_verifier(self):
        with patch.object(b, "gh_ready", return_value=False), patch.object(
                b, "temporary_gh", return_value="/temporary/gh"):
            self.assertEqual(self.invoke(), 0)
        self.assertEqual(self.verify.call_args.args[0][0], "/temporary/gh")
        self.assertIn("--with-gh", self.stage.call_args.args[3])

    def handoff(self):
        args = argparse.Namespace(tag=None, repo=b.UPSTREAM, dry_run=False)
        with patch.object(os, "geteuid", return_value=1000), patch.object(
                b, "confirm", return_value=True), patch.object(b, "elevate", return_value=0) as elevated:
            self.assertEqual(b.update(args, initial=True), 0)
        elevated.assert_called_once()
        self.stage.assert_not_called()
        code, plan, data, proof = elevated.call_args.args
        self.assertEqual(plan["flags"], ["--init"])
        self.assertEqual(plan["sha256"], hashlib.sha256(data).hexdigest())
        return code, plan, data, proof

    def admin(self, plan, payload):
        self.fetch.side_effect = [self.release]
        with patch.dict(os.environ), patch.object(os, "umask"):
            return b.receive(io.BytesIO(payload), json.dumps(plan))

    def test_handoff_rechecks_provenance(self):
        code, plan, data, proof = self.handoff()
        self.assertEqual(self.admin(plan, data+proof), 0)
        self.assertEqual(self.verify.call_count, 2)
        first, second = self.verify.call_args_list
        self.assertNotEqual(first.args[0][3], second.args[0][3])
        self.stage.assert_called_once()

    def test_handoff_rejects_changed_inputs(self):
        code, plan, data, proof = self.handoff()
        for changed in (b"x"+data[1:]+proof, data+proof+b"x"):
            with self.assertRaises(SystemExit):
                self.admin(plan, changed)
        self.stage.assert_not_called()

    def test_handoff_fails_closed(self):
        code, plan, data, proof = self.handoff()
        self.verify.side_effect = subprocess.CalledProcessError(1, "gh")
        with self.assertRaises(SystemExit):
            self.admin(plan, data+proof)
        self.stage.assert_not_called()

    def test_single_sudo_call(self):
        self.verify.return_value.returncode = 0
        self.assertEqual(b.elevate(b"code", {}, b"data", b"proof"), 0)
        self.verify.assert_called_once()
        call = self.verify.call_args
        self.assertEqual(call.args[0][:4], ["/usr/bin/sudo", "--", "/usr/bin/python3", "-IB"])
        self.assertEqual(call.kwargs["input"], b"codedataproof")

    def test_no_sudo(self):
        with patch.object(os, "geteuid", return_value=1000), patch.object(os, "access", return_value=False):
            with self.assertRaisesRegex(ValueError, "root shell"):
                b.confirm("Install", "fixture", False, False)

    def test_default_no(self):
        with patch.object(sys.stdin, "isatty", return_value=True), patch.object(
                sys.stdout, "isatty", return_value=True), patch("builtins.input", return_value=""):
            self.assertFalse(b.confirm("Install", "fixture", False, False))

    def test_verify_before_extraction(self):
        self.verify.side_effect = subprocess.CalledProcessError(1, "gh")
        with patch.object(self.d, "unpack", side_effect=AssertionError):
            self.assertEqual(self.invoke(), 2)
        self.stage.assert_not_called()

    def test_missing_verifier(self):
        with patch.object(b, "gh_ready", return_value=False), patch.object(
                b, "temporary_gh", side_effect=ValueError("missing verifier")):
            self.assertEqual(self.invoke(), 2)
        self.stage.assert_not_called()

    def test_missing_bundle(self):
        self.fetch.side_effect = [self.release, self.archive(), OSError("bundle unavailable")]
        self.assertEqual(self.invoke(), 2)
        self.verify.assert_not_called()
        self.stage.assert_not_called()

    def test_tag_moved(self):
        self.resolve.side_effect = [self.commit, "b"*40]
        self.assertEqual(self.invoke(), 2)
        self.stage.assert_not_called()

    def test_invalid_release(self):
        for invalid in (self.release.replace(b"false", b"true", 1),
                        self.release.replace(b"false}", b"true}"),
                        self.release.replace(b"v1.2.3", b"v2.0.0"), b'{}'):
            self.fetch.side_effect = [invalid]
            self.assertEqual(self.invoke("--tag", "v1.2.3"), 2)
        self.resolve.assert_not_called()
        self.stage.assert_not_called()

    def test_invalid_archive(self):
        for archive in (self.archive(data=b"v1.2.4"), self.archive(link=True),
                        self.archive("labctl-v1.2.3/../VERSION"), b"damaged"):
            self.fetch.side_effect = [self.release, archive, b"bundle"]
            self.assertEqual(self.invoke(), 2)
        self.stage.assert_not_called()

    def test_downgrade_and_replaced_tag(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            link = root/"current"
            link.symlink_to(root)
            with patch.object(b, "CURRENT", link):
                for tag in ("v1.2.4", "v1.2.3"):
                    (root/"VERSION").write_text(tag)
                    self.fetch.side_effect = [self.release]
                    self.assertEqual(self.invoke(), 2)
        self.verify.assert_not_called()

    def test_tag_resolution(self):
        ref = "refs/tags/v1.2.3"
        for line in ("", "b"*40 + "\t" + ref + "^{}\n"):
            with patch.object(subprocess, "check_output", return_value=self.commit+"\t"+ref+"\n"+line):
                self.assertEqual(self.resolve_original("owner/project", "v1.2.3", {}),
                                 "b"*40 if line else self.commit)


class Packaging(unittest.TestCase):
    def setUp(self):
        from scripts import export
        self.export = export
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)/"repo"
        self.repo.mkdir()
        self.out = Path(tmp.name)/"package.tar.gz"
        root = patch.object(export, "ROOT", self.repo)
        root.start()
        self.addCleanup(root.stop)
        self.git("init", "-q")
        for name in (*export.PATHS, *export.GITHUB_FILES, "VERSION", "guests/private"):
            path = self.repo/name
            path.parent.mkdir(parents=True, exist_ok=True)
            if name in ("bin", "scripts", "docs", "tests", "updater", "examples", "systemd"):
                path.mkdir()
                path = path/"fixture"
            path.write_text("v1.2.3\n")
        (self.repo/"updater/footprint.toml").write_bytes((ROOT/"updater/footprint.toml").read_bytes())
        for name in ("install.sh", "tests/run", "bootstrap.py", "bin/labctl", "bin/monitor"):
            path = self.repo/name
            path.touch()
            path.chmod(0o755)
        self.commit()

    def git(self, *args):
        subprocess.run(["git", *args], check=True, cwd=self.repo, capture_output=True)

    def commit(self):
        self.git("add", ".")
        self.git("-c", "user.name=Release Fixture", "-c", "user.email=release@example.invalid",
                 "commit", "-qm", "Packaging test")

    def test_portable_contents(self):
        import tarfile
        self.export.export(self.out, "v1.2.3")
        with tarfile.open(self.out) as archive:
            self.assertEqual(archive.extractfile("labctl-v1.2.3/updater/footprint.toml").read(),
                             (ROOT/"updater/footprint.toml").read_bytes())
            self.assertIn("labctl-v1.2.3/LICENSE", archive.getnames())
            self.assertIn("labctl-v1.2.3/CONTRIBUTING.md", archive.getnames())
            self.assertEqual(archive.extractfile("labctl-v1.2.3/VERSION").read(), b"v1.2.3\n")
            self.assertFalse(any(set(Path(n).parts) & {".git", ".github", "guests"}
                                 for n in archive.getnames()))
        source = self.out.with_name("source.tar")
        self.export.export(source)
        with tarfile.open(source) as archive:
            self.assertIn("LICENSE", archive.getnames())
            self.assertIn("CONTRIBUTING.md", archive.getnames())
            self.assertTrue(set(self.export.GITHUB_FILES).issubset(archive.getnames()))

    def test_bad_version_or_dirty_tree(self):
        for invalid in ("v1.2.4", "../bad", "v01.2.3"):
            with self.assertRaises(SystemExit):
                self.export.export(self.out, invalid)
        (self.repo/"README.md").write_text("changed")
        with self.assertRaises(SystemExit):
            self.export.export(self.out, "v1.2.3")
        self.assertFalse(self.out.exists())

    def test_reject_link(self):
        (self.repo/"docs/link").symlink_to("../README.md")
        self.commit()
        with self.assertRaises(SystemExit):
            self.export.export(self.out, "snapshot")
        self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
