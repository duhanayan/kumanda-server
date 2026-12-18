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


if __name__ == "__main__":
    unittest.main()
