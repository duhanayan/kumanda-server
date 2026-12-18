"""Developer extras stay off unless KUMANDA_DEV=1."""

import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server  # noqa: E402

SESSION = {"timer": {"phase": "BAN_PICK"}, "actions": [], "myTeam": [{"cellId": 1, "gameName": "Teammate"}],
           "theirTeam": []}


class SnapshotTest(unittest.TestCase):
    def record(self, env):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(server, "DEBUG_DIR", d), \
                mock.patch.dict(os.environ, env, clear=False):
            if "KUMANDA_DEV" not in env:
                os.environ.pop("KUMANDA_DEV", None)
            server._last_snapshot = None
            server.record_snapshot(SESSION, {"x": 1})
            return os.listdir(d)

    def test_no_champ_select_recording_in_regular_builds(self):
        self.assertEqual(self.record({}), [], "teammates' names must not be written to disk")

    def test_recording_with_dev_flag(self):
        self.assertEqual(self.record({"KUMANDA_DEV": "1"}), ["champselect.jsonl"])


if __name__ == "__main__":
    unittest.main()
