"""Kumanda — QR ile eşleştirme (sözleşme v1).

QR içeriği:
    https://kumanda.site/pair#v=1&hosts=192.168.1.4,10.0.0.12&port=8765&key=C5l36E25&name=DUHAN-PC

Telefonda uygulama yüklüyse bağlantı onu doğrudan açar (Universal Link / App Link); yüklü değilse
kumanda.site/pair sayfası mağazaya yönlendirir. Bilgiler `#` sonrasında durur: tarayıcı onları siteye
göndermez. Telefon uygulaması eski `kumanda://pair?...` biçimini de kabul eder.

`hosts`: bilgisayarın yerel ağ IPv4 adresleri, en olası ilk sırada (varsayılan rotanın
arayüzü önce; loopback, 169.254.* ve sanal bağdaştırıcılar atlanır).

QR çizimi için `segno` gerekir (requirements.txt). Yüklü değilse sunucu yine çalışır,
sadece QR gösterilmez.
"""

import ipaddress
import os
import re
import socket
import subprocess
import sys
from urllib.parse import quote

PAIR_VERSION = 1
# Eski alan adı bilerek kalıyor: 1.6.0 uygulaması (QR tarayıcısı ve Universal Link) yalnız kumanda.site'ı tanır.
# kumanda.site leagueremote.com'a yönlenir. 1.6.0 kullanımdan kalkınca "https://leagueremote.com/pair#" yapılacak.
PAIR_BASE = "https://kumanda.site/pair#"

# Sanal / tünel bağdaştırıcıları: ad bu öneklerden biriyle başlarsa…
VIRTUAL_PREFIXES = (
    "docker", "br-", "veth", "virbr", "vmnet", "vboxnet", "utun", "tun", "tap", "awdl", "llw",
    "bridge", "anpi", "gif", "stf", "zt", "tailscale", "wg", "ham",
)
# …ya da bu sözcüklerden birini içerirse (Windows bağdaştırıcı adları) atlanır
VIRTUAL_WORDS = (
    "vethernet", "virtualbox", "vmware", "hyper-v", "wsl", "docker", "loopback", "pseudo",
    "tailscale", "zerotier", "wireguard", "hamachi", "tunnel", "vpn", "bluetooth", "tap-windows",
)


def is_virtual(name):
    n = (name or "").strip().lower()
    if not n:
        return False
    if re.fullmatch(r"lo\d*", n) or n.startswith(VIRTUAL_PREFIXES):
        return True
    return any(w in n for w in VIRTUAL_WORDS)


def usable_ip(ip):
    """Telefonun ulaşabileceği türden bir IPv4 mü (loopback, 169.254.*, çoklu yayın vb. değil)."""
    try:
        a = ipaddress.IPv4Address(ip)
    except ValueError:
        return False
    if a.is_loopback or a.is_link_local or a.is_multicast or a.is_unspecified or a.is_reserved:
        return False
    if a in ipaddress.IPv4Network("198.18.0.0/15"):  # bazı VPN'lerin sahte ağı
        return False
    return True


def select_hosts(default_ip, interfaces):
    """Eşleştirmede kullanılacak adresleri sıralar.

    default_ip: varsayılan rotanın kaynak adresi (None olabilir)
    interfaces: [(arayüz_adı, ipv4), ...]
    Sıra: varsayılan rota (sanal bir arayüzde değilse) → özel ağ (192.168/10/172.16)
    adresleri → diğerleri. Tekrarlar atılır.
    """
    virtual_ips = {ip for name, ip in interfaces if is_virtual(name)}
    real = [ip for name, ip in interfaces if not is_virtual(name) and usable_ip(ip)]
    out = []
    if default_ip and usable_ip(default_ip) and default_ip not in virtual_ips:
        out.append(default_ip)
    private = [ip for ip in real if ipaddress.IPv4Address(ip).is_private]
    public = [ip for ip in real if not ipaddress.IPv4Address(ip).is_private]
    for ip in private + public:
        if ip not in out:
            out.append(ip)
    return out


def pair_url(hosts, port, key, name=None):
    """QR'a yazılacak eşleşme bağlantısı (https://kumanda.site/pair#...)."""
    parts = [f"v={PAIR_VERSION}", "hosts=" + ",".join(hosts), f"port={int(port)}", "key=" + quote(key, safe="")]
    if name:
        parts.append("name=" + quote(name, safe=""))
    return PAIR_BASE + "&".join(parts)


def pair_info(name, hosts, port):
    """GET /api/pair-info yanıtı."""
    return {"v": PAIR_VERSION, "name": name, "hosts": list(hosts), "port": int(port)}


# ---------------------------------------------------------------------------
# Sistemden okuma (test edilmeyen, işletim sistemine bağlı kısım)
# ---------------------------------------------------------------------------
def _run(cmd, timeout=3):
    kw = {}
    if sys.platform.startswith("win"):
        kw["creationflags"] = 0x08000000  # CREATE_NO_WINDOW: pencereli uygulamada konsol açılmasın
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, errors="replace", **kw).stdout
    except Exception:
        return ""


def default_route_ip():
    """Varsayılan rotanın kaynak adresi (dışarı paket göndermez)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()


def parse_ifconfig(text):
    """macOS/BSD/Linux `ifconfig` çıktısı → [(ad, ip)]."""
    out, name = [], None
    for line in text.splitlines():
        m = re.match(r"^([^\s:]+):?\s", line)
        if m and not line[0].isspace():
            name = m.group(1).rstrip(":")
            continue
        m = re.search(r"\binet (?:addr:)?(\d+\.\d+\.\d+\.\d+)", line)
        if m and name:
            out.append((name, m.group(1)))
    return out


def parse_ip_addr(text):
    """Linux `ip -4 -o addr` çıktısı → [(ad, ip)]."""
    out = []
    for line in text.splitlines():
        m = re.match(r"^\d+:\s+(\S+)\s+inet\s+(\d+\.\d+\.\d+\.\d+)", line)
        if m:
            out.append((m.group(1), m.group(2)))
    return out


def parse_ipconfig(text):
    """Windows `ipconfig` çıktısı → [(bağdaştırıcı adı, ip)]. Dil bağımsız: başlıklar
    girintisiz ve ':' ile biter, adres satırları girintili ve 'IPv4' içerir."""
    out, name = [], None
    for line in text.splitlines():
        if line and not line[0].isspace() and line.rstrip().endswith(":"):
            name = line.rstrip()[:-1].strip()
            continue
        if "IPv4" in line and name:
            m = re.search(r"(\d+\.\d+\.\d+\.\d+)", line)
            if m:
                out.append((name, m.group(1)))
    return out


def list_interfaces():
    if sys.platform.startswith("win"):
        return parse_ipconfig(_run(["ipconfig"]))
    if sys.platform.startswith("linux"):
        found = parse_ip_addr(_run(["ip", "-4", "-o", "addr"]))
        if found:
            return found
    return parse_ifconfig(_run(["ifconfig"]))


def lan_hosts():
    """Bu bilgisayarın telefondan ulaşılabilecek IPv4 adresleri (en olası ilk)."""
    hosts = select_hosts(default_route_ip(), list_interfaces())
    if not hosts:
        try:
            ips = socket.gethostbyname_ex(socket.gethostname())[2]
        except OSError:
            ips = []
        hosts = [ip for ip in ips if usable_ip(ip)]
    return hosts


def computer_name():
    """Uygulamada gösterilecek bilgisayar adı (ör. "Duhan'ın MacBook'u", "DUHAN-PC")."""
    if sys.platform == "darwin":
        name = _run(["scutil", "--get", "ComputerName"]).strip()
        if name:
            return name
    if sys.platform.startswith("win") and os.environ.get("COMPUTERNAME"):
        return os.environ["COMPUTERNAME"]
    name = socket.gethostname() or "Kumanda"
    return name[:-6] if name.endswith(".local") else name


# ---------------------------------------------------------------------------
# QR
# ---------------------------------------------------------------------------
def _segno():
    try:
        import segno
        return segno
    except ImportError:
        return None


def qr_svg(text, dark="#0B1220", light="#F4EBD3"):
    """QR'ı satır içi SVG olarak döndürür (boyutsuz, CSS ile ölçeklenir). segno yoksa None."""
    segno = _segno()
    if not segno:
        return None
    qr = segno.make(text, error="m", micro=False)
    return qr.svg_inline(scale=8, border=2, dark=dark, light=light, omitsize=True)


def qr_terminal(text, out=None):
    """QR'ı terminale yazar. Başarılıysa True."""
    segno = _segno()
    out = out or sys.stdout
    if not segno or out is None:
        return False
    qr = segno.make(text, error="m", micro=False)
    try:
        qr.terminal(out=out, compact=True, border=2)
        return True
    except (UnicodeEncodeError, OSError, ValueError):
        pass
    try:
        qr.terminal(out=out, border=2)
        return True
    except Exception:
        return False
