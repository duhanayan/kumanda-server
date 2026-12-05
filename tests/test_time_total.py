import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server  # noqa: E402


class TimeTotalTest(unittest.TestCase):
    def test_total_in_seconds(self):
        self.assertEqual(server.time_total({"totalTimeInPhase": 30000, "adjustedTimeLeftInPhase": 12000}), 30)

    def test_infinite_or_missing_is_zero(self):
        self.assertEqual(server.time_total({"isInfinite": True, "totalTimeInPhase": 30000}), 0)
        self.assertEqual(server.time_total({}), 0)


if __name__ == "__main__":
    unittest.main()
