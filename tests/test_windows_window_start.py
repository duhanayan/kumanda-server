"""Windows window start: the download mark is removed from the bundle; tray Quit works without a window."""

import os
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import kumanda_desktop as kd  # noqa: E402

MARK = ":Zone.Identifier"


def touch(path, data=b""):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


def has_mark(path):
    return os.path.exists(path + MARK)


class DownloadMarkTest(unittest.TestCase):
    """On Windows `name:Zone.Identifier` is an alternate stream; elsewhere it is a plain file. Both work here."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.dll = os.path.join(self.root, "pythonnet", "runtime", "Python.Runtime.dll")
        self.other = os.path.join(self.root, "webview", "lib", "WebBrowserInterop.x64.dll")
        touch(self.dll)
        touch(self.other)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.root, ignore_errors=True)

    def mark(self, *paths):
        for p in paths:
            touch(p + MARK, b"[ZoneTransfer]\r\nZoneId=3\r\n")

    def test_marked_bundle_is_cleared(self):
        self.mark(self.dll, self.other)
        self.assertEqual(kd.clear_download_marks(self.root), 2)
        self.assertFalse(has_mark(self.dll))
        self.assertFalse(has_mark(self.other))
        self.assertTrue(os.path.exists(self.dll))  # the file itself stays
        self.assertTrue(os.path.exists(self.other))

    def test_unmarked_bundle_is_not_walked(self):
        self.mark(self.other)  # the probe file is clean: stop after one lookup
        with mock.patch.object(kd.os, "walk") as walk:
            self.assertEqual(kd.clear_download_marks(self.root), 0)
        walk.assert_not_called()

    def test_missing_bundle_is_harmless(self):
        self.assertEqual(kd.clear_download_marks(os.path.join(self.root, "nope")), 0)

    def test_files_that_cannot_be_changed_are_skipped(self):
        self.mark(self.dll, self.other)
        real = os.remove

        def remove(path):
            if path.startswith(self.other):
                raise PermissionError("in use")
            real(path)

        with mock.patch.object(kd.os, "remove", side_effect=remove):
            self.assertEqual(kd.clear_download_marks(self.root), 1)
        self.assertFalse(has_mark(self.dll))


class NetRuntimeTest(unittest.TestCase):
    def test_runtime_left_by_a_failed_window_is_replaced(self):
        env = {"PYTHONNET_RUNTIME": "coreclr"}  # inherited through the updater from the version whose window failed
        kd.use_net_framework("win32", env)
        self.assertEqual(env, {"PYTHONNET_RUNTIME": "netfx"})

    def test_other_platforms_are_left_alone(self):
        env = {}
        kd.use_net_framework("darwin", env)
        self.assertEqual(env, {})

    def test_set_before_the_self_test_loads_the_window_stack(self):
        seen = []
        with mock.patch.object(kd.sys, "platform", "win32"), \
                mock.patch.dict(os.environ, {"PYTHONNET_RUNTIME": "coreclr", "KUMANDA_DATA_DIR": "x"}), \
                mock.patch.object(kd, "self_test", side_effect=lambda *a: seen.append(os.environ["PYTHONNET_RUNTIME"])):
            kd.main(["--self-test", "report.json"])
        self.assertEqual(seen, ["netfx"])


class TrayQuitWithoutWindowTest(unittest.TestCase):
    def load(self):
        fake = types.ModuleType("pystray")
        fake.Menu = mock.MagicMock()
        fake.MenuItem = mock.MagicMock()
        fake.Icon = mock.MagicMock()
        pil = types.ModuleType("PIL")
        pil.Image = mock.MagicMock()
        with mock.patch.dict(sys.modules, {"pystray": fake, "PIL": pil, "PIL.Image": pil.Image}):
            sys.modules.pop("kumanda_tray_win", None)
            import kumanda_tray_win
        self.addCleanup(sys.modules.pop, "kumanda_tray_win", None)
        return kumanda_tray_win

    def test_quit_exits_when_the_window_never_started(self):
        mod = self.load()
        window = mock.Mock()
        window.destroy.side_effect = RuntimeError("Main window failed to start")
        tray = mod.WinTray(window)
        tray.icon = mock.Mock()
        with mock.patch.object(mod.os, "_exit") as exit_:
            tray.quit_app()
        tray.icon.stop.assert_called_once()
        exit_.assert_called_once_with(0)

    def test_quit_closes_the_window_normally(self):
        mod = self.load()
        window = mock.Mock()
        tray = mod.WinTray(window)
        with mock.patch.object(mod.os, "_exit") as exit_:
            tray.quit_app()
        window.destroy.assert_called_once()
        exit_.assert_not_called()


class TrayShowWindowTest(unittest.TestCase):
    """Opening the window from the tray froze the app on 1.7.3: the tray thread changed the form itself (and held
    Python's lock while Windows made it wait for the window's thread)."""

    load = TrayQuitWithoutWindowTest.load

    def test_show_hands_the_work_to_the_window_thread_and_touches_nothing_itself(self):
        mod = self.load()
        window, form, posted = mock.Mock(), mock.Mock(), []
        with mock.patch.object(mod, "window_form", return_value=form), \
                mock.patch.object(mod, "post_to_window", side_effect=lambda f, work: posted.append((f, work))):
            mod.WinTray(window).show_window()
        self.assertEqual(len(posted), 1)
        self.assertIs(posted[0][0], form)
        self.assertEqual(window.mock_calls, [], "the tray thread must not call or set anything on the window")
        self.assertEqual(form.mock_calls, [], "the form is only changed by the posted work, on its own thread")

    def test_the_posted_work_shows_restores_and_brings_the_window_forward(self):
        mod = self.load()
        form, posted = mock.MagicMock(), []
        state = types.SimpleNamespace(Minimized="minimized", Normal="normal")
        form.WindowState = state.Minimized
        topmost = []
        type(form).TopMost = mock.PropertyMock(side_effect=lambda *v: topmost.append(v[0]) if v else None)
        self.addCleanup(lambda: delattr(type(form), "TopMost"))
        forms = types.ModuleType("System.Windows.Forms")
        forms.FormWindowState = state
        fakes = {"System": types.ModuleType("System"), "System.Windows": types.ModuleType("System.Windows"),
                 "System.Windows.Forms": forms}
        with mock.patch.object(mod, "window_form", return_value=form), \
                mock.patch.object(mod, "post_to_window", side_effect=lambda f, work: posted.append(work)), \
                mock.patch.dict(sys.modules, fakes):
            mod.WinTray(mock.Mock()).show_window()
            posted[0]()
        form.Show.assert_called_once()
        form.Activate.assert_called_once()
        self.assertEqual(form.WindowState, state.Normal)
        self.assertEqual(topmost, [True, False])

    def test_the_posted_work_survives_a_window_that_is_closing(self):
        mod = self.load()
        form = mock.Mock()
        form.Show.side_effect = RuntimeError("the form is disposed")
        mod.bring_forward(form)  # must not raise: it runs inside the window's message loop

    def test_without_a_form_the_window_is_shown_the_plain_way(self):
        mod = self.load()
        window = mock.Mock()
        with mock.patch.object(mod, "window_form", return_value=None), \
                mock.patch.object(mod, "post_to_window") as post:
            mod.WinTray(window).show_window()
        window.show.assert_called_once()
        window.restore.assert_called_once()
        post.assert_not_called()

    def test_no_code_sets_a_window_property_from_another_thread(self):
        # `window.on_top = x` (and any other property set on a pywebview window) goes straight to the form from the
        # calling thread. Only method calls are safe from other threads.
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for name in ("kumanda_tray_win.py", "kumanda_tray.py", "kumanda_desktop.py"):
            with open(os.path.join(here, name), encoding="utf-8") as f:
                for number, line in enumerate(f, 1):
                    code = line.split("#", 1)[0]
                    self.assertNotRegex(code, r"\bwindow\.(on_top|title|x|y|width|height)\s*=[^=]", f"{name}:{number}")


if __name__ == "__main__":
    unittest.main()
