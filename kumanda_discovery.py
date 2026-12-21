"""League Remote - automatic discovery on the local network and approved pairing.

1. Announcement (Bonjour / mDNS): the server announces itself as a `_kumanda._tcp.local.` service. The phone
   app lists computers on the same network without scanning a QR. The TXT record holds nothing secret
   (version, computer name); the access key is never announced. On macOS the system's own Bonjour service
   (mDNSResponder) announces; elsewhere the `zeroconf` package. Without either, no announcement; the server
   still runs (QR and manual connection work).

2. Approved pairing: the phone opens a request with `POST /api/pair-request`. The computer window shows the
   device name and a 4-digit code; if the user clicks "Allow", the phone (which shows the same code too)
   gets the access key once with `GET /api/pair-request?id=…`. No key without approval.
"""

import ctypes
import ctypes.util
import select
import secrets
import socket
import sys
import threading
import time

SERVICE_TYPE = "_kumanda._tcp.local."
PAIR_REQUEST_TTL = 120  # s: the request expires without a decision in this time
MAX_PENDING = 4  # max pending requests (so no one on the network can flood the window)
DEVICE_NAME_MAX = 40


class PairRequests:
    """Pending pairing requests. Tests can replace the [clock]."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._items = {}  # id -> dict

    def _prune(self):
        now = self._clock()
        for rid in [rid for rid, r in self._items.items() if now - r["created"] > PAIR_REQUEST_TTL]:
            del self._items[rid]

    @staticmethod
    def clean_name(name):
        text = " ".join(str(name or "").split())[:DEVICE_NAME_MAX]
        return "".join(ch for ch in text if ch.isprintable()) or "Telefon"

    def create(self, device, ip, takeover=False):
        """New request: (id, "") or None if the limit is reached. The same IP's older pending request is removed.

        No comparison code anymore: with no phone connected the server approves at once, otherwise the
        computer only asks for permission. The second item stays an empty string for old apps.
        [takeover]: the request comes from a phone that already knows the access key (paired).
        """
        with self._lock:
            self._prune()
            for rid in [rid for rid, r in self._items.items() if r["ip"] == ip and r["status"] == "pending"]:
                del self._items[rid]
            if sum(1 for r in self._items.values() if r["status"] == "pending") >= MAX_PENDING:
                return None
            rid = secrets.token_urlsafe(16)
            code = ""
            self._items[rid] = {"id": rid, "code": code, "device": self.clean_name(device), "ip": ip,
                                "takeover": bool(takeover), "status": "pending", "created": self._clock()}
            return rid, code

    def pending(self):
        """Pending requests to show in the computer window (oldest first)."""
        with self._lock:
            self._prune()
            items = sorted((r for r in self._items.values() if r["status"] == "pending"), key=lambda r: r["created"])
            return [{"id": r["id"], "device": r["device"], "code": r["code"], "ip": r["ip"],
                     "takeover": r.get("takeover", False)} for r in items]

    def decide(self, rid, allow):
        """The user's decision. False if the request is missing/expired."""
        with self._lock:
            self._prune()
            r = self._items.get(rid)
            if not r or r["status"] != "pending":
                return False
            r["status"] = "approved" if allow else "denied"
            return True

    def status(self, rid, ip, key_fn):
        """The phone's poll: pending | approved (+key, once) | denied | expired.

        The access key goes only to the requesting IP, and only once; then the request is removed.
        """
        with self._lock:
            self._prune()
            r = self._items.get(rid)
            if not r or r["ip"] != ip:
                return {"status": "expired"}
            if r["status"] == "approved":
                del self._items[rid]
                return {"status": "approved", "key": key_fn()}
            if r["status"] == "denied":
                del self._items[rid]
                return {"status": "denied"}
            return {"status": "pending"}


def service_label(name):
    """Bonjour service name: unprintable characters and dots removed, capped at 50 characters."""
    return "".join(ch for ch in name if ch.isprintable() and ch != ".")[:50] or "League Remote"


def txt_record(properties):
    """TXT record wire format: each `key=value` pair starts with a length byte (at most 255 bytes)."""
    out = b""
    for key, value in properties.items():
        item = f"{key}={value}".encode("utf-8")[:255]
        out += bytes([len(item)]) + item
    return out


class Advertiser:
    """Announces the `_kumanda._tcp` service. Renews the record if the addresses change (Wi-Fi changed)."""

    def __init__(self, name, port, version, hosts_fn, interval=30):
        self.name = name
        self.port = port
        self.version = version
        self.hosts_fn = hosts_fn
        self.interval = interval
        self._zc = None
        self._info = None
        self._hosts = None
        self._stop = threading.Event()

    def _service_info(self, hosts):
        from zeroconf import ServiceInfo

        # The service name must be unique on the network; zeroconf resolves clashes between same-named computers.
        return ServiceInfo(
            SERVICE_TYPE,
            f"{service_label(self.name)}.{SERVICE_TYPE}",
            addresses=[socket.inet_aton(h) for h in hosts],
            port=self.port,
            properties={"v": "1", "name": self.name, "ver": self.version},
            server=f"kumanda-{secrets.token_hex(3)}.local.",
        )

    def _new_zeroconf(self):
        from zeroconf import IPVersion, Zeroconf

        return Zeroconf(ip_version=IPVersion.V4Only)

    def _sync(self):
        hosts = list(self.hosts_fn() or [])
        if hosts == self._hosts:
            return
        if self._info is not None:
            self._zc.unregister_service(self._info)
            self._info = None
            # If the addresses changed, so did the interfaces: zeroconf binds its sockets to the interfaces at
            # startup and the old ones are not heard on the new network. Start over.
            try:
                self._zc.close()
            except Exception:  # noqa: BLE001
                pass
            self._zc = self._new_zeroconf()
        self._hosts = hosts
        if hosts:
            self._info = self._service_info(hosts)
            self._zc.register_service(self._info, allow_name_change=True)

    def _run(self):
        try:
            self._zc = self._new_zeroconf()
        except Exception as e:  # noqa: BLE001 - package missing or network interface failed to open
            print(f"  discovery: off ({e.__class__.__name__})")
            return
        while not self._stop.is_set():
            try:
                self._sync()
            except Exception as e:  # noqa: BLE001 - retried on the next round
                print(f"  discovery: announce error ({e.__class__.__name__}: {e})")
                self._hosts = None
            self._stop.wait(self.interval)
        try:
            if self._info is not None:
                self._zc.unregister_service(self._info)
            self._zc.close()
        except Exception:  # noqa: BLE001
            pass

    def start(self):
        threading.Thread(target=self._run, name="discovery", daemon=True).start()
        return self

    def stop(self):
        self._stop.set()


class SystemAdvertiser:
    """macOS: registers the `_kumanda._tcp` service with the system Bonjour service (mDNSResponder).

    Why: `zeroconf` sets up its multicast sockets once at startup. When a network interface briefly drops and
    comes back (Wi-Fi reconnected, cable plugged in; even with the same IP) those sockets lose membership and
    the announcement stays only on the loopback interface (lo0): the server runs, the phone cannot see it.
    The system service watches interfaces itself and renews the record on sleep/wake and address changes; the
    record is tied to a connection this process holds open, so it is removed when the process exits (even on crash).
    """

    _REPLY = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int32, ctypes.c_char_p,
                              ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p)

    def __init__(self, name, port, version, hosts_fn=None, retry=5.0, poll=1.0, lib=None):
        self.name = name
        self.port = port
        self.version = version
        self.retry = retry
        self.poll = poll
        self._thread = None
        self.registered_name = None  # name given by the system (may be "Name (2)" on a clash)
        self.registrations = 0
        self._lib = lib or self.load()
        self._ref = None
        self._stop = threading.Event()
        self._callback = self._REPLY(self._on_reply)  # must live as long as the C side holds it

    @staticmethod
    def load():
        """The system library that provides `DNSServiceRegister`; None if missing."""
        if sys.platform != "darwin":
            return None
        try:
            lib = ctypes.CDLL(ctypes.util.find_library("System") or "/usr/lib/libSystem.B.dylib")
            lib.DNSServiceRegister.restype = ctypes.c_int32
            lib.DNSServiceRegister.argtypes = [
                ctypes.POINTER(ctypes.c_void_p), ctypes.c_uint32, ctypes.c_uint32, ctypes.c_char_p, ctypes.c_char_p,
                ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint16, ctypes.c_uint16, ctypes.c_char_p,
                SystemAdvertiser._REPLY, ctypes.c_void_p]
            lib.DNSServiceRefSockFD.restype = ctypes.c_int
            lib.DNSServiceRefSockFD.argtypes = [ctypes.c_void_p]
            lib.DNSServiceProcessResult.restype = ctypes.c_int32
            lib.DNSServiceProcessResult.argtypes = [ctypes.c_void_p]
            lib.DNSServiceRefDeallocate.restype = None
            lib.DNSServiceRefDeallocate.argtypes = [ctypes.c_void_p]
            return lib
        except (OSError, AttributeError):
            return None

    def _on_reply(self, ref, flags, error, name, regtype, domain, context):
        if error == 0 and name:
            self.registered_name = name.decode("utf-8", "replace")

    def _register(self):
        ref = ctypes.c_void_p()
        txt = txt_record({"v": "1", "name": self.name, "ver": self.version})
        # interface 0 = all; empty domain and host = the system's local name and addresses. Port in network byte order.
        err = self._lib.DNSServiceRegister(
            ctypes.byref(ref), 0, 0, service_label(self.name).encode("utf-8"), b"_kumanda._tcp", None, None,
            socket.htons(self.port), len(txt), txt, self._callback, None)
        if err != 0 or not ref.value:
            raise OSError(f"DNSServiceRegister {err}")
        self._ref = ref
        self.registrations += 1

    def _release(self):
        if self._ref is not None:
            self._lib.DNSServiceRefDeallocate(self._ref)
            self._ref = None

    def _run(self):
        while not self._stop.is_set():
            try:
                if self._ref is None:
                    self._register()
                # Process replies: a name clash notice, or an error if the service restarted.
                fd = self._lib.DNSServiceRefSockFD(self._ref)
                readable, _, _ = select.select([fd], [], [], self.poll)
                if readable and self._lib.DNSServiceProcessResult(self._ref) != 0:
                    raise OSError("mDNSResponder connection lost")
            except Exception as e:  # noqa: BLE001 - if registration drops, it is retried shortly
                print(f"  discovery: announce error ({e.__class__.__name__}: {e})")
                self._release()
                self._stop.wait(self.retry)
        self._release()

    def start(self):
        self._thread = threading.Thread(target=self._run, name="discovery", daemon=True)
        self._thread.start()
        return self

    def stop(self, wait=None):
        """Stops the announcement; with [wait], waits that many seconds for the thread to finish."""
        self._stop.set()
        if wait and self._thread is not None:
            self._thread.join(wait)


def system_available():
    return SystemAdvertiser.load() is not None


def available():
    if system_available():
        return True
    try:
        import zeroconf  # noqa: F401
    except ImportError:
        return False
    return True


def make_advertiser(name, port, version, hosts_fn):
    """The right advertiser for this system: the system service on macOS, `zeroconf` elsewhere."""
    if system_available():
        return SystemAdvertiser(name, port, version, hosts_fn)
    return Advertiser(name, port, version, hosts_fn)
