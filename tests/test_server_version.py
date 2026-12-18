"""Profile > App > Version: the server version in /api/state."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import kumanda_desktop  # noqa: E402
import server  # noqa: E402


class ServerVersionTest(unittest.TestCase):
    def test_matches_desktop_version(self):
        self.assertEqual(server.server_version(), kumanda_desktop.__version__)
        self.assertRegex(server.server_version(), r"^\d+\.\d+\.\d+")


if __name__ == "__main__":
    unittest.main()
