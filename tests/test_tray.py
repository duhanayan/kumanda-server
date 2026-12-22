import json
import os
import plistlib
import shutil
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import kumanda_tray as kt  # noqa: E402


def tmpdir(test):
    d = tempfile.mkdtemp()
    test.addCleanup(lambda: shutil.rmtree(d, ignore_errors=True))
    return d


class FakeRegistry:
    """HKCU Run values by name; `value` is the app's own value ("League Remote")."""

    def __init__(self, value=None, **others):
        self.values = {kt.WIN_RUN_VALUE: value, **others}
        self.writes = 0

    @property
    def value(self):
        return self.values.get(kt.WIN_RUN_VALUE)

    def get(self, name=kt.WIN_RUN_VALUE):
        return self.values.get(name)

    def set(self, value, name=kt.WIN_RUN_VALUE):
        self.values[name] = value
        self.writes += 1

    def delete(self, name=kt.WIN_RUN_VALUE):
        self.values[name] = None


class AutostartTest(unittest.TestCase):
    def test_windows_command_quotes_path(self):
        exe = r"C:\Program Files\Kumanda\Kumanda.exe"
        self.assertEqual(kt.windows_run_command(exe), '"C:\\Program Files\\Kumanda\\Kumanda.exe" --background')

    def test_mac_plist(self):
        exe = "/Applications/Kumanda.app/Contents/MacOS/Kumanda"
        p = kt.mac_agent_plist(exe)
        self.assertEqual(p["Label"], "com.leagueremote.desktop")
        self.assertEqual(p["ProgramArguments"], [exe, "--background"])
        self.assertTrue(p["RunAtLoad"])
        self.assertEqual(kt.mac_agent_path("/Users/x"), "/Users/x/Library/LaunchAgents/com.leagueremote.desktop.plist")

    def test_unavailable_from_source(self):
        reg = FakeRegistry()
        a = kt.Autostart(platform="win32", frozen=False, exe="C:\\k.exe", registry=reg)
        self.assertFalse(a.available)
        self.assertFalse(a.set(True))
        self.assertFalse(a.is_enabled())
        self.assertIsNone(reg.value)
        home = tmpdir(self)
        m = kt.Autostart(platform="darwin", frozen=False, exe="/k", home=home)
        self.assertFalse(m.set(True))
        self.assertFalse(os.path.exists(kt.mac_agent_path(home)))
        self.assertFalse(kt.Autostart(platform="linux", frozen=True).available)

    def test_windows_registry(self):
        reg = FakeRegistry()
        a = kt.Autostart(platform="win32", frozen=True, exe="C:\\K\\Kumanda.exe", registry=reg)
        self.assertTrue(a.set(True))
        self.assertEqual(reg.value, '"C:\\K\\Kumanda.exe" --background')
        self.assertTrue(a.set(True))
        self.assertEqual(reg.writes, 1, "not rewritten if unchanged")
        self.assertTrue(a.is_enabled())
        # the app moved: the path is updated
        reg.values[kt.WIN_RUN_VALUE] = '"D:\\old\\League Remote.exe" --background'
        a.set(True)
        self.assertEqual(reg.value, '"C:\\K\\Kumanda.exe" --background')
        self.assertTrue(a.set(False))
        self.assertIsNone(reg.value)
        self.assertFalse(a.is_enabled())

    def test_mac_launch_agent(self):
        home = tmpdir(self)
        exe = "/Applications/Kumanda.app/Contents/MacOS/Kumanda"
        a = kt.Autostart(platform="darwin", frozen=True, exe=exe, home=home)
        self.assertTrue(a.set(True))
        with open(kt.mac_agent_path(home), "rb") as f:
            self.assertEqual(plistlib.load(f), kt.mac_agent_plist(exe))
        self.assertTrue(a.is_enabled())
        self.assertTrue(a.set(False))
        self.assertFalse(os.path.exists(kt.mac_agent_path(home)))
        self.assertTrue(a.set(False), "deleting a missing file is not an error")


class SettingsTest(unittest.TestCase):
    def test_first_run_defaults_on_and_choice_sticks(self):
        data, home = tmpdir(self), tmpdir(self)
        s = kt.DesktopSettings(data)
        self.assertTrue(s.first_run)
        self.assertTrue(s.autostart)
        a = kt.Autostart(platform="darwin", frozen=True, exe="/k", home=home)
        kt.apply_autostart(s, a)
        self.assertTrue(a.is_enabled())
        self.assertTrue(os.path.exists(os.path.join(data, kt.SETTINGS_NAME)))

        s.autostart = False
        s2 = kt.DesktopSettings(data)
        self.assertFalse(s2.first_run)
        self.assertFalse(s2.autostart)
        kt.apply_autostart(s2, a)
        self.assertFalse(a.is_enabled(), "a turned-off option must stay off on the next start")

    def test_corrupt_file(self):
        data = tmpdir(self)
        with open(os.path.join(data, kt.SETTINGS_NAME), "w") as f:
            f.write("{bozuk")
        s = kt.DesktopSettings(data)
        self.assertTrue(s.autostart)

    def test_first_run_from_source_writes_settings_only(self):
        data = tmpdir(self)
        reg = FakeRegistry()
        kt.apply_autostart(kt.DesktopSettings(data), kt.Autostart(platform="win32", frozen=False, registry=reg))
        self.assertIsNone(reg.value)
        with open(os.path.join(data, kt.SETTINGS_NAME)) as f:
            self.assertEqual(json.load(f), {"autostart": True})


class SingleInstanceTest(unittest.TestCase):
    def test_signal_shows_running_window(self):
        data = tmpdir(self)
        shown = threading.Event()
        inst = kt.InstanceServer(data, shown.set)
        inst.start()
        self.addCleanup(inst.close)
        self.assertTrue(kt.signal_running(data))
        self.assertTrue(shown.wait(2))

    def test_no_instance_or_stale_file(self):
        data = tmpdir(self)
        self.assertFalse(kt.signal_running(data))
        inst = kt.InstanceServer(data, lambda: None)
        inst.start()
        inst.sock.close()  # the process died, the file stayed
        self.assertFalse(kt.signal_running(data, timeout=0.5))
        with open(os.path.join(data, kt.INSTANCE_NAME), "w") as f:
            f.write("çöp")
        self.assertFalse(kt.signal_running(data))

    def test_wrong_token_rejected(self):
        data = tmpdir(self)
        shown = threading.Event()
        inst = kt.InstanceServer(data, shown.set)
        inst.start()
        self.addCleanup(inst.close)
        path = os.path.join(data, kt.INSTANCE_NAME)
        with open(path) as f:
            info = json.load(f)
        info["token"] = "yanlis"
        with open(path, "w") as f:
            json.dump(info, f)
        self.assertFalse(kt.signal_running(data))
        self.assertFalse(shown.is_set())

    def test_close_removes_own_file_only(self):
        data = tmpdir(self)
        a = kt.InstanceServer(data, lambda: None)
        a.start()
        b = kt.InstanceServer(data, lambda: None)
        b.start()  # the new instance took over the file
        a.close()
        self.assertTrue(os.path.exists(os.path.join(data, kt.INSTANCE_NAME)))
        b.close()
        self.assertFalse(os.path.exists(os.path.join(data, kt.INSTANCE_NAME)))


class FakeBackend:
    def __init__(self):
        self.calls = []

    def show_window(self):
        self.calls.append("show")

    def hide_window(self):
        self.calls.append("hide")

    def notify(self, title, text):
        self.calls.append(("notify", title, text))

    def quit_app(self):
        self.calls.append("quit")


class ControllerTest(unittest.TestCase):
    def make(self):
        backend = FakeBackend()
        return backend, kt.TrayController(backend, lang="tr")

    def test_notify_only_on_first_hide(self):
        b, c = self.make()
        c.hide()
        c.show()
        c.hide()
        notes = [x for x in b.calls if isinstance(x, tuple)]
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0][1], "League Remote")
        expected = "League Remote menü çubuğunda." if kt.sys.platform == "darwin" else "League Remote sistem tepsisinde."
        self.assertEqual(notes[0][2], expected)
        self.assertEqual([x for x in b.calls if isinstance(x, str)], ["hide", "show", "hide"])

    def test_notifier_failure_is_swallowed(self):
        n = kt.HideNotifier(lambda: 1 / 0)
        self.assertTrue(n.on_hide())
        self.assertFalse(n.on_hide())

    def test_quit_and_no_hide_after_quit(self):
        b, c = self.make()
        c.quit()
        c.hide()
        self.assertEqual(b.calls, ["quit"])
        self.assertTrue(c.quitting)


class DesktopMainTest(unittest.TestCase):
    def test_second_launch_signals_and_exits_silently(self):
        from unittest import mock
        data = tmpdir(self)
        with mock.patch.dict(os.environ, {"KUMANDA_DATA_DIR": data}):
            import server
            import kumanda_desktop as kd
            with mock.patch.object(server, "DATA_DIR", data), \
                    mock.patch.object(kt, "signal_running", return_value=True) as sig, \
                    mock.patch.object(server, "make_server") as make, \
                    mock.patch.object(kd, "show_message") as msg:
                self.assertEqual(kd.main(["--port", "8792"]), 0)
        sig.assert_called_once_with(data)
        make.assert_not_called()
        msg.assert_not_called()

    def test_background_flag(self):
        import kumanda_desktop as kd
        self.assertTrue(kd.parse_args(["--background"]).background)
        self.assertFalse(kd.parse_args([]).background)


class LanguageTest(unittest.TestCase):
    def test_pick(self):
        self.assertEqual(kt.pick_language(["tr_TR"]), "tr")
        self.assertEqual(kt.pick_language(["tr-TR"]), "tr")
        self.assertEqual(kt.pick_language(["en-US", "tr"]), "en")
        self.assertEqual(kt.pick_language([None, "", "TR"]), "tr")
        self.assertEqual(kt.pick_language([]), "en")
        self.assertEqual(kt.texts("en")["quit"], "Quit")
        self.assertEqual(kt.texts("xx")["quit"], "Quit")


if __name__ == "__main__":
    unittest.main()


class LegacyAutostartTest(unittest.TestCase):
    """The start-at-login entry of versions before 1.7.3 goes; the user's choice carries over to the new entry."""

    def test_windows_old_value_replaced(self):
        reg = FakeRegistry(Kumanda='"C:\\K\\Kumanda.exe" --background')
        exe = "C:\\K\\League Remote.exe"
        kt.apply_autostart(kt.DesktopSettings(tmpdir(self)), kt.Autostart(platform="win32", frozen=True, exe=exe,
                                                                           registry=reg))
        self.assertIsNone(reg.get("Kumanda"))
        self.assertEqual(reg.value, '"C:\\K\\League Remote.exe" --background')

    def test_windows_choice_off_removes_both(self):
        data = tmpdir(self)
        with open(os.path.join(data, kt.SETTINGS_NAME), "w") as f:
            json.dump({"autostart": False}, f)
        reg = FakeRegistry(Kumanda='"C:\\K\\Kumanda.exe" --background')
        kt.apply_autostart(kt.DesktopSettings(data), kt.Autostart(platform="win32", frozen=True, exe="C:\\x.exe",
                                                                  registry=reg))
        self.assertIsNone(reg.get("Kumanda"))
        self.assertIsNone(reg.value)

    def test_mac_old_agent_removed(self):
        home = tmpdir(self)
        old = kt.mac_agent_path(home, kt.LEGACY_MAC_AGENT_LABEL)
        os.makedirs(os.path.dirname(old))
        with open(old, "wb") as f:
            plistlib.dump({"Label": "com.kumanda.server"}, f)
        exe = "/Applications/League Remote.app/Contents/MacOS/League Remote"
        a = kt.Autostart(platform="darwin", frozen=True, exe=exe, home=home)
        kt.apply_autostart(kt.DesktopSettings(tmpdir(self)), a)
        self.assertFalse(os.path.exists(old))
        with open(kt.mac_agent_path(home), "rb") as f:
            self.assertEqual(plistlib.load(f)["ProgramArguments"], [exe, "--background"])

    def test_nothing_from_source(self):
        reg = FakeRegistry(Kumanda="x")
        self.assertFalse(kt.Autostart(platform="win32", frozen=False, registry=reg).remove_legacy())
        self.assertEqual(reg.get("Kumanda"), "x")
        self.assertFalse(kt.Autostart(platform="win32", frozen=True, registry=FakeRegistry()).remove_legacy())
