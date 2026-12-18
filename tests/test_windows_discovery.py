import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import kumanda_winproc as winproc  # noqa: E402
import server  # noqa: E402

WIN = ('"D:\\Games\\League\\LeagueClientUx.exe" "--remoting-auth-token=Tok_en-9" "--app-port=61234"\n'
       'EXE=D:\\Games\\League\\LeagueClientUx.exe')
SYSTEM = [(4, 0, "System"), (500, 4, "explorer.exe"), (600, 500, "chrome.exe")]
# LeagueClient.exe (pid 1144) writes the lockfile and starts LeagueClientUx.exe (pid 2200).
RUNNING = SYSTEM + [(1144, 500, "LeagueClient.exe"), (2200, 1144, "LeagueClientUx.exe")]


class WindowsFastScanTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.client_dir = os.path.join(self.tmp.name, "League of Legends")
        os.makedirs(self.client_dir)
        for patcher in (mock.patch.object(server, "WINDOWS_FAST_SCAN", True),
                        mock.patch.object(server, "_client_exe_dirs", []),
                        mock.patch.object(server, "LOCKFILE_FALLBACKS", [])):
            patcher.start()
            self.addCleanup(patcher.stop)
        cmd = mock.patch.object(server, "client_command_lines", return_value=WIN)
        self.cmd = cmd.start()
        self.addCleanup(cmd.stop)

    def _processes(self, procs=None, error=None):
        if error:
            return mock.patch.object(server.winproc, "list_processes", side_effect=error)
        return mock.patch.object(server.winproc, "list_processes", return_value=procs)

    def _image(self, folder=None):
        exe = os.path.join(folder or self.client_dir, "LeagueClientUx.exe")
        return mock.patch.object(server.winproc, "image_path", return_value=exe)

    def _lockfile(self, text):
        with open(os.path.join(self.client_dir, "lockfile"), "w") as f:
            f.write(text)

    def test_not_running_skips_powershell(self):
        self._lockfile("LeagueClient:1144:49300:pa-ss:https")  # left over: must not be used
        with self._processes(SYSTEM), self._image() as image:
            self.assertIsNone(server.LCU().discover())
        self.cmd.assert_not_called()
        image.assert_not_called()

    def test_running_with_valid_lockfile_skips_powershell(self):
        self._lockfile("LeagueClient:1144:49300:pa-ss:https")
        with self._processes(RUNNING), self._image():
            self.assertEqual(server.LCU().discover(), (49300, "pa-ss"))
        self.cmd.assert_not_called()
        self.assertEqual(server._client_exe_dirs, [self.client_dir], "the folder is remembered for later scans")

    def test_lockfile_pid_may_be_the_ux_process(self):
        self._lockfile("LeagueClient:2200:49300:pa-ss:https")
        with self._processes(RUNNING), self._image():
            self.assertEqual(server.LCU().discover(), (49300, "pa-ss"))
        self.cmd.assert_not_called()

    def test_process_names_are_case_insensitive(self):
        self._lockfile("LeagueClient:1144:49300:pa-ss:https")
        procs = SYSTEM + [(1144, 500, "leagueclient.EXE"), (2200, 1144, "LEAGUECLIENTUX.exe")]
        with self._processes(procs), self._image():
            self.assertEqual(server.LCU().discover(), (49300, "pa-ss"))
        self.cmd.assert_not_called()

    def test_running_without_lockfile_falls_back_to_powershell(self):
        with self._processes(RUNNING), self._image():
            self.assertEqual(server.LCU().discover(), (61234, "Tok_en-9"))
        self.cmd.assert_called_once()

    def test_stale_lockfile_falls_back_to_powershell(self):
        self._lockfile("LeagueClient:9999:49300:old-pass:https")  # pid of a crashed client
        with self._processes(RUNNING), self._image():
            self.assertEqual(server.LCU().discover(), (61234, "Tok_en-9"))
        self.cmd.assert_called_once()

    def test_broken_lockfile_falls_back_to_powershell(self):
        self._lockfile("garbage")
        with self._processes(RUNNING), self._image():
            self.assertEqual(server.LCU().discover(), (61234, "Tok_en-9"))
        self.cmd.assert_called_once()

    def test_image_path_unknown_uses_known_folders(self):
        # OpenProcess denied: the default install folder list still finds the lockfile.
        self._lockfile("LeagueClient:1144:49300:pa-ss:https")
        server.LOCKFILE_FALLBACKS.append(os.path.join(self.client_dir, "lockfile"))
        with self._processes(RUNNING), mock.patch.object(server.winproc, "image_path", return_value=None):
            self.assertEqual(server.LCU().discover(), (49300, "pa-ss"))
        self.cmd.assert_not_called()

    def test_non_default_install_folder(self):
        other = os.path.join(self.tmp.name, "D", "Games", "LoL")
        os.makedirs(other)
        with open(os.path.join(other, "lockfile"), "w") as f:
            f.write("LeagueClient:1144:50123:other-pass:https")
        with self._processes(RUNNING), self._image(other):
            self.assertEqual(server.LCU().discover(), (50123, "other-pass"))
        self.cmd.assert_not_called()

    def test_enumeration_error_falls_back_to_powershell(self):
        with self._processes(error=OSError("access denied")):
            self.assertEqual(server.LCU().discover(), (61234, "Tok_en-9"))
        self.cmd.assert_called_once()

    def test_enumeration_unavailable_falls_back_to_powershell(self):
        with self._processes(None):
            self.assertEqual(server.LCU().discover(), (61234, "Tok_en-9"))
        self.cmd.assert_called_once()

    def test_image_path_error_falls_back_to_powershell(self):
        with self._processes(RUNNING), \
                mock.patch.object(server.winproc, "image_path", side_effect=RuntimeError("ctypes")):
            self.assertEqual(server.LCU().discover(), (61234, "Tok_en-9"))
        self.cmd.assert_called_once()

    def test_not_running_keeps_retry_timing(self):
        with self._processes(SYSTEM), mock.patch.object(server.time, "time", return_value=1000.0), \
                mock.patch.object(server, "_demand_at", 0.0):
            lcu = server.LCU()
            self.assertIsNone(lcu.discover())
            self.assertEqual(lcu._discover_retry_at, 1000.0 + server.DISCOVER_IDLE_RETRY_SECONDS)


class NonWindowsTest(unittest.TestCase):
    def test_ps_path_without_ctypes_scan(self):
        mac = "/x/LeagueClientUx --app-port=49294 --remoting-auth-token=Xy-12_ab"
        with mock.patch.object(server, "WINDOWS_FAST_SCAN", False), \
                mock.patch.object(server.winproc, "list_processes") as procs, \
                mock.patch.object(server, "client_command_lines", return_value=mac) as cmd:
            self.assertEqual(server.LCU().discover(), (49294, "Xy-12_ab"))
        procs.assert_not_called()
        cmd.assert_called_once()

    def test_fast_scan_is_windows_only(self):
        self.assertEqual(server.WINDOWS_FAST_SCAN, sys.platform.startswith("win"))

    @unittest.skipIf(sys.platform.startswith("win"), "off Windows only")
    def test_winproc_is_inert_off_windows(self):
        self.assertIsNone(winproc.list_processes())
        self.assertIsNone(winproc.image_path(os.getpid()))


@unittest.skipUnless(sys.platform.startswith("win"), "real Windows API")
class RealWindowsApiTest(unittest.TestCase):
    def test_lists_this_process(self):
        procs = winproc.list_processes()
        self.assertTrue(procs)
        mine = [p for p in procs if p[0] == os.getpid()]
        self.assertEqual(len(mine), 1)
        self.assertTrue(mine[0][2].lower().startswith("python"), mine[0])

    def test_image_path_of_this_process(self):
        path = winproc.image_path(os.getpid())
        self.assertTrue(path and path.lower().endswith(".exe"), path)
        self.assertTrue(os.path.isfile(path))

    def test_image_path_of_missing_process(self):
        self.assertIsNone(winproc.image_path(0xFFFFFFF0))


if __name__ == "__main__":
    unittest.main()
