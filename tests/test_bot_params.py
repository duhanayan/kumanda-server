import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server  # noqa: E402


class BotParamsTest(unittest.TestCase):
    def params(self, a, taken=()):
        with mock.patch.object(server, "_team_bot_positions", return_value=set(taken)):
            return server._bot_params(a)

    def test_missing_position_gets_first_free_lane(self):
        # The client rejects an empty role (400 BAD_JSON_FORMAT); the role must always be set.
        p = self.params({"championId": 1, "difficulty": "RSINTRO", "team": "200"}, taken={"TOP", "JUNGLE"})
        self.assertEqual(p["position"], "MIDDLE")
        self.assertEqual(p["teamId"], "200")

    def test_all_lanes_taken_falls_back_to_middle(self):
        p = self.params({"championId": 1, "team": "100"}, taken=set(server.BOT_LANES))
        self.assertEqual(p["position"], "MIDDLE")

    def test_given_position_is_kept(self):
        p = self.params({"championId": 1, "team": "100", "position": "utility"})
        self.assertEqual(p["position"], "UTILITY")

    def test_invalid_team_or_difficulty(self):
        with self.assertRaises(ValueError):
            self.params({"championId": 1, "team": "300"})
        with self.assertRaises(ValueError):
            self.params({"championId": 1, "difficulty": "UBER"})


if __name__ == "__main__":
    unittest.main()
