"""Lobiye dönmemiş oyuncu sıraya girmeyi engeller (sahte PlayersNotReady kısıtlaması)."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("KUMANDA_DATA_DIR", tempfile.mkdtemp())

import server  # noqa: E402


def lobby(me_ready=True, friend_ready=False, bot_ready=False):
    return {
        "localMember": {"puuid": "me", "ready": me_ready},
        "members": [
            {"puuid": "me", "ready": me_ready},
            {"puuid": "friend", "ready": friend_ready},
            {"puuid": "", "isBot": True, "ready": bot_ready},
        ],
    }


class NotReadyTest(unittest.TestCase):
    def test_friend_on_end_of_game_screen(self):
        self.assertEqual(server.not_ready_restriction(lobby(), "Lobby"),
                         [{"code": "PlayersNotReady", "puuids": ["friend"], "args": {}}])

    def test_everyone_back(self):
        self.assertEqual(server.not_ready_restriction(lobby(friend_ready=True), "Lobby"), [])

    def test_in_queue_everyone_reads_not_ready(self):
        self.assertEqual(server.not_ready_restriction(lobby(me_ready=False), "Matchmaking"), [])
        self.assertEqual(server.not_ready_restriction(lobby(me_ready=False), "Lobby"), [])


if __name__ == "__main__":
    unittest.main()
