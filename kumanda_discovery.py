"""Kumanda — yerel ağda kendiliğinden bulunma ve onaylı eşleşme.

1. Duyuru (Bonjour / mDNS): sunucu kendini `_kumanda._tcp.local.` hizmeti olarak duyurur. Telefon
   uygulaması aynı ağdaki bilgisayarları QR okutmadan listeler. TXT kaydında gizli bir şey yoktur
   (sürüm, bilgisayar adı); erişim kodu asla duyurulmaz. `zeroconf` paketi yoksa duyuru atlanır,
   sunucu yine çalışır (QR ve elle bağlanma geçerli).

2. Onaylı eşleşme: telefon `POST /api/pair-request` ile istek açar. Bilgisayar penceresinde cihaz adı
   ve 4 haneli bir kod görünür; kullanıcı "İzin ver" derse telefon (aynı kodu kendi ekranında da
   gösterir) `GET /api/pair-request?id=…` ile erişim kodunu bir kez alır. İzin verilmeden kod verilmez.
"""

import secrets
import socket
import threading
import time

SERVICE_TYPE = "_kumanda._tcp.local."
PAIR_REQUEST_TTL = 120  # sn: bu sürede karar verilmezse istek düşer
MAX_PENDING = 4  # aynı anda bekleyen istek sınırı (ağdaki biri pencereyi istekle doldurmasın)
DEVICE_NAME_MAX = 40


class PairRequests:
    """Bekleyen eşleşme istekleri. Saat [clock] testlerde değiştirilebilir."""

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
        """Yeni istek: (id, "") veya sınır doluysa None. Aynı IP'nin eski bekleyen isteği silinir.

        Karşılaştırma kodu artık yok: bağlı telefon yoksa sunucu isteği hemen onaylar, varsa bilgisayarda
        yalnız izin sorulur. İkinci öğe eski uygulamalarla uyum için boş dize olarak kalır.
        [takeover]: istek zaten erişim kodunu bilen (eşleşmiş) bir telefondan.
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
        """Bilgisayar penceresinde gösterilecek bekleyen istekler (eskiden yeniye)."""
        with self._lock:
            self._prune()
            items = sorted((r for r in self._items.values() if r["status"] == "pending"), key=lambda r: r["created"])
            return [{"id": r["id"], "device": r["device"], "code": r["code"], "ip": r["ip"],
                     "takeover": r.get("takeover", False)} for r in items]

    def decide(self, rid, allow):
        """Kullanıcının kararı. İstek yoksa/süresi dolduysa False."""
        with self._lock:
            self._prune()
            r = self._items.get(rid)
            if not r or r["status"] != "pending":
                return False
            r["status"] = "approved" if allow else "denied"
            return True

    def status(self, rid, ip, key_fn):
        """Telefonun yoklaması: pending | approved (+key, bir kez) | denied | expired.

        Erişim kodu yalnız isteği açan IP'ye ve bir kez verilir; sonra istek silinir.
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


class Advertiser:
    """`_kumanda._tcp` hizmetini duyurur. Adresler değişirse (Wi-Fi değişti) kaydı yeniler."""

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

        # Hizmet adı ağda benzersiz olmalı; aynı adlı iki bilgisayarda zeroconf çakışmayı kendi çözer.
        label = "".join(ch for ch in self.name if ch.isprintable() and ch != ".")[:50] or "Kumanda"
        return ServiceInfo(
            SERVICE_TYPE,
            f"{label}.{SERVICE_TYPE}",
            addresses=[socket.inet_aton(h) for h in hosts],
            port=self.port,
            properties={"v": "1", "name": self.name, "ver": self.version},
            server=f"kumanda-{secrets.token_hex(3)}.local.",
        )

    def _sync(self):
        hosts = list(self.hosts_fn() or [])
        if hosts == self._hosts:
            return
        if self._info is not None:
            self._zc.unregister_service(self._info)
            self._info = None
        self._hosts = hosts
        if hosts:
            self._info = self._service_info(hosts)
            self._zc.register_service(self._info, allow_name_change=True)

    def _run(self):
        try:
            from zeroconf import IPVersion, Zeroconf

            self._zc = Zeroconf(ip_version=IPVersion.V4Only)
        except Exception as e:  # noqa: BLE001 - paket yok ya da ağ arayüzü açılamadı
            print(f"  bulunma: kapalı ({e.__class__.__name__})")
            return
        while not self._stop.is_set():
            try:
                self._sync()
            except Exception as e:  # noqa: BLE001 - bir sonraki turda tekrar denenir
                print(f"  bulunma: duyuru hatası ({e.__class__.__name__}: {e})")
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


def available():
    try:
        import zeroconf  # noqa: F401
    except ImportError:
        return False
    return True
