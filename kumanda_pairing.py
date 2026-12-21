"""League Remote - QR pairing (contract v1).

QR content:
    https://leagueremote.com/pair#v=1&hosts=192.168.1.4,10.0.0.12&port=8765&key=C5l36E25&name=ALEX-PC

If the app is installed, the link opens it directly (Universal Link / App Link); if not, the
leagueremote.com/pair page opens the App Store on an iPhone, and shows the download page elsewhere. The data sits after `#`: the browser never sends it
to the site. The phone app also accepts the old `kumanda://pair?...` format.

`hosts`: the computer's local network IPv4 addresses, most likely first (default route
interface first; loopback, 169.254.* and virtual adapters are skipped).

Drawing the QR needs `segno` (requirements.txt). Without it the server still runs,
only the QR is not shown.
"""

import ipaddress
import os
import re
import socket
import subprocess
import sys
from urllib.parse import quote

PAIR_VERSION = 1
# Phone app 1.7.0 and later accept leagueremote.com links (in-app scanner and Universal Link). App 1.6.0 knew only the
# old kumanda.site domain; it is no longer supported (the desktop asks for app 1.7.0 or later).
PAIR_BASE = "https://leagueremote.com/pair#"

# Virtual / tunnel adapters: skipped if the name starts with one of these prefixes…
VIRTUAL_PREFIXES = (
    "docker", "br-", "veth", "virbr", "vmnet", "vboxnet", "utun", "tun", "tap", "awdl", "llw",
    "bridge", "anpi", "gif", "stf", "zt", "tailscale", "wg", "ham",
)
# …or contains one of these words (Windows adapter names)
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
    """Whether this is an IPv4 the phone can reach (not loopback, 169.254.*, multicast etc.)."""
    try:
        a = ipaddress.IPv4Address(ip)
    except ValueError:
        return False
    if a.is_loopback or a.is_link_local or a.is_multicast or a.is_unspecified or a.is_reserved:
        return False
    if a in ipaddress.IPv4Network("198.18.0.0/15"):  # fake network used by some VPNs
        return False
    return True


def select_hosts(default_ip, interfaces):
    """Orders the addresses used for pairing.

    default_ip: source address of the default route (may be None)
    interfaces: [(interface_name, ipv4), ...]
    Order: default route (unless on a virtual interface) → private network (192.168/10/172.16)
    addresses → others. Duplicates are dropped.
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
    """The pairing link written into the QR (https://leagueremote.com/pair#...)."""
    parts = [f"v={PAIR_VERSION}", "hosts=" + ",".join(hosts), f"port={int(port)}", "key=" + quote(key, safe="")]
    if name:
        parts.append("name=" + quote(name, safe=""))
    return PAIR_BASE + "&".join(parts)


def pair_info(name, hosts, port):
    """The GET /api/pair-info response."""
    return {"v": PAIR_VERSION, "name": name, "hosts": list(hosts), "port": int(port)}


# ---------------------------------------------------------------------------
# Reading from the system (untested, OS-dependent part)
# ---------------------------------------------------------------------------
def _run(cmd, timeout=3):
    kw = {}
    if sys.platform.startswith("win"):
        kw["creationflags"] = 0x08000000  # CREATE_NO_WINDOW: no console window from the windowed app
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, errors="replace", **kw).stdout
    except Exception:
        return ""


def default_route_ip():
    """Source address of the default route (sends no packets out)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()


def parse_ifconfig(text):
    """macOS/BSD/Linux `ifconfig` output → [(name, ip)]."""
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
    """Linux `ip -4 -o addr` output → [(name, ip)]."""
    out = []
    for line in text.splitlines():
        m = re.match(r"^\d+:\s+(\S+)\s+inet\s+(\d+\.\d+\.\d+\.\d+)", line)
        if m:
            out.append((m.group(1), m.group(2)))
    return out


def parse_ipconfig(text):
    """Windows `ipconfig` output → [(adapter name, ip)]. Language independent: headers are
    unindented and end with ':', address lines are indented and contain 'IPv4'."""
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
    """This computer's IPv4 addresses reachable from the phone (most likely first)."""
    hosts = select_hosts(default_route_ip(), list_interfaces())
    if not hosts:
        try:
            ips = socket.gethostbyname_ex(socket.gethostname())[2]
        except OSError:
            ips = []
        hosts = [ip for ip in ips if usable_ip(ip)]
    return hosts


def computer_name():
    """The computer name shown in the app (e.g. "Alex's MacBook", "ALEX-PC")."""
    if sys.platform == "darwin":
        name = _run(["scutil", "--get", "ComputerName"]).strip()
        if name:
            return name
    if sys.platform.startswith("win") and os.environ.get("COMPUTERNAME"):
        return os.environ["COMPUTERNAME"]
    name = socket.gethostname() or "League Remote"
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
    """Returns the QR as inline SVG (unsized, scaled by CSS). None without segno."""
    segno = _segno()
    if not segno:
        return None
    qr = segno.make(text, error="m", micro=False)
    return qr.svg_inline(scale=8, border=2, dark=dark, light=light, omitsize=True)


def qr_terminal(text, out=None):
    """Prints the QR to the terminal. True on success."""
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
