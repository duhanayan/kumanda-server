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
        # Without WebView2/pythonnet on Windows: open the screen in the browser instead of crashing.
        data = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(data, ignore_errors=True))
        env = mock.patch.dict(os.environ, {"KUMANDA_DATA_DIR": data})
        env.start()
        self.addCleanup(env.stop)
        import server
        data_patch = mock.patch.object(server, "DATA_DIR", data)  # do not write into the repo folder
        data_patch.start()
        self.addCleanup(data_patch.stop)
        self.addCleanup(setattr, server, "PORT", server.PORT)  # make_server changes it
        real_make_server = server.make_server

        def make_server(port):
            # Without background loops (they would live for the whole test process and call other tests'
            # fake clients); the server shuts down at the end of the test.
            httpd = real_make_server(port, background=False)
            self.addCleanup(httpd.server_close)
            self.addCleanup(httpd.shutdown)
            return httpd

        make_patch = mock.patch.object(server, "make_server", make_server)
        make_patch.start()
        self.addCleanup(make_patch.stop)
        with socket.socket() as sock:  # a free port, not a fixed one: parallel test processes must not collide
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
        self.assertEqual(seen["status"], 200, "the server must run while the message is shown")
        self.assertEqual(seen["url"], f"http://127.0.0.1:{port}/desktop.html")
        self.assertTrue(os.path.exists(os.path.join(data, "crash.log")))


if __name__ == "__main__":
    unittest.main()
