"""Client access layer: connection reuse, short-lived GET cache, single-flight discovery scan."""

import http.client
import os
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server  # noqa: E402

PHASE = "/lol-gameflow/v1/gameflow-phase"
ME = "/lol-summoner/v1/current-summoner"
OTHER = "/lol-chat/v1/friends"  # a path not in the cache table


class FakeResponse:
    def __init__(self, status, body, will_close=False):
        self.status, self._body, self.will_close = status, body, will_close

    def read(self):
        return self._body


class FakeConn:
    """Stand-in for http.client.HTTPSConnection: returns the next result in the script."""
    made = []
    script = []  # per request: response | exception | ("stale", response): fine on first use, broken after

    def __init__(self, host, port, context=None, timeout=None):
        self.host, self.port, self.timeout = host, port, timeout
        self.sock, self.closed, self.requests, self.dead = None, False, [], False
        FakeConn.made.append(self)

    def connect(self):
        self.sock = mock.Mock()

    def request(self, method, path, body=None, headers=None):
        if self.dead:
            raise ConnectionResetError("stale")
        self.requests.append((method, path, body, dict(headers or {})))

    def getresponse(self):
        item = FakeConn.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    def close(self):
        self.closed = True


def ok(body=b'"Lobby"', status=200, **kw):
    return FakeResponse(status, body, **kw)


class LcuAccessTest(unittest.TestCase):
    def setUp(self):
        FakeConn.made, FakeConn.script = [], []
        p = mock.patch.object(server.http.client, "HTTPSConnection", FakeConn)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(server, "_note_lcu")
        p.start()
        self.addCleanup(p.stop)
        self.lcu = server.LCU()
        self.found = (50000, "tok")
        p = mock.patch.object(self.lcu, "discover", side_effect=lambda: self.found)
        self.discover = p.start()
        self.addCleanup(p.stop)

    def test_get_reuses_connection(self):
        FakeConn.script = [ok(b"[1]"), ok(b"[2]")]
        self.assertEqual(self.lcu.request("GET", OTHER), (200, [1]))
        self.assertEqual(self.lcu.request("GET", OTHER), (200, [2]))
        self.assertEqual(len(FakeConn.made), 1, "the second GET must reuse the connection")
        self.assertEqual(FakeConn.made[0].requests[0][3]["Authorization"], self.lcu.auth)
        self.assertEqual(self.discover.call_count, 1)

    def test_connection_closed_by_client_is_not_reused(self):
        FakeConn.script = [ok(b"[1]", will_close=True), ok(b"[2]")]
        self.lcu.request("GET", OTHER)
        self.lcu.request("GET", OTHER)
        self.assertEqual(len(FakeConn.made), 2)
        self.assertTrue(FakeConn.made[0].closed)

    def test_commands_never_reuse_and_never_repeat(self):
        FakeConn.script = [ok(b"[1]"), ok(b"null", 204), ok(b"[2]")]
        self.lcu.request("GET", OTHER)
        self.assertEqual(self.lcu.request("POST", "/lol-lobby/v2/lobby", {"queueId": 440})[0], 204)
        self.assertEqual(len(FakeConn.made), 2, "the command must go on a new connection")
        self.assertTrue(FakeConn.made[1].closed)
        self.assertEqual(FakeConn.made[1].requests[0][2], b'{"queueId": 440}')
        self.assertEqual(FakeConn.made[1].requests[0][3]["Content-Type"], "application/json")
        # if the connection drops mid-command, it is NOT sent twice; the client is looked up again and tried once
        self.found = None
        FakeConn.script = [ConnectionResetError("gone")]
        with self.assertRaises(server.LCUOffline):
            self.lcu.request("POST", "/lol-lobby/v2/lobby/matchmaking/search")
        self.assertEqual(len(FakeConn.made[-1].requests), 1)

    def test_command_that_may_have_been_sent_is_not_repeated_to_a_running_client(self):
        FakeConn.script = [ConnectionResetError("reset after send"), ok(b"null", 204)]
        with self.assertRaises(server.LCUOffline):
            self.lcu.request("POST", "/lol-lobby/v2/lobby/invitations", [{"toSummonerId": 1}])
        sent = [r for c in FakeConn.made for r in c.requests]
        self.assertEqual(len(sent), 1, "the client is still running but the command must not go out twice")

    def test_command_whose_connection_failed_is_retried(self):
        real = FakeConn.connect
        fails = [ConnectionRefusedError("not yet")]

        def connect(conn):
            if fails:
                raise fails.pop()
            real(conn)

        FakeConn.script = [ok(b"null", 204)]
        with mock.patch.object(FakeConn, "connect", connect):
            self.assertEqual(self.lcu.request("POST", "/lol-lobby/v2/lobby/matchmaking/search")[0], 204)
        self.assertEqual(sum(len(c.requests) for c in FakeConn.made), 1)

    def test_stale_pooled_connection_retried_once_on_fresh(self):
        FakeConn.script = [ok(b"[1]"), ok(b"[2]")]
        self.lcu.request("GET", OTHER)
        FakeConn.made[0].dead = True  # the client closed it while idle
        self.assertEqual(self.lcu.request("GET", OTHER), (200, [2]))
        self.assertEqual(len(FakeConn.made), 2)
        self.assertTrue(FakeConn.made[0].closed)
        self.assertEqual(self.lcu.port, 50000, "a stale connection does not mean the client closed")

    def test_stale_reply_on_pooled_connection(self):
        FakeConn.script = [ok(b"[1]"), http.client.RemoteDisconnected("eof"), ok(b"[2]")]
        self.lcu.request("GET", OTHER)
        self.assertEqual(self.lcu.request("GET", OTHER), (200, [2]))

    def test_idle_too_long_is_dropped(self):
        FakeConn.script = [ok(b"[1]"), ok(b"[2]")]
        self.lcu.request("GET", OTHER)
        with mock.patch.object(server, "LCU_POOL_IDLE", 0):
            self.lcu.request("GET", OTHER)
        self.assertEqual(len(FakeConn.made), 2)
        self.assertTrue(FakeConn.made[0].closed)

    def test_pool_is_bounded(self):
        conns = [FakeConn("127.0.0.1", 50000) for _ in range(server.LCU_POOL_MAX + 2)]
        self.lcu.port = 50000
        for c in conns:
            self.lcu._give(50000, c)
        self.assertEqual(len(self.lcu._pool), server.LCU_POOL_MAX)
        self.assertEqual(sum(c.closed for c in conns), 2)

    def test_timeout_is_504_and_keeps_port(self):
        FakeConn.script = [TimeoutError()]
        self.assertEqual(self.lcu.request("GET", OTHER), (504, None))
        self.assertEqual(self.lcu.port, 50000)
        self.assertTrue(FakeConn.made[0].closed)

    def test_refused_twice_is_offline_and_rediscovers(self):
        FakeConn.script = [ConnectionRefusedError(), ConnectionRefusedError()]
        with self.assertRaises(server.LCUOffline):
            self.lcu.request("GET", OTHER)
        self.assertEqual(self.discover.call_count, 2)
        self.assertIsNone(self.lcu.port)

    def test_401_rediscovers_once(self):
        FakeConn.script = [ok(b"{}", 401), ok(b"[3]")]
        self.assertEqual(self.lcu.request("GET", OTHER), (200, [3]))
        self.assertEqual(self.discover.call_count, 2)
        FakeConn.script = [ok(b'{"m":1}', 401), ok(b'{"m":2}', 401)]
        self.assertEqual(self.lcu.request("GET", OTHER), (401, {"m": 2}))

    def test_error_status_and_raw(self):
        FakeConn.script = [ok(b'{"errorCode":"X"}', 404), ok(b"\x89PNG")]
        self.assertEqual(self.lcu.request("GET", OTHER), (404, {"errorCode": "X"}))
        self.assertEqual(self.lcu.request("GET", "/x.png", raw=True), (200, b"\x89PNG"))
        FakeConn.script = [ok(b'{"errorCode":"X"}', 404)]
        self.assertIsNone(self.lcu.get(OTHER))

    # ----- short-lived GET cache -----
    def test_listed_path_cached_briefly(self):
        FakeConn.script = [ok(b'"Lobby"'), ok(b'"Matchmaking"')]
        self.assertEqual(self.lcu.get(PHASE), "Lobby")
        self.assertEqual(self.lcu.get(PHASE), "Lobby")
        self.assertEqual(len(FakeConn.script), 1, "ikinci okuma istemciye gitmemeli")
        with mock.patch.dict(server.LCU_CACHE_TTL, {PHASE: 0.01}):
            time.sleep(0.03)
            self.assertEqual(self.lcu.get(PHASE), "Matchmaking")

    def test_cached_value_is_a_fresh_object_each_time(self):
        FakeConn.script = [ok(b'{"members": [1]}')]
        a = self.lcu.get("/lol-lobby/v2/lobby")
        a["members"].append(2)
        self.assertEqual(self.lcu.get("/lol-lobby/v2/lobby"), {"members": [1]})

    def test_command_clears_cache(self):
        FakeConn.script = [ok(b'"Lobby"'), ok(b"null", 204), ok(b'"Matchmaking"')]
        self.assertEqual(self.lcu.get(PHASE), "Lobby")
        self.lcu.request("POST", "/lol-lobby/v2/lobby/matchmaking/search")
        self.assertEqual(self.lcu.get(PHASE), "Matchmaking")

    def test_read_started_before_a_command_does_not_store_a_stale_answer(self):
        real = self.lcu._exchange

        def slow_read(port, method, path, data, timeout):
            result = real(port, method, path, data, timeout)
            if method == "GET":
                self.lcu.clear_cache()  # a command finished while this read was in flight
            return result

        FakeConn.script = [ok(b'"Lobby"'), ok(b'"Matchmaking"')]
        with mock.patch.object(self.lcu, "_exchange", slow_read):
            self.assertEqual(self.lcu.get(PHASE), "Lobby")
        self.assertEqual(self.lcu.get(PHASE), "Matchmaking", "the in-flight answer was not cached")

    def test_event_drops_the_cached_read(self):
        FakeConn.script = [ok(b'"Lobby"'), ok(b'"Matchmaking"')]
        self.assertEqual(self.lcu.get(PHASE), "Lobby")
        self.lcu.invalidate("/lol-gameflow/v1/gameflow-phase")
        self.assertEqual(self.lcu.get(PHASE), "Matchmaking", "an event within the 0.3 s window is not hidden")

    def test_event_invalidated_paths_are_cached_only_with_the_stream(self):
        pages = "/lol-perks/v1/pages"
        FakeConn.script = [ok(b"[1]"), ok(b"[2]")]
        self.assertEqual(self.lcu.get(pages), [1])
        self.assertEqual(self.lcu.get(pages), [2], "without the stream: not cached, as before")
        self.lcu.live = lambda: True
        FakeConn.script = [ok(b"[3]"), ok(b"[4]"), ok(b"[5]")]
        self.assertEqual(self.lcu.get(pages), [3])
        self.assertEqual(self.lcu.get(pages), [3], "with the stream: kept until the client reports a change")
        self.lcu.invalidate("/lol-perks/v1/currentpage")
        self.assertEqual(self.lcu.get(pages), [4])
        self.lcu.invalidate("/lol-chat/v1/friends/x")
        self.assertEqual(self.lcu.get(pages), [4], "an unrelated event changes nothing")

    def test_command_keeps_the_players_own_info(self):
        FakeConn.script = [ok(b'{"gameName": "Me"}'), ok(b"null", 204)]
        self.assertEqual(self.lcu.get(ME), {"gameName": "Me"})
        self.lcu.request("POST", "/lol-champ-select/v1/session/bench/swap/86")
        self.assertEqual(self.lcu.get(ME), {"gameName": "Me"})
        self.assertEqual(FakeConn.script, [], "no new read after the command")

    def test_slow_client_does_not_hold_up_the_players_own_info(self):
        FakeConn.script = [ok(b'{"gameName": "Me"}')]
        self.lcu.get(ME)
        release, reads, changed = threading.Event(), [], threading.Event()
        self.addCleanup(release.set)
        self.lcu.on_refreshed = changed.set

        def slow(port, method, path, data, timeout):
            reads.append(path)
            release.wait(10)
            return 200, b'{"gameName": "New"}'

        with mock.patch.object(self.lcu, "_exchange", slow):
            self.lcu.invalidate(ME)
            t0 = time.monotonic()
            for _ in range(3):
                self.assertEqual(self.lcu.get(ME), {"gameName": "Me"}, "the last answer, at once")
            self.assertLess(time.monotonic() - t0, 1)
            release.set()
            self.assertTrue(changed.wait(5), "waiting requests hear about the new answer")
            self.assertEqual(self.lcu.get(ME), {"gameName": "New"})
        self.assertEqual(reads, [ME], "one background read at a time")

    def test_failed_refresh_keeps_the_last_answer(self):
        FakeConn.script = [ok(b'{"gameName": "Me"}')]
        self.lcu.get(ME)
        self.lcu.invalidate(ME)
        with mock.patch.object(self.lcu, "_exchange", side_effect=TimeoutError()) as read:
            self.assertEqual(self.lcu.get(ME), {"gameName": "Me"})
            deadline = time.monotonic() + 5
            while self.lcu._refreshing and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(read.call_count, 1)
        with self.lcu._get_lock:
            self.assertEqual(server._json(self.lcu._last[ME]), {"gameName": "Me"})

    def test_players_own_info_is_forgotten_with_the_client(self):
        FakeConn.script = [ok(b'{"gameName": "Me"}'), ok(b'{"gameName": "Other"}'), ok(b'{"gameName": "Third"}')]
        self.lcu.get(ME)
        self.lcu._forget()  # the client closed; the next one may be signed in to another account
        self.assertEqual(self.lcu.get(ME), {"gameName": "Other"})
        self.lcu.clear_cache()  # the event stream dropped: changes may have been missed
        self.assertEqual(self.lcu.get(ME), {"gameName": "Third"})

    def test_errors_and_unlisted_paths_not_cached(self):
        FakeConn.script = [ok(b"{}", 404), ok(b'"Lobby"'), ok(b"[1]"), ok(b"[2]")]
        self.assertIsNone(self.lcu.get(PHASE))
        self.assertEqual(self.lcu.get(PHASE), "Lobby")
        self.assertEqual(self.lcu.get(OTHER), [1])
        self.assertEqual(self.lcu.get(OTHER), [2])

    def test_no_penalty_answer_is_cached_like_an_answer(self):
        # A player without a ban or a ranked restriction: the client answers 404, on every state build.
        for path in sorted(server.LCU_CACHE_404):
            self.assertIn(path, server.LCU_CACHE_TTL)
            FakeConn.script = [ok(b'{"httpStatus":404,"message":"Not found"}', status=404)]
            self.assertIsNone(self.lcu.get(path))
            self.assertIsNone(self.lcu.get(path))  # no second request: the script is empty
            self.assertEqual(self.lcu.request("GET", path)[0], 404)
            self.assertEqual(FakeConn.script, [])

    def test_cached_no_penalty_answer_goes_with_a_command_an_event_and_time(self):
        path = "/lol-player-behavior/v1/ban"
        ban = b'{"isPermaBan":false,"timeUntilBanExpires":60000,"reason":"x"}'
        FakeConn.script = [ok(b"{}", status=404), ok(b"null", status=204), ok(ban)]
        self.assertIsNone(self.lcu.get(path))
        self.lcu.request("POST", "/lol-lobby/v2/lobby/matchmaking/search")
        self.assertEqual(self.lcu.get(path)["timeUntilBanExpires"], 60000)
        FakeConn.script = [ok(b"{}", status=404), ok(ban)]
        self.lcu.clear_cache()
        self.assertIsNone(self.lcu.get(path))
        self.lcu.invalidate(path)
        self.assertIsNotNone(self.lcu.get(path))
        FakeConn.script = [ok(b"{}", status=404), ok(ban)]
        self.lcu.clear_cache()
        self.assertIsNone(self.lcu.get(path))
        with mock.patch.object(server.time, "monotonic", return_value=time.monotonic() + server.LCU_CACHE_TTL[path] + 1):
            self.assertIsNotNone(self.lcu.get(path))

    def test_other_404_answers_are_still_not_cached(self):
        FakeConn.script = [ok(b"{}", status=404), ok(b'"Lobby"')]
        self.assertIsNone(self.lcu.get(PHASE))
        self.assertEqual(self.lcu.get(PHASE), "Lobby")

    def test_client_restart_drops_cache_and_pool(self):
        FakeConn.script = [ok(b'"Lobby"'), ok(b"[9]"), ok(b'"None"')]
        self.lcu.get(PHASE)
        self.found = (50001, "tok2")
        real = FakeConn.connect

        def connect(conn):  # the old port is gone: the command is refused before it is sent
            if conn.port == 50000:
                raise ConnectionRefusedError()
            real(conn)

        with mock.patch.object(FakeConn, "connect", connect):
            self.assertEqual(self.lcu.request("POST", OTHER, {}), (200, [9]))
        self.assertEqual(self.lcu.port, 50001)
        self.assertEqual(self.lcu.get(PHASE), "None")
        self.assertEqual(FakeConn.made[-1].port, 50001)


class DiscoverLockTest(unittest.TestCase):
    def setUp(self):
        # These cover the command line path; keep the Windows ctypes check out (it would see no client on CI).
        patcher = mock.patch.object(server, "WINDOWS_FAST_SCAN", False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_single_scan_for_concurrent_callers(self):
        lcu = server.LCU()
        started = threading.Event()

        def slow_scan():
            started.set()
            time.sleep(0.15)
            return 'LeagueClientUx --app-port=61234 --remoting-auth-token=Tok_en-9'

        results = []
        with mock.patch.object(server, "client_command_lines", side_effect=slow_scan) as cmd:
            threads = [threading.Thread(target=lambda: results.append(lcu.discover())) for _ in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(cmd.call_count, 1, "callers during a scan must not start a second process")
        self.assertEqual(results, [(61234, "Tok_en-9")] * 4)

    def test_retry_interval_follows_demand(self):
        lcu = server.LCU()
        with mock.patch.object(server, "client_command_lines", return_value=""), \
                mock.patch.object(server, "lockfile_candidates", return_value=[]), \
                mock.patch.object(server.time, "time", return_value=1000.0):
            with mock.patch.object(server, "_demand_at", 0.0):
                lcu.discover()
                self.assertEqual(lcu._discover_retry_at, 1000.0 + server.DISCOVER_IDLE_RETRY_SECONDS)
            lcu._discover_retry_at = 0
            with mock.patch.object(server, "_demand_at", 999.0):
                lcu.discover()
                self.assertEqual(lcu._discover_retry_at, 1000.0 + server.DISCOVER_RETRY_SECONDS)

    def test_forced_search_skips_the_failure_cache_under_the_lock(self):
        lcu = server.LCU()
        with mock.patch.object(server, "client_command_lines", return_value="") as cmd, \
                mock.patch.object(server, "lockfile_candidates", return_value=[]), \
                mock.patch.object(server.time, "time", return_value=1000.0):
            lcu.discover()
            self.assertIsNone(lcu.discover(), "cached failure")
            self.assertEqual(cmd.call_count, 1)
            self.assertIsNone(lcu.discover(force=True))
            self.assertEqual(cmd.call_count, 2)
            self.assertGreater(lcu._discover_retry_at, 1000.0, "a forced search still sets the retry time")

    def test_phone_request_marks_demand(self):
        with mock.patch.object(server, "_demand_at", 0.0):
            server.note_api_use()
            self.assertAlmostEqual(server._demand_at, time.time(), delta=2)


class GameLoadedMemoryTest(unittest.TestCase):
    def setUp(self):
        server.reset_loading_timer()
        self.addCleanup(server.reset_loading_timer)

    def test_event_list_not_requested_again_once_started(self):
        asked = []

        def live(path):
            asked.append(path)
            return {"gameTime": 30.0} if path == "gamestats" else {"Events": [{"EventName": "GameStart"}]}

        with mock.patch.object(server, "_live_json", side_effect=live):
            self.assertEqual(server.game_status(), {"loaded": True, "gameTime": 30})
            self.assertEqual(server.game_status(), {"loaded": True, "gameTime": 30})
            self.assertEqual(asked, ["gamestats", "eventdata"], "the running clock is counted on, not read again")
            server._game_clock["at"] -= server.GAME_TIME_REFRESH + 5  # the refresh interval passed
            self.assertEqual(server.game_status(), {"loaded": True, "gameTime": 30})
        self.assertEqual(asked, ["gamestats", "eventdata", "gamestats"])

    def test_game_clock_counts_on_between_reads(self):
        live = lambda path: {"gameTime": 30.0} if path == "gamestats" else {"Events": [{"EventName": "GameStart"}]}  # noqa: E731
        with mock.patch.object(server, "_live_json", side_effect=live):
            server.game_status()
        server._game_clock["at"] -= 12
        with mock.patch.object(server, "_live_json", side_effect=AssertionError("no read")):
            self.assertEqual(server.game_status(), {"loaded": True, "gameTime": 42})

    def test_next_game_asks_again(self):
        live = lambda path: {"gameTime": 30.0} if path == "gamestats" else {"Events": [{"EventName": "GameStart"}]}  # noqa: E731
        with mock.patch.object(server, "_live_json", side_effect=live):
            server.game_status()
        server.reset_loading_timer()
        with mock.patch.object(server, "_live_json", side_effect=lambda p: {"gameTime": 0.0} if p == "gamestats" else {"Events": []}):
            self.assertFalse(server.game_status()["loaded"])

    def test_service_gone_mid_game_reports_as_before(self):
        live = lambda path: {"gameTime": 30.0} if path == "gamestats" else {"Events": [{"EventName": "GameStart"}]}  # noqa: E731
        with mock.patch.object(server, "_live_json", side_effect=live):
            server.game_status()
        server._game_clock["at"] -= server.GAME_TIME_REFRESH + 1
        with mock.patch.object(server, "_live_json", side_effect=OSError("gone")):
            self.assertFalse(server.game_status()["loaded"])


class LiveClientTest(unittest.TestCase):
    """The game's live data service: one kept connection instead of a new TLS connection per read."""

    def setUp(self):
        FakeConn.made, FakeConn.script = [], []
        p = mock.patch.object(server.http.client, "HTTPSConnection", FakeConn)
        p.start()
        self.addCleanup(p.stop)
        self.live = server.LiveClient()

    def test_connection_is_reused(self):
        FakeConn.script = [ok(b'{"gameTime": 1}'), ok(b'{"gameTime": 2}')]
        self.assertEqual(self.live.get("gamestats"), {"gameTime": 1})
        self.assertEqual(self.live.get("gamestats"), {"gameTime": 2})
        self.assertEqual(len(FakeConn.made), 1)
        self.assertEqual(FakeConn.made[0].port, 2999)

    def test_stale_connection_retried_once_and_errors_raise_oserror(self):
        FakeConn.script = [ok(b"1"), ok(b"2")]
        self.live.get("x")
        FakeConn.made[0].dead = True
        self.assertEqual(self.live.get("x"), 2)
        self.assertEqual(len(FakeConn.made), 2)
        FakeConn.script = [ok(b"{}", 404)]
        with self.assertRaises(OSError):
            self.live.get("x")
        FakeConn.script = [ConnectionRefusedError()]
        self.live.close()
        with self.assertRaises(OSError):
            self.live.get("x")


class ByteLruTest(unittest.TestCase):
    def test_evicts_least_recently_used_over_limit(self):
        c = server.ByteLRU(10)
        c.put("a", b"1234")
        c.put("b", b"1234")
        self.assertEqual(c.get("a"), b"1234")  # a is now the newest
        c.put("c", b"1234")                    # over the limit: b is evicted
        self.assertIsNone(c.get("b"))
        self.assertEqual(c.get("a"), b"1234")
        self.assertEqual(c.get("c"), b"1234")
        self.assertEqual(len(c), 2)

    def test_replacing_and_oversized(self):
        c = server.ByteLRU(10)
        c.put("a", b"12345678")
        c.put("a", b"12")
        c.put("b", b"12345678")
        self.assertEqual(len(c), 2)
        c.put("huge", b"x" * 11)
        self.assertNotIn("huge", c)
        c.clear()
        self.assertEqual(len(c), 0)

    def test_asset_and_icon_use_the_cache(self):
        class Fake:
            calls = 0

            def request(self, method, path, raw=False):
                Fake.calls += 1
                return (200, b"PNG") if "404" not in path else (404, b"")

        with mock.patch.object(server, "lcu", Fake()), \
                mock.patch.dict(server._cache, {"icons": server.ByteLRU(100)}):
            self.assertEqual(server.asset("/lol-game-data/assets/x.png"), b"PNG")
            self.assertEqual(server.asset("/lol-game-data/assets/x.png"), b"PNG")
            self.assertEqual(server.champion_icon(266), b"PNG")
            self.assertEqual(server.champion_icon(266), b"PNG")
            self.assertEqual(Fake.calls, 2)
            self.assertIsNone(server.asset("/404.png"))
            self.assertIsNone(server.asset("/404.png"))
            self.assertEqual(Fake.calls, 4, "a missing image is not cached")

    def test_asset_path_with_a_space_is_encoded(self):
        seen = []

        class Fake:
            def request(self, method, path, raw=False):
                seen.append(path)
                return 200, b"PNG"

        with mock.patch.object(server, "lcu", Fake()), \
                mock.patch.dict(server._cache, {"icons": server.ByteLRU(100)}):
            self.assertEqual(server.asset("/lol-game-data/assets/a b.png"), b"PNG")
            server.asset("/lol-game-data/assets/c%20d.png")
        self.assertEqual(seen, ["/lol-game-data/assets/a%20b.png", "/lol-game-data/assets/c%20d.png"])

    def test_asset_path_check(self):
        good = ["/lol-game-data/assets/v1/profile-icons/1.jpg", "/lol-game-data/assets/a b.png"]
        bad = ["/lol-chat/v1/me", "/lol-game-data/assets/../x", "/lol-game-data/assets/x?y=1",
               "/lol-game-data/assets/x\r\nHost: y", "/lol-game-data/assets/x\x00", "/lol-game-data/assets/" + "a" * 600]
        for p in good:
            self.assertTrue(server.valid_asset_path(p), p)
        for p in bad:
            self.assertFalse(server.valid_asset_path(p), p)


class BadPathTest(unittest.TestCase):
    """A path the HTTP library refuses is the caller's mistake: the connection is closed, the client kept."""

    setUp = LcuAccessTest.setUp

    def test_invalid_url_closes_the_connection_and_keeps_the_client(self):
        FakeConn.script = [ok(b"[1]")]
        self.lcu.request("GET", OTHER)  # one pooled connection
        pooled = FakeConn.made[0]

        def refuse(conn, method, path, body=None, headers=None):
            raise http.client.InvalidURL("bad path")

        with mock.patch.object(FakeConn, "request", refuse):
            with self.assertRaises(ValueError):
                self.lcu.request("GET", "/lol-game-data/assets/bad path")
        self.assertTrue(pooled.closed, "the connection is not leaked")
        self.assertEqual(self.lcu.port, 50000, "the client is not forgotten")
        self.assertEqual(self.lcu._pool, [])


if __name__ == "__main__":
    unittest.main()
