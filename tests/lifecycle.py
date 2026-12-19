"""Fixed dates and synthetic databases only. No guest or APT access."""
from datetime import date, timedelta
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from updater import lifecycle as lc, pending, pending_probe


class Lifecycle(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.debian = self.root / "debian.csv"
        self.ubuntu = self.root / "ubuntu.csv"
        self.debian.write_text("extra,version,eol-lts,release,eol,eol-elts\n"
                               "x,12,2028-06-30,2023-06-10,2026-07-11,2033-06-30\n")
        self.ubuntu.write_text("release,eol,version,eol-esm\n"
                               "2024-04-25,2029-05-31,24.04 LTS,2034-04-25\n"
                               "2025-04-17,2026-01-15,25.04\n")
        mock = patch.object(lc, "provenance", return_value=("1", "matches_cached_candidate"))
        self.source = mock.start()
        self.addCleanup(mock.stop)

    def result(self, day, distro="debian", version="12", host=False):
        return lc.assess(dict(id=distro, version=version), host=host,
                         today=day, root=self.root)

    def test_one_parse_per_distribution_even_across_dates(self):
        with patch.object(lc.csv, "DictReader", wraps=lc.csv.DictReader) as reader:
            self.assertEqual(self.result(date(2025,1,1))["status"], "supported")
            self.assertEqual(self.result(date(2027,1,1))["status"], "lts_only")
            self.result(date(2027,1,1), "ubuntu", "24.04")
            self.result(date(2027,1,1), "ubuntu", "25.04")
            self.assertEqual(reader.call_count, 2)

    def test_failed_read_is_local_to_invocation(self):
        original = self.debian.read_text()
        self.debian.unlink()
        day = date(2027,1,1)
        self.assertEqual(self.result(day)["status"], "unknown")
        self.debian.write_text(original)
        self.assertEqual(self.result(day)["status"], "unknown")
        lc.releases.cache_clear()
        self.assertEqual(self.result(day)["status"], "lts_only")

    def test_debian_boundaries(self):
        standard, lts = date(2026, 7, 11), date(2028, 6, 30)
        for end in (standard, lts):
            self.assertEqual(self.result(end-timedelta(days=181))["status"],
                             "supported" if end == standard else "lts_only")
            for days in (180, 1, 0):
                row = self.result(end-timedelta(days=days))
                self.assertEqual(row["status"], "expiring")
                self.assertEqual(row["days_left"], days)
                self.assertEqual(row["end"], end.isoformat())
        self.assertEqual(self.result(standard+timedelta(days=1))["phase"], "lts")
        self.assertEqual(self.result(lts+timedelta(days=1))["status"], "expired")

    def test_ubuntu_no_paid_assumption(self):
        for version, expected in (("24.04","supported"), ("25.04","expired")):
            row = self.result(date(2026,12,16),"ubuntu",version)
            self.assertEqual(row["status"],expected)
        self.assertEqual(self.result(date(2029,6,1),"ubuntu","24.04")["status"],"expired")

    def test_unknown(self):
        for name, version in (("debian","99"), ("ubuntu","24"), ("alpine","3.1"),
                              ("../etc","0"), ("ubuntu",None), ([],{})):
            self.assertEqual(self.result(date(2026,1,1),name,version)["status"],"unknown")
        self.assertEqual(self.result(date(2020,1,1))["status"],"unknown")

    def test_bad_source(self):
        original = self.debian.read_text()
        self.debian.unlink()
        self.assertEqual(self.result(date(2027,1,1))["status"],"unknown")
        for text in ("", original.replace("eol-lts","other"), original + original,
                     original.replace("2028-06-30",""),original.replace("2028-06-30","2028-13-42"),
                     original.replace("2028-06-30","2025-12-31")):
            lc.releases.cache_clear()
            self.debian.write_text(text)
            self.assertEqual(self.result(date(2027,1,1))["status"],"unknown")

    def test_source_version_and_base_only(self):
        row = self.result(date(2026,1,1),host=True)
        self.assertEqual(row["source_version"],"1")
        self.assertIn("PVE unverified",lc.describe(row))
        self.source.return_value=("1","newer_data_available")
        self.assertEqual(self.result(date(2026,1,1))["reason"],"outdated_source")
        self.source.return_value=(None,"unknown")
        self.assertEqual(self.result(date(2026,1,1))["status"],"unknown")

    def test_missing_release_does_not_lose_marker_or_packages(self):
        raw = json.dumps(dict(flag=True, reasons=["dbus"], os={"id":"test","version":"1"}))
        pkg = dict(count=0,hold_count=0,newer=[],holds=[])
        sample = pending.decode((raw+"\n"+json.dumps(pkg)).encode())
        self.assertEqual(sample["lifecycle"]["status"],"unknown")
        self.assertTrue(sample["flag"])
        self.assertEqual(sample["packages"],pkg)

    def test_probe_identity(self):
        with patch.object(pending_probe.platform,"freedesktop_os_release",
                          return_value=dict(ID="ubuntu", VERSION_ID="24.04", ID_LIKE="debian")):
            self.assertEqual(pending_probe.identity(),{"id":"ubuntu","version":"24.04"})
        with patch.object(pending_probe.platform,"freedesktop_os_release",side_effect=OSError):
            self.assertIsNone(pending_probe.identity())

    def test_untrusted_history(self):
        self.assertNotIn("\x1b",lc.describe(dict(id="\x1b[2J",status=["supported"],
                                               version="\x1b",reason="\x1b")))
        self.assertEqual(lc.describe(None),"")


class Source(unittest.TestCase):
    def test_local_candidate(self):
        for responses,expected in [
            (["installed 1","Version: 1"],("1","matches_cached_candidate")),
            (["installed 1","Version: 2",""],("1","newer_data_available")),
            (["installed 1",OSError()],("1","unknown")),
            ([OSError()],(None,"unknown"))]:
            with patch.object(lc,"command",side_effect=responses):
                self.assertEqual(lc.provenance.__wrapped__(),expected)


if __name__=="__main__":
    unittest.main(verbosity=2)
