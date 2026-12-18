"""Launching the League client from the phone: path lookup, status and endpoint (process spawning is mocked)."""

import base64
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

import kumanda_launcher as launcher  # noqa: E402
import server  # noqa: E402

RC = r"D:\Games\Riot Client\RiotClientServices.exe"


def installs_json(data):
    f = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
    json.dump(data, f)
    f.close()
    return f.name


class FindTest(unittest.TestCase):
    def test_windows_installs_json_first(self):
        path = installs_json({"rc_default": r"E:\Old\RiotClientServices.exe", "rc_live": RC})
        with mock.patch.object(launcher, "WIN_INSTALLS_JSON", path):
            exe = launcher.find_riot_client("win32", exists=lambda p: True, registry=lambda: [])
        self.assertEqual(exe, RC)

    def test_windows_skips_missing_and_falls_back_to_registry_then_defaults(self):
        path = installs_json({"rc_live": r"X:\gone\RiotClientServices.exe"})
        reg = r"F:\Riot\Riot Client\RiotClientServices.exe"
        with mock.patch.object(launcher, "WIN_INSTALLS_JSON", path):
            self.assertEqual(launcher.find_riot_client("win32", exists=lambda p: p == reg, registry=lambda: [reg]), reg)
            default = launcher.WIN_DEFAULTS[0]
            self.assertEqual(launcher.find_riot_client("win32", exists=lambda p: p == default, registry=lambda: []),
                             default)
            self.assertIsNone(launcher.find_riot_client("win32", exists=lambda p: False, registry=lambda: [reg]))

    def test_windows_broken_installs_json_is_ignored(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            f.write("{not json")
        with mock.patch.object(launcher, "WIN_INSTALLS_JSON", f.name):
            self.assertEqual(launcher.candidates("win32", registry=lambda: []), launcher.WIN_DEFAULTS)
        with mock.patch.object(launcher, "WIN_INSTALLS_JSON", installs_json(["x"])):
            self.assertEqual(launcher.candidates("win32", registry=lambda: []), launcher.WIN_DEFAULTS)

    def test_uninstall_string(self):
        self.assertEqual(launcher._uninstall_string_exe(
            f'"{RC}" --uninstall-product=league_of_legends --uninstall-patchline=live'), RC)
        self.assertEqual(launcher._uninstall_string_exe(r"C:\Riot\RiotClientServices.exe --x"),
                         r"C:\Riot\RiotClientServices.exe")
        self.assertEqual(launcher._uninstall_string_exe(""), "")

    def test_mac_app_bundle(self):
        app = "/Users/Shared/Riot Games/Riot Client.app"
        binary = app + "/Contents/MacOS/RiotClientServices"
        with mock.patch.object(launcher, "MAC_INSTALLS_JSON", "/nonexistent.json"):
            self.assertEqual(launcher.find_riot_client("darwin", exists=lambda p: p == binary), binary)
        path = installs_json({"rc_default": "/Applications/Riot Client.app"})
        custom = "/Applications/Riot Client.app/Contents/MacOS/RiotClientServices"
        with mock.patch.object(launcher, "MAC_INSTALLS_JSON", path):
            self.assertEqual(launcher.find_riot_client("darwin", exists=lambda p: True), custom)

    def test_read_lockfile(self):
        with tempfile.NamedTemporaryFile("w", delete=False, suffix=".lock") as f:
            f.write("Riot Client:1115:49196:s3cret:https")
        self.addCleanup(os.remove, f.name)
        self.assertEqual(launcher.read_lockfile(f.name), (49196, "s3cret"))
        self.assertIsNone(launcher.read_lockfile("/nonexistent/lockfile"))
        self.assertIsNone(launcher.read_lockfile(None))

    def test_api_launch_request(self):
        with tempfile.NamedTemporaryFile("w", delete=False) as f:
            f.write("Riot Client:1:5000:pw:https")
        self.addCleanup(os.remove, f.name)
        seen = []

        class Res:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def opener(req):
            seen.append(req)
            return Res()

        self.assertTrue(launcher.riot_api_launch(lockfile=f.name, opener=opener))
        req = seen[0]
        self.assertEqual((req.method, req.full_url),
                         ("POST", "https://127.0.0.1:5000/product-launcher/v1/products/league_of_legends/patchlines/live"))
        self.assertEqual(req.get_header("Authorization"), "Basic " + base64.b64encode(b"riot:pw").decode())

        def refused(_):
            raise urllib.error.URLError("refused")
        self.assertFalse(launcher.riot_api_launch(lockfile=f.name, opener=refused))
        self.assertFalse(launcher.riot_api_launch(lockfile="/nonexistent"))

        def not_found(_):
            raise urllib.error.HTTPError("u", 404, "nf", {}, None)
        self.assertTrue(launcher.riot_signed_in(lockfile=f.name, opener=opener))
        self.assertEqual(seen[-1].method, "GET")
        self.assertTrue(seen[-1].full_url.endswith("/rso-auth/v1/authorization"))
        self.assertFalse(launcher.riot_signed_in(lockfile=f.name, opener=not_found))
        self.assertIsNone(launcher.riot_signed_in(lockfile=f.name, opener=refused))

    def test_lockfile_paths(self):
        self.assertTrue(launcher.riot_lockfile("darwin").endswith("Riot Client/Config/lockfile"))
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": r"C:\Users\x\AppData\Local"}):
            self.assertIn("Riot Client", launcher.riot_lockfile("win32"))
        self.assertIsNone(launcher.riot_lockfile("linux"))

    def test_unsupported_platform(self):
        self.assertEqual(launcher.candidates("linux"), [])
        self.assertIsNone(launcher.find_riot_client("linux", exists=lambda p: True))


class SpawnTest(unittest.TestCase):
    def test_windows_args_and_flags(self):
        with mock.patch.object(launcher.subprocess, "Popen") as popen:
            launcher._spawn(RC, "win32")
        args, kwargs = popen.call_args
        self.assertEqual(args[0], [RC, "--launch-product=league_of_legends", "--launch-patchline=live"])
        self.assertTrue(kwargs["creationflags"] & launcher._DETACHED_PROCESS)
        self.assertTrue(kwargs["creationflags"] & launcher._CREATE_NO_WINDOW)
        self.assertNotIn("start_new_session", kwargs)

    def test_mac_detaches(self):
        exe = "/Users/Shared/Riot Games/Riot Client.app/Contents/MacOS/RiotClientServices"
        with mock.patch.object(launcher.subprocess, "Popen") as popen:
            launcher._spawn(exe, "darwin")
        args, kwargs = popen.call_args
        self.assertEqual(args[0][1:], launcher.LAUNCH_ARGS)
        self.assertTrue(kwargs["start_new_session"])
        self.assertNotIn("creationflags", kwargs)


class LauncherTest(unittest.TestCase):
    def make(self, running=False, exe=RC):
        self.running = running
        self.now = 1000.0
        self.spawned = []
        self.api_ok = False
        self.api_calls = 0
        self.followups = []
        self.signed = None  # None: Riot Client is closed

        def api():
            self.api_calls += 1
            return self.api_ok

        return launcher.Launcher(lambda: self.running, find=lambda: exe, spawn=self.spawned.append,
                                 clock=lambda: self.now, log=lambda *_: None, api_launch=api,
                                 signed_in=lambda: self.signed, background=self.followups.append,
                                 sleep=lambda _: None)

    def test_already_running(self):
        lch = self.make(running=True)
        self.assertEqual(lch.launch(), "already_running")
        self.assertEqual(self.spawned, [])

    def test_launching_once_within_cooldown(self):
        lch = self.make()
        self.assertEqual(lch.launch(), "launching")
        self.now += 10
        self.assertEqual(lch.launch(), "launching")
        self.assertEqual(self.spawned, [RC], "a second press does not spawn a new process")
        self.now += launcher.LAUNCH_COOLDOWN
        self.assertEqual(lch.launch(), "launching")
        self.assertEqual(self.spawned, [RC, RC], "retried once the time is up")

    def test_running_resets_cooldown(self):
        lch = self.make()
        lch.launch()
        self.running = True
        self.assertEqual(lch.launch(), "already_running")
        self.running = False
        self.assertEqual(lch.launch(), "launching")
        self.assertEqual(len(self.spawned), 2)

    def test_open_riot_client_launches_league_through_api(self):
        lch = self.make()
        self.api_ok = True
        self.signed = True
        self.assertEqual(lch.launch(), "launching")
        self.assertEqual(self.spawned, [], "no new process while Riot Client is open")
        self.assertEqual(self.followups, [])
        self.assertEqual(lch.stage(), "league")
        self.now += 10
        self.assertEqual(lch.launch(), "launching")
        self.assertEqual(self.api_calls, 1, "not requested twice during the wait")

    def test_follow_up_uses_api_once_riot_client_is_up(self):
        lch = self.make()
        self.assertEqual(lch.launch(), "launching")
        self.assertEqual((self.spawned, len(self.followups)), ([RC], 1))
        self.assertEqual(lch.stage(), "riot_client")
        # Riot Client starting (None), waiting for sign-in (False), signed in (True) → League via the API.
        answers = iter([None, False, True])
        lch.signed_in = lambda: next(answers)
        self.api_ok = True
        self.followups[0]()
        self.assertRaises(StopIteration, next, answers)
        self.assertEqual(self.api_calls, 1, "League is not requested before sign-in")
        self.assertEqual(lch.stage(), "league")

    def test_follow_up_stops_when_league_runs(self):
        lch = self.make()
        lch.launch()
        self.running = True
        calls = []
        lch.api_launch = lambda: calls.append(1) or False
        self.followups[0]()
        self.assertEqual(calls, [])

    def test_follow_up_backs_off_and_scans_for_league_only_after_sign_in(self):
        lch = self.make()
        lch.launch()
        sleeps, scans = [], []
        lch.sleep = sleeps.append
        lch.signed_in = lambda: False  # the player never signs in
        lch.is_running = lambda: scans.append(1) or False
        self.followups[0]()
        self.assertEqual(sum(sleeps), launcher.FOLLOW_UP_SECONDS)
        self.assertEqual(sleeps[0], launcher.FOLLOW_UP_EVERY)
        self.assertEqual(sleeps[-1], 10)
        self.assertLess(len(sleeps), launcher.FOLLOW_UP_SECONDS // launcher.FOLLOW_UP_EVERY // 2)
        self.assertEqual(scans, [], "no League process scan while the Riot Client is not signed in")

    def test_signed_out_riot_client_waits_for_sign_in(self):
        lch = self.make()
        self.signed = False
        self.assertEqual(lch.launch(), "launching")
        self.assertEqual((self.spawned, self.api_calls, len(self.followups)), ([], 0, 1))
        self.assertEqual(lch.stage(), "sign_in")
        self.signed = True
        self.now += launcher.STAGE_CACHE
        self.assertEqual(lch.stage(), "league")

    def test_stage_is_cached_expires_and_resets(self):
        lch = self.make()
        self.assertIsNone(lch.stage(), "no launch, no stage")
        lch.launch()
        self.signed = False
        self.now += 1
        self.assertEqual(lch.stage(), "riot_client", "not asked again before the cache expires")
        self.now += launcher.STAGE_CACHE
        self.assertEqual(lch.stage(), "sign_in")
        lch.reset_stage()
        self.assertIsNone(lch.stage())
        lch._stage_at = self.now
        self.now += launcher.STAGE_WINDOW + 1
        self.assertIsNone(lch.stage(), "a very old launch is not reported")

    def test_not_found(self):
        lch = self.make(exe=None)
        self.assertEqual(lch.launch(), "not_found")
        self.assertEqual(self.spawned, [])

    def test_spawn_error_propagates_and_allows_retry(self):
        def boom(_):
            raise OSError("denied")
        lch = launcher.Launcher(lambda: False, find=lambda: RC, spawn=boom, log=lambda *_: None,
                                api_launch=lambda: False, signed_in=lambda: None, background=lambda _: None)
        with self.assertRaises(OSError):
            lch.launch()
        self.assertIsNone(lch._launched_at)


class EndpointTest(unittest.TestCase):
    """Real HTTP server; Launcher is mocked, no process is spawned."""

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
        self.old = server.LAUNCHER
        self.running = False
        self.exe = RC
        self.spawned = []
        # No requests to the real Riot Client (if it runs on this computer).
        server.LAUNCHER = launcher.Launcher(lambda: self.running, find=lambda: self.exe,
                                            spawn=self.spawned.append, log=lambda *_: None,
                                            api_launch=lambda: False, signed_in=lambda: None,
                                            background=lambda _: None)

    def tearDown(self):
        server.LAUNCHER = self.old
        server._phone.update(ip=None, seen=0.0, name=None, web=False)
        server._kicked.clear()  # the address test_disconnected_phone_is_refused adds must not block later HTTP tests

    def call(self, key=True):
        headers = {"Content-Type": "application/json", "X-Kumanda-Device": "iPhone"}
        if key:
            headers["X-Key"] = server.ACCESS_KEY
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/client/launch", data=b"{}", method="POST",
                                     headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read())

    def test_requires_key(self):
        self.assertEqual(self.call(key=False)[0], 401)
        self.assertEqual(self.spawned, [])

    def test_statuses(self):
        self.assertEqual(self.call(), (200, {"ok": True, "status": "launching"}))
        self.assertEqual(self.spawned, [RC])
        self.running = True
        self.assertEqual(self.call(), (200, {"ok": True, "status": "already_running"}))
        self.running = False
        self.exe = None
        server.LAUNCHER._launched_at = None
        self.assertEqual(self.call(), (200, {"ok": False, "status": "not_found"}))

    def test_spawn_failure(self):
        def boom(_):
            raise OSError("denied")
        server.LAUNCHER.spawn = boom
        st, d = self.call()
        self.assertEqual((st, d["code"]), (500, "CLIENT_LAUNCH_FAILED"))

    def test_disconnected_phone_is_refused(self):
        """Same single-phone rule as /api/action (a local address is not busy; a disconnected phone is refused)."""
        server._kicked.add("127.0.0.1")
        st, d = self.call()
        self.assertEqual((st, d["code"]), (409, "PHONE_KICKED"))
        self.assertEqual(self.spawned, [])


if __name__ == "__main__":
    unittest.main()


class StateLaunchStageTest(unittest.TestCase):
    """`/api/state`: while the client is not connected, the stage of a phone launch is reported."""

    def setUp(self):
        self.old = server.LAUNCHER
        server.LAUNCHER = launcher.Launcher(lambda: False, find=lambda: RC, spawn=lambda _: None,
                                            log=lambda *_: None, api_launch=lambda: False,
                                            signed_in=lambda: False, background=lambda _: None)
        self.addCleanup(setattr, server, "LAUNCHER", self.old)

    def test_offline_state_carries_stage(self):
        with mock.patch.object(server.lcu, "get", side_effect=server.LCUOffline()):
            self.assertNotIn("launch", server.build_state())
            server.LAUNCHER.launch()
            self.assertEqual(server.build_state()["launch"], {"stage": "sign_in"})

    def test_connected_state_clears_stage(self):
        server.LAUNCHER.launch()
        # The first call (gameflow phase) answers: client connected. Later calls do not matter here.
        calls = iter(["None"])

        def get(*_a, **_k):
            try:
                return next(calls)
            except StopIteration:
                raise RuntimeError("rest of the state is not needed") from None
        with mock.patch.object(server.lcu, "get", side_effect=get):
            try:
                server.build_state()
            except RuntimeError:
                pass
        self.assertIsNone(server.LAUNCHER.stage())
