"""Relay path and Live Activity sending (no network: fake relay transport)."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import kumanda_apns as apns  # noqa: E402
import kumanda_push as push  # noqa: E402

TOKEN, ACT, START = "ab" * 32, "cd" * 40, "ef" * 40


class FakeRelay:
    def __init__(self, base):
        self.base, self.calls, self.replies = base, [], []

    def post(self, path, payload):
        self.calls.append((path, payload))
        return self.replies.pop(0) if self.replies else (200, None)

    def close(self):
        pass


class RelayUrlTest(unittest.TestCase):
    def tearDown(self):
        os.environ.pop("KUMANDA_PUSH_RELAY", None)

    def test_default_off_and_insecure(self):
        os.environ.pop("KUMANDA_PUSH_RELAY", None)
        self.assertEqual(apns.relay_url(), "https://push.leagueremote.com")
        os.environ["KUMANDA_PUSH_RELAY"] = "off"
        self.assertIsNone(apns.relay_url())
        os.environ["KUMANDA_PUSH_RELAY"] = "http://evil.example"
        self.assertIsNone(apns.relay_url())
        os.environ["KUMANDA_PUSH_RELAY"] = "http://localhost:8000/"
        self.assertEqual(apns.relay_url(), "http://localhost:8000")


class RelayServiceTest(unittest.TestCase):
    def setUp(self):
        self.relays = []

        def factory(base):
            r = FakeRelay(base)
            self.relays.append(r)
            return r

        self.svc = push.PushService(tempfile.mkdtemp(), host_fn=lambda: "PC", log=lambda *_: None,
                                    relay=lambda: "https://relay.test", relay_factory=factory)
        self.svc.sender.submit = lambda note: self.svc.sender.deliver(note)  # synchronous

    def reg(self, **extra):
        self.svc.devices.register(push.normalize_registration({"platform": "ios", "token": TOKEN, "appState": "background", **extra}))

    def test_configured_without_key(self):
        self.assertTrue(self.svc.configured())
        self.assertEqual(self.svc.desktop_status()["via"], "relay")

    def test_notify_goes_through_relay(self):
        self.reg()
        self.assertEqual(self.svc.notify({"event": "pick_turn", "dedupe": "g1-5", "seconds": 27}), 1)
        path, body = self.relays[0].calls[0]
        self.assertEqual(path, "/v1/notify")
        self.assertEqual((body["token"], body["event"], body["seconds"], body["host"]), (TOKEN, "pick_turn", 27, "PC"))
        self.assertEqual(body["sound"], "kumanda_pick.caf", "the relay puts the sound in the APNs payload")

    def test_dead_device_token_removed(self):
        self.reg()
        self.svc.sender._relay_t = FakeRelay("https://relay.test")
        self.svc.sender._relay_t.replies = [(410, "Unregistered")]
        self.svc.notify({"event": "ready_check", "dedupe": "x"})
        self.assertEqual(len(self.svc.devices), 0)

    def test_registration_validates_activity_tokens(self):
        with self.assertRaises(push.RegistrationError):
            push.normalize_registration({"platform": "ios", "token": TOKEN, "activityToken": "zz"})
        r = push.normalize_registration({"platform": "ios", "token": TOKEN, "activityStartToken": START.upper()})
        self.assertEqual((r["activityToken"], r["activityStartToken"]), ("", START))

    def test_push_to_start_once_then_updates(self):
        self.reg(activityStartToken=START)
        st = {"phase": "queue", "since": 1, "queue": "", "champion": "", "auto": False}
        self.assertEqual(self.svc.activity(("update", st)), 1)
        self.assertEqual(self.svc.activity(("update", dict(st, phase="found"))), 0)  # start once
        path, body = self.relays[0].calls[0]
        self.assertEqual((path, body["event"], body["token"]), ("/v1/activity", "start", START))
        # the phone reported its update token
        self.reg(activityStartToken=START, activityToken=ACT)
        self.svc.activity(("update", dict(st, phase="pick")))
        self.assertEqual(self.relays[0].calls[-1][1]["token"], ACT)
        self.svc.activity(("end", dict(st, phase="locked")))
        self.assertEqual(self.relays[0].calls[-1][1]["event"], "end")
        self.assertEqual(self.svc.devices.all()[0]["activityToken"], "")  # ended: token cleared

    def test_a_new_phase_is_urgent_and_a_moved_timer_is_not(self):
        """Seen 2026-12-25 on a locked phone: updates without an alert went out at low priority and were not shown,
        so the lock screen kept "Your pick" with a running countdown after the pick was locked."""
        self.reg(activityToken=ACT)
        st = {"phase": "pick", "since": 1, "deadline": 100, "queue": "", "champion": "", "auto": False}
        for change in (st, dict(st, deadline=130), dict(st, phase="locked"), dict(st, phase="locked", deadline=90),
                       dict(st, phase="finalizing"), dict(st, phase="waiting")):
            self.svc.activity(("update", change))
        sent = [(b["state"]["phase"], b.get("urgent", False), b.get("alert", False))
                for _, b in self.relays[0].calls]
        self.assertEqual(sent, [("pick", True, True), ("pick", False, False), ("locked", True, False),
                                ("locked", False, False), ("finalizing", True, False), ("waiting", True, False)])

    def test_loading_step_only_for_apps_that_know_it(self):
        st = {"phase": "locked", "since": 1, "queue": "Q", "champion": "Ahri", "auto": True}
        loading = dict(st, phase="loading")
        self.reg(activityToken=ACT)  # an app that does not say it knows the phase
        self.svc.activity(("update", st))
        self.assertEqual(self.svc.activity(("update", loading)), 0)
        self.assertEqual([b["state"]["phase"] for _, b in self.relays[0].calls], ["locked"])
        self.reg(activityToken=ACT, loadingPhase=True)
        self.svc.activity(("update", st))
        self.assertEqual(self.svc.activity(("update", loading)), 1)
        body = self.relays[0].calls[-1][1]
        self.assertEqual((body["state"]["phase"], body.get("alert"), body.get("urgent")), ("loading", True, True))
        p = apns.build_activity_payload("update", loading, now=100, alert=True)
        self.assertEqual(p["aps"]["alert"]["body"]["loc-key"], "PUSH_GAME_LOADING_BODY", "no auto text for it")
        self.assertNotIn("sound", p["aps"]["alert"])

    def test_android_first_update_of_a_cycle_is_urgent(self):
        self.svc.devices.register(push.normalize_registration(
            {"platform": "android", "token": "f" * 140, "appState": "background"}))
        st = {"phase": "queue", "since": 1, "queue": "", "champion": "", "auto": False}
        self.svc.activity(("update", st))
        self.svc.activity(("update", dict(st, queue="Ranked Solo/Duo")))
        self.assertEqual([b.get("urgent", False) for _, b in self.relays[0].calls], [True, False])

    def test_dead_activity_token_keeps_device(self):
        self.reg(activityToken=ACT)
        self.svc.sender._relay_t = FakeRelay("https://relay.test")
        self.svc.sender._relay_t.replies = [(410, "Unregistered")]
        self.svc.activity(("update", {"phase": "queue", "since": 1, "queue": "", "champion": "", "auto": False}))
        devs = self.svc.devices.all()
        self.assertEqual((len(devs), devs[0]["activityToken"]), (1, ""))

    def test_opt_out(self):
        self.reg(activityToken=ACT, liveActivity=False)
        self.assertEqual(self.svc.activity(("update", {"phase": "queue", "since": 1})), 0)


class ActivityPayloadTest(unittest.TestCase):
    def test_start_payload(self):
        p = apns.build_activity_payload("start", {"phase": "queue"}, "PC", now=100)
        self.assertEqual(p["aps"]["attributes-type"], "KumandaActivityAttributes")
        self.assertEqual(p["aps"]["attributes"], {"host": "PC"})
        h = apns.build_activity_headers("update", "com.x", "jwt", now=100)
        self.assertEqual((h["apns-push-type"], h["apns-topic"], h["apns-priority"]),
                         ("liveactivity", "com.x.push-type.liveactivity", "5"))
        self.assertEqual(apns.build_activity_headers("update", "com.x", "jwt", now=100, urgent=True)["apns-priority"],
                         "10", "a new phase does not wait")
        self.assertEqual(apns.build_activity_headers("end", "com.x", "jwt", now=100)["apns-priority"], "10")


if __name__ == "__main__":
    unittest.main()


class RelayTlsTest(unittest.TestCase):
    """A packaged app may not see the system certificates: the relay connection uses the certifi bundle."""

    def test_relay_uses_certifi_bundle_when_available(self):
        import ssl
        from unittest import mock

        import kumanda_apns as apns
        seen = {}
        real = ssl.create_default_context

        def fake_ctx(cafile=None, **_):
            seen["cafile"] = cafile
            return real()
        with mock.patch.object(apns.ssl, "create_default_context", side_effect=fake_ctx):
            apns.RelayTransport("https://relay.test")
        try:
            import certifi
            self.assertEqual(seen["cafile"], certifi.where())
        except ImportError:
            self.assertIsNone(seen["cafile"])

    def test_context_is_passed_to_urlopen(self):
        from unittest import mock

        import kumanda_apns as apns
        ctx = object()
        t = apns.RelayTransport("https://relay.test", context=ctx)
        with mock.patch.object(apns.urllib.request, "urlopen", side_effect=apns.urllib.error.URLError("x")) as uo:
            with self.assertRaises(OSError):
                t.post("/v1/notify", {})
        self.assertIs(uo.call_args.kwargs["context"], ctx)


class DesktopStatusLiveActivityTest(unittest.TestCase):
    def test_live_activity_off_on_phone_shows_off(self):
        with tempfile.TemporaryDirectory() as d:
            svc = push.PushService(os.path.join(d, "devices.json"), os.path.join(d, "cfg.json"),
                                   relay_factory=lambda base: None, log=lambda *_: None)
            svc.devices.register(push.normalize_registration(
                {"platform": "ios", "token": "ab" * 32, "activityStartToken": "cd" * 32, "liveActivity": False}))
            self.assertFalse(svc.desktop_status()["devices"][0]["liveActivity"])


class ActivityFallbackTest(RelayServiceTest):
    """If an alerting Live Activity cannot be sent, the alert for the same event goes (the player must not miss it)."""

    def setUp(self):
        super().setUp()
        sender = self.svc.sender

        def submit(note):
            res = sender.deliver(note)
            if note.done:
                note.done(res)
        sender.submit = submit

    def calls(self):
        return [c for r in self.relays for c in r.calls]

    def test_failed_alert_activity_falls_back_to_notification(self):
        self.reg(activityToken=ACT)
        self.svc.sender._relay_t = FakeRelay("https://relay.test")
        self.svc.sender._relay_t.replies = [(400, "BadRequest"), (200, None)]
        st = {"phase": "ban", "since": 1, "queue": "", "champion": "", "auto": False,
              "deadline": int(self.svc.devices.clock()) + 25}
        self.svc.activity(("update", st))
        paths = [(p, b.get("event")) for p, b in self.svc.sender._relay_t.calls]
        self.assertEqual(paths, [("/v1/activity", "update"), ("/v1/notify", "ban_turn")])
        self.assertIn(self.svc.sender._relay_t.calls[1][1]["seconds"], (24, 25))

    def test_successful_or_quiet_updates_send_no_extra_notification(self):
        self.reg(activityToken=ACT)
        self.svc.sender._relay_t = FakeRelay("https://relay.test")
        st = {"phase": "ban", "since": 1, "queue": "", "champion": "", "auto": False}
        self.svc.activity(("update", st))  # succeeds
        self.svc.sender._relay_t.replies = [(400, "BadRequest")]
        self.svc.activity(("update", dict(st, phase="locked")))  # phase without an alert: no fallback
        self.assertEqual([p for p, _ in self.svc.sender._relay_t.calls], ["/v1/activity", "/v1/activity"])

    def test_fallback_respects_event_setting(self):
        self.reg(activityToken=ACT, events={"ready_check": False})
        self.svc.sender._relay_t = FakeRelay("https://relay.test")
        self.svc.sender._relay_t.replies = [(400, "BadRequest")]
        self.svc.activity(("update", {"phase": "found", "since": 1, "queue": "", "champion": "", "auto": False}))
        self.assertEqual([p for p, _ in self.svc.sender._relay_t.calls], ["/v1/activity"])
