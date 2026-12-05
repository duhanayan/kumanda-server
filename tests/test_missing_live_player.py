import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server  # noqa: E402


def entry(puuid, champ):
    return {"puuid": puuid, "championId": champ, "summonerName": "", "profileIconId": 1}


SESSION = {"gameData": {
    "gameId": 77,
    "teamOne": [entry(f"e{i}", 10 + i) for i in range(5)],
    # Benim takımım: istemci Yasuo'yu (157) takım listesinden atlamış.
    "teamTwo": [entry("me", 201), entry("t1", 202), entry("t2", 203), entry("t3", 204)],
    "playerChampionSelections": [{"puuid": f"e{i}", "championId": 10 + i} for i in range(5)] + [
        {"puuid": "me", "championId": 201}, {"puuid": "t1", "championId": 202}, {"puuid": "t2", "championId": 203},
        {"puuid": "t3", "championId": 204}, {"puuid": "yas", "championId": 157, "spell1Id": 4, "spell2Id": 3}],
}}


class MissingLivePlayerTest(unittest.TestCase):
    def fake_get(self, path, timeout=5):
        if path == "/lol-gameflow/v1/session":
            return SESSION
        if path == "/lol-summoner/v1/current-summoner":
            return {"puuid": "me"}
        return None

    def test_missing_teammate_added_to_short_team_during_loading(self):
        with mock.patch.object(server.lcu, "get", side_effect=self.fake_get), \
                mock.patch.object(server, "live_client_players", return_value=None):
            key, teams = server.live_game_players()
        self.assertEqual([len(t) for t in teams], [5, 5])
        yas = next(p for p in teams[0] if p["puuid"] == "yas")
        self.assertEqual((yas["championId"], yas["spells"], yas["isMe"]), (157, [4, 3], False))

    def test_team_taken_from_live_data_when_available(self):
        champs = [{"id": 157, "name": "Yasuo"}, {"id": 201, "name": "Braum"}, {"id": 10, "name": "Gwen"}]
        live = [{"championName": "Braum", "team": "CHAOS"}, {"championName": "Yasuo", "team": "CHAOS"},
                {"championName": "Gwen", "team": "ORDER"}]
        with mock.patch.object(server.lcu, "get", side_effect=self.fake_get), \
                mock.patch.object(server, "live_client_players", return_value=live), \
                mock.patch.object(server, "champions", return_value=champs):
            _, teams = server.live_game_players()
        self.assertIn("yas", [p["puuid"] for p in teams[0]])
        self.assertTrue(teams[0][0]["isMe"])

    def test_full_teams_untouched(self):
        full = {"gameData": {**SESSION["gameData"], "teamTwo": SESSION["gameData"]["teamTwo"] + [entry("yas", 157)]}}
        with mock.patch.object(server.lcu, "get", side_effect=lambda p, timeout=5: full if "session" in p else self.fake_get(p)), \
                mock.patch.object(server, "live_client_players") as live:
            _, teams = server.live_game_players()
        self.assertEqual([len(t) for t in teams], [5, 5])
        live.assert_not_called()


if __name__ == "__main__":
    unittest.main()
