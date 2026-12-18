import io
import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class ConsoleEncodingTest(unittest.TestCase):
    def test_turkish_output_on_legacy_console_encoding(self):
        # Mimic a Windows console: printing Turkish characters with cp1252 must not crash.
        code = "import server; print('Bildirim anahtarı kaydedilemedi: ışğ')"
        env = dict(os.environ, PYTHONIOENCODING="cp1252", KUMANDA_DATA_DIR=self._tmp())
        r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True)
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))
        self.assertIn("kaydedilemedi", r.stdout.decode("utf-8", "replace"))

    def _tmp(self):
        import tempfile
        d = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        return d


if __name__ == "__main__":
    unittest.main()
