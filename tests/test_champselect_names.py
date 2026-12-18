import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server  # noqa: E402


class VisibleNameTest(unittest.TestCase):
    def test_ranked_unhidden_names_are_shown(self):
        # In ranked the client sends "UNHIDDEN" for players with visible names (these used to be dropped).
        self.assertEqual(server.visible_name({"nameVisibilityType": "UNHIDDEN", "gameName": "Arkadaş"}), "Arkadaş")

    def test_hidden_names_stay_hidden(self):
        self.assertEqual(server.visible_name({"nameVisibilityType": "HIDDEN", "gameName": ""}), "")
        # A hidden name is not shown even if the client sends it by mistake.
        self.assertEqual(server.visible_name({"nameVisibilityType": "HIDDEN", "gameName": "Gizli"}), "")

    def test_normal_and_custom_games(self):
        self.assertEqual(server.visible_name({"nameVisibilityType": "VISIBLE", "gameName": "Oyuncu"}), "Oyuncu")
        self.assertEqual(server.visible_name({"gameName": "Oyuncu"}), "Oyuncu")
        self.assertEqual(server.visible_name({}), "")


if __name__ == "__main__":
    unittest.main()
