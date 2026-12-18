import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import kumanda_log as log  # noqa: E402


class LogTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.saved = (log._path, log._file, log._installed, list(log._secrets))
        log._path = os.path.join(self.dir, "kumanda.log")
        log._file = None
        log._secrets[:] = ["SECRETKEY"]
        log._stats.clear()
        log._clients.clear()

    def tearDown(self):
        if log._file:
            log._file.close()
        log._path, log._file, log._installed, secrets = self.saved
        log._secrets[:] = secrets

    def read(self):
        log._file.flush()
        with open(log._path, encoding="utf-8") as f:
            return f.read()

    def test_lines_are_stamped_and_secrets_hidden(self):
        log.write("Open on phone: http://192.168.1.4:8765/?k=SECRETKEY&x=1", "   ")
        log.write("key SECRETKEY", "ERR")
        text = self.read()
        self.assertNotIn("SECRETKEY", text)
        self.assertIn("?k=***", text)
        self.assertRegex(text.splitlines()[0], r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3}     Open on phone")
        self.assertIn(" ERR key ***", text)

    def test_tee_writes_whole_lines(self):
        tee = log._Tee(None, "   ")
        tee.write("komut: accept ")
        tee.write("→ 204\nikinci")
        self.assertIn("komut: accept → 204", self.read())
        self.assertNotIn("ikinci", self.read())

    def test_request_summary(self):
        for ms in (10, 20, 30):
            log.note_request("GET", "/api/state", 200, ms, "192.168.1.5")
        log.note_request("POST", "/api/action", 409, 100, "192.168.1.5")
        line = log.summary()
        self.assertIn("req/min: 4", line)
        self.assertIn("GET /api/state 3×20ms", line)
        self.assertIn("errors 1", line)
        self.assertIn("slowest POST /api/action 100 ms", line)
        self.assertIn("192.168.1.5", line)
        self.assertIsNone(log.summary(), "the summary is reset")

    def test_slow_and_failed_requests_are_written_at_once(self):
        log.note_request("GET", "/api/state", 500, 12, "1.2.3.4")
        log.note_request("GET", "/api/catalog", 200, 4200, "1.2.3.4")
        text = self.read()
        self.assertIn("REQ request: GET /api/state → 500", text)
        self.assertIn("GET /api/catalog → 200 (4200 ms", text)

    def test_phase_changes_only(self):
        log._phase = log._UNSET
        log.note_phase("Lobby")
        log.note_phase("Lobby")
        self.assertEqual(log.note_phase("ChampSelect"), "ChampSelect")
        lines = [x for x in self.read().splitlines() if "PHS" in x]
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[1].endswith("phase: Lobby → ChampSelect"))

    def test_rotation(self):
        saved = log.MAX_BYTES
        log.MAX_BYTES = 200
        try:
            for i in range(30):
                log.write(f"line {i} " + "x" * 40)
            self.assertTrue(os.path.exists(log._path + ".1"))
            self.assertLess(os.path.getsize(log._path), 400)
        finally:
            log.MAX_BYTES = saved


if __name__ == "__main__":
    unittest.main()
