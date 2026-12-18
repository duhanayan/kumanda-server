"""A chat opened on the phone is marked read in the client (client is mocked)."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("KUMANDA_DATA_DIR", tempfile.mkdtemp())

import server  # noqa: E402

CONV = "f-puuid@eu1.pvp.net"


class FakeLCU:
    def __init__(self, unread, active=None):
        self.unread = unread
        self.active = active
        self.writes = []

    def get(self, path, timeout=5):
        if path == "/lol-chat/v1/conversations":
            return [{"id": CONV, "type": "chat", "unreadMessageCount": self.unread}]
        if path == "/lol-chat/v1/conversations/active":
            return {"id": self.active} if self.active else None
        if path == "/lol-chat/v1/me":
            return {"pid": "me@eu1.pvp.net"}
        return []

    def request(self, method, path, body=None, raw=False, timeout=5):
        self.writes.append((method, path, body))
        if path == "/lol-chat/v1/conversations/active":
            if method == "PUT":
                self.active = body["id"]
                if body["id"] == CONV:
                    self.unread = 0
            else:
                self.active = None
        return 204, None


class MarkReadTest(unittest.TestCase):
    def run_with(self, fake):
        with mock.patch.object(server, "lcu", fake), mock.patch.object(server, "friends_state", lambda: []):
            server._cache.pop("chat_me", None)
            server.messages_state(CONV)
        return fake

    def test_unread_conversation_is_marked_read_and_released(self):
        fake = self.run_with(FakeLCU(unread=2))
        self.assertEqual(fake.unread, 0)
        self.assertIsNone(fake.active)
        self.assertEqual([w[0] for w in fake.writes], ["PUT", "DELETE"])

    def test_pc_active_conversation_is_restored(self):
        fake = self.run_with(FakeLCU(unread=1, active="other@eu1.pvp.net"))
        self.assertEqual(fake.unread, 0)
        self.assertEqual(fake.active, "other@eu1.pvp.net")

    def test_read_conversation_untouched(self):
        fake = self.run_with(FakeLCU(unread=0))
        self.assertEqual(fake.writes, [])


if __name__ == "__main__":
    unittest.main()
