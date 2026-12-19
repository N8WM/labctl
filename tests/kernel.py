"""Offline fixtures for the read-only VM payload and host policy."""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from updater import findings, pending, pending_probe as probe

OLD = "6.12.101+deb13-amd64"
NEW = "6.12.122+deb13-amd64"


class Kernels(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.boot = self.root / "boot"
        self.boot.mkdir()
        self.cache = {}
        for release, version in [(OLD, "6.12.101-1"), (NEW, "6.12.122-1")]:
            for prefix in ("vmlinuz-", "initrd.img-"):
                (self.boot / (prefix + release)).write_bytes(b"fixture")
            self.cache["linux-image-" + release] = NS(current_state=6, current_ver=NS(ver_str=version))
        self.link = self.root / "vmlinuz"
        self.link.symlink_to("boot/vmlinuz-" + NEW)

    def images(self):
        return probe.kernel_images(self.cache, NS(CURSTATE_INSTALLED=6), OLD, self.root)

    def sample(self, flag=False, vm=True, host=False):
        first = dict(os=dict(id="debian"), flag=flag, reasons=["dbus"], running=OLD)
        extra = dict(images=self.images(), count=0, newer=[], holds=[], hold_count=0)
        return pending.decode(json.dumps(first)+"\n"+json.dumps(extra), vm=vm, host=host)

    def test_missed_debian_kernel(self):
        sample = self.sample()
        self.assertFalse(sample["flag"])
        self.assertTrue(findings.new_kernel(sample))
        self.assertIn(OLD+" -> "+NEW, pending.describe(sample))
        self.assertIn("Reboot recommended", pending.describe(sample))

    def test_both_signals_one_notice(self):
        sample = self.sample(True)
        self.assertTrue(findings.new_kernel(sample))
        notices = findings.alerts(findings.classify("vm", sample), sample, "pending")
        self.assertEqual([n.title for n in notices if "Reboot" in n.title], ["Reboot required"])

    def test_host_and_ct_ignore_guest_data(self):
        self.assertNotIn("kernel", self.sample(host=True))
        self.assertNotIn("kernel", self.sample(vm=False))

    def test_primary_only(self):
        self.link.unlink()
        self.assertIsNone(self.images())
        (self.boot / "vmlinuz").symlink_to("vmlinuz-"+OLD)
        self.assertEqual(self.sample()["kernel"]["state"], "current")
        self.link.symlink_to("boot/vmlinuz-"+NEW)
        self.assertIsNone(self.images())

    def test_incomplete(self):
        self.cache["linux-image-"+NEW].current_state = 1
        self.assertIsNone(self.images())
        self.assertTrue(self.sample(True)["flag"])
        (self.boot / ("initrd.img-"+NEW)).write_bytes(b"")
        self.cache["linux-image-"+NEW].current_state = 6
        self.assertIsNone(self.images())

    def test_missing_files_leave_flag_intact(self):
        (self.boot / ("vmlinuz-"+NEW)).unlink()
        with self.assertRaises(FileNotFoundError):
            self.images()
        sample = pending.decode(json.dumps(dict(flag=True, running=OLD, reasons=["dbus"],
                                    os=dict(id="debian"))) + "\nnull", vm=True)
        self.assertEqual(sample["kernel"]["state"], "unknown")
        self.assertEqual(sample["reasons"], ["dbus"])
        self.assertFalse(findings.new_kernel(sample))

    def test_versions(self):
        for release, version, state in [
                ("6.8.0-100-generic", "6.8.0-100.100", "newer"),
                ("6.8.0-98-generic", "6.8.0-98.98", "unknown"),
                ("6.8.0-100-generic", "6.8.0-98.98", "unknown"),
                ("6.8.0-100-aws", "6.8.0-100.100", "unknown"),
                ("malformed", "6.8.0-100.100", "unknown")]:
            images = dict(target=release, current_version="6.8.0-99.99", target_version=version)
            data = pending.kernel_state(dict(id="ubuntu"), "6.8.0-99-generic", images)
            self.assertEqual(data["state"], state, release)


if __name__ == "__main__":
    unittest.main()
