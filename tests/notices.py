"""Release metadata and display policy. No network or deployed cache."""
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from updater import cli, notices as n


class Notices(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.marker = self.root / "VERSION"
        self.marker.write_text("v1.9.0")
        self.enterContext(patch.object(n, "CACHE", self.root / "cache"))
        self.enterContext(patch.dict(os.environ, {"LABCTL_NO_UPDATE_CHECK": "", "NO_COLOR": "1"}))
        self.now = self.enterContext(patch.object(n.time, "time", return_value=100000))
        self.latest = self.enterContext(patch("bootstrap.release_tag", return_value="v1.10.0"))
        self.output = self.enterContext(patch.object(sys, "stdout", io.StringIO()))
        self.spawn = self.enterContext(patch.object(n, "worker"))
        self.opt = cli.build_parser().parse_args(["version"])

    def run_command(self, action=lambda: 4, managed=False):
        with patch.object(n, "interactive_terminal", return_value=True):
            return n.interactive(self.root, self.opt, managed, action)

    def test_stale_and_complete_before_exit(self):
        def command():
            self.spawn.assert_called_once_with()
            print("Results")
            n.refresh(False)
            return 7
        self.assertEqual(self.run_command(command), 7)
        self.assertIn("Results\n\n  Labctl v1.9.0", self.output.getvalue())
        self.assertEqual(self.run_command(), 4)
        self.spawn.assert_called_once()
        self.assertEqual(self.output.getvalue().count("labctl self update"), 1)

    def test_daily_limit_and_new_release(self):
        n.refresh(False)
        self.run_command()
        self.now.return_value += n.DAY-1
        self.run_command()
        self.assertEqual(self.output.getvalue().count("available"), 1)
        self.now.return_value += 1
        self.run_command()
        self.latest.return_value = "v2.0.0"
        n.refresh(False)
        self.run_command()
        self.assertEqual(self.output.getvalue().count("available"), 3)

    def test_delayed_result(self):
        self.run_command()
        self.assertEqual(self.output.getvalue(), "")
        n.refresh(False)
        self.run_command()
        self.assertIn("v1.10.0", self.output.getvalue())

    def test_quick_version_uses_late_result_on_next_invocation(self):
        (self.root / "REVISION").write_text("a" * 40)
        with patch.object(n, "interactive_terminal", return_value=True):
            self.assertEqual(cli.main(self.root, ["version"]), 0)
            self.spawn.assert_called_once_with()
            self.assertNotIn("available", self.output.getvalue())
            n.refresh(False)
            self.assertEqual(cli.main(self.root, ["version"]), 0)
            self.assertIn("v1.10.0 available", self.output.getvalue())
            self.assertEqual(cli.main(self.root, []), 0)
            self.assertEqual(cli.main(self.root, ["self", "version"]), 0)
            self.assertEqual(self.output.getvalue().count("v1.10.0 available"), 1)
            self.spawn.assert_called_once_with()

    def test_usage_help_and_versions_share_footer(self):
        (self.root / "REVISION").write_text("a" * 40)
        for args in ([], ["-h"], ["--help"], ["health", "--help"],
                     ["self", "update", "-h"], ["version"], ["self", "version"]):
            with self.subTest(args=args), patch.object(n, "interactive_terminal", return_value=True):
                self.now.return_value += n.DAY + 1
                self.output.seek(0)
                self.output.truncate()
                self.spawn.reset_mock()
                self.spawn.side_effect = lambda: n.refresh(False)
                if args and args[-1] in ("-h", "--help"):
                    with self.assertRaises(SystemExit) as result:
                        cli.main(self.root, args)
                    self.assertEqual(result.exception.code, 0)
                else:
                    self.assertEqual(cli.main(self.root, args), 0)
                self.spawn.assert_called_once_with()
                output = self.output.getvalue()
                self.assertIn("usage:" if "version" not in args else "Release v1.9.0", output)
                self.assertEqual(output.count("v1.10.0 available"), 1)
                self.assertTrue(output.rstrip().endswith("labctl self update to upgrade."))

    def test_help_respects_suppression_and_errors_stay_clean(self):
        with patch.object(n, "interactive_terminal", return_value=True):
            with patch.dict(os.environ, {"LABCTL_NO_UPDATE_CHECK": "1"}):
                self.assertEqual(cli.main(self.root, []), 0)
            with patch.object(sys, "stderr", io.StringIO()), self.assertRaises(SystemExit) as result:
                cli.main(self.root, ["invalid-command"])
            self.assertEqual(result.exception.code, 2)
        with patch.object(n, "interactive_terminal", return_value=False):
            with self.assertRaises(SystemExit):
                cli.main(self.root, ["version", "--help"])
        self.spawn.assert_not_called()

    def test_failed_lookup_retains_cache(self):
        n.refresh(False)
        self.now.return_value += n.DAY
        self.latest.side_effect = OSError("offline")
        with self.assertRaises(OSError):
            n.refresh(False)
        state = n.read("release.json")
        self.assertEqual(state["latest"], "v1.10.0")
        self.now.return_value += n.RETRY-1
        n.refresh(False)
        self.assertEqual(self.latest.call_count, 2)
        self.now.return_value += 1
        self.assertTrue(n.due(state))

    def test_concurrent_and_forced(self):
        with n.lock("refresh.lock"), self.assertRaises(BlockingIOError):
            n.refresh(False)
        self.latest.assert_not_called()
        n.refresh(False)
        n.refresh(False)
        self.latest.assert_called_once()
        n.refresh(True)
        self.assertEqual(self.latest.call_count, 2)
        with n.lock("notice.lock"):
            self.assertEqual(self.run_command(), 4)
        self.assertNotIn("available", self.output.getvalue())

    def test_explicit_check(self):
        self.spawn.return_value = "v1.10.0"
        self.assertEqual(cli.main(self.root, ["self", "check"]), 0)
        self.spawn.assert_called_once_with(force=True)
        self.assertIn("labctl self update", self.output.getvalue())
        self.marker.unlink()
        self.assertEqual(cli.main(self.root, ["self", "check"]), 0)
        self.assertIn("unversioned", self.output.getvalue())

    def test_manual_notice_suppresses_automatic_repeat(self):
        n.refresh(False)
        self.spawn.return_value = "v1.10.0"
        with patch.object(n, "interactive_terminal", return_value=True):
            n.check(self.root)
            self.run_command()
            self.assertEqual(self.output.getvalue().count("available"), 1)
            n.check(self.root)
            self.assertEqual(self.output.getvalue().count("available"), 2)

    def test_unversioned_and_fresh(self):
        self.marker.unlink()
        self.run_command()
        self.spawn.assert_not_called()
        self.marker.write_text("v1.10.0")
        n.refresh(False)
        self.run_command()
        self.spawn.assert_not_called()
        self.assertEqual(self.output.getvalue(), "")

    def test_suppressed(self):
        self.run_command(managed=True)
        with patch.dict(os.environ, {"LABCTL_NO_UPDATE_CHECK":"1"}):
            self.run_command()
        with patch.object(os, "geteuid", return_value=0):
            self.assertIsNone(n.begin(self.root, self.opt, False))
        for args in (["self", "check"], ["self", "update"], ["self", "rollback"],
                     ["self", "uninstall"], ["list", "--json"]):
            self.opt = cli.build_parser().parse_args(args)
            self.run_command()
        self.spawn.assert_not_called()

    def test_current_or_invalid(self):
        for tag in ("v1.9.0", "v1.8.0", "v2.0.0-rc", None, [], "\x1b[31m"):
            n.notify("v1.9.0", tag)
        self.assertFalse(self.output.getvalue())
        n.CACHE.mkdir()
        (n.CACHE/"release.json").write_text("invalid")
        self.assertTrue(n.due(n.read("release.json")))
        self.spawn.side_effect = OSError()
        self.assertEqual(self.run_command(), 4)


if __name__ == "__main__":
    unittest.main()
