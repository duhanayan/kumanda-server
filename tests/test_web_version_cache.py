"""web_version(): arayüz klasörü her durum sorgusunda taranmaz, sonuç kısa süre saklanır."""

import os
import tempfile
import unittest
from unittest import mock

import server


class WebVersionCacheTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        os.makedirs(os.path.join(self.dir.name, "i18n"))
        self.file = os.path.join(self.dir.name, "i18n", "tr.js")
        with open(self.file, "w") as f:
            f.write("x")
        os.utime(self.file, ns=(1_000, 1_000))
        patches = [mock.patch.object(server, "WEB_DIR", self.dir.name),
                   mock.patch.dict(server._web_version, {"value": "", "at": None})]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_scan_once_within_ttl(self):
        with mock.patch.object(server.os, "walk", wraps=os.walk) as walk:
            first = server.web_version(now=100.0)
            self.assertEqual(server.web_version(now=100.0 + server.WEB_VERSION_TTL - 1), first)
            self.assertEqual(walk.call_count, 1)
        self.assertEqual(first, "1000")

    def test_change_seen_after_ttl(self):
        self.assertEqual(server.web_version(now=100.0), "1000")
        os.utime(self.file, ns=(2_000, 2_000))
        self.assertEqual(server.web_version(now=101.0), "1000")
        self.assertEqual(server.web_version(now=100.0 + server.WEB_VERSION_TTL), "2000")


if __name__ == "__main__":
    unittest.main()
