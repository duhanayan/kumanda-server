import os
import socket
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
        self.addCleanup(setattr, server, "PORT", server.PORT)  # make_server değiştirir
        real_make_server = server.make_server

        def make_server(port):
            # Arka plan döngüleri olmadan (test süreci boyunca yaşayıp başka testlerin sahte istemcisine istek
            # atarlardı); sunucu test sonunda kapanır.
            httpd = real_make_server(port, background=False)
            self.addCleanup(httpd.server_close)
            self.addCleanup(httpd.shutdown)
            return httpd

        make_patch = mock.patch.object(server, "make_server", make_server)
        make_patch.start()
        self.addCleanup(make_patch.stop)
        with socket.socket() as sock:  # sabit port yerine boş port: aynı anda çalışan test süreçleri çakışmasın
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        with mock.patch.dict(sys.modules, {"webview": None}):
            import kumanda_desktop as kd
            seen = {}

            def message(text, error=False):
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/desktop.html", timeout=5) as r:
                    seen["status"] = r.status
                seen["text"] = text

            with mock.patch.object(kd, "show_message", message), \
                    mock.patch("webbrowser.open", lambda url: seen.setdefault("url", url)):
                self.assertEqual(kd.main(["--port", str(port)]), 0)
        self.assertEqual(seen["status"], 200, "ileti açıkken sunucu çalışmalı")
        self.assertEqual(seen["url"], f"http://127.0.0.1:{port}/desktop.html")
        self.assertTrue(os.path.exists(os.path.join(data, "crash.log")))


if __name__ == "__main__":
    unittest.main()
