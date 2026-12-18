"""Profile icons: summoner cache and the icon / fromIcon fields added to the API (client is mocked)."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_tmp = tempfile.mkdtemp()
os.environ.setdefault("KUMANDA_DATA_DIR", _tmp)

import server  # noqa: E402

ME = "me-puuid"
FRIEND = {"puuid": "f-puuid", "pid": "f-puuid@eu1.pvp.net", "id": "f-puuid@eu1.pvp.net", "gameName": "Arkadaş",
          "gameTag": "EUW", "icon": 23, "summonerId": 11}
STRANGER = {"puuid": "s-puuid", "summonerId": 22, "gameName": "Yabancı", "tagLine": "TR1", "profileIconId": 6220}


class FakeLCU:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def get(self, path, timeout=5):
        self.calls.append(path)
        for prefix, value in self.routes.items():
            if path.startswith(prefix):
                return value(path) if callable(value) else value
        return None


class Base(unittest.TestCase):
    def setUp(self):
        server._summoners.clear()
        server._summoner_misses.clear()
        server._cache.pop("chat_me", None)

    def patch(self, routes):
        fake = FakeLCU(routes)
        p = mock.patch.object(server, "lcu", fake)
        p.start()
        self.addCleanup(p.stop)
        return fake


class SummonerCacheTest(Base):
    def test_by_puuid_cached(self):
        fake = self.patch({"/lol-summoner/v2/summoners/puuid/": STRANGER})
        self.assertEqual(server.summoner_by_puuid("s-puuid")["icon"], 6220)
        self.assertEqual(server.summoner_by_puuid("s-puuid")["icon"], 6220)
        self.assertEqual(len(fake.calls), 1)
        # the same entry is found by summonerId too
        self.assertEqual(server.summoner_by_id(22)["name"], "Yabancı")
        self.assertEqual(len(fake.calls), 1)

    def test_miss_not_retried_immediately(self):
        fake = self.patch({})
        self.assertIsNone(server.summoner_by_puuid("x"))
        self.assertIsNone(server.summoner_by_puuid("x"))
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(server.summoner_icon("x"), 0)

    def test_batch_by_ids(self):
        fake = self.patch({"/lol-summoner/v2/summoners?ids=": [STRANGER]})
        out = server.summoners_by_ids([22, 33, 22])
        self.assertEqual(out[22]["icon"], 6220)
        self.assertNotIn(33, out)
        self.assertEqual(len(fake.calls), 1)
        server.summoners_by_ids([22, 33])  # 22 is cached, 33 was recently not found
        self.assertEqual(len(fake.calls), 1)

    def test_known_icons_skip_lookup(self):
        fake = self.patch({})
        self.assertEqual(server.summoner_icon("f-puuid", known={"f-puuid": 23}), 23)
        self.assertEqual(fake.calls, [])

    def test_pid_puuid(self):
        self.assertEqual(server.pid_puuid("abc@eu1.pvp.net"), "abc")
        self.assertEqual(server.pid_puuid(None), "")


class EndpointIconTest(Base):
    def test_conversations_icon(self):
        self.patch({
            "/lol-chat/v1/conversations": [
                {**FRIEND, "type": "chat", "unreadMessageCount": 0},
                {"id": "s-puuid@eu1.pvp.net", "pid": "s-puuid@eu1.pvp.net", "type": "chat", "gameName": "Yabancı"},
                {"id": "lobby@x", "type": "customGame"},
            ],
            "/lol-chat/v1/friends": [FRIEND],
            "/lol-chat/v1/me": {"pid": "me@eu1.pvp.net"},
            "/lol-summoner/v2/summoners/puuid/s-puuid": STRANGER,
        })
        by_id = {c["id"]: c for c in server.conversations_state()}
        self.assertEqual(by_id["f-puuid@eu1.pvp.net"]["icon"], 23)
        self.assertEqual(by_id["s-puuid@eu1.pvp.net"]["icon"], 6220)
        self.assertEqual(by_id["lobby@x"]["icon"], 0)

    def test_messages_from_icon(self):
        msgs = [
            {"id": "1", "body": "selam", "type": "groupchat", "fromPuuid": "f-puuid", "fromPid": "f-puuid@eu1.pvp.net"},
            {"id": "2", "body": "hey", "type": "groupchat", "fromPuuid": "s-puuid", "fromPid": "s-puuid@eu1.pvp.net"},
            {"id": "3", "body": "ben", "type": "groupchat", "fromPuuid": ME, "fromPid": "me@eu1.pvp.net"},
            {"id": "4", "body": "joined_room", "type": "system", "fromPid": "s-puuid@eu1.pvp.net"},
        ]
        self.patch({
            "/lol-chat/v1/conversations/lobby%40x/messages": msgs,
            "/lol-chat/v1/conversations": [{"id": "lobby@x", "type": "customGame"}],
            "/lol-chat/v1/friends": [FRIEND],
            "/lol-chat/v1/me": {"pid": "me@eu1.pvp.net"},
            "/lol-summoner/v2/summoners/puuid/s-puuid": STRANGER,
        })
        out = {m["id"]: m for m in server.messages_state("lobby@x")}
        self.assertEqual(out["1"]["fromIcon"], 23)
        self.assertEqual(out["2"]["fromIcon"], 6220)
        self.assertEqual(out["3"]["fromIcon"], 0)
        self.assertEqual(out["4"]["fromIcon"], 0)

    def test_invite_from_icon(self):
        self.patch({
            "/lol-chat/v1/conversations": [],
            "/lol-lobby/v2/received-invitations": [
                {"invitationId": "i1", "state": "Pending", "fromSummonerId": 22, "fromSummonerName": ""}],
            "/lol-summoner/v1/summoners/22": STRANGER,
        })
        inv = server.social_summary()["invites"][0]
        self.assertEqual(inv["fromIcon"], 6220)
        self.assertEqual(inv["from"], "Yabancı")

    def test_recent_players_icon(self):
        fake = self.patch({
            "/lol-summoner/v1/current-summoner": {"puuid": ME},
            "/lol-chat/v1/friends": [FRIEND],
            "/lol-match-history/v1/recently-played-summoners": [
                {"puuid": "s-puuid", "summonerId": 22, "gameName": "Yabancı", "gameCreationDate": "2"},
                {"puuid": "z-puuid", "summonerId": 33, "gameName": "Z", "gameCreationDate": "1"},
                {"puuid": "f-puuid", "summonerId": 11, "gameName": "Arkadaş", "gameCreationDate": "3"},
            ],
            "/lol-summoner/v2/summoners?ids=": [STRANGER],
        })
        out = server.recent_players()
        self.assertEqual([(p["name"], p["icon"]) for p in out], [("Yabancı", 6220), ("Z", 0)])
        self.assertEqual(sum(1 for c in fake.calls if c.startswith("/lol-summoner/v2/summoners?ids=")), 1)

    def test_analysis_player_icon(self):
        self.patch({"/lol-summoner/v2/summoners/puuid/s-puuid": STRANGER})
        with mock.patch.object(server, "rank_info", return_value=None), \
                mock.patch.object(server, "recent_games", return_value=[]):
            res = server.analyze_player({"puuid": "s-puuid", "name": "Yabancı", "championId": 1})
            self.assertEqual(res["icon"], 6220)
            bot = server.analyze_player({"bot": True, "name": "Annie"})
            self.assertEqual(bot["icon"], 0)


class CacheCapTest(unittest.TestCase):
    def test_lookup_caches_drop_the_oldest_entries(self):
        cache = {}
        for i in range(5):
            server._remember(cache, i, str(i), cap=3)
        self.assertEqual(list(cache), [2, 3, 4])
        server._remember(cache, 2, "again", cap=3)
        server._remember(cache, 5, "5", cap=3)
        self.assertEqual(list(cache), [4, 2, 5], "a rewritten entry counts as new")

    def test_summoner_cache_is_capped(self):
        saved = dict(server._summoners)
        server._summoners.clear()
        try:
            with mock.patch.object(server, "SUMMONERS_MAX", 4):
                for i in range(1, 6):
                    server._remember_summoner({"puuid": f"p{i}", "summonerId": i, "gameName": "x"})
            self.assertEqual(len(server._summoners), 4)
            self.assertIn(("id", 5), server._summoners)
        finally:
            server._summoners.clear()
            server._summoners.update(saved)


if __name__ == "__main__":
    unittest.main()
