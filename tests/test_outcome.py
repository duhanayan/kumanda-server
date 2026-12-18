"""Command outcome check: the client says OK but the expected result does not show up."""
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("KUMANDA_DATA_DIR", tempfile.mkdtemp())

import kumanda_outcome as outcome  # noqa: E402
import server  # noqa: E402

LOBBY, SESSION, RC = outcome.LOBBY, outcome.SESSION, outcome.READY_CHECK


def getter(state):
    return lambda path: state.get(path)


def session(champion=0, completed=False, skin=0, spells=(4, 14)):
    return {"localPlayerCellId": 2,
            "myTeam": [{"cellId": 2, "championId": champion, "selectedSkinId": skin,
                        "spell1Id": spells[0], "spell2Id": spells[1]}],
            "actions": [[{"id": 7, "actorCellId": 2, "type": "pick", "championId": champion,
                          "completed": completed}]]}


def custom_lobby(me_team):
    me = {"summonerId": 1, "puuid": "me"}
    other = {"summonerId": 2, "puuid": "x"}
    return {"localMember": {"summonerId": 1, "puuid": "me", "isLeader": True},
            "gameConfig": {"isCustom": True, "customTeam100": [me] if me_team == 100 else [other],
                           "customTeam200": [me] if me_team == 200 else [other]}}


class CheckTest(unittest.TestCase):
    def verdict(self, a, state, before=None):
        return outcome.check(a, getter(state), before)

    def test_accept(self):
        a = {"type": "accept"}
        self.assertEqual(self.verdict(a, {RC: {"state": "InProgress", "playerResponse": "Accepted"}})[0], "ok")
        self.assertEqual(self.verdict(a, {RC: {"state": "InProgress", "playerResponse": "None"}}),
                         ("bad", "accepted", "None"))
        self.assertEqual(self.verdict(a, {})[0], "moot", "ready check over: no decision")

    def test_lock(self):
        a = {"type": "lock", "actionId": 7, "championId": 103}
        self.assertEqual(self.verdict(a, {SESSION: session(103, completed=True)})[0], "ok")
        self.assertEqual(self.verdict(a, {SESSION: session(103)}), ("bad", "locked", "not_completed"))
        self.assertEqual(self.verdict(a, {SESSION: session(99, completed=True)})[2], "other_champion")
        self.assertEqual(self.verdict(a, {})[0], "moot")

    def test_hover_spells_skin_runes(self):
        self.assertEqual(self.verdict({"type": "hover", "actionId": 7, "championId": 103},
                                      {SESSION: session(103)})[0], "ok")
        self.assertEqual(self.verdict({"type": "spells", "spell1": 4, "spell2": 7}, {SESSION: session()})[0], "bad")
        self.assertEqual(self.verdict({"type": "skin", "skinId": 103001}, {SESSION: session(skin=103001)})[0], "ok")
        self.assertEqual(self.verdict({"type": "rune_page", "pageId": 5}, {outcome.CURRENT_PAGE: {"id": 6}})[0], "bad")

    def test_search_start_reports_penalty_codes(self):
        st = {outcome.PHASE: "Lobby",
              outcome.SEARCH_STATE: {"searchState": "Invalid", "errors": [{"errorType": "QUEUE_DODGER"}]}}
        self.assertEqual(self.verdict({"type": "search_start"}, st), ("bad", "searching", "Invalid/QUEUE_DODGER"))
        self.assertEqual(self.verdict({"type": "search_start"}, {outcome.PHASE: "Matchmaking"})[0], "ok")

    def test_invite(self):
        lobby = {"localMember": {"summonerId": 1}, "members": [{"summonerId": 1}]}
        a = {"type": "invite", "summonerId": 5}
        self.assertEqual(self.verdict(a, {LOBBY: lobby, outcome.INVITATIONS: []}), ("bad", "invited", "no_invitation"))
        self.assertEqual(self.verdict(a, {LOBBY: lobby, outcome.INVITATIONS: [
            {"toSummonerId": 5, "state": "Pending"}]})[0], "ok")
        self.assertEqual(self.verdict(a, {LOBBY: lobby, outcome.INVITATIONS: [
            {"toSummonerId": 5, "state": "Error"}]})[0], "bad")

    def test_switch_team_uses_state_before(self):
        a = {"type": "custom_switch_team"}
        before = outcome.snapshot(a, getter({LOBBY: custom_lobby(100)}))
        self.assertEqual(before, {"team": 100})
        self.assertEqual(self.verdict(a, {LOBBY: custom_lobby(200)}, before)[0], "ok")
        self.assertEqual(self.verdict(a, {LOBBY: custom_lobby(100)}, before), ("bad", "other_team", "same_team"))

    def test_member_actions(self):
        lobby = {"localMember": {"summonerId": 1, "isLeader": True},
                 "members": [{"summonerId": 1}, {"summonerId": 2, "allowedInviteOthers": False}]}
        self.assertEqual(self.verdict({"type": "member_kick", "summonerId": 2}, {LOBBY: lobby})[0], "bad")
        self.assertEqual(self.verdict({"type": "member_invite", "summonerId": 2, "op": "grant"}, {LOBBY: lobby}),
                         ("bad", "can_invite", "unchanged"))
        self.assertEqual(self.verdict({"type": "member_promote", "summonerId": 2}, {LOBBY: lobby})[0], "bad")

    def test_unchecked_commands(self):
        self.assertIsNone(self.verdict({"type": "send_message"}, {}))
        self.assertIsNone(self.verdict({"type": "invite_answer", "op": "decline"}, {}))


class ImmediateTimer:
    """Runs the callback at once (no waiting in tests)."""

    def __init__(self, delay, fn, args=()):
        self.fn, self.args, self.daemon = fn, args, False

    def start(self):
        self.fn(*self.args)


class CheckerTest(unittest.TestCase):
    def test_reports_only_after_two_bad_looks(self):
        reports, looks = [], []
        state = {RC: {"state": "InProgress", "playerResponse": "None"}}

        def get(path):
            looks.append(path)
            return state.get(path)

        c = outcome.Checker(get, lambda *a: reports.append(a), timer=ImmediateTimer)
        c.schedule({"type": "accept"})
        self.assertEqual(len(looks), 2)
        self.assertEqual(reports, [("accept", "accepted", "None", 5500)])

    def test_second_look_ok_no_report(self):
        reports = []
        answers = iter(["None", "Accepted"])
        c = outcome.Checker(lambda p: {"state": "InProgress", "playerResponse": next(answers)},
                            lambda *a: reports.append(a), timer=ImmediateTimer)
        c.schedule({"type": "accept"})
        self.assertEqual(reports, [])

    def test_client_error_is_silent(self):
        def get(path):
            raise server.LCUOffline()

        reports = []
        outcome.Checker(get, lambda *a: reports.append(a), timer=ImmediateTimer).schedule({"type": "accept"})
        self.assertEqual(reports, [])

    def test_first_look_at_the_first_relevant_event(self):
        reports, waits = [], []
        done = threading.Event()

        def wait_event(prefixes, timeout):
            waits.append((prefixes, timeout))
            return True  # the client reported a change at once

        c = outcome.Checker(lambda p: {"state": "InProgress", "playerResponse": "None"},
                            lambda *a: (reports.append(a), done.set()), timer=ImmediateTimer, wait_event=wait_event)
        c.schedule({"type": "accept"})
        self.assertTrue(done.wait(2))
        self.assertEqual(waits, [(("/lol-matchmaking/",), outcome.FIRST_DELAY)])
        self.assertEqual(reports[0][:3], ("accept", "accepted", "None"))
        self.assertLess(reports[0][3], 5500, "the report says how long it really waited")

    def test_unchecked_type_is_not_scheduled(self):
        timer = mock.Mock()
        outcome.Checker(lambda p: None, lambda *a: None, timer=timer).schedule({"type": "send_message"})
        timer.assert_not_called()


class ServerWiringTest(unittest.TestCase):
    def test_report_has_codes_only(self):
        with mock.patch.object(server.telemetry, "event") as ev, mock.patch.object(server.telemetry, "count"), \
                mock.patch.object(server.telemetry, "trail"):
            server._report_unexpected("lock", "locked", "not_completed", 5500)
        kind, name, msg = ev.call_args[0]
        self.assertEqual((kind, name, msg), ("action", "lock", "200 UNEXPECTED_RESULT"))
        self.assertEqual(ev.call_args[1]["context"], {"action": "lock", "status": 200, "code": "UNEXPECTED_RESULT",
                                                      "expected": "locked", "observed": "not_completed",
                                                      "after_ms": 5500})

    def test_no_checks_when_error_reports_off(self):
        with mock.patch.object(server.telemetry, "state", return_value=None):
            self.assertFalse(server._outcome_wanted())


if __name__ == "__main__":
    unittest.main()
