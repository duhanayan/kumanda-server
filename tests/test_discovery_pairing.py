"""Local network discovery: approved pairing requests and endpoints that need no code."""
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.request
from urllib.error import HTTPError

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("KUMANDA_DATA_DIR", tempfile.mkdtemp())

import kumanda_discovery as discovery  # noqa: E402
import server  # noqa: E402


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class PairRequestsTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.reqs = discovery.PairRequests(clock=self.clock)

    def test_key_only_after_approval_and_only_once(self):
        rid, code = self.reqs.create("Duhan'ın iPhone'u", "192.168.1.5")
        self.assertEqual(code, "", "no comparison code")
        self.assertEqual(self.reqs.status(rid, "192.168.1.5", lambda: "KEY"), {"status": "pending"})
        self.assertEqual(self.reqs.pending()[0]["device"], "Duhan'ın iPhone'u")
        self.assertTrue(self.reqs.decide(rid, True))
        self.assertEqual(self.reqs.status(rid, "192.168.1.5", lambda: "KEY"), {"status": "approved", "key": "KEY"})
        self.assertEqual(self.reqs.status(rid, "192.168.1.5", lambda: "KEY"), {"status": "expired"})

    def test_other_ip_cannot_collect_key(self):
        rid, _ = self.reqs.create("Telefon", "192.168.1.5")
        self.reqs.decide(rid, True)
        self.assertEqual(self.reqs.status(rid, "192.168.1.9", lambda: "KEY"), {"status": "expired"})

    def test_denied(self):
        rid, _ = self.reqs.create("Telefon", "1.1.1.1")
        self.reqs.decide(rid, False)
        self.assertEqual(self.reqs.status(rid, "1.1.1.1", lambda: "KEY"), {"status": "denied"})

    def test_expires(self):
        rid, _ = self.reqs.create("Telefon", "1.1.1.1")
        self.clock.now += discovery.PAIR_REQUEST_TTL + 1
        self.assertEqual(self.reqs.pending(), [])
        self.assertFalse(self.reqs.decide(rid, True))

    def test_limits_and_same_ip_replaces(self):
        first, _ = self.reqs.create("A", "10.0.0.1")
        self.reqs.create("A again", "10.0.0.1")
        self.assertEqual([r["device"] for r in self.reqs.pending()], ["A again"])
        self.assertEqual(self.reqs.status(first, "10.0.0.1", lambda: "K"), {"status": "expired"})
        for i in range(2, discovery.MAX_PENDING + 1):
            self.assertIsNotNone(self.reqs.create("X", f"10.0.0.{i}"))
        self.assertIsNone(self.reqs.create("Y", "10.0.0.99"))

    def test_device_name_cleaned(self):
        rid, _ = self.reqs.create("  çok\n\tuzun " + "x" * 100, "1.1.1.1")
        name = self.reqs.pending()[0]["device"]
        self.assertTrue(name.startswith("çok uzun x"))
        self.assertLessEqual(len(name), discovery.DEVICE_NAME_MAX)
        self.reqs.create("", "1.1.1.2")
        self.assertEqual(self.reqs.pending()[1]["device"], "Telefon")


class EndpointsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import socket

        with socket.socket() as sock:  # a free port so the real app's 8765 is left alone
            sock.bind(("127.0.0.1", 0))
            free = sock.getsockname()[1]
        cls.old_port = server.PORT
        # Without background loops: they would live for the whole test process and call other tests' fake clients
        cls.httpd = server.make_server(port=free, host="127.0.0.1", background=False)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        server.PORT = cls.old_port

    def call(self, method, path, body=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, method=method,
                                     headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def test_no_background_loops_leak_into_other_tests(self):
        names = {t.name for t in threading.enumerate()}
        self.assertFalse(names & {"autopilot", "analysis", "keep-awake", "log-summary"}, names)

    def test_push_ui_hidden_for_regular_users(self):
        from unittest import mock

        with mock.patch.object(server.PUSH.config, "is_set", return_value=False), mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("KUMANDA_DEV", None)
            self.assertFalse(server.push_ui_visible())
            os.environ["KUMANDA_DEV"] = "1"
            self.assertTrue(server.push_ui_visible())
        with mock.patch.object(server.PUSH.config, "is_set", return_value=True):
            self.assertTrue(server.push_ui_visible())

    def test_hello_has_no_secret(self):
        status, body = self.call("GET", "/api/hello")
        self.assertEqual(status, 200)
        self.assertEqual(body["app"], "kumanda")
        self.assertNotIn(server.ACCESS_KEY, json.dumps(body))

    def test_hello_summoner_and_icon(self):
        from unittest import mock

        class FakeLCU:
            def get(self, path, timeout=5):
                return {"gameName": "Duhan", "tagLine": "EUW", "profileIconId": 29}

            def request(self, method, path, body=None, raw=False, timeout=5):
                return (200, b"JPEG") if path.endswith("/profile-icons/29.jpg") else (404, b"")

        with mock.patch.object(server, "lcu", FakeLCU()):
            server._cache["icons"].clear()
            self.assertEqual(self.call("GET", "/api/hello")[1]["summoner"], {"name": "Duhan", "tag": "EUW", "icon": 29})
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/hello/icon", timeout=5) as r:
                self.assertEqual(r.read(), b"JPEG")
        server._cache["icons"].clear()

    def test_hello_icon_when_the_client_closes_before_the_image_is_read(self):
        from unittest import mock

        class ClosingLCU:
            def get(self, path, timeout=5):
                return {"gameName": "Duhan", "tagLine": "EUW", "profileIconId": 29}

            def request(self, method, path, body=None, raw=False, timeout=5):
                raise server.LCUOffline()

        with mock.patch.object(server, "lcu", ClosingLCU()), mock.patch.object(server, "log_handler_error") as logged:
            server._cache["icons"].clear()
            status, body = self.call("GET", "/api/hello/icon")
        self.assertEqual((status, body.get("code")), (404, "ASSET_NOT_FOUND"))
        logged.assert_not_called()

    def test_no_connected_phone_pairs_at_once(self):
        server.disconnect_phone()
        server._kicked.clear()
        status, body = self.call("POST", "/api/pair-request", {"device": "Test iPhone"})
        self.assertEqual((status, body["approved"], body["code"]), (201, True, ""))
        self.assertEqual(self.call("GET", "/api/desktop/info", headers={"X-Kumanda-Desktop": "1"})[1]["pairRequests"], [])
        self.assertEqual(self.call("GET", f"/api/pair-request?id={body['id']}")[1],
                         {"status": "approved", "key": server.ACCESS_KEY})

    def test_connected_phone_needs_desktop_approval(self):
        from unittest import mock

        server.disconnect_phone()
        server._kicked.clear()
        with mock.patch.object(server, "lan_hosts", return_value=[]):
            self.assertIsNone(server.claim_phone("192.168.1.50", "Eski telefon"))
        status, body = self.call("POST", "/api/pair-request", {"device": "Test iPhone"})
        self.assertEqual(status, 201)
        self.assertNotIn("approved", body)
        rid = body["id"]
        self.assertEqual(self.call("GET", f"/api/pair-request?id={rid}")[1], {"status": "pending"})
        # No decision without the desktop header
        status, _ = self.call("POST", "/api/desktop/pair-decide", {"id": rid, "allow": True})
        self.assertEqual(status, 403)
        desk = {"X-Kumanda-Desktop": "1"}
        status, info = self.call("POST", "/api/desktop/pair-decide", {"id": rid, "allow": True}, desk)
        self.assertEqual(status, 200)
        self.assertEqual(info["pairRequests"], [])
        self.assertEqual(self.call("GET", f"/api/pair-request?id={rid}")[1],
                         {"status": "approved", "key": server.ACCESS_KEY})
        server.disconnect_phone()
        server._kicked.clear()


class BackgroundLoopsTest(unittest.TestCase):
    """make_server starts the background loops in the app, not with background=False."""

    def started_targets(self, **kwargs):
        from unittest import mock
        import socket

        with socket.socket() as sock:  # a free port so the real app's 8765 is left alone
            sock.bind(("127.0.0.1", 0))
            free = sock.getsockname()[1]
        old_port = server.PORT
        try:
            with mock.patch.object(server, "_autopilot_started", False), \
                    mock.patch.object(server.difflog, "install") as install, \
                    mock.patch.object(server.threading, "Thread") as thread:
                server.make_server(port=free, host="127.0.0.1", **kwargs).server_close()
        finally:
            server.PORT = old_port
        return [c.kwargs.get("target") for c in thread.call_args_list], install.called

    def test_app_starts_loops_and_log(self):
        targets, log = self.started_targets()
        self.assertIn(server.autopilot_loop, targets)
        self.assertIn(server.analysis_loop, targets)
        self.assertIn(server.KEEP_AWAKE.run, targets)
        self.assertTrue(log)

    def test_background_false_starts_nothing(self):
        self.assertEqual(self.started_targets(background=False), ([], False))


if __name__ == "__main__":
    unittest.main()
