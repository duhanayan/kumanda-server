import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server  # noqa: E402


def session(types, game_id=1):
    return {"gameId": game_id, "queueId": 420, "actions": [[{"type": t} for t in types]]}


class ModeFeaturesTest(unittest.TestCase):
    def setUp(self):
        server._mode_features.update(key=None, value=None)

    def run_with(self, mode, spells, sess):
        with mock.patch.object(server, "current_map", return_value=(mode, 11)), \
                mock.patch.object(server, "spells_for_mode", return_value=spells):
            return server.mode_features(sess)

    def test_ranked_draft_has_everything(self):
        f = self.run_with("CLASSIC", [{"id": 4}], session(["ban", "pick"]))
        self.assertEqual(f, {"hasBans": True, "hasRunes": True, "hasSpells": True})

    def test_blind_or_aram_has_no_bans(self):
        f = self.run_with("ARAM", [{"id": 4}], session(["pick"]))
        self.assertFalse(f["hasBans"])
        self.assertTrue(f["hasRunes"])

    def test_arena_has_no_runes_or_spells(self):
        f = self.run_with("CHERRY", [{"id": 4}], session(["pick"], game_id=2))
        self.assertEqual(f, {"hasBans": False, "hasRunes": False, "hasSpells": False})

    def test_mode_read_once_per_session(self):
        with mock.patch.object(server, "current_map", return_value=("CLASSIC", 11)) as cm, \
                mock.patch.object(server, "spells_for_mode", return_value=[{"id": 4}]):
            server.mode_features(session(["pick"], game_id=7))
            server.mode_features(session(["pick"], game_id=7))
        self.assertEqual(cm.call_count, 1)


if __name__ == "__main__":
    unittest.main()
