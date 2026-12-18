"""Teamfight Tactics: modes are listed in their own group, flagged in lobby/game state, no analysis."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("KUMANDA_DATA_DIR", tempfile.mkdtemp())

import server  # noqa: E402


class FakeLCU:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def get(self, path, timeout=5):
        return self.routes.get(path)

    def request(self, method, path, body=None, raw=False, timeout=5):
        self.calls.append((method, path, body))
        return 204, None


def q(qid, mode, name, *, ranked=False, category="PvP", qtype="", available="Available"):
    return {"id": qid, "gameMode": mode, "description": name, "isRanked": ranked, "category": category,
            "type": qtype, "queueAvailability": available}


QUEUES = [
    q(420, "CLASSIC", "Ranked Solo/Duo", ranked=True, qtype="RANKED_SOLO_5x5"),
    q(400, "CLASSIC", "Normal Draft"),
    q(450, "ARAM", "ARAM"),
    q(1700, "CHERRY", "Arena"),
    q(1090, "TFT", "Normal (TFT)", qtype="NORMAL_TFT"),
    q(1100, "TFT", "Ranked (TFT)", ranked=True, qtype="RANKED_TFT"),
    q(1130, "TFT", "Hyper Roll", ranked=True, qtype="RANKED_TFT_TURBO"),
    q(1160, "TFT", "Double Up", ranked=True, qtype="RANKED_TFT_DOUBLE_UP"),
    q(1220, "TFT", "Tutorial (TFT)", qtype="TFT_TUTORIAL"),
    q(1110, "TUTORIAL_TFT", "Tutorial"),
    q(1210, "TFT", "Choncc's Treasure", available="NotAvailable"),
    q(830, "CLASSIC", "Intro Bots", category="VersusAi", qtype="BOT"),
    q(700, "CLASSIC", "Clash", qtype="CLASH"),
]


class Base(unittest.TestCase):
    def setUp(self):
        self.saved = server.lcu
        server._cache["queues"] = None
        server.lcu = FakeLCU({})

    def tearDown(self):
        server.lcu = self.saved
        server._cache["queues"] = None

    def routes(self, **kw):
        server.lcu.routes.update(kw)


class QueuesTest(Base):
    def test_tft_modes_are_listed_in_their_own_group(self):
        self.routes(**{"/lol-game-queues/v1/queues": QUEUES})
        items = server.queues()
        by_id = {i["id"]: i for i in items}
        for qid in (1090, 1100, 1130, 1160):
            with self.subTest(qid=qid):
                self.assertEqual(by_id[qid]["groupCode"], "tft")
                self.assertEqual(by_id[qid]["group"], "Teamfight Tactics")
        # Ranked TFT does not mix into the LoL ranked group
        self.assertEqual([i["id"] for i in items if i["groupCode"] == "ranked"], [420])
        for qid in (1220, 1110, 1210, 700):
            self.assertNotIn(qid, by_id, qid)

    def test_group_order_puts_tft_after_arena_before_bots(self):
        self.routes(**{"/lol-game-queues/v1/queues": QUEUES})
        groups = list(dict.fromkeys(i["groupCode"] for i in server.queues()))
        self.assertEqual(groups, ["ranked", "normal", "aram", "arena", "tft", "bots"])

    def test_queue_group_matrix(self):
        for mode in ("TFT", "tft", "TFT_TURBO", "TFT_DOUBLEUP"):
            for ranked in (False, True):
                with self.subTest(mode=mode, ranked=ranked):
                    self.assertEqual(server.queue_group({"gameMode": mode, "isRanked": ranked}), "tft")
        self.assertEqual(server.queue_group({"gameMode": "CLASSIC", "isRanked": True}), "ranked")

    def test_is_tft_mode(self):
        for v, want in (("TFT", True), ("tft_turbo", True), ("CLASSIC", False), ("", False), (None, False),
                        (5, False), ("CHERRY", False)):
            with self.subTest(v=v):
                self.assertIs(server.is_tft_mode(v), want)


def lobby(mode, size=8):
    return {"gameConfig": {"gameMode": mode, "queueId": 1090, "isCustom": False, "maxLobbySize": size,
                           "showPositionSelector": False},
            "localMember": {"isLeader": True, "puuid": "me"}, "members": [{"puuid": "me", "gameName": "Ben"}]}


class StateTest(Base):
    def state(self, phase, **routes):
        self.routes(**{"/lol-gameflow/v1/gameflow-phase": phase, "/lol-game-queues/v1/queues": QUEUES}, **routes)
        return server.build_state()

    def test_lobby_flag(self):
        for mode, want in (("TFT", True), ("CLASSIC", False), ("ARAM", False)):
            for phase in ("Lobby", "Matchmaking", "ReadyCheck"):
                with self.subTest(mode=mode, phase=phase):
                    st = self.state(phase, **{"/lol-lobby/v2/lobby": lobby(mode)})
                    self.assertIs(st["lobby"]["tft"], want)
                    self.assertFalse(st["lobby"]["showPositions"])
                    self.assertEqual(st["lobby"]["maxSize"], 8)

    def test_game_flag(self):
        for mode, want in (("TFT", True), ("CLASSIC", False), (None, False)):
            for phase in ("GameStart", "InProgress", "Reconnect"):
                with self.subTest(mode=mode, phase=phase):
                    st = self.state(phase, **{"/lol-gameflow/v1/session": {"gameData": {"queue": {"gameMode": mode}}}})
                    self.assertIs(st["game"]["tft"], want)

    def test_game_flag_without_session(self):
        st = self.state("InProgress")
        self.assertFalse(st["game"]["tft"])


class AnalysisTest(Base):
    def test_tft_game_is_not_analysed(self):
        for phase in ("GameStart", "InProgress", "Reconnect"):
            with self.subTest(phase=phase):
                self.routes(**{"/lol-gameflow/v1/gameflow-phase": phase,
                               "/lol-gameflow/v1/session": {"gameData": {"queue": {"gameMode": "TFT"}, "gameId": 9,
                                                                         "teamOne": [{"puuid": "a"}]}}})
                self.assertEqual(server.analysis_state(), {"status": "unsupported"})
                self.assertEqual(server.lcu.calls, [])

    def test_background_tick_skips_tft(self):
        self.routes(**{"/lol-gameflow/v1/gameflow-phase": "InProgress",
                       "/lol-gameflow/v1/session": {"gameData": {"queue": {"gameMode": "TFT"}}}})
        server.note_api_use()
        server._analysis_auto["phase"] = None
        started = []
        orig = server.analysis_state
        server.analysis_state = lambda *a: started.append(1) or {"status": "loading"}
        try:
            server.analysis_tick()
        finally:
            server.analysis_state = orig
        self.assertEqual(started, [])


class ActionsTest(Base):
    def test_tft_queue_can_be_created_and_searched(self):
        server.lcu.routes["/lol-lobby/v2/lobby"] = lobby("TFT")
        for body in ({"type": "create_lobby", "queueId": 1090}, {"type": "search_start"}, {"type": "accept"}, {"type": "search_cancel"}, {"type": "play_again"}):
            with self.subTest(body=body):
                status, _ = server.do_action(body)
                self.assertLess(status, 300)
        paths = [c[1] for c in server.lcu.calls]
        self.assertIn("/lol-lobby/v2/lobby", paths)
        self.assertIn("/lol-lobby/v2/lobby/matchmaking/search", paths)


if __name__ == "__main__":
    unittest.main()
