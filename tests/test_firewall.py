"""Windows Firewall check and fix (no real PowerShell or UAC)."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import kumanda_firewall as fw  # noqa: E402

EXE = r"C:\Users\a\AppData\Local\Programs\League Remote\Kumanda.exe"


def rule(action, profile):
    return {"a": action, "p": profile}


class EvaluateTest(unittest.TestCase):
    def test_statuses(self):
        on = ["Domain", "Private", "Public"]
        self.assertEqual(fw.evaluate([rule("Allow", "Any")], ["Private"], on), "ok")
        self.assertEqual(fw.evaluate([], ["Private"], on), "missing")
        # The Windows prompt answered with "Private" only, network is Public: allow private + block public
        self.assertEqual(fw.evaluate([rule("Allow", "Private"), rule("Block", "Public")], ["Public"], on), "blocked")
        self.assertEqual(fw.evaluate([rule("Allow", "Private"), rule("Block", "Public")], ["Private"], on), "ok")
        # A dismissed prompt: block rules win over an allow rule
        self.assertEqual(fw.evaluate([rule("Allow", "Any"), rule("Block", "Private, Public")], ["Private"], on),
                         "blocked")
        self.assertEqual(fw.evaluate([rule("Allow", "Domain, Private")], ["DomainAuthenticated"], on), "ok")

    def test_firewall_off_or_no_network_is_ok(self):
        self.assertEqual(fw.evaluate([], ["Public"], ["Private"]), "ok")
        self.assertEqual(fw.evaluate([], [], ["Private", "Public"]), "ok")


class FirewallTest(unittest.TestCase):
    def make(self, out, elevate=lambda params: "ok"):
        self.outs = list(out) if isinstance(out, list) else [out]
        self.params = []

        def run():
            return self.outs.pop(0) if len(self.outs) > 1 else self.outs[0]

        def elev(params):
            self.params.append(params)
            return elevate(params)

        return fw.Firewall(exe=EXE, supported=True, run=run, elevate=elev, log=lambda *_: None)

    def test_check_parses_powershell_json(self):
        # One rule / one category come as objects, not lists (ConvertTo-Json)
        f = self.make(json.dumps({"rules": {"a": "Block", "p": "Public"}, "cats": "Public", "on": ["Public"]}))
        self.assertEqual(f.check(), "blocked")
        self.assertEqual(self.make("garbage").check(), "unknown")
        self.assertEqual(self.make("").check(), "ok")

    def test_unsupported_does_nothing(self):
        f = fw.Firewall(exe=EXE, supported=False, run=lambda: self.fail("ran"), elevate=lambda p: self.fail("ran"))
        self.assertEqual(f.check(), "unknown")
        self.assertEqual(f.fix(), "failed")
        self.assertEqual(f.public()["status"], "unknown")

    def test_fix_runs_one_elevated_command_and_rechecks(self):
        ok = json.dumps({"rules": [{"a": "Allow", "p": "Any"}], "cats": ["Public"], "on": ["Public"]})
        f = self.make(ok)
        self.assertEqual(f.fix(), "ok")
        self.assertEqual(len(self.params), 1)
        p = self.params[0]
        self.assertIn(f'delete rule name=all program="{EXE}"', p)
        self.assertIn('add rule name="League Remote" dir=in action=allow', p)
        self.assertIn("profile=any", p)
        self.assertEqual(f.public()["status"], "ok")

    def test_fix_declined_or_not_effective(self):
        self.assertEqual(self.make("{}", elevate=lambda p: "cancelled").fix(), "cancelled")
        still = json.dumps({"rules": [{"a": "Block", "p": "Any"}], "cats": ["Private"], "on": ["Private"]})
        self.assertEqual(self.make(still).fix(), "failed")



class CheckScriptTest(unittest.TestCase):
    def test_rules_read_through_com_by_expanded_path(self):
        code = "\n".join(l for l in fw._PS.splitlines() if not l.lstrip().startswith("#"))
        self.assertNotIn("Get-NetFirewallApplicationFilter", code)  # access denied without admin rights
        self.assertNotIn("Get-NetFirewallRule", code)
        self.assertIn("HNetCfg.FwPolicy2", fw._PS)
        self.assertIn("ExpandEnvironmentVariables", fw._PS)
        self.assertIn("-ieq $exe", fw._PS)

if __name__ == "__main__":
    unittest.main()


class RenameFirewallTest(unittest.TestCase):
    """Kumanda.exe -> League Remote.exe: the rule must follow the exe before the move."""

    NEW = [r"C:\K\League Remote.exe", r"C:\L\League Remote\League Remote.exe"]
    OLD = r"C:\K\Kumanda.exe"

    def make(self, out="{}", elevate=lambda params: "ok"):
        self.params, self.checks = [], 0

        def run(exe=None):
            self.checks += 1
            return out

        def elev(params):
            self.params.append(params)
            return elevate(params)

        return fw.Firewall(exe=self.OLD, supported=True, run=run, elevate=elev, log=lambda *_: None)

    def test_command_adds_every_new_path_and_removes_the_old(self):
        c = fw.fix_command(self.NEW, remove=[self.OLD])
        for p in self.NEW + [self.OLD]:
            self.assertIn(f'delete rule name=all program="{p}"', c)
        for p in self.NEW:
            self.assertIn(f'add rule name="League Remote" dir=in action=allow program="{p}" enable=yes profile=any', c)
        self.assertNotIn(f'action=allow program="{self.OLD}"', c)
        self.assertLess(c.rindex("delete rule"), c.index("add rule"), "deletes first, adds last")
        self.assertIn(" && ", c, "every add must succeed for an ok exit code")

    def test_single_exe_command_is_unchanged(self):
        self.assertEqual(fw.fix_command(EXE), f'/c netsh advfirewall firewall delete rule name=all program="{EXE}"'
                         f' & netsh advfirewall firewall add rule name="League Remote" dir=in action=allow'
                         f' program="{EXE}" enable=yes profile=any')

    def test_has_allow_rule(self):
        allow = json.dumps({"rules": {"a": "Allow", "p": "Private"}, "cats": [], "on": []})
        self.assertTrue(self.make(allow).has_allow_rule())
        self.assertFalse(self.make(json.dumps({"rules": [{"a": "Block", "p": "Any"}]})).has_allow_rule())
        self.assertFalse(self.make("garbage").has_allow_rule())
        self.assertFalse(fw.Firewall(exe=EXE, supported=False).has_allow_rule())

    def test_pending_rename_then_approved(self):
        allowed = []
        f = self.make()
        f.on_rename_allowed = lambda: allowed.append(1)
        f.rename_pending(self.NEW, remove=[self.OLD])
        self.assertEqual(f.public()["status"], "rename")
        checks = self.checks
        self.assertEqual(f.fix(), "ok")
        self.assertIn(f'program="{self.NEW[1]}"', self.params[0])
        self.assertEqual(self.checks, checks, "no re-check of the old exe (its rules were just removed)")
        self.assertEqual(allowed, [1])
        self.assertNotEqual(f.status(), "rename")

    def test_declined_rename_stays_pending(self):
        allowed = []
        f = self.make(elevate=lambda p: "cancelled")
        f.on_rename_allowed = lambda: allowed.append(1)
        f.rename_pending(self.NEW, remove=[self.OLD])
        self.assertEqual(f.fix(), "cancelled")
        self.assertEqual(allowed, [])
        self.assertEqual(f.public()["status"], "rename")
