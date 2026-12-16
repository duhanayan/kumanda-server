import os
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server  # noqa: E402


class ServerTime:
    """server.py'nin gördüğü `time`: yalnız sleep değişir, gerisi gerçek time modülü. server.time global time
    modülü olduğundan mock.patch.object(server.time, "sleep") süreçteki bütün iş parçacıklarını etkilerdi."""

    def __init__(self, sleep):
        self.sleep = sleep

    def __getattr__(self, name):
        return getattr(time, name)


GAME = {"gameType": "MATCHED_GAME", "gameMode": "CLASSIC", "gameDuration": 1800, "gameCreation": 1, "queueId": 420,
        "participants": [{"championId": 1, "stats": {"win": True, "kills": 5, "deaths": 2, "assists": 7}}]}


class FakeLCU:
    """puuid'e göre yanıt veren sahte istemci; `slow` oyuncuların maç geçmişi `gate` açılana kadar bekler,
    `fail` oyuncularınki zaman aşımı gibi boş döner (ilk `fail_times` denemede)."""

    def __init__(self, slow=(), fail=(), fail_times=2):
        self.calls = []
        self.slow, self.fail = set(slow), set(fail)
        self.fail_left = {p: fail_times for p in fail}
        self.gate = threading.Event()
        self.lock = threading.Lock()

    phase = "InProgress"
    session = None

    def get(self, path, timeout=5):
        with self.lock:
            self.calls.append(path)
        if "gameflow-phase" in path:
            return self.phase
        if path == "/lol-champ-select/v1/session":
            return self.session
        if "/matches" in path:
            puuid = path.split("/")[5]
            if puuid in self.slow:
                self.gate.wait(5)
            with self.lock:
                if self.fail_left.get(puuid, 0) > 0:
                    self.fail_left[puuid] -= 1
                    return None
            return {"games": {"games": [GAME]}}
        if "/champion-mastery" in path:
            return [{"championId": 1, "championLevel": 7, "championPoints": 50000}]
        if "/ranked-stats/" in path:
            return {"queues": [{"queueType": "RANKED_SOLO_5x5", "tier": "GOLD", "division": "II", "leaguePoints": 10}]}
        if "/summoners/puuid/" in path:
            pu = path.rsplit("/", 1)[1]
            return {"puuid": pu, "gameName": pu.upper(), "tagLine": "TR1", "profileIconId": 7}
        return None

    def count(self, part, puuid):
        return sum(1 for c in self.calls if part in c and puuid in c)


def teams(n=2):
    return [[{"puuid": f"pa{i}", "championId": 1, "name": "", "tag": ""} for i in range(n)],
            [{"puuid": f"pb{i}", "championId": 1, "name": "", "tag": ""} for i in range(n)]]


class AnalysisSpeedTest(unittest.TestCase):
    def setUp(self):
        server._player_raw.clear()
        server._player_inflight.clear()
        server._analysis.update(key=None, status="idle", data=None, done=0, total=0, teams=None, slots=None)
        server._summoner_cache.clear() if hasattr(server, "_summoner_cache") else None
        p = mock.patch.object(server, "time", ServerTime(lambda s: None))
        p.start()
        self.addCleanup(p.stop)

    def start(self, fake, key="g1", t=None):
        for target, value in ((server, "lcu"),):
            p = mock.patch.object(target, value, fake)
            p.start()
            self.addCleanup(p.stop)
        self.t = t or teams()
        self.key = key
        return self.state()

    def state(self):
        with mock.patch.object(server, "live_game_players", return_value=(self.key, self.t)), \
                mock.patch.object(server, "enrich_analysis", side_effect=lambda d, k: d):
            return server.analysis_state()

    def wait(self, cond):
        for _ in range(250):
            if cond():
                return
            threading.Event().wait(0.02)  # time.sleep sahte (sunucudaki bekleme kısalsın diye)
        self.fail("zaman aşımı")

    def run_analysis(self, fake, key="g1"):
        self.start(fake, key)
        self.wait(lambda: server._analysis["status"] == "ready")
        return self.state()

    def test_partial_rows_while_loading(self):
        fake = FakeLCU(slow={"pb1"})
        self.start(fake)
        self.wait(lambda: server._analysis["done"] >= 3)
        res = self.state()
        self.assertEqual(res["status"], "loading")
        players = [p for t in res["data"]["teams"] for p in t["players"]]
        self.assertEqual(len(players), 4)
        self.assertTrue(players[3].get("pending"), "yavaş oyuncu bekliyor")
        self.assertFalse(players[0].get("pending"))
        self.assertEqual(players[0]["rank"]["tier"], "GOLD")
        fake.gate.set()
        self.wait(lambda: server._analysis["status"] == "ready")

    def test_cached_players_not_refetched(self):
        fake = FakeLCU()
        self.run_analysis(fake, key="g1")
        self.assertEqual(fake.count("/matches", "pa0"), 1)
        self.key = "g2"
        self.state()
        self.wait(lambda: server._analysis["status"] == "ready")
        self.assertEqual(fake.count("/matches", "pa0"), 1, "10 dk içinde ikinci maçta önbellekten")

    def test_timed_out_player_retried_last(self):
        fake = FakeLCU(fail={"pa1"}, fail_times=2)  # ilk tur: iki deneme de boş
        res = self.run_analysis(fake)
        self.assertEqual(res["status"], "ready")
        p = res["data"]["teams"][0]["players"][1]
        self.assertIsNotNone(p["form"], "en sonda tekrar denendi ve tamamlandı")
        self.assertEqual(fake.count("/matches", "pa1"), 3)
        self.assertEqual(server._analysis["done"], 4, "tekrar deneme sayacı şişirmez")

    def test_prefetch_in_champ_select_only_my_team(self):
        fake = FakeLCU()
        fake.phase = "ChampSelect"
        fake.session = {"localPlayerCellId": 0, "myTeam": [{"cellId": 0, "puuid": "pa0"}, {"cellId": 1, "puuid": "pa1"}],
                        "theirTeam": [{"cellId": 5, "puuid": "pb0"}]}
        server.note_api_use()
        with mock.patch.object(server, "lcu", fake):
            server.analysis_tick()
            for f in list(server._player_inflight.values()):
                f.result(5)
        self.assertIn("pa0", server._player_raw)
        self.assertIn("pa1", server._player_raw)
        self.assertNotIn("pb0", server._player_raw)

    def test_game_start_begins_analysis_without_phone_screen(self):
        fake = FakeLCU()
        server.note_api_use()
        server._analysis_auto["phase"] = "ChampSelect"
        self.t, self.key = teams(), "g9"
        with mock.patch.object(server, "lcu", fake), \
                mock.patch.object(server, "live_game_players", return_value=(self.key, self.t)):
            server.analysis_tick()
            self.assertEqual(server._analysis["key"], "g9")
            n = len(fake.calls)
            server.analysis_tick()  # başladıktan sonra her turda yeniden sormaz
            self.assertEqual(len(fake.calls) - n, 1, "yalnız aşama sorusu")
        self.wait(lambda: server._analysis["status"] == "ready")

    def test_idle_server_does_not_touch_client(self):
        server._last_api_use = 0
        get = mock.Mock()
        with mock.patch.object(server, "lcu", mock.Mock(get=get)), \
                mock.patch.object(server.PUSH, "active", return_value=False):
            server.analysis_tick()
        get.assert_not_called()


if __name__ == "__main__":
    unittest.main()
