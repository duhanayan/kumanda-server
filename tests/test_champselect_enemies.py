"""Champion select: enemy names, bot detection and the type of the running action (currentActionType)."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server  # noqa: E402

# Player shapes taken from recorded real sessions (custom game, queue 3100).
HUMAN = {"cellId": 0, "team": 1, "summonerId": 103026900, "puuid": "2fb1799c", "gameName": "Oyuncu",
         "nameVisibilityType": "VISIBLE", "isHumanoid": False, "assignedPosition": "utility"}
ALLY_BOT = {"cellId": 1, "team": 1, "summonerId": 0, "puuid": "ebca729b", "gameName": "",
            "nameVisibilityType": "VISIBLE", "isHumanoid": True, "assignedPosition": "bottom", "championId": 236}
HIDDEN_ENEMY = {"cellId": 5, "team": 2, "summonerId": 0, "puuid": "", "gameName": "",
                "nameVisibilityType": "HIDDEN", "isHumanoid": False}


def run_state(sess):
    def get(path):
        return sess if path.endswith("/session") else []

    with mock.patch.object(server.lcu, "get", side_effect=get), \
            mock.patch.object(server, "record_snapshot"), \
            mock.patch.object(server, "fallback_allowed", return_value=[1, 2]), \
            mock.patch.object(server, "mode_features", return_value={}), \
            mock.patch.object(server, "queue_label", return_value=("", None, None)):
        return server.champ_select_state()


def session(actions=(), phase="BAN_PICK", their=None, mine=None):
    return {
        "localPlayerCellId": 0, "queueId": 3100, "gameId": 1,
        "timer": {"phase": phase},
        "actions": [list(actions)],
        "myTeam": mine if mine is not None else [HUMAN, ALLY_BOT],
        "theirTeam": their if their is not None else [],
    }


class IsBotTest(unittest.TestCase):
    def test_recorded_bot_shape(self):
        self.assertTrue(server.is_bot(ALLY_BOT))

    def test_humans_are_not_bots(self):
        self.assertFalse(server.is_bot(HUMAN))
        # No guessing about a player with a hidden name.
        self.assertFalse(server.is_bot(HIDDEN_ENEMY))

    def test_visible_slot_without_account_is_bot(self):
        self.assertTrue(server.is_bot({"nameVisibilityType": "VISIBLE", "summonerId": 0, "gameName": ""}))


class EnemyNamesTest(unittest.TestCase):
    def test_enemy_name_and_bot_fields(self):
        their = [
            HIDDEN_ENEMY,
            {"cellId": 6, "team": 2, "summonerId": 42, "gameName": "Rakip", "nameVisibilityType": "VISIBLE"},
            {"cellId": 7, "team": 2, "summonerId": 0, "gameName": "", "nameVisibilityType": "VISIBLE", "isHumanoid": True},
            # Not shown even if the client sends a hidden name.
            {"cellId": 8, "team": 2, "summonerId": 7, "gameName": "Gizli", "nameVisibilityType": "HIDDEN"},
        ]
        st = run_state(session(their=their))
        self.assertEqual([(p["name"], p["bot"]) for p in st["theirTeam"]],
                         [("", False), ("Rakip", False), ("", True), ("", False)])

    def test_teammate_bot_flag(self):
        st = run_state(session())
        self.assertEqual([p["bot"] for p in st["myTeam"]], [False, True])


class CurrentActionTypeTest(unittest.TestCase):
    def test_ban_in_progress(self):
        acts = [{"id": 1, "actorCellId": 6, "type": "ban", "isInProgress": True, "completed": False}]
        st = run_state(session(acts))
        self.assertEqual(st["currentActionType"], "ban")
        self.assertIsNone(st["myAction"])

    def test_my_pick_in_progress(self):
        acts = [
            {"id": 1, "actorCellId": 6, "type": "ban", "isInProgress": False, "completed": True, "championId": 3},
            {"id": 2, "actorCellId": 0, "type": "pick", "isInProgress": True, "completed": False},
        ]
        st = run_state(session(acts))
        self.assertEqual(st["currentActionType"], "pick")
        self.assertEqual(st["myAction"]["type"], "pick")

    def test_completed_actions_are_ignored(self):
        acts = [{"id": 1, "actorCellId": 6, "type": "ban", "isInProgress": True, "completed": True}]
        self.assertIsNone(run_state(session(acts))["currentActionType"])

    def test_planning_has_no_current_action(self):
        acts = [{"id": 1, "actorCellId": 0, "type": "pick", "isInProgress": True, "completed": False}]
        st = run_state(session(acts, phase="PLANNING"))
        self.assertIsNone(st["currentActionType"])
        self.assertTrue(st["myAction"]["intent"])


class QuitChampSelectTest(unittest.TestCase):
    def test_can_quit_follows_client_button(self):
        self.assertTrue(run_state({**session(), "showQuitButton": True})["canQuit"])
        self.assertFalse(run_state(session())["canQuit"])

    def test_quit_allowed_in_custom_game(self):
        with mock.patch.object(server.lcu, "get", return_value={"showQuitButton": True}), \
                mock.patch.object(server.lcu, "request", return_value=(204, None)) as req:
            self.assertEqual(server.do_action({"type": "quit_champselect"}), (204, None))
        req.assert_called_once_with("POST", "/lol-lobby/v1/lobby/custom/cancel-champ-select")

    def test_quit_rejected_in_matchmade_game(self):
        with mock.patch.object(server.lcu, "get", return_value={"showQuitButton": False}), \
                mock.patch.object(server.lcu, "request") as req:
            status, body = server.do_action({"type": "quit_champselect"})
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "QUIT_NOT_ALLOWED")
        req.assert_not_called()


if __name__ == "__main__":
    unittest.main()
