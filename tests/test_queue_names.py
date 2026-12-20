"""Mode names in the phone's language (CommunityDragon), the client's names as fallback."""

import threading
import unittest
from unittest import mock

import kumanda_queue_names as qn
import server


class RiotLocaleTest(unittest.TestCase):
    def test_tags(self):
        self.assertEqual(qn.riot_locale("tr"), "tr_tr")
        self.assertEqual(qn.riot_locale("tr_TR"), "tr_tr")
        self.assertEqual(qn.riot_locale("zh_TW"), "zh_tw")
        self.assertEqual(qn.riot_locale("zh"), "zh_cn")
        self.assertEqual(qn.riot_locale("es_MX"), "es_mx")
        self.assertEqual(qn.riot_locale("pt"), "pt_br")
        self.assertEqual(qn.riot_locale("en_US"), "default")
        self.assertEqual(qn.riot_locale("en"), "default")
        self.assertEqual(qn.riot_locale("de-DE"), "de_de")
        self.assertIsNone(qn.riot_locale("xx"))
        self.assertIsNone(qn.riot_locale(None))

    def test_parse(self):
        data = [{"id": 480, "name": "Tam Gaz", "description": "Tam Gaz"},
                {"id": 400, "name": "Normal", "description": "Sıralı Seçim"},
                {"id": 4310, "name": "", "shortName": "Classic", "description": "Classic 5'e 5"},
                {"id": "x"}, {"id": 1, "description": "  "}]
        self.assertEqual(qn.parse(data), {480: "Tam Gaz", 400: "Sıralı Seçim", 4310: "Classic 5'e 5"})
        self.assertEqual(qn.parse({"7": {"id": 7, "name": "A"}}), {7: "A"})


class QueueNamesCacheTest(unittest.TestCase):
    def test_waits_once_then_caches(self):
        calls = []
        cache = qn.QueueNames(fetcher=lambda loc: calls.append(loc) or {420: "Dereceli Tek/Çift"})
        self.assertEqual(cache.get("tr_tr", wait=2), {420: "Dereceli Tek/Çift"})
        self.assertEqual(cache.get("tr_tr"), {420: "Dereceli Tek/Çift"})
        self.assertEqual(calls, ["tr_tr"])

    def test_non_blocking_returns_none_until_ready(self):
        gate = threading.Event()
        cache = qn.QueueNames(fetcher=lambda loc: gate.wait(2) and {420: "X"})
        self.assertIsNone(cache.get("tr_tr"))
        gate.set()
        self.assertEqual(cache.get("tr_tr", wait=2), {420: "X"})

    def test_failure_is_retried_later(self):
        now = [0.0]
        calls = []

        def boom(loc):
            calls.append(loc)
            raise OSError("offline")

        cache = qn.QueueNames(fetcher=boom, clock=lambda: now[0])
        self.assertIsNone(cache.get("tr_tr", wait=2))
        self.assertIsNone(cache.get("tr_tr", wait=2))
        self.assertEqual(len(calls), 1)
        now[0] = qn.RETRY_AFTER + 1
        cache.get("tr_tr", wait=2)
        self.assertEqual(len(calls), 2)


class ServerNamesTest(unittest.TestCase):
    QUEUES = [{"id": 480, "name": "Swiftplay", "group": "Normal", "groupCode": "normal"}]

    def run_with(self, lang, client="en_US", names=None):
        token = server._request_lang.set(lang)
        try:
            with mock.patch.object(server, "queues", return_value=self.QUEUES), \
                    mock.patch.object(server, "client_locale", return_value=client), \
                    mock.patch.object(server.QUEUE_NAMES, "get", return_value=names) as get:
                return server.mode_list()[0]["name"], server.queue_label(480)[0], get
        finally:
            server._request_lang.reset(token)

    def test_no_custom_only_list_before_client_queues_load(self):
        # Client just started: no matchmade queues yet. Customs alone would be kept by the phone as the full list.
        with mock.patch.object(server, "queues", return_value=[]):
            self.assertEqual(server.mode_list(), [])
        with mock.patch.object(server, "queues", return_value=self.QUEUES), \
                mock.patch.object(server, "localized_queue_names", return_value={}):
            modes = server.mode_list()
        self.assertEqual(modes[0]["id"], 480)
        self.assertTrue(any(m.get("custom") == "practice" for m in modes))

    def test_phone_language_names(self):
        mode, label, get = self.run_with("tr", names={480: "Tam Gaz"})
        self.assertEqual((mode, label), ("Tam Gaz", "Tam Gaz"))
        get.assert_called_with("tr_tr", wait=0.0)

    def test_same_language_as_client_skips_fetch(self):
        mode, label, get = self.run_with("en_US")
        self.assertEqual((mode, label), ("Swiftplay", "Swiftplay"))
        get.assert_not_called()

    def test_names_unavailable_falls_back_to_client(self):
        mode, label, _ = self.run_with("tr", names=None)
        self.assertEqual((mode, label), ("Swiftplay", "Swiftplay"))

    def test_no_language_header(self):
        mode, _, get = self.run_with(None)
        self.assertEqual(mode, "Swiftplay")
        get.assert_not_called()


if __name__ == "__main__":
    unittest.main()
