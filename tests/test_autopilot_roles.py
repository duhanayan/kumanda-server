"""Per-role auto mode: settings schema, migration of old settings and behavior in champ select (fake LCU)."""
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("KUMANDA_DATA_DIR", tempfile.mkdtemp())

import kumanda_autopilot as ap  # noqa: E402
import kumanda_push_events as push_events  # noqa: E402
import server  # noqa: E402


class ServerTime:
    """The `time` that server.py sees: only sleep changes, the rest is the real time module. server.time is the
    global time module, so mock.patch.object(server.time, "sleep") would affect every thread in the process."""

    def __init__(self, sleep):
        self.sleep = sleep

    def __getattr__(self, name):
        return getattr(time, name)


def roles(**kw):
    r = ap.empty_roles()
    r.update(kw)
    return r


class SchemaTest(unittest.TestCase):
    def test_defaults_have_every_role(self):
        d = ap.defaults()
        self.assertEqual(set(d["roles"]), set(ap.ROLES))
        self.assertFalse(d["enabled"])
        self.assertFalse(d["autoAccept"])  # standalone auto accept: not on by default on a fresh install

    def test_auto_accept_independent_from_version_3(self):
        roles = {"roles": ap.empty_roles()}
        self.assertTrue(ap.validate({"version": 3, "enabled": False, "autoAccept": True, **roles})["autoAccept"])
        self.assertTrue(ap.load({"version": 3, "enabled": False, "autoAccept": True, **roles})["autoAccept"])
        self.assertFalse(ap.validate({"version": 3, "enabled": True, "autoAccept": False, **roles})["autoAccept"])

    def test_older_settings_only_accept_with_auto_mode(self):
        """v2 on disk / from an old app: accept only ran while auto mode was on; keep it that way."""
        roles = {"roles": ap.empty_roles()}
        for raw, want in [({"version": 2, "enabled": False, "autoAccept": True}, False),
                          ({"version": 2, "enabled": True, "autoAccept": True}, True),
                          ({"enabled": False, "autoAccept": True}, False),  # an old app sends no version
                          ({"enabled": True}, True),
                          ({"version": "x", "enabled": False, "autoAccept": True}, False)]:
            with self.subTest(raw=raw):
                self.assertEqual(ap.load({**raw, **roles})["autoAccept"], want)
                self.assertEqual(ap.validate({**raw, **roles})["autoAccept"], want)
                self.assertEqual(ap.load(raw)["autoAccept"], want)  # v1 (no roles) migration
                self.assertEqual(ap.load({**raw, **roles})["version"], 3)

    def test_old_settings_keep_switches_but_roles_start_empty(self):
        old = {"enabled": True, "autoAccept": False, "picks": [103, 7], "bans": [238],
               "spells": [4, 14], "runes": "recommended"}
        s = ap.load(old)
        self.assertTrue(s["enabled"])
        self.assertFalse(s["autoAccept"])
        self.assertEqual(s["roles"], ap.empty_roles())

    def test_jungle_spells_need_smite(self):
        ok = ap.validate({"roles": {"JUNGLE": {"picks": [{"id": 64, "spells": [11, 4]}, {"id": 5, "spells": []}]}}})
        self.assertEqual(ok["roles"]["JUNGLE"]["picks"][0]["spells"], [11, 4])
        with self.assertRaises(ap.InvalidSettings) as e:
            ap.validate({"roles": {"JUNGLE": {"picks": [{"id": 64, "spells": [4, 14]}]}}})
        self.assertEqual(e.exception.code, "AUTOPILOT_JUNGLE_NEEDS_SMITE")
        # free on other roles; a bad jungle setting on disk drops its spells on load
        ap.validate({"roles": {"TOP": {"picks": [{"id": 64, "spells": [4, 14]}]}}})
        s = ap.load({"roles": {"JUNGLE": {"picks": [{"id": 64, "spells": [4, 14], "runes": "recommended"}]}}})
        self.assertEqual(s["roles"]["JUNGLE"]["picks"][0], {"id": 64, "spells": [], "runes": "recommended"})

    def test_load_never_raises_and_drops_bad_values(self):
        self.assertEqual(ap.load(None), ap.defaults())
        s = ap.load({"roles": {"MIDDLE": {"picks": [{"id": 103, "spells": [4], "runes": "x"}, {"id": 0}, "55"],
                                          "bans": [1, 2, 3, 4]}, "FILL": {"picks": [9]}}})
        self.assertEqual(s["roles"]["MIDDLE"]["picks"], [{"id": 103, "spells": [], "runes": "none"},
                                                         {"id": 55, "spells": [], "runes": "none"}])
        self.assertEqual(s["roles"]["MIDDLE"]["bans"], [1, 2, 3])
        self.assertNotIn("FILL", s["roles"])

    def test_validate_limits_and_errors(self):
        s = ap.validate({"enabled": True, "roles": {"TOP": {"picks": [1, 2, 3, 4], "bans": [5, 6, 7, 8]}}})
        self.assertEqual(len(s["roles"]["TOP"]["picks"]), 3)
        self.assertEqual(s["roles"]["TOP"]["bans"], [5, 6, 7])
        with self.assertRaises(ap.InvalidSettings) as e:
            ap.validate({"roles": {"TOP": {"picks": [{"id": 1, "spells": [4]}]}}})
        self.assertEqual(e.exception.code, "AUTOPILOT_NEED_TWO_SPELLS")
        with self.assertRaises(ap.InvalidSettings) as e:
            ap.validate({"roles": {"TOP": {"picks": [{"id": 1, "runes": "abc"}]}}})
        self.assertEqual(e.exception.code, "AUTOPILOT_INVALID_RUNES")
        with self.assertRaises(ap.InvalidSettings) as e:
            ap.validate({"picks": [1]})
        self.assertEqual(e.exception.code, "AUTOPILOT_OLD_APP")

    def test_lists_entry_and_first_picks(self):
        s = ap.validate({"roles": {"MIDDLE": {"picks": [{"id": 103, "spells": [4, 14], "runes": "77"}, 7],
                                              "bans": [238]},
                                   "TOP": {"picks": [86]}}})
        self.assertEqual(ap.lists_for(s, "middle")[1], [238])
        self.assertEqual(ap.lists_for(s, ""), ([], []))
        self.assertEqual(ap.lists_for(s, "FILL"), ([], []))
        self.assertEqual(ap.pick_entry(s, "MIDDLE", 103)["runes"], "77")
        self.assertIsNone(ap.pick_entry(s, "TOP", 103))
        self.assertEqual(ap.first_picks(s), {"TOP": 86, "MIDDLE": 103})


class PushHandlesTest(unittest.TestCase):
    def test_uses_assigned_role(self):
        s = ap.validate({"enabled": True, "roles": {"MIDDLE": {"picks": [103]}, "TOP": {"bans": [1]}}})
        self.assertTrue(push_events.autopilot_handles(push_events.PICK_TURN, s, "MIDDLE"))
        self.assertFalse(push_events.autopilot_handles(push_events.PICK_TURN, s, "TOP"))
        self.assertTrue(push_events.autopilot_handles(push_events.BAN_TURN, s, "TOP"))
        self.assertFalse(push_events.autopilot_handles(push_events.PICK_TURN, s, ""))

    def test_my_position(self):
        sess = {"localPlayerCellId": 2, "myTeam": [{"cellId": 1, "assignedPosition": "top"},
                                                  {"cellId": 2, "assignedPosition": "utility"}]}
        self.assertEqual(push_events.my_position(sess), "UTILITY")
        self.assertEqual(push_events.my_position({}), "")


class FakeLCU:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def get(self, path, timeout=5):
        return self.routes.get(path)

    def request(self, method, path, body=None, raw=False, timeout=5):
        self.calls.append((method, path, body))
        return 204, None


def cs_session(position, champion=0, pick_in_progress=True, ban=False):
    act = {"id": 7, "actorCellId": 1, "type": "ban" if ban else "pick", "isInProgress": pick_in_progress,
           "completed": False}
    return {"gameId": 42, "localPlayerCellId": 1, "timer": {"phase": "BAN_PICK"},
            "actions": [[act]] if pick_in_progress else [],
            "myTeam": [{"cellId": 1, "assignedPosition": position, "championId": champion}], "theirTeam": []}


class ChampSelectTest(unittest.TestCase):
    def setUp(self):
        self.saved = (server.lcu, dict(server._auto), dict(server._auto_done))
        server._auto.clear()
        server._auto.update(ap.validate({
            "enabled": True,
            "roles": {"MIDDLE": {"picks": [{"id": 103, "spells": [], "runes": "77"}, {"id": 7}], "bans": [238]},
                      "TOP": {"picks": [86], "bans": [122]}}}))
        server._auto_done.update(session=None)
        self.sleep = mock.patch.object(server, "time", ServerTime(lambda s: None))
        self.sleep.start()

    def tearDown(self):
        self.sleep.stop()
        server.lcu, auto, done = self.saved
        server._auto.clear()
        server._auto.update(auto)
        server._auto_done.clear()
        server._auto_done.update(done)

    def run_cs(self, session):
        server.lcu = FakeLCU({"/lol-champ-select/v1/session": session})  # read again right before locking
        server._auto_champ_select(session)
        return server.lcu.calls

    def test_picks_from_assigned_role(self):
        calls = self.run_cs(cs_session("middle"))
        self.assertIn(("PATCH", "/lol-champ-select/v1/session/actions/7", {"championId": 103, "completed": True}), calls)

    def test_bans_from_assigned_role(self):
        calls = self.run_cs(cs_session("top", ban=True))
        self.assertIn(("PATCH", "/lol-champ-select/v1/session/actions/7", {"championId": 122, "completed": True}), calls)

    def test_player_locked_on_the_pc_during_the_wait(self):
        session = cs_session("middle")
        done = {**session, "actions": [[{**session["actions"][0][0], "completed": True, "isInProgress": False}]]}
        server.lcu = FakeLCU({"/lol-champ-select/v1/session": done})
        server._auto_champ_select(session)
        self.assertEqual([c for c in server.lcu.calls if c[0] == "PATCH"], [], "no lock over the player's own pick")

    def test_no_role_no_pick(self):
        self.assertEqual(self.run_cs(cs_session("")), [])

    def test_locked_champion_gets_its_runes(self):
        calls = self.run_cs(cs_session("middle", champion=103, pick_in_progress=False))
        self.assertEqual(calls, [("PUT", "/lol-perks/v1/currentpage", 77)])

    def test_champion_not_in_list_is_left_alone(self):
        self.assertEqual(self.run_cs(cs_session("middle", champion=55, pick_in_progress=False)), [])


if __name__ == "__main__":
    unittest.main()
