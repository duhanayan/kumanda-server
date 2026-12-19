"""Champion swap requests use the client's current path; report titles carry the client's text."""
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("KUMANDA_DATA_DIR", tempfile.mkdtemp())

import server  # noqa: E402


class SwapPathTest(unittest.TestCase):
    def run_swap(self, kind, answers):
        calls = []

        def request(method, path, *a, **k):
            calls.append((method, path))
            return answers.get(path, (404, {"message": "Invalid URI format"}))

        with mock.patch.object(server.lcu, "request", side_effect=request):
            status, _ = server.do_action({"type": "swap", "kind": kind, "id": 7, "op": "request"})
        return status, calls

    def test_trade_uses_champion_swaps(self):
        status, calls = self.run_swap("trade", {"/lol-champ-select/v1/session/champion-swaps/7/request": (200, {})})
        self.assertEqual(status, 200)
        self.assertEqual(calls, [("POST", "/lol-champ-select/v1/session/champion-swaps/7/request")])

    def test_trade_falls_back_to_the_old_path(self):
        status, calls = self.run_swap("trade", {"/lol-champ-select/v1/session/trades/7/request": (204, None)})
        self.assertEqual(status, 204)
        self.assertEqual([p for _, p in calls], ["/lol-champ-select/v1/session/champion-swaps/7/request",
                                                 "/lol-champ-select/v1/session/trades/7/request"])

    def test_other_kinds_have_no_fallback(self):
        status, calls = self.run_swap("position", {})
        self.assertEqual(status, 404)
        self.assertEqual(calls, [("POST", "/lol-champ-select/v1/session/position-swaps/7/request")])


class ActionReportTitleTest(unittest.TestCase):
    def test_client_text_in_title_when_no_code(self):
        with mock.patch.object(server.telemetry, "event") as ev, mock.patch.object(server.telemetry, "trail"):
            server._note_command({"type": "swap", "kind": "trade", "op": "request"}, 404, None, time.monotonic(),
                                 lcu_message="Invalid URI format")
        _, name, title = ev.call_args.args
        self.assertEqual((name, title), ("swap", "404 Invalid URI format"))
        ctx = ev.call_args.kwargs["context"]
        self.assertEqual((ctx["kind"], ctx["op"]), ("trade", "request"))

    def test_own_code_kept(self):
        with mock.patch.object(server.telemetry, "event") as ev, mock.patch.object(server.telemetry, "trail"):
            server._note_command({"type": "skin"}, 400, "SKIN_NOT_SELECTABLE", time.monotonic(), lcu_message="x")
        self.assertEqual(ev.call_args.args[2], "400 SKIN_NOT_SELECTABLE")


if __name__ == "__main__":
    unittest.main()
