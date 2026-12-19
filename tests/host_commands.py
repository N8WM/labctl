"""Check the bundled host health receipt with simulated commands."""
import json
from pathlib import Path
import subprocess
import unittest


class HostCommands(unittest.TestCase):
    def test_portable_receipt(self):
        path = Path("examples/host-health")
        for tool in ("","dpkg","systemctl"):
            src = path.read_text()
            for name in ("dpkg","systemctl"):
                src=src.replace("/usr/bin/"+name, "/bin/false" if name==tool else "/bin/true")
            proc=subprocess.run(["/usr/bin/python3","-IB","-c",src],capture_output=True)
            doc=json.loads(proc.stdout)
            self.assertEqual(len(doc["checks"]),5)
            self.assertEqual(doc["ok"],not tool)
            self.assertEqual(proc.returncode,int(bool(tool)))


if __name__=="__main__":
    unittest.main()
