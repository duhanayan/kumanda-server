"""Static client data (champions, spells, runes, chat id...): dropped for a new client, empty reads not kept."""

import os
import sys
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server  # noqa: E402


class FakeLcu:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def get(self, path, timeout=5):
        self.calls.append(path)
        value = self.routes.get(path)
        return value() if callable(value) else value


class StaticDataTest(unittest.TestCase):
    def setUp(self):
        server.forget_static_data()
        self.addCleanup(server.forget_static_data)

    def test_game_version_is_read_once_per_client(self):
        fake = FakeLcu({"/system/v1/builds": {"version": "15.24.712.1234"}})
        with mock.patch.object(server, "lcu", fake):
            self.assertEqual(server.game_version(), "15.24.712.1234")
            self.assertEqual(server.game_version(), "15.24.712.1234")
            self.assertEqual(fake.calls, ["/system/v1/builds"])
            server.forget_static_data()  # a patch restarts the client
            fake.routes["/system/v1/builds"] = {"version": "16.1.1.1"}
            self.assertEqual(server.game_version(), "16.1.1.1")

    def test_game_version_without_client_answer_is_empty(self):
        with mock.patch.object(server, "lcu", FakeLcu({})):
            self.assertEqual(server.game_version(), "")

    def test_empty_spell_list_is_not_kept(self):
        fake = FakeLcu({"/lol-game-data/assets/v1/summoner-spells.json": None})
        with mock.patch.object(server, "lcu", fake):
            self.assertEqual(server.all_spells(), [])  # client still starting
            self.assertEqual(server.all_spells(), [], "a second read soon after is answered from the short miss")
            self.assertEqual(len(fake.calls), 1)
            with mock.patch.object(server.time, "monotonic", return_value=server.time.monotonic() + 60):
                fake.routes["/lol-game-data/assets/v1/summoner-spells.json"] = [{"id": 4, "name": "Flash"}]
                self.assertEqual(server.all_spells(), [{"id": 4, "name": "Flash"}])
            self.assertEqual(server.all_spells(), [{"id": 4, "name": "Flash"}])
            self.assertEqual(len(fake.calls), 2)

    def test_missing_chat_id_is_not_kept_forever(self):
        fake = FakeLcu({"/lol-chat/v1/me": {}})
        with mock.patch.object(server, "lcu", fake):
            self.assertIsNone(server.my_chat_id())
            server._static_misses.clear()  # the short miss is over
            fake.routes["/lol-chat/v1/me"] = {"pid": "me@pvp.net"}
            self.assertEqual(server.my_chat_id(), "me@pvp.net")

    def test_new_client_drops_static_data(self):
        fake = FakeLcu({"/lol-chat/v1/me": {"pid": "old@pvp.net"}, "/riotclient/region-locale": {"locale": "tr_TR"}})
        with mock.patch.object(server, "lcu", fake):
            self.assertEqual(server.my_chat_id(), "old@pvp.net")
            self.assertEqual(server.client_locale(), "tr_TR")
            server._cache["icons"].put("/x.png", b"png")
            fake.routes.update({"/lol-chat/v1/me": {"pid": "new@pvp.net"}, "/riotclient/region-locale": {"locale": "en_US"}})
            self.assertEqual(server.my_chat_id(), "old@pvp.net")  # kept while the same client runs
            server.forget_static_data()  # what lcu.on_new_client does
            self.assertEqual(server.my_chat_id(), "new@pvp.net")
            self.assertEqual(server.client_locale(), "en_US")
            self.assertEqual(server._cache["icons"].get("/x.png"), b"png", "images are kept")

    def test_lcu_reports_a_new_client_only_when_port_or_password_changes(self):
        lcu = server.LCU()
        seen = []
        lcu.on_new_client = lambda: seen.append(1)
        found = [(50000, "a")]
        with mock.patch.object(lcu, "discover", side_effect=lambda: found[0]), \
                mock.patch.object(lcu, "_exchange", return_value=(200, b"1")), \
                mock.patch.object(server, "_note_lcu"):
            lcu.request("GET", "/x")
            self.assertEqual(seen, [1])
            lcu._forget()  # a dropped connection to the same client
            lcu.request("GET", "/x")
            self.assertEqual(seen, [1], "the same client again is not a new client")
            lcu._forget()
            found[0] = (50001, "b")  # the client restarted
            lcu.request("GET", "/x")
            self.assertEqual(seen, [1, 1])

    def test_fetch_started_before_a_new_client_does_not_store_old_data(self):
        started, release = threading.Event(), threading.Event()

        def slow():
            started.set()
            release.wait(2)
            return {"pid": "old@pvp.net"}

        fake = FakeLcu({"/lol-chat/v1/me": slow})
        with mock.patch.object(server, "lcu", fake):
            t = threading.Thread(target=server.my_chat_id)
            t.start()
            started.wait(2)
            server.forget_static_data()
            release.set()
            t.join(2)
            self.assertNotIn("chat_me", server._cache)

    def test_slow_fetch_of_one_key_does_not_block_another(self):
        started, release = threading.Event(), threading.Event()

        def slow():
            started.set()
            release.wait(2)
            return [{"id": 4, "name": "Flash"}]

        fake = FakeLcu({"/lol-game-data/assets/v1/summoner-spells.json": slow,
                        "/riotclient/region-locale": {"locale": "tr_TR"}})
        with mock.patch.object(server, "lcu", fake):
            t = threading.Thread(target=server.all_spells)
            t.start()
            try:
                self.assertTrue(started.wait(2))
                done = []
                other = threading.Thread(target=lambda: done.append(server.client_locale()))
                other.start()
                other.join(1)
                self.assertEqual(done, ["tr_TR"], "the locale must not wait for the spell fetch")
            finally:
                release.set()
                t.join(2)


if __name__ == "__main__":
    unittest.main()
