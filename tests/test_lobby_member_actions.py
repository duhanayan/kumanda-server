"""Lobby leader: kick a member, give leadership, invite permission (mocked LCU)."""
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("KUMANDA_DATA_DIR", tempfile.mkdtemp())

import server  # noqa: E402

ME, FRIEND, OTHER = 111, 222, 333


class FakeLCU:
    def __init__(self, lobby):
        self.lobby = lobby
        self.calls = []
        self.status = 204

    def get(self, path, *a, **k):
        return self.lobby if path == "/lol-lobby/v2/lobby" else None

    def request(self, method, path, body=None, *a, **k):
        self.calls.append((method, path, body))
        return self.status, None


def lobby(leader=True, custom=False):
    me = {"summonerId": ME, "puuid": "p-me", "isLeader": leader}
    friend = {"summonerId": FRIEND, "puuid": "p-friend", "isLeader": not leader, "allowedInviteOthers": False}
    bot = {"summonerId": 0, "isBot": True, "botChampionId": 1}
    if custom:
        return {"localMember": me, "members": [],
                "gameConfig": {"isCustom": True, "customTeam100": [me, bot], "customTeam200": [friend]}}
    return {"localMember": me, "members": [me, friend], "gameConfig": {}}


class MemberActionTest(unittest.TestCase):
    def run_action(self, fake, a):
        with mock.patch.object(server, "lcu", fake):
            return server.do_action(a)

    def test_leader_kicks_promotes_and_toggles_invite(self):
        for custom in (False, True):
            fake = FakeLCU(lobby(custom=custom))
            for a, path in (({"type": "member_kick"}, "kick"), ({"type": "member_promote"}, "promote"),
                            ({"type": "member_invite", "op": "grant"}, "grant-invite"),
                            ({"type": "member_invite", "op": "revoke"}, "revoke-invite")):
                st, _ = self.run_action(fake, {**a, "summonerId": FRIEND})
                self.assertEqual(st, 204)
                self.assertEqual(fake.calls[-1], ("POST", f"/lol-lobby/v2/lobby/members/{FRIEND}/{path}", None))

    def test_not_leader(self):
        fake = FakeLCU(lobby(leader=False))
        st, d = self.run_action(fake, {"type": "member_kick", "summonerId": FRIEND})
        self.assertEqual((st, d["code"]), (403, "NOT_LEADER"))
        self.assertEqual(fake.calls, [])

    def test_member_must_be_someone_else_in_lobby(self):
        fake = FakeLCU(lobby())
        for sid in (ME, OTHER, 0):
            st, d = self.run_action(fake, {"type": "member_promote", "summonerId": sid})
            self.assertEqual((st, d["code"]), (404, "MEMBER_NOT_FOUND"), sid)
        self.assertEqual(fake.calls, [])

    def test_no_lobby_and_bad_op(self):
        st, d = self.run_action(FakeLCU(None), {"type": "member_kick", "summonerId": FRIEND})
        self.assertEqual((st, d["code"]), (409, "NOT_IN_LOBBY"))
        st, d = self.run_action(FakeLCU(lobby()), {"type": "member_invite", "op": "toggle", "summonerId": FRIEND})
        self.assertEqual((st, d["code"]), (400, "INVALID_OP"))
        with self.assertRaises((KeyError, ValueError, TypeError)):
            self.run_action(FakeLCU(lobby()), {"type": "member_kick"})

    def test_lcu_error_passes_through(self):
        fake = FakeLCU(lobby())
        fake.status = 500
        self.assertEqual(self.run_action(fake, {"type": "member_kick", "summonerId": FRIEND})[0], 500)

    # Names come from the LCU; without a running client (CI) the lookup would raise LCUOffline.
    @mock.patch.object(server, "member_name", lambda m: m.get("summonerName") or "Player")
    def test_lobby_state_fields(self):
        lb = lobby()
        members = server.lobby_members(lb, {}, False)
        friend = next(m for m in members if m["summonerId"] == FRIEND)
        me = next(m for m in members if m["summonerId"] == ME)
        self.assertEqual((me["canInvite"], friend["canInvite"]), (True, False))
        lb["members"][1]["allowedInviteOthers"] = True
        self.assertTrue(server.lobby_members(lb, {}, False)[1]["canInvite"])


class EndpointTest(unittest.TestCase):
    """Through POST /api/action: access code and bad body."""

    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        server._phone.update(ip=None, seen=0.0, name=None, web=False)
        server._kicked.clear()

    def call(self, body, key=True):
        headers = {"Content-Type": "application/json"}
        if key:
            headers["X-Key"] = server.ACCESS_KEY
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/action", data=json.dumps(body).encode(),
                                     method="POST", headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read())

    def test_endpoint(self):
        fake = FakeLCU(lobby())
        with mock.patch.object(server, "lcu", fake):
            self.assertEqual(self.call({"type": "member_kick", "summonerId": FRIEND}, key=False)[0], 401)
            self.assertEqual(fake.calls, [])
            st, d = self.call({"type": "member_kick", "summonerId": FRIEND})
            self.assertEqual((st, d["ok"]), (200, True))
            self.assertEqual(fake.calls[-1][1], f"/lol-lobby/v2/lobby/members/{FRIEND}/kick")
            st, d = self.call({"type": "member_kick"})
            self.assertEqual((st, d["code"]), (400, "BAD_REQUEST"))
            fake.lobby = lobby(leader=False)
            st, d = self.call({"type": "member_promote", "summonerId": FRIEND})
            self.assertEqual((st, d["ok"], d["status"], d["code"]), (200, False, 403, "NOT_LEADER"))


if __name__ == "__main__":
    unittest.main()
