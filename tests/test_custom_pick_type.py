"""Pick type in custom games: chosen at creation; changing it in the lobby recreates the lobby and re-adds bots."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("KUMANDA_DATA_DIR", tempfile.mkdtemp())

import server  # noqa: E402


class FakeLCU:
    def __init__(self, lobby=None, fail=()):
        self.lobby = lobby
        self.calls = []
        self.fail = set(fail)

    def get(self, path, *a, **k):
        if path == "/lol-lobby/v2/lobby":
            return self.lobby
        return None

    def request(self, method, path, body=None, *a, **k):
        self.calls.append((method, path, body))
        if (method, path) in self.fail:
            return 400, {"message": "no"}
        return 200, {}


def sr_lobby(pick="SimulPickStrategy", leader=True, bots=()):
    return {"localMember": {"isLeader": leader},
            "gameConfig": {"isCustom": True, "gameMode": "CLASSIC", "mapId": 11, "pickType": pick,
                           "customTeam100": [{"isBot": False}] + list(bots), "customTeam200": []}}


class PickTypeTest(unittest.TestCase):
    def run_action(self, fake, a):
        with mock.patch.object(server, "lcu", fake):
            return server.do_action(a)

    def test_pick_type_names(self):
        self.assertEqual(server.pick_type_of({"pickType": "SimulPickStrategy"}), "blind")
        self.assertEqual(server.pick_type_of({"pickType": "DraftModeSinglePickStrategy"}), "draft")
        self.assertEqual(server.pick_type_of({"pickType": "AllRandomPickStrategy"}), "allRandom")
        self.assertEqual(server.pick_type_of({"pickType": "TournamentPickStrategy"}), "tournament")
        self.assertIsNone(server.pick_type_of({}))
        # customMutatorName or the gameTypeConfig id in the session
        self.assertEqual(server.pick_type_of({"pickType": "", "customMutatorName": "GAME_CFG_DRAFT_TOURNAMENT"}), "tournament")
        self.assertEqual(server.pick_type_of({"customMutatorName": "GAME_CFG_DRAFT_STD"}), "draft")
        self.assertEqual(server.pick_type_of({"customMutatorName": "GAME_CFG_PICK_BLIND"}), "blind")
        self.assertEqual(server.pick_type_of({"pickType": ""}, 4), "allRandom")
        self.assertEqual(server.pick_type_of({"pickType": ""}, 18), "draft")
        self.assertIsNone(server.pick_type_of({"pickType": ""}, 999))
        # Current client: the type comes from the queue (a Draft lobby the client created itself: 3110 +
        # customMutatorName "TeamBuilderDraftPickStrategy")
        for qid, pick in ((3100, "blind"), (3110, "draft"), (3120, "allRandom"), (3130, "tournament")):
            self.assertEqual(server.pick_type_of({"queueId": qid, "pickType": "", "customMutatorName": ""}), pick)
        self.assertEqual(server.pick_type_of({"queueId": 3110, "customMutatorName": "TeamBuilderDraftPickStrategy"}), "draft")

    def test_create_with_pick_type(self):
        # Each type is created with its own queue and that queue's gameTypeConfig id
        for pick, qid, mutator in (("blind", 3100, 19), ("draft", 3110, 18), ("allRandom", 3120, 21),
                                   ("tournament", 3130, 6), (None, 3100, 19)):
            with self.subTest(pick=pick):
                fake = FakeLCU()
                a = {"type": "create_custom", "preset": "sr"}
                if pick:
                    a["pickType"] = pick
                self.assertEqual(self.run_action(fake, a)[0], 200)
                body = fake.calls[0][2]
                self.assertEqual(body["queueId"], qid)
                self.assertEqual(body["customGameLobby"]["configuration"]["mutators"], {"id": mutator})
        fake = FakeLCU()
        self.run_action(fake, {"type": "create_custom", "preset": "aram"})
        self.assertEqual(fake.calls[0][2]["queueId"], 3200)
        self.assertEqual(fake.calls[0][2]["customGameLobby"]["configuration"]["mutators"], {"id": 19})
        self.run_action(fake, {"type": "create_custom", "preset": "practice"})
        self.assertEqual(fake.calls[1][2]["queueId"], 3140)
        status, body = self.run_action(fake, {"type": "create_custom", "preset": "aram", "pickType": "draft"})
        self.assertEqual((status, body["code"]), (400, "UNKNOWN_PICK_TYPE"))

    def test_change_recreates_lobby_and_readds_bots(self):
        bot = {"isBot": True, "botChampionId": 22, "botDifficulty": "RSBEGINNER", "botPosition": "BOTTOM"}
        fake = FakeLCU(sr_lobby(bots=[bot]))
        status, body = self.run_action(fake, {"type": "change_pick_type", "pickType": "tournament"})
        self.assertEqual((status, body), (200, {"botsMissing": 0}))
        self.assertEqual([c[:2] for c in fake.calls], [("DELETE", "/lol-lobby/v2/lobby"), ("POST", "/lol-lobby/v2/lobby"),
                                                       ("POST", "/lol-lobby/v1/lobby/custom/bots")])
        self.assertEqual(fake.calls[1][2]["queueId"], 3130)
        self.assertEqual(fake.calls[1][2]["customGameLobby"]["configuration"]["mutators"], {"id": 6})
        self.assertEqual(fake.calls[2][2], {"championId": 22, "botDifficulty": "RSBEGINNER", "teamId": "100",
                                            "position": "BOTTOM", "botUuid": ""})

    def test_change_reports_bots_that_could_not_be_added(self):
        fake = FakeLCU(sr_lobby(bots=[{"isBot": True, "botChampionId": 22}]),
                       fail={("POST", "/lol-lobby/v1/lobby/custom/bots")})
        self.assertEqual(self.run_action(fake, {"type": "change_pick_type", "pickType": "draft"}), (200, {"botsMissing": 1}))

    def test_change_detects_type_from_queue(self):
        # Draft lobby created by the client (3110): choosing Draft does nothing, Blind recreates the lobby with 3100
        lb = sr_lobby("")
        lb["gameConfig"]["queueId"] = 3110
        fake = FakeLCU(lb)
        self.assertEqual(self.run_action(fake, {"type": "change_pick_type", "pickType": "draft"})[0], 200)
        self.assertEqual(fake.calls, [])
        self.run_action(fake, {"type": "change_pick_type", "pickType": "blind"})
        self.assertEqual(fake.calls[1][2]["queueId"], 3100)

    def test_change_same_type_does_nothing(self):
        fake = FakeLCU(sr_lobby("DraftModeSinglePickStrategy"))
        self.assertEqual(self.run_action(fake, {"type": "change_pick_type", "pickType": "draft"})[0], 200)
        self.assertEqual(fake.calls, [])

    def test_change_refused_when_not_possible(self):
        self.assertEqual(self.run_action(FakeLCU(sr_lobby(leader=False)), {"type": "change_pick_type", "pickType": "draft"})[1]["code"],
                         "NOT_LEADER")
        self.assertEqual(self.run_action(FakeLCU({"gameConfig": {"isCustom": False}}),
                                         {"type": "change_pick_type", "pickType": "draft"})[1]["code"], "NOT_CUSTOM_LOBBY")
        aram = sr_lobby()
        aram["gameConfig"].update(gameMode="ARAM", mapId=12)
        self.assertEqual(self.run_action(FakeLCU(aram), {"type": "change_pick_type", "pickType": "draft"})[1]["code"],
                         "UNKNOWN_PICK_TYPE")

    def test_failed_create_restores_old_lobby(self):
        fake = FakeLCU(sr_lobby(), fail=set())
        calls = []

        def create(p, pick="blind"):
            calls.append(pick)
            return (400, {"code": "X"}) if pick == "draft" else (200, {})
        with mock.patch.object(server, "lcu", fake), mock.patch.object(server, "create_custom_lobby", side_effect=create):
            status, _ = server.do_action({"type": "change_pick_type", "pickType": "draft"})
        self.assertEqual(status, 400)
        self.assertEqual(calls, ["draft", "blind"])


if __name__ == "__main__":
    unittest.main()
