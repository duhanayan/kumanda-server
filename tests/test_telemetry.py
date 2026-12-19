"""kumanda_telemetry: scrubbing, grouping, crash.log takeover, queue/retry, consent switches, perf summary shape."""

import json
import os
import socket
import sys
import tempfile
import threading
import unittest
import urllib.request
from unittest import mock
from urllib.error import HTTPError

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("KUMANDA_DATA_DIR", tempfile.mkdtemp())

import kumanda_telemetry as tm  # noqa: E402


class Clock:
    def __init__(self, t=1_797_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class Opener:
    """Fake sender: returns the given status codes in order, keeps what was sent."""

    def __init__(self, *statuses):
        self.statuses = list(statuses)
        self.sent = []

    def __call__(self, url, body):
        self.sent.append((url, json.loads(json.dumps(body))))
        s = self.statuses.pop(0) if self.statuses else 202
        return (s if not isinstance(s, tuple) else s[0]), (None if not isinstance(s, tuple) else s[1])


def make(dir_=None, url="http://reports.test", opener=None, clock=None, **kw):
    d = dir_ or tempfile.mkdtemp()
    return tm.Telemetry(d, "1.7.0", url=url, secrets=lambda: ["SECRETKEY", "LCUPASS"],
                        log_lines=lambda n: ["12:00:00 NET GET /api/state?k=SECRETKEY 500", "PHS Lobby"][-n:],
                        opener=opener or Opener(), clock=clock or Clock(), env={}, **kw)


class ScrubTest(unittest.TestCase):
    def test_secrets_paths_and_personal_data_are_removed(self):
        text = ('GET /icon/1?k=SECRETKEY riot:LCUPASS LCUPASS File "C:\\Users\\Ayşe\\x.py" /Users/duhan/a '
                "Faker#KR1 a.b@c.com 192.168.1.20 " + "a" * 78)
        out = tm.scrub(text, ["SECRETKEY", "LCUPASS"])
        for leak in ("SECRETKEY", "LCUPASS", "Ayşe", "duhan", "Faker#KR1", "a.b@c.com", "192.168.1.20", "a" * 78):
            self.assertNotIn(leak, out)
        self.assertIn("C:\\Users\\~\\x.py", out)

    def test_python_tracebacks_survive(self):
        tb = 'Traceback (most recent call last):\n  File "server.py", line 12, in do_POST\nValueError: bad'
        self.assertEqual(tm.scrub(tb), tb)

    def test_route_names_drop_ids_and_queries(self):
        self.assertEqual(tm.route_name("GET", "/lol-chat/v1/conversations/x1@pvp.net/messages?limit=1"),
                         "GET /lol-chat/v1/conversations/{id}/messages")
        self.assertEqual(tm.route_name("get", "/icon/266?k=abc"), "GET /icon/{id}")
        self.assertEqual(tm.route_name("GET", "/lol-summoner/v1/summoners/by-puuid/" + "b" * 78),
                         "GET /lol-summoner/v1/summoners/by-puuid/{id}")
        self.assertEqual(tm.route_name("POST", "/api/action"), "POST /api/action")

    def test_latency_buckets_match_worker(self):
        self.assertEqual([tm.bucket(x) for x in (0, 10, 11, 999, 1000, 10001)], [0, 0, 1, 6, 6, 10])


class ReportTest(unittest.TestCase):
    def test_same_error_is_one_report_with_a_count(self):
        t = make()
        for i in range(5):
            t.event("lcu", "HTTP 503", f"GET /lol-x/{i} took {i}ms")
        t.event("lcu", "Timeout", "GET /lol-y")
        t.collect()
        body = t.queue[0]["body"]
        self.assertEqual(sorted((r["type"], r["count"]) for r in body["reports"]), [("HTTP 503", 5), ("Timeout", 1)])
        self.assertEqual(body["app"], "desktop")
        self.assertTrue(body["runtime"].startswith("python "))
        self.assertNotIn("SECRETKEY", json.dumps(body))
        self.assertEqual(body["reports"][0]["log"][-1], "PHS Lobby")

    def test_exception_carries_traceback(self):
        t = make()
        try:
            raise ValueError("boom with LCUPASS")
        except ValueError as e:
            t.exception("python", e, fatal=True)
        t.collect()
        r = t.queue[0]["body"]["reports"][0]
        self.assertEqual((r["kind"], r["type"], r["fatal"]), ("python", "ValueError", True))
        self.assertIn("test_exception_carries_traceback", r["stack"])
        self.assertNotIn("LCUPASS", json.dumps(r))

    def test_crash_log_is_reported_once_on_next_start(self):
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "crash.log"), "w", encoding="utf-8") as f:
            f.write("--- Kumanda 1.6.4 (win32)\nTraceback (most recent call last):\n"
                    '  File "C:\\Users\\Ali\\kumanda_desktop.py", line 9, in main\nRuntimeError: WebView2 missing\n')
        t = make(d)
        t.take_crash_log()
        t.collect()
        r = t.queue[0]["body"]["reports"][0]
        self.assertEqual((r["kind"], r["type"], r["fatal"]), ("crash_log", "RuntimeError", True))
        self.assertNotIn("Ali", r["stack"])
        t2 = make(d)  # second start: the same content is not sent again
        t2.take_crash_log()
        self.assertEqual(t2.pending, {})

    def test_crash_log_survives_restart_without_duplicate(self):
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "crash.log"), "w", encoding="utf-8") as f:
            f.write("--- Kumanda 1.6.4 (darwin)\nOSError: x\n")
        a = make(d)
        a.take_crash_log()
        b = make(d)  # killed before sending: the report comes back from disk, the crash log is not read again
        b.take_crash_log()
        self.assertEqual([r["kind"] for r in b.pending.values()], ["crash_log"])


class NoLossTest(unittest.TestCase):
    """Nothing collected may be lost when the process is killed or the power goes (no exit handler runs)."""

    def test_a_new_error_is_on_disk_at_once_and_comes_back_after_a_kill(self):
        d = tempfile.mkdtemp()
        t = make(d)
        t.event("lcu", "HTTP 503", "GET /lol-x")
        self.assertTrue(os.path.exists(os.path.join(d, tm.PENDING_NAME)), "written before the 15 s flush")
        # Killed here: a new run in the same folder sends it.
        again = make(d, opener=Opener())
        self.assertIsNotNone(again.flush_at, "restored errors are flushed soon")
        again.collect()
        reports = again.queue[0]["body"]["reports"]
        self.assertEqual([(r["type"], r["count"]) for r in reports], [("HTTP 503", 1)])
        self.assertFalse(os.path.exists(os.path.join(d, tm.PENDING_NAME)), "in the queue file now, not twice")
        self.assertEqual(make(d).pending, {}, "not restored a second time")

    def test_errors_turned_off_restore_nothing(self):
        d = tempfile.mkdtemp()
        make(d).event("lcu", "HTTP 503", "GET /lol-x")
        t = make(d)
        t.configure(errors=False)
        self.assertFalse(os.path.exists(os.path.join(d, tm.PENDING_NAME)))
        self.assertEqual(make(d).pending, {})

    def test_partial_summary_is_saved_every_minute(self):
        self.assertLessEqual(tm.PARTIAL_EVERY, 60)


class SendTest(unittest.TestCase):
    def test_success_and_permanent_errors_leave_the_queue(self):
        op = Opener(202, 400)
        t = make(opener=op)
        t.event("python", "A", "x")
        t.collect()
        t.event("python", "B", "y")
        t.collect()
        t.send()
        self.assertEqual(len(op.sent), 2)
        self.assertEqual(t.queue, [])
        self.assertEqual(op.sent[0][0], "http://reports.test/v1/errors")

    def test_network_errors_and_429_keep_the_queue_and_back_off(self):
        clock = Clock()
        op = Opener(None, (429, 600))
        t = make(opener=op, clock=clock)
        t.event("python", "A", "x")
        t.collect()
        t.send()
        self.assertEqual(len(t.queue), 1)
        t.send()  # backoff not over: not tried
        self.assertEqual(len(op.sent), 1)
        clock.t += 61
        t.send()
        self.assertEqual(len(op.sent), 2)
        clock.t += 300
        t.send()
        self.assertEqual(len(op.sent), 2)  # Retry-After 600
        clock.t += 301
        t.send()
        self.assertEqual((len(op.sent), t.queue), (3, []))

    def test_queue_persists_and_is_capped(self):
        d = tempfile.mkdtemp()
        t = make(d, opener=Opener(*([None] * 50)))
        for i in range(tm.QUEUE_MAX + 5):
            t.event("python", f"E{i}", "x")
            t.collect()
        self.assertEqual(len(t.queue), tm.QUEUE_MAX)
        self.assertEqual(len(make(d).queue), tm.QUEUE_MAX)

    def test_no_url_means_nothing_is_collected_or_written(self):
        d = tempfile.mkdtemp()
        with mock.patch.object(tm, "_state", None):
            state = tm.install(d, "1.7.0")
            self.assertIsNone(state.url)
            tm.event("python", "X", "y")
            tm.note_request("api", "GET", "/api/state", 5)
            self.assertEqual(state.pending, {})
            self.assertEqual(state.requests, {})
            self.assertIsNone(state._thread)
        self.assertEqual(os.listdir(d), [])

    def test_env_can_switch_off_or_point_elsewhere(self):
        self.assertIsNone(tm.Telemetry(tempfile.mkdtemp(), "1.0.0", url="http://a", env={"KUMANDA_TELEMETRY": "off"}).url)
        self.assertEqual(tm.Telemetry(tempfile.mkdtemp(), "1.0.0", env={"KUMANDA_TELEMETRY": "http://b/"}).url, "http://b")


class ConsentTest(unittest.TestCase):
    def test_defaults_both_on(self):
        t = make()
        self.assertEqual((t.enabled("errors"), t.enabled("perf")), (True, True))
        t.note_request("api", "GET", "/api/state", 12)
        self.assertTrue(t.requests)

    def test_perf_switch_off_collects_nothing(self):
        t = make()
        t.configure(perf=False)
        t.note_request("api", "GET", "/api/state", 12)
        self.assertEqual(t.requests, {})

    def test_builtin_address_only_in_packaged_builds(self):
        self.assertEqual(tm.builtin_url(frozen=False), "")
        self.assertEqual(tm.builtin_url(frozen=True), "https://reports.leagueremote.com")

    def test_turning_off_drops_pending_data_and_install_id(self):
        t = make()
        first = t.install_id()
        t.event("python", "A", "x")
        t.collect()
        t.configure(errors=False, perf=False)
        self.assertEqual((t.queue, t.pending), ([], {}))
        t.event("python", "B", "y")
        self.assertEqual(t.pending, {})
        self.assertNotIn("install", t.settings)
        t.configure(errors=True)
        self.assertNotEqual(t.install_id(), first)


class PerfTest(unittest.TestCase):
    def test_summary_shape(self):
        clock = Clock()
        t = make(clock=clock)
        t.configure(perf=True)
        for ms in (5, 30, 30, 2000):
            t.note_request("api", "GET", "/api/state", ms)
        t.note_request("lcu", "GET", "/lol-champ-select/v1/session", 80, ok=False)
        t.note_startup(1500)
        t.cpu, t.rss = [2.0, 4.0], [100.0, 120.0]
        clock.t += 3600
        body = t.perf_body()
        self.assertEqual(body["sessions"], {"count": 1, "seconds": 3600, "start_ms": {"n": 1, "sum": 1500, "max": 1500}})
        api = next(r for r in body["requests"] if r["kind"] == "api")
        self.assertEqual((api["name"], api["count"], api["max_ms"], api["lat"]),
                         ("GET /api/state", 4, 2000, [1, 0, 2, 0, 0, 0, 0, 1, 0, 0, 0]))
        self.assertEqual(body["process"], {"samples": 2, "cpu_avg": 3.0, "cpu_max": 4.0, "rss_avg_mb": 110.0,
                                           "rss_max_mb": 120.0})
        self.assertEqual(body["screens"], [])
        self.assertIsNone(t.perf_body())  # reset

    def test_rss_is_measured_on_this_os(self):
        m = tm.rss_mb()
        if sys.platform in ("darwin", "win32") or sys.platform.startswith("linux"):
            self.assertIsNotNone(m)
            self.assertGreater(m, 5)
            self.assertLess(m, 4096)

    def test_device_and_os_fit_the_schema(self):
        import re
        self.assertRegex(tm.device_model(), r"^[A-Za-z0-9 ,._()+-]{1,48}$")
        env = make().envelope()
        self.assertTrue(re.fullmatch(r"[A-Za-z0-9 ._()-]{1,40}", env["os"]))
        self.assertIn(env["platform"], ("macos", "windows", "linux"))


class EndpointTest(unittest.TestCase):
    """Desktop page switches: GET/POST /api/desktop/telemetry (from this computer only)."""

    @classmethod
    def setUpClass(cls):
        import server

        cls.server = server
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            free = sock.getsockname()[1]
        cls.old_port = server.PORT
        cls.httpd = server.make_server(port=free, host="127.0.0.1", background=False)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.port = cls.httpd.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.server.PORT = cls.old_port

    def call(self, method, body=None, desktop=True):
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Content-Type": "application/json", **({"X-Kumanda-Desktop": "1"} if desktop else {})}
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/desktop/telemetry", data=data,
                                     method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def test_names_from_the_log_are_scrubbed_from_reports(self):
        s = self.server
        with mock.patch.object(s, "SERVER_NAME", "Ayse-PC"), mock.patch.dict(s._phone, {"name": "Ayse's iPhone"}), \
                mock.patch.object(s.PUSH.devices, "all", lambda: [{"name": "Ayse Pixel 9"}, {"name": "X"}, {}]):
            secrets = s.telemetry_secrets()
            line = tm.scrub("pairing: Ayse's iPhone connected; Computer: Ayse-PC; device saved (Ayse Pixel 9)",
                            secrets)
        for leak in ("Ayse's iPhone", "Ayse-PC", "Ayse Pixel 9", "Ayse"):
            self.assertNotIn(leak, line)
        self.assertNotIn("X", secrets)  # very short names must not erase ordinary words
        self.assertEqual(secrets[0], s.ACCESS_KEY)

    def test_switches(self):
        state = tm.Telemetry(tempfile.mkdtemp(), "1.7.0", url="http://reports.test", opener=Opener(), env={})
        with mock.patch.object(tm, "_state", state):
            self.assertEqual(self.call("GET", desktop=False)[0], 403)
            status, body = self.call("GET")
            self.assertEqual((status, body["errors"], body["perf"], body["active"]), (200, True, True, True))
            status, body = self.call("POST", {"perf": False, "errors": "yes"})
            self.assertEqual((body["errors"], body["perf"]), (True, False))
            self.assertEqual(self.call("POST", {"errors": False})[1]["errors"], False)


if __name__ == "__main__":
    unittest.main()
