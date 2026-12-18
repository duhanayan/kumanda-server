"""Start a custom game: if the client returns 2xx but does not start, the phone gets an error."""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server  # noqa: E402

START = "/lol-lobby/v1/lobby/custom/start-champ-select"


class FakeLCU:
    def __init__(self, phases, start=(204, None)):
        self.phases, self.start, self.calls = list(phases), start, []

    def request(self, method, path, body=None, raw=False, timeout=5):
        self.calls.append((method, path))
        return self.start

    def get(self, path, timeout=5):
        self.calls.append(("GET", path))
        return self.phases.pop(0) if len(self.phases) > 1 else self.phases[0]

    def invalidate(self, uri):
        pass


class StartCustomTest(unittest.TestCase):
    def run_start(self, fake, wait=0.6):
        with mock.patch.object(server, "lcu", fake), mock.patch.object(server, "CUSTOM_START_WAIT", wait):
            return server.do_action({"type": "start_custom"})

    def test_started(self):
        fake = FakeLCU(["Lobby", "ChampSelect"])
        self.assertEqual(self.run_start(fake), (204, None))
        self.assertEqual(fake.calls[0], ("POST", START))

    def test_client_accepts_but_stays_in_lobby(self):
        status, body = self.run_start(FakeLCU(["Lobby"]), wait=0.3)
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "CUSTOM_START_FAILED")

    def test_client_says_not_successful(self):
        fake = FakeLCU(["Lobby"], start=(200, {"success": False, "failedPlayers": []}))
        status, body = self.run_start(fake, wait=5)
        self.assertEqual((status, body["code"]), (409, "CUSTOM_START_FAILED"))
        self.assertEqual(len(fake.calls), 1, "no waiting if the client explicitly reported failure")

    def test_client_error_passed_through(self):
        fake = FakeLCU(["Lobby"], start=(500, {"message": "x"}))
        self.assertEqual(self.run_start(fake), (500, {"message": "x"}))
        self.assertEqual(len(fake.calls), 1)

    def test_unreadable_phase_is_not_called_a_failure(self):
        self.assertEqual(self.run_start(FakeLCU([None])), (204, None))

    def test_with_the_event_stream_the_phase_event_ends_the_wait(self):
        fake = FakeLCU(["Lobby", "ChampSelect"])
        real_request = fake.request

        def request(method, path, body=None, raw=False, timeout=5):
            result = real_request(method, path, body, raw, timeout)
            # The client reports the phase change shortly after accepting the start.
            server.threading.Timer(0.05, server._on_lcu_event, args=("/lol-gameflow/v1/gameflow-phase", None, None)).start()
            return result

        fake.request = request
        with mock.patch.object(server.EVENTS, "connected", True):
            t0 = server.time.monotonic()
            self.assertEqual(self.run_start(fake, wait=3.0), (204, None))
            self.assertLess(server.time.monotonic() - t0, 1.0)
        self.assertEqual([c for c in fake.calls if c[0] == "GET"], [("GET", "/lol-gameflow/v1/gameflow-phase")] * 2,
                         "one read before the event, one after it: no 0.25 s polling")


class EventWaiterTest(unittest.TestCase):
    def test_without_the_stream_it_sleeps_the_fallback(self):
        with mock.patch.object(server.EVENTS, "connected", False), mock.patch.object(server.time, "sleep") as sleep:
            with server.EventWaiter(("/x",)) as w:
                self.assertFalse(w.wait(3.0, fallback=0.25))
        sleep.assert_called_once_with(0.25)

    def test_an_event_before_the_wait_is_not_missed(self):
        with mock.patch.object(server.EVENTS, "connected", True):
            with server.EventWaiter(("/lol-champ-select/",)) as w:
                server._on_lcu_event("/lol-chat/v1/friends", None, None)
                server._on_lcu_event("/lol-champ-select/v1/session", None, None)
                self.assertTrue(w.wait(1.0))
                self.assertFalse(w.wait(0.01), "consumed")
        self.assertFalse(server._event_waiters)

    def test_spells_are_read_back_at_the_session_event(self):
        reads = []

        class Fake:
            def request(self, method, path, body=None, raw=False, timeout=5):
                server.threading.Timer(0.02, server._on_lcu_event, args=("/lol-champ-select/v1/session", None, None)).start()
                return 204, None

            def invalidate(self, uri):
                pass

            def get(self, path, timeout=5):
                reads.append(path)
                return {"localPlayerCellId": 1, "myTeam": [{"cellId": 1, "spell1Id": 4, "spell2Id": 14}]}

        with mock.patch.object(server, "lcu", Fake()), mock.patch.object(server.EVENTS, "connected", True), \
                mock.patch.object(server, "spells_for_mode", return_value=[{"id": 4}, {"id": 14}]):
            t0 = server.time.monotonic()
            self.assertIsNone(server.apply_spells([4, 14], "CLASSIC"))
            self.assertLess(server.time.monotonic() - t0, 0.3)


if __name__ == "__main__":
    unittest.main()
