"""Notification detection hooked into the auto mode loop (fake LCU; the client is never called)."""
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

    orphan_ends = 0

    def end_orphan_activities(self):
        self.orphan_ends += 1
        return 0


class LoopTest(unittest.TestCase):
    def setUp(self):
        self.saved = (server.lcu, server.PUSH, dict(server._auto), server._push_detector, server._activity)
        self.saved_status = server.game_status
        server.game_status = lambda game_id=None: {"loaded": True, "gameTime": 30}  # the match clock runs
        server._start_gate["done"] = False
        server._push_detector = push_events.EventDetector()
        server._activity = server.live_activity.ActivityTracker()
        server._activity_queue["name"] = None

    def tearDown(self):
        server.game_status = self.saved_status
        server._start_gate["done"] = False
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
        self.assertEqual(lcu.posts, [])  # auto accept off: does not accept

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
        # the queue name is not read again in the same loop
        server.lcu = FakeLCU(routes)
        server.autopilot_tick()
        self.assertNotIn("/lol-gameflow/v1/session", server.lcu.gets)

    def test_game_start_ends_activity(self):
        routes = dict(self.READY, **{"/lol-gameflow/v1/session": {}})
        _, push = self.run_tick(routes, {"enabled": False, "autoAccept": False}, activity=True)
        server.lcu = FakeLCU({"/lol-gameflow/v1/gameflow-phase": "InProgress"})
        server.autopilot_tick()
        self.assertEqual(push.changes[-1][0], "end")

    def test_loading_screen_is_not_game_start(self):
        """The client says InProgress on the loading screen: the activity and "game started" wait for the clock."""
        status = {"loaded": False, "loadingSeconds": 20}
        server.game_status = lambda game_id=None: dict(status)
        routes = dict(self.READY, **{"/lol-gameflow/v1/session": {"gameData": {"gameId": 7}}})
        _, push = self.run_tick(routes, {"enabled": False, "autoAccept": False}, activity=True)
        server.lcu = FakeLCU({"/lol-gameflow/v1/gameflow-phase": "InProgress",
                              "/lol-gameflow/v1/session": {"gameData": {"gameId": 7}}})
        server.autopilot_tick()
        self.assertEqual([e["event"] for e in push.events], ["ready_check"])
        self.assertEqual(push.changes[-1][0], "update", "activity stays open on the loading screen")
        self.assertEqual(server._auto_phase["last"], push_events.LOADING)

        status.update(loaded=True, gameTime=1)  # the match starts
        server.autopilot_tick()
        self.assertEqual([e["event"] for e in push.events], ["ready_check", "game_start"])
        self.assertEqual(push.changes[-1][0], "end")
        self.assertEqual(push.changes[-1][1]["phase"], "started")

        # later ticks in the same match do not ask the live data service again
        server.game_status = lambda game_id=None: self.fail("asked again")
        server.autopilot_tick()

    def test_game_start_sent_anyway_after_a_long_loading_screen(self):
        server.game_status = lambda game_id=None: {"loaded": False, "loadingSeconds": server.GAME_START_GIVE_UP}
        routes = dict(self.READY, **{"/lol-gameflow/v1/session": {}})
        _, push = self.run_tick(routes, {"enabled": False, "autoAccept": False})
        server.lcu = FakeLCU({"/lol-gameflow/v1/gameflow-phase": "InProgress", "/lol-gameflow/v1/session": {}})
        server.autopilot_tick()
        self.assertEqual([e["event"] for e in push.events], ["ready_check", "game_start"])


class _PhonePush(FakePush):
    """Model of the activity on the phone: an update opens it, an end or orphan cleanup closes it."""

    def __init__(self, alive):
        super().__init__(True, True)
        self.alive = alive

    def activity(self, change):
        if change:
            self.alive = change[0] == "update"
        return super().activity(change)

    def end_orphan_activities(self):
        n = 1 if self.alive else 0
        self.alive = False
        super().end_orphan_activities()
        return n


class ActivityCombinationTest(LoopTest):
    """The desktop may or may not have restarted (the phone has an activity it does not know); after every phase
    sequence the activity on the phone stays open only in queue / match found / champion select."""

    SESSION = {"localPlayerCellId": 0, "myTeam": [{"cellId": 0, "championId": 0}], "actions": [],
               "timer": {"phase": "BAN_PICK", "adjustedTimeLeftInPhase": 20000}}
    PHASES = {
        "Offline": None,
        "None": {"/lol-gameflow/v1/gameflow-phase": "None"},
        "Lobby": {"/lol-gameflow/v1/gameflow-phase": "Lobby"},
        "Matchmaking": {"/lol-gameflow/v1/gameflow-phase": "Matchmaking",
                        "/lol-matchmaking/v1/search": {"timeInQueue": 5}},
        "Found": {"/lol-gameflow/v1/gameflow-phase": "ReadyCheck",
                  "/lol-matchmaking/v1/ready-check": {"playerResponse": "None", "timer": 2}},
        "Accepted": {"/lol-gameflow/v1/gameflow-phase": "ReadyCheck",
                     "/lol-matchmaking/v1/ready-check": {"playerResponse": "Accepted", "timer": 4}},
        "ChampSelect": {"/lol-gameflow/v1/gameflow-phase": "ChampSelect", "/lol-champ-select/v1/session": SESSION},
        "InProgress": {"/lol-gameflow/v1/gameflow-phase": "InProgress"},
        "EndOfGame": {"/lol-gameflow/v1/gameflow-phase": "EndOfGame"},
    }
    NEEDS = {"Matchmaking", "Found", "Accepted", "ChampSelect"}

    def tick(self, name):
        routes = self.PHASES[name]

        class Offline(FakeLCU):
            def get(self, path, timeout=5):
                raise server.LCUOffline()

        server.lcu = Offline({}) if routes is None else FakeLCU(dict(routes, **{"/lol-gameflow/v1/session": {}}))
        try:
            server.autopilot_tick()
        except server.LCUOffline:
            pass

    def test_all_sequences(self):
        import itertools
        failures = []
        for orphan in (False, True):
            for seq in itertools.product(self.PHASES, repeat=3):
                server._activity = server.live_activity.ActivityTracker()
                server._activity_queue["name"] = None
                server.PUSH = phone = _PhonePush(orphan)
                server._auto.clear()
                server._auto.update({**server.autopilot.defaults(), "enabled": False, "autoAccept": False})
                for i, name in enumerate(seq):
                    self.tick(name)
                    if phone.alive != (name in self.NEEDS):
                        failures.append(f"old={orphan} {seq} step {i} ({name}): activity {phone.alive}")
                        break
        self.assertEqual(failures, [], "\n".join(failures[:20]))


if __name__ == "__main__":
    unittest.main()
