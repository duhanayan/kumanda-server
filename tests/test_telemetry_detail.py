"""kumanda_telemetry: setup info (no names), action trail, quality counters, hourly summaries and the partial summary
that survives a computer being switched off."""

import json
import os
import re
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("KUMANDA_DATA_DIR", tempfile.mkdtemp())

import kumanda_telemetry as tm  # noqa: E402
from test_telemetry import Clock, Opener, make  # noqa: E402

# same patterns as telemetry/src/schema.ts
SYSTEM_RX = {
    "os_build": r"[A-Za-z0-9 ._()+-]{1,32}", "edition": r"[A-Za-z0-9 ._()+-]{1,32}", "arch": r"[a-z0-9_]{1,16}",
    "cpu": r"[A-Za-z0-9 ,._()@+/-]{1,64}", "gpu": r"[A-Za-z0-9 ,._()@+/-]{1,64}", "gpu_driver": r"[0-9][0-9.]{0,31}",
    "board": r"[A-Za-z0-9 ,._()@+/-]{1,64}", "webview": r"[A-Za-z0-9 ._()+-]{1,40}", "league": r"[0-9][0-9.]{0,31}",
    "locale": r"[a-z]{2,3}",
}
TRAIL_RX = r"[A-Za-z0-9 _./:#=<>{}()+-]{1,80}"


class SystemInfoTest(unittest.TestCase):
    def test_fields_fit_the_schema_and_carry_no_names(self):
        info = tm.system_info()
        self.assertTrue(set(info) <= set(SYSTEM_RX) | {"cores", "ram_gb"}, info)
        for k, rx in SYSTEM_RX.items():
            if k in info:
                self.assertRegex(info[k], f"^{rx}$", k)
        self.assertIsInstance(info.get("cores", 1), int)
        import socket
        host = socket.gethostname().split(".")[0].lower()
        self.assertNotIn(host, json.dumps(info).lower())
        self.assertNotIn(os.path.basename(os.path.expanduser("~")).lower(), json.dumps(info).lower())

    def test_envelope_carries_system_and_league_version(self):
        t = make()
        t.system = {"cpu": "Apple M4", "cores": 10}
        t.set_system("league", "15.24.6987501+branch")
        self.assertEqual(t.envelope()["system"], {"cpu": "Apple M4", "cores": 10, "league": "15.24.6987501"})
        t.set_system("league", None)
        self.assertNotIn("league", t.envelope()["system"])


class TrailTest(unittest.TestCase):
    def test_report_has_recent_steps_scrubbed(self):
        t = make()
        t.trail("phase", "ChampSelect")
        t.trail("result", "pick_champion 409 NOT_YOUR_TURN 120ms")
        t.trail("result", "invite ?k=SECRETKEY by Alex#EUW 192.168.1.4")
        t.trail("chat", "should be dropped")
        for i in range(70):
            t.trail("tap", f"b{i}")
        t.event("action", "pick_champion", "409 NOT_YOUR_TURN")
        r = next(iter(t.pending.values()))
        self.assertEqual(len(r["trail"]), tm.TRAIL_SEND)
        self.assertEqual(r["trail"][-1]["m"], "b69")
        for it in r["trail"]:
            self.assertRegex(it["m"], f"^{TRAIL_RX}$")
            self.assertIn(it["c"], tm.TRAIL_KINDS)
        t2 = make()
        t2.trail("result", "invite ?k=SECRETKEY by Alex#EUW 192.168.1.4")
        t2.event("action", "invite", "403")
        m = next(iter(t2.pending.values()))["trail"][0]["m"]
        self.assertNotIn("SECRETKEY", m)
        self.assertNotIn("Alex", m)
        self.assertNotIn("192.168", m)

    def test_context_provider_adds_phase(self):
        t = make()
        t.context_provider = lambda: {"phase": "ChampSelect"}
        t.event("action", "lock", "500 -", context={"status": 500})
        ctx = next(iter(t.pending.values()))["context"]
        self.assertEqual(ctx, {"phase": "ChampSelect", "status": 500})

    def test_crash_log_reports_have_no_trail(self):
        t = make()
        t.trail("tap", "x")
        t.event("crash_log", "RuntimeError", "boom", log=False)
        self.assertEqual(next(iter(t.pending.values()))["trail"], [])


class CounterTest(unittest.TestCase):
    def test_counts_and_timings_go_with_the_summary(self):
        clock = Clock()
        t = make(clock=clock)
        t.count("lcu.lost")
        t.count("lcu.lost")
        t.count("client.launch.started", 800)
        t.count("client.launch.started", 1200)
        t.count("Bad Name")
        clock.t += 60
        body = t.perf_body()
        c = {x["name"]: x for x in body["counters"]}
        self.assertEqual(c["lcu.lost"], {"name": "lcu.lost", "n": 2, "sum": 0, "max": 0})
        self.assertEqual(c["client.launch.started"]["sum"], 2000)
        self.assertEqual(c["client.launch.started"]["max"], 1200)
        self.assertEqual(len(c), 2)
        self.assertIsNone(t.perf_body())

    def test_counters_off_with_perf(self):
        t = make()
        t.configure(perf=False)
        t.count("lcu.lost")
        self.assertEqual(t.counters, {})


class HourlyAndPartialTest(unittest.TestCase):
    def test_summary_is_hourly(self):
        self.assertEqual(tm.PERF_EVERY, 3600)
        clock = Clock()
        t = make(clock=clock)
        t.count("x")
        clock.t += 3599
        t.tick()
        self.assertFalse(any(q["path"] == "/v1/perf" for q in t.queue) or
                         any(u.endswith("/v1/perf") for u, _ in t.opener.sent))
        clock.t += 2
        t.tick()
        self.assertTrue(any(u.endswith("/v1/perf") for u, _ in t.opener.sent))

    def test_partial_survives_power_off_and_is_sent_once(self):
        d = tempfile.mkdtemp()
        clock = Clock()
        t = make(dir_=d, clock=clock)
        t.note_request("api", "GET", "/api/state", 40)
        t.count("lcu.lost")
        t.cpu, t.rss = [3.0], [90.0]
        clock.t += 1200
        t.save_partial()
        # Computer turned off: shutdown did not run. New start:
        clock2 = Clock(clock.t + 7200)
        opener = Opener()
        t2 = make(dir_=d, clock=clock2, opener=opener)
        t2.take_partial()
        self.assertFalse(os.path.exists(os.path.join(d, tm.PARTIAL_NAME)))
        perf = [q for q in t2.queue if q["path"] == "/v1/perf"]
        self.assertEqual(len(perf), 1)
        b = perf[0]["body"]
        self.assertEqual(b["period"], {"start": int(Clock().t), "end": int(Clock().t) + 1200})
        self.assertEqual(b["counters"][0]["name"], "lcu.lost")
        self.assertEqual(b["process"]["samples"], 1)
        t2.take_partial()
        self.assertEqual(len([q for q in t2.queue if q["path"] == "/v1/perf"]), 1)

    def test_full_summary_drops_the_partial(self):
        d = tempfile.mkdtemp()
        t = make(dir_=d)
        t.count("x")
        t.save_partial()
        t.collect(perf=True)
        self.assertFalse(os.path.exists(os.path.join(d, tm.PARTIAL_NAME)))

    def test_old_partial_is_dropped(self):
        d = tempfile.mkdtemp()
        clock = Clock()
        t = make(dir_=d, clock=clock)
        t.count("x")
        t.save_partial()
        t2 = make(dir_=d, clock=Clock(clock.t + 40 * 86400))
        t2.take_partial()
        self.assertEqual(t2.queue, [])


class CommandHookTest(unittest.TestCase):
    def test_failed_command_becomes_action_report_without_body_details(self):
        import server
        t = make()
        old = tm._state
        tm._state = t
        try:
            import time
            server._note_command({"type": "pick_champion", "championId": 266}, 409, "NOT_YOUR_TURN",
                                 time.monotonic())
            server._note_command({"type": "hover", "championId": 1}, 204, None, time.monotonic())
        finally:
            tm._state = old
        r = next(iter(t.pending.values()))
        self.assertEqual((r["kind"], r["type"], r["message"]), ("action", "pick_champion", "409 NOT_YOUR_TURN"))
        self.assertEqual(r["context"]["code"], "NOT_YOUR_TURN")
        self.assertNotIn("266", json.dumps(r["context"]))
        self.assertEqual(len(t.pending), 1)
        names = {c["name"] for c in t.counters.values()}
        self.assertEqual(names, {"cmd.ok", "cmd.fail"})
        self.assertTrue(re.match(r"hover 204 - \d+ms", t.trail_items[-1][2]))


class ErrorKindsTest(unittest.TestCase):
    """The report server rejects a whole post (up to 10 reports) when one report has a kind it does not know, and the
    client drops a rejected post for good. So every kind the desktop sends must be in telemetry/src/schema.ts."""

    def test_every_kind_the_desktop_sends_is_known_to_the_server(self):
        import glob
        import re
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "telemetry", "src", "schema.ts"), encoding="utf-8") as f:
            block = re.search(r"export const ERROR_KINDS = \[(.*?)\] as const;", f.read(), re.S).group(1)
        known = set(re.findall(r'^\s*"([a-z_]+)"', block, re.M))
        self.assertIn("python", known)
        sent = {}
        for path in glob.glob(os.path.join(root, "*.py")):
            with open(path, encoding="utf-8") as f:
                for kind in re.findall(r'\.(?:event|exception)\(\s*"([a-z_]+)"', f.read()):
                    sent.setdefault(kind, os.path.basename(path))
        self.assertGreaterEqual(len(sent), 5)
        self.assertEqual({k: v for k, v in sent.items() if k not in known}, {})


if __name__ == "__main__":
    unittest.main()
