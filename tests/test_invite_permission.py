"""Lobby invite: no permission is refused before the client is asked; an "Error" invitation is a failure."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("KUMANDA_DATA_DIR", tempfile.mkdtemp())

import server  # noqa: E402

INVITE = ("POST", "/lol-lobby/v2/lobby/invitations", [{"toSummonerId": 42}])


class FakeLCU:
    def __init__(self, local_member, reply=(200, None)):
        self.lobby = None if local_member is None else {"localMember": local_member}
        self.reply = reply
        self.calls = []

    def get(self, path, *a, **k):
        return self.lobby if path == "/lol-lobby/v2/lobby" else None

    def request(self, method, path, body=None, *a, **k):
        self.calls.append((method, path, body))
        return self.reply


def invitation(state, to=42):
    return [{"toSummonerId": to, "state": state, "invitationId": "x"}]


class InvitePermissionTest(unittest.TestCase):
    def run_action(self, fake):
        with mock.patch.object(server, "lcu", fake):
            return server.do_action({"type": "invite", "summonerId": 42})

    def test_member_without_permission_is_refused(self):
        fake = FakeLCU({"isLeader": False, "allowedInviteOthers": False})
        st, d = self.run_action(fake)
        self.assertEqual((st, d["code"]), (403, "NO_INVITE_PERMISSION"))
        self.assertEqual(fake.calls, [])

    def test_leader_and_permitted_member_invite(self):
        for lm in ({"isLeader": True, "allowedInviteOthers": False}, {"isLeader": False, "allowedInviteOthers": True}):
            fake = FakeLCU(lm, (200, invitation("Pending")))
            self.assertEqual(self.run_action(fake)[0], 200)
            self.assertEqual(fake.calls, [INVITE])

    def test_error_state_is_a_failure(self):
        fake = FakeLCU({"isLeader": True}, (200, invitation("Error")))
        st, d = self.run_action(fake)
        self.assertEqual((st, d["code"]), (409, "INVITE_FAILED"))

    def test_other_invitations_in_the_reply_do_not_count(self):
        fake = FakeLCU({"isLeader": True}, (200, invitation("Error", to=7) + invitation("Pending")))
        self.assertEqual(self.run_action(fake)[0], 200)

    def test_unknown_lobby_shape_is_left_to_the_client(self):
        for lm in (None, {}):
            fake = FakeLCU(lm, (204, None))
            self.assertEqual(self.run_action(fake)[0], 204)
            self.assertEqual(fake.calls, [INVITE])

    def test_client_error_passes_through(self):
        fake = FakeLCU({"isLeader": True}, (400, {"message": "bad"}))
        self.assertEqual(self.run_action(fake)[0], 400)


if __name__ == "__main__":
    unittest.main()
