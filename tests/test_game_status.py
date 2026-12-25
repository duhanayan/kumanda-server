import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server  # noqa: E402


class GameStartedTest(unittest.TestCase):
    def test_loading_screen_is_not_started(self):
        # Loading screen: the data service answers but there is no GameStart event, time 0.
        self.assertFalse(server.game_started([], 0.0))
        self.assertFalse(server.game_started(None, 0.4))

    def test_game_start_event(self):
        self.assertTrue(server.game_started([{"EventID": 0, "EventName": "GameStart", "EventTime": 0.02}], 0.0))

    def test_falls_back_to_game_time(self):
        self.assertTrue(server.game_started(None, 75.3))


class GameStatusTest(unittest.TestCase):
    def setUp(self):
        server.reset_loading_timer()
        self._orig = server._live_json

    def tearDown(self):
        server._live_json = self._orig
        server.reset_loading_timer()

    def test_unreachable_live_api_is_loading_with_elapsed(self):
        def boom(path):
            raise OSError("no connection")
        server._live_json = boom
        st = server.game_status()
        self.assertFalse(st["loaded"])
        self.assertIn("loadingSeconds", st)

    def test_live_api_during_loading(self):
        server._live_json = lambda path: {"gameTime": 0.0} if path == "gamestats" else {"Events": []}
        self.assertFalse(server.game_status()["loaded"])

    def test_started(self):
        server._live_json = lambda path: (
            {"gameTime": 12.7} if path == "gamestats" else {"Events": [{"EventName": "GameStart"}]}
        )
        self.assertEqual(server.game_status(), {"loaded": True, "gameTime": 12})


    def test_a_reset_from_another_thread_waits_for_the_status_being_built(self):
        # State builds run in several threads and can disagree about the phase when a match ends: one resets the
        # loading timer while another, in the game phase, is asking the game's data service. That one then
        # subtracted from an emptied timer and /api/state answered 500.
        import threading
        asking, go = threading.Event(), threading.Event()

        def slow(path):
            asking.set()
            go.wait(5)
            return {"gameTime": 0.0} if path == "gamestats" else {"Events": []}
        server._live_json = slow
        result = []
        builder = threading.Thread(target=lambda: result.append(server.game_status(111)))
        builder.start()
        self.assertTrue(asking.wait(5))
        resetter = threading.Thread(target=server.reset_loading_timer)
        resetter.start()
        resetter.join(0.2)
        self.assertTrue(resetter.is_alive(), "the reset waits for the build in progress")
        go.set()
        builder.join(5)
        resetter.join(5)
        self.assertEqual(result[0]["loaded"], False)
        self.assertGreaterEqual(result[0]["loadingSeconds"], 0)
        self.assertIsNone(server._loading_since, "the reset ran afterwards")

    def test_a_new_match_starts_over(self):
        # A game process left from an earlier match answered with its own clock on the kept connection.
        closed = []
        orig_close = server.LIVE_CLIENT.close
        server.LIVE_CLIENT.close = lambda: closed.append(True)
        self.addCleanup(setattr, server.LIVE_CLIENT, "close", orig_close)
        server._live_json = lambda path: (
            {"gameTime": 6410.0} if path == "gamestats" else {"Events": [{"EventName": "GameStart"}]}
        )
        self.assertEqual(server.game_status(111), {"loaded": True, "gameTime": 6410})
        self.assertEqual(server.game_status(111), {"loaded": True, "gameTime": 6410}, "same match: clock kept")
        self.assertEqual(closed, [])
        server._live_json = lambda path: {"gameTime": 0.0} if path == "gamestats" else {"Events": []}
        st = server.game_status(222)
        self.assertEqual(closed, [True], "the kept connection to the old match is dropped")
        self.assertFalse(st["loaded"])
        self.assertLess(st["loadingSeconds"], 2, "the loading timer starts with the new match")

    def test_unknown_match_id_keeps_the_match(self):
        server._live_json = lambda path: (
            {"gameTime": 30.0} if path == "gamestats" else {"Events": [{"EventName": "GameStart"}]}
        )
        server.game_status(111)
        self.assertEqual(server.game_status(None), {"loaded": True, "gameTime": 30})
        self.assertEqual(server._game_id, 111)


if __name__ == "__main__":
    unittest.main()
