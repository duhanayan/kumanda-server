"""Swiftplay slots: /api/state lobby.slots and the set_slot command (fake LCU only)."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("KUMANDA_DATA_DIR", tempfile.mkdtemp())

import server  # noqa: E402
from test_server_combos import FakeLCU, base_routes, lobby  # noqa: E402

SLOTS = server.QP_SLOTS_PATH
PERKS = '{"perkIds":[8112,8139,8140,8106,8345,8347,5005,5008,5001],"perkStyle":8100,"perkSubStyle":8300}'


def slot(pos, cid=0, s1=0, s2=0):
    return {"championId": cid, "skinId": cid * 1000, "positionPreference": pos, "perks": "", "spell1": s1, "spell2": s2}


class SlotBase(unittest.TestCase):
    def setUp(self):
        self.saved = server.lcu
        server._qp_owned.update(at=0.0, ids=[])

    def tearDown(self):
        server.lcu = self.saved
        server._qp_owned.update(at=0.0, ids=[])  # önbellek başka testlere taşmasın

    def use(self, slots, owned=(1, 22, 103, 64)):
        r = base_routes("Lobby")
        r[SLOTS] = slots
        r["/lol-champions/v1/owned-champions-minimal"] = [{"id": i, "ownership": {"owned": True}} for i in owned] + [
            {"id": 99, "ownership": {"owned": False}}]
        for cid in (1, 22, 103, 64):
            for pos in server.QP_ROLES:
                r[f"/lol-perks/v1/quick-play-selections/champion/{cid}/position/{pos}"] = PERKS
        server.lcu = FakeLCU(r)
        return server.lcu

    def put(self, a):
        status, body = server.set_quickplay_slot(a)
        return status, body, [b for m, p, b in server.lcu.calls if (m, p) == ("PUT", SLOTS)]


class SetSlotTest(SlotBase):
    def test_pick_champion_sets_skin_runes_and_role_spells(self):
        self.use([slot("MIDDLE"), slot("TOP")])
        status, _, puts = self.put({"index": 0, "championId": 103})
        self.assertEqual(status, 204)
        first, second = puts[0]
        self.assertEqual((first["championId"], first["skinId"], first["positionPreference"]), (103, 103000, "MIDDLE"))
        self.assertEqual(first["perks"], PERKS)
        self.assertEqual((first["spell1"], first["spell2"]), server.QP_SPELLS["MIDDLE"])
        self.assertEqual(second, slot("TOP"))  # dokunulmayan slot aynen kalır

    def test_same_role_swaps_roles(self):
        self.use([slot("MIDDLE", 103, 14, 4), slot("JUNGLE", 64, 11, 4)])
        _, _, puts = self.put({"index": 0, "position": "JUNGLE"})
        first, second = puts[0]
        self.assertEqual((first["positionPreference"], second["positionPreference"]), ("JUNGLE", "MIDDLE"))
        self.assertIn(11, (first["spell1"], first["spell2"]))       # ormana geçen Çarp alır
        self.assertNotIn(11, (second["spell1"], second["spell2"]))  # ormandan çıkan Çarp'ı bırakır
        self.assertEqual(second["perks"], PERKS)  # yeri değişen slotun rünleri de yenilenir

    def test_keeps_custom_spells_when_valid(self):
        self.use([slot("MIDDLE", 103, 4, 21), slot("TOP")])
        _, _, puts = self.put({"index": 0, "position": "BOTTOM"})
        self.assertEqual((puts[0][0]["spell1"], puts[0][0]["spell2"]), (4, 21))

    def test_champion_in_other_slot_or_not_owned_is_rejected(self):
        self.use([slot("MIDDLE", 103), slot("TOP")])
        self.assertEqual(self.put({"index": 1, "championId": 103})[1]["code"], "SLOT_CHAMPION_TAKEN")
        self.assertEqual(self.put({"index": 1, "championId": 99})[1]["code"], "CHAMPION_NOT_OWNED")
        self.assertEqual(server.lcu.calls, [])

    def test_empty_or_broken_client_slots(self):
        for raw in (None, [], [None, "x"], [{"positionPreference": None, "championId": "a"}]):
            with self.subTest(raw=raw):
                self.use(raw)
                status, _, puts = self.put({"index": 1, "position": "TOP", "championId": 1})
                self.assertEqual(status, 204)
                self.assertEqual(len(puts[0]), 2)
                self.assertEqual((puts[0][1]["positionPreference"], puts[0][1]["championId"]), ("TOP", 1))
                self.assertEqual(puts[0][0]["positionPreference"], "UNSELECTED")

    def test_bad_args(self):
        self.use([slot("MIDDLE"), slot("TOP")])
        for a, code in [({"index": True, "position": "TOP"}, "INVALID_SLOT"), ({"index": -1, "position": "TOP"}, "INVALID_SLOT"),
                        ({"index": "0", "position": "TOP"}, "INVALID_SLOT"), ({"index": 0}, "BAD_REQUEST"),
                        ({"index": 0, "position": "middle"}, "INVALID_POSITION"),
                        ({"index": 0, "championId": True}, "INVALID_CHAMPION"),
                        ({"index": 0, "championId": "103"}, "INVALID_CHAMPION")]:
            with self.subTest(a=a):
                status, body = server.set_quickplay_slot(a)
                self.assertEqual((status, body["code"]), (400, code))
        self.assertEqual(server.lcu.calls, [])


class StateTest(SlotBase):
    def test_quickplay_lobby_has_slots_and_champions(self):
        lcu = self.use([slot("MIDDLE", 103, 14, 4), slot("TOP")])
        lb = lobby(queue_id=480, showPositionSelector=False, showQuickPlaySlotSelection=True, gameMode="SWIFTPLAY")
        lb["localMember"]["playerSlots"] = [slot("MIDDLE", 103, 14, 4), slot("TOP")]
        lcu.routes["/lol-lobby/v2/lobby"] = lb
        st = server.build_state()["lobby"]
        self.assertTrue(st["quickPlay"])
        self.assertEqual(st["slots"], [{"position": "MIDDLE", "championId": 103, "skinId": 103000, "spell1": 14, "spell2": 4},
                                       {"position": "TOP", "championId": 0, "skinId": 0, "spell1": 0, "spell2": 0}])
        self.assertEqual(st["slotChampions"], [1, 22, 64, 103])

    def test_normal_lobby_has_no_slots(self):
        self.use([slot("MIDDLE"), slot("TOP")])
        st = server.build_state()["lobby"]
        self.assertFalse(st["quickPlay"])
        self.assertNotIn("slots", st)


if __name__ == "__main__":
    unittest.main()
