"""Hata raporları ve performans özetleri (League Remote telemetrisi), masaüstü tarafı.

Sunucu: telemetry/ (Cloudflare Worker, reports.leagueremote.com). Sözleşme: docs/API.md → "Telemetry".

* Hata raporları (varsayılan açık): yakalanmayan Python hataları, uç hataları (error.log'a düşenler), bir önceki
  çalışmadan kalan crash.log, League istemcisi (LCU) 5xx/zaman aşımı, güncelleyici ve bildirim rölesi hataları.
  Aynı hata tekrarlanırsa tek rapor + sayaç gider.
* Performans özetleri (varsayılan açık, kapatılabilir): uç başına istek süreleri (histogram), LCU istek süreleri,
  sürecin CPU ve bellek kullanımı, açılış süresi. Ham satır değil, 6 saatlik özet.
* Gönderilmeden önce temizlenir: erişim anahtarı, LCU şifresi, kullanıcı adı içeren dosya yolları, IP, e-posta,
  Riot kimliği (ad#etiket), PUUID. Sunucu aynı temizliği bir daha yapar.
* Kimlik: rastgele kurulum kimliği (kişiye bağlı değil); raporlar kapatılınca silinir, açılınca yenisi üretilir.
* Kaynaktan çalışırken ya da KUMANDA_TELEMETRY=off iken hiçbir şey gönderilmez, hiçbir şey bozulmaz. Ağ yoksa kuyrukta
  bekler (en çok QUEUE_MAX gönderi), sonra yeniden dener. Hiçbir hata uygulamaya taşmaz.

Yalnız standart kütüphane (+ varsa certifi) kullanır.
"""

import atexit
import json
import os
import re
import secrets as _secrets
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request

# Telemetri sunucusu (telemetry/README.md → Deploy). Boşken istemci hiçbir şey göndermez.
DEFAULT_URL = "https://reports.leagueremote.com"


def builtin_url(frozen=None):
    """Yerleşik adres yalnız paketlenmiş uygulamada geçerli: kaynaktan çalışan kopya (geliştirme, testler) rapor
    göndermez; denemek için KUMANDA_TELEMETRY=<adres> verilir."""
    frozen = getattr(sys, "frozen", False) if frozen is None else frozen
    return DEFAULT_URL if frozen else ""


SCHEMA = 1
SETTINGS_NAME = "telemetry.json"
QUEUE_NAME = "telemetry-queue.json"
QUEUE_MAX = 20
FLUSH_DELAY = 15  # yeni hatadan sonra bu kadar bekle (aynı anda gelenler tek gönderide)
ERROR_EVERY = 300
PERF_EVERY = 6 * 3600
SAMPLE_EVERY = 60
MAX_PENDING = 30
LOG_LINES = 30
# Histogram sınırları (ms): telemetry/src/hist.ts LATENCY_BOUNDS ile aynı olmalı.
LATENCY_BOUNDS = [10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000, float("inf")]

DEFAULTS = {"errors": True, "perf": True}

_lock = threading.RLock()
_state = None  # Telemetry örneği (install çağrılınca)


# ---------------------------------------------------------------------------
# Temizlik: telemetry/src/scrub.ts ile aynı kurallar
# ---------------------------------------------------------------------------
_RULES = [
    (re.compile(r"""([?&#](?:k|key|token|password|pw)=)[^&\s"']+""", re.I), r"\1***"),
    (re.compile(r"""\b(x-key|authorization|cookie|set-cookie)(["']?\s*[:=]\s*["']?)(basic |bearer )?[^\s"',;]+""", re.I),
     r"\1\2\3***"),
    (re.compile(r"""\b(password|passwd|remoting-auth-token|riotclient-auth-token|access[_-]?key)(["']?\s*[:=]\s*["']?)"""
                r"""[^\s"',;]+""", re.I), r"\1\2***"),
    (re.compile(r"riot:[A-Za-z0-9_\-]{8,}"), "riot:***"),
    (re.compile(r"""([A-Za-z]:\\+(?:Users|Documents and Settings)\\+)[^\\/\s"']+""", re.I), r"\1~"),
    (re.compile(r"""(/(?:Users|home)/)[^/\s"']+"""), r"\1~"),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "<email>"),
    (re.compile(r"""[^\s#@"'(){}\[\],:;/\\]{2,16}#[A-Za-z0-9]{2,5}\b"""), "<riot-id>"),
    (re.compile(r"\b[A-Za-z0-9_-]{78}\b"), "<puuid>"),
    (re.compile(r"\b(?:25[0-5]|2[0-4]\d|1?\d?\d)(?:\.(?:25[0-5]|2[0-4]\d|1?\d?\d)){3}\b"), "<ip>"),
    (re.compile(r"\b(?:[0-9a-f]{1,4}:){3,7}[0-9a-f]{1,4}\b", re.I), "<ip>"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"), "<jwt>"),
    (re.compile(r"\b[0-9a-f]{40,}\b", re.I), "<hex>"),
]


def scrub(text, secrets=()):
    out = str(text)
    for s in secrets:
        if s:
            out = out.replace(s, "***")
    for rx, to in _RULES:
        out = rx.sub(to, out)
    return out


def _is_id(seg):
    """Yol parçası bir kimlik mi (sayı, UUID, PUUID, sohbet kimliği `x@pvp.net`, uzun/karışık dizgi)?"""
    return bool(seg) and (seg.isdigit() or "@" in seg or "%" in seg or len(seg) >= 24
                          or (len(seg) >= 8 and re.search(r"\d", seg) and re.search(r"[A-Za-z]", seg)
                              and not re.fullmatch(r"v\d+", seg)))


def route_name(method, path):
    """`GET /lol-summoner/v1/summoners/123` → `GET /lol-summoner/v1/summoners/{id}`: sorgu dizesi ve kimlikler
    (ad, PUUID, sohbet kimliği gibi kişisel olabilecek parçalar) atılır, yalnız uç adı kalır."""
    path = path.split("?", 1)[0].split("#", 1)[0] or "/"
    path = "/".join("{id}" if _is_id(p) else p for p in path.split("/"))
    path = re.sub(r"[^A-Za-z0-9_/{}.:@-]", "_", path)[:95]
    return f"{re.sub(r'[^A-Z]', '', method.upper())[:7] or 'GET'} {path}"


def bucket(ms):
    for i, b in enumerate(LATENCY_BOUNDS):
        if ms <= b:
            return i
    return len(LATENCY_BOUNDS) - 1


def _norm_message(msg):
    m = re.sub(r"(['\"]).*?\1", "<s>", str(msg).split("\n", 1)[0])
    return re.sub(r"\d+", "<n>", m)[:160]


# ---------------------------------------------------------------------------
# Süreç ölçümü (yeni bağımlılık yok)
# ---------------------------------------------------------------------------
def rss_mb():
    """Sürecin şu anki bellek kullanımı (MB) ya da None."""
    try:
        if sys.platform.startswith("win"):
            import ctypes
            from ctypes import wintypes

            class PMC(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
                    (n, ctypes.c_size_t) for n in ("PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
                                                   "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage",
                                                   "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]
            pmc = PMC()
            pmc.cb = ctypes.sizeof(PMC)
            k32 = ctypes.WinDLL("kernel32")
            k32.GetCurrentProcess.restype = wintypes.HANDLE
            k32.GetCurrentProcess.argtypes = []
            # İmza tanımlanmazsa -1 sözde tanıtıcısı int'e sığmaz ve çağrı hata verir.
            get_info = ctypes.WinDLL("psapi").GetProcessMemoryInfo
            get_info.restype = wintypes.BOOL
            get_info.argtypes = [wintypes.HANDLE, ctypes.POINTER(PMC), wintypes.DWORD]
            if get_info(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
                return pmc.WorkingSetSize / 1048576
            return None
        if sys.platform == "darwin":
            import ctypes
            lib = ctypes.CDLL("/usr/lib/libproc.dylib")
            buf = (ctypes.c_uint64 * 64)()  # rusage_info_v2: 16 bayt uuid, sonra u64 alanlar
            if lib.proc_pid_rusage(os.getpid(), 2, ctypes.byref(buf)) == 0:
                return buf[2 + 7] / 1048576  # ri_phys_footprint (Etkinlik Monitörü'ndeki "Bellek")
            return None
        with open("/proc/self/statm") as f:
            return int(f.read().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 1048576
    except Exception:  # noqa: BLE001
        return None


def os_version():
    import platform
    if sys.platform == "darwin":
        return platform.mac_ver()[0] or platform.release()
    if sys.platform.startswith("win"):
        return platform.version() or platform.release()
    return platform.release()


def device_model():
    """Bilgisayar modeli: macOS'ta `hw.model` (MacBookPro18,3), diğerlerinde işlemci mimarisi."""
    import platform
    if sys.platform == "darwin":
        try:
            import ctypes
            libc = ctypes.CDLL(None)
            size = ctypes.c_size_t(64)
            buf = ctypes.create_string_buffer(64)
            if libc.sysctlbyname(b"hw.model", buf, ctypes.byref(size), None, 0) == 0:
                return re.sub(r"[^A-Za-z0-9 ,._()+-]", "", buf.value.decode(errors="replace"))[:48] or "mac"
        except Exception:  # noqa: BLE001
            pass
    return re.sub(r"[^A-Za-z0-9 ,._()+-]", "", platform.machine() or "pc")[:48] or "pc"


def platform_name():
    if sys.platform == "darwin":
        return "macos"
    if sys.platform.startswith("win"):
        return "windows"
    return "linux"


# ---------------------------------------------------------------------------
class Telemetry:
    def __init__(self, data_dir, version, url=None, secrets=(), log_lines=None, opener=None, clock=time.time,
                 env=None):
        env = os.environ if env is None else env
        self.dir = data_dir
        self.version = re.sub(r"[^0-9A-Za-z.+-]", "", version or "0.0.0") or "0.0.0"
        override = (env.get("KUMANDA_TELEMETRY") or "").strip()
        self.url = None if override.lower() == "off" else (override or url or builtin_url() or None)
        if self.url:
            self.url = self.url.rstrip("/")
        self._secrets = secrets  # liste ya da (anahtar değişebildiği için) liste döndüren işlev
        self.log_lines = log_lines or (lambda n: [])
        self.opener = opener or _open
        self.clock = clock
        self.settings_path = os.path.join(data_dir, SETTINGS_NAME)
        self.queue_path = os.path.join(data_dir, QUEUE_NAME)
        self.settings = self._load(self.settings_path, {})
        self.queue = self._load(self.queue_path, [])
        if not isinstance(self.queue, list):
            self.queue = []
        self.pending = {}  # parmak izi → rapor (sayaçlı)
        self._reset_perf()
        self.retry_at = 0
        self.backoff = 60
        self.last_error_flush = clock()
        self.flush_at = None
        self.sent = 0
        self.last_status = None
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = None

    @property
    def secrets(self):
        try:
            values = self._secrets() if callable(self._secrets) else self._secrets
            return [v for v in values if v]
        except Exception:  # noqa: BLE001
            return []

    # --- ayarlar ---
    @staticmethod
    def _load(path, default):
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return default

    def _save(self, path, data):
        try:
            os.makedirs(self.dir, exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f)
            os.replace(tmp, path)
        except OSError:
            pass

    def enabled(self, kind):
        return bool(self.settings.get(kind, DEFAULTS[kind]))

    def install_id(self):
        iid = self.settings.get("install")
        if not isinstance(iid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", iid):
            iid = _secrets.token_urlsafe(16)
            self.settings["install"] = iid
            self._save(self.settings_path, self.settings)
        return iid

    def configure(self, errors=None, perf=None):
        with _lock:
            if errors is not None:
                self.settings["errors"] = bool(errors)
            if perf is not None:
                self.settings["perf"] = bool(perf)
            if not self.enabled("errors") and not self.enabled("perf"):
                # İkisi de kapalı: kimlik ve bekleyenler silinir; yeniden açılınca yeni kimlik.
                self.settings.pop("install", None)
                self.queue, self.pending = [], {}
                self._save(self.queue_path, self.queue)
            if not self.enabled("errors"):
                self.pending = {}
                self.queue = [q for q in self.queue if q.get("path") != "/v1/errors"]
            if not self.enabled("perf"):
                self._reset_perf()
                self.queue = [q for q in self.queue if q.get("path") != "/v1/perf"]
            self._save(self.settings_path, self.settings)
            self._save(self.queue_path, self.queue)
        return self.status()

    def status(self):
        return {"errors": self.enabled("errors"), "perf": self.enabled("perf"), "active": bool(self.url),
                "queued": len(self.queue), "sent": self.sent}

    def envelope(self):
        return {"v": SCHEMA, "install": self.install_id(), "app": "desktop", "version": self.version,
                "platform": platform_name(), "os": re.sub(r"[^A-Za-z0-9 ._()-]", "", os_version())[:40] or "?",
                "device": device_model(), "runtime": f"python {sys.version.split()[0]}"}

    # --- hatalar ---
    def event(self, kind, type_, message="", stack="", fatal=False, context=None, log=True):
        if not self.enabled("errors"):
            return
        type_ = scrub(type_, self.secrets).replace("\n", " ")[:120] or "Error"
        message = scrub(message, self.secrets)[:2000]
        stack = scrub(stack, self.secrets)[-16000:]
        key = (kind, type_, _norm_message(message), _first_frame(stack))
        with _lock:
            p = self.pending.get(key)
            if p:
                p["count"] = min(p["count"] + 1, 10000)
                p["fatal"] = p["fatal"] or bool(fatal)
            elif len(self.pending) < MAX_PENDING:
                ctx = {k: (scrub(v, self.secrets)[:200] if isinstance(v, str) else v)
                       for k, v in list((context or {}).items())[:16]
                       if re.fullmatch(r"[a-z][a-z0-9_]{0,31}", k) and isinstance(v, (str, int, float, bool))}
                lines = [scrub(x, self.secrets)[:300] for x in self.log_lines(LOG_LINES)] if log else []
                self.pending[key] = {"kind": kind, "fatal": bool(fatal), "at": int(self.clock()), "type": type_,
                                     "message": message, "stack": stack, "context": ctx, "log": lines[-40:],
                                     "count": 1}
            if self.flush_at is None:
                self.flush_at = self.clock() + FLUSH_DELAY
        self._wake.set()

    def exception(self, kind, exc, fatal=False, context=None, tb=None):
        tb = tb if tb is not None else exc.__traceback__
        stack = "".join(traceback.format_exception(type(exc), exc, tb))
        self.event(kind, type(exc).__name__, str(exc), stack, fatal=fatal, context=context)

    def take_crash_log(self):
        """crash.log'da son okumadan beri eklenen kısım: bir önceki çalışma çöktü demektir."""
        path = os.path.join(self.dir, "crash.log")
        try:
            size = os.path.getsize(path)
        except OSError:
            return
        offset = self.settings.get("crashOffset", 0)
        if not isinstance(offset, int) or offset > size:
            offset = 0
        if size > offset and self.enabled("errors"):
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    f.seek(offset)
                    text = f.read(64 * 1024)
            except OSError:
                text = ""
            for block in [b for b in re.split(r"(?m)^--- ", text) if b.strip()][-5:]:
                head, _, body = block.partition("\n")
                last = [x for x in body.strip().splitlines() if x.strip()]
                type_ = (last[-1].split(":", 1)[0].strip() if last else "crash")[:120] or "crash"
                self.event("crash_log", type_, last[-1] if last else head, body, fatal=True,
                           context={"header": head.strip()[:200]}, log=False)
        self.settings["crashOffset"] = size
        self._save(self.settings_path, self.settings)

    # --- performans ---
    def _reset_perf(self):
        self.requests = {}
        self.cpu = []
        self.rss = []
        self.perf_start = int(self.clock()) if hasattr(self, "clock") else int(time.time())
        self.sessions = 0
        self.startup = []
        self._cpu_last = (time.monotonic(), time.process_time())

    def note_request(self, kind, method, path, ms, ok=True):
        if not self.enabled("perf"):
            return
        name = route_name(method, path)
        with _lock:
            r = self.requests.get((kind, name))
            if r is None:
                if len(self.requests) >= 80:
                    return
                r = self.requests[(kind, name)] = {"count": 0, "errors": 0, "max_ms": 0, "lat": [0] * 11}
            r["count"] += 1
            r["errors"] += 0 if ok else 1
            r["max_ms"] = max(r["max_ms"], int(ms))
            r["lat"][bucket(ms)] += 1

    def note_startup(self, ms):
        with _lock:
            self.sessions = 1
            self.startup.append(int(ms))

    def sample(self):
        """Dakikalık CPU (%, tüm çekirdekler toplamı) ve bellek örneği."""
        if not self.enabled("perf"):
            return
        wall, cpu = time.monotonic(), time.process_time()
        w0, c0 = self._cpu_last
        self._cpu_last = (wall, cpu)
        if wall - w0 > 1:
            self.cpu.append(max(0.0, (cpu - c0) / (wall - w0) * 100))
        m = rss_mb()
        if m is not None:
            self.rss.append(m)

    def perf_body(self):
        now = int(self.clock())
        with _lock:
            reqs = [{"kind": k, "name": n, **v} for (k, n), v in self.requests.items()]
            if not reqs and not self.cpu and not self.sessions:
                return None
            n = len(self.cpu)
            body = {**self.envelope(),
                    "period": {"start": min(self.perf_start, now), "end": now},
                    "sessions": {"count": self.sessions, "seconds": max(now - self.perf_start, 0),
                                 "start_ms": {"n": len(self.startup), "sum": sum(self.startup),
                                              "max": max(self.startup, default=0)}},
                    "screens": [], "requests": reqs,
                    "process": {"samples": n, "cpu_avg": round(sum(self.cpu) / n, 2) if n else 0,
                                "cpu_max": round(max(self.cpu, default=0), 2),
                                "rss_avg_mb": round(sum(self.rss) / len(self.rss), 1) if self.rss else 0,
                                "rss_max_mb": round(max(self.rss, default=0), 1)} if n else None}
            if body["process"] is None:
                del body["process"]
            self._reset_perf()
        return body

    # --- gönderim ---
    def _enqueue(self, path, body):
        with _lock:
            self.queue.append({"path": path, "body": body})
            del self.queue[:-QUEUE_MAX]
            self._save(self.queue_path, self.queue)

    def collect(self, perf=False):
        """Bekleyen hataları (ve istenirse performans özetini) kuyruğa alır."""
        with _lock:
            reports = list(self.pending.values())
            self.pending = {}
            self.flush_at = None
            self.last_error_flush = self.clock()
        for i in range(0, len(reports), 10):
            self._enqueue("/v1/errors", {**self.envelope(), "reports": reports[i:i + 10]})
        if perf and self.enabled("perf"):
            body = self.perf_body()
            if body:
                self._enqueue("/v1/perf", body)

    def send(self):
        """Kuyruğu sırayla gönderir. 2xx ve kalıcı hatalar (400/413/415) kuyruktan çıkar; 429/5xx/ağ hatası bekler."""
        if not self.url or self.clock() < self.retry_at:
            return
        while True:
            with _lock:
                if not self.queue:
                    return
                item = self.queue[0]
            status, retry_after = self.opener(self.url + item["path"], item["body"])
            self.last_status = status
            with _lock:
                if status is not None and (200 <= status < 300 or status in (400, 404, 405, 413, 415)):
                    if self.queue and self.queue[0] is item:
                        self.queue.pop(0)
                    self.sent += 1 if 200 <= status < 300 else 0
                    self.backoff = 60
                    self._save(self.queue_path, self.queue)
                    continue
                wait = retry_after if retry_after else self.backoff
                self.backoff = min(self.backoff * 2, 6 * 3600)
                self.retry_at = self.clock() + min(wait, 24 * 3600)
                return

    def tick(self):
        """Arka plan döngüsünün bir adımı (testler doğrudan çağırır)."""
        now = self.clock()
        if self.flush_at is not None and now >= self.flush_at or now - self.last_error_flush >= ERROR_EVERY:
            self.collect(perf=False)
        if self.enabled("perf") and now - self.perf_start >= PERF_EVERY:
            self.collect(perf=True)
        self.send()

    def start(self):
        if self._thread or not self.url:
            return
        self._thread = threading.Thread(target=self._run, name="telemetry", daemon=True)
        self._thread.start()
        atexit.register(self.shutdown)

    def _run(self):
        next_sample = 0.0
        while not self._stop.is_set():
            try:
                if time.monotonic() >= next_sample:
                    self.sample()
                    next_sample = time.monotonic() + SAMPLE_EVERY
                self.tick()
            except Exception:  # noqa: BLE001 - telemetri asla uygulamayı düşürmemeli
                pass
            self._wake.wait(FLUSH_DELAY)
            self._wake.clear()

    def shutdown(self):
        """Çıkışta bekleyenleri diske yazar (ağ beklenmez); bir sonraki açılışta gönderilir."""
        self._stop.set()
        try:
            self.collect(perf=True)
        except Exception:  # noqa: BLE001
            pass


def _first_frame(stack):
    m = re.findall(r'File "([^"]+)", line \d+, in (\S+)', stack)
    return f"{os.path.basename(m[-1][0])}:{m[-1][1]}" if m else ""


_ctx = None


def _open(url, body):
    """POST JSON. (durum kodu, Retry-After saniye) döndürür; ağ hatasında (None, None)."""
    global _ctx
    if _ctx is None:
        import ssl
        try:
            import certifi
            _ctx = ssl.create_default_context(cafile=certifi.where())
        except Exception:  # noqa: BLE001
            _ctx = ssl.create_default_context()
    data = json.dumps(body, ensure_ascii=False).encode()
    req = urllib.request.Request(url, data=data, method="POST", headers={
        "Content-Type": "application/json", "User-Agent": "LeagueRemoteDesktop"})
    try:
        with urllib.request.urlopen(req, timeout=15, context=_ctx if url.startswith("https") else None) as r:
            return r.status, None
    except urllib.error.HTTPError as e:
        try:
            ra = int(e.headers.get("Retry-After") or 0) or None
        except ValueError:
            ra = None
        return e.code, ra
    except Exception:  # noqa: BLE001 - ağ yok, DNS, TLS
        return None, None


# ---------------------------------------------------------------------------
# Modül düzeyi arayüz: kurulmadıysa hepsi sessizce hiçbir şey yapmaz.
# ---------------------------------------------------------------------------
def install(data_dir, version, secrets=(), log_lines=None, **kw):
    """Bir kez: ayarları okur, crash.log'u devralır, yakalanmayan hataları bağlar, gönderim iş parçacığını başlatır."""
    global _state
    with _lock:
        if _state is not None:
            return _state
        _state = Telemetry(data_dir, version, secrets=secrets, log_lines=log_lines, **kw)
    if not _state.url:
        return _state  # adres yok: ayarlar okunur/yazılır ama hiçbir şey toplanmaz, dosyalara dokunulmaz
    _state.take_crash_log()
    _hook()
    _state.start()
    return _state


def _hook():
    old_sys, old_thread = sys.excepthook, threading.excepthook

    def on_sys(t, e, tb):
        try:
            if _state and not issubclass(t, KeyboardInterrupt):
                _state.exception("python", e, fatal=True, tb=tb, context={"thread": "main"})
                _state.collect()
        except Exception:  # noqa: BLE001
            pass
        old_sys(t, e, tb)

    def on_thread(args):
        try:
            if _state and args.exc_value is not None:
                _state.exception("python", args.exc_value, tb=args.exc_traceback,
                                 context={"thread": re.sub(r"\d+", "N", getattr(args.thread, "name", "?"))[:40]})
        except Exception:  # noqa: BLE001
            pass
        old_thread(args)

    sys.excepthook, threading.excepthook = on_sys, on_thread


def state():
    return _state


def _active():
    return _state is not None and bool(_state.url)


def event(kind, type_, message="", stack="", fatal=False, context=None):
    if _active():
        try:
            _state.event(kind, type_, message, stack, fatal=fatal, context=context)
        except Exception:  # noqa: BLE001
            pass


def exception(kind, exc, fatal=False, context=None):
    if _active():
        try:
            _state.exception(kind, exc, fatal=fatal, context=context)
        except Exception:  # noqa: BLE001
            pass


def current_exception(kind, context=None):
    """`except` bloğunun içinden: o anki hatayı raporlar."""
    e = sys.exc_info()[1]
    if e is not None:
        exception(kind, e, context=context)


def note_request(kind, method, path, ms, ok=True):
    if _active():
        try:
            _state.note_request(kind, method, path, ms, ok)
        except Exception:  # noqa: BLE001
            pass


def note_startup(ms):
    if _active():
        _state.note_startup(ms)


def status():
    return _state.status() if _state else {"errors": DEFAULTS["errors"], "perf": DEFAULTS["perf"], "active": False,
                                           "queued": 0, "sent": 0}


def configure(errors=None, perf=None):
    return _state.configure(errors, perf) if _state else status()
