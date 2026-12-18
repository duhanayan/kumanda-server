"""Android (FCM) devices: registration, persistence, relay requests, ongoing notification (fake relay transport)."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import kumanda_push as push  # noqa: E402

# Shape of an FCM registration token (not a real one): mixed case, contains ":" and "-".
FCM = "dQw4w9WgXcQ:APA91b" + "Hk-_Zx9Lm2Qp" * 12
IOS = "ab" * 32
STATE = {"phase": "queue", "since": 1, "queue": "Ranked", "champion": "", "auto": False}


class FakeRelay:
    def __init__(self, base):
        self.base, self.calls, self.replies = base, [], []

    def post(self, path, payload):
        self.calls.append((path, payload))
        return self.replies.pop(0) if self.replies else (200, None)

    def close(self):
        pass


def android(**kw):
    return {"platform": "android", "token": FCM, "bundleId": "com.duhanayan.kumanda", "name": "Pixel 8",
            "appState": "background", **kw}


class AndroidRegistrationTest(unittest.TestCase):
    def test_valid_keeps_case_and_forces_production(self):
        r = push.normalize_registration(android(env="sandbox", activityToken="ef" * 32))
        self.assertEqual(r["token"], FCM, "FCM token is case sensitive")
        self.assertEqual((r["platform"], r["env"], r["activityToken"], r["activityStartToken"]),
                         ("android", "production", "", ""))

    def test_invalid_tokens(self):
        for tok in ("ab" * 32, FCM + "/", "x" * 99, ""):
            with self.assertRaises(push.RegistrationError) as cm:
                push.normalize_registration(android(token=tok))
            self.assertEqual(cm.exception.field, "token")
        # Also rejected when an FCM token is sent in place of an iOS token.
        with self.assertRaises(push.RegistrationError):
            push.normalize_registration({"platform": "ios", "token": FCM})

    def test_normalize_token(self):
        self.assertEqual(push.normalize_token(" AB CD "), "abcd")
        self.assertEqual(push.normalize_token(FCM), FCM)
        self.assertEqual(push.normalize_token(None), "")

    def test_registry_persists_android_devices(self):
        d = tempfile.mkdtemp()
        r = push.DeviceRegistry(d)
        r.register(push.normalize_registration(android()))
        r.register(push.normalize_registration({"platform": "ios", "token": IOS}))
        again = push.DeviceRegistry(d)
        self.assertEqual({x["platform"] for x in again.all()}, {"android", "ios"})
        self.assertTrue(again.set_presence(FCM, "foreground"))
        with open(os.path.join(d, push.DEVICES_NAME), encoding="utf-8") as f:
            stored = json.load(f)["devices"]
        self.assertIn(FCM, [x["token"] for x in stored])


class AndroidSendTest(unittest.TestCase):
    def setUp(self):
        self.relays = []
        self.relay_on = True

        def factory(base):
            r = FakeRelay(base)
            self.relays.append(r)
            return r

        self.svc = push.PushService(tempfile.mkdtemp(), host_fn=lambda: "10.0.0.2:8765", log=lambda *_: None,
                                    relay=lambda: "https://relay.test" if self.relay_on else None,
                                    relay_factory=factory)
        self.svc.sender.submit = lambda note: self.svc.sender.deliver(note)  # synchronous

    def calls(self):
        return [c for r in self.relays for c in r.calls]

    def test_notify_goes_to_relay_as_android_without_sound(self):
        self.svc.devices.register(push.normalize_registration(android(liveActivity=False)))
        self.assertEqual(self.svc.notify({"event": "ban_turn", "dedupe": "b1", "seconds": 20}), 1)
        path, body = self.calls()[0]
        self.assertEqual(path, "/v1/notify")
        self.assertEqual((body["platform"], body["token"], body["event"], body["seconds"]), ("android", FCM, "ban_turn", 20))
        self.assertNotIn("sound", body, "on Android the sound lives in the notification channel")

    def test_configured_only_with_relay(self):
        reg = push.normalize_registration(android())
        self.assertTrue(self.svc.configured_for(reg))
        self.relay_on = False
        self.assertFalse(self.svc.configured_for(reg))
        self.svc.devices.register(reg)
        self.svc.devices.set_presence(FCM, "background", live_activity=False)
        self.svc.configured = lambda: True  # cannot send to Android even with a local APNs key
        self.svc.notify({"event": "ready_check", "dedupe": "1"})
        self.assertEqual(self.calls(), [])

    def test_live_activity_without_token_then_end_once(self):
        """On Android with Live Activity on (default) an ongoing notification replaces the alert; no token needed."""
        self.svc.devices.register(push.normalize_registration(android()))
        dev = self.svc.devices.all()[0]
        self.assertEqual(self.svc.delivery(dev), "activity")
        self.assertEqual(self.svc.notify({"event": "ready_check", "dedupe": "1"}), 0, "tek sinyal")
        self.assertTrue(self.svc.activity_wanted())
        self.assertEqual(self.svc.activity(("update", STATE)), 1)
        self.assertEqual(self.svc.activity(("update", dict(STATE, phase="found", deadline=10))), 1)
        self.assertEqual(self.svc.activity(("end", STATE)), 1)
        self.assertEqual(self.svc.activity(("end", STATE)), 0, "end only to a device that got an update, once")
        bodies = [b for p, b in self.calls()]
        self.assertTrue(all(p == "/v1/activity" for p, _ in self.calls()))
        self.assertEqual([(b["event"], b["state"]["phase"], b.get("alert", False)) for b in bodies],
                         [("update", "queue", False), ("update", "found", True), ("end", "queue", False)])
        self.assertTrue(all(b["platform"] == "android" and b["token"] == FCM for b in bodies))

    def test_end_without_updates_sends_nothing(self):
        self.svc.devices.register(push.normalize_registration(android(appState="foreground")))
        self.assertEqual(self.svc.activity(("update", STATE)), 0)
        self.assertEqual(self.svc.activity(("end", STATE)), 0)
        self.assertEqual(self.svc.end_orphan_activities(), 0)

    def test_game_started(self):
        self.svc.devices.register(push.normalize_registration(android()))
        self.svc.activity(("update", dict(STATE, phase="pick", deadline=50)))
        self.assertEqual(self.svc.activity(("end", dict(STATE, phase="started"))), 1)
        tail = [(b["event"], b["state"]["phase"], b.get("alert", False)) for _, b in self.calls()[-2:]]
        self.assertEqual(tail, [("update", "started", True), ("end", "started", False)])

    def test_dead_token_removes_android_device_even_for_activity(self):
        self.svc.devices.register(push.normalize_registration(android()))
        self.svc.sender._relay_t = FakeRelay("https://relay.test")
        self.svc.sender._relay_t.replies = [(410, "Unregistered")]
        self.svc.activity(("update", STATE))
        self.assertEqual(len(self.svc.devices), 0)

    def test_ios_and_android_side_by_side(self):
        self.svc.devices.register(push.normalize_registration({"platform": "ios", "token": IOS, "appState": "background",
                                                               "liveActivity": False}))
        self.svc.devices.register(push.normalize_registration(android(liveActivity=False)))
        self.assertEqual(self.svc.notify({"event": "pick_turn", "dedupe": "p", "seconds": 9}), 2)
        by_platform = {b.get("platform", "ios"): b for _, b in self.calls()}
        self.assertEqual(by_platform["ios"]["sound"], "kumanda_pick.caf")
        self.assertNotIn("sound", by_platform["android"])


if __name__ == "__main__":
    unittest.main()
