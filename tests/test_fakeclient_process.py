"""The fake League client as a separate process, found by the desktop's own, unpatched discovery.

Nothing of `server` is replaced here: `LCU.discover()` reads the operating system's process list like it does for
the real client (`ps` on macOS and Linux; on Windows the ctypes process snapshot and the lockfile next to
LeagueClientUx.exe, see fakeclient/process.py for how the fake becomes such a process).

If a real League client runs on this computer the desktop may find that one instead; the tests then skip, and
they never send anything to a client that is not the fake. The fake stays in phase None and runs for a few seconds
only, because a real desktop app on this computer would see it too.
"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("KUMANDA_DATA_DIR", tempfile.mkdtemp())

import kumanda_winproc as winproc  # noqa: E402
import server  # noqa: E402

from fakeclient.process import EXE_NAME, FakeProcess  # noqa: E402
from fakeclient.testing import Desktop, wait_until  # noqa: E402

WINDOWS = sys.platform.startswith("win")


def real_client_running():
    """Is another process on this computer one the desktop would take for a League client?"""
    return server.parse_client_args(server.client_command_lines()) is not None or (
        WINDOWS and server.windows_fast_find() not in (None, server._CLIENT_NOT_RUNNING))


class FakeAsAProcess(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if real_client_running():
            raise unittest.SkipTest("a League client (or another fake) is running on this computer: the desktop's "
                                    "discovery would find that one")
        cls.fake = FakeProcess(rate=0).start()
        cls.addClassCleanup(cls.fake.stop)

    def setUp(self):
        # discovery="real": nothing is replaced, the desktop must find the process by itself.
        self.desktop = Desktop(server, self.fake, discovery="real", events=False).start()
        self.addCleanup(self.desktop.stop)

    def only_the_fake(self, found):
        """Guard: never talk to anything that is not our own process."""
        if found is not None and found[0] != self.fake.port:
            self.skipTest("discovery found another client than the fake")

    def test_discover_finds_the_process(self):
        found = server.LCU().discover(force=True)
        self.only_the_fake(found)
        self.assertEqual(found, (self.fake.port, self.fake.token))

    def test_the_command_line_read_alone_finds_it(self):
        """The slow path every platform has: process arguments (`ps`, or PowerShell on Windows)."""
        found = server.parse_client_args(server.client_command_lines())
        self.only_the_fake(found)
        self.assertEqual(found, (self.fake.port, self.fake.token))

    @unittest.skipUnless(WINDOWS, "windows_fast_find reads the Windows process snapshot (ctypes Toolhelp32) and the "
                                  "lockfile next to LeagueClientUx.exe; neither exists on other systems")
    def test_windows_fast_find_reads_the_lockfile_next_to_the_executable(self):
        names = [(name or "").lower() for _, _, name in winproc.list_processes()]
        self.assertIn(EXE_NAME.lower(), names, "the fake runs under the client's image name")
        self.assertTrue(os.path.samefile(os.path.dirname(winproc.image_path(self.fake.pid)), self.fake.folder))
        info = server.read_lockfile(os.path.join(self.fake.folder, "lockfile"))
        self.assertEqual(info, (self.fake.pid, self.fake.port, self.fake.token))
        found = server.windows_fast_find()
        self.only_the_fake(found)
        self.assertEqual(found, (self.fake.port, self.fake.token), "found without starting PowerShell")
        self.assertTrue(any(os.path.samefile(folder, self.fake.folder) for folder in server._client_exe_dirs),
                        "the folder is remembered for later scans")

    def test_the_desktop_builds_its_state_from_the_found_process(self):
        self.only_the_fake(server.lcu.discover(force=True))
        st = server.build_state()
        self.assertEqual((st["connected"], st["phase"]), (True, "None"))
        self.assertEqual(server.lcu.port, self.fake.port)
        self.assertEqual(st["summoner"]["name"], self.fake.control("GET", "state")["summoner"]["gameName"])
        self.desktop.start_events()
        self.assertTrue(self.desktop.wait_stream(), "the event stream connects to the process")
        self.assertTrue(wait_until(lambda: self.fake.control("GET", "state")["listeners"] == 1))
        self.assertEqual(self.fake.control("GET", "unknown"), [])

    def test_control_api_over_the_wire(self):
        self.assertEqual(self.fake.control("POST", "configure", {"mode": "fixed"}), None)
        state = self.fake.control("GET", "state")
        self.assertEqual((state["mode"], state["phase"], state["port"]), ("fixed", "None", self.fake.port))
        self.fake.control("POST", "configure", {"mode": "real"})
        with self.assertRaises(RuntimeError):
            self.fake.control("POST", "configure", {"no_such_setting": 1})
        self.assertGreater(len(self.fake.control("GET", "routes")), 90)
        logged = [r["path"] for r in self.fake.request("GET", "/__fake/requests")[1]]
        self.assertEqual([p for p in logged if p.startswith("/__fake/")], [], "control requests are not logged")


class ProcessGone(unittest.TestCase):
    def test_after_the_process_ended_the_client_is_not_found(self):
        if real_client_running():
            self.skipTest("a League client (or another fake) is running on this computer")
        fake = FakeProcess(rate=0, live=False).start()
        port = fake.port
        try:
            with Desktop(server, fake, discovery="real", events=False):
                found = server.lcu.discover(force=True)
                if found is None or found[0] != port:
                    self.skipTest("discovery found another client than the fake")
                self.assertTrue(server.build_state()["connected"])
                fake.stop()
                self.assertTrue(wait_until(lambda: server.lcu.discover(force=True) is None, timeout=5),
                                "no client process any more")
                self.assertEqual(server.build_state(), {"connected": False})
        finally:
            fake.stop()


if __name__ == "__main__":
    unittest.main()
