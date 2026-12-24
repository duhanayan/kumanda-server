"""An unexpected error in an endpoint gives 500 + error.log; the body is always read (no RST on Windows)."""

import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

import server


class HandlerErrorTest(unittest.TestCase):
    def setUp(self):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()

    def request(self, path, body=None, key=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method="POST" if data else "GET")
        req.add_header("X-Key", key if key is not None else server.ACCESS_KEY)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_unexpected_error_returns_500_and_writes_log(self):
        with mock.patch.object(server, "DATA_DIR", self.tmp.name), \
                mock.patch.object(server, "build_state", side_effect=RuntimeError("boom")):
            status, body = self.request("/api/state?k=secret")
        self.assertEqual(status, 500)
        self.assertEqual(body["code"], "INTERNAL")
        with open(os.path.join(self.tmp.name, "error.log"), encoding="utf-8") as f:
            log = f.read()
        self.assertIn("GET /api/state", log)
        self.assertIn("RuntimeError: boom", log)
        self.assertNotIn("secret", log)

    def test_action_error_after_body_read_returns_500(self):
        with mock.patch.object(server, "DATA_DIR", self.tmp.name), \
                mock.patch.object(server, "do_action", side_effect=RuntimeError("boom")):
            status, body = self.request("/api/action", {"type": "accept"})
        self.assertEqual(status, 500)
        self.assertEqual(body["code"], "INTERNAL")

    def test_internal_lookup_error_is_500_not_400(self):
        for exc in (KeyError("id"), TypeError("x"), ValueError("y")):
            with self.subTest(exc=type(exc).__name__), mock.patch.object(server, "DATA_DIR", self.tmp.name), \
                    mock.patch.object(server, "do_action", side_effect=exc):
                status, body = self.request("/api/action", {"type": "accept"})
                self.assertEqual((status, body["code"]), (500, "INTERNAL"))
        with open(os.path.join(self.tmp.name, "error.log"), encoding="utf-8") as f:
            self.assertIn("KeyError", f.read())

    def test_malformed_field_is_still_400(self):
        status, body = self.request("/api/action", {"type": "hover", "actionId": "x", "championId": 1})
        self.assertEqual((status, body["code"]), (400, "BAD_REQUEST"))
        status, body = self.request("/api/action", {"type": "lock", "championId": 1})
        self.assertEqual((status, body["code"]), (400, "BAD_REQUEST"))

    def test_action_receives_body(self):
        with mock.patch.object(server, "do_action", return_value=(200, {})) as act:
            status, body = self.request("/api/action", {"type": "accept"})
        self.assertEqual((status, body["ok"]), (200, True))
        act.assert_called_once_with({"type": "accept"})

    def test_too_large_body_has_its_own_code(self):
        with mock.patch.object(server.Handler, "MAX_BODY", 100):
            status, body = self.request("/api/action", {"type": "accept", "pad": "x" * 200})
        self.assertEqual((status, body["code"]), (413, "BODY_TOO_LARGE"))

    def test_too_large_body_is_read_before_the_reply(self):
        # Without reading it first, Windows resets the connection and the sender never sees the 413 (this made the
        # test above fail now and then on the Windows runners).
        seen = []
        real = server.Handler._discard_body
        with mock.patch.object(server.Handler, "MAX_BODY", 100), \
                mock.patch.object(server.Handler, "_discard_body", autospec=True,
                                  side_effect=lambda handler, length: (seen.append(length), real(handler, length))):
            for _ in range(5):
                status, body = self.request("/api/action", {"type": "accept", "pad": "x" * 5000})
                self.assertEqual((status, body["code"]), (413, "BODY_TOO_LARGE"))
        self.assertEqual(len(seen), 5)
        self.assertTrue(all(n > 5000 for n in seen))

    def test_a_refused_body_is_only_read_up_to_a_limit(self):
        handler = mock.Mock(DISCARD_LIMIT=1000, DISCARD_SECONDS=2.0)
        handler.rfile.read.side_effect = lambda n: b"x" * min(n, 300)
        server.Handler._discard_body(handler, 10 ** 9)
        asked = [c.args[0] for c in handler.rfile.read.call_args_list]
        self.assertEqual(sum(min(n, 300) for n in asked), 1200 - 200)  # 300 + 300 + 300 + the last 100
        self.assertEqual(asked[-1], 100)
        handler.connection.settimeout.assert_called_once_with(2.0)

    def test_a_refused_body_that_never_arrives_does_not_raise(self):
        handler = mock.Mock(DISCARD_LIMIT=1000, DISCARD_SECONDS=2.0)
        handler.rfile.read.side_effect = TimeoutError("timed out")
        server.Handler._discard_body(handler, 500)  # must return; the reply is still sent by the caller

    def test_past_match_analysis_only_in_dev_mode(self):
        with mock.patch.object(server, "analysis_state", return_value={"status": "idle"}) as state, \
                mock.patch.object(server, "dev_mode", return_value=False):
            self.assertEqual(self.request("/api/analysis?test=123")[0], 200)
            state.assert_called_once_with(None)
        with mock.patch.object(server, "analysis_state", return_value={"status": "idle"}) as state, \
                mock.patch.object(server, "dev_mode", return_value=True):
            self.request("/api/analysis?test=123")
            state.assert_called_once_with("123")

    def test_rejected_post_still_answers(self):
        status, body = self.request("/api/action", {"type": "accept", "pad": "x" * 2000}, key="wrong")
        self.assertEqual(status, 401)
        self.assertEqual(body["code"], "BAD_KEY")

    @staticmethod
    def settle(done, limit=0.3):
        """The handler wakes waiters after the reply is written: give its thread a moment to finish."""
        end = time.monotonic() + limit
        while time.monotonic() < end and not done():
            time.sleep(0.01)
        time.sleep(0.05)

    def test_posts_wake_only_the_topics_they_can_change(self):
        cases = [
            ("wrong key", "/api/action", {"type": "accept"}, "wrong", []),
            ("command", "/api/action", {"type": "accept"}, None, [("state", "desktop")]),
            ("chat message", "/api/action", {"type": "send_message", "conversationId": "c", "body": "hi"}, None,
             [("state", "desktop", "chat")]),
            ("unknown path", "/api/nothing", {"x": 1}, None, []),
        ]
        for name, path, body, key, want in cases:
            with self.subTest(name), mock.patch.object(server, "notify_change") as wake, \
                    mock.patch.object(server, "do_action", return_value=(200, {})):
                self.request(path, body, key=key)
                self.settle(lambda: len(wake.call_args_list) >= len(want))
                self.assertEqual([c.args for c in wake.call_args_list], want)

    def test_kicked_phone_wakes_nothing(self):
        server._kicked.add("127.0.0.2")
        try:
            with mock.patch.object(server, "notify_change") as wake, \
                    mock.patch.object(server, "phone_kicked", return_value=True):
                status, body = self.request("/api/action", {"type": "accept"})
                self.settle(lambda: False)
            self.assertEqual((status, body["code"]), (409, "PHONE_KICKED"))
            wake.assert_not_called()
        finally:
            server._kicked.discard("127.0.0.2")

    def test_kicked_phone_gets_no_images_or_push_updates(self):
        with mock.patch.object(server, "phone_kicked", return_value=True), \
                mock.patch.object(server, "asset", return_value=b"PNG"), \
                mock.patch.object(server, "champion_icon", return_value=b"PNG"):
            for path, body in (("/asset?p=/lol-game-data/assets/x.png", None), ("/icon/1", None),
                               ("/api/push/presence", {"token": "ab" * 32, "appState": "foreground"}),
                               ("/api/push/unregister", {"token": "ab" * 32})):
                with self.subTest(path=path):
                    status, body = self.request(path, body)
                    self.assertEqual((status, body["code"]), (409, "PHONE_KICKED"))

    def test_desktop_page_is_not_served_to_the_network_under_other_spellings(self):
        def get(path):
            try:
                with urllib.request.urlopen(self.base + path, timeout=5) as r:
                    return r.status
            except urllib.error.HTTPError as e:
                return e.code

        with mock.patch.object(server.Handler, "_from_local", lambda self: False):
            for path in ("/desktop.html", "/./desktop.html", "/i18n/../desktop.html", "/fonts/../desktop.js",
                         "//desktop.css"):
                with self.subTest(path=path):
                    self.assertEqual(get(path), 404)
            self.assertEqual(get("/style.css"), 200, "shared files stay public")
        self.assertEqual(get("/./desktop.html"), 200, "this computer still gets it")


class PairRequestWindowTest(unittest.TestCase):
    def tearDown(self):
        server.on_pair_request = None
        with server.PAIR_REQUESTS._lock:
            server.PAIR_REQUESTS._items.clear()

    def test_new_pair_request_shows_desktop_window(self):
        calls = []
        server.on_pair_request = lambda: calls.append(1)
        with mock.patch.object(server, "other_phone_connected", return_value=True):
            status, _ = server.pair_request_create({"device": "Pixel 8"}, "10.0.0.50")
        self.assertEqual(status, 201)
        self.assertEqual(calls, [1])
        # With no phone connected the request is approved at once; no window opens.
        calls.clear()
        with mock.patch.object(server, "other_phone_connected", return_value=False):
            self.assertEqual(server.pair_request_create({"device": "Pixel 8"}, "10.0.0.52")[0], 201)
        self.assertEqual(calls, [])

    def test_window_failure_does_not_break_request(self):
        server.on_pair_request = mock.Mock(side_effect=RuntimeError("no window"))
        with mock.patch.object(server, "other_phone_connected", return_value=True):
            status, _ = server.pair_request_create({"device": "Pixel 8"}, "10.0.0.51")
        self.assertEqual(status, 201)


if __name__ == "__main__":
    unittest.main()


class SpellsModeTest(HandlerErrorTest):
    """Auto mode asks for Rift spells (?mode=CLASSIC), even if another mode is selected in the client."""

    def test_mode_query_overrides_current_mode(self):
        with mock.patch.object(server, "current_map", return_value=("SWARM", 2)), \
                mock.patch.object(server, "spells_for_mode", side_effect=lambda m: [{"mode": m}]):
            self.assertEqual(self.request("/api/spells?mode=CLASSIC")[1], [{"mode": "CLASSIC"}])
            self.assertEqual(self.request("/api/spells")[1], [{"mode": "SWARM"}])
            self.assertEqual(self.request("/api/spells?mode=../x")[1], [{"mode": "SWARM"}])


class PickTypeResponseTest(HandlerErrorTest):
    def test_bots_missing_passed_through(self):
        with mock.patch.object(server, "do_action", return_value=(200, {"botsMissing": 2})):
            status, body = self.request("/api/action", {"type": "change_pick_type", "pickType": "draft"})
        self.assertEqual((status, body["ok"], body["botsMissing"]), (200, True, 2))
