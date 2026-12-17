"""The window's "start when the computer starts" switch: AutostartControl and /api/desktop/autostart."""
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

import kumanda_tray  # noqa: E402


class FakeRegistry:
    def __init__(self):
        self.value = None

    def get(self):
        return self.value

    def set(self, value):
        self.value = value

    def delete(self):
        self.value = None


def control(tmp, frozen=True):
    settings = kumanda_tray.DesktopSettings(tmp)
    reg = FakeRegistry()
    auto = kumanda_tray.Autostart(platform="win32", frozen=frozen, exe=r"C:\\App\\Kumanda.exe", registry=reg)
    return kumanda_tray.AutostartControl(settings, auto), reg


class ControlTest(unittest.TestCase):
    def test_switch_saves_the_choice_and_the_system_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            c, reg = control(tmp)
            self.assertEqual(c.status(), {"available": True, "enabled": True})  # on by default
            self.assertEqual(c.set(False), {"available": True, "enabled": False})
            self.assertIsNone(reg.value)
            self.assertFalse(kumanda_tray.DesktopSettings(tmp).autostart)  # saved for the next start
            self.assertEqual(c.set(True), {"available": True, "enabled": True})
            self.assertIn("--background", reg.value)

    def test_copy_run_from_source_is_not_available(self):
        with tempfile.TemporaryDirectory() as tmp:
            c, reg = control(tmp, frozen=False)
            self.assertFalse(c.status()["available"])
            c.set(True)
            self.assertIsNone(reg.value)  # nothing is written to the system


class EndpointTest(unittest.TestCase):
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
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/desktop/autostart", data=data,
                                     method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except HTTPError as e:
            with e:
                return e.code, json.loads(e.read() or b"{}")

    def test_without_the_window_it_is_unavailable(self):
        with mock.patch.object(self.server, "autostart_control", None):
            self.assertEqual(self.call("GET"), (200, {"available": False, "enabled": False}))
            self.assertEqual(self.call("POST", {"enabled": False})[0], 400)

    def test_switch_through_the_api(self):
        with tempfile.TemporaryDirectory() as tmp:
            c, reg = control(tmp)
            with mock.patch.object(self.server, "autostart_control", c):
                self.assertEqual(self.call("GET", desktop=False)[0], 403)  # only the desktop window
                self.assertEqual(self.call("GET")[1], {"available": True, "enabled": True})
                self.assertEqual(self.call("POST", {"enabled": "no"})[0], 400)
                self.assertEqual(self.call("POST", {"enabled": False}), (200, {"available": True, "enabled": False}))
                self.assertIsNone(reg.value)
                self.assertEqual(self.server.desktop_info()["autostart"], {"available": True, "enabled": False})


if __name__ == "__main__":
    unittest.main()
