import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server  # noqa: E402


class VisibleNameTest(unittest.TestCase):
    def test_ranked_unhidden_names_are_shown(self):
        # Dereceli maçta istemci adı açık oyuncular için "UNHIDDEN" gönderir (eskiden atılıyordu).
        self.assertEqual(server.visible_name({"nameVisibilityType": "UNHIDDEN", "gameName": "Arkadaş"}), "Arkadaş")

    def test_hidden_names_stay_hidden(self):
        self.assertEqual(server.visible_name({"nameVisibilityType": "HIDDEN", "gameName": ""}), "")
        # İstemci yanlışlıkla ad gönderse bile gizli ad gösterilmez.
        self.assertEqual(server.visible_name({"nameVisibilityType": "HIDDEN", "gameName": "Gizli"}), "")

    def test_normal_and_custom_games(self):
        self.assertEqual(server.visible_name({"nameVisibilityType": "VISIBLE", "gameName": "Oyuncu"}), "Oyuncu")
        self.assertEqual(server.visible_name({"gameName": "Oyuncu"}), "Oyuncu")
        self.assertEqual(server.visible_name({}), "")


if __name__ == "__main__":
    unittest.main()
