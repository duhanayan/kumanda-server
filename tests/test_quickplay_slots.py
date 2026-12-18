"""Swiftplay slots: /api/state lobby.slots and the set_slot command (fake LCU only)."""
import json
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
        server._qp_owned.update(at=0.0, ids=[])  # the cache must not leak into other tests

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
        self.assertEqual(second, slot("TOP"))  # an untouched slot stays as is

    def test_same_role_swaps_roles(self):
        self.use([slot("MIDDLE", 103, 14, 4), slot("JUNGLE", 64, 11, 4)])
        _, _, puts = self.put({"index": 0, "position": "JUNGLE"})
        first, second = puts[0]
        self.assertEqual((first["positionPreference"], second["positionPreference"]), ("JUNGLE", "MIDDLE"))
        self.assertIn(11, (first["spell1"], first["spell2"]))       # the one moving to jungle gets Smite
        self.assertNotIn(11, (second["spell1"], second["spell2"]))  # the one leaving jungle drops Smite
        self.assertEqual(second["perks"], PERKS)  # a moved slot's runes are refreshed too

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

    def test_rune_page_and_spells(self):
        lcu = self.use([slot("MIDDLE", 103, 14, 4), slot("TOP")])
        lcu.routes["/lol-perks/v1/pages"] = [{"id": 7, "selectedPerkIds": [8010, 9111], "primaryStyleId": 8000, "subStyleId": 8100}]
        status, _, puts = self.put({"index": 0, "runes": 7, "spells": [4, 12]})
        self.assertEqual(status, 204)
        first = puts[0][0]
        self.assertEqual(json.loads(first["perks"]), {"perkIds": [8010, 9111], "perkStyle": 8000, "perkSubStyle": 8100})
        self.assertEqual((first["spell1"], first["spell2"], first["championId"]), (4, 12, 103))

    def test_runes_object(self):
        self.use([slot("MIDDLE", 103, 14, 4), slot("TOP")])
        status, _, puts = self.put({"index": 0, "runes": {"perkIds": [8112, 8139], "primaryStyleId": 8100, "subStyleId": 8000}})
        self.assertEqual(status, 204)
        self.assertEqual(json.loads(puts[0][0]["perks"]), {"perkIds": [8112, 8139], "perkStyle": 8100, "perkSubStyle": 8000})
        for bad in [{}, {"perkIds": [], "primaryStyleId": 1, "subStyleId": 2}, {"perkIds": [1], "primaryStyleId": 1},
                    {"perkIds": ["1"], "primaryStyleId": 1, "subStyleId": 2}]:
            with self.subTest(bad=bad):
                status, body = server.set_quickplay_slot({"index": 0, "runes": bad})
                self.assertEqual((status, body["code"]), (400, "INVALID_RUNES"))

    def test_recommendations_for_given_champion(self):
        lcu = self.use([slot("MIDDLE"), slot("TOP")])
        lcu.routes["/lol-perks/v1/recommended-pages/champion/103/position/MIDDLE/map/11"] = [
            {"primaryPerkStyleId": 8100, "secondaryPerkStyleId": 8000, "perks": [{"id": 8112}], "summonerSpellIds": [4, 14]}]
        recs = server.runes_state(103, "MIDDLE")["recommended"]
        self.assertEqual([(r["perkIds"], r["spells"]) for r in recs], [([8112], [4, 14])])
        self.assertEqual(server.runes_state()["recommended"], [], "no recommendation without champion select")

    def test_recommended_runes_and_missing_page(self):
        self.use([slot("MIDDLE", 103, 14, 4), slot("TOP")])
        status, _, puts = self.put({"index": 0, "runes": "recommended"})
        self.assertEqual((status, puts[0][0]["perks"]), (204, PERKS))
        server.lcu.calls.clear()
        status, body = server.set_quickplay_slot({"index": 0, "runes": 99})
        self.assertEqual((status, body["code"]), (404, "RUNE_PAGE_NOT_FOUND"))
        self.assertFalse([c for c in server.lcu.calls if c[0] == "PUT"])

    def test_spells_only_keeps_runes(self):
        own = '{"perkIds":[1],"perkStyle":8000,"perkSubStyle":8100}'
        self.use([{**slot("MIDDLE", 103, 14, 4), "perks": own}, slot("TOP")])
        status, _, puts = self.put({"index": 0, "spells": [4, 21]})
        self.assertEqual((status, puts[0][0]["perks"], puts[0][0]["spell2"]), (204, own, 21))

    def test_bad_args(self):
        self.use([slot("MIDDLE"), slot("TOP")])
        for a, code in [({"index": True, "position": "TOP"}, "INVALID_SLOT"), ({"index": -1, "position": "TOP"}, "INVALID_SLOT"),
                        ({"index": "0", "position": "TOP"}, "INVALID_SLOT"), ({"index": 0}, "BAD_REQUEST"),
                        ({"index": 0, "position": "middle"}, "INVALID_POSITION"),
                        ({"index": 0, "championId": True}, "INVALID_CHAMPION"),
                        ({"index": 0, "championId": "103"}, "INVALID_CHAMPION"),
                        ({"index": 0, "runes": "7"}, "INVALID_RUNES"), ({"index": 0, "runes": True}, "INVALID_RUNES"),
                        ({"index": 0, "spells": [4]}, "INVALID_SPELLS"), ({"index": 0, "spells": [4, 4]}, "INVALID_SPELLS"),
                        ({"index": 0, "spells": [4, True]}, "INVALID_SPELLS")]:
            with self.subTest(a=a):
                status, body = server.set_quickplay_slot(a)
                self.assertEqual((status, body["code"]), (400, code))
        self.assertEqual(server.lcu.calls, [])


class StateTest(SlotBase):
    def test_quickplay_lobby_has_slots_and_champions(self):
        lcu = self.use([slot("MIDDLE", 103, 14, 4), slot("TOP")])
        lb = lobby(queue_id=480, showPositionSelector=False, showQuickPlaySlotSelection=True, gameMode="SWIFTPLAY")
        lb["localMember"]["playerSlots"] = [slot("MIDDLE", 103, 14, 4), slot("TOP")]
        lb["scarcePositions"] = ["UTILITY", "JUNGLE", "bogus"]
        lcu.routes["/lol-lobby/v2/lobby"] = lb
        st = server.build_state()["lobby"]
        self.assertTrue(st["quickPlay"])
        self.assertEqual(st["scarcePositions"], ["UTILITY", "JUNGLE"])
        rune = {"keystone": "", "keystoneIcon": "", "secondaryIcon": ""}
        self.assertEqual(st["slots"], [{"position": "MIDDLE", "championId": 103, "skinId": 103000, "spell1": 14, "spell2": 4, **rune},
                                       {"position": "TOP", "championId": 0, "skinId": 0, "spell1": 0, "spell2": 0, **rune}])
        self.assertEqual(st["slotChampions"], [1, 22, 64, 103])

    def test_slot_rune_icons(self):
        lcu = self.use([slot("MIDDLE", 103, 14, 4), slot("TOP")])
        lcu.routes["/lol-game-data/assets/v1/perks.json"] = [{"id": 8112, "name": "Electrocute", "iconPath": "/e.png"}]
        lcu.routes["/lol-game-data/assets/v1/perkstyles.json"] = {"styles": [{"id": 8300, "name": "Inspiration", "iconPath": "/i.png"}]}
        server._cache.pop("perks", None)
        self.assertEqual(server.quickplay_rune(PERKS), {"keystone": "Electrocute", "keystoneIcon": "/e.png", "secondaryIcon": "/i.png"})
        for bad in ["", "x", "[]", '{"perkIds": "nope"}']:
            with self.subTest(bad=bad):
                self.assertEqual(server.quickplay_rune(bad), {"keystone": "", "keystoneIcon": "", "secondaryIcon": ""})

    def test_normal_lobby_has_no_slots(self):
        self.use([slot("MIDDLE"), slot("TOP")])
        st = server.build_state()["lobby"]
        self.assertFalse(st["quickPlay"])
        self.assertNotIn("slots", st)


if __name__ == "__main__":
    unittest.main()
