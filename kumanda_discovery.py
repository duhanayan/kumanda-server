"""Kumanda — yerel ağda kendiliğinden bulunma ve onaylı eşleşme.

1. Duyuru (Bonjour / mDNS): sunucu kendini `_kumanda._tcp.local.` hizmeti olarak duyurur. Telefon
   uygulaması aynı ağdaki bilgisayarları QR okutmadan listeler. TXT kaydında gizli bir şey yoktur
   (sürüm, bilgisayar adı); erişim kodu asla duyurulmaz. macOS'te duyuruyu sistemin kendi Bonjour hizmeti
   (mDNSResponder) yapar; diğer sistemlerde `zeroconf` paketi. İkisi de yoksa duyuru atlanır, sunucu yine
   çalışır (QR ve elle bağlanma geçerli).

2. Onaylı eşleşme: telefon `POST /api/pair-request` ile istek açar. Bilgisayar penceresinde cihaz adı
   ve 4 haneli bir kod görünür; kullanıcı "İzin ver" derse telefon (aynı kodu kendi ekranında da
   gösterir) `GET /api/pair-request?id=…` ile erişim kodunu bir kez alır. İzin verilmeden kod verilmez.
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


def service_label(name):
    """Bonjour hizmet adı: yazdırılamayan karakterler ve nokta atılır, 50 karakterle sınırlanır."""
    return "".join(ch for ch in name if ch.isprintable() and ch != ".")[:50] or "Kumanda"


def txt_record(properties):
    """TXT kaydının tel biçimi: her `anahtar=değer` çifti bir uzunluk baytıyla başlar (en çok 255 bayt)."""
    out = b""
    for key, value in properties.items():
        item = f"{key}={value}".encode("utf-8")[:255]
        out += bytes([len(item)]) + item
    return out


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
            # Adresler değiştiyse arayüzler de değişmiştir: zeroconf soketlerini açılıştaki arayüzlere göre
            # kurar, eskileriyle yeni ağda duyulmaz. Baştan kur.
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


class SystemAdvertiser:
    """macOS: `_kumanda._tcp` hizmetini sistemin Bonjour hizmetine (mDNSResponder) kaydeder.

    Neden: `zeroconf` kendi çok noktaya yayın soketlerini açılışta bir kez kurar. Ağ arayüzü kısa süre düşüp
    geri gelince (Wi-Fi yeniden bağlandı, kablo takıldı; IP aynı kalsa bile) o soketlerin üyeliği kaybolur ve
    duyuru yalnızca iç döngü arayüzünde (lo0) kalır: sunucu çalışır, telefon bilgisayarı listede göremez.
    Sistem hizmeti arayüzleri kendisi izler, uyku/uyanma ve adres değişimlerinde kaydı kendisi yeniler; kayıt
    bu sürecin açık tuttuğu bağlantıya bağlıdır, süreç kapanınca (çökse bile) kendiliğinden silinir.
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
        self.registered_name = None  # sistemin verdiği ad (çakışmada "Ad (2)" olabilir)
        self.registrations = 0
        self._lib = lib or self.load()
        self._ref = None
        self._stop = threading.Event()
        self._callback = self._REPLY(self._on_reply)  # C tarafı tuttuğu sürece yaşamalı

    @staticmethod
    def load():
        """`DNSServiceRegister`'ı taşıyan sistem kitaplığı; yoksa None."""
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
        # arayüz 0 = hepsi; alan ve ana makine boş = sistemin yerel adı ve adresleri. Port ağ bayt sırasında.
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
                # Yanıtları işle: ad çakışması bildirimi ya da hizmet yeniden başladıysa hata.
                fd = self._lib.DNSServiceRefSockFD(self._ref)
                readable, _, _ = select.select([fd], [], [], self.poll)
                if readable and self._lib.DNSServiceProcessResult(self._ref) != 0:
                    raise OSError("mDNSResponder bağlantısı koptu")
            except Exception as e:  # noqa: BLE001 - kayıt düşerse kısa süre sonra yeniden denenir
                print(f"  bulunma: duyuru hatası ({e.__class__.__name__}: {e})")
                self._release()
                self._stop.wait(self.retry)
        self._release()

    def start(self):
        self._thread = threading.Thread(target=self._run, name="discovery", daemon=True)
        self._thread.start()
        return self

    def stop(self, wait=None):
        """Duyuruyu bırakır; [wait] verilirse iş parçacığının bitmesi o kadar saniye beklenir."""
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
    """Bu sistem için uygun duyurucu: macOS'te sistem hizmeti, diğerlerinde `zeroconf`."""
    if system_available():
        return SystemAdvertiser(name, port, version, hosts_fn)
    return Advertiser(name, port, version, hosts_fn)
