"""Exercise host rules with synthetic guests and a temporary site."""
from contextlib import chdir
from dataclasses import replace
import os
from pathlib import Path
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from updater import capture_policy as policy, checks, footprint, health, health_mirror, inventory, paths


class Rules(unittest.TestCase):
    def setUp(self):
        self.layout = footprint.load()
        self.web = inventory.Guest("web", 901, "lxc", files={"update": "a"*64})
        self.names = ["web", "db"]

    def test_inherit_and_restore(self):
        base = policy.resolve({}, self.names)
        empty = {"capture":{"include":[], "exclude":[]}, "guests":{"db":{"capture":{}}}}
        self.assertEqual(base, policy.resolve(empty, self.names))
        self.assertTrue(base["web"].candidate(self.layout.code_root+"/lib/deep/task"))
        self.assertFalse(base["web"].candidate("/etc/labctl/random"))
        with patch.object(footprint, "load", return_value=replace(self.layout, workflow="/etc/new/workflow")):
            changed = policy.resolve(empty, self.names)
            self.assertTrue(changed["web"].candidate("/etc/new/workflow"))
            self.assertFalse(changed["web"].candidate(self.layout.workflow))
        self.assertEqual(policy.resolve(empty, self.names), base)

    def test_privileged_configuration_opt_in(self):
        path = self.layout.sudoers
        self.assertNotIn(path, policy.resolve({}, self.names)["web"].exact)
        data = {"capture":{"include":[path]}, "guests":{"web":{"capture":{"exclude":[path]}}}}
        rules = policy.resolve(data, self.names)
        self.assertIn(path, rules["db"].exact)
        self.assertNotIn(path, rules["web"].exact)

    def test_conflict_and_scope(self):
        path = "/etc/app/service.conf"
        data = {"capture":{"include":[path, path], "exclude":["**/workflow.toml"]},
                "guests":{"web":{"capture":{"include":[self.layout.workflow,"/opt/app/job"],
                                           "exclude":[path]}}}}
        rules = policy.resolve(data, self.names)
        self.assertTrue(rules["db"].candidate(path))
        self.assertFalse(rules["web"].candidate(path))
        self.assertTrue(rules["web"].candidate(self.layout.workflow))
        self.assertFalse(rules["db"].candidate(self.layout.workflow))
        self.assertTrue(rules["web"].candidate("/opt/app/job"))
        self.assertFalse(rules["db"].candidate("/opt/app/job"))
        self.assertEqual(len(rules["web"].exact), 2)

    def test_layer_precedence(self):
        data = tomllib.loads(footprint.MANIFEST.read_text())
        data["capture"] = {"exclude":["*.bak", "workflow.toml"]}
        layout = footprint.parse(data)
        path = layout.code_root+"/lib/review.bak"
        with patch.object(footprint, "load", return_value=layout):
            def selected(site, guest):
                rules = {"capture":site, "guests":{"web":{"capture":guest}}}
                return policy.resolve(rules, self.names)["web"]
            include = {"include":[path, layout.workflow]}
            conflict = dict(include, exclude=["*.bak"])
            self.assertFalse(selected({}, {}).candidate(path))
            self.assertFalse(selected({"exclude":[]}, {}).candidate(layout.workflow))
            self.assertTrue(selected(include, {}).candidate(path))
            self.assertTrue(selected(include, {}).candidate(layout.workflow))
            self.assertFalse(selected(include, {}).candidate(path+".bak"))
            self.assertFalse(selected(conflict, {}).candidate(path))
            self.assertTrue(selected(conflict, include).candidate(path))
            self.assertFalse(selected(include, conflict).candidate(path))
            with self.assertRaises(ValueError):
                selected({"exclude":["**"]}, {"include":[layout.code_root+"/.env"]})

    def test_shipped_exclusion_schema(self):
        data = tomllib.loads(footprint.MANIFEST.read_text())
        data.pop("capture", None)
        self.assertEqual(footprint.parse(data).exclusions, frozenset())
        for bad in ({"include":[]}, {"exclude":"*"}, {"exclude":["../bad"]}):
            with self.assertRaises(ValueError):
                footprint.parse(dict(data, capture=bad))

    def test_patterns(self):
        root = self.layout.code_root
        data = {"capture":{"exclude":["*.bak", "cache/", "/**/lib/**/a?.py", root+"/tmp/*"]}}
        rules = policy.resolve(data, self.names)["web"]
        for suffix in ("file.bak", "lib/a1.py", "lib/v2/a2.py", "cache/data", "x/cache/sub/b", "tmp/x"):
            self.assertFalse(rules.candidate(root+"/"+suffix), suffix)
        for suffix in ("file.BAK", "lib/a12.py", "tmp/a/file", "x/tmp/x", "cached/data"):
            self.assertTrue(rules.candidate(root+"/"+suffix), suffix)

    def test_invalid(self):
        cases = [{"schema":1}, {"commands":{}}, {"guests":{"typo":{}}}, {"guests":{"web":{"include":[]}}},
                 {"capture":{"exclude":"*"}}, {"capture":{"privileged":True}}, {"capture":[]}]
        for path in ["relative", "/../bad", "/x//y", "/a/", "/x/*", "/etc/shadow", "/run/key",
                     "/etc/app/.env", "/etc/app/key.pem", "/root/.ssh/config", "/etc/labctl", 5]:
            cases.append({"capture":{"include":[path]}})
        for value in ("!", "!x", "", "./foo", "a/../b", "ab**", "[xy]", "a//b", 7):
            cases.append({"capture":{"exclude":[value]}})
        for case in cases:
            with self.subTest(case=case), self.assertRaises(ValueError):
                policy.resolve(case, self.names)

    def test_no_integrity_or_execution_override(self):
        before = checks.probe(self.web)
        rules = policy.resolve({"capture":{"exclude":["**"]}}, self.names)["web"]
        self.assertFalse(rules.candidate(self.layout.update))
        self.assertEqual(checks.probe(self.web), before)
        self.assertIn("a"*64, before[4])
        self.assertIn(self.layout.health, health.command(self.web, "check"))
        for name in (".env", "key.pem", ".git/config", "id_ed25519"):
            self.assertFalse(policy.resolve({}, self.names)["db"].candidate(self.layout.code_root+"/"+name))


class Site(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(tempfile.TemporaryDirectory())))
        self.enterContext(patch.object(paths, "SITE", Path("site")))
        self.enterContext(patch.object(policy, "ROOT_UID", os.getuid()))
        paths.SITE.mkdir(mode=0o700)
        self.file = paths.SITE/"footprint.toml"
        self.guests = [inventory.Guest("web", 901, "lxc")]

    def test_site_checks(self):
        self.assertTrue(policy.load(self.guests)["web"].candidate(footprint.load().update))
        self.file.write_text("[capture]")
        with patch.object(policy, "ROOT_UID", os.getuid()+1), self.assertRaises(ValueError):
            policy.load(self.guests)
        for path in (self.file, paths.SITE):
            path.chmod(0o777)
            with self.assertRaises(ValueError):
                policy.load(self.guests)
            path.chmod(0o700)
        self.file.write_bytes(b"x"*(policy.LIMIT+1))
        with self.assertRaises(ValueError):
            policy.load(self.guests)
        self.file.unlink()
        self.file.symlink_to("missing")
        with self.assertRaises(ValueError):
            policy.load(self.guests)
        self.file.unlink()
        os.mkfifo(self.file)
        with self.assertRaises(ValueError):
            policy.load(self.guests)

    def test_health_excluded_before_contact(self):
        with patch.object(inventory, "load", return_value=self.guests), patch.object(
                health_mirror.planner, "resources", side_effect=AssertionError), patch.object(
                health_mirror, "capture", side_effect=AssertionError):
            self.file.write_text('[guests.web.capture]\nexclude=["health"]')
            self.assertEqual(health_mirror.main(["web"]), 0)
            self.file.write_text("not valid")
            self.assertEqual(health_mirror.main(["web"]), 2)


if __name__ == "__main__":
    unittest.main()
