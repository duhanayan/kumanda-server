"""Otomatik mod döngüsüne bağlanan bildirim tespiti (sahte LCU; istemciye hiç gidilmez)."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("KUMANDA_DATA_DIR", tempfile.mkdtemp())

import kumanda_push_events as push_events  # noqa: E402
import server  # noqa: E402


class FakeLCU:
    def __init__(self, routes):
        self.routes = routes
        self.gets, self.posts = [], []

    def get(self, path, timeout=5):
        self.gets.append(path)
        return self.routes.get(path)

    def request(self, method, path, body=None, raw=False, timeout=5):
        self.posts.append((method, path, body))
        return 204, None


class FakePush:
    def __init__(self, active=True, activity=False):
        self._active, self._activity = active, activity
        self.events, self.changes = [], []

    def active(self):
        return self._active

    def activity_wanted(self):
        return self._activity

    def activity(self, change):
        if change:
            self.changes.append(change)
        return 1 if change else 0

    def notify(self, ev):
        self.events.append(dict(ev))
        return 1


class LoopTest(unittest.TestCase):
    def setUp(self):
        self.saved = (server.lcu, server.PUSH, dict(server._auto), server._push_detector, server._activity)
        server._push_detector = push_events.EventDetector()
        server._activity = server.live_activity.ActivityTracker()
        server._activity_queue["name"] = None

    def tearDown(self):
        server.lcu, server.PUSH, auto, server._push_detector, server._activity = self.saved
        server._auto.clear()
        server._auto.update(auto)

    def run_tick(self, routes, auto, push_active=True, activity=False):
        server.lcu = FakeLCU(routes)
        server.PUSH = FakePush(push_active, activity)
        server._auto.clear()
        server._auto.update({**server.autopilot.defaults(), **auto})
        server.autopilot_tick()
        return server.lcu, server.PUSH

    READY = {"/lol-gameflow/v1/gameflow-phase": "ReadyCheck",
             "/lol-matchmaking/v1/ready-check": {"playerResponse": "None"}}

    def test_ready_check_push_without_autopilot(self):
        lcu, push = self.run_tick(self.READY, {"enabled": False, "autoAccept": False})
        self.assertEqual([(e["event"], e["auto"]) for e in push.events], [("ready_check", False)])
        self.assertEqual(lcu.posts, [])  # otomatik kabul kapalı: kabul etmez

    def test_ready_check_push_with_autoaccept(self):
        lcu, push = self.run_tick(self.READY, {"enabled": True, "autoAccept": True})
        self.assertEqual([(e["event"], e["auto"]) for e in push.events], [("ready_check", True)])
        self.assertEqual(lcu.posts, [("POST", "/lol-matchmaking/v1/ready-check/accept", None)])

    def test_auto_accept_works_with_auto_mode_off(self):
        for push_active in (True, False):
            with self.subTest(push=push_active):
                lcu, push = self.run_tick(self.READY, {"enabled": False, "autoAccept": True}, push_active)
                self.assertEqual(lcu.posts, [("POST", "/lol-matchmaking/v1/ready-check/accept", None)])
                self.assertEqual([e["auto"] for e in push.events], [True] if push_active else [])

    def test_auto_accept_alone_leaves_champ_select_alone(self):
        session = {"gameId": 9, "localPlayerCellId": 1, "timer": {"phase": "BAN_PICK"},
                   "actions": [[{"id": 7, "actorCellId": 1, "type": "pick", "isInProgress": True,
                                 "completed": False, "championId": 0}]],
                   "myTeam": [{"cellId": 1, "assignedPosition": "middle"}]}
        routes = {"/lol-gameflow/v1/gameflow-phase": "ChampSelect", "/lol-champ-select/v1/session": session}
        lcu, _ = self.run_tick(routes, {"enabled": False, "autoAccept": True,
                                        "roles": {**server.autopilot.empty_roles(),
                                                  "MIDDLE": {"picks": [{"id": 103, "spells": [], "runes": "none"}],
                                                             "bans": []}}}, push_active=False)
        self.assertEqual(lcu.posts, [])
        self.assertNotIn("/lol-champ-select/v1/session", lcu.gets)

    def test_auto_accept_off_with_auto_mode_on_does_not_accept(self):
        lcu, _ = self.run_tick(self.READY, {"enabled": True, "autoAccept": False}, push_active=False)
        self.assertEqual(lcu.posts, [])

    def test_idle_when_nothing_to_do(self):
        lcu, push = self.run_tick(self.READY, {"enabled": False}, push_active=False)
        self.assertEqual(lcu.gets, [])
        self.assertEqual(push.events, [])

    def test_pick_turn_shares_session_with_autopilot(self):
        session = {"gameId": 9, "localPlayerCellId": 1,
                   "timer": {"phase": "BAN_PICK", "adjustedTimeLeftInPhase": 25000},
                   "actions": [[{"id": 7, "actorCellId": 1, "type": "pick", "isInProgress": True,
                                 "completed": False}]],
                   "myTeam": [{"cellId": 1}], "theirTeam": []}
        routes = {"/lol-gameflow/v1/gameflow-phase": "ChampSelect", "/lol-champ-select/v1/session": session}
        lcu, push = self.run_tick(routes, {"enabled": False})
        self.assertEqual([(e["event"], e["dedupe"], e["auto"]) for e in push.events], [("pick_turn", "7", False)])
        self.assertEqual(lcu.gets.count("/lol-champ-select/v1/session"), 1)


class ActivityLoopTest(LoopTest):
    def test_activity_off_reads_nothing_extra(self):
        lcu, push = self.run_tick(self.READY, {"enabled": False, "autoAccept": False})
        self.assertNotIn("/lol-gameflow/v1/session", lcu.gets)
        self.assertEqual(push.changes, [])

    def test_ready_check_starts_activity_with_queue_name(self):
        routes = dict(self.READY, **{"/lol-gameflow/v1/session": {"gameData": {"queue": {"id": 420}}}})
        lcu, push = self.run_tick(routes, {"enabled": False, "autoAccept": False}, activity=True)
        kind, st = push.changes[0]
        self.assertEqual((kind, st["phase"]), ("update", "found"))
        self.assertEqual(st["queue"], server.queue_name(420)[:48])
        # aynı döngüde sıra adı bir daha okunmaz
        server.lcu = FakeLCU(routes)
        server.autopilot_tick()
        self.assertNotIn("/lol-gameflow/v1/session", server.lcu.gets)

    def test_game_start_ends_activity(self):
        routes = dict(self.READY, **{"/lol-gameflow/v1/session": {}})
        _, push = self.run_tick(routes, {"enabled": False, "autoAccept": False}, activity=True)
        server.lcu = FakeLCU({"/lol-gameflow/v1/gameflow-phase": "InProgress"})
        server.autopilot_tick()
        self.assertEqual(push.changes[-1][0], "end")


if __name__ == "__main__":
    unittest.main()
