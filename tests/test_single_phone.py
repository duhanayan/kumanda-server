"""One phone at a time; the phone's name on the desktop."""

import unittest
from unittest import mock

import server


def reset():
    server._phone.update(ip=None, seen=0.0, name=None, web=False)
    server._kicked.clear()


class DeviceNameTest(unittest.TestCase):
    def test_app_header(self):
        self.assertEqual(server.device_from_headers({"X-Kumanda-Device": " iPhone  11 "}), ("iPhone 11", False))

    def test_browser_user_agent(self):
        ua = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15"
        self.assertEqual(server.device_from_headers({"User-Agent": ua}), ("iPhone", True))
        self.assertEqual(server.device_from_headers({"User-Agent": "Mozilla/5.0 (Linux; Android 14)"}),
                         ("Android", True))
        self.assertEqual(server.device_from_headers({}), (None, True))


class ClaimPhoneTest(unittest.TestCase):
    def setUp(self):
        reset()

    tearDown = setUp

    def test_first_phone_connects_and_is_named(self):
        self.assertIsNone(server.claim_phone("10.0.0.2", "iPhone 11", False, now=100))
        self.assertEqual(server.connected_phone(now=105), {"name": "iPhone 11", "web": False})
        self.assertEqual(server.phone_count(now=105), 1)

    def test_second_phone_is_refused_while_first_is_active(self):
        server.claim_phone("10.0.0.2", "iPhone 11", False, now=100)
        self.assertEqual(server.claim_phone("10.0.0.3", "Pixel 8", False, now=105), "iPhone 11")
        self.assertEqual(server.connected_phone(now=105)["name"], "iPhone 11")

    def test_slot_frees_after_window(self):
        server.claim_phone("10.0.0.2", "iPhone 11", False, now=100)
        later = 100 + server.PHONE_WINDOW + 1
        self.assertIsNone(server.connected_phone(now=later))
        self.assertIsNone(server.claim_phone("10.0.0.3", "Pixel 8", False, now=later))
        self.assertEqual(server.connected_phone(now=later)["name"], "Pixel 8")

    def test_force_replaces_current_phone(self):
        server.claim_phone("10.0.0.2", "iPhone 11", False, now=100)
        self.assertIsNone(server.claim_phone("10.0.0.3", None, True, now=101, force=True))
        self.assertEqual(server.claim_phone("10.0.0.2", "iPhone 11", False, now=102), "?")

    def test_same_phone_keeps_name_on_unnamed_request(self):
        server.claim_phone("10.0.0.2", "iPhone 11", False, now=100)
        server.claim_phone("10.0.0.2", None, True, now=101)
        self.assertEqual(server.connected_phone(now=101), {"name": "iPhone 11", "web": False})

    def test_own_lan_address_is_not_a_phone(self):
        server._hosts_cache.update(at=10**12, hosts=["10.0.0.9"])
        try:
            server.claim_phone("10.0.0.2", "iPhone 11", False, now=100)
            self.assertIsNone(server.claim_phone("10.0.0.9", "Mac", True, now=101))
            self.assertEqual(server.connected_phone(now=101)["name"], "iPhone 11")
        finally:
            server._hosts_cache.update(at=0.0, hosts=[])

    def test_local_browser_is_not_a_phone(self):
        server.claim_phone("10.0.0.2", "iPhone 11", False, now=100)
        self.assertIsNone(server.claim_phone("127.0.0.1", None, True, now=101))
        self.assertEqual(server.connected_phone(now=101)["name"], "iPhone 11")


class DisconnectTest(unittest.TestCase):
    def setUp(self):
        reset()

    tearDown = setUp

    def test_disconnect_frees_slot_and_blocks_the_phone(self):
        server.claim_phone("10.0.0.2", "iPhone 11", False)
        server.disconnect_phone()
        self.assertIsNone(server.connected_phone())
        self.assertTrue(server.phone_kicked("10.0.0.2"))
        self.assertIsNone(server.claim_phone("10.0.0.3", "Pixel 8", False))

    def test_approved_takeover_kicks_old_phone_and_unblocks_new(self):
        server.claim_phone("10.0.0.2", "iPhone 11", False, now=100)
        server._kicked.add("10.0.0.3")
        server.claim_phone("10.0.0.3", None, False, now=101, force=True)
        self.assertFalse(server.phone_kicked("10.0.0.3"))
        self.assertTrue(server.phone_kicked("10.0.0.2"))

    def test_pending_requests_say_who_will_be_replaced(self):
        server.claim_phone("10.0.0.2", "iPhone 11", False)
        rid, _ = server.PAIR_REQUESTS.create("Pixel 8", "10.0.0.3")
        try:
            r = next(x for x in server.pending_pair_requests() if x["id"] == rid)
            self.assertEqual(r["replaces"], "iPhone 11")
            server.disconnect_phone()
            r = next(x for x in server.pending_pair_requests() if x["id"] == rid)
            self.assertIsNone(r["replaces"])
        finally:
            server.PAIR_REQUESTS.decide(rid, False)


class TakeoverRequestTest(unittest.TestCase):
    def test_paired_phone_gets_no_compare_code(self):
        with mock.patch.object(server, "other_phone_connected", return_value=True):
            status, body = server.pair_request_create({"device": "Pixel 8"}, "10.0.0.7", authed=True)
        try:
            self.assertEqual(status, 201)
            self.assertEqual(body["code"], "")
            self.assertTrue(body["takeover"])
            r = next(x for x in server.PAIR_REQUESTS.pending() if x["id"] == body["id"])
            self.assertTrue(r["takeover"])
        finally:
            server.PAIR_REQUESTS.decide(body["id"], False)

    def test_new_device_with_phone_connected_waits_without_code(self):
        with mock.patch.object(server, "other_phone_connected", return_value=True):
            status, body = server.pair_request_create({"device": "Pixel 8"}, "10.0.0.8")
        try:
            self.assertEqual((status, body["code"]), (201, ""))
            self.assertFalse(body["takeover"])
            self.assertNotIn("approved", body)
            self.assertTrue(any(x["id"] == body["id"] for x in server.PAIR_REQUESTS.pending()))
        finally:
            server.PAIR_REQUESTS.decide(body["id"], False)

    def test_new_device_without_phone_is_approved_at_once(self):
        with mock.patch.object(server, "other_phone_connected", return_value=False):
            status, body = server.pair_request_create({"device": "Pixel 8"}, "10.0.0.9")
        self.assertEqual((status, body.get("approved")), (201, True))
        self.assertFalse(any(x["id"] == body["id"] for x in server.PAIR_REQUESTS.pending()))
        self.assertEqual(server.PAIR_REQUESTS.status(body["id"], "10.0.0.9", lambda: "K"), {"status": "approved", "key": "K"})

    def test_disconnected_phone_is_not_approved_on_its_own(self):
        reset()
        try:
            server.claim_phone("10.0.0.20", "iPhone 11", False)
            server.disconnect_phone()
            status, body = server.pair_request_create({"device": "iPhone 11"}, "10.0.0.20")
            self.assertEqual(status, 201)
            self.assertNotIn("approved", body, "a disconnected phone needs a decision on the computer")
            self.assertTrue(any(x["id"] == body["id"] for x in server.PAIR_REQUESTS.pending()))
            self.assertEqual(server.PAIR_REQUESTS.status(body["id"], "10.0.0.20", lambda: "K")["status"], "pending")
            self.assertTrue(server.phone_kicked("10.0.0.20"))
            # Allowed on the computer: the phone gets the key and is unblocked when it collects it.
            server.PAIR_REQUESTS.decide(body["id"], True)
            self.assertEqual(server.PAIR_REQUESTS.status(body["id"], "10.0.0.20", lambda: "K"),
                             {"status": "approved", "key": "K"})
            server.claim_phone("10.0.0.20", "iPhone 11", False, force=True)
            self.assertFalse(server.phone_kicked("10.0.0.20"))
        finally:
            reset()


if __name__ == "__main__":
    unittest.main()


class SinglePushDeviceTest(unittest.TestCase):
    """Only one phone is connected at a time: only it gets notifications."""

    def setUp(self):
        import tempfile

        import kumanda_push as push
        self.push = push
        self.orig = server.PUSH
        server.PUSH = push.PushService(tempfile.mkdtemp(), log=lambda *_: None, relay=lambda: None)
        with server._phones_lock:
            server._phone.update(ip=None, seen=0.0, name=None, web=False)
            server._kicked.clear()

    def tearDown(self):
        server.PUSH = self.orig
        with server._phones_lock:
            server._phone.update(ip=None, seen=0.0, name=None, web=False)
            server._kicked.clear()

    def tokens(self):
        return [d["token"] for d in server.PUSH.devices.all()]

    def test_new_registration_drops_older_phones(self):
        for t in ("a" * 64, "b" * 64):
            self.assertEqual(server.push_register({"platform": "ios", "token": t})[0], 200)
        self.assertEqual(self.tokens(), ["b" * 64])
        server.push_register({"platform": "ios", "token": "b" * 64, "appState": "background"})  # renewal
        self.assertEqual(self.tokens(), ["b" * 64])

    def test_disconnect_clears_push_devices(self):
        server.push_register({"platform": "ios", "token": "a" * 64})
        server.claim_phone("10.0.0.2", "iPhone")
        server.disconnect_phone()
        self.assertEqual(self.tokens(), [])

    def test_replacing_phone_clears_push_devices(self):
        server.push_register({"platform": "ios", "token": "a" * 64})
        server.claim_phone("10.0.0.2", "Old")
        self.assertEqual(self.tokens(), ["a" * 64], "a request from the same phone does not clear registrations")
        server.claim_phone("10.0.0.3", "New", force=True)
        self.assertEqual(self.tokens(), [])

    def test_rotate_key_clears_push_devices(self):
        from unittest import mock
        server.push_register({"platform": "ios", "token": "a" * 64})
        with mock.patch.object(server.paths, "rotate_key", return_value="NEWKEY12"), \
                mock.patch.object(server, "ACCESS_KEY", server.ACCESS_KEY):
            server.rotate_access_key()
        self.assertEqual(self.tokens(), [])
