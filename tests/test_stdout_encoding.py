"""print_banner must not crash on a Turkish Windows (cp1254) console (v1.3.0 crash.log)."""

import io
import unittest

import server


class _NoReconfigure(io.TextIOWrapper):
    """A stream in the local encoding that does not support reconfigure (as some launchers provide)."""

    def reconfigure(self, **_):
        raise io.UnsupportedOperation("reconfigure")


class Utf8StreamTest(unittest.TestCase):
    def test_none_stays_none(self):
        self.assertIsNone(server.utf8_stream(None))

    def test_cp1254_stream_is_reconfigured(self):
        raw = io.BytesIO()
        out = server.utf8_stream(io.TextIOWrapper(raw, encoding="cp1254"))
        print("  ─────  Eşleştirme", file=out)
        out.flush()
        self.assertIn("─".encode(), raw.getvalue())

    def test_stream_without_reconfigure_is_wrapped(self):
        raw = io.BytesIO()
        stream = _NoReconfigure(raw, encoding="cp1254")
        out = server.utf8_stream(stream)
        self.assertIsNot(out, stream)
        print("  LoL Kumanda çalışıyor\n  ─────", file=out)
        out.flush()
        self.assertIn("çalışıyor".encode(), raw.getvalue())

    def test_stream_without_buffer_is_left_alone(self):
        s = io.StringIO()
        self.assertIs(server.utf8_stream(s), s)


if __name__ == "__main__":
    unittest.main()
