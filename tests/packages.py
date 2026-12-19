"""Exercise only the package policy with fake tools in the offline test harness."""
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest


class PackagePolicy(unittest.TestCase):
    def exercise(self, source, fail=0, mode="update", dirty=False):
        text = source.read_text()
        self.assertIn("set -euo pipefail", text)
        block = text.split("# Package maintenance\n", 1)[1].split("# End package maintenance", 1)[0]
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for command in ("apt-get", "dpkg"):
                tool = base / command
                tool.write_text("""#!/bin/bash
cd "${0%/*}" || exit 90
echo "${0##*/} $*" >>calls
n=$(/usr/bin/wc -l <calls)
if [[ $n == FAIL ]]; then
    if [[ DIRTY == yes ]]; then echo incomplete; else exit 42; fi
fi
if [[ $* == *autoremove* ]]; then echo 'Removing simulated-package'; fi
""".replace("FAIL",str(fail)).replace("DIRTY","yes" if dirty else "no"))
                tool.chmod(0o700)
            # The env -i wrappers use absolute paths. Substitute only those tools.
            block = re.sub(r"(?<![\w/-])(?:/usr/bin/)?(apt-get|dpkg)(?= )",
                           lambda m: str(base / m[1]), block)
            result = subprocess.run(["/bin/bash","-euc",block],cwd=tmp,
                                    env={"mode":mode,"PATH":tmp},capture_output=True,
                                    text=True,timeout=5)
            calls = (base/"calls").read_text().splitlines()
            return result, calls

    HOST = Path("updater/host.sh")

    def test_order_and_flags(self):
        src = self.HOST
        with self.subTest(script=src):
            result,calls=self.exercise(src)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertIn("Removing simulated-package",result.stdout)
            args=[line.split() for line in calls]
            upgrades=[i for i,a in enumerate(args) if "dist-upgrade" in a]
            preview,apply=upgrades
            self.assertIn("-s",args[preview])
            self.assertIn("-y",args[apply])
            self.assertNotIn("-s",args[apply])
            for i in upgrades:
                self.assertIn("--no-remove",args[i])
            cleanup,=[i for i,a in enumerate(args) if "autoremove" in a]
            self.assertIn("-y",args[cleanup])
            self.assertTrue(any("update" in a for a in args[:preview]))
            for segment in (args[apply+1:cleanup],args[cleanup+1:]):
                self.assertTrue(any("--audit" in a for a in segment))
                self.assertTrue(any("check" in a for a in segment))

    def test_failure_stops_following_steps(self):
        src = self.HOST
        _,expected=self.exercise(src)
        for n in range(1,len(expected)+1):
            with self.subTest(script=src,step=n):
                result,calls=self.exercise(src,fail=n)
                self.assertEqual(result.returncode,42,result.stderr)
                self.assertEqual(calls,expected[:n])

    def test_audit_output_blocks_cleanup(self):
        src = self.HOST
        _,expected=self.exercise(src)
        first=next(i for i,line in enumerate(expected,1) if "--audit" in line.split())
        result,calls=self.exercise(src,fail=first,dirty=True)
        self.assertNotEqual(result.returncode,0)
        self.assertNotIn("autoremove"," ".join(calls))


if __name__=="__main__":
    unittest.main(verbosity=2)
