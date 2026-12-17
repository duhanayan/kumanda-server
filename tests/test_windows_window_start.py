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


if __name__ == "__main__":
    unittest.main()
