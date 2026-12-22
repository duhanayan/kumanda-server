"""Notification event detection: match found, ban/pick turn, dedupe, auto mode bodies."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import kumanda_push_events as ev  # noqa: E402

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
NOW = 1_800_000_000.0
AUTO_OFF = {"enabled": False, "autoAccept": True, "picks": [1], "bans": [2]}


def action(aid, cell, kind, in_progress=False, completed=False, champ=0):
    return {"id": aid, "actorCellId": cell, "type": kind, "isInProgress": in_progress,
            "completed": completed, "championId": champ}


def session(phase, actions, me=2, game_id=555, left_ms=30000, stamp_ms=None):
    return {"gameId": game_id, "localPlayerCellId": me,
            "timer": {"phase": phase, "adjustedTimeLeftInPhase": left_ms, "isInfinite": False,
                      "internalNowInEpochMs": stamp_ms if stamp_ms is not None else NOW * 1000},
            "actions": actions}


# Ranked draft flow: PLANNING → bans (all at once) → picks
def draft(phase, ban_state, pick_state, me=2):
    bans = [action(i, c, "ban", *ban_state.get(c, (False, False))) for i, c in enumerate(range(0, 10))]
    picks = [action(10 + c, c, "pick", *pick_state.get(c, (False, False))) for c in range(0, 10)]
    return session(phase, [bans, picks[:1], picks[1:3], picks[3:5], picks[5:7], picks[7:9], picks[9:]], me=me)


class ReadyCheckTest(unittest.TestCase):
    def test_notifies_once_per_ready_check(self):
        d = ev.EventDetector()
        self.assertEqual(d.update("Matchmaking", now=NOW), [])
        out = d.update("ReadyCheck", {"playerResponse": "None"}, now=NOW + 1)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["event"], "ready_check")
        self.assertEqual(out[0]["dedupe"], str(int(NOW + 1)))
        self.assertFalse(out[0]["auto"])
        self.assertEqual(out[0]["expiresIn"], 15)
        # no repeat while the same accept screen lasts
        self.assertEqual(d.update("ReadyCheck", {"playerResponse": "None"}, now=NOW + 2), [])
        self.assertEqual(d.update("ReadyCheck", {"playerResponse": "None"}, now=NOW + 3), [])

    def test_new_ready_check_after_requeue(self):
        d = ev.EventDetector()
        first = d.update("ReadyCheck", {"playerResponse": "None"}, now=NOW)
        d.update("Matchmaking", now=NOW + 12)  # someone declined, back in queue
        second = d.update("ReadyCheck", {"playerResponse": "None"}, now=NOW + 40)
        self.assertEqual(len(second), 1)
        self.assertNotEqual(first[0]["dedupe"], second[0]["dedupe"])

    def test_already_answered_is_silent(self):
        for resp in ("Accepted", "Declined"):
            d = ev.EventDetector()
            self.assertEqual(d.update("ReadyCheck", {"playerResponse": resp}, now=NOW), [])

    def test_late_none_in_same_ready_check_still_notifies_once(self):
        d = ev.EventDetector()
        self.assertEqual(d.update("ReadyCheck", {}, now=NOW), [])  # response not readable yet
        self.assertEqual(len(d.update("ReadyCheck", {"playerResponse": "None"}, now=NOW + 1)), 1)
        self.assertEqual(d.update("ReadyCheck", {"playerResponse": "None"}, now=NOW + 2), [])

    def test_auto_variant_when_autopilot_accepts(self):
        d = ev.EventDetector()
        out = d.update("ReadyCheck", {"playerResponse": "None"},
                       autopilot={"enabled": True, "autoAccept": True}, now=NOW)
        self.assertTrue(out[0]["auto"])
        d = ev.EventDetector()
        out = d.update("ReadyCheck", {"playerResponse": "None"},
                       autopilot={"enabled": True, "autoAccept": False}, now=NOW)
        self.assertFalse(out[0]["auto"])
        d = ev.EventDetector()
        out = d.update("ReadyCheck", {"playerResponse": "None"},
                       autopilot={"enabled": False, "autoAccept": True}, now=NOW)
        self.assertTrue(out[0]["auto"])  # auto accept, independent of auto mode

    def test_client_offline_resets(self):
        d = ev.EventDetector()
        d.update("ReadyCheck", {"playerResponse": "None"}, now=NOW)
        d.update(None, now=NOW + 1)
        self.assertEqual(len(d.update("ReadyCheck", {"playerResponse": "None"}, now=NOW + 2)), 1)


class TurnTest(unittest.TestCase):
    def test_planning_intent_does_not_trigger(self):
        d = ev.EventDetector()
        # no notification in PLANNING even if my pick action is isInProgress (hover)
        s = draft("PLANNING", {}, {2: (True, False)})
        self.assertEqual(d.update("ChampSelect", session=s, now=NOW), [])

    def test_ban_then_pick_each_once(self):
        d = ev.EventDetector()
        d.update("ChampSelect", session=draft("PLANNING", {}, {}), now=NOW)
        bans_live = {c: (True, False) for c in range(10)}
        out = d.update("ChampSelect", session=draft("BAN_PICK", bans_live, {}), now=NOW + 1)
        self.assertEqual([(e["event"], e["dedupe"]) for e in out], [("ban_turn", "2")])
        self.assertEqual(out[0]["seconds"], 29)
        self.assertEqual(out[0]["expiresIn"], 29)
        self.assertEqual(d.update("ChampSelect", session=draft("BAN_PICK", bans_live, {}), now=NOW + 2), [])
        bans_done = {c: (False, True) for c in range(10)}
        # Someone else's pick: no notification for me
        self.assertEqual(d.update("ChampSelect", session=draft("BAN_PICK", bans_done, {0: (True, False)}), now=NOW + 5), [])
        out = d.update("ChampSelect", session=draft("BAN_PICK", bans_done, {1: (False, True), 2: (True, False)}), now=NOW + 9)
        self.assertEqual([(e["event"], e["dedupe"]) for e in out], [("pick_turn", "12")])
        self.assertEqual(d.update("ChampSelect", session=draft("BAN_PICK", bans_done, {2: (True, False)}), now=NOW + 10), [])

    def test_completed_action_is_ignored(self):
        d = ev.EventDetector()
        s = draft("BAN_PICK", {2: (True, True)}, {})
        self.assertEqual(d.update("ChampSelect", session=s, now=NOW), [])

    def test_new_session_resets_action_ids(self):
        d = ev.EventDetector()
        live = {2: (True, False)}
        s1 = draft("BAN_PICK", live, {})
        self.assertEqual(len(d.update("ChampSelect", session=s1, now=NOW)), 1)
        s2 = draft("BAN_PICK", live, {})
        s2["gameId"] = 556  # new match: action ids start over
        self.assertEqual(len(d.update("ChampSelect", session=s2, now=NOW + 60)), 1)

    def test_dodge_then_same_session_notifies_again(self):
        d = ev.EventDetector()
        s = draft("BAN_PICK", {2: (True, False)}, {})
        self.assertEqual(len(d.update("ChampSelect", session=s, now=NOW)), 1)
        d.update("Lobby", now=NOW + 5)
        self.assertEqual(len(d.update("ChampSelect", session=s, now=NOW + 60)), 1)

    def test_missing_session_keeps_state(self):
        d = ev.EventDetector()
        s = draft("BAN_PICK", {2: (True, False)}, {})
        d.update("ChampSelect", session=s, now=NOW)
        d.update("ChampSelect", session=None, now=NOW + 1)  # request dropped
        self.assertEqual(d.update("ChampSelect", session=s, now=NOW + 2), [])

    def test_min_expiration(self):
        d = ev.EventDetector()
        s = session("BAN_PICK", [[action(4, 2, "pick", True)]], left_ms=3000)
        out = d.update("ChampSelect", session=s, now=NOW)
        self.assertEqual(out[0]["seconds"], 3)
        self.assertEqual(out[0]["expiresIn"], 10)

    def test_auto_variants(self):
        live = {2: (True, False)}
        cases = [({"enabled": True, "bans": [1], "picks": []}, "ban_turn", True),
                 ({"enabled": True, "bans": [], "picks": [3]}, "ban_turn", False),
                 ({"enabled": False, "bans": [1], "picks": [3]}, "ban_turn", False)]
        for auto, kind, expected in cases:
            d = ev.EventDetector()
            out = d.update("ChampSelect", session=draft("BAN_PICK", live, {}), autopilot=auto, now=NOW)
            self.assertEqual((out[0]["event"], out[0]["auto"]), (kind, expected), auto)
        d = ev.EventDetector()
        out = d.update("ChampSelect", session=draft("BAN_PICK", {}, {2: (True, False)}),
                       autopilot={"enabled": True, "picks": [3]}, now=NOW)
        self.assertEqual((out[0]["event"], out[0]["auto"]), ("pick_turn", True))

    def test_recorded_practice_session(self):
        """Recorded real snapshots (practice tool, single pick, action id 0)."""
        with open(os.path.join(FIXTURES, "champselect_practice.json"), encoding="utf-8") as f:
            snaps = json.load(f)
        d = ev.EventDetector()
        events = []
        for s in snaps:
            now = s["timer"]["internalNowInEpochMs"] / 1000 + 0.5
            events += d.update("ChampSelect", session=s, autopilot=AUTO_OFF, now=now)
        self.assertEqual([(e["event"], e["dedupe"], e["seconds"]) for e in events], [("pick_turn", "0", 89)])

    def test_timer_seconds(self):
        self.assertEqual(ev.timer_seconds({"isInfinite": True, "adjustedTimeLeftInPhase": 5000}), 0)
        self.assertEqual(ev.timer_seconds({"adjustedTimeLeftInPhase": 30000, "internalNowInEpochMs": 1000_000},
                                          now=1010), 20)
        self.assertEqual(ev.timer_seconds(None), 0)


class GameStartTest(unittest.TestCase):
    def test_from_champ_select_once(self):
        d = ev.EventDetector()
        d.update("ChampSelect", session=None, now=NOW)
        out = d.update("GameStart", now=NOW + 1)
        self.assertEqual([(e.event, e["dedupe"], e["expiresIn"], e["auto"]) for e in out],
                         [("game_start", str(int(NOW + 1)), 60, False)])
        self.assertEqual(d.update("InProgress", now=NOW + 5), [])
        self.assertEqual(d.update("InProgress", now=NOW + 6), [])

    def test_loading_screen_then_match(self):
        d = ev.EventDetector()
        d.update("ChampSelect", session=None, now=NOW)
        self.assertEqual(d.update(ev.LOADING, now=NOW + 1), [])  # loading screen: not yet
        self.assertEqual(d.update(ev.LOADING, now=NOW + 60), [])
        self.assertEqual([e.event for e in d.update("InProgress", now=NOW + 90)], ["game_start"])
        self.assertEqual(d.update("InProgress", now=NOW + 91), [])

    def test_from_ready_check_or_queue(self):
        for before in ("ReadyCheck", "Matchmaking"):
            d = ev.EventDetector()
            d.update(before, ready_check={"playerResponse": "Accepted"}, now=NOW)
            self.assertEqual([e.event for e in d.update("InProgress", now=NOW + 1)], ["game_start"], before)

    def test_not_on_reconnect_or_when_opened_in_game(self):
        d = ev.EventDetector()
        self.assertEqual(d.update("InProgress", now=NOW), [])  # desktop app started during the game
        self.assertEqual(d.update("Reconnect", now=NOW + 1), [])
        self.assertEqual(d.update("InProgress", now=NOW + 2), [])
        d = ev.EventDetector()
        d.update("Lobby", now=NOW)
        self.assertEqual(d.update("GameStart", now=NOW + 1), [])  # custom game from the lobby (no select): not counted


if __name__ == "__main__":
    unittest.main()
