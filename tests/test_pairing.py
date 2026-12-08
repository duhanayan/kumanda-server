"""Eşleştirmenin saf parçaları: adres seçimi, QR adresi, ipconfig/ifconfig çözümleme."""
import os
import sys
import unittest
from urllib.parse import parse_qs, unquote, urlparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import kumanda_pairing as p  # noqa: E402


class SelectHostsTest(unittest.TestCase):
    def test_default_route_first(self):
        ifs = [("en1", "10.0.0.12"), ("en0", "192.168.1.4")]
        self.assertEqual(p.select_hosts("192.168.1.4", ifs), ["192.168.1.4", "10.0.0.12"])

    def test_skips_loopback_linklocal_and_virtual(self):
        ifs = [("lo0", "127.0.0.1"), ("en0", "192.168.1.4"), ("en5", "169.254.10.2"),
               ("docker0", "172.17.0.1"), ("utun3", "10.8.0.2"), ("bridge100", "192.168.64.1"),
               ("vEthernet (WSL)", "172.28.0.1")]
        self.assertEqual(p.select_hosts("192.168.1.4", ifs), ["192.168.1.4"])

    def test_default_route_on_vpn_is_dropped(self):
        ifs = [("utun4", "10.8.0.2"), ("en0", "192.168.1.4")]
        self.assertEqual(p.select_hosts("10.8.0.2", ifs), ["192.168.1.4"])

    def test_private_before_public_and_no_duplicates(self):
        ifs = [("en0", "84.1.2.3"), ("en1", "192.168.1.4"), ("en1", "192.168.1.4")]
        self.assertEqual(p.select_hosts(None, ifs), ["192.168.1.4", "84.1.2.3"])

    def test_unknown_default_without_interfaces(self):
        self.assertEqual(p.select_hosts("192.168.1.4", []), ["192.168.1.4"])
        self.assertEqual(p.select_hosts("127.0.0.1", []), [])
        self.assertEqual(p.select_hosts(None, []), [])

    def test_is_virtual(self):
        for name in ("lo", "lo0", "docker0", "br-1a2b", "veth12", "utun0", "awdl0", "vmnet8", "vboxnet0",
                     "Ethernet adapter vEthernet (Default Switch)", "VirtualBox Host-Only Network",
                     "Ethernet bağdaştırıcısı Tailscale"):
            self.assertTrue(p.is_virtual(name), name)
        for name in ("en0", "eth0", "wlp3s0", "enp0s31f6", "Wireless LAN adapter Wi-Fi",
                     "Ethernet adapter Ethernet", "Kablosuz LAN bağdaştırıcısı Wi-Fi", "Local Area Connection"):
            self.assertFalse(p.is_virtual(name), name)


class PairUrlTest(unittest.TestCase):
    def test_contract_example(self):
        url = p.pair_url(["192.168.1.4", "10.0.0.12"], 8765, "C5l36E25", "DUHAN-PC")
        self.assertEqual(url, "https://kumanda.site/pair#v=1&hosts=192.168.1.4,10.0.0.12&port=8765&key=C5l36E25&name=DUHAN-PC")

    def test_encoding_round_trip(self):
        name, key = "Duhan'ın MacBook'u & 2", "a-b_c+d/="
        u = urlparse(p.pair_url(["192.168.1.4"], 8799, key, name))
        self.assertEqual((u.scheme, u.netloc, u.path), ("https", "kumanda.site", "/pair"))
        self.assertEqual(u.query, "")  # bilgiler sunucuya gitmesin diye # sonrasında
        q = parse_qs(u.fragment)
        self.assertEqual(q["v"], ["1"])
        self.assertEqual(q["port"], ["8799"])
        self.assertEqual(q["key"], [key])
        self.assertEqual(q["name"], [name])
        self.assertEqual(q["hosts"][0].split(","), ["192.168.1.4"])
        self.assertNotIn(" ", u.fragment)
        self.assertEqual(unquote(u.fragment.split("name=")[1]), name)

    def test_name_optional(self):
        self.assertNotIn("name=", p.pair_url(["1.2.3.4"], 1, "k", None))

    def test_pair_info(self):
        self.assertEqual(p.pair_info("PC", ["192.168.1.4"], "8765"),
                         {"v": 1, "name": "PC", "hosts": ["192.168.1.4"], "port": 8765})


class ParseTest(unittest.TestCase):
    def test_ifconfig_macos(self):
        text = """lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384
\tinet 127.0.0.1 netmask 0xff000000
en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tether aa:bb:cc:dd:ee:ff
\tinet6 fe80::1%en0 prefixlen 64 scopeid 0x4
\tinet 192.168.1.4 netmask 0xffffff00 broadcast 192.168.1.255
utun2: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1380
\tinet 10.8.0.2 --> 10.8.0.1 netmask 0xffffffff
"""
        self.assertEqual(p.parse_ifconfig(text), [("lo0", "127.0.0.1"), ("en0", "192.168.1.4"), ("utun2", "10.8.0.2")])

    def test_ip_addr_linux(self):
        text = """1: lo    inet 127.0.0.1/8 scope host lo\\       valid_lft forever preferred_lft forever
2: wlp3s0    inet 192.168.1.7/24 brd 192.168.1.255 scope global dynamic wlp3s0\\       valid_lft 1234sec
3: docker0    inet 172.17.0.1/16 brd 172.17.255.255 scope global docker0\\       valid_lft forever
"""
        self.assertEqual(p.parse_ip_addr(text), [("lo", "127.0.0.1"), ("wlp3s0", "192.168.1.7"), ("docker0", "172.17.0.1")])

    def test_ipconfig_windows_english(self):
        text = """
Windows IP Configuration


Ethernet adapter vEthernet (WSL):

   Connection-specific DNS Suffix  . :
   IPv4 Address. . . . . . . . . . . : 172.28.0.1
   Subnet Mask . . . . . . . . . . . : 255.255.240.0

Wireless LAN adapter Wi-Fi:

   Connection-specific DNS Suffix  . : home
   IPv4 Address. . . . . . . . . . . : 192.168.1.4(Preferred)
   Subnet Mask . . . . . . . . . . . : 255.255.255.0
   Default Gateway . . . . . . . . . : 192.168.1.1
"""
        found = p.parse_ipconfig(text)
        self.assertEqual(found, [("Ethernet adapter vEthernet (WSL)", "172.28.0.1"), ("Wireless LAN adapter Wi-Fi", "192.168.1.4")])
        self.assertEqual(p.select_hosts("172.28.0.1", found), ["192.168.1.4"])

    def test_ipconfig_windows_turkish(self):
        text = """
Kablosuz LAN bağdaştırıcısı Wi-Fi:

   IPv4 Adresi . . . . . . . . . . . : 192.168.1.4
   Alt Ağ Maskesi. . . . . . . . . . : 255.255.255.0
   Varsayılan Ağ Geçidi. . . . . . . : 192.168.1.1
"""
        self.assertEqual(p.parse_ipconfig(text), [("Kablosuz LAN bağdaştırıcısı Wi-Fi", "192.168.1.4")])


class QrTest(unittest.TestCase):
    def test_qr_svg_when_segno_available(self):
        if p._segno() is None:
            self.skipTest("segno yüklü değil")
        svg = p.qr_svg("https://kumanda.site/pair#v=1")
        self.assertTrue(svg.startswith("<svg"))
        self.assertNotIn("width=", svg.split(">")[0])  # boyutsuz: CSS ile ölçeklenir


if __name__ == "__main__":
    unittest.main()
