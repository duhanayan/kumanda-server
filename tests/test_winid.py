"""Windows notification identity: the toast names "League Remote" with its icon, not the exe file name."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import kumanda_winid as w  # noqa: E402


class FakeKey:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeWinreg:
    HKEY_CURRENT_USER = "HKCU"
    REG_SZ = 1

    def __init__(self, fail=False):
        self.fail, self.keys, self.values, self.deleted = fail, [], {}, []

    def DeleteKey(self, root, key):
        self.deleted.append(key)
        raise OSError("missing")

    def CreateKey(self, root, key):
        if self.fail:
            raise OSError("denied")
        self.keys.append((root, key))
        return FakeKey()

    def SetValueEx(self, k, name, reserved, kind, value):
        self.values[name] = value


class FakeShell:
    def __init__(self, result=0):
        self.result, self.ids = result, []

    def SetCurrentProcessExplicitAppUserModelID(self, app_id):
        self.ids.append(app_id)
        return self.result


class WinIdTest(unittest.TestCase):
    def test_registers_name_icon_and_process_id(self):
        reg, shell = FakeWinreg(), FakeShell()
        self.assertTrue(w.register(r"C:\x\kumanda.png", winreg=reg, shell32=shell))
        self.assertEqual(reg.keys, [("HKCU", r"Software\Classes\AppUserModelId\LeagueRemote.App")])
        self.assertEqual(reg.deleted, [r"Software\Classes\AppUserModelId\LeagueRemote.Desktop"], "old ID removed")
        self.assertEqual(reg.values["DisplayName"], "League Remote")
        self.assertEqual(reg.values["IconUri"], r"C:\x\kumanda.png")
        self.assertEqual(shell.ids, ["LeagueRemote.App"])

    def test_failures_are_reported_not_raised(self):
        self.assertFalse(w.register("x", winreg=FakeWinreg(fail=True), shell32=FakeShell()))
        self.assertFalse(w.register("x", winreg=FakeWinreg(), shell32=FakeShell(result=-1)))

    def test_same_id_as_the_installer_shortcut(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "packaging", "windows", "installer.iss"), encoding="utf-8") as f:
            iss = f.read()
        self.assertIn(f'AppUserModelID: "{w.APP_ID}"', iss)
        self.assertIn("AppUserModelId\\" + w.APP_ID, iss)

    def test_notification_icon_is_the_bright_mark_on_a_transparent_ground(self):
        from PIL import Image
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        path = os.path.join(root, "assets", "icon", w.NOTIFICATION_ICON)
        with Image.open(path) as im:
            self.assertEqual((im.mode, im.size), ("RGBA", (256, 256)))
            self.assertEqual([im.getpixel(p)[3] for p in ((0, 0), (255, 0), (0, 255), (255, 255))], [0] * 4)
            solid = [p for p in im.getdata() if p[3] > 200]
            self.assertGreater(len(solid), 256 * 256 // 4)
            dark = [p for p in solid if max(p[:3]) < 90]
            self.assertLess(len(dark), len(solid) // 50, "Windows 10 inverts a dark icon in dark mode")
        with open(os.path.join(root, "league-remote.spec"), encoding="utf-8") as f:
            self.assertIn(w.NOTIFICATION_ICON, f.read(), "packaged with the app")

    def test_setup_is_a_no_op_off_windows_or_from_source(self):
        if sys.platform != "win32" or not getattr(sys, "frozen", False):
            self.assertFalse(w.setup())


if __name__ == "__main__":
    unittest.main()
