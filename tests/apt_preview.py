"""Synthetic APT operation streams, package metadata and transports only."""
import io
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace as Obj
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from updater import apt_preview as preview, apt_probe as probe, cli, inventory

OPS="""Inst firmware [1] (2 Debian [all])
Inst firmware-data (2 Debian [all])
Conf firmware-data (2 Debian [all])
Conf firmware (2 Debian [all])
"""
EMPTY=dict(upgraded=0, added=0, names=[], archive_bytes=0)
SPLIT=dict(upgraded=1, added=1, names=["firmware-data"], archive_bytes=35)


class TestPreview(unittest.TestCase):
    def test_dependency_split(self):
        def package(current, size):
            return Obj(version_list=[Obj(ver_str="2", size=size)], current_ver=current)
        cache={"firmware":package(Obj(ver_str="1"), 15), "firmware-data":package(None, 20)}
        self.assertEqual(probe.estimate(probe.operation_rows(OPS), cache, lambda a,b:int(a)-int(b)), SPLIT)
        self.assertEqual(probe.estimate({}, {}, None), EMPTY)
        with self.assertRaises(ValueError):
            probe.estimate({"firmware":"3"}, cache, None)

    def test_unrecognized_operations_never_mean_zero(self):
        for text in ("Remv important [1]", "Warning", "Inst a (1)", "Conf b (2)",
                     OPS+OPS, OPS.replace("Conf firmware (2","Conf firmware (3")):
            with self.subTest(text=text), self.assertRaises(ValueError):
                probe.operation_rows(text)

    def test_invalid_evidence(self):
        self.assertEqual(preview.decode(json.dumps(SPLIT)),SPLIT)
        for change in (dict(added=True),dict(names=[]),dict(names=["bad\\nname"]),
                       dict(archive_bytes=-1),dict(archive_bytes=0),dict(extra="field")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                preview.decode(json.dumps(dict(SPLIT, **change)))

    def test_simulation_flags(self):
        for host in (True,False):
            apt=Obj(init=lambda:None,config=Obj(set=lambda *a:None))
            with patch.dict(sys.modules, apt_pkg=apt), patch.object(subprocess, "run") as run:
                run.return_value=Obj(returncode=1)
                self.assertEqual(probe.simulate(host),{"error":"simulation_failed"})
                args=run.call_args.args[0]
                for required in ("APT::Get::Show-User-Simulation-Note=false", "--simulate","--no-remove","Dir::Cache::pkgcache=","Dir::Cache::srcpkgcache="):
                    self.assertIn(required,args)
                self.assertNotIn("update",args)
                self.assertEqual("dist-upgrade" in args, host)
                self.assertEqual("--with-new-pkgs" in args, not host)

    def test_partial_results_and_skips(self):
        guests=[inventory.Guest(name,i,"lxc") for i,name in enumerate(("a","b","c"),900)]
        rows=[dict(name=name,status="planned",actions=["app update"]) for name in ("a","b")]
        rows.append(dict(name="c",status="stopped"))
        report=dict(items=rows)
        with patch.object(preview,"probe",side_effect=lambda g,s: SPLIT if g.name=="a" else dict(error="unavailable")) as fake:
            self.assertFalse(preview.apply(report,guests))
            self.assertEqual(fake.call_count,2)
        self.assertNotIn("apt",rows[2])
        self.assertEqual(report["apt_totals"],dict(verified=1,eligible=2,added=1,upgraded=1,archive_bytes=35))

    def test_cached_simulation_is_opt_in(self):
        with patch.object(preview,"probe",return_value=EMPTY) as fake, patch.object(sys,"stdout",io.StringIO()) as out:
            self.assertEqual(cli.main(ROOT,["plan","host"]),0)
            fake.assert_not_called()
            self.assertEqual(cli.main(ROOT,["plan","--packages","host"]),0)
            fake.assert_called_once()
            self.assertIn("Guarded APT", out.getvalue())
            self.assertIn("0 upgrades",out.getvalue())
            with patch.object(sys,"stderr",io.StringIO()), self.assertRaises(SystemExit):
                cli.main(ROOT,["update","demo","--packages"])

    def test_timeout(self):
        with patch.object(subprocess,"run",side_effect=subprocess.TimeoutExpired("fixture",1)):
            self.assertEqual(preview.probe(None,"fixture"),dict(error="unavailable"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
