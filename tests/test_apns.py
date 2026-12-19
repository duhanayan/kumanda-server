"""APNs: ES256 JWT, payload/headers, configuration and sender behavior with a fake HTTP/2 transport.

No request goes to the real APNs; the key is a temporary P-256 key generated in each test.
"""
import base64
import json
import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import kumanda_apns as apns  # noqa: E402

try:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
    HAVE_CRYPTO = True
except ImportError:  # pragma: no cover
    HAVE_CRYPTO = False

TOKEN = "ab" * 32
KEY_ID, TEAM_ID = "ABC123DEFG", "TEAM456789"


def b64d(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def new_key_pem(curve=None):
    key = ec.generate_private_key(curve or ec.SECP256R1())
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption())
    return key, pem


class PayloadTest(unittest.TestCase):
    def test_ready_check_payload(self):
        p = apns.build_payload("ready_check", "192.168.1.4:8765")
        self.assertEqual(p, {
            "aps": {"alert": {"title-loc-key": "PUSH_READY_CHECK_TITLE", "loc-key": "PUSH_READY_CHECK_BODY",
                              "loc-args": []},
                    "sound": "kumanda_match.caf", "category": "READY_CHECK", "interruption-level": "time-sensitive",
                    "thread-id": "kumanda"},
            "kumanda": {"event": "ready_check", "host": "192.168.1.4:8765"}})

    def test_turn_payloads(self):
        p = apns.build_payload("ban_turn", "h:1", seconds=27)
        self.assertEqual(p["aps"]["alert"]["loc-key"], "PUSH_BAN_TURN_BODY")
        self.assertEqual(p["aps"]["alert"]["title-loc-key"], "PUSH_BAN_TURN_TITLE")
        self.assertEqual(p["aps"]["alert"]["loc-args"], ["27"])
        self.assertEqual(p["aps"]["category"], "TURN")
        self.assertEqual(p["aps"]["sound"], "kumanda_ban.caf")
        p = apns.build_payload("pick_turn", "h:1", auto=True, seconds=27)
        self.assertEqual(p["aps"]["sound"], "kumanda_pick.caf")
        self.assertEqual(p["aps"]["alert"]["loc-key"], "PUSH_PICK_TURN_BODY_AUTO")
        self.assertEqual(p["aps"]["alert"]["loc-args"], [])
        self.assertEqual(apns.build_payload("ready_check", "h", auto=True)["aps"]["alert"]["loc-key"],
                         "PUSH_READY_CHECK_BODY_AUTO")
        self.assertEqual(apns.build_payload("ban_turn", "h", auto=True)["aps"]["alert"]["loc-key"],
                         "PUSH_BAN_TURN_BODY_AUTO")

    def test_test_payload(self):
        p = apns.build_payload("push_test", "h")
        self.assertEqual(p["aps"]["alert"]["title-loc-key"], "PUSH_TEST_TITLE")
        self.assertEqual(p["aps"]["alert"]["loc-key"], "PUSH_TEST_BODY")
        self.assertNotIn("category", p["aps"])

    def test_all_contract_loc_keys_present(self):
        keys = {k for v in apns.LOC.values() for k in v}
        self.assertEqual(keys, {
            "PUSH_READY_CHECK_TITLE", "PUSH_READY_CHECK_BODY", "PUSH_READY_CHECK_BODY_AUTO", "PUSH_BAN_TURN_TITLE",
            "PUSH_BAN_TURN_BODY", "PUSH_PICK_TURN_TITLE", "PUSH_PICK_TURN_BODY", "PUSH_PICK_TURN_BODY_AUTO",
            "PUSH_BAN_TURN_BODY_AUTO", "PUSH_TEST_TITLE", "PUSH_TEST_BODY", "PUSH_GAME_START_TITLE",
            "PUSH_GAME_START_BODY"})

    def test_start_payload_carries_a_silent_alert(self):
        state = {"phase": "queue", "since": 1, "queue": "", "champion": "", "auto": False}
        aps = apns.build_activity_payload("start", state, "PC", now=100)["aps"]
        self.assertEqual(aps["alert"], {"title": {"loc-key": "PUSH_TEST_TITLE"}, "body": ""})
        self.assertNotIn("sound", aps["alert"])
        # a phase alert wins over the generic one; updates get no generic alert
        found = dict(state, phase="found", deadline=110)
        aps = apns.build_activity_payload("start", found, "PC", now=100, alert=True)["aps"]
        self.assertEqual(aps["alert"]["title"], {"loc-key": "PUSH_READY_CHECK_TITLE"})
        self.assertNotIn("alert", apns.build_activity_payload("update", state, now=100)["aps"])

    def test_game_start_payload(self):
        p = apns.build_payload("game_start", "10.0.0.2:8765", auto=True)["aps"]
        self.assertEqual(p["alert"], {"title-loc-key": "PUSH_GAME_START_TITLE", "loc-key": "PUSH_GAME_START_BODY",
                                      "loc-args": []})
        self.assertEqual((p["sound"], p["interruption-level"]), ("default", "active"))
        self.assertNotIn("category", p)

    def test_headers(self):
        h = apns.build_headers("ready_check", "1800000001", "com.duhanayan.kumanda", "JWT", 15, now=1800000001)
        self.assertEqual(h, {
            "authorization": "bearer JWT", "apns-push-type": "alert", "apns-priority": "10",
            "apns-topic": "com.duhanayan.kumanda", "apns-collapse-id": "ready_check-1800000001",
            "apns-expiration": "1800000016"})

    def test_dead_token(self):
        self.assertTrue(apns.is_dead_token(410, "Unregistered"))
        self.assertTrue(apns.is_dead_token(400, "BadDeviceToken"))
        self.assertFalse(apns.is_dead_token(400, "BadCollapseId"))
        self.assertFalse(apns.is_dead_token(403, "InvalidProviderToken"))


@unittest.skipUnless(HAVE_CRYPTO, "cryptography not installed")
class JwtTest(unittest.TestCase):
    def test_jwt_structure_and_signature(self):
        key, pem = new_key_pem()
        jwt = apns.make_jwt(apns.load_private_key(pem), KEY_ID, TEAM_ID, iat=1800000000)
        h, c, sig = jwt.split(".")
        self.assertEqual(json.loads(b64d(h)), {"alg": "ES256", "kid": KEY_ID})
        self.assertEqual(json.loads(b64d(c)), {"iss": TEAM_ID, "iat": 1800000000})
        raw = b64d(sig)
        self.assertEqual(len(raw), 64)  # JOSE r||s, not DER
        der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
        key.public_key().verify(der, f"{h}.{c}".encode(), ec.ECDSA(hashes.SHA256()))
        with self.assertRaises(InvalidSignature):
            key.public_key().verify(der, f"{h}.{c}x".encode(), ec.ECDSA(hashes.SHA256()))

    def test_rejects_wrong_keys(self):
        with self.assertRaises(ValueError):
            apns.load_private_key(b"-----BEGIN PRIVATE KEY-----\nnope\n-----END PRIVATE KEY-----\n")
        _, pem384 = new_key_pem(ec.SECP384R1())
        with self.assertRaises(ValueError):
            apns.load_private_key(pem384)

    def test_token_cache(self):
        _, pem = new_key_pem()
        key = apns.load_private_key(pem)
        now = [1000.0]
        cache = apns.TokenCache(clock=lambda: now[0])
        t1 = cache.get(key, KEY_ID, TEAM_ID)
        now[0] += 40 * 60
        self.assertEqual(cache.get(key, KEY_ID, TEAM_ID), t1)
        now[0] += 6 * 60  # 46 min: renewed (≤ 50 min)
        t2 = cache.get(key, KEY_ID, TEAM_ID)
        self.assertNotEqual(t1, t2)
        # force (ExpiredProviderToken): new signature (ECDSA is randomized)
        t3 = cache.get(key, KEY_ID, TEAM_ID, force=True)
        self.assertNotEqual(t3, t2)
        self.assertEqual(cache.get(key, KEY_ID, TEAM_ID), t3)
        self.assertNotEqual(cache.get(key, "OTHERKEYID", TEAM_ID), t2)


@unittest.skipUnless(HAVE_CRYPTO, "cryptography not installed")
class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.cfg = apns.ApnsConfig(self.dir)
        _, self.pem = new_key_pem()

    def test_save_and_load(self):
        self.assertFalse(self.cfg.is_set())
        self.assertIsNone(self.cfg.credentials())
        s = self.cfg.save("abc123defg", " TEAM456789 ", self.pem.decode())
        self.assertEqual(s, {"keyId": KEY_ID, "teamId": TEAM_ID, "hasKey": True})
        key_file = os.path.join(self.dir, apns.KEY_COPY_NAME)
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(os.stat(key_file).st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.dir, apns.CONFIG_NAME)).st_mode), 0o600)
        with open(os.path.join(self.dir, apns.CONFIG_NAME)) as f:
            stored = json.load(f)
        self.assertEqual(set(stored), {"keyId", "teamId", "keyPath"})
        self.assertNotIn("PRIVATE", json.dumps(stored))
        key, kid, tid = self.cfg.credentials()
        self.assertEqual((kid, tid), (KEY_ID, TEAM_ID))
        # Change only the ids: the key stays
        self.cfg.save("ZZZ123DEFG", TEAM_ID)
        self.assertEqual(self.cfg.summary()["keyId"], "ZZZ123DEFG")
        self.cfg.clear()
        self.assertFalse(self.cfg.is_set())
        self.assertFalse(os.path.exists(key_file))

    def test_validation(self):
        for kid, tid in (("short", TEAM_ID), (KEY_ID, "with-dash!"), ("", "")):
            with self.assertRaises(apns.ConfigError) as cm:
                self.cfg.save(kid, tid, self.pem)
            self.assertEqual(cm.exception.code, "PUSH_BAD_IDS")
        with self.assertRaises(apns.ConfigError) as cm:
            self.cfg.save(KEY_ID, TEAM_ID, b"garbage")
        self.assertEqual(cm.exception.code, "PUSH_BAD_KEY_FILE")
        with self.assertRaises(apns.ConfigError) as cm:
            self.cfg.save(KEY_ID, TEAM_ID)
        self.assertEqual(cm.exception.code, "PUSH_NEED_KEY_FILE")

    def test_save_from_file(self):
        src = os.path.join(tempfile.mkdtemp(), "AuthKey_ABC123DEFG.p8")
        with open(src, "wb") as f:
            f.write(self.pem)
        self.cfg.save_from_file(src, KEY_ID, TEAM_ID)
        self.assertTrue(self.cfg.is_set())
        with self.assertRaises(apns.ConfigError):
            self.cfg.save_from_file(src + ".missing", KEY_ID, TEAM_ID)

    def test_moved_data_dir_finds_local_copy(self):
        self.cfg.save(KEY_ID, TEAM_ID, self.pem)
        path = os.path.join(self.dir, apns.CONFIG_NAME)
        with open(path) as f:
            d = json.load(f)
        d["keyPath"] = "/nonexistent/apns_key.p8"
        with open(path, "w") as f:
            json.dump(d, f)
        self.assertTrue(self.cfg.is_set())


class FakeTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.closed = False

    def post(self, url, headers, body):
        self.calls.append((url, headers, json.loads(body)))
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    def close(self):
        self.closed = True


@unittest.skipUnless(HAVE_CRYPTO, "cryptography not installed")
class SenderTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.cfg = apns.ApnsConfig(self.dir)
        key, pem = new_key_pem()
        self.public = key.public_key()
        self.cfg.save(KEY_ID, TEAM_ID, pem)
        self.dead, self.logs, self.sleeps = [], [], []

    def sender(self, responses):
        self.transport = FakeTransport(responses)
        return apns.ApnsSender(self.cfg, on_dead_token=self.dead.append, transport_factory=lambda: self.transport,
                               clock=lambda: 1800000000, sleep=self.sleeps.append, log=self.logs.append,
                               relay=lambda: None)

    def note(self, env="sandbox", event="ready_check", **kw):
        dev = {"token": TOKEN, "env": env, "bundleId": "com.duhanayan.kumanda", "name": "iPhone"}
        return apns.Notification(dev, event, "42", "192.168.1.4:8765", **kw)

    def test_200(self):
        s = self.sender([(200, None)])
        res = s.deliver(self.note(expires_in=15))
        self.assertEqual(res, {"ok": True, "status": 200, "reason": None})
        url, headers, body = self.transport.calls[0]
        self.assertEqual(url, f"https://api.sandbox.push.apple.com/3/device/{TOKEN}")
        self.assertEqual(headers["apns-topic"], "com.duhanayan.kumanda")
        self.assertEqual(headers["apns-collapse-id"], "ready_check-42")
        self.assertEqual(headers["apns-expiration"], "1800000015")
        self.assertTrue(headers["authorization"].startswith("bearer "))
        self.assertEqual(body["kumanda"], {"event": "ready_check", "host": "192.168.1.4:8765"})
        self.assertEqual(s.last_ok, 1800000000)
        self.assertIsNone(s.last_error)
        # Production goes to a different host
        s = self.sender([(200, None)])
        s.deliver(self.note(env="production"))
        self.assertTrue(self.transport.calls[0][0].startswith("https://api.push.apple.com/3/device/"))

    def test_410_removes_device(self):
        s = self.sender([(410, "Unregistered")])
        res = s.deliver(self.note())
        self.assertFalse(res["ok"])
        self.assertTrue(res["removed"])
        self.assertEqual(self.dead, [TOKEN])

    def test_400_bad_device_token_removes_device(self):
        s = self.sender([(400, "BadDeviceToken")])
        s.deliver(self.note())
        self.assertEqual(self.dead, [TOKEN])

    def test_403_is_surfaced(self):
        s = self.sender([(403, "InvalidProviderToken")])
        res = s.deliver(self.note())
        self.assertEqual(res, {"ok": False, "status": 403, "reason": "InvalidProviderToken"})
        self.assertEqual(s.last_error, {"status": 403, "reason": "InvalidProviderToken", "time": 1800000000})
        self.assertEqual(self.dead, [])
        self.assertEqual(len(self.transport.calls), 1)  # no pointless retry on an auth error
        self.assertTrue(any("403" in line for line in self.logs))

    def test_403_expired_token_refreshes_once(self):
        s = self.sender([(403, "ExpiredProviderToken"), (200, None)])
        self.assertTrue(s.deliver(self.note())["ok"])
        self.assertEqual(len(self.transport.calls), 2)

    def test_transient_errors_retry_once(self):
        s = self.sender([(503, "ServiceUnavailable"), (200, None)])
        self.assertTrue(s.deliver(self.note())["ok"])
        self.assertEqual(self.sleeps, [apns.ApnsSender.RETRY_DELAY])
        s = self.sender([OSError("ConnectError"), OSError("ConnectError")])
        res = s.deliver(self.note())
        self.assertFalse(res["ok"])
        self.assertEqual(len(self.transport.calls), 2)
        self.assertTrue(self.transport.closed)

    def test_jwt_in_header_verifies(self):
        s = self.sender([(200, None)])
        s.deliver(self.note())
        jwt = self.transport.calls[0][1]["authorization"].split(" ", 1)[1]
        h, c, sig = jwt.split(".")
        raw = b64d(sig)
        der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
        self.public.verify(der, f"{h}.{c}".encode(), ec.ECDSA(hashes.SHA256()))

    def test_not_configured(self):
        self.cfg.clear()
        s = self.sender([])
        self.assertEqual(s.deliver(self.note())["reason"], "NotConfigured")

    def test_submit_runs_in_background(self):
        import threading
        s = self.sender([(200, None)])
        done = threading.Event()
        got = []
        note = self.note(done=lambda r: (got.append(r), done.set()))
        self.assertTrue(s.submit(note))
        self.assertTrue(done.wait(5))
        self.assertTrue(got[0]["ok"])


class ConfigReadCacheTest(unittest.TestCase):
    def test_config_file_is_parsed_only_when_it_changes(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = apns.ApnsConfig(d)
            self.assertEqual(cfg.read(), {})
            with open(cfg.path, "w") as f:
                json.dump({"keyId": "A"}, f)
            with mock.patch("builtins.open", wraps=open) as opened:
                self.assertEqual(cfg.read(), {"keyId": "A"})
                self.assertEqual(cfg.read(), {"keyId": "A"})
                self.assertEqual(opened.call_count, 1)
            with open(cfg.path, "w") as f:
                json.dump({"keyId": "BB"}, f)
            self.assertEqual(cfg.read(), {"keyId": "BB"}, "a change is seen")
            cfg.read()["keyId"] = "changed by a caller"
            self.assertEqual(cfg.read(), {"keyId": "BB"})

    def test_is_set_is_kept_for_a_while_and_dropped_on_clear(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = apns.ApnsConfig(d)
            with mock.patch.object(cfg, "summary", return_value={"keyId": "A", "teamId": "B", "hasKey": True}) as summ:
                self.assertTrue(cfg.is_set())
                self.assertTrue(cfg.is_set())
                self.assertEqual(summ.call_count, 1)
            cfg.clear()
            self.assertFalse(cfg.is_set())


if __name__ == "__main__":
    unittest.main()
