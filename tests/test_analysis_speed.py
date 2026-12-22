import os
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server  # noqa: E402


class ServerTime:
    """The `time` that server.py sees: only sleep changes, the rest is the real time module. server.time is the
    global time module, so mock.patch.object(server.time, "sleep") would affect every thread in the process."""

    def __init__(self, sleep):
        self.sleep = sleep

    def __getattr__(self, name):
        return getattr(time, name)


GAME = {"gameType": "MATCHED_GAME", "gameMode": "CLASSIC", "gameDuration": 1800, "gameCreation": 1, "queueId": 420,
        "participants": [{"championId": 1, "stats": {"win": True, "kills": 5, "deaths": 2, "assists": 7}}]}


class FakeLCU:
    """Fake client that answers by puuid; the rank of `slow` players waits until `gate` opens (not their match
    history: that is asked one player at a time, so it would hold up the others), match history of `fail` players
    comes back empty like a timeout (for the first `fail_times` attempts)."""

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
            with self.lock:
                if self.fail_left.get(puuid, 0) > 0:
                    self.fail_left[puuid] -= 1
                    return None
            return {"games": {"games": [GAME]}}
        if "/champion-mastery" in path:
            return [{"championId": 1, "championLevel": 7, "championPoints": 50000}]
        if "/ranked-stats/" in path:
            if path.rsplit("/", 1)[1] in self.slow:
                self.gate.wait(5)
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
            threading.Event().wait(0.02)  # time.sleep is fake (keeps the server's waits short)
        self.fail("timed out")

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
        self.assertTrue(players[3].get("pending"), "slow player is pending")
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
        self.assertEqual(fake.count("/matches", "pa0"), 1, "second match within 10 min comes from the cache")

    def test_timed_out_player_retried_last(self):
        fake = FakeLCU(fail={"pa1"}, fail_times=1)  # first round: empty, like a timeout
        res = self.run_analysis(fake)
        self.assertEqual(res["status"], "ready")
        p = res["data"]["teams"][0]["players"][1]
        self.assertIsNotNone(p["form"], "retried at the end and completed")
        self.assertEqual(fake.count("/matches", "pa1"), 2)
        self.assertEqual(server._analysis["done"], 4, "a retry does not inflate the counter")

    def test_match_history_is_asked_one_player_at_a_time(self):
        fake = FakeLCU()
        real, lock = fake.get, threading.Lock()
        running, most, timeouts = [0], [0], set()

        def get(path, timeout=5):
            if "/matches" not in path:
                return real(path, timeout)
            with lock:
                running[0] += 1
                most[0] = max(most[0], running[0])
                timeouts.add(timeout)
            threading.Event().wait(0.02)
            with lock:
                running[0] -= 1
            return real(path, timeout)

        fake.get = get
        self.t = teams(5)
        self.start(fake, t=self.t)
        self.wait(lambda: server._analysis["status"] == "ready")
        self.assertEqual(most[0], 1, "the client answers them one after another anyway")
        self.assertEqual(timeouts, {server.HISTORY_TIMEOUT})
        players = [p for t in self.state()["data"]["teams"] for p in t["players"]]
        self.assertEqual(len([p for p in players if p["form"]]), 10, "every player has a form")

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
            server.analysis_tick()  # once started, it does not ask again every round
            self.assertEqual(len(fake.calls) - n, 1, "only the phase query")
        self.wait(lambda: server._analysis["status"] == "ready")

    def test_unexpected_error_does_not_leave_the_player_loading(self):
        fake = FakeLCU()
        real = fake.get

        def broken(path, timeout=5):
            if "/ranked-stats/" in path and "pa1" in path:
                return {"queues": "not a list"}  # rank_info raises AttributeError on this
            return real(path, timeout)

        fake.get = broken
        res = self.run_analysis(fake)
        self.assertEqual(res["status"], "ready")
        p = res["data"]["teams"][0]["players"][1]
        self.assertIsNone(p["rank"])
        self.assertIsNotNone(p["form"], "the other parts of the player still arrive")
        self.assertNotIn("pa1", server._player_inflight, "a failed Future is not reused")
        self.assertNotIn("pa1", server._player_raw, "incomplete data is not cached")

    def test_failure_outside_the_parts_still_finishes(self):
        with mock.patch.object(server, "_fetch_raw", side_effect=RuntimeError("boom")):
            f = server.player_raw("px")
            self.assertIsNone(f.result(5))
        self.assertNotIn("px", server._player_inflight)

    def test_bans_come_from_this_games_champ_select(self):
        fake = FakeLCU()
        fake.phase = "ChampSelect"
        ban = lambda cell, cid: {"type": "ban", "completed": True, "championId": cid, "actorCellId": cell}  # noqa: E731
        fake.session = {"gameId": 77, "localPlayerCellId": 0, "myTeam": [{"cellId": 0}], "theirTeam": [{"cellId": 5}],
                        "actions": [[ban(0, 11), ban(5, 22)]]}
        server.note_api_use()
        server._last_bans.update(mine=[1], theirs=[2], time=time.time(), game=76)  # the previous game
        data = {"teams": [{"players": []}, {"players": []}]}
        with mock.patch.object(server, "lcu", fake), mock.patch.object(server, "live_client_players", return_value=None):
            self.assertEqual(server.enrich_analysis(data, 77)["teams"][0].get("bans"), None,
                             "the previous game's bans are not shown")
            server.analysis_tick()  # the phone never opened champ select
            out = server.enrich_analysis(data, 77)
            self.assertEqual((out["teams"][0]["bans"], out["teams"][1]["bans"]), ([11], [22]))
            self.assertNotIn("bans", server.enrich_analysis(data, 78)["teams"][0])

    def test_loop_slows_down_once_the_match_analysis_started(self):
        for phase, want in (("ChampSelect", 2), ("InProgress", 2), ("game", 10), ("Lobby", 10), (None, 10)):
            with self.subTest(phase=phase):
                server._analysis_auto["phase"] = phase
                self.assertEqual(server.analysis_wait_timeout(), want)
        server._analysis_auto["phase"] = None

    def test_idle_server_does_not_touch_client(self):
        server._last_api_use = 0
        get = mock.Mock()
        with mock.patch.object(server, "lcu", mock.Mock(get=get)), \
                mock.patch.object(server.PUSH, "active", return_value=False):
            server.analysis_tick()
        get.assert_not_called()


if __name__ == "__main__":
    unittest.main()
