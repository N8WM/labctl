"""Run the real APT solver against disposable indexes in the offline test namespace."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def package(name, version, fields=""):
    return (f"Package: {name}\nVersion: {version}\nArchitecture: amd64\n"
            f"Maintainer: Fixture <fixture@example.invalid>\nDescription: sample\n{fields}\n")


class Solver(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = base = Path(tmp.name)
        for d in ("etc/apt/sources.list.d","etc/apt/apt.conf.d","etc/apt/preferences.d",
                  "var/lib/apt/lists/partial","var/lib/dpkg","var/cache/apt/archives/partial","var/log/apt"):
            (base/d).mkdir(parents=True)
        config = base/"fixture.conf"
        config.write_text(f'''Dir "{base}";
Dir::Etc "{base}/etc/apt";
Dir::State "{base}/var/lib/apt";
Dir::State::status "{base}/var/lib/dpkg/status";
Dir::Cache "{base}/var/cache/apt";
Dir::Log "{base}/var/log/apt";
APT::Architecture "amd64";
APT::Install-Recommends "true";
Acquire::Languages "none";
''')
        self.env = dict(os.environ, APT_CONFIG=str(config))
        (base/"etc/apt/sources.list").write_text("deb [trusted=yes] file:/fixture ./\n")
        self.status = base/"var/lib/dpkg/status"
        self.status.touch()
        # Ask APT for its own list filename. No network, package fetch or refresh.
        paths = subprocess.check_output(["/usr/bin/apt-get","indextargets","--no-release-info",
            "--format","$(FILENAME)","Identifier: Packages"],env=self.env,text=True,timeout=5)
        filename, = paths.strip().splitlines()
        self.index = Path(filename)
        self.assertEqual(self.index.parent, base/"var/lib/apt/lists")

    def solve(self, installed, available, host=False):
        self.status.write_text("".join(package(n,1,f"Status: {state} ok installed\n")
                                      for n,state in installed.items()))
        self.index.write_text("".join(package(n,2,f"Filename: {n}.deb\nSize: 100\n"+extra)
                                     for n,extra in available.items()))
        before = self.status.read_bytes()
        data = subprocess.check_output([sys.executable,"-IB",ROOT/"updater/apt_probe.py",
                                        "host" if host else "guest"],env=self.env,timeout=10)
        self.assertEqual(before, self.status.read_bytes())
        return json.loads(data)

    def test_split_and_recommendations(self):
        row = self.solve({"firmware":"install"}, {"firmware":"Depends: blobs\n",
                         "blobs":"Recommends: tools\n","tools":""})
        self.assertEqual(row,dict(upgraded=1, added=2, names=["blobs","tools"], archive_bytes=300))

    def test_explicit_hold(self):
        row = self.solve({"firmware":"hold"}, {"firmware":"Depends: blobs\n","blobs":""})
        self.assertEqual(row,dict(upgraded=0,added=0,names=[],archive_bytes=0))

    def test_phased_policy(self):
        config = self.root/"fixture.conf"
        baseline = config.read_text()
        for policy, expected in (("Never",0),("Always",1)):
            with self.subTest(policy=policy):
                config.write_text(baseline + f'APT::Get::{policy}-Include-Phased-Updates "true";\n')
                result = self.solve({"phased":"install"}, {"phased":"Phased-Update-Percentage: 10\n"})
                self.assertEqual(result["upgraded"],expected)

    def test_no_removals(self):
        installed = {"mainpkg":"install","keepme":"install"}
        available = {"mainpkg":"Conflicts: keepme\n"}
        self.assertEqual(self.solve(installed,available)["upgraded"],0)
        result = self.solve(installed,available,host=True)
        # Solver versions may hold the conflicting upgrade or refuse the plan.
        self.assertTrue(result.get("error")=="simulation_failed" or result.get("upgraded")==0,result)

if __name__ == "__main__":
    unittest.main(verbosity=2)
