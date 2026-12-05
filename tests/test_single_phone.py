"""Aynı anda tek telefon; masaüstünde telefonun adı."""

import unittest

import server


def reset():
    server._phone.update(ip=None, seen=0.0, name=None, web=False)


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


if __name__ == "__main__":
    unittest.main()
