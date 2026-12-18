"""Switching to the other team in a custom game (mocked LCU)."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("KUMANDA_DATA_DIR", tempfile.mkdtemp())

import server  # noqa: E402

TO_BLUE = ("POST", "/lol-lobby/v2/lobby/team/TEAM1", None)
TO_RED = ("POST", "/lol-lobby/v2/lobby/team/TEAM2", None)


class FakeLCU:
    def __init__(self, lobby):
        self.lobby = lobby
        self.calls = []

    def get(self, path, *a, **k):
        return self.lobby if path == "/lol-lobby/v2/lobby" else None

    def request(self, method, path, body=None, *a, **k):
        self.calls.append((method, path, body))
        return 204, None


def player(n, me=False):
    return {"summonerId": n, "puuid": "p-me" if me else f"p-{n}", "isBot": False}


def bot(n):
    return {"summonerId": 0, "isBot": True, "botChampionId": n}


def custom(blue, red, max_team=5):
    return {"localMember": {"summonerId": 1, "puuid": "p-me"},
            "gameConfig": {"isCustom": True, "maxTeamSize": max_team, "customTeam100": blue, "customTeam200": red}}


class SwitchTeamTest(unittest.TestCase):
    def run_action(self, fake):
        with mock.patch.object(server, "lcu", fake):
            return server.do_action({"type": "custom_switch_team"})

    def test_switches_from_either_team(self):
        # The client's own "join team" button posts the target team by name (TEAM1 blue, TEAM2 red).
        for lobby, call in ((custom([player(1, me=True)], [player(2)]), TO_RED),
                            (custom([player(2)], [player(1, me=True), bot(3)]), TO_BLUE)):
            fake = FakeLCU(lobby)
            self.assertEqual(self.run_action(fake)[0], 204)
            self.assertEqual(fake.calls, [call])

    def test_other_team_full(self):
        red = [player(2), player(3), bot(4), bot(5), bot(6)]
        fake = FakeLCU(custom([player(1, me=True)], red))
        st, d = self.run_action(fake)
        self.assertEqual((st, d["code"], d["params"]), (409, "TEAM_FULL", {"team": 200}))
        self.assertEqual(fake.calls, [])
        # Team size comes from the lobby (e.g. a 3v3 map)
        fake = FakeLCU(custom([player(2), bot(3), bot(4)], [player(1, me=True)], max_team=3))
        self.assertEqual(self.run_action(fake)[1]["params"], {"team": 100})

    def test_only_in_custom_lobby(self):
        st, d = self.run_action(FakeLCU({"localMember": {}, "gameConfig": {"isCustom": False}, "members": []}))
        self.assertEqual((st, d["code"]), (409, "NOT_CUSTOM_LOBBY"))
        st, d = self.run_action(FakeLCU(None))
        self.assertEqual((st, d["code"]), (409, "NOT_IN_LOBBY"))

    def test_unknown_own_team_joins_the_first_team_with_room(self):
        fake = FakeLCU(custom([player(2)], [player(3)]))
        self.assertEqual(self.run_action(fake)[0], 204)
        self.assertEqual(fake.calls, [TO_BLUE])
        fake = FakeLCU(custom([player(n) for n in range(2, 7)], [player(7)]))
        self.run_action(fake)
        self.assertEqual(fake.calls, [TO_RED])
        fake = FakeLCU(custom([player(n) for n in range(2, 7)], [player(n) for n in range(7, 12)]))
        self.assertEqual(self.run_action(fake)[1]["code"], "TEAM_FULL")
        self.assertEqual(fake.calls, [])

    def test_no_old_unknown_path(self):
        fake = FakeLCU(custom([player(1, me=True)], []))
        self.run_action(fake)
        self.assertNotIn("switch-teams", fake.calls[0][1])


if __name__ == "__main__":
    unittest.main()
