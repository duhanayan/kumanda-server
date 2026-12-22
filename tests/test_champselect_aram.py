"""ARAM champion select: bench ("Available champions"), choice of 2-3 champions and reroll.

The fixture comes from recorded real ARAM sessions (queue 450); names and ids were scrubbed:
  0: start of select - everyone's pick action runs at the same time, bench empty
  1: select in progress - 4 champions on the bench
  2: finalization - my champion locked (429), 8 champions on the bench
"""
import copy
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server  # noqa: E402

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
OWNED_PATH = "/lol-champions/v1/owned-champions-minimal"
SUBSET_PATH = "/lol-lobby-team-builder/champ-select/v1/subset-champion-list"


def sessions():
    with open(os.path.join(FIXTURES, "champselect_aram.json"), encoding="utf-8") as f:
        return json.load(f)


def forget_owned():
    server._qp_owned.update(at=0.0, ids=[])


def run_state(sess, subset=(22, 51, 103), owned=None):
    calls = []
    forget_owned()

    def get(path, timeout=5):
        calls.append(path)
        if path == OWNED_PATH:
            return owned
        if path.endswith("/session"):
            return sess
        if path == SUBSET_PATH:
            return list(subset)
        return [1, 2, 3]

    with mock.patch.object(server.lcu, "get", side_effect=get), \
            mock.patch.object(server, "record_snapshot"), \
            mock.patch.object(server, "mode_features", return_value={}), \
            mock.patch.object(server, "queue_label", return_value=("ARAM", None, None)):
        return server.champ_select_state(), calls


class BenchTest(unittest.TestCase):
    def test_empty_bench_at_start(self):
        st, _ = run_state(sessions()[0])
        self.assertEqual(st["bench"], [])

    def test_bench_from_recorded_session(self):
        st, _ = run_state(sessions()[1])
        self.assertEqual([b["championId"] for b in st["bench"]], [72, 254, 14, 142])
        self.assertTrue(all(b["isPriority"] is False for b in st["bench"]))

    def test_priority_and_invalid_entries(self):
        s = copy.deepcopy(sessions()[2])
        s["benchChampions"] = [{"championId": 72, "isPriority": True}, {"championId": 0}, {"championId": 41}]
        st, _ = run_state(s)
        self.assertEqual(st["bench"], [{"championId": 72, "isPriority": True, "owned": True},
                                       {"championId": 41, "isPriority": False, "owned": True}])

    def test_champions_the_player_cannot_play_are_marked(self):
        self.addCleanup(forget_owned)
        owned = [{"id": 72, "ownership": {"owned": True}},
                 {"id": 254, "freeToPlay": True, "ownership": {"owned": False}},
                 {"id": 14, "ownership": {"owned": False, "rental": {"rented": True}}},
                 {"id": 1, "ownership": {"owned": True}}]
        st, _ = run_state(sessions()[1], owned=owned)
        self.assertEqual({b["championId"]: b["owned"] for b in st["bench"]},
                         {72: True, 254: True, 14: True, 142: False})

    def test_no_bench_outside_aram(self):
        s = copy.deepcopy(sessions()[1])
        s["benchEnabled"] = False
        st, _ = run_state(s)
        self.assertIsNone(st["bench"])


class SubsetTest(unittest.TestCase):
    def test_subset_while_choosing(self):
        st, calls = run_state(sessions()[0])
        self.assertEqual(st["myAction"]["type"], "pick")
        self.assertEqual(st["subset"], [22, 51, 103])
        self.assertIn(SUBSET_PATH, calls)

    def test_no_subset_after_lock(self):
        st, calls = run_state(sessions()[2])
        self.assertIsNone(st["myAction"])
        self.assertIsNone(st["subset"])
        self.assertNotIn(SUBSET_PATH, calls)

    def test_no_subset_when_mode_has_none(self):
        s = copy.deepcopy(sessions()[0])
        s["allowSubsetChampionPicks"] = False
        st, calls = run_state(s)
        self.assertIsNone(st["subset"])
        self.assertNotIn(SUBSET_PATH, calls)

    def test_empty_or_error_subset_is_none(self):
        st, _ = run_state(sessions()[0], subset=())
        self.assertIsNone(st["subset"])
        st, _ = run_state(sessions()[0], subset=(0, -1))
        self.assertIsNone(st["subset"])


class RerollStateTest(unittest.TestCase):
    def test_recorded_zero(self):
        st, _ = run_state(sessions()[0])
        self.assertEqual(st["rerollsRemaining"], 0)

    def test_remaining_only_when_allowed(self):
        s = copy.deepcopy(sessions()[0])
        s["rerollsRemaining"] = 2
        st, _ = run_state(s)
        self.assertEqual(st["rerollsRemaining"], 2)
        s["allowRerolling"] = False
        st, _ = run_state(s)
        self.assertEqual(st["rerollsRemaining"], 0)


class ActionTest(unittest.TestCase):
    def act(self, action, sess, owned=None):
        self.addCleanup(forget_owned)
        forget_owned()
        with mock.patch.object(server.lcu, "get", side_effect=lambda p, timeout=5: owned if p == OWNED_PATH else sess), \
                mock.patch.object(server.lcu, "request", return_value=(204, None)) as req:
            return server.do_action(action), req

    def test_bench_swap(self):
        res, req = self.act({"type": "bench_swap", "championId": 254}, sessions()[2])
        self.assertEqual(res, (204, None))
        req.assert_called_once_with("POST", "/lol-champ-select/v1/session/bench/swap/254")

    def test_bench_swap_rejects_champion_not_on_bench(self):
        (status, body), req = self.act({"type": "bench_swap", "championId": 999}, sessions()[2])
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "BENCH_CHAMPION_UNAVAILABLE")
        req.assert_not_called()

    def test_bench_swap_rejects_champion_not_owned(self):
        (status, body), req = self.act({"type": "bench_swap", "championId": 254}, sessions()[2],
                                       owned=[{"id": 1, "ownership": {"owned": True}}])
        self.assertEqual((status, body["code"], body["params"]), (409, "CHAMPION_NOT_OWNED", {"championId": 254}))
        req.assert_not_called()

    def test_bench_swap_rejects_without_bench(self):
        s = copy.deepcopy(sessions()[2])
        s["benchEnabled"] = False
        (status, _), req = self.act({"type": "bench_swap", "championId": 254}, s)
        self.assertEqual(status, 409)
        req.assert_not_called()

    def test_reroll(self):
        s = copy.deepcopy(sessions()[0])
        s["rerollsRemaining"] = 1
        res, req = self.act({"type": "reroll"}, s)
        self.assertEqual(res, (204, None))
        req.assert_called_once_with("POST", "/lol-champ-select/v1/session/my-selection/reroll")

    def test_reroll_rejected_without_rerolls(self):
        (status, body), req = self.act({"type": "reroll"}, sessions()[0])
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "REROLL_NOT_ALLOWED")
        req.assert_not_called()

    def test_choose_from_subset_uses_lock(self):
        res, req = self.act({"type": "lock", "actionId": 7, "championId": 22}, sessions()[0])
        self.assertEqual(res, (204, None))
        req.assert_called_once_with("PATCH", "/lol-champ-select/v1/session/actions/7",
                                    {"championId": 22, "completed": True})


if __name__ == "__main__":
    unittest.main()
