import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import kumanda_awake as awake  # noqa: E402


class FakeBackend:
    def __init__(self):
        self.calls = []

    def hold(self):
        self.calls.append("hold")

    def release(self):
        self.calls.append("release")


class KeepAwakeTest(unittest.TestCase):
    def make(self):
        self.phase = "Lobby"
        self.backend = FakeBackend()
        self.logs = []
        return awake.KeepAwake(lambda: self.phase, backend=self.backend, log=self.logs.append)

    def test_holds_during_match_phases_and_releases_after(self):
        ka = self.make()
        self.assertFalse(ka.tick())
        self.assertEqual(self.backend.calls, [], "no hold in the lobby")
        for phase in ("Matchmaking", "ReadyCheck", "ChampSelect", "InProgress"):
            self.phase = phase
            self.assertTrue(ka.tick())
        self.assertEqual(self.backend.calls, ["hold"] * 4, "renewed on every check (Windows timer)")
        self.assertEqual(len(self.logs), 1, "logged once, only at start")
        self.phase = "EndOfGame"
        self.assertFalse(ka.tick())
        self.assertEqual(self.backend.calls[-1], "release")
        self.assertFalse(ka.tick())
        self.assertEqual(self.backend.calls.count("release"), 1)

    def test_client_offline_releases(self):
        ka = self.make()
        self.phase = "ChampSelect"
        ka.tick()

        def offline():
            raise RuntimeError("LCU offline")
        ka.phase = offline
        self.assertFalse(ka.tick())
        self.assertEqual(self.backend.calls, ["hold", "release"])

    def test_no_backend_does_nothing(self):
        ka = awake.KeepAwake(lambda: "ChampSelect", backend=None, log=lambda *_: None)
        self.assertFalse(ka.tick())

    def test_run_releases_on_stop(self):
        ka = self.make()
        self.phase = "InProgress"
        stop = awake.threading.Event()
        ka.run(lambda _: stop.set(), stop)
        self.assertEqual(self.backend.calls, ["hold", "release"])


class BackendTest(unittest.TestCase):
    def test_mac_starts_caffeinate_once_and_terminates(self):
        started = []

        class Proc:
            def __init__(self):
                self.alive = True

            def poll(self):
                return None if self.alive else 0

            def terminate(self):
                self.alive = False

        def popen(args, **_):
            started.append(args)
            return Proc()
        b = awake._MacBackend(popen=popen, pid=4242)
        b.hold()
        b.hold()
        self.assertEqual(started, [["/usr/bin/caffeinate", "-i", "-w", "4242"]])
        proc = b.proc
        b.release()
        self.assertFalse(proc.alive)
        b.hold()
        self.assertEqual(len(started), 2, "starts again after release")

    def test_windows_resets_idle_timer(self):
        calls = []
        b = awake._WindowsBackend(set_state=calls.append)
        b.hold()
        b.release()
        self.assertEqual(calls, [awake.ES_SYSTEM_REQUIRED])

    def test_unsupported_platform(self):
        self.assertIsNone(awake.default_backend("linux"))


class FakeProcessInfo:
    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    def beginActivityWithOptions_reason_(self, options, reason):
        if self.fail:
            raise RuntimeError("no AppKit")
        self.calls.append((options, reason))
        return object()


class AppNapTest(unittest.TestCase):
    """macOS App Nap put the app hidden in the menu bar to sleep, along with its network server: the phone could
    not connect and the window opened from the menu stayed blank."""

    def setUp(self):
        awake._app_nap_activity = None
        self.addCleanup(setattr, awake, "_app_nap_activity", None)

    def test_begins_activity_once_on_macos(self):
        pi = FakeProcessInfo()
        self.assertTrue(awake.prevent_app_nap(pi, platform="darwin"))
        self.assertTrue(awake.prevent_app_nap(pi, platform="darwin"))
        self.assertEqual(len(pi.calls), 1, "the activity starts once and is held for the app's lifetime")
        options = pi.calls[0][0]
        self.assertEqual(options & 0x00FFFFFF & ~(1 << 20), options & 0x00FFFFFF)
        self.assertFalse(options & (1 << 20), "sistem uykusu engellenmez")

    def test_other_platforms_and_failures(self):
        pi = FakeProcessInfo()
        self.assertFalse(awake.prevent_app_nap(pi, platform="win32"))
        self.assertEqual(pi.calls, [])
        self.assertFalse(awake.prevent_app_nap(FakeProcessInfo(fail=True), platform="darwin"))

    def test_bundle_disables_app_nap(self):
        spec = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "kumanda.spec"),
                    encoding="utf-8").read()
        self.assertIn('"LSAppNapIsDisabled": True', spec)


if __name__ == "__main__":
    unittest.main()
