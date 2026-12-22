"""Phone app ↔ desktop version compatibility: minAppVersion and the immediate update the phone requests."""
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
import urllib.request
from unittest import mock
from urllib.error import HTTPError

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("KUMANDA_DATA_DIR", tempfile.mkdtemp())

import kumanda_update as ku  # noqa: E402
import server  # noqa: E402


class FakeUpdater:
    def __init__(self, started=True, state="checking", version=None):
        self.calls = 0
        self.started, self.state, self.version = started, state, version

    def request_check(self):
        self.calls += 1
        return self.started

    def status(self):
        return {"state": self.state, "version": self.version}


class MinAppVersionTest(unittest.TestCase):
    def test_current_apps_are_not_locked_out(self):
        # The released app is 1.7.0: the minimum version must not exclude it (raising it is deliberate and manual).
        self.assertLessEqual(ku.parse_version(server.MIN_APP_VERSION), (1, 7, 0))
        self.assertIsNotNone(ku.parse_version(server.MIN_APP_VERSION))

    def test_hello_exposes_versions_without_key(self):
        with mock.patch.object(server, "hello_summoner", return_value=None):
            body = server.hello()
        self.assertEqual(body["minAppVersion"], server.MIN_APP_VERSION)
        self.assertEqual(body["version"], server.server_version())


class TestComputerTest(unittest.TestCase):
    def test_reported_only_while_the_file_exists(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "test-computer")
            with mock.patch.object(server, "TEST_COMPUTER_FILE", path), \
                    mock.patch.object(server, "build_state", side_effect=lambda: {"connected": False}):
                self.assertNotIn("testComputer", server.phone_state())
                open(path, "w").close()
                self.assertIs(server.phone_state()["testComputer"], True)


class EndpointTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with socket.socket() as sock:  # a free port so the real app's 8765 is left alone
            sock.bind(("127.0.0.1", 0))
            free = sock.getsockname()[1]
        cls.old_port = server.PORT
        cls.httpd = server.make_server(port=free, host="127.0.0.1", background=False)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        server.PORT = cls.old_port

    def setUp(self):
        server.disconnect_phone()
        server._kicked.clear()
        self.old_updater = server.updater

    def tearDown(self):
        server.updater = self.old_updater
        server.disconnect_phone()

    def call(self, method, path, body=None, key=True):
        data = json.dumps(body).encode() if body is not None else (b"" if method == "POST" else None)
        headers = {"Content-Type": "application/json"}
        if key:
            headers["X-Key"] = server.ACCESS_KEY
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def test_state_carries_versions_and_update_state(self):
        server.updater = FakeUpdater(state="idle")
        with mock.patch.object(server, "build_state", return_value={"connected": False}):
            status, body = self.call("GET", "/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(body["minAppVersion"], server.MIN_APP_VERSION)
        self.assertEqual(body["serverVersion"], server.server_version())
        self.assertEqual(body["desktopUpdate"], {"state": "idle", "version": None})

    def test_state_says_unsupported_without_updater(self):
        server.updater = None
        with mock.patch.object(server, "build_state", return_value={"connected": False}):
            self.assertEqual(self.call("GET", "/api/state")[1]["desktopUpdate"]["state"], "unsupported")

    def test_update_check_needs_key(self):
        server.updater = FakeUpdater()
        status, body = self.call("POST", "/api/update/check", key=False)
        self.assertEqual((status, body.get("code")), (401, "BAD_KEY"))
        self.assertEqual(server.updater.calls, 0)

    def test_update_check_follows_one_phone_rule(self):
        server.updater = FakeUpdater()
        # In the test the request comes from 127.0.0.1 (this computer is not a phone): fake another connected phone.
        with mock.patch.object(server, "claim_phone", return_value="Başka telefon"):
            status, body = self.call("POST", "/api/update/check")
        self.assertEqual((status, body.get("code")), (409, "PHONE_BUSY"))
        self.assertEqual(server.updater.calls, 0)

    def test_update_check_starts_check(self):
        server.updater = FakeUpdater(started=True, state="checking")
        status, body = self.call("POST", "/api/update/check")
        self.assertEqual(status, 200)
        self.assertEqual(body, {"ok": True, "started": True, "state": "checking", "version": None})
        self.assertEqual(server.updater.calls, 1)

    def test_update_check_ignores_body(self):
        # The phone cannot set the URL or version: everything in the body is ignored.
        server.updater = FakeUpdater(started=False, state="idle")
        status, body = self.call("POST", "/api/update/check",
                                 {"url": "https://evil.example/Kumanda.zip", "version": "9.9.9", "sha256": "00" * 32})
        self.assertEqual(status, 200)
        self.assertEqual((body["state"], body["version"]), ("idle", None))
        self.assertNotIn("evil", json.dumps(body))

    def test_update_check_without_updater(self):
        server.updater = None
        status, body = self.call("POST", "/api/update/check")
        self.assertEqual((status, body["started"], body["state"]), (200, False, "unsupported"))


class RequestCheckTest(unittest.TestCase):
    """kumanda_update.Updater.request_check: rate limit, install despite the phone."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.checks = 0

    def tearDown(self):
        self.tmp.cleanup()

    def updater(self, **kw):
        u = ku.Updater("1.6.4", self.tmp.name, platform="win32", executable="C:/x/Kumanda.exe",
                       opener=None, log=lambda *_: None, **kw)

        def fake_check():
            self.checks += 1
            u.state = "idle"
            u.requested = False
            return u.state
        u.check = fake_check
        return u

    def run_sync(self, u):
        """Run request_check's thread without waiting."""
        with mock.patch.object(ku.threading, "Thread") as thread:
            started = u.request_check(now=self.now)
            for call in thread.call_args_list:
                call.kwargs["target"]()
        return started

    def test_rate_limited(self):
        u = self.updater()
        self.now = 1000.0
        self.assertTrue(self.run_sync(u))
        self.assertEqual(self.checks, 1)
        self.now = 1000.0 + ku.REQUEST_COOLDOWN - 1
        self.assertFalse(self.run_sync(u))
        self.assertEqual(self.checks, 1, "too soon: no second GitHub request")
        self.now = 1000.0 + ku.REQUEST_COOLDOWN + 1
        self.assertTrue(self.run_sync(u))
        self.assertEqual(self.checks, 2)

    def test_reports_checking_at_once(self):
        u = self.updater()
        with mock.patch.object(ku.threading, "Thread"):
            self.assertTrue(u.request_check(now=5.0))
        self.assertEqual(u.status()["state"], "checking")

    def test_running_check_is_not_doubled(self):
        u = self.updater()
        u.state = "downloading"
        self.now = 0.0
        self.assertFalse(self.run_sync(u))
        self.assertEqual(self.checks, 0)
        self.assertTrue(u.requested)

    def test_ready_update_installs_despite_connected_phone(self):
        quits = []
        u = self.updater(phase_and_phone=lambda: ("ChampSelect", True), quit_app=lambda: quits.append(1))
        u.state, u.staged, u.version = "ready", os.path.join(self.tmp.name, "staged"), "1.7.0"
        u.target = lambda: os.path.join(self.tmp.name, "install")
        self.assertFalse(u.try_install(), "regular install still waits for the phone")
        with mock.patch.object(ku.subprocess, "Popen") as popen, \
                mock.patch.object(ku.subprocess, "CREATE_NEW_PROCESS_GROUP", 0, create=True), \
                mock.patch.object(ku.subprocess, "CREATE_NO_WINDOW", 0, create=True):
            self.now = 0.0
            self.assertTrue(self.run_sync(u))
        self.assertEqual(self.checks, 0, "already downloaded: no new GitHub request")
        self.assertEqual(u.state, "installing")
        self.assertEqual(quits, [1])
        popen.assert_called_once()

    def test_nothing_to_install_clears_request(self):
        u = ku.Updater("1.6.4", self.tmp.name, platform="win32", executable="C:/x/Kumanda.exe",
                       opener=lambda url: (_ for _ in ()).throw(OSError("offline")), log=lambda *_: None)
        u.requested = True
        self.assertEqual(u.check(), "error")
        self.assertFalse(u.requested, "a later regular update waits for the gate again")


if __name__ == "__main__":
    unittest.main()
