"""Bonjour advertising: the system service on macOS, zeroconf elsewhere (kumanda_discovery)."""

import os
import socket
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import kumanda_discovery as kd  # noqa: E402


class FakeDnsSd:
    """Fake of the `DNSServiceRegister` family: counts registrations, reports a lost connection on demand."""

    def __init__(self):
        # Socket pair: on Windows select only works with sockets.
        self._r, self._w = socket.socketpair()
        self.read_fd, self.write_fd = self._r.fileno(), self._w.fileno()
        self.registered = []
        self.released = 0
        self.fail_next_result = False

    def DNSServiceRegister(self, ref, flags, iface, name, regtype, domain, host, port, txt_len, txt, cb, ctx):  # noqa: N802
        ref._obj.value = len(self.registered) + 1
        self.registered.append({"name": name, "type": regtype, "port": port, "txt": txt[:txt_len], "iface": iface})
        return 0

    def DNSServiceRefSockFD(self, ref):  # noqa: N802
        return self.read_fd

    def DNSServiceProcessResult(self, ref):  # noqa: N802
        self._r.recv(1)
        if self.fail_next_result:
            self.fail_next_result = False
            return -65563  # kDNSServiceErr_ServiceNotRunning
        return 0

    def DNSServiceRefDeallocate(self, ref):  # noqa: N802
        self.released += 1

    def close(self):
        self._r.close()
        self._w.close()

    def poke(self):
        self._w.send(b"x")


def wait_for(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


class HelpersTest(unittest.TestCase):
    def test_txt_record_is_length_prefixed(self):
        self.assertEqual(kd.txt_record({"v": "1", "name": "Ev PC"}), b"\x03v=1\x0aname=Ev PC")

    def test_txt_record_keeps_utf8(self):
        rec = kd.txt_record({"name": "Çalışma"})
        self.assertEqual(rec[0], len(rec) - 1)
        self.assertEqual(rec[1:].decode("utf-8"), "name=Çalışma")

    def test_service_label_drops_dots_and_limits_length(self):
        self.assertEqual(kd.service_label("Ev.PC"), "EvPC")
        self.assertEqual(len(kd.service_label("x" * 80)), 50)
        self.assertEqual(kd.service_label("..."), "League Remote")


class SystemAdvertiserTest(unittest.TestCase):
    def setUp(self):
        self.lib = FakeDnsSd()
        self.addCleanup(self.lib.close)

    def start(self, **kw):
        adv = kd.SystemAdvertiser("Ev PC", 8765, "1.7.0", lib=self.lib, retry=0.05, poll=0.05, **kw).start()
        self.addCleanup(adv.stop, wait=2)
        return adv

    def test_registers_on_all_interfaces_with_port_in_network_order(self):
        self.start()
        self.assertTrue(wait_for(lambda: self.lib.registered))
        r = self.lib.registered[0]
        self.assertEqual(r["name"], b"Ev PC")
        self.assertEqual(r["type"], b"_kumanda._tcp")
        self.assertEqual(r["iface"], 0)
        self.assertEqual(r["port"], socket.htons(8765))
        self.assertEqual(r["txt"], kd.txt_record({"v": "1", "name": "Ev PC", "ver": "1.7.0"}))

    def test_registers_again_when_the_system_service_drops_the_connection(self):
        adv = self.start()
        self.assertTrue(wait_for(lambda: adv.registrations == 1))
        self.lib.fail_next_result = True
        self.lib.poke()
        self.assertTrue(wait_for(lambda: adv.registrations == 2), "registration was not renewed")
        self.assertGreaterEqual(self.lib.released, 1)

    def test_reply_without_error_keeps_the_registration(self):
        adv = self.start()
        self.assertTrue(wait_for(lambda: adv.registrations == 1))
        self.lib.poke()
        time.sleep(0.3)
        self.assertEqual(adv.registrations, 1)

    def test_stop_releases_the_registration(self):
        adv = self.start()
        self.assertTrue(wait_for(lambda: adv.registrations == 1))
        adv.stop()
        self.assertTrue(wait_for(lambda: self.lib.released == 1))

    def test_name_assigned_by_the_system_is_recorded(self):
        adv = kd.SystemAdvertiser("Ev PC", 8765, "1.7.0", lib=self.lib)
        adv._on_reply(None, 0, 0, b"Ev PC (2)", b"_kumanda._tcp.", b"local.", None)
        self.assertEqual(adv.registered_name, "Ev PC (2)")
        adv._on_reply(None, 0, -65548, b"x", b"", b"", None)
        self.assertEqual(adv.registered_name, "Ev PC (2)")


class ChoiceTest(unittest.TestCase):
    def test_macos_uses_the_system_service(self):
        with mock.patch.object(kd.SystemAdvertiser, "load", staticmethod(lambda: FakeDnsSd())):
            self.assertIsInstance(kd.make_advertiser("a", 1, "1", list), kd.SystemAdvertiser)
            self.assertTrue(kd.available())

    def test_other_systems_use_zeroconf(self):
        with mock.patch.object(kd.SystemAdvertiser, "load", staticmethod(lambda: None)):
            self.assertIsInstance(kd.make_advertiser("a", 1, "1", list), kd.Advertiser)

    def test_no_library_off_macos(self):
        with mock.patch.object(kd.sys, "platform", "win32"):
            self.assertIsNone(kd.SystemAdvertiser.load())


class FakeZeroconf:
    made = []

    def __init__(self):
        self.registered, self.unregistered, self.closed = [], [], False
        FakeZeroconf.made.append(self)

    def register_service(self, info, allow_name_change=False):
        self.registered.append(info)

    def unregister_service(self, info):
        self.unregistered.append(info)

    def close(self):
        self.closed = True


class ZeroconfAdvertiserTest(unittest.TestCase):
    """zeroconf is rebuilt when the address changes: its sockets are bound to the interfaces at startup."""

    def setUp(self):
        FakeZeroconf.made = []
        self.hosts = ["192.168.1.4"]
        self.adv = kd.Advertiser("Ev PC", 8765, "1.7.0", lambda: self.hosts)
        self.adv._new_zeroconf = FakeZeroconf
        self.adv._service_info = lambda hosts: ("info", tuple(hosts))
        self.adv._zc = self.adv._new_zeroconf()

    def test_same_hosts_do_nothing(self):
        self.adv._sync()
        self.adv._sync()
        self.assertEqual(len(FakeZeroconf.made), 1)
        self.assertEqual(FakeZeroconf.made[0].registered, [("info", ("192.168.1.4",))])

    def test_changed_hosts_rebuild_the_sockets(self):
        self.adv._sync()
        self.hosts = ["10.0.0.7"]
        self.adv._sync()
        first, second = FakeZeroconf.made
        self.assertEqual(first.unregistered, [("info", ("192.168.1.4",))])
        self.assertTrue(first.closed)
        self.assertEqual(second.registered, [("info", ("10.0.0.7",))])

    def test_no_hosts_registers_nothing(self):
        self.hosts = []
        self.adv._sync()
        self.assertEqual(FakeZeroconf.made[0].registered, [])


if __name__ == "__main__":
    unittest.main()
