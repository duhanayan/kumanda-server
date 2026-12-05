"""Sıra cezaları: istemci verisinden penalty alanı (istemci taklit edilir)."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("KUMANDA_DATA_DIR", tempfile.mkdtemp())

import server  # noqa: E402

MEMBERS = [{"summonerId": 1, "name": "Ben"}, {"summonerId": 2, "name": "Arkadaş"}]


class FakeLCU:
    def __init__(self, routes):
        self.routes = routes

    def get(self, path, timeout=5):
        return self.routes.get(path)


def run(routes):
    routes = {"/lol-summoner/v1/current-summoner": {"summonerId": 1}, **routes}
    with mock.patch.object(server, "lcu", FakeLCU(routes)):
        return server.penalty_state(MEMBERS)


class PenaltyTest(unittest.TestCase):
    def test_no_penalty(self):
        self.assertIsNone(run({"/lol-lobby/v2/lobby/matchmaking/search-state": {
            "errors": [], "lowPriorityData": {"penaltyTimeRemaining": 0.0}, "searchState": "Invalid"}}))

    def test_friend_dodge_timer(self):
        pen = run({"/lol-lobby/v2/lobby/matchmaking/search-state": {"searchState": "Error", "errors": [
            {"errorType": "QUEUE_DODGER", "penalizedSummonerId": 2, "penaltyTimeRemaining": 299.6},
            {"errorType": "QUEUE_DODGER", "penalizedSummonerId": 1, "penaltyTimeRemaining": 12.0}]}})
        self.assertEqual(pen["queueLockout"], {"seconds": 300, "reason": "QUEUE_DODGER", "mine": False, "name": "Arkadaş"})

    def test_my_low_priority_queue(self):
        pen = run({"/lol-lobby/v2/lobby/matchmaking/search-state": {"searchState": "Searching", "errors": [],
                   "lowPriorityData": {"penalizedSummonerIds": [1], "penaltyTime": 300.0,
                                       "penaltyTimeRemaining": 241.2, "reason": "LEAVER_BUSTED"}}})
        self.assertEqual(pen["lowPriority"], {"seconds": 241, "total": 300, "reason": "LEAVER_BUSTED", "mine": True,
                                              "names": []})

    def test_ranked_restriction_warning_and_ban(self):
        pen = run({
            "/lol-leaver-buster/v1/ranked-restriction": {"punishedGamesRemaining": 3},
            "/lol-leaver-buster/v1/notifications": [{"type": "PunishmentIncurred", "punishedGamesRemaining": 5},
                                                    {"type": "Invalid"}],
            "/lol-player-behavior/v1/ban": {"isPermaBan": False, "timeUntilBanExpires": 86400000, "reason": "x"},
        })
        self.assertEqual(pen["rankedRestriction"], {"games": 3})
        self.assertEqual(pen["warnings"], [{"type": "PunishmentIncurred", "games": 5}])
        self.assertEqual(pen["ban"], {"permanent": False, "seconds": 86400, "reason": "x"})


if __name__ == "__main__":
    unittest.main()
