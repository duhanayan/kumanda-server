"""Mode list: each mode carries its map (mapId) and game mode; event modes in the "arena" group can be
told apart even when not on the Arena map."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("KUMANDA_DATA_DIR", tempfile.mkdtemp())

import server  # noqa: E402
from tests.test_tft import Base, q  # noqa: E402


def with_map(item, map_id):
    item["mapId"] = map_id
    return item


class QueueMapTest(Base):
    def test_items_carry_map_and_mode(self):
        self.routes(**{"/lol-game-queues/v1/queues": [
            with_map(q(1700, "CHERRY", "Arena"), 30),
            # Event mode: group is still "arena" but the map is Summoner's Rift
            with_map(q(2300, "BRAWL", "Arena 3x6"), 11),
            with_map(q(450, "ARAM", "ARAM"), 12),
            q(480, "SWIFTPLAY", "Swiftplay"),  # None without mapId
        ]})
        by_id = {i["id"]: i for i in server.queues()}
        self.assertEqual((by_id[1700]["groupCode"], by_id[1700]["mapId"], by_id[1700]["gameMode"]),
                         ("arena", 30, "CHERRY"))
        self.assertEqual((by_id[2300]["groupCode"], by_id[2300]["mapId"], by_id[2300]["gameMode"]),
                         ("arena", 11, "BRAWL"))
        self.assertEqual(by_id[450]["mapId"], 12)
        self.assertIsNone(by_id[480]["mapId"])


if __name__ == "__main__":
    unittest.main()
