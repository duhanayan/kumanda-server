"""Push registrations: validation, persistence, event preferences and HTTP endpoints (no real APNs)."""
import json
import os
import stat
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("KUMANDA_DATA_DIR", tempfile.mkdtemp())

import kumanda_apns as apns  # noqa: E402
import kumanda_push as push  # noqa: E402
import server  # noqa: E402

TOKEN = "ab" * 32
TOKEN2 = "cd" * 32


def reg(**kw):
    body = {"platform": "ios", "token": TOKEN, "env": "sandbox", "bundleId": "com.duhanayan.kumanda",
            "events": {"ready_check": True, "ban_turn": False, "pick_turn": True}, "name": "Duhan'ın iPhone'u"}
    body.update(kw)
    return body


class NormalizeTest(unittest.TestCase):
    def test_valid(self):
        r = push.normalize_registration(reg(token=TOKEN.upper()))
        self.assertEqual(r["token"], TOKEN)
        self.assertEqual(r["events"], {"ready_check": True, "ban_turn": False, "pick_turn": True, "game_start": False})
        r = push.normalize_registration(reg(events={"game_start": True}))
        self.assertTrue(r["events"]["game_start"])

    def test_defaults(self):
        r = push.normalize_registration({"platform": "ios", "token": TOKEN})
        self.assertEqual(r["env"], "production")
        self.assertEqual(r["bundleId"], "com.duhanayan.kumanda")
        # An old app that does not know game_start has no text for it: off unless asked for.
        self.assertEqual(r["events"], {"ready_check": True, "ban_turn": True, "pick_turn": True, "game_start": False})

    def test_invalid(self):
        for body, field in ((reg(platform="windows"), "platform"), (reg(token="xyz"), "token"),
                            (reg(env="dev"), "env"), (reg(bundleId="a b"), "bundleId"),
                            (reg(events=[1]), "events"), ([], "body")):
            with self.assertRaises(push.RegistrationError) as cm:
                push.normalize_registration(body)
            self.assertEqual(cm.exception.field, field)


class RegistryTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def test_persist_update_remove(self):
        r = push.DeviceRegistry(self.dir, clock=lambda: 100)
        r.register(push.normalize_registration(reg()))
        r.register(push.normalize_registration(reg(name="Yeni ad", env="production")))  # same token: update
        r.register(push.normalize_registration(reg(token=TOKEN2)))
        path = os.path.join(self.dir, push.DEVICES_NAME)
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        again = push.DeviceRegistry(self.dir)
        devs = again.all()
        self.assertEqual(len(devs), 2)
        first = next(d for d in devs if d["token"] == TOKEN)
        self.assertEqual((first["name"], first["env"], first["registeredAt"]), ("Yeni ad", "production", 100))
        self.assertTrue(again.remove(token=TOKEN))
        self.assertFalse(again.remove(token=TOKEN))
        self.assertTrue(again.remove(dev_id=push.device_id(TOKEN2)))
        self.assertEqual(push.DeviceRegistry(self.dir).all(), [])

    def test_corrupt_file(self):
        with open(os.path.join(self.dir, push.DEVICES_NAME), "w") as f:
            f.write("{nope")
        self.assertEqual(push.DeviceRegistry(self.dir).all(), [])

    def test_limit(self):
        t = [0]

        def clock():
            t[0] += 1
            return t[0]
        r = push.DeviceRegistry(self.dir, clock=clock)
        for i in range(push.MAX_DEVICES + 3):
            r.register(push.normalize_registration(reg(token=f"{i:064x}")))
        tokens = [d["token"] for d in r.all()]
        self.assertEqual(len(tokens), push.MAX_DEVICES)
        self.assertNotIn(f"{0:064x}", tokens)  # the oldest was dropped


class FakeSender:
    def __init__(self):
        self.notes = []
        self.last_error = self.last_ok = None
        self.tokens = apns.TokenCache()

    def relay(self):
        return None

    def submit(self, note):
        self.notes.append(note)
        if note.done:
            note.done({"ok": True, "status": 200, "reason": None})
        return True


class ServiceTest(unittest.TestCase):
    def make(self, configured=True):
        svc = push.PushService(tempfile.mkdtemp(), host_fn=lambda: "10.0.0.2:8765", log=lambda *_: None)
        svc.sender = FakeSender()
        svc.configured = lambda: configured
        return svc

    def test_notify_respects_event_prefs(self):
        svc = self.make()
        svc.devices.register(push.normalize_registration(reg(appState="background")))
        svc.devices.register(push.normalize_registration(reg(token=TOKEN2, events={}, appState="background")))
        self.assertEqual(svc.notify({"event": "ban_turn", "dedupe": "3", "auto": False, "seconds": 20,
                                     "expiresIn": 20}), 1)
        self.assertEqual(svc.sender.notes[0].device["token"], TOKEN2)
        self.assertEqual(svc.notify({"event": "ready_check", "dedupe": "1", "auto": True, "expiresIn": 15}), 2)
        n = svc.sender.notes[-1]
        self.assertEqual((n.event, n.auto, n.host, n.expires_in), ("ready_check", True, "10.0.0.2:8765", 15))

    def test_delivery_follows_app_state(self):
        """Foreground / closed / never reported → nothing; background → only Live Activity if it is on,
        else only an alert; background expires after PRESENCE_LEASE."""
        svc = self.make()
        now = [1_000_000]
        svc.devices.clock = lambda: now[0]
        ev = {"event": "ready_check", "dedupe": "1", "expiresIn": 15}
        svc.devices.register(push.normalize_registration(reg()))
        dev = lambda: svc.devices.all()[0]  # noqa: E731
        self.assertEqual(svc.delivery(dev(), now[0]), "alert")  # never reported its state → old behavior
        for state, want in (("foreground", None), ("closed", None), ("background", "alert")):
            svc.devices.set_presence(TOKEN, state)
            self.assertEqual(svc.delivery(dev(), now[0]), want, state)
        self.assertEqual(svc.notify(ev), 1)
        # Live Activity on and startable → activity, and the alert too until the phone confirms a running
        # activity (iOS may drop a push-to-start silently)
        svc.devices.register(push.normalize_registration(reg(activityStartToken="ef" * 32)))
        self.assertEqual(svc.delivery(dev(), now[0]), "activity")
        self.assertEqual(svc.notify(ev), 1)
        self.assertTrue(svc.activity_wanted())
        state = {"phase": "found", "since": 1, "queue": "", "champion": "", "auto": False}
        self.assertEqual(svc.activity(("update", state)), 1)
        # the phone reported the running activity's update token → activity only, no alert
        svc.devices.register(push.normalize_registration(reg(activityStartToken="ef" * 32, activityToken="12" * 32)))
        self.assertEqual(svc.delivery(dev(), now[0]), "activity")
        self.assertEqual(svc.notify(ev), 0)
        self.assertEqual(svc.activity(("update", state)), 1)
        svc.devices.register(push.normalize_registration(reg(activityStartToken="ef" * 32)))
        # Live Activity turned off in iOS settings → alert again
        svc.devices.set_presence(TOKEN, "background", live_activity=False)
        self.assertEqual(svc.delivery(dev(), now[0]), "alert")
        self.assertEqual(svc.activity(("update", state)), 0)
        # in background too long (most likely closed) → nothing
        self.assertIsNone(svc.delivery(dev(), now[0] + push.PRESENCE_LEASE + 1))

    def test_legacy_device_keeps_old_behavior(self):
        """The 1.6.0 app sends no appState: alert and Live Activity go as before."""
        svc = self.make()
        ev = {"event": "ready_check", "dedupe": "1", "expiresIn": 15}
        state = {"phase": "found", "since": 1, "queue": "", "champion": "", "auto": False}
        svc.devices.register(push.normalize_registration(reg()))
        dev = lambda: svc.devices.all()[0]  # noqa: E731
        self.assertNotIn("appState", dev())
        self.assertEqual(svc.delivery(dev()), "alert")
        self.assertEqual(svc.notify(ev), 1)
        self.assertFalse(svc.activity_wanted())
        # Old device with a Live Activity token: both alert and activity
        svc.devices.register(push.normalize_registration(reg(activityToken="ef" * 32)))
        self.assertEqual(svc.delivery(dev()), "both")
        self.assertEqual(svc.notify(ev), 1)
        self.assertTrue(svc.activity_wanted())
        self.assertEqual(svc.activity(("update", state)), 1)
        self.assertEqual(svc.activity(("end", state)), 1)
        # an old device with a push-to-start token also starts the activity
        svc.devices.register(push.normalize_registration(reg(activityStartToken="ab" * 32)))
        self.assertEqual(svc.delivery(dev()), "both")
        self.assertEqual(svc.activity(("update", state)), 1)
        # Old device with Live Activity turned off: alert only
        svc.devices.register(push.normalize_registration(reg(liveActivity=False, activityStartToken="ab" * 32)))
        self.assertEqual(svc.delivery(dev()), "alert")
        self.assertEqual(svc.notify(ev), 1)
        # Old behavior holds when an old entry re-registers (no appState); the rules start once it reports its state
        svc.devices.register(push.normalize_registration(reg()))
        self.assertEqual(svc.delivery(dev()), "alert")
        svc.devices.set_presence(TOKEN, "foreground")
        self.assertIsNone(svc.delivery(dev()))
        self.assertEqual(svc.notify(ev), 0)
        # A device that reported its state once keeps the last state when it re-registers without appState
        svc.devices.register(push.normalize_registration(reg()))
        self.assertEqual(dev()["appState"], "foreground")
        self.assertIsNone(svc.delivery(dev()))

    def test_legacy_device_persists_across_restart(self):
        """Old entries in push_devices.json (no appState) still get alerts after a restart."""
        svc = self.make()
        svc.devices.register(push.normalize_registration(reg()))
        reloaded = push.DeviceRegistry(svc.devices.data_dir)
        self.assertEqual(svc.delivery(reloaded.all()[0]), "alert")

    def test_activity_only_device(self):
        """An iPhone without notification permission registers with all events off (app after 1.6.0): on iOS Live
        Activity does not depend on that permission. No alert goes; the activity starts, updates, ends."""
        svc = self.make()
        off = {"ready_check": False, "ban_turn": False, "pick_turn": False}
        state = {"phase": "found", "since": 1, "queue": "", "champion": "", "auto": False}
        svc.devices.register(push.normalize_registration(
            reg(events=off, appState="background", activityStartToken="ab" * 32)))
        for ev in ("ready_check", "ban_turn", "pick_turn"):
            self.assertEqual(svc.notify({"event": ev, "dedupe": "1", "expiresIn": 15}), 0, ev)
        self.assertTrue(svc.activity_wanted())
        self.assertEqual(svc.activity(("update", state)), 1)
        self.assertEqual(svc.sender.notes[-1].event, "start")
        svc.devices.register(push.normalize_registration(
            reg(events=off, appState="background", activityToken="ef" * 32)))
        self.assertEqual(svc.activity(("update", state)), 1)
        self.assertEqual(svc.activity(("end", state)), 1)
        self.assertEqual([n.event for n in svc.sender.notes], ["start", "update", "end"])
        # Live Activity off too (or no token): nothing goes
        svc.devices.set_presence(TOKEN, "background", live_activity=False)
        self.assertEqual(svc.notify({"event": "ready_check", "dedupe": "2", "expiresIn": 15}), 0)
        self.assertEqual(svc.activity(("update", state)), 0)
    def test_end_orphan_activities(self):
        """An activity this run does not know (desktop restarted): ended once, dismissed immediately."""
        svc = self.make()
        svc.devices.register(push.normalize_registration(reg(activityToken="ef" * 32, appState="foreground")))
        svc.devices.register(push.normalize_registration(reg(token=TOKEN2)))
        self.assertEqual(svc.end_orphan_activities(now=500), 1)
        note = svc.sender.notes[-1]
        self.assertEqual((note.event, note.token, note.dismiss_now), ("end", "ef" * 32, True))
        self.assertEqual(note.state["phase"], "queue")
        self.assertFalse(svc.devices.all()[0].get("activityToken"))
        self.assertEqual(svc.end_orphan_activities(now=501), 0, "token cleared: once")
        self.assertEqual(self.make(configured=False).end_orphan_activities(), 0)

    def test_game_started(self):
        """On game start a background phone gets an alerting "Game started" + end; a foreground one only the end
        (the app shows it itself); an old app that reports no state (does not know the phase) gets an end with
        the last content."""
        svc = self.make()
        pick = {"phase": "pick", "since": 1, "queue": "", "champion": "Ahri", "auto": False, "deadline": 50}
        started = {"phase": "started", "since": 1, "queue": "", "champion": "Ahri", "auto": False}
        bg, fg, old = "a1" * 32, "b2" * 32, "c3" * 32
        svc.devices.register(push.normalize_registration(reg(activityToken=bg, appState="background")))
        svc.devices.register(push.normalize_registration(reg(token=TOKEN2, activityToken=fg, appState="foreground")))
        svc.devices.register(push.normalize_registration(reg(token="ee" * 32, activityToken=old)))
        svc.activity(("update", pick))
        svc.sender.notes.clear()
        waits = []
        svc.later = lambda seconds, fn: waits.append((seconds, fn))
        self.assertEqual(svc.activity(("end", started)), 3)
        # The background phone's end waits: an ended activity leaves the Dynamic Island at once, so the "Game started"
        # alert would close before it can be read.
        self.assertEqual([n.event for n in svc.sender.notes if n.token == bg], ["update"])
        self.assertEqual([w[0] for w in waits], [push.STARTED_END_DELAY])
        waits[0][1]()
        got = {(n.token, n.event, n.state["phase"], n.alert) for n in svc.sender.notes}
        self.assertEqual(got, {(bg, "update", "started", True), (bg, "end", "started", False),
                               (fg, "end", "started", False), (old, "end", "pick", False)})
        bg_notes = [n.event for n in svc.sender.notes if n.token == bg]
        self.assertEqual(bg_notes, ["update", "end"], "alert before the end")
        self.assertTrue(all(not d.get("activityToken") for d in svc.devices.all()))

    def test_activity_end_reaches_foreground_device(self):
        svc = self.make()
        svc.devices.register(push.normalize_registration(reg(activityToken="ef" * 32, appState="foreground")))
        state = {"phase": "queue", "since": 1, "queue": "", "champion": "", "auto": False}
        self.assertEqual(svc.activity(("update", state)), 0)
        self.assertTrue(svc.activity_wanted())
        self.assertEqual(svc.activity(("end", state)), 1)

    def test_not_configured_sends_nothing(self):
        svc = self.make(configured=False)
        svc.devices.register(push.normalize_registration(reg()))
        self.assertEqual(svc.notify({"event": "ready_check", "dedupe": "1"}), 0)
        self.assertFalse(svc.active())

    def test_send_test(self):
        svc = self.make()
        self.assertEqual(svc.send_test(), [])
        svc.devices.register(push.normalize_registration(reg()))
        out = svc.send_test(timeout=2)
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0]["ok"])
        self.assertEqual(svc.sender.notes[0].event, "push_test")

    def test_status_never_exposes_token_or_key(self):
        svc = self.make()
        svc.devices.register(push.normalize_registration(reg()))
        pub = svc.public_status()
        self.assertEqual(pub["devices"], [{"name": "Duhan'ın iPhone'u", "platform": "ios",
                                           "events": {"ready_check": True, "ban_turn": False, "pick_turn": True,
                                                      "game_start": False}}])
        self.assertNotIn(TOKEN, json.dumps(svc.desktop_status()))


class EndpointTest(unittest.TestCase):
    """Real HTTP server (127.0.0.1, random port); the LCU is never called."""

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
        self.old = server.PUSH
        server.PUSH = push.PushService(tempfile.mkdtemp(), log=lambda *_: None, relay=lambda: None)

    def tearDown(self):
        server.PUSH = self.old

    def call(self, method, path, body=None, key=True, desktop=False):
        headers = {"Content-Type": "application/json"}
        if key:
            headers["X-Key"] = server.ACCESS_KEY
        if desktop:
            headers["X-Kumanda-Desktop"] = "1"
        data = json.dumps(body).encode() if body is not None else (b"{}" if method == "POST" else None)
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read())

    def test_register_status_unregister(self):
        self.assertEqual(self.call("POST", "/api/push/register", reg(), key=False)[0], 401)
        st, d = self.call("POST", "/api/push/register", reg())
        self.assertEqual((st, d), (200, {"ok": True, "configured": False}))
        st, d = self.call("GET", "/api/push/status")
        self.assertEqual(st, 200)
        self.assertEqual(d["configured"], False)
        self.assertEqual(len(d["devices"]), 1)
        st, d = self.call("POST", "/api/push/register", reg(token="zz"))
        self.assertEqual((st, d["code"], d["params"]), (400, "PUSH_INVALID_REGISTRATION", {"field": "token"}))
        self.assertEqual(self.call("POST", "/api/push/presence", {"token": TOKEN, "state": "background",
                                                                  "liveActivity": False}), (200, {"ok": True}))
        dev = server.PUSH.devices.all()[0]
        self.assertEqual((dev["appState"], dev["liveActivity"]), ("background", False))
        st, d = self.call("POST", "/api/push/presence", {"token": TOKEN, "state": "asleep"})
        self.assertEqual((st, d["params"]), (400, {"field": "appState"}))
        self.assertEqual(self.call("POST", "/api/push/presence", {"token": TOKEN, "appState": "foreground",
                                                                  "liveActivity": True}), (200, {"ok": True}))
        dev = server.PUSH.devices.all()[0]
        self.assertEqual((dev["appState"], dev["liveActivity"]), ("foreground", True))
        st, d = self.call("POST", "/api/push/presence", {"token": TOKEN})
        self.assertEqual((st, d["params"]), (400, {"field": "appState"}))
        self.assertEqual(self.call("POST", "/api/push/presence", {"token": TOKEN2, "state": "closed"})[0], 404)
        self.assertEqual(self.call("POST", "/api/push/presence", {"token": TOKEN, "state": "closed"}, key=False)[0], 401)
        self.assertEqual(self.call("POST", "/api/push/unregister", {"token": TOKEN}), (200, {"ok": True}))
        self.assertEqual(self.call("GET", "/api/push/status")[1]["devices"], [])

    def test_desktop_push_endpoints(self):
        self.assertEqual(self.call("GET", "/api/desktop/push")[0], 403)  # no X-Kumanda-Desktop
        st, d = self.call("GET", "/api/desktop/push", desktop=True)
        self.assertEqual(st, 200)
        self.assertFalse(d["hasKey"])
        st, d = self.call("POST", "/api/desktop/push/config", {"keyId": "x", "teamId": "y"}, desktop=True)
        self.assertEqual((st, d["code"]), (400, "PUSH_BAD_IDS"))
        st, d = self.call("POST", "/api/desktop/push/test", desktop=True)
        self.assertEqual(st, 400)
        self.assertIn(d["code"], ("PUSH_NOT_CONFIGURED", "PUSH_DEPS_MISSING"))

    @unittest.skipIf(apns.deps_missing(), "httpx/h2/cryptography not installed")
    def test_desktop_save_key_and_test_send(self):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        pem = ec.generate_private_key(ec.SECP256R1()).private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
        st, d = self.call("POST", "/api/desktop/push/config",
                          {"keyId": "ABC123DEFG", "teamId": "TEAM456789", "p8": pem}, desktop=True)
        self.assertEqual(st, 200)
        self.assertTrue(d["configured"])
        self.assertNotIn("PRIVATE KEY", json.dumps(d))
        st, d = self.call("POST", "/api/desktop/push/test", desktop=True)
        self.assertEqual((st, d["code"]), (400, "PUSH_NO_DEVICES"))
        self.call("POST", "/api/push/register", reg())
        server.PUSH.sender = FakeSender()
        st, d = self.call("POST", "/api/desktop/push/test", desktop=True)
        self.assertEqual(st, 200)
        self.assertTrue(d["results"][0]["ok"])
        dev_id = d["status"]["devices"][0]["id"]
        st, d = self.call("POST", "/api/desktop/push/remove-device", {"id": dev_id}, desktop=True)
        self.assertEqual(d["devices"], [])
        st, d = self.call("POST", "/api/desktop/push/clear", desktop=True)
        self.assertFalse(d["hasKey"])


class CliTest(unittest.TestCase):
    @unittest.skipIf(apns.deps_missing(), "cryptography not installed")
    def test_configure_apns_cli(self):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        old = server.PUSH
        server.PUSH = push.PushService(tempfile.mkdtemp(), log=lambda *_: None)
        try:
            p8 = os.path.join(tempfile.mkdtemp(), "AuthKey.p8")
            with open(p8, "wb") as f:
                f.write(ec.generate_private_key(ec.SECP256R1()).private_bytes(
                    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
            self.assertFalse(server.configure_apns_cli(p8, "bad", "TEAM456789"))
            self.assertTrue(server.configure_apns_cli(p8, "ABC123DEFG", "TEAM456789"))
            self.assertTrue(server.PUSH.configured())
        finally:
            server.PUSH = old


if __name__ == "__main__":
    unittest.main()


class LongTokenTest(unittest.TestCase):
    """Apple does not fix the token length: the simulator's Live Activity tokens are 128 bytes (256 hex)."""

    def test_simulator_length_activity_tokens_accepted(self):
        reg = push.normalize_registration({"platform": "ios", "token": "ab" * 80, "activityToken": "cd" * 128,
                                           "activityStartToken": "ef" * 128})
        self.assertEqual(len(reg["activityToken"]), 256)

    def test_absurdly_long_token_rejected(self):
        with self.assertRaises(push.RegistrationError):
            push.normalize_registration({"platform": "ios", "token": "ab" * 300})
