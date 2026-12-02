import os
import sys
import tempfile
import unittest
import urllib.request
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class BrowserFallbackTest(unittest.TestCase):
    def test_no_window_toolkit_opens_browser_and_keeps_server_up(self):
        # Windows'ta WebView2/pythonnet yoksa: çökmek yerine ekran tarayıcıda açılmalı.
        data = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(data, ignore_errors=True))
        env = mock.patch.dict(os.environ, {"KUMANDA_DATA_DIR": data})
        env.start()
        self.addCleanup(env.stop)
        import server
        data_patch = mock.patch.object(server, "DATA_DIR", data)  # depo klasörüne yazılmasın
        data_patch.start()
        self.addCleanup(data_patch.stop)
        with mock.patch.dict(sys.modules, {"webview": None}):
            import kumanda_desktop as kd
            seen = {}

            def message(text, error=False):
                with urllib.request.urlopen("http://127.0.0.1:8794/desktop.html", timeout=5) as r:
                    seen["status"] = r.status
                seen["text"] = text

            with mock.patch.object(kd, "show_message", message), \
                    mock.patch("webbrowser.open", lambda url: seen.setdefault("url", url)):
                self.assertEqual(kd.main(["--port", "8794"]), 0)
        self.assertEqual(seen["status"], 200, "ileti açıkken sunucu çalışmalı")
        self.assertEqual(seen["url"], "http://127.0.0.1:8794/desktop.html")
        self.assertTrue(os.path.exists(os.path.join(data, "crash.log")))


if __name__ == "__main__":
    unittest.main()
