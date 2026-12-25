import unittest

from kumanda_live_activity import ActivityTracker


def session(my_actions=(), timer=None, champion=0, locked=False):
    actions = [[dict(a, actorCellId=a.get("actorCellId", 0)) for a in my_actions]]
    if locked:
        actions.append([{"id": 99, "actorCellId": 0, "type": "pick", "completed": True, "isInProgress": False}])
    return {"gameId": 1, "localPlayerCellId": 0, "myTeam": [{"cellId": 0, "championId": champion}],
            "actions": actions, "timer": timer or {"phase": "BAN_PICK", "adjustedTimeLeftInPhase": 30000,
                                                    "internalNowInEpochMs": 1_000_000 * 1000}}


NAMES = {103: "Ahri"}.get


class LiveActivityTest(unittest.TestCase):
    def setUp(self):
        self.t = ActivityTracker()
        self.now = 1_000_000

    def up(self, phase, **kw):
        return self.t.update(phase, champ_name=NAMES, now=self.now, queue="Ranked Solo/Duo", **kw)

    def test_queue_then_found_then_accept(self):
        kind, st = self.up("Matchmaking", search={"timeInQueue": 42})
        self.assertEqual((kind, st["phase"], st["since"]), ("update", "queue", self.now - 42))
        self.now += 1
        self.assertIsNone(self.up("Matchmaking", search={"timeInQueue": 43}))  # same state: do not send
        kind, st = self.up("ReadyCheck", ready_check={"playerResponse": "None", "timer": 2})
        self.assertEqual((st["phase"], st["deadline"]), ("found", self.now + 10))
        kind, st = self.up("ReadyCheck", ready_check={"playerResponse": "Accepted", "timer": 5})
        self.assertEqual(st["phase"], "accepted")
        self.assertNotIn("deadline", st)

    def test_declining_the_match_ends_the_activity(self):
        self.up("Matchmaking", search={"timeInQueue": 5})
        kind, st = self.up("ReadyCheck", ready_check={"playerResponse": "None", "timer": 1})
        self.assertEqual(st["phase"], "found")
        kind, st = self.up("ReadyCheck", ready_check={"playerResponse": "Declined", "timer": 3})
        self.assertEqual((kind, st["phase"]), ("end", "found"))
        self.assertIsNone(self.up("ReadyCheck", ready_check={"playerResponse": "Declined", "timer": 4}))
        self.assertIsNone(self.up("Lobby"))

    def test_champ_select_turns_and_lock(self):
        self.up("Matchmaking", search={"timeInQueue": 0})
        kind, st = self.up("ChampSelect", session=session([{"id": 1, "type": "ban", "isInProgress": True}]))
        self.assertEqual((st["phase"], st["deadline"]), ("ban", self.now + 30))
        kind, st = self.up("ChampSelect", session=session(champion=103))
        self.assertEqual((st["phase"], st["champion"]), ("waiting", ""))
        kind, st = self.up("ChampSelect", session=session([{"id": 2, "type": "pick", "isInProgress": True}], champion=103))
        self.assertEqual((st["phase"], st["champion"]), ("pick", "Ahri"))
        kind, st = self.up("ChampSelect", session=session(champion=103, locked=True))
        self.assertEqual((st["phase"], st["champion"]), ("locked", "Ahri"))
        fin = {"phase": "FINALIZATION", "adjustedTimeLeftInPhase": 20000, "internalNowInEpochMs": self.now * 1000}
        kind, st = self.up("ChampSelect", session=session(champion=103, locked=True, timer=fin))
        self.assertEqual(st["phase"], "finalizing")

    def test_planning_is_not_my_turn(self):
        plan = {"phase": "PLANNING", "adjustedTimeLeftInPhase": 25000, "internalNowInEpochMs": self.now * 1000}
        kind, st = self.up("ChampSelect", session=session([{"id": 2, "type": "pick", "isInProgress": True}], timer=plan))
        self.assertEqual(st["phase"], "waiting")

    def test_game_start_ends_with_started(self):
        self.up("Matchmaking", search={"timeInQueue": 42})
        self.up("ChampSelect", session=session([{"id": 2, "type": "pick", "isInProgress": True}], champion=103))
        for phase in ("GameStart", "InProgress", "Reconnect"):
            t = ActivityTracker()
            t.update("Matchmaking", now=self.now, queue="Ranked Solo/Duo", search={"timeInQueue": 42})
            kind, st = t.update(phase, now=self.now)
            self.assertEqual((kind, st), ("end", {"phase": "started", "since": self.now - 42, "queue": "Ranked Solo/Duo",
                                                  "champion": "", "auto": False}), phase)
        kind, st = self.up("GameStart")
        self.assertEqual((kind, st["phase"], st["champion"]), ("end", "started", "Ahri"))
        self.assertNotIn("deadline", st)
        self.assertIsNone(self.up("InProgress"))  # already ended

    def test_lobby_ends_with_last_state(self):
        self.up("Matchmaking")
        kind, st = self.up("Lobby")
        self.assertEqual((kind, st["phase"]), ("end", "queue"))
        self.assertIsNone(self.up("Lobby"))  # already ended

    def test_small_timer_drift_is_ignored(self):
        self.up("ChampSelect", session=session([{"id": 1, "type": "ban", "isInProgress": True}]))
        self.now += 1
        s = session([{"id": 1, "type": "ban", "isInProgress": True}],
                    timer={"phase": "BAN_PICK", "adjustedTimeLeftInPhase": 29000, "internalNowInEpochMs": self.now * 1000})
        self.assertIsNone(self.up("ChampSelect", session=s))

    def test_loading_screen_is_its_own_step(self):
        import kumanda_push_events as ev
        self.assertIsNone(self.up(ev.LOADING), "a desktop started while the game loads shows nothing")
        self.up("Matchmaking", search={"timeInQueue": 42})
        self.up("ChampSelect", session=session([{"id": 2, "type": "pick", "isInProgress": True}], champion=103))
        kind, st = self.up(ev.LOADING)
        self.assertEqual((kind, st["phase"], st["champion"], st["since"]), ("update", "loading", "Ahri", self.now - 42))
        self.assertNotIn("deadline", st)
        self.assertIsNone(self.up(ev.LOADING), "nothing changes while it loads")
        kind, st = self.up("InProgress")
        self.assertEqual((kind, st["phase"], st["champion"]), ("end", "started", "Ahri"))

    def test_missing_session_keeps_state(self):
        self.up("Matchmaking")
        self.assertIsNone(self.up("ChampSelect", session=None))


class ActivityAlertTest(unittest.TestCase):
    def test_alert_only_for_urgent_phase(self):
        import kumanda_apns as apns
        p = apns.build_activity_payload("update", {"phase": "found", "deadline": 110, "auto": False}, now=100, alert=True)
        assert p["aps"]["alert"]["title"]["loc-key"] == "PUSH_READY_CHECK_TITLE"
        assert p["aps"]["alert"]["body"]["loc-args"] == ["10"]
        assert "sound" not in p["aps"]["alert"]
        assert "alert" not in apns.build_activity_payload("update", {"phase": "queue"}, now=100, alert=True)["aps"]
        assert "alert" not in apns.build_activity_payload("update", {"phase": "found"}, now=100)["aps"]

    def test_game_started_alert_rings_and_stays_a_minute(self):
        import kumanda_apns as apns
        st = {"phase": "started", "since": 1, "queue": "", "champion": "", "auto": True}
        up = apns.build_activity_payload("update", st, now=100, alert=True)["aps"]
        self.assertEqual(up["alert"], {"title": {"loc-key": "PUSH_GAME_START_TITLE"},
                                       "body": {"loc-key": "PUSH_GAME_START_BODY", "loc-args": ["0"]},
                                       "sound": "default"})
        self.assertEqual(apns.build_activity_payload("end", st, now=100)["aps"]["dismissal-date"], 160)


if __name__ == "__main__":
    unittest.main()


class StaleDateTest(unittest.TestCase):
    """Without updates the lock screen shows "not updating" and the timer does not count forever."""

    def test_rule(self):
        import kumanda_apns as apns
        self.assertEqual(apns.activity_stale_date({"phase": "found", "deadline": 110}, 100), 140)
        self.assertEqual(apns.activity_stale_date({"phase": "pick", "deadline": 90}, 100), 130)
        self.assertEqual(apns.activity_stale_date({"phase": "accepted"}, 100), 160)
        self.assertEqual(apns.activity_stale_date({"phase": "queue"}, 100), 100 + 1800)

    def test_payloads(self):
        import kumanda_apns as apns
        up = apns.build_activity_payload("update", {"phase": "queue"}, now=100)["aps"]
        self.assertEqual(up["stale-date"], 1900)
        start = apns.build_activity_payload("start", {"phase": "found", "deadline": 112}, "PC", now=100)["aps"]
        self.assertEqual(start["stale-date"], 142)
        end = apns.build_activity_payload("end", {"phase": "queue"}, now=100)["aps"]
        self.assertNotIn("stale-date", end)
        self.assertEqual(end["dismissal-date"], 130)
        self.assertEqual(apns.build_activity_payload("end", {"phase": "queue"}, now=100, dismiss_now=True)["aps"]
                         ["dismissal-date"], 100)

