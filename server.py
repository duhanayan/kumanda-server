#!/usr/bin/env python3
"""
LoL Kumanda - prototip sunucu.

Bu program:
  1. Bilgisayarda açık olan League istemcisini bulur (port + geçici şifre).
  2. Telefon uygulamasının konuştuğu JSON API'yi ve masaüstü penceresinin sayfasını sunar.
  3. Telefondan gelen komutları istemcinin yerel API'sine iletir.

Sadece Python'un yerleşik kütüphanelerini kullanır (isteğe bağlı: QR için segno,
iPhone bildirimleri için httpx[http2] + cryptography).
Çalıştırmak için:
    python3 server.py [--port 8765]
Masaüstü uygulaması (pencere + QR) için: python3 kumanda_desktop.py
"""

import base64
import codecs
import contextvars
import http.client
import io
import json
import os
import re
import secrets
import socket
import ssl
import subprocess
import threading
import sys
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

import kumanda_apns as apns
import kumanda_awake as awake_mod
import kumanda_autopilot as autopilot
import kumanda_discovery as discovery
import kumanda_launcher as launcher_mod
import kumanda_log as difflog
import kumanda_outcome as outcome
import kumanda_telemetry as telemetry
import kumanda_live_activity as live_activity
import kumanda_pairing as pairing
import kumanda_paths as paths
import kumanda_push as push_mod
import kumanda_push_events as push_events
import kumanda_queue_names as queue_names

# Windows konsolu (cp1252, Türkçe Windows'ta cp1254 vb.) Türkçe karakterleri ve çizgileri yazamaz; print()
# uygulamayı çökertmesin diye çıktı UTF-8'e çevrilir, yazılamayan karakter "?" olur. Pencereli pakette stdout
# genelde None'dır; ama uygulama bir başlatıcıdan/kısayoldan açılınca Windows yerel kodlamalı bir akış
# verebilir ve reconfigure işe yaramayabilir: o zaman akış UTF-8 bir sarmalayıcıyla değiştirilir.
def utf8_stream(stream):
    """[stream]'i UTF-8 (errors=replace) yazan bir akış olarak döner; yapılamazsa olduğu gibi."""
    if stream is None:
        return None
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError, OSError):
        pass
    try:
        if codecs.lookup(stream.encoding or "ascii").name == "utf-8" and getattr(stream, "errors", "") == "replace":
            return stream
    except (LookupError, TypeError):
        pass
    buffer = getattr(stream, "buffer", None)
    if buffer is None:
        return stream
    try:
        stream.flush()
        return io.TextIOWrapper(buffer, encoding="utf-8", errors="replace", line_buffering=True)
    except (ValueError, OSError):
        return stream


sys.stdout = utf8_stream(sys.stdout)
sys.stderr = utf8_stream(sys.stderr)

HERE = os.path.dirname(os.path.abspath(__file__))
# Salt okunur arayüz dosyaları (paketlenmiş uygulamada PyInstaller klasörü)
WEB_DIR = os.path.join(paths.resource_dir(HERE), "web")
# Yazılabilir veriler: kaynaktan çalışırken depo klasörü, paketlenmişse kullanıcı klasörü
DATA_DIR = paths.resolve_data_dir(HERE)
KEY_FILE = os.path.join(DATA_DIR, paths.KEY_NAME)
PORT = int(os.environ.get("PORT", "8765"))

# Windows'ta varsayılan lockfile yeri (ps komutu olmadığında yedek yol)
LOCKFILE_FALLBACKS = [
    r"C:\Riot Games\League of Legends\lockfile",
    "/Applications/League of Legends.app/Contents/LoL/lockfile",
]

# Sıra listesinde öne çıkarılacak modlar (gerisi alfabetik gelir)
QUEUE_ORDER = [420, 440, 400, 490, 480, 450, 1700, 900]


# ---------------------------------------------------------------------------
# Erişim kodu: telefon bu kodu bilmeden komut gönderemez.
# ---------------------------------------------------------------------------
def load_access_key():
    return paths.load_or_create_key(KEY_FILE)


ACCESS_KEY = load_access_key()
_key_lock = threading.Lock()


def rotate_access_key():
    """Yeni kod üretir; eski kod hemen geçersiz olur (telefonlar QR'ı yeniden tarar)."""
    global ACCESS_KEY
    with _key_lock:
        ACCESS_KEY = paths.rotate_key(KEY_FILE, ACCESS_KEY)
    with _phones_lock:
        _kicked.clear()  # yeni kodla herkes yeniden eşleşir
    PUSH.devices.clear()  # eski kodla eşleşmiş telefonlar artık bildirim almasın
    print("  Yeni erişim kodu oluşturuldu; telefonlar QR kodu yeniden taramalı.")
    return ACCESS_KEY


# ---------------------------------------------------------------------------
# League istemcisiyle konuşan kısım
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# İstemciyi bulma (platforma bağlı)
# ---------------------------------------------------------------------------
DISCOVER_RETRY_SECONDS = 3
_WIN_NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW: pencereli uygulamada konsol açılmasın
_client_exe_dirs = []  # Windows'ta istemcinin kurulu olduğu klasör (lockfile için)


def client_command_lines():
    """LeagueClientUx sürecinin komut satırı (bulunamazsa boş metin)."""
    try:
        if sys.platform.startswith("win"):
            ps = ("Get-CimInstance Win32_Process -Filter \"name='LeagueClientUx.exe'\" | "
                  "ForEach-Object { $_.CommandLine; 'EXE=' + $_.ExecutablePath }")
            out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                                 capture_output=True, text=True, timeout=8, errors="replace",
                                 creationflags=_WIN_NO_WINDOW).stdout
            for line in out.splitlines():
                if line.startswith("EXE=") and len(line) > 4:
                    folder = os.path.dirname(line[4:].strip())
                    if folder and folder not in _client_exe_dirs:
                        _client_exe_dirs.insert(0, folder)
            return out
        return subprocess.run(["ps", "-A", "-o", "args="], capture_output=True, text=True, timeout=5).stdout
    except Exception:
        return ""


def parse_client_args(text):
    """Komut satırı çıktısından (port, şifre). Windows'ta değerler tırnak içinde olabilir."""
    for line in (text or "").splitlines():
        # Riot Client da aynı argümanları taşır; sadece League istemcisinin (LeagueClientUx) satırı geçerli.
        if "LeagueClientUx" not in line or "--app-port=" not in line:
            continue
        port = re.search(r"--app-port=\"?(\d+)", line)
        token = re.search(r"--remoting-auth-token=\"?([\w-]+)", line)
        if port and token:
            return int(port.group(1)), token.group(1)
    return None


def lockfile_candidates():
    """lockfile'ın bulunabileceği yerler: önce bulunan istemcinin klasörü, sonra varsayılanlar."""
    return [os.path.join(d, "lockfile") for d in _client_exe_dirs] + LOCKFILE_FALLBACKS


class LCUOffline(Exception):
    """İstemci kapalı veya bulunamadı."""


def _json(raw):
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


class Err(dict):
    """Sunucunun kendi ürettiği hata/bilgi gövdesi: Türkçe `message` + dilden bağımsız `code`
    (+ isteğe bağlı `params`). İstemcinin (LCU) gövdeleriyle karışmasın diye ayrı sınıf."""


def err(code, message, **params):
    body = Err(message=message, code=code)
    if params:
        body["params"] = params
    return body


# İstemci kapalıyken süreç taraması (Windows'ta PowerShell) pahalı: kimse bakmıyorken (telefon sormuyor, pencere
# gizli) arka plan döngüleri taramayı bu aralıkla tetikler. Biri bakarken DISCOVER_RETRY_SECONDS geçerli.
DISCOVER_IDLE_RETRY_SECONDS = 10
DEMAND_WINDOW = 8  # sn: son bu kadar sürede telefon ya da görünür pencere sorduysa "biri bakıyor"
_demand_at = 0.0


def note_demand():
    """Telefon ya da görünür masaüstü penceresi az önce sordu: istemci açılırsa çabuk fark edilsin."""
    global _demand_at
    _demand_at = time.time()


# Aynı veriyi birkaç döngü (telefon sorgusu, otomatik mod, analiz, pencere) ayrı ayrı soruyor; seçili GET yolları
# bu kadar saniye saklanır. Her komut (GET olmayan istek) belleği boşaltır: telefon kendi değişikliğini hemen görür.
# Kısa olanlar aynı anın tekrarlarını birleştirir; uzun olanlar seyrek değişen veridir.
LCU_CACHE_TTL = {
    "/lol-gameflow/v1/gameflow-phase": 0.3,
    "/lol-gameflow/v1/session": 0.3,
    "/lol-champ-select/v1/session": 0.3,
    "/lol-lobby/v2/lobby": 0.3,
    "/lol-summoner/v1/current-summoner": 30,
    "/lol-leaver-buster/v1/ranked-restriction": 10,
    "/lol-leaver-buster/v1/notifications": 10,
    "/lol-player-behavior/v1/ban": 10,
}
LCU_POOL_MAX = 4        # boşta tutulan bağlantı sayısı
LCU_POOL_IDLE = 20      # sn: bundan uzun boşta kalan bağlantı kullanılmaz


class LCU:
    def __init__(self):
        self.port = None
        self._discover_retry_at = 0
        self._discover_lock = threading.Lock()
        self._found = None  # (port, şifre, an): az önce bulunan sonuç, aynı anda soran iş parçacıkları yeniden taramasın
        self.auth = None
        # İstemci kendi imzaladığı sertifikayı kullanıyor, doğrulamayı kapatıyoruz.
        # Sadece 127.0.0.1'e bağlandığımız için bu güvenli.
        self.ctx = ssl.create_default_context()
        self.ctx.check_hostname = False
        self.ctx.verify_mode = ssl.CERT_NONE
        self._pool = []  # [(port, bağlantı, boşa çıktığı an)]
        self._pool_lock = threading.Lock()
        self._get_cache = {}  # (yol, ham mı) -> (an, durum, gövde)
        self._get_lock = threading.Lock()

    def discover(self):
        """Çalışan istemcinin komut satırından port ve şifreyi bulur (macOS: ps, Windows: PowerShell).

        İstemci kapalıyken her sorguda süreç listesi taranmasın diye başarısız arama birkaç saniye önbelleklenir.
        Aynı anda tek tarama yapılır: tarama sürerken gelen iş parçacığı ikinci bir süreç başlatmaz, bekler ve
        sonucu paylaşır."""
        with self._discover_lock:
            now = time.time()
            if self._found and 0 <= now - self._found[2] < 1:
                return self._found[0], self._found[1]
            if now < self._discover_retry_at:
                return None
            found = parse_client_args(client_command_lines())
            if not found:
                for path in lockfile_candidates():
                    try:
                        with open(path) as f:
                            parts = f.read().strip().split(":")  # ad:pid:port:şifre:protokol
                        if len(parts) >= 4:
                            found = int(parts[2]), parts[3]
                            break
                    except (OSError, ValueError):
                        pass
            now = time.time()  # tarama saniyeler sürebilir
            if found and not self._found:
                telemetry.count("lcu.found")
                telemetry.trail("conn", "lcu found")
            self._found = (found[0], found[1], now) if found else None
            watched = 0 <= now - _demand_at < DEMAND_WINDOW
            self._discover_retry_at = 0 if found else now + (
                DISCOVER_RETRY_SECONDS if watched else DISCOVER_IDLE_RETRY_SECONDS)
            return found

    def _forget(self):
        """Bağlantı bilgisi geçersiz (istemci kapandı / yeniden başladı): port, bağlantılar ve bellek bırakılır."""
        if self.port is not None:
            telemetry.count("lcu.lost")
            telemetry.trail("conn", "lcu lost")
            telemetry.set_system("league", None)
        self.port = None
        self._found = None
        with self._pool_lock:
            pool, self._pool = self._pool, []
        for _, conn, _ in pool:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
        with self._get_lock:
            self._get_cache.clear()

    def _take(self, port):
        """Havuzdan bu porta açılmış, bayatlamamış bir bağlantı (yoksa None)."""
        now = time.monotonic()
        stale = []
        try:
            with self._pool_lock:
                while self._pool:
                    p, conn, at = self._pool.pop()
                    if p == port and now - at < LCU_POOL_IDLE:
                        return conn
                    stale.append(conn)
            return None
        finally:
            for conn in stale:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass

    def _give(self, port, conn):
        with self._pool_lock:
            if port == self.port and len(self._pool) < LCU_POOL_MAX:
                self._pool.append((port, conn, time.monotonic()))
                return
        conn.close()

    def _exchange(self, port, method, path, data, timeout):
        """Tek istek: (durum, gövde). GET boştaki bağlantıyı yeniden kullanır (her istekte yeni
        TLS el sıkışması olmasın). Komutlar (GET olmayanlar) hep yeni bağlantıyla gider: bayat bir bağlantıda
        kopup yeniden denenirse aynı komut iki kez işlenebilirdi."""
        headers = {"Authorization": self.auth, "Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        reuse = method == "GET"
        conn = self._take(port) if reuse else None
        pooled = conn is not None
        while True:
            if conn is None:
                conn = http.client.HTTPSConnection("127.0.0.1", port, context=self.ctx, timeout=timeout)
                try:
                    conn.connect()
                except TimeoutError as e:
                    # Bağlanırken zaman aşımı "yavaş cevap" değil "ulaşılamıyor"dur (eskiden de öyle sayılırdı).
                    conn.close()
                    raise ConnectionError("connect timeout") from e
            try:
                if conn.sock is not None:
                    conn.sock.settimeout(timeout)
                conn.request(method, path, body=data, headers=headers)
                r = conn.getresponse()
                content = r.read()
            except TimeoutError:
                conn.close()
                raise
            except (OSError, http.client.HTTPException):
                conn.close()
                if pooled:
                    # Boşta beklerken istemci bağlantıyı kapatmış: GET'i yeni bağlantıyla bir kez daha dene.
                    conn, pooled = None, False
                    continue
                raise
            if reuse and not r.will_close:
                self._give(port, conn)
            else:
                conn.close()
            return r.status, content

    def request(self, method, path, body=None, raw=False, timeout=5):
        """İstemciye istek gönderir. (durum_kodu, veri) döndürür."""
        ttl = LCU_CACHE_TTL.get(path) if method == "GET" else None
        if ttl:
            with self._get_lock:
                hit = self._get_cache.get((path, raw))
            if hit and 0 <= time.monotonic() - hit[0] < ttl:
                return hit[1], (hit[2] if raw else _json(hit[2]))
        for attempt in range(2):
            if not self.port:
                found = self.discover()
                if not found:
                    raise LCUOffline()
                self.port, token = found
                self.auth = "Basic " + base64.b64encode(f"riot:{token}".encode()).decode()
            port = self.port
            data = json.dumps(body).encode() if body is not None else None
            t0 = time.monotonic()
            try:
                status, content = self._exchange(port, method, path, data, timeout)
            except TimeoutError:
                # İstemci açık ama cevap yavaş (ör. Riot sunucusundan veri bekliyor).
                _note_lcu(method, path, t0, 504, timeout=True)
                return 504, None
            except (OSError, http.client.HTTPException):
                self._forget()
                if attempt == 0:
                    continue
                raise LCUOffline()
            if status == 401 and attempt == 0:
                # İstemci yeniden başlamış olabilir: şifreyi tekrar bul.
                self._forget()
                continue
            _note_lcu(method, path, t0, status)
            if method != "GET":
                with self._get_lock:
                    self._get_cache.clear()  # komut durumu değiştirdi: sonraki okuma taze olsun
            elif ttl and 200 <= status < 300:
                with self._get_lock:
                    self._get_cache[(path, raw)] = (time.monotonic(), status, content)
            return status, (content if raw else _json(content))
        raise LCUOffline()

    def get(self, path, timeout=5):
        status, data = self.request("GET", path, timeout=timeout)
        return data if 200 <= status < 300 else None


def _note_lcu(method, path, t0, status, timeout=False):
    """Telemetri: LCU istek süresi (performans özeti) ve 5xx / zaman aşımı (hata raporu, aynıları sayaçla)."""
    ms = (time.monotonic() - t0) * 1000
    telemetry.note_request("lcu", method, path, ms, ok=status < 500)
    if status >= 500:
        telemetry.event("lcu", "Timeout" if timeout else f"HTTP {status}", telemetry.route_name(method, path),
                        context={"phase": str(difflog.current_phase() or "-")[:40]})


def lcu_password():
    """Telemetri temizliği için: LCU şifresi (raporlara asla girmesin)."""
    try:
        return base64.b64decode(lcu.auth.split(" ", 1)[1]).decode().split(":", 1)[1] if lcu.auth else None
    except Exception:  # noqa: BLE001
        return None


lcu = LCU()

# Değişmeyen verileri bir kez alıp saklıyoruz.
ICON_CACHE_BYTES = 48 * 1024 * 1024  # görsel belleğinin üst sınırı (uygulama günlerce açık kalabilir)


class ByteLRU:
    """Bayt sınırlı görsel belleği: sınır aşılınca en uzun süredir istenmeyen atılır."""

    def __init__(self, limit):
        self.limit = limit
        self._items = {}  # dict ekleme sırasını korur: baştaki en eski
        self._bytes = 0
        self._lock = threading.Lock()

    def get(self, key):
        with self._lock:
            data = self._items.pop(key, None)
            if data is not None:
                self._items[key] = data  # en yeniye taşı
            return data

    def put(self, key, data):
        with self._lock:
            old = self._items.pop(key, None)
            if old is not None:
                self._bytes -= len(old)
            if len(data) > self.limit:
                return
            self._items[key] = data
            self._bytes += len(data)
            while self._bytes > self.limit:
                oldest = next(iter(self._items))
                self._bytes -= len(self._items.pop(oldest))

    def clear(self):
        with self._lock:
            self._items.clear()
            self._bytes = 0

    def __len__(self):
        return len(self._items)

    def __contains__(self, key):
        return key in self._items


_cache = {"champions": None, "queues": None, "icons": ByteLRU(ICON_CACHE_BYTES)}
_cache_lock = threading.Lock()


def champions():
    with _cache_lock:
        if _cache["champions"] is None:
            data = lcu.get("/lol-game-data/assets/v1/champion-summary.json") or []
            # İstemcinin kendi rol filtresinde kullandığı öneriler (TOP, JUNGLE, MIDDLE, BOTTOM, UTILITY)
            pos = lcu.get("/lol-perks/v1/recommended-champion-positions") or {}
            items = [{"id": c["id"], "name": c["name"],
                      "positions": (pos.get(str(c["id"])) or {}).get("recommendedPositions") or []}
                     for c in data if 0 < c.get("id", -1) < 10000]
            if items:
                _cache["champions"] = sorted(items, key=lambda c: c["name"])
        return _cache["champions"] or []


# Mod grupları: dilden bağımsız kod -> Türkçe ad (web/uygulama kodu kendi diline çevirir)
GROUP_NAMES = {"ranked": "Dereceli", "normal": "Normal", "aram": "ARAM", "arena": "Arena ve etkinlik",
               "tft": "Teamfight Tactics", "bots": "Yapay zekaya karşı", "custom": "Özel oyun ve antrenman"}
GROUP_ORDER = ["ranked", "normal", "aram", "arena", "tft", "bots"]


def is_tft_mode(mode):
    """Teamfight Tactics modu mu (TFT, TFT_TURBO, TFT_DOUBLEUP…)?"""
    return str(mode or "").upper().startswith("TFT")

# Sunucunun kendi ürettiği mod adları (özel oyunlar): kod -> Türkçe ad
CUSTOM_NAMES = {
    "custom_sr": "Sihirdar Vadisi, özel oyun",
    "custom_draft": "Sihirdar Vadisi, özel oyun (seçmeli)",
    "custom_all_random": "Sihirdar Vadisi, özel oyun (tamamen rastgele)",
    "custom_tournament": "Sihirdar Vadisi, özel oyun (turnuva seçmeli)",
    "custom_aram": "ARAM, özel oyun",
    "custom_aram_draft": "ARAM, özel oyun (seçmeli)",
    "custom_aram_all_random": "ARAM, özel oyun (tamamen rastgele)",
    "custom_aram_tournament": "ARAM, özel oyun (turnuva seçmeli)",
    "custom_aram_mayhem": "ARAM: Mayhem, özel oyun",
    "practice": "Antrenman aracı",
    "custom": "Özel oyun",
}
# İstemcinin "Custom" kategorisindeki sıra numaraları
CUSTOM_QUEUE_CODES = {
    3100: "custom_sr", 3110: "custom_draft", 3120: "custom_all_random", 3130: "custom_tournament",
    3140: "practice", 3200: "custom_aram", 3210: "custom_aram_draft", 3220: "custom_aram_all_random",
    3230: "custom_aram_tournament", 3270: "custom_aram_mayhem",
}

# Sıra gerektirmeyen modlar: özel oyun ve antrenman. İstemci bunlar için de
# "Custom" kategorisindeki bir sıra numarası (queueId) istiyor.
CUSTOM_PRESETS = {
    "sr": {"nameCode": "custom_sr", "queueId": 3100, "gameMode": "CLASSIC", "mapId": 11, "teamSize": 5},
    "aram": {"nameCode": "custom_aram", "queueId": 3200, "gameMode": "ARAM", "mapId": 12, "teamSize": 5},
    "practice": {"nameCode": "practice", "queueId": 3140, "gameMode": "PRACTICETOOL", "mapId": 11, "teamSize": 1},
}
for _p in CUSTOM_PRESETS.values():
    _p.update(name=CUSTOM_NAMES[_p["nameCode"]], group=GROUP_NAMES["custom"], groupCode="custom")

# Özel oyunda seçim türü. İstemci türü kuyruktan alır: her türün kendi özel oyun kuyruğu var
# (/lol-game-queues: "SR Blind Pick Custom" 3100, "SR Draft Pick Custom" 3110, "SR All Random" 3120,
# "SR Tournament Draft" 3130). Yalnızca mutator kimliğini değiştirmek işe yaramıyor, lobi hep
# Blind Pick kuruluyordu. Mutator kimliği kuyruğun gameTypeConfig kimliğiyle aynı gönderilir.
# Lobi kurulduktan sonra istemci türü değiştirmiyor; değiştirmek için lobi aynı mod ve botlarla
# yeniden açılır (change_pick_type).
PICK_TYPES = {"blind": 19, "draft": 18, "allRandom": 21, "tournament": 6}
# Seçim türü seçilebilen özel modlar → türün kuyruğu (ARAM ve antrenman aracı tek türle açılır)
PICK_QUEUES = {"sr": {"blind": 3100, "draft": 3110, "allRandom": 3120, "tournament": 3130}}
for _k, _p in CUSTOM_PRESETS.items():
    _p["key"] = _k
    _p["pickTypes"] = list(PICK_QUEUES.get(_k, {}))

PICK_TYPE_BY_QUEUE = {qid: pick for picks in PICK_QUEUES.values() for pick, qid in picks.items()}
# Oturumdaki gameTypeConfig kimliği → tür (eski istemcilerin 1/2/4 kimlikleri de)
PICK_TYPE_BY_ID = {**{v: k for k, v in PICK_TYPES.items()}, 1: "blind", 2: "draft", 4: "allRandom"}


def pick_type_of(gc, config_id=None):
    """Lobinin seçim türü → kodumuz. İstemci sürümüne göre gameConfig.pickType
    (ör. "DraftModeSinglePickStrategy") ya da customMutatorName (ör. "GAME_CFG_DRAFT_STD") dolu;
    ikisi de boşsa oyun oturumundaki gameTypeConfig kimliği ([config_id], mutator kimliğiyle aynı)."""
    by_queue = PICK_TYPE_BY_QUEUE.get(gc.get("queueId"))
    if by_queue:
        return by_queue
    v = str(gc.get("pickType") or gc.get("customMutatorName") or "").lower()
    if not v:
        return PICK_TYPE_BY_ID.get(config_id)
    if "tournament" in v:
        return "tournament"
    if "draft" in v:
        return "draft"
    if "random" in v:
        return "allRandom"
    return "blind"


def custom_pick_type(gc):
    """Özel lobinin seçim türü; lobi bilgisinde yoksa oyun oturumundan."""
    found = pick_type_of(gc)
    if found:
        return found
    q = ((lcu.get("/lol-gameflow/v1/session") or {}).get("gameData") or {}).get("queue") or {}
    return pick_type_of(gc, (q.get("gameTypeConfig") or {}).get("id"))


def custom_preset_of(gc):
    """Özel lobinin hazır ayarı ("sr", "aram", "practice") ya da None."""
    if not gc.get("isCustom"):
        return None
    mode, map_id = (gc.get("gameMode") or "").upper(), gc.get("mapId")
    return next((k for k, p in CUSTOM_PRESETS.items() if p["gameMode"] == mode and p["mapId"] == map_id), None)


def queue_group(q):
    """Modun grubu (kod): ranked | normal | aram | arena | tft | bots"""
    mode = (q.get("gameMode") or "").upper()
    qtype = (q.get("type") or "").upper()
    if is_tft_mode(mode):
        return "tft"  # dereceli TFT de kendi grubunda
    if "BOT" in qtype or q.get("category") == "VersusAi":
        return "bots"
    if q.get("isRanked"):
        return "ranked"
    if mode in ("ARAM", "KIWI"):
        return "aram"
    if mode in ("CLASSIC", "SWIFTPLAY"):
        return "normal"
    return "arena"


def queues():
    with _cache_lock:
        if _cache["queues"] is None:
            data = lcu.get("/lol-game-queues/v1/queues") or []
            items = []
            for q in data:
                if q.get("queueAvailability") != "Available":
                    continue
                if q.get("category") not in ("PvP", "VersusAi"):
                    continue  # "Custom" sıraları ayrıca, ayar ile kuruyoruz
                mode = (q.get("gameMode") or "").upper()
                qtype = (q.get("type") or "").upper()
                name = q.get("description") or q.get("name") or q.get("shortName")
                # Eğitim ve Clash (kayıt gerektirir) modlarını, adsız modları atla (TFT eğitimi dahil)
                if (not name or mode.startswith("TUTORIAL") or "TUTORIAL" in qtype or "CLASH" in qtype
                        or "Clash" in name):
                    continue
                group = queue_group(q)
                # mapId/gameMode: "arena" grubu etkinlik modlarını da topluyor (ör. Sihirdar Vadisi'nde 18v18
                # "Arena 3x6"); uygulama haritayı ve alt yazıyı bunlardan doğru seçer. Eski uygulamalar yok sayar.
                items.append({"id": q["id"], "name": name, "group": GROUP_NAMES[group], "groupCode": group,
                              "mapId": q.get("mapId") if isinstance(q.get("mapId"), int) else None,
                              "gameMode": mode or None})

            def order(q):
                return (
                    GROUP_ORDER.index(q["groupCode"]),
                    QUEUE_ORDER.index(q["id"]) if q["id"] in QUEUE_ORDER else 99,
                    q["name"],
                )

            if items:
                _cache["queues"] = sorted(items, key=order)
        return _cache["queues"] or []


# İsteği yapan telefonun dili (X-Kumanda-Lang başlığı veya ?lang=); mod adları bu dilde verilir.
_request_lang = contextvars.ContextVar("request_lang", default=None)
QUEUE_NAMES = queue_names.QueueNames()


def localized_queue_names(wait=0.0):
    """Telefonun dilindeki resmi mod adları {id: ad}; telefon istemciyle aynı dildeyse veya adlar
    henüz yoksa None (o zaman istemcinin adları kullanılır)."""
    loc = queue_names.riot_locale(_request_lang.get())
    if not loc:
        return None
    try:
        client = queue_names.riot_locale(client_locale())
    except LCUOffline:
        client = None
    if loc == client:
        return None
    return QUEUE_NAMES.get(loc, wait=wait)


def mode_list():
    """Telefonda gösterilecek tüm modlar: sıralı modlar + özel oyun/antrenman."""
    customs = [{"custom": k, "name": v["name"], "nameCode": v["nameCode"], "group": v["group"],
                "groupCode": v["groupCode"], "pickTypes": v["pickTypes"]} for k, v in CUSTOM_PRESETS.items()]
    names = localized_queue_names(wait=4) or {}
    return [dict(q, name=names.get(q["id"], q["name"])) for q in queues()] + customs


def all_queue_names():
    """Tüm sıraların (özel oyun dahil) istemci dilindeki adları: {id: ad}"""
    with _cache_lock:
        if not _cache.get("queue_names"):
            names = {}
            for q in lcu.get("/lol-game-queues/v1/queues") or []:
                n = q.get("description") or q.get("name") or q.get("shortName")
                if n and isinstance(q.get("id"), int):
                    names[q["id"]] = n
            _cache["queue_names"] = names
        return _cache["queue_names"]


def queue_label(queue_id):
    """Sıranın adı: (ad, kod, parametreler). Kod sadece ad sunucuda üretildiyse dolu;
    istemciden gelen (zaten istemci dilinde olan) adlarda None."""
    local = localized_queue_names() or {}
    for q in queues():
        if q["id"] == queue_id:
            return local.get(queue_id, q["name"]), None, None
    code = CUSTOM_QUEUE_CODES.get(queue_id)
    if code:
        return CUSTOM_NAMES[code], code, None
    name = all_queue_names().get(queue_id)
    if name:
        return local.get(queue_id, name), None, None
    return f"Mod {queue_id}", "queue_unknown", {"id": queue_id}


def queue_name(queue_id):
    return queue_label(queue_id)[0]


def custom_label(gc):
    """Özel oyun lobisinin adı ve kodu: önce sıra numarası, yoksa oyun modu."""
    code = CUSTOM_QUEUE_CODES.get(gc.get("queueId"))
    if not code:
        mode = (gc.get("gameMode") or "").upper()
        code = next((p["nameCode"] for p in CUSTOM_PRESETS.values() if p["gameMode"] == mode), "custom")
    return CUSTOM_NAMES[code], code


def custom_name(gc):
    return custom_label(gc)[0]


_names = {}


def member_name(m):
    """Lobi üyesinin adını bulur. Lobi bilgisinde ad yok, puuid ile soruyoruz."""
    name = m.get("gameName") or m.get("summonerName")
    if name:
        return name
    puuid = m.get("puuid")
    if not puuid:
        return "?"
    if puuid not in _names:
        s = lcu.get(f"/lol-summoner/v2/summoners/puuid/{puuid}") or {}
        found = s.get("gameName") or s.get("displayName")
        if not found:
            return "?"  # Önbelleğe alma, sonra tekrar dene.
        _names[puuid] = found
    return _names[puuid]


# ---------------------------------------------------------------------------
# Sihirdar bilgisi önbelleği (ad, etiket, profil simgesi)
# ---------------------------------------------------------------------------
SUMMONER_TTL = 15 * 60  # profil simgesi değişebilir; ara sıra tazele
_summoners = {}  # ("puuid", p) | ("id", sid) -> (zaman, {name, tag, icon, puuid, summonerId})
_summoner_misses = {}  # bulunamayan anahtar -> zaman (her sorguda tekrar sormamak için)
SUMMONER_MISS_TTL = 60


def _summoner_info(s):
    return {"name": s.get("gameName") or s.get("displayName") or "", "tag": s.get("tagLine") or "",
            "icon": s.get("profileIconId") or 0, "puuid": s.get("puuid") or "",
            "summonerId": s.get("summonerId") or 0}


def _remember_summoner(s):
    info = _summoner_info(s)
    now = time.time()
    if info["puuid"]:
        _summoners[("puuid", info["puuid"])] = (now, info)
    if info["summonerId"]:
        _summoners[("id", info["summonerId"])] = (now, info)
    return info


def _cached_summoner(key):
    hit = _summoners.get(key)
    if hit and time.time() - hit[0] < SUMMONER_TTL:
        return hit[1]
    return None


def _recently_missed(key):
    return time.time() - _summoner_misses.get(key, 0) < SUMMONER_MISS_TTL


def summoner_by_puuid(puuid, timeout=5):
    """puuid ile sihirdar bilgisi (önbellekli). Bulunamazsa None (önbelleğe alınmaz)."""
    if not puuid:
        return None
    key = ("puuid", puuid)
    info = _cached_summoner(key)
    if info is None and not _recently_missed(key):
        s = lcu.get(f"/lol-summoner/v2/summoners/puuid/{puuid}", timeout=timeout)
        if isinstance(s, dict) and s.get("puuid"):
            info = _remember_summoner(s)
        else:
            _summoner_misses[key] = time.time()
    return info


def summoner_by_id(sid, timeout=5):
    """summonerId ile sihirdar bilgisi (önbellekli)."""
    if not sid:
        return None
    key = ("id", sid)
    info = _cached_summoner(key)
    if info is None and not _recently_missed(key):
        s = lcu.get(f"/lol-summoner/v1/summoners/{sid}", timeout=timeout)
        if isinstance(s, dict) and (s.get("puuid") or s.get("summonerId")):
            info = _remember_summoner(s)
        else:
            _summoner_misses[key] = time.time()
    return info


def summoners_by_ids(ids, timeout=5):
    """Birden çok summonerId için toplu sorgu (tek istek, 50'lik parçalar): {id: bilgi}."""
    out, missing = {}, []
    for sid in dict.fromkeys(i for i in ids if i):
        info = _cached_summoner(("id", sid))
        if info is None:
            if not _recently_missed(("id", sid)):
                missing.append(sid)
        else:
            out[sid] = info
    for i in range(0, len(missing), 50):
        chunk = missing[i:i + 50]
        rows = lcu.get(f"/lol-summoner/v2/summoners?ids={quote(json.dumps(chunk), safe='')}", timeout=timeout)
        for s in rows if isinstance(rows, list) else []:
            if isinstance(s, dict) and s.get("summonerId"):
                out[s["summonerId"]] = _remember_summoner(s)
        for sid in chunk:
            if sid not in out:
                _summoner_misses[("id", sid)] = time.time()
    return out


def summoner_icon(puuid=None, sid=None, known=None):
    """Profil simgesi kimliği (0 = bilinmiyor). `known`: puuid -> simge (ör. arkadaş listesi)."""
    if known and puuid and known.get(puuid):
        return known[puuid]
    try:
        info = summoner_by_puuid(puuid) if puuid else None
        if info is None and sid:
            info = summoner_by_id(sid)
    except LCUOffline:
        raise
    except Exception:
        info = None
    return (info or {}).get("icon") or 0


def pid_puuid(pid):
    """Sohbet kimliği (puuid@bölge.pvp.net) -> puuid."""
    return (pid or "").split("@", 1)[0]


# ---------------------------------------------------------------------------
# Sihirdar büyüleri ve rünler
# ---------------------------------------------------------------------------
def current_map():
    """Şu anki oyunun modu ve haritası (ör. CLASSIC, 11)."""
    m = (lcu.get("/lol-gameflow/v1/session") or {}).get("map") or {}
    return m.get("gameMode") or "CLASSIC", m.get("id") or 11


def all_spells():
    with _cache_lock:
        if "spells" not in _cache:
            _cache["spells"] = lcu.get("/lol-game-data/assets/v1/summoner-spells.json") or []
        return _cache["spells"]


def spells_for_mode(mode):
    return [
        {"id": s["id"], "name": s["name"], "icon": s.get("iconPath", "")}
        for s in all_spells()
        if mode in (s.get("gameModes") or []) and s.get("name")
    ]


def perk_info():
    """Rün ve rün ağacı adları/simgeleri: {id: {name, icon}}"""
    with _cache_lock:
        if "perks" not in _cache:
            info = {}
            for p in lcu.get("/lol-game-data/assets/v1/perks.json") or []:
                info[p["id"]] = {"name": p.get("name", ""), "icon": p.get("iconPath", "")}
            styles = (lcu.get("/lol-game-data/assets/v1/perkstyles.json") or {}).get("styles", [])
            for s in styles:
                info[s["id"]] = {"name": s.get("name", ""), "icon": s.get("iconPath", "")}
            if info:
                _cache["perks"] = info
            return info
        return _cache["perks"]


def my_champ_info():
    """Şampiyon seçimindeki kendi şampiyonumuz, rolümüz ve büyülerimiz."""
    s = lcu.get("/lol-champ-select/v1/session") or {}
    me = s.get("localPlayerCellId")
    for p in s.get("myTeam", []):
        if p.get("cellId") == me:
            return {
                "championId": p.get("championId") or p.get("championPickIntent") or 0,
                "position": (p.get("assignedPosition") or "").upper(),
                "spell1": p.get("spell1Id") or 0,
                "spell2": p.get("spell2Id") or 0,
            }
    return None


def recommended_pages(champion_id, position, map_id):
    if not champion_id:
        return []
    pos = position.upper() if position else "NONE"
    recs = lcu.get(f"/lol-perks/v1/recommended-pages/champion/{champion_id}/position/{pos}/map/{map_id}")
    if not recs and pos != "NONE":
        recs = lcu.get(f"/lol-perks/v1/recommended-pages/champion/{champion_id}/position/NONE/map/{map_id}")
    return recs or []


def runes_state(champion_id=None, position=None):
    """Rün sayfaları ve öneriler. Şampiyon verilmezse şampiyon seçimindeki kendi şampiyonumuz için öneri
    (lobi ve otomatik mod şampiyon + rolü kendisi verir; harita Sihirdar Vadisi)."""
    info = perk_info()
    icon = lambda pid: (info.get(pid) or {}).get("icon", "")
    name = lambda pid: (info.get(pid) or {}).get("name", "")

    pages = []
    for p in lcu.get("/lol-perks/v1/pages") or []:
        if not p.get("isValid", True):
            continue
        perks = p.get("selectedPerkIds") or []
        pages.append({
            "id": p["id"],
            "name": p.get("name", ""),
            "current": bool(p.get("current")),
            "isEditable": bool(p.get("isEditable")),
            "keystone": icon(perks[0]) if perks else "",
            "primary": icon(p.get("primaryStyleId")),
            "secondary": icon(p.get("subStyleId")),
            # Düzenleyici için ham bilgiler
            "primaryStyleId": p.get("primaryStyleId"),
            "subStyleId": p.get("subStyleId"),
            "perkIds": perks,
        })
    inv = lcu.get("/lol-perks/v1/inventory") or {}

    if champion_id:
        me, map_id = {"championId": champion_id, "position": position}, 11
    else:
        me = my_champ_info() or {}
        _, map_id = current_map()
    recs = []
    for i, r in enumerate(recommended_pages(me.get("championId"), me.get("position"), map_id)):
        perks = [p.get("id") for p in r.get("perks", [])]
        if not perks:
            continue
        recs.append({
            "index": i,
            "keystone": {"name": name(perks[0]), "icon": icon(perks[0])},
            "descriptor": (r.get("keystone") or {}).get("recommendationDescriptor", ""),
            "primary": {"name": name(r.get("primaryPerkStyleId")), "icon": icon(r.get("primaryPerkStyleId"))},
            "secondary": {"name": name(r.get("secondaryPerkStyleId")), "icon": icon(r.get("secondaryPerkStyleId"))},
            "perks": [{"name": name(p), "icon": icon(p)} for p in perks],
            "spells": r.get("summonerSpellIds") or [],
            "primaryStyleId": r.get("primaryPerkStyleId"),
            "subStyleId": r.get("secondaryPerkStyleId"),
            "perkIds": perks,
        })
    return {"pages": pages, "canAdd": bool(inv.get("canAddCustomPage")), "recommended": recs}


def _plain(text):
    """Açıklamalardaki HTML etiketlerini temizler."""
    text = re.sub(r"<br\s*/?>", " ", text or "")
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", text)).strip()


def rune_tree():
    """Rün düzenleyici için tüm ağaçlar: ana rün, satırlar ve istatistik parçaları."""
    with _cache_lock:
        if "tree" in _cache:
            return _cache["tree"]
    perks = {p["id"]: p for p in lcu.get("/lol-perks/v1/perks") or []}
    styles = []
    for s in lcu.get("/lol-perks/v1/styles") or []:
        slots = []
        for sl in s.get("slots", []):
            slots.append({
                "type": sl.get("type"),
                "perks": [
                    {"id": pid, "name": perks.get(pid, {}).get("name", ""),
                     "icon": perks.get(pid, {}).get("iconPath", ""),
                     "desc": _plain(perks.get(pid, {}).get("shortDesc", ""))}
                    for pid in sl.get("perks", [])
                ],
            })
        styles.append({
            "id": s["id"], "name": s.get("name", ""), "icon": s.get("iconPath", ""),
            "allowedSubStyles": s.get("allowedSubStyles", []), "slots": slots,
        })
    if styles:
        with _cache_lock:
            _cache["tree"] = styles
    return styles


def validate_page(primary, sub, ids):
    """Rün seçiminin kurallara uygun olup olmadığını kontrol eder."""
    tree = {s["id"]: s for s in rune_tree()}
    p, s = tree.get(primary), tree.get(sub)
    if not p or not s or primary == sub or sub not in p["allowedSubStyles"] or len(ids) != 9:
        return False
    rows = lambda style, kind: [[x["id"] for x in sl["perks"]] for sl in style["slots"] if sl["type"] == kind]
    p_key = rows(p, "kKeyStone")
    p_rows = rows(p, "kMixedRegularSplashable")
    s_rows = rows(s, "kMixedRegularSplashable")
    shards = rows(p, "kStatMod")
    if not p_key or ids[0] not in p_key[0]:
        return False
    if any(ids[1 + i] not in row for i, row in enumerate(p_rows[:3])):
        return False
    sec_rows = [next((i for i, row in enumerate(s_rows) if pid in row), None) for pid in ids[4:6]]
    if None in sec_rows or sec_rows[0] == sec_rows[1]:
        return False
    return all(ids[6 + i] in row for i, row in enumerate(shards[:3]))


def save_page(a):
    """Düzenleyicide hazırlanan rün sayfasını kaydeder ve aktif yapar."""
    primary, sub = int(a["primaryStyleId"]), int(a["subStyleId"])
    ids = [int(x) for x in a["selectedPerkIds"]]
    if not validate_page(primary, sub, ids):
        return 400, err("RUNES_INVALID", "Rün seçimi eksik veya kurallara aykırı")
    name = (str(a.get("name") or "").strip() or KUMANDA_PAGE)[:40]
    body = {"name": name, "primaryStyleId": primary, "subStyleId": sub,
            "selectedPerkIds": ids, "current": True}

    target = a.get("pageId")
    if target == "new":
        if not (lcu.get("/lol-perks/v1/inventory") or {}).get("canAddCustomPage"):
            return 400, err("CANNOT_ADD_PAGE", "Yeni sayfa açılamıyor, mevcut bir sayfaya kaydet")
        status, data = lcu.request("POST", "/lol-perks/v1/pages", body)
        page_id = data.get("id") if isinstance(data, dict) else None
    else:
        page_id = int(target)
        page = next((p for p in lcu.get("/lol-perks/v1/pages") or [] if p["id"] == page_id), None)
        if not page or not page.get("isEditable"):
            return 400, err("PAGE_NOT_EDITABLE", "Bu sayfa düzenlenemiyor")
        status, data = lcu.request("PUT", f"/lol-perks/v1/pages/{page_id}", {**body, "id": page_id})
    if not 200 <= status < 300:
        return status, data
    if page_id is not None:
        lcu.request("PUT", "/lol-perks/v1/currentpage", page_id)
    return 200, {"message": None}


KUMANDA_PAGE = "Kumanda"


def _apply_temporary(r, idx, champion_id, champ, perks):
    """Öneriyi istemcinin geçici (önerilen) sayfasına yazar. (status, data, page_id)."""
    # İstemcinin kendi adlandırması: "Lissandra - Electrocute".
    keystone = (perk_info().get(perks[0]) or {}).get("name", "") if perks else ""
    body = {
        "name": " - ".join(x for x in (champ, keystone) if x) or "Recommended",
        "primaryStyleId": r["primaryPerkStyleId"],
        "subStyleId": r["secondaryPerkStyleId"],
        "selectedPerkIds": perks,
        "isTemporary": True,
        "isRecommendationOverride": False,
        "recommendationChampionId": champion_id,
        "recommendationIndex": idx,
        "runeRecommendationId": r.get("runeRecommendationId") or "",
        "current": True,
    }
    pages = lcu.get("/lol-perks/v1/pages") or []
    temp = next((p for p in pages if p.get("isTemporary") and p.get("isEditable", True)), None)
    if temp:
        status, data = lcu.request("PUT", f"/lol-perks/v1/pages/{temp['id']}", {**temp, **body, "id": temp["id"]})
        return status, data, temp["id"]
    status, data = lcu.request("POST", "/lol-perks/v1/pages", body)
    return status, data, data.get("id") if isinstance(data, dict) else None


def _apply_to_custom_page(a, champ, r, perks):
    """Eski yol: daha önce Kumanda'nın açtığı sayfa, yeni sayfa ya da kullanıcının açıkça seçtiği sayfa.
    Başka sayfaya sormadan yazmıyoruz. (status, data, page_id); status None ise data hazır yanıttır."""
    body = {
        "name": f"{KUMANDA_PAGE}: {champ}".strip(),
        "primaryStyleId": r["primaryPerkStyleId"],
        "subStyleId": r["secondaryPerkStyleId"],
        "selectedPerkIds": perks,
        "current": True,
    }
    pages = lcu.get("/lol-perks/v1/pages") or []
    target = next((p for p in pages if p.get("isEditable") and not p.get("isTemporary")
                   and p.get("name", "").startswith(KUMANDA_PAGE)), None)
    if not target and a.get("overwritePageId") is not None:
        target = next((p for p in pages if p["id"] == int(a["overwritePageId"]) and p.get("isEditable")), None)
        if not target:
            return None, (400, err("PAGE_NOT_EDITABLE", "Bu sayfa düzenlenemiyor")), None
    if target:
        status, data = lcu.request("PUT", f"/lol-perks/v1/pages/{target['id']}", {**body, "id": target["id"]})
        return status, data, target["id"]
    if (lcu.get("/lol-perks/v1/inventory") or {}).get("canAddCustomPage"):
        status, data = lcu.request("POST", "/lol-perks/v1/pages", body)
        return status, data, data.get("id") if isinstance(data, dict) else None
    return None, (409, err("NEED_OVERWRITE", "need_overwrite")), None


def apply_recommended(a):
    me = my_champ_info()
    if not me or not me["championId"]:
        return 400, err("PICK_CHAMPION_FIRST", "Önce bir şampiyon seç")
    mode, map_id = current_map()
    recs = recommended_pages(me["championId"], me["position"], map_id)
    idx = int(a.get("index", 0))
    if not 0 <= idx < len(recs):
        return 400, err("RECOMMENDATION_NOT_FOUND", "Öneri bulunamadı")
    r = recs[idx]

    champ = next((c["name"] for c in champions() if c["id"] == me["championId"]), "")
    perks = [p["id"] for p in r["perks"]]

    # İstemci gibi: öneri geçici sayfaya yazılır, kullanıcının sayfalarına dokunulmaz ve boş sayfa
    # hakkı gerekmez. Varsa eski geçici sayfa yeniden kullanılır. İstemci geçici sayfayı reddederse
    # eski yola düşeriz (Kumanda sayfası / yeni sayfa / kullanıcının seçtiği sayfa).
    status, data, page_id = _apply_temporary(r, idx, me["championId"], champ, perks)
    if not 200 <= status < 300:
        status, data, page_id = _apply_to_custom_page(a, champ, r, perks)
        if status is None:
            return data
    if not 200 <= status < 300:
        return status, data
    if page_id is not None:
        lcu.request("PUT", "/lol-perks/v1/currentpage", page_id)

    # Önerilen büyüleri de uygula (o modda geçerliyse) ve sonucunu doğrula.
    body = Err(message=None)
    if a.get("withSpells"):
        note = apply_spells(r.get("summonerSpellIds") or [], mode)
        if note:
            body.update(spells=note["text"], spellsCode=note["code"], spellsParams=note["params"])
    return 200, body


def _spell_note(code, text, **params):
    return {"code": code, "text": text, "params": params}


def apply_spells(ids, mode):
    """Büyüleri ayarlar, istemciden geri okuyarak doğrular.
    Sonuç: None (tamam) veya {code, text (Türkçe), params}."""
    if len(ids) != 2:
        return _spell_note("SPELLS_NO_DATA", "Öneride büyü bilgisi yok")
    allowed = {s["id"] for s in spells_for_mode(mode)}
    s1, s2 = int(ids[0]), int(ids[1])
    if s1 not in allowed or s2 not in allowed:
        return _spell_note("SPELLS_NOT_IN_MODE", f"Önerilen büyüler bu modda seçilemiyor ({s1}, {s2})",
                           spell1=s1, spell2=s2)
    last = None
    for attempt in range(2):
        status, data = lcu.request("PATCH", "/lol-champ-select/v1/session/my-selection",
                                   {"spell1Id": s1, "spell2Id": s2})
        time.sleep(0.4)
        me = my_champ_info() or {}
        if {me.get("spell1"), me.get("spell2")} == {s1, s2}:
            return None
        last = f"{status} {(data or {}).get('message') if isinstance(data, dict) else ''}".strip()
        print(f"  büyü ayarlanamadı (deneme {attempt + 1}): istemci {last}, şu anki büyüler {me.get('spell1')}/{me.get('spell2')}")
    return _spell_note("SPELLS_REJECTED", f"İstemci kabul etmedi ({last})", detail=last)


# ---------------------------------------------------------------------------
# Maç öncesi analiz: oyun başlayınca 10 oyuncuyu arka planda inceler.
# ---------------------------------------------------------------------------
from concurrent.futures import Future, ThreadPoolExecutor, as_completed

TIERS = ["IRON", "BRONZE", "SILVER", "GOLD", "PLATINUM", "EMERALD", "DIAMOND", "MASTER", "GRANDMASTER", "CHALLENGER"]
DIVISIONS = {"IV": 0, "III": 1, "II": 2, "I": 3}
_analysis = {"key": None, "status": "idle", "data": None, "done": 0, "total": 0, "teams": None, "slots": None}
_analysis_lock = threading.Lock()

# Her istek için üst sınır: istemci bazen Riot sunucusunu beklerken takılıyor; tek bir yavaş istek
# bütün analizi kilitlemesin, o oyuncunun eksik bilgisi "yok" olarak kalsın.
ANALYSIS_TIMEOUT = 8
# Oyuncunun ham verisi (lig, son maçlar, ustalık) bu süre hatırlanır: kendin, premade arkadaşın ve
# şampiyon seçiminde önceden çekilen takım arkadaşların oyun başında beklemez.
PLAYER_TTL = 10 * 60
_player_raw = {}       # puuid -> (zaman, ham veri)
_player_inflight = {}  # puuid -> Future (aynı oyuncu iki kez çekilmesin)
_raw_lock = threading.Lock()
# 10 aynı anda istemciyi zorluyor; ön analiz ve maç analizi aynı havuzu paylaşır.
_analysis_pool = ThreadPoolExecutor(max_workers=5, thread_name_prefix="analysis")


def rank_info(puuid):
    rs = lcu.get(f"/lol-ranked/v1/ranked-stats/{puuid}", timeout=ANALYSIS_TIMEOUT) or {}
    queues = {q.get("queueType"): q for q in rs.get("queues", [])}
    for qt, label, code in (("RANKED_SOLO_5x5", "Tek/Çift", "solo"), ("RANKED_FLEX_SR", "Esnek", "flex")):
        q = queues.get(qt) or {}
        tier = q.get("tier") or ""
        if tier and tier not in ("NONE", "UNRANKED"):
            return {"queue": label, "queueCode": code, "tier": tier, "division": q.get("division") if q.get("division") != "NA" else "",
                    "lp": q.get("leaguePoints", 0)}
    return None


def rank_score(r):
    """Ortalama lig hesabı için sayısal değer (Iron IV = 0)."""
    if not r or r["tier"] not in TIERS:
        return None
    return TIERS.index(r["tier"]) * 4 + DIVISIONS.get(r["division"], 3)


def score_to_rank(score):
    tier = TIERS[min(int(score // 4), len(TIERS) - 1)]
    div = ["IV", "III", "II", "I"][int(score % 4)] if tier not in ("MASTER", "GRANDMASTER", "CHALLENGER") else ""
    return {"tier": tier, "division": div}


def recent_games(puuid, count=20):
    """Oyuncunun son gerçek maçları (antrenman, özel oyun ve eğitim hariç); alınamazsa None."""
    # İstemci aynı anda çok sorguda bazen cevap vermiyor: bir kez daha dene
    mh = None
    for attempt in range(2):
        mh = lcu.get(f"/lol-match-history/v1/products/lol/{puuid}/matches?begIndex=0&endIndex={count}",
                     timeout=ANALYSIS_TIMEOUT)
        if mh:
            break
        time.sleep(1)
    if not mh:
        return None
    out = []
    for gm in (mh.get("games") or {}).get("games") or []:
        if gm.get("gameType") != "MATCHED_GAME" or gm.get("gameMode") in ("PRACTICETOOL", "TUTORIAL"):
            continue
        p = (gm.get("participants") or [{}])[0]
        st = p.get("stats") or {}
        if gm.get("gameDuration", 0) < 300:  # erken biten (remake) maçları sayma
            continue
        out.append({"championId": p.get("championId"), "win": bool(st.get("win")),
                    "k": st.get("kills", 0), "d": st.get("deaths", 0), "a": st.get("assists", 0),
                    "time": gm.get("gameCreation", 0), "queueId": gm.get("queueId")})
    out.sort(key=lambda g: g["time"], reverse=True)
    return out[:count]


def _fetch_raw(puuid):
    """Oyuncunun şampiyondan bağımsız ham verisi. `complete`: her parça alındı (yalnız o zaman önbelleğe girer)."""
    summ = summoner_by_puuid(puuid, timeout=ANALYSIS_TIMEOUT) or {}
    rank = rank_info(puuid)
    games = recent_games(puuid)
    mastery = lcu.get(f"/lol-champion-mastery/v1/{puuid}/champion-mastery", timeout=ANALYSIS_TIMEOUT)
    return {"summoner": summ, "rank": rank, "games": games or [], "mastery": mastery or [],
            "complete": games is not None and mastery is not None}


def _load_raw(puuid):
    try:
        raw = _fetch_raw(puuid)
    except LCUOffline:
        raw = None
    with _raw_lock:
        _player_inflight.pop(puuid, None)
        if raw and raw["complete"]:
            now = time.time()
            # Süresi dolan kayıtlar burada atılır (yoksa karşılaşılan her oyuncu sonsuza kadar bellekte kalırdı).
            for old in [p for p, (at, _) in _player_raw.items() if now - at >= PLAYER_TTL]:
                del _player_raw[old]
            _player_raw[puuid] = (now, raw)
    return raw


def player_raw(puuid):
    """Oyuncunun ham verisi için Future: önbellekteyse hazır, çekiliyorsa aynısı, yoksa havuza atılır."""
    with _raw_lock:
        hit = _player_raw.get(puuid)
        if hit and time.time() - hit[0] < PLAYER_TTL:
            f = Future()
            f.set_result(hit[1])
            return f
        f = _player_inflight.get(puuid)
        if f is None:
            f = _analysis_pool.submit(_load_raw, puuid)
            _player_inflight[puuid] = f
        return f


def build_player(p, raw):
    """Ham veriden bu maçtaki şampiyona göre lig, form, şampiyon performansı, ustalık ve etiketler."""
    res = {**p, "rank": None, "form": None, "champ": None, "mastery": None, "tags": []}
    res.setdefault("icon", 0)
    if not raw or not p.get("puuid") or p.get("bot"):
        return res
    s = raw["summoner"]
    if not res.get("name"):
        # Oyun sırasında istemci ad/simge göndermiyor; kimlikle soruyoruz (önbellekli).
        res["name"] = s.get("name", "")
        res["tag"] = s.get("tag") or res.get("tag", "")
    res["icon"] = res.get("icon") or s.get("icon") or 0
    res["rank"] = raw["rank"]
    games = raw["games"]
    if games:
        wins = sum(g["win"] for g in games)
        streak = 0
        for g in games:
            if g["win"] == games[0]["win"]:
                streak += 1
            else:
                break
        res["form"] = {"games": len(games), "wins": wins, "streak": streak if games[0]["win"] else -streak,
                       "last": [g["win"] for g in games[:10]]}
    cg = [g for g in games if g["championId"] == p.get("championId")]
    if cg:
        k, d, a = (sum(g[x] for g in cg) for x in "kda")
        res["champ"] = {"games": len(cg), "wins": sum(g["win"] for g in cg),
                        "kda": round((k + a) / max(d, 1), 2), "avg": [round(k / len(cg), 1), round(d / len(cg), 1), round(a / len(cg), 1)]}
    mastery = raw["mastery"]
    top = sorted(mastery, key=lambda m: m.get("championPoints", 0), reverse=True)
    m = next((x for x in mastery if x.get("championId") == p.get("championId")), None)
    if m:
        res["mastery"] = {"level": m.get("championLevel", 0), "points": m.get("championPoints", 0),
                          "lastPlay": m.get("lastPlayTime", 0),
                          "rank": next((i + 1 for i, x in enumerate(top) if x.get("championId") == p.get("championId")), None)}
    res["tags"] = player_tags(res, games)
    return res


def analyze_player(p):
    """Tek oyuncu için lig, form, şampiyon performansı, ustalık ve etiketler."""
    if not p.get("puuid") or p.get("bot"):
        return build_player(p, None)
    return build_player(p, player_raw(p["puuid"]).result())


def player_tags(r, games):
    """Göze çarpan durumlar: {text (Türkçe), kind: good | bad | info, code, params}"""
    tags = []

    def tag(code, text, kind, **params):
        tags.append({"text": text, "kind": kind, "code": code, "params": params})

    m, c, f = r["mastery"], r["champ"], r["form"]
    points = (m or {}).get("points", 0)
    if points < 10000 and not c:
        tag("new_on_champ", "Bu şampiyonda yeni", "bad")
    elif m and m.get("rank") == 1:
        tag("main_champ", "Ana şampiyonu", "good")
    elif points >= 200000:
        tag("champ_expert", "Şampiyon uzmanı", "good")
    if m and m.get("lastPlay") and time.time() * 1000 - m["lastPlay"] > 60 * 24 * 3600 * 1000:
        tag("champ_long_break", "Bu şampiyonu uzun süredir oynamıyor", "info")
    if f:
        if f["streak"] >= 3:
            tag("win_streak", f"{f['streak']} galibiyet serisi", "good", n=f["streak"])
        elif f["streak"] <= -3:
            tag("loss_streak", f"{-f['streak']} mağlubiyet serisi", "bad", n=-f["streak"])
        if f["games"] >= 8:
            wr = f["wins"] / f["games"]
            if wr >= 0.65:
                tag("in_form", "Formda", "good")
            elif wr <= 0.35:
                tag("out_of_form", "Formsuz", "bad")
    if c and c["games"] >= 4 and c["wins"] / c["games"] >= 0.65:
        tag("good_on_champ", "Bu şampiyonda başarılı", "good")
    if not games:
        tag("no_recent_games", "Son maç bilgisi yok", "info")
    return tags


def live_game_players():
    """Oyundaki 10 oyuncuyu istemciden alır: (anahtar, [benim takım, rakip takım])."""
    gs = lcu.get("/lol-gameflow/v1/session") or {}
    gd = gs.get("gameData") or {}
    sel = {}
    for s in gd.get("playerChampionSelections") or []:
        sel[s.get("puuid") or s.get("summonerInternalName")] = s
    me = (lcu.get("/lol-summoner/v1/current-summoner") or {}).get("puuid")
    teams = []
    for team in (gd.get("teamOne") or [], gd.get("teamTwo") or []):
        players = []
        for p in team:
            s = sel.get(p.get("puuid")) or sel.get(p.get("summonerInternalName")) or {}
            players.append({
                "puuid": p.get("puuid"),
                "bot": bool(p.get("botDifficulty") and p.get("botDifficulty") != "NONE") or not p.get("puuid"),
                "name": p.get("gameName") or p.get("summonerName") or p.get("riotIdGameName") or "",
                "tag": p.get("tagLine") or p.get("riotIdTagLine") or "",
                "icon": p.get("profileIconId") or 0,
                "championId": p.get("championId") or s.get("championId") or 0,
                "position": p.get("selectedPosition") or "",
                "spells": [s.get("spell1Id") or 0, s.get("spell2Id") or 0],
                "isMe": p.get("puuid") == me,
            })
        teams.append(players)
    _add_missing_players(teams, sel, me)
    if teams and teams[1] and any(p["isMe"] for p in teams[1]):
        teams.reverse()  # kendi takımımız hep önce
    return gd.get("gameId"), teams


def _add_missing_players(teams, sel, me):
    """İstemci bazen bir oyuncuyu takım listesinden atlıyor (ör. 5'e 4) ama şampiyon seçimleri listesinde
    o oyuncu var: eksikleri oradan tamamlar. Takımı oyun içi veriden (şampiyon adıyla) bulunur; o veri
    henüz yoksa (yükleme ekranı) eksik kalan tek takıma eklenir."""
    if len(teams) != 2:
        return
    known = {p["puuid"] for t in teams for p in t if p.get("puuid")}
    missing = [s for key, s in sel.items() if s.get("puuid") and s["puuid"] not in known]
    if not missing:
        return
    live = live_client_players() or []
    names = {c["id"]: c["name"] for c in champions()} if live else {}
    my_team_no = next((i for i, t in enumerate(teams) if any(p["puuid"] == me for p in t)), None)
    my_side = None
    for lp in live:
        if my_team_no is not None and any(names.get(p["championId"]) == lp.get("championName") for p in teams[my_team_no]):
            my_side = lp.get("team")
            break
    for s in missing:
        cid = s.get("championId") or 0
        target = None
        lp = next((x for x in live if names.get(cid) and x.get("championName") == names.get(cid)), None)
        if lp and my_side and my_team_no is not None:
            target = my_team_no if lp.get("team") == my_side else 1 - my_team_no
        else:
            short = [i for i, t in enumerate(teams) if len(t) < 5]
            if len(short) == 1:
                target = short[0]
        if target is None:
            continue
        teams[target].append({
            "puuid": s["puuid"], "bot": False, "name": "", "tag": "", "icon": 0,
            "championId": cid, "position": "",
            "spells": [s.get("spell1Id") or 0, s.get("spell2Id") or 0], "isMe": s["puuid"] == me,
        })


def match_players(game_id):
    """Test için: geçmiş bir maçın 10 oyuncusunu 'şu anki maç' gibi kurar."""
    full = lcu.get(f"/lol-match-history/v1/games/{game_id}", timeout=25) or {}
    me = (lcu.get("/lol-summoner/v1/current-summoner") or {}).get("puuid")
    ids = {i["participantId"]: i["player"] for i in full.get("participantIdentities", [])}
    by_team = {}
    for p in full.get("participants", []):
        pl = ids.get(p["participantId"], {})
        by_team.setdefault(p.get("teamId"), []).append({
            "puuid": pl.get("puuid"), "bot": not pl.get("puuid"),
            "name": pl.get("gameName") or pl.get("summonerName") or "", "tag": pl.get("tagLine", ""),
            "icon": pl.get("profileIcon") or 0,
            "championId": p.get("championId"), "position": "",
            "spells": [p.get("spell1Id") or 0, p.get("spell2Id") or 0], "isMe": pl.get("puuid") == me,
        })
    teams = [by_team.get(100, []), by_team.get(200, [])]
    if any(p["isMe"] for p in teams[1]):
        teams.reverse()
    return f"test-{game_id}", teams


def _run_analysis(key, teams):
    """Oyuncular hazır oldukça yuvalarına yazılır (telefon satırları sırayla doldurur); hepsi bitince
    takım ortalamaları hesaplanır."""
    flat = [p for t in teams for p in t]
    pending = {}
    for i, p in enumerate(flat):
        if p.get("puuid") and not p.get("bot"):
            pending[player_raw(p["puuid"])] = i  # önbellekteki ve önceden çekilenler hemen hazır
        else:
            _fill_slot(key, i, build_player(p, None))
    by_future = {}
    for f, i in pending.items():
        by_future.setdefault(f, []).append(i)
    retry = []
    for f in as_completed(by_future):
        raw = f.result()
        for i in by_future[f]:
            _fill_slot(key, i, build_player(flat[i], raw))
        if raw and not raw["complete"]:
            retry.append(by_future[f])
    # Zaman aşımına uğrayanlar (eksik kalan oyuncular) herkes bittikten sonra bir kez daha denenir;
    # o sırada kartları eksik bilgiyle görünür, yanıt gelirse tamamlanır.
    for idxs in retry:
        with _analysis_lock:
            if _analysis["key"] != key:
                return
        raw = player_raw(flat[idxs[0]]["puuid"]).result()
        if raw and (raw["games"] or raw["mastery"] or raw["rank"]):
            for i in idxs:
                _fill_slot(key, i, build_player(flat[i], raw), replace=True)
    with _analysis_lock:
        if _analysis["key"] != key:
            return
        it = iter(_analysis["slots"])
    out = []
    for t in teams:
        players = [next(it) for _ in t]
        scores = [s for s in (rank_score(p["rank"]) for p in players) if s is not None]
        avg = score_to_rank(sum(scores) / len(scores)) if scores else None
        out.append({"players": players, "avgRank": avg, "ranked": len(scores)})
    with _analysis_lock:
        if _analysis["key"] == key:
            _analysis.update(status="ready", data={"teams": out})


def _fill_slot(key, i, player, replace=False):
    with _analysis_lock:
        if _analysis["key"] != key:
            return
        if _analysis["slots"][i] is None:
            _analysis["done"] += 1
        elif not replace:
            return
        _analysis["slots"][i] = player


def _partial_data():
    """Analiz sürerken: biten oyuncular dolu, bekleyenler yalnız temel bilgiyle ve `pending: true`.
    (Kilit altında çağrılır.)"""
    slots = iter(_analysis["slots"])
    teams = []
    for t in _analysis["teams"]:
        players = []
        for p in t:
            done = next(slots)
            players.append(done if done is not None else
                           {**p, "pending": True, "rank": None, "form": None, "champ": None, "mastery": None, "tags": []})
        teams.append({"players": players, "avgRank": None, "ranked": 0})
    return {"teams": teams}


_live = {"key": None, "players": None}
_last_bans = {"mine": [], "theirs": [], "time": 0}


def live_client_players():
    """Oyun içi veri (oyun yüklendikten sonra 2999 portunda açılır): botlar dahil
    tüm oyuncuların büyüleri ve rünleri."""
    try:
        with urllib.request.urlopen("https://127.0.0.1:2999/liveclientdata/playerlist",
                                    context=lcu.ctx, timeout=2) as r:
            data = json.load(r)
            return data if isinstance(data, list) else None
    except (OSError, ValueError):
        return None


def enrich_analysis(data, key):
    """Hazır analize oyun içi büyü/rün bilgisi, botlar ve yasakları ekler."""
    out = {**data, "teams": [{**t, "players": [dict(p) for p in t["players"]]} for t in data["teams"]]}
    if time.time() - _last_bans["time"] < 20 * 60:
        out["teams"][0]["bans"] = _last_bans["mine"]
        out["teams"][1]["bans"] = _last_bans["theirs"]

    if _live["key"] != key:
        pl = live_client_players()
        if not pl:
            return out
        _live.update(key=key, players=pl)
    pl = _live["players"]

    info = perk_info()
    spell_by_name = {}
    for s in sorted(all_spells(), key=lambda s: -s["id"]):  # aynı adlılarda küçük numara kalsın
        spell_by_name[s.get("name")] = s
    champ_ids = {c["name"]: c["id"] for c in champions()}

    def attach(p, lp):
        runes = lp.get("runes") or {}
        key_id = (runes.get("keystone") or {}).get("id")
        sec_id = (runes.get("secondaryRuneTree") or {}).get("id")
        p["runes"] = {"keystone": (info.get(key_id) or {}).get("icon", ""),
                      "keystoneName": (runes.get("keystone") or {}).get("displayName", ""),
                      "secondary": (info.get(sec_id) or {}).get("icon", "")}
        ss = lp.get("summonerSpells") or {}
        p["spellIcons"] = [
            (spell_by_name.get((ss.get(k) or {}).get("displayName")) or {}).get("iconPath", "")
            for k in ("summonerSpellOne", "summonerSpellTwo")
        ]

    by_riot_id = {lp.get("riotId"): lp for lp in pl}
    my_side = None
    for ti, t in enumerate(out["teams"]):
        for p in t["players"]:
            lp = by_riot_id.get(f"{p.get('name')}#{p.get('tag')}")
            if lp:
                attach(p, lp)
                if ti == 0:
                    my_side = lp.get("team")
    if my_side:  # botları doğru takıma ekle
        for lp in pl:
            if lp.get("isBot"):
                bot = {"bot": True, "name": lp.get("championName", ""), "tag": "", "isMe": False, "icon": 0,
                       "championId": champ_ids.get(lp.get("championName"), 0),
                       "position": lp.get("position", ""), "tags": []}
                attach(bot, lp)
                out["teams"][0 if lp.get("team") == my_side else 1]["players"].append(bot)
    return out


def analysis_state(test_game=None):
    """Analizi gerekirse başlatır ve durumunu döndürür."""
    if test_game:
        key, teams = match_players(int(test_game))
    else:
        if lcu.get("/lol-gameflow/v1/gameflow-phase") not in ("GameStart", "InProgress", "Reconnect"):
            return {"status": "idle"}
        if is_tft_mode(current_game_mode()):
            return {"status": "unsupported"}
        key, teams = live_game_players()
    if not teams or not any(teams):
        return {"status": "nodata"}
    with _analysis_lock:
        if _analysis["key"] != key:
            total = sum(len(t) for t in teams)
            _analysis.update(key=key, status="loading", data=None, done=0, total=total,
                             teams=teams, slots=[None] * total)
            threading.Thread(target=_run_analysis, args=(key, teams), daemon=True).start()
        res = {k: _analysis[k] for k in ("status", "data", "done", "total")}
        if res["status"] == "loading":
            res["data"] = _partial_data()
    if res["status"] == "ready" and res["data"]:
        res["data"] = enrich_analysis(res["data"], key)
    return res


_last_api_use = 0.0       # telefon/web en son ne zaman durum sordu
_analysis_auto = {"phase": None}
ANALYSIS_IDLE_WINDOW = 15 * 60


def note_api_use():
    global _last_api_use
    _last_api_use = time.time()
    note_demand()


def analysis_tick():
    """Arka planda: şampiyon seçiminde takım arkadaşlarını önceden çeker, oyun başlar başlamaz analizi
    başlatır (telefonun oyun ekranını açmasını beklemeden). Kumanda kullanılmıyorsa istemciyi yormaz."""
    if time.time() - _last_api_use > ANALYSIS_IDLE_WINDOW and not PUSH.active():
        return
    phase = lcu.get("/lol-gameflow/v1/gameflow-phase", timeout=2)
    if phase == "ChampSelect":
        _analysis_auto["phase"] = phase
        s = lcu.get("/lol-champ-select/v1/session") or {}
        # Yalnız kendi takımım: rakip kimlikleri seçimde gizli (Riot kuralı), onlar oyun başında gelir.
        for p in s.get("myTeam") or []:
            if p.get("puuid"):
                player_raw(p["puuid"])
    elif phase in ("GameStart", "InProgress", "Reconnect"):
        if _analysis_auto["phase"] != "game" and not is_tft_mode(current_game_mode()):
            if analysis_state().get("status") in ("loading", "ready"):
                _analysis_auto["phase"] = "game"
    else:
        _analysis_auto["phase"] = phase


def _note_league_version():
    """Telemetri kurulum bilgisi: bağlı League istemcisinin sürümü (bağlantı başına bir kez)."""
    st = telemetry.state()
    if st is None or not st.url or st.system.get("league") or lcu.port is None:
        return
    data = lcu.get("/system/v1/builds") or {}
    telemetry.set_system("league", str(data.get("version") or ""))


def analysis_loop():
    while True:
        time.sleep(2)
        try:
            _note_league_version()
            analysis_tick()
        except LCUOffline:
            pass
        except Exception as e:  # arka plan analizi sunucuyu asla düşürmesin
            print(f"analiz döngüsü: {e}", flush=True)
            time.sleep(5)


# ---------------------------------------------------------------------------
# Arkadaşlar, davetler ve sohbet
# ---------------------------------------------------------------------------

AVAIL_ORDER = {"chat": 0, "away": 1, "dnd": 2, "mobile": 3, "offline": 4}
GROUP_CHAT_NAMES = {"championSelect": "Şampiyon seçimi sohbeti", "customGame": "Lobi sohbeti",
                    "lobby": "Lobi sohbeti", "postGame": "Maç sonu sohbeti", "club": "Kulüp sohbeti"}
# Grup sohbeti türü -> dilden bağımsız ad kodu (bilinmeyenler "group")
GROUP_CHAT_CODES = {"championSelect": "champ_select", "customGame": "lobby", "lobby": "lobby",
                    "postGame": "post_game", "club": "club"}


def my_chat_id():
    with _cache_lock:
        if "chat_me" not in _cache:
            _cache["chat_me"] = (lcu.get("/lol-chat/v1/me") or {}).get("pid")
        return _cache["chat_me"]


def friends_state():
    out = []
    for f in lcu.get("/lol-chat/v1/friends") or []:
        lol = f.get("lol") or {}
        out.append({
            "id": f.get("pid") or f.get("id"),
            "summonerId": f.get("summonerId"),
            "puuid": f.get("puuid"),
            "name": f.get("gameName") or f.get("name") or "",
            "tag": f.get("gameTag") or "",
            "icon": f.get("icon"),
            "availability": f.get("availability") or "offline",
            "product": f.get("product") or "",
            "status": lol.get("gameStatus") or "",
            "queueId": int(lol["queueId"]) if str(lol.get("queueId") or "").lstrip("-").isdigit() else None,
            "championId": int(lol["championId"]) if str(lol.get("championId") or "").isdigit() else 0,
            "since": int(lol["timeStamp"]) if str(lol.get("timeStamp") or "").isdigit() else 0,
            "lastSeen": f.get("lastSeenOnlineTimestamp") or 0,
            "statusMessage": f.get("statusMessage") or "",
        })
    out.sort(key=lambda f: (AVAIL_ORDER.get(f["availability"], 5), f["name"].lower()))
    return out


def sender_name(msg, friends_by_id):
    pid = msg.get("fromPid") or msg.get("fromId")
    if pid and pid in friends_by_id:
        return friends_by_id[pid]
    sid = msg.get("fromSummonerId")
    if sid:
        info = summoner_by_id(sid)
        if info and info["name"]:
            return info["name"]
    return ""


def friend_icons(friends=None):
    """Arkadaş listesinden puuid -> profil simgesi."""
    if friends is None:
        friends = lcu.get("/lol-chat/v1/friends") or []
    return {f.get("puuid"): f.get("icon") for f in friends
            if f.get("puuid") and isinstance(f.get("icon"), int) and f.get("icon") > 0}


def conversations_state():
    out = []
    known = None
    for c in lcu.get("/lol-chat/v1/conversations") or []:
        last = c.get("lastMessage") or {}
        group = c.get("type") != "chat"
        icon = 0
        if not group:
            if known is None:
                known = friend_icons()
            icon = summoner_icon(c.get("puuid") or pid_puuid(c.get("pid") or c.get("id")), known=known)
        out.append({
            "id": c["id"],
            "type": c.get("type"),
            "group": group,
            "name": GROUP_CHAT_NAMES.get(c.get("type"), "Grup sohbeti") if group else (c.get("gameName") or c.get("name") or ""),
            "nameCode": GROUP_CHAT_CODES.get(c.get("type"), "group") if group else None,
            "tag": "" if group else (c.get("gameTag") or ""),
            "icon": icon,
            "unread": c.get("unreadMessageCount") or 0,
            "last": {"body": last.get("body", ""), "time": last.get("timestamp", ""),
                     "mine": (last.get("fromPid") or last.get("fromId")) == my_chat_id(),
                     "system": last.get("type") not in CHAT_TYPES} if last else None,
        })
    # En son mesaja göre sırala, grup (lobi) sohbetleri en üstte kalsın
    out.sort(key=lambda c: (c["last"] or {}).get("time", ""), reverse=True)
    out.sort(key=lambda c: not c["group"])
    return out


CHAT_TYPES = ("chat", "groupchat")
# (desen, Türkçe karşılık, dilden bağımsız kod)
_NOTICE_TR = [
    (r"^You are now the party owner\.?$", "Artık lobi liderisin.", "you_party_owner"),
    (r"^(.+) is now the party owner\.?$", r"\1 artık lobi lideri.", "party_owner"),
    (r"^(.+) has joined the lobby\.?$", r"\1 lobiye katıldı.", "joined_lobby"),
    (r"^(.+) has left the lobby\.?$", r"\1 lobiden ayrıldı.", "left_lobby"),
    (r"^(.+) was kicked from the lobby\.?$", r"\1 lobiden atıldı.", "kicked_lobby"),
]


def parse_notice(text):
    """İstemcinin İngilizce bildirimini tanır: (Türkçe metin, {code, name}) veya (metin, None)."""
    for pattern, repl, code in _NOTICE_TR:
        m = re.match(pattern, text or "")
        if m:
            return re.sub(pattern, repl, text), {"code": code, "name": m.group(1) if m.groups() else ""}
    return text, None


def translate_notice(text):
    """İstemcinin İngilizce bildirimlerini Türkçeye çevirir (bilinmeyenler olduğu gibi kalır)."""
    return parse_notice(text)[0]


def mark_read(conv_id):
    """Telefonda açılan sohbeti istemcide okundu yapar.

    İstemcide okundu işaretinin tek yolu sohbeti etkin (açık) yapmak; unreadMessageCount'u PUT etmek
    işe yaramıyor. Sonra PC'de açık sohbet neyse ona dönülür, yoksa etkinlik bırakılır.
    """
    before = (lcu.get("/lol-chat/v1/conversations/active") or {}).get("id")
    if before == conv_id:
        return
    lcu.request("PUT", "/lol-chat/v1/conversations/active", {"id": conv_id})
    if before:
        lcu.request("PUT", "/lol-chat/v1/conversations/active", {"id": before})
    else:
        lcu.request("DELETE", "/lol-chat/v1/conversations/active")


def messages_state(conv_id):
    me = my_chat_id()
    flist = friends_state()
    friends = {f["id"]: f["name"] for f in flist}
    known = friend_icons(flist)
    msgs = lcu.get(f"/lol-chat/v1/conversations/{quote(conv_id, safe='')}/messages") or []
    conv = next((c for c in lcu.get("/lol-chat/v1/conversations") or [] if c.get("id") == conv_id), {})
    if conv.get("unreadMessageCount"):
        mark_read(conv_id)
    group = conv.get("type", "chat") != "chat"
    out = []
    for m in msgs[-100:]:
        mine = (m.get("fromPid") or m.get("fromId")) == me
        body = m.get("body", "")
        # Sohbet dışı her tür (system, information, celebration…) ortada bildirim olarak gösterilir
        system = m.get("type") not in CHAT_TYPES
        notice = None
        if system:
            body, notice = parse_notice(body)
        name = "" if mine else sender_name(m, friends)
        icon = 0
        if not mine and not system:
            icon = summoner_icon(m.get("fromPuuid") or pid_puuid(m.get("fromPid") or m.get("fromId")),
                                 sid=m.get("fromSummonerId"), known=known)
        if system and body in ("joined_room", "left_room"):
            # İstemcinin iç mesajları: özel sohbette gizle, grupta anlaşılır yaz
            if not group:
                continue
            notice = {"code": ("you_" if mine else "") + body, "name": "" if mine else name}
            body = f"{'Sen' if mine else (name or 'Bir oyuncu')} {'katıldı' if body == 'joined_room' else 'ayrıldı'}"
        out.append({"id": m.get("id"), "body": body, "time": m.get("timestamp", ""),
                    "mine": mine, "system": system, "from": name, "fromIcon": icon, "notice": notice})
    return out


def social_summary():
    """Her saniye telefona giden kısa özet: okunmamış mesaj ve bekleyen davetler."""
    unread = sum(c.get("unreadMessageCount") or 0 for c in lcu.get("/lol-chat/v1/conversations") or [])
    invites = []
    for inv in lcu.get("/lol-lobby/v2/received-invitations") or []:
        if (inv.get("state") or "").lower() != "pending":
            continue
        q = (inv.get("gameConfig") or {}).get("queueId")
        qname, qcode, qparams = queue_label(q) if q else ("", None, None)
        invites.append({"id": inv.get("invitationId"),
                        "from": inv.get("fromSummonerName") or inv.get("fromGameName") or "",
                        "fromId": inv.get("fromSummonerId"),
                        "fromCode": None,
                        "queue": qname, "queueNameCode": qcode, "queueNameParams": qparams})
    # Davet edenin simgesi (ve ad boşsa adı) kimlikle bulunur (önbellekli)
    for inv in invites:
        s = (summoner_by_id(inv["fromId"]) if inv["fromId"] else None) or {}
        inv["fromIcon"] = s.get("icon") or 0
        if not inv["from"]:
            inv["from"] = s.get("name", "")
            if not inv["from"]:
                inv["from"], inv["fromCode"] = "Bir arkadaşın", "unknown_friend"
    return {"unread": unread, "invites": invites}


def recent_players():
    """Son oynanan oyuncular (davet paneli için): en yeniler önce, her kişi bir kez,
    arkadaşlar ve kendimiz hariç."""
    me = (lcu.get("/lol-summoner/v1/current-summoner") or {}).get("puuid")
    friends = {f.get("puuid") for f in lcu.get("/lol-chat/v1/friends") or []}
    rows = lcu.get("/lol-match-history/v1/recently-played-summoners", timeout=15) or []
    rows.sort(key=lambda r: r.get("gameCreationDate") or "", reverse=True)
    out, seen = [], set()
    for r in rows:
        p = r.get("puuid")
        if not p or p in seen or p == me or p in friends or not r.get("summonerId"):
            continue
        seen.add(p)
        out.append({"summonerId": r["summonerId"], "name": r.get("gameName") or r.get("summonerName") or "",
                    "tag": r.get("tagLine") or "", "championId": r.get("championId") or 0,
                    "icon": r.get("profileIconId") or 0,
                    "time": r.get("gameCreationDate") or ""})
    out = out[:25]
    # Liste simge içermiyor: tek toplu istekle (önbellekli) tamamla; hata listeyi bozmasın
    try:
        infos = summoners_by_ids([p["summonerId"] for p in out if not p["icon"]])
    except LCUOffline:
        raise
    except Exception:
        infos = {}
    for p in out:
        p["icon"] = p["icon"] or (infos.get(p["summonerId"]) or {}).get("icon") or 0
    return out


def send_message(conv_id, body, group):
    body = (body or "").strip()
    if not body:
        return 400, err("EMPTY_MESSAGE", "Boş mesaj gönderilemez")
    if len(body) > 500:
        return 400, err("MESSAGE_TOO_LONG", "Mesaj çok uzun", max=500)
    return lcu.request("POST", f"/lol-chat/v1/conversations/{quote(conv_id, safe='')}/messages",
                       {"body": body, "type": "groupchat" if group else "chat"})


# ---------------------------------------------------------------------------
# Otomatik mod: maçı kabul et, yasakla, seç, rün ve büyüleri uygula.
# Telefon kilitliyken de çalışsın diye sunucuda, arka planda çalışır.
# ---------------------------------------------------------------------------
from collections import deque

AUTO_FILE = os.path.join(DATA_DIR, paths.AUTO_NAME)
_auto_events = deque(maxlen=30)
_auto_done = {"session": None, "actions": set(), "tries": {}, "intent": False, "loadout": None, "ready": None}


def load_autopilot():
    """Diskteki ayarlar (eski tek listeli sürüm de) → rol bazlı ayarlar (kumanda_autopilot)."""
    try:
        with open(AUTO_FILE) as f:
            return autopilot.load(json.load(f))
    except (OSError, ValueError):
        return autopilot.defaults()


_auto = load_autopilot()


def save_autopilot(a):
    """Telefondan gelen ayarları doğrulayıp kaydeder."""
    try:
        new = autopilot.validate(a)
    except autopilot.InvalidSettings as e:
        return 400, err(e.code, e.text)
    _auto.clear()
    _auto.update(new)
    with open(AUTO_FILE, "w") as f:
        json.dump(_auto, f)
    if new["enabled"]:
        auto_log("Otomatik mod açıldı", "autopilot_enabled")
    else:
        auto_log("Ayarlar kaydedildi", "settings_saved")
    return 200, {"message": None}


def auto_log(text, code, **params):
    """Otomatik mod kaydı: Türkçe `text` + dilden bağımsız `code`/`params`."""
    _auto_events.appendleft({"time": time.strftime("%H:%M:%S"), "text": text, "code": code, "params": params})
    print(f"  otomatik: {text}")


def champ_name_of(cid):
    return next((c["name"] for c in champions() if c["id"] == cid), str(cid))


def autopilot_state():
    info = perk_info()
    icon = lambda pid: (info.get(pid) or {}).get("icon", "")
    pages = [{"id": p["id"], "name": p.get("name", ""),
              # Şerit için: ana rün ve ikincil ağaç simgeleri (şampiyon seçimindeki rün düğmesi gibi)
              "keystone": icon((p.get("selectedPerkIds") or [None])[0]), "secondary": icon(p.get("subStyleId"))}
             for p in lcu.get("/lol-perks/v1/pages") or []
             if p.get("isValid", True) and not p.get("isTemporary")]
    return {"settings": dict(_auto), "events": list(_auto_events), "pages": pages}


MAX_LOCK_TRIES = 3


def _auto_reset(sid=None):
    _auto_done.update(session=sid, actions=set(), tries={}, intent=False, loadout=None)


def _auto_champ_select(s):
    if not s:
        return
    sid = s.get("gameId") or s.get("id")
    if _auto_done["session"] != sid:
        _auto_reset(sid)
    me = s.get("localPlayerCellId")
    mine = next((p for p in s.get("myTeam", []) if p.get("cellId") == me), {})
    planning = (s.get("timer") or {}).get("phase") == "PLANNING"
    # Atanan rolün listeleri; rol atanmayan modlarda (ARAM, Normal Kör…) seçim/yasak yok
    position = mine.get("assignedPosition")
    picks, bans = autopilot.lists_for(_auto, position)
    pick_ids = [p["id"] for p in picks]

    # Alınmış/yasaklanmış şampiyonlar: tamamlanmış eylemler ve rakiplerin kilitledikleri.
    # Takım arkadaşlarının gösterdikleri ya da sırası gelip seçmekte oldukları ayrı tutulur
    # (onları kapmayız, yasaklamayız). Kendi gösterdiğim şampiyon engel değildir.
    taken, team_claims = set(), set()
    for p in s.get("theirTeam", []):
        if p.get("championId"):
            taken.add(p["championId"])
    for p in s.get("myTeam", []):
        if p.get("cellId") == me:
            continue
        for key in ("championPickIntent", "championId"):
            if p.get(key):
                team_claims.add(p[key])
    my_pick, my_pick_done, my_pick_any = None, 0, False
    for group in s.get("actions", []):
        for a in group:
            cid = a.get("championId") or 0
            if a.get("completed") and cid > 0 and (a.get("type") == "ban" or a.get("actorCellId") != me):
                taken.add(cid)
            if a.get("actorCellId") == me and a.get("type") == "pick":
                my_pick_any = True
                if a.get("completed"):
                    my_pick_done = cid or my_pick_done
                elif my_pick is None:
                    my_pick = a
    team_claims -= taken
    my_intent = mine.get("championPickIntent") or 0

    def first_available(prefs, kind):
        listed = [i for i in (lcu.get(f"/lol-champ-select/v1/{kind}-champion-ids") or []) if isinstance(i, int) and i > 0]
        for cid in prefs:
            if cid in taken or cid in team_claims:
                continue
            if kind == "bannable" and cid == my_intent:
                continue
            if listed and cid not in listed:
                continue
            return cid
        return None

    # 1) Gösterme aşaması: rolün ilk uygun şampiyonunu göster (kullanıcı kendisi göstermediyse)
    if planning and my_pick and pick_ids and not _auto_done["intent"]:
        _auto_done["intent"] = True
        cid = None if my_intent else first_available(pick_ids, "pickable")
        if cid:
            lcu.request("PATCH", f"/lol-champ-select/v1/session/actions/{my_pick['id']}", {"championId": cid})
            auto_log(f"{champ_name_of(cid)} gösterildi", "champ_hovered", championId=cid, champion=champ_name_of(cid))

    # 2) Sıra bende: rolün listesinden yasakla veya seç
    if not planning:
        for group in s.get("actions", []):
            for a in group:
                if a.get("actorCellId") != me or a.get("completed") or not a.get("isInProgress"):
                    continue
                if a["id"] in _auto_done["actions"]:
                    continue
                kind = a.get("type")
                prefs = bans if kind == "ban" else pick_ids if kind == "pick" else []
                if not prefs:
                    continue
                cid = first_available(prefs, "bannable" if kind == "ban" else "pickable")
                if not cid:
                    _auto_done["actions"].add(a["id"])
                    auto_log(f"Uygun şampiyon kalmadı, {'yasak' if kind == 'ban' else 'seçim'} sana kaldı",
                             "no_champion_left", kind=kind)
                    continue
                time.sleep(1.5)  # istemci ekranının yetişmesi için kısa bekleme
                st, d = lcu.request("PATCH", f"/lol-champ-select/v1/session/actions/{a['id']}",
                                    {"championId": cid, "completed": True})
                ok_text, fail_text = ("yasaklandı", "yasaklanamadı") if kind == "ban" else ("kilitlendi", "kilitlenemedi")
                ok_code, fail_code = ("champ_banned", "champ_ban_failed") if kind == "ban" else ("champ_locked", "champ_lock_failed")
                if 200 <= st < 300:
                    _auto_done["actions"].add(a["id"])
                    auto_log(f"{champ_name_of(cid)} {ok_text}", ok_code, championId=cid, champion=champ_name_of(cid))
                else:
                    # Arada biri almış olabilir: sonraki döngüde listeyi yeniden değerlendirip dener
                    tries = _auto_done["tries"][a["id"]] = _auto_done["tries"].get(a["id"], 0) + 1
                    if tries >= MAX_LOCK_TRIES:
                        _auto_done["actions"].add(a["id"])
                    auto_log(f"{champ_name_of(cid)} {fail_text} ({st})", fail_code,
                             championId=cid, champion=champ_name_of(cid), status=st)

    # 3) Şampiyon kilitlenince: o şampiyonun bu roldeki büyüleri ve rünleri (listede yoksa dokunulmaz).
    # Seçim eylemi olan modlarda yalnız tamamlanmış seçim sayılır (gösterilen şampiyona uygulanmaz).
    locked = my_pick_done if my_pick_any else (mine.get("championId") or 0)
    if locked and _auto_done["loadout"] != locked:
        _auto_done["loadout"] = locked
        entry = autopilot.pick_entry(_auto, position, locked)
        if entry:
            _apply_loadout(entry)


def _apply_loadout(entry):
    if entry["spells"]:
        mode, _ = current_map()
        note = apply_spells(entry["spells"], mode)
        if not note:
            auto_log("Büyüler ayarlandı", "spells_set")
        else:
            auto_log(f"Büyüler ayarlanamadı: {note['text']}", "spells_failed",
                     reason=note["code"], **note["params"])
    runes = entry["runes"]
    if runes == "recommended":
        st, d = apply_recommended({"index": 0, "withSpells": False})
        if st == 409:
            auto_log("Önerilen rünler için boş sayfa yok; telefondan bir kez sayfa seçmelisin", "runes_need_page")
        elif 200 <= st < 300:
            auto_log("Önerilen rünler uygulandı", "runes_applied")
        else:
            auto_log(f"Rünler uygulanamadı ({st})", "runes_failed", status=st)
    elif runes != "none":
        st, d = lcu.request("PUT", "/lol-perks/v1/currentpage", int(runes))
        if 200 <= st < 300:
            auto_log("Rün sayfası seçildi", "rune_page_set")
        else:
            auto_log(f"Rün sayfası seçilemedi ({st})", "rune_page_failed", status=st)


# Bildirim olayları (maç bulundu, yasaklama/seçim sırası) aynı döngüde tespit edilir
PUSH = push_mod.PushService(DATA_DIR, host_fn=lambda: push_host())
_push_detector = push_events.EventDetector()
_activity = live_activity.ActivityTracker()
_activity_queue = {"name": None}  # bu döngünün sıra adı (sıraya girerken bir kez okunur)


def _activity_tick(phase, rc, session):
    """iPhone Live Activity: görünür durum değiştiyse güncelle/bitir. Sıra adı ve sıra süresi döngü
    başına bir kez okunur."""
    search = None
    if phase in ("Matchmaking", "ReadyCheck", "ChampSelect"):
        if _activity_queue["name"] is None:
            try:
                q = ((lcu.get("/lol-gameflow/v1/session") or {}).get("gameData") or {}).get("queue") or {}
                _activity_queue["name"] = queue_name(q.get("id")) if q.get("id") else ""
            except LCUOffline:
                raise
            except Exception:
                _activity_queue["name"] = ""
        if phase == "Matchmaking" and _activity.queue_since is None:
            search = lcu.get("/lol-matchmaking/v1/search") or {}
    else:
        _activity_queue["name"] = None
    change = _activity.update(phase, ready_check=rc, session=session, search=search,
                              queue=(_activity_queue["name"] or "")[:48],
                              champ_name=lambda cid: champ_name_of(cid)[:32], auto=bool(_auto.get("enabled")))
    PUSH.activity(change)
    if change is None and _activity.state is None and phase not in ("Matchmaking", "ReadyCheck", "ChampSelect"):
        PUSH.end_orphan_activities()  # etkinlik gerektirmeyen aşama: önceki çalışmadan kalanı kapat


def autopilot_tick():
    """Otomatik mod döngüsünün bir adımı: otomatik mod ya da otomatik kabul açıksa veya bildirim
    alacak cihaz varsa istemciyi okur. Bildirim olayları, otomasyon harekete geçmeden önce aynı anlık
    görüntüden tespit edilir; gönderim kuyruğa atılır, bu döngüyü bekletmez. Otomatik kabul, otomatik
    moddan (şampiyon seçimi otomasyonu) bağımsızdır."""
    auto_on = bool(_auto.get("enabled"))
    accept_on = bool(_auto.get("autoAccept"))
    push_on = PUSH.active()
    activity_on = push_on and PUSH.activity_wanted()
    if not push_on:
        _push_detector.reset()
    if not activity_on and _activity.state is not None:
        _activity.reset()
    if not auto_on and not accept_on and not push_on:
        return
    try:
        phase = lcu.get("/lol-gameflow/v1/gameflow-phase")
    except LCUOffline:
        _push_detector.update(None)
        if activity_on:
            change = _activity.update(None)  # istemci kapandı: etkinliği bitir
            PUSH.activity(change)
            if change is None:
                PUSH.end_orphan_activities()
        raise
    rc = session = None
    if phase == "ReadyCheck" and (push_on or accept_on):
        rc = lcu.get("/lol-matchmaking/v1/ready-check") or {}
    elif phase == "ChampSelect" and (push_on or auto_on):
        session = lcu.get("/lol-champ-select/v1/session")
    if push_on:
        for ev in _push_detector.update(phase, rc, session, _auto):
            PUSH.notify(ev)
    if activity_on:
        _activity_tick(phase, rc, session)
    if phase == "ReadyCheck" and accept_on:
        if rc.get("playerResponse") == "None":
            st, _ = lcu.request("POST", "/lol-matchmaking/v1/ready-check/accept")
            if 200 <= st < 300:
                auto_log("Maç kabul edildi", "match_accepted")
            else:
                auto_log(f"Maç kabul edilemedi ({st})", "match_accept_failed", status=st)
    if not auto_on:
        return
    if phase == "ChampSelect":
        _auto_champ_select(session)
    else:
        _auto_reset()  # kaçış / yeni sıra: sonraki seçim temiz başlar (oturum kimliği aynı ya da boş gelse bile)


def autopilot_loop():
    while True:
        time.sleep(1)
        try:
            autopilot_tick()
        except LCUOffline:
            pass
        except Exception as e:  # otomasyon hiçbir zaman sunucuyu düşürmesin
            auto_log(f"Hata: {e}", "error", error=str(e))
            time.sleep(3)


def skins_state():
    """Kilitlenen şampiyonun açık kostümleri ve açık renkleri."""
    car = lcu.get("/lol-champ-select/v1/skin-carousel-skins") or []
    out, locked = [], 0
    for sk in car:
        if not sk.get("unlocked") or sk.get("disabled"):
            locked += 1
            continue
        out.append({
            "id": sk["id"], "name": sk.get("name", ""),
            "tile": sk.get("tilePath") or sk.get("splashPath") or "",
            "chromas": [
                {"id": c["id"], "name": c.get("name", ""), "color": (c.get("colors") or ["#888"])[0],
                 "preview": c.get("chromaPreviewPath", "")}
                for c in sk.get("childSkins") or [] if c.get("unlocked") and not c.get("disabled")
            ],
        })
    return {"skins": out, "lockedCount": locked}


def set_skin(skin_id):
    allowed = set()
    for sk in skins_state()["skins"]:
        allowed.add(sk["id"])
        allowed.update(c["id"] for c in sk["chromas"])
    if skin_id not in allowed:
        return 400, err("SKIN_NOT_SELECTABLE", "Bu kostüm seçilemiyor")
    return lcu.request("PATCH", "/lol-champ-select/v1/session/my-selection", {"selectedSkinId": skin_id})


def asset(path):
    """İstemcinin oyun içi görsellerini (büyü/rün simgeleri) telefona iletir."""
    icons = _cache["icons"]
    data = icons.get(path)
    if data is None:
        status, data = lcu.request("GET", path, raw=True)
        if status != 200:
            return None
        icons.put(path, data)
    return data


def champion_icon(cid):
    icons = _cache["icons"]
    data = icons.get(cid)
    if data is None:
        status, data = lcu.request(
            "GET", f"/lol-game-data/assets/v1/champion-icons/{cid}.png", raw=True
        )
        if status != 200:
            return None
        icons.put(cid, data)
    return data


# ---------------------------------------------------------------------------
# Telefona gönderilen sadeleştirilmiş durum
# ---------------------------------------------------------------------------
def time_left(timer):
    """Kalan saniye. İstemci süreyi sadece bir şey değişince güncelliyor,
    bu yüzden son güncellemeden bu yana geçen zamanı çıkarıyoruz."""
    if timer.get("isInfinite"):
        return 0
    left = timer.get("adjustedTimeLeftInPhase") or 0
    stamp = timer.get("internalNowInEpochMs")
    if stamp:
        left -= time.time() * 1000 - stamp
    return max(0, int(left / 1000))


def time_total(timer):
    """Aşamanın toplam saniyesi (süre çubuğunun tam boyu); süresizse 0."""
    if timer.get("isInfinite"):
        return 0
    return max(0, int((timer.get("totalTimeInPhase") or 0) / 1000))


DEBUG_DIR = os.path.join(DATA_DIR, "debug")
_last_snapshot = None


def record_snapshot(s, extra):
    """Şampiyon seçimindeki ham veriyi (sadece değiştiğinde) yerel dosyaya yazar.
    Sorun çıkınca tahmin yerine gerçek veriye bakabilmek için."""
    global _last_snapshot
    key = json.dumps({
        "timer": (s.get("timer") or {}).get("phase"),
        "actions": s.get("actions"),
        "teams": [(p.get("cellId"), p.get("championId"), p.get("championPickIntent"))
                  for p in s.get("myTeam", []) + s.get("theirTeam", [])],
        "swaps": {f: s.get(f) for f in SWAP_FIELDS},
        "extra": extra,
    }, sort_keys=True)
    if key == _last_snapshot:
        return
    _last_snapshot = key
    try:
        os.makedirs(DEBUG_DIR, exist_ok=True)
        path = os.path.join(DEBUG_DIR, "champselect.jsonl")
        if os.path.exists(path) and os.path.getsize(path) > 5_000_000:
            os.replace(path, path + ".old")
        with open(path, "a") as f:
            f.write(json.dumps({"time": time.strftime("%H:%M:%S"), "extra": extra, "session": s}) + "\n")
    except OSError:
        pass


# İstemci alanı -> bizim tür adımız, ve istek adresindeki adı
SWAP_FIELDS = {"positionSwaps": "position", "pickOrderSwaps": "order", "trades": "trade"}
SWAP_PATHS = {"position": "position-swaps", "order": "pick-order-swaps", "trade": "trades"}
SWAP_OPS = {"request", "accept", "decline", "cancel"}


def fallback_allowed(kind, taken):
    """İstemcinin seçilebilir/yasaklanabilir listesi boş gelirse kendi listemizi kurarız."""
    if kind == "ban":
        ids = [c["id"] for c in champions()]
    else:
        ids = []
        for c in lcu.get("/lol-champions/v1/owned-champions-minimal") or []:
            own = c.get("ownership") or {}
            if own.get("owned") or c.get("freeToPlay") or (own.get("rental") or {}).get("rented"):
                ids.append(c["id"])
    return [i for i in ids if i not in taken]



def visible_name(p):
    """Şampiyon seçiminde takım arkadaşının adı - istemci gösteriyorsa.

    Dereceli maçlarda Riot adları gizleyebilir: `nameVisibilityType` "HIDDEN" ise ad gönderilmez ve
    gösterilmez (Riot kuralı; gizli adı başka yoldan bulmaya çalışmıyoruz). "VISIBLE" (normal/özel oyun)
    ve "UNHIDDEN" (dereceli maçta adı açık oyuncu: kendin, birlikte sıraya girdiklerin…) gösterilir."""
    if (p.get("nameVisibilityType") or "VISIBLE").upper() == "HIDDEN":
        return ""
    return p.get("gameName") or ""


def is_bot(p):
    """Şampiyon seçimindeki oyuncu bir bot mu?

    Kayıtlı gerçek oturumlarda (özel oyun, kuyruk 3100) botlar `isHumanoid: true`, `summonerId: 0`,
    boş `gameName` ve `nameVisibilityType: "VISIBLE"` ile geliyor; insan oyuncularda `isHumanoid` false.
    Adı gizli (HIDDEN) oyuncular hakkında tahmin yürütmeyiz: istemci açıkça bot demedikçe "bot" sayılmaz."""
    if p.get("isHumanoid") is True:
        return True
    hidden = (p.get("nameVisibilityType") or "VISIBLE").upper() == "HIDDEN"
    return not hidden and not p.get("summonerId") and not p.get("gameName")


# Rün sayfası ve büyü seçimi olmayan modlar (Arena: güçlendirmeler, Sıçra sabit; Swarm: PvE).
NO_LOADOUT_MODES = {"CHERRY", "STRAWBERRY"}
_mode_features = {"key": None, "value": None}


def mode_features(session):
    """Bu şampiyon seçiminde yasak, rün ve sihirdar büyüsü var mı?

    - Yasak: istemcinin eylem listesinde yasak eylemi varsa (kör seçim, ARAM, özel oyun… yok).
      `bans.numBans` her modda 0 geldiği için güvenilmez.
    - Rün ve büyü: NO_LOADOUT_MODES'ta yok; büyü ayrıca moda uygun büyü yoksa yok.
    Mod bilgisi oturum başına bir kez okunur."""
    has_bans = any(a.get("type") == "ban" for group in session.get("actions", []) for a in group)
    key = (session.get("gameId"), session.get("queueId"))
    if _mode_features["key"] != key:
        mode, _ = current_map()
        loadout = mode.upper() not in NO_LOADOUT_MODES
        _mode_features.update(key=key, value={
            "hasRunes": loadout,
            "hasSpells": loadout and bool(spells_for_mode(mode)),
        })
    return {"hasBans": has_bans, **_mode_features["value"]}

def bench_state(session):
    """ARAM bankı: kimsenin seçmediği, takas edilebilecek şampiyonlar.

    Kayıtlı ARAM oturumlarında (kuyruk 450) `benchEnabled: true` ve
    `benchChampions: [{"championId", "isPriority"}]` geliyor. Bank kapalıysa None."""
    if not session.get("benchEnabled"):
        return None
    out = []
    for b in session.get("benchChampions") or []:
        cid = (b or {}).get("championId") or 0
        if isinstance(cid, int) and cid > 0:
            out.append({"championId": cid, "isPriority": bool(b.get("isPriority"))})
    return out


def rerolls_remaining(session):
    """Kalan yeniden zar atma hakkı; istemci zar atmaya izin vermiyorsa 0."""
    if not session.get("allowRerolling"):
        return 0
    n = session.get("rerollsRemaining") or 0
    return n if isinstance(n, int) and n > 0 else 0


def aram_subset(session, my_action):
    """Yeni ARAM: seçim başında oyuncuya sunulan 2–3 şampiyon.

    Oturumda `allowSubsetChampionPicks: true` ve seçim eylemimiz sürüyorsa, sunulan şampiyonlar
    `GET /lol-lobby-team-builder/champ-select/v1/subset-champion-list` ile okunur (istemcide
    `inventoryDraft.subsetChampionIds`). Seçim bitince veya liste boşsa None."""
    if not session.get("allowSubsetChampionPicks"):
        return None
    if not my_action or my_action.get("type") != "pick" or my_action.get("intent"):
        return None
    ids = lcu.get("/lol-lobby-team-builder/champ-select/v1/subset-champion-list") or []
    ids = [i for i in ids if isinstance(i, int) and i > 0] if isinstance(ids, list) else []
    return ids or None


def bench_swap(champion_id):
    """Kendi şampiyonunu banktaki bir şampiyonla değiştirir (ARAM).

    Sadece bank açıkken ve şampiyon şu an bankta duruyorsa istemciye gönderilir."""
    s = lcu.get("/lol-champ-select/v1/session")
    bench = bench_state(s) if s else None
    if bench is None or champion_id not in {b["championId"] for b in bench}:
        return 409, err("BENCH_CHAMPION_UNAVAILABLE", "Bu şampiyon bankta değil", championId=champion_id)
    return lcu.request("POST", f"/lol-champ-select/v1/session/bench/swap/{champion_id}")


def reroll():
    """Şampiyonu yeniden zar at (ARAM); sadece istemci izin veriyorsa ve hak kaldıysa."""
    s = lcu.get("/lol-champ-select/v1/session")
    if not s or rerolls_remaining(s) <= 0:
        return 409, err("REROLL_NOT_ALLOWED", "Yeniden zar atma hakkın yok")
    return lcu.request("POST", "/lol-champ-select/v1/session/my-selection/reroll")


def _normalized_session(s):
    """Oturumun liste/sözlük alanları istemciden null (ya da bozuk) gelebilir; boş değerle değiştir."""
    def players(v):
        return [p for p in v if isinstance(p, dict)] if isinstance(v, list) else []
    return {**s,
            "timer": s.get("timer") if isinstance(s.get("timer"), dict) else {},
            "actions": [[a for a in g if isinstance(a, dict)] for g in s.get("actions") or [] if isinstance(g, list)],
            "myTeam": players(s.get("myTeam")), "theirTeam": players(s.get("theirTeam"))}


def champ_select_state():
    s = lcu.get("/lol-champ-select/v1/session")
    if not s:
        return None
    s = _normalized_session(s)
    me = s.get("localPlayerCellId")
    timer = s["timer"]
    planning = timer.get("phase") == "PLANNING"

    my_action = None
    my_next_pick = None  # gösterme aşamasında kullanılacak seçim eylemimiz
    bans = []
    acting = {}  # şu an sırası olan oyuncular: cellId -> "pick"/"ban"
    current_type = None  # şu an süren eylemin türü: "ban" / "pick" (planlamada yok)
    for group in s.get("actions", []):
        for a in group:
            # Boş yasak (-1) bir şampiyon değil, listeye alma.
            if a.get("type") == "ban" and a.get("completed") and (a.get("championId") or 0) > 0:
                bans.append(a["championId"])
            if a.get("isInProgress") and not a.get("completed") and not planning:
                acting[a.get("actorCellId")] = a.get("type")
                if current_type is None and a.get("type") in ("ban", "pick"):
                    current_type = a.get("type")
            if a.get("actorCellId") != me or a.get("completed"):
                continue
            if a.get("type") == "pick" and my_next_pick is None:
                my_next_pick = a
            if a.get("isInProgress") and not planning:
                my_action = {
                    "id": a.get("id"),
                    "type": a.get("type"),
                    "championId": a.get("championId") or 0,
                    "intent": False,
                }

    mine_p = next((p for p in s.get("myTeam", []) if p.get("cellId") == me), {})
    # Seçim sırası gelince, gösterme aşamasında gösterdiğimiz şampiyon hazır seçili gelsin.
    if my_action and my_action["type"] == "pick" and not my_action["championId"]:
        my_action["championId"] = mine_p.get("championPickIntent") or 0

    # Gösterme (planlama) aşaması: henüz sıra kimsede değil ama kendi seçim
    # eylemimize şampiyon yazarak takıma "bunu oynayacağım" diyebiliriz.
    if planning and my_next_pick:
        my_action = {
            "id": my_next_pick.get("id"),
            "type": "pick",
            "championId": my_next_pick.get("championId") or mine_p.get("championPickIntent") or 0,
            "intent": True,
        }

    # Takas/değişim istekleri: her takım arkadaşı için {tür: {id, state}}
    swaps = {}
    for field, kind in SWAP_FIELDS.items():
        for x in s.get(field) or []:
            swaps.setdefault(x.get("cellId"), {})[kind] = {"id": x.get("id"), "state": x.get("state")}

    def player(p):
        locked = p.get("championId") or 0
        return {
            "cellId": p.get("cellId"),
            "swaps": {} if p.get("cellId") == me else swaps.get(p.get("cellId"), {}),
            "championId": locked or p.get("championPickIntent") or 0,
            "locked": bool(locked),           # kilitledi mi, yoksa sadece üzerine mi geldi
            "acting": acting.get(p.get("cellId")),  # şu an sırası onda mı
            "position": (p.get("assignedPosition") or "").upper(),
            "isMe": p.get("cellId") == me,
            "name": visible_name(p),
            "bot": is_bot(p),
            "spells": [p.get("spell1Id") or 0, p.get("spell2Id") or 0],
        }

    def enemy(p):
        locked = p.get("championId") or 0
        return {
            # Riot rakibin gösterdiği şampiyonu normalde göndermez; gönderirse gösteririz.
            "championId": locked or p.get("championPickIntent") or 0,
            "locked": bool(locked),
            "acting": acting.get(p.get("cellId")),
            "position": (p.get("assignedPosition") or "").upper(),
            # Ad sadece istemci gösteriyorsa (gizli adlar gizli kalır); yoksa uygulama "Bot" / "Rakip N" yazar.
            "name": visible_name(p),
            "bot": is_bot(p),
        }

    mine = next((p for p in s.get("myTeam", []) if p.get("cellId") == me), {})
    allowed = None
    source = None
    if my_action:
        kind = "pickable" if my_action["type"] == "pick" else "bannable"
        # İstemci yasak başında sadece [-1] ("yasak yok") gönderebiliyor; geçersizleri at.
        allowed = [i for i in (lcu.get(f"/lol-champ-select/v1/{kind}-champion-ids") or []) if isinstance(i, int) and i > 0]
        source = "client"
        if not allowed:
            taken = set(bans) | {p.get("championId") for p in s.get("myTeam", []) + s.get("theirTeam", []) if p.get("championId")}
            allowed = fallback_allowed(my_action["type"], taken)
            source = "fallback"

    subset = aram_subset(s, my_action)
    record_snapshot(s, {"myAction": my_action, "allowedCount": len(allowed or []), "allowedSource": source,
                        "subset": subset})

    # Yasakları takımlara ayırıp sakla: oyun başlayınca analizde gösterilecek.
    my_cells = {p.get("cellId") for p in s.get("myTeam", [])}
    mine_b, theirs_b = [], []
    for group in s.get("actions", []):
        for a in group:
            if a.get("type") == "ban" and a.get("completed") and (a.get("championId") or 0) > 0:
                (mine_b if a.get("actorCellId") in my_cells else theirs_b).append(a["championId"])
    _last_bans.update(mine=mine_b, theirs=theirs_b, time=time.time())
    qid = s.get("queueId")
    qname, qcode, qparams = queue_label(qid) if qid and qid > 0 else ("", None, None)

    return {
        "myAction": my_action,
        "allowed": allowed,
        "myTeam": [player(p) for p in s.get("myTeam", [])],
        "theirTeam": [enemy(p) for p in s.get("theirTeam", [])],
        "bans": bans,
        "myChampionId": mine.get("championId") or mine.get("championPickIntent") or 0,
        "myPosition": (mine.get("assignedPosition") or "").upper(),
        "spells": [mine.get("spell1Id") or 0, mine.get("spell2Id") or 0],
        "skinId": mine.get("selectedSkinId") or 0,
        # Kostüm, şampiyon kilitlendikten sonra seçilebilir
        "skinSelectable": bool(s.get("allowSkinSelection", True)) and bool(mine.get("championId")),
        "timerPhase": timer.get("phase", ""),
        # Şu an süren eylemlerin türü ("ban" / "pick"); planlama ve son hazırlıkta None.
        "currentActionType": current_type,
        # İstemci "Çık" düğmesini gösteriyor mu (özel oyunlarda evet, eşleşmeli maçlarda hayır)
        "canQuit": bool(s.get("showQuitButton")),
        "timeLeft": time_left(timer),
        # Aşamanın toplam süresi (telefondaki azalan çizgi için)
        "timeTotal": time_total(timer),
        # Takım 1 = mavi (sol alttan başlar), 2 = kırmızı (sağ üstten başlar)
        "side": "red" if mine.get("team") == 2 else "blue",
        **mode_features(s),
        "queueName": qname,
        "queueNameCode": qcode,              # ad sunucuda üretildiyse dolu (ör. custom_draft), yoksa None
        "queueNameParams": qparams,
        "bansMine": [cid for cid in _last_bans["mine"]],
        "bansTheirs": [cid for cid in _last_bans["theirs"]],
        # ARAM: kimsenin seçmediği şampiyonlar ("Kullanılabilir şampiyonlar"); bank yoksa None
        "bench": bench_state(s),
        # ARAM: seçim başında sunulan 2–3 şampiyon (seçim sürerken); yoksa None
        "subset": subset,
        # Kalan yeniden zar atma hakkı (istemci izin vermiyorsa 0)
        "rerollsRemaining": rerolls_remaining(s),
    }


_loading_since = None  # yükleme ekranının başladığı an (oyun fazına girişte)
_game_loaded = False   # bu maçta oyunun başladığı bir kez görüldü: olay listesi artık istenmez
LIVE_API = "https://127.0.0.1:2999/liveclientdata"


def _live_json(path):
    with urllib.request.urlopen(f"{LIVE_API}/{path}", context=lcu.ctx, timeout=1) as r:
        return json.load(r)


def reset_loading_timer():
    """Oyun fazından çıkınca bir sonraki yükleme ekranı için sayacı sıfırla."""
    global _loading_since, _game_loaded
    _loading_since = None
    _game_loaded = False


def game_started(events, game_time):
    """Oyun gerçekten başladı mı? Oyun içi veri servisi (2999) yükleme ekranında da cevap verir;
    asıl işaret, yükleme bitince gelen "GameStart" olayıdır. Olay listesi okunamazsa oyun süresine bakılır."""
    if any(isinstance(e, dict) and e.get("EventName") == "GameStart" for e in events or []):
        return True
    return game_time >= 2


def current_game_mode():
    """Oynanan/kurulan oyunun modu (ör. "CLASSIC", "TFT"); bilinmiyorsa ""."""
    gs = lcu.get("/lol-gameflow/v1/session") or {}
    q = (gs.get("gameData") or {}).get("queue") or {}
    return str(q.get("gameMode") or (gs.get("map") or {}).get("gameMode") or "")


def game_status():
    """Yükleme ekranı mı, oyun mu?

    Not: yükleme yüzdesi hiçbir yerel kaynaktan alınamıyor (Riot paylaşmıyor); bunun yerine
    yükleme ekranında geçen süre (`loadingSeconds`) gönderilir."""
    global _loading_since, _game_loaded
    now = time.time()
    if _loading_since is None:
        _loading_since = now
    game_time, events = 0.0, None
    try:
        game_time = float(_live_json("gamestats").get("gameTime") or 0)
        # Olay listesi maçın başından beri her şeyi taşır ve büyür; yalnız "oyun başladı mı" için gerekir.
        # Başladığı bir kez görüldükten sonra maç bitene kadar yeniden istenmez.
        if not _game_loaded:
            events = (_live_json("eventdata") or {}).get("Events") or []
            events = events if isinstance(events, list) else []
    except (OSError, ValueError, AttributeError, http.client.HTTPException):
        pass
    if _game_loaded and game_time <= 0:
        # Oyun servisi artık cevap vermiyor (maç bitiyor): eskiden de bu durumda "yükleniyor" dönerdi.
        return {"loaded": False, "loadingSeconds": int(now - _loading_since)}
    if _game_loaded or game_started(events, game_time):
        _game_loaded = True
        return {"loaded": True, "gameTime": int(game_time)}
    return {"loaded": False, "loadingSeconds": int(now - _loading_since)}


# Bu masaüstünün çalışabildiği en eski telefon uygulaması. Daha eskisi bağlanınca uygulama (bu alanı bilen
# sürümlerde) "Güncelleme gerekli" ekranını gösterir. Eski uygulamaları bozan bir sürüm çıkarken ELLE yükseltilir
# (ör. "1.7.0"); bozmayan sürümlerde dokunulmaz. 1.6.0 = App Store'daki ilk "League Remote" sürümü: kimse kilitlenmez.
MIN_APP_VERSION = "1.6.0"


def server_version():
    """Kumanda sürümü (masaüstü uygulamasıyla aynı numara); Profil > Uygulama > Sürüm'de gösterilir."""
    try:
        from kumanda_desktop import __version__  # yalnızca standart kütüphane içe aktarır
        return __version__
    except Exception:
        return ""


def client_locale():
    """İstemcinin dili (ör. "tr_TR"). Bir kez alınıp saklanır."""
    with _cache_lock:
        if not _cache.get("locale"):
            _cache["locale"] = (lcu.get("/riotclient/region-locale") or {}).get("locale") or None
        return _cache["locale"]


BOT_DIFFICULTIES = ("RSINTRO", "RSBEGINNER", "RSINTERMEDIATE")


def available_bots():
    """Özel oyunda eklenebilecek bot şampiyonları ve zorlukları."""
    return [{"id": b["id"], "difficulties": b.get("botDifficulties") or []}
            for b in lcu.get("/lol-lobby/v2/lobby/custom/available-bots") or [] if b.get("active")]


BOT_LANES = ["TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY"]


def _default_bot_position(team, taken):
    """Rol verilmemiş bot için takımdaki ilk boş rol; hepsi doluysa Orta.
    İstemci boş rolü kabul etmiyor (400 BAD_JSON_FORMAT)."""
    return next((lane for lane in BOT_LANES if lane not in taken), "MIDDLE")


def _team_bot_positions(team, exclude_uuid=""):
    """Özel oyunda o takımdaki botların rolleri."""
    gc = (lcu.get("/lol-lobby/v2/lobby") or {}).get("gameConfig") or {}
    return {(m.get("botPosition") or "").upper() for m in gc.get(f"customTeam{team}") or []
            if m.get("isBot") and m.get("botUuid") != exclude_uuid}


def _bot_params(a):
    diff = a.get("difficulty") or "RSINTERMEDIATE"
    team = str(a.get("team") or "100")
    if diff not in BOT_DIFFICULTIES or team not in ("100", "200"):
        raise ValueError("geçersiz bot ayarı")
    position = str(a.get("position") or "").upper()
    if position not in BOT_LANES:
        position = _default_bot_position(team, _team_bot_positions(team, a.get("botUuid") or ""))
    # İstemcinin LolLobbyLobbyBotParams biçimi; rol boş olamaz
    return {"championId": int(a["championId"]), "botDifficulty": diff, "teamId": team,
            "position": position, "botUuid": a.get("botUuid") or ""}


def bot_add(a):
    return lcu.request("POST", "/lol-lobby/v1/lobby/custom/bots", _bot_params(a))


def _required_id(a, key):
    """Zorunlu kimlik alanı (metin veya sayı) → metin. Eksik, boş ya da başka türdeyse ValueError (400)."""
    v = a[key]
    if isinstance(v, bool) or not isinstance(v, (str, int)) or str(v) == "":
        raise ValueError(f"geçersiz {key}")
    return str(v)


def bot_remove(a):
    uuid, team = quote(_required_id(a, "botUuid"), safe=""), str(a.get("team") or "100")
    if team not in ("100", "200"):
        raise ValueError("geçersiz takım")
    name = quote(str(a.get("internalName") or ""), safe="")
    # Botlarda summonerInternalName boş geliyor; istemcinin kabul ettiği yolu sırayla dene
    status, data = 404, None
    for n in dict.fromkeys([name, "bot", uuid]):
        status, data = lcu.request("DELETE", f"/lol-lobby/v1/lobby/custom/bots/{n}/{uuid}/{team}")
        if 200 <= status < 300:
            break
    return status, data


def bot_update(a):
    """Zorluk/şampiyon değiştir: önce istemcinin güncelleme adresi, olmazsa çıkar + yeniden ekle."""
    uuid = quote(_required_id(a, "botUuid"), safe="")
    name = quote(str(a.get("internalName") or ""), safe="")
    params = _bot_params(a)
    for n in dict.fromkeys([name, "bot", uuid]):
        status, data = lcu.request("POST", f"/lol-lobby/v1/lobby/custom/bots/{n}/{uuid}", params)
        if 200 <= status < 300:
            return status, data
    status, data = bot_remove(a)
    if not 200 <= status < 300:
        return status, data
    return bot_add({**a, "botUuid": ""})


def not_ready_restriction(lb, phase):
    """Lobiye henüz dönmemiş oyuncular (ör. maç sonu ekranında kalan arkadaş).

    İstemci onları `ready: false` gösterir ama kısıtlama listesine koymaz; sıraya girmek o zaman
    INVALID_PLAYER hatası verir. Bunu sahte bir kısıtlama olarak bildiriyoruz ki düğme kapansın.
    Yalnız Lobby aşamasında ve kendimiz hazırken (sırada herkes `ready: false` görünür).
    """
    if phase != "Lobby" or not (lb.get("localMember") or {}).get("ready"):
        return []
    waiting = [m.get("puuid") or "" for m in lb.get("members") or [] if not m.get("isBot") and not m.get("ready")]
    return [{"code": "PlayersNotReady", "puuids": waiting, "args": {}}] if waiting else []


# İstemcinin leaver-buster uyarıları: bilgisayarda bir pencerede onaylanmaları gerekir (bazıları "kabul ediyorum"
# yazdırır). Telefondan onaylatmıyoruz; yalnız "bilgisayarda bekleyen bir uyarı var" diye gösteriyoruz.
LEAVER_WARNINGS = ("TaintedWarning", "PunishmentIncurred", "PunishedGamesRemaining", "PreLockoutWarning",
                   "OnLockoutWarning", "RankedRestrictedGames")


def penalty_state(members=None):
    """Sıra cezaları: sıra yasağı (dodge/leaver), düşük öncelikli sıra, dereceli kısıtlaması, bekleyen uyarılar,
    hesap yasağı. Hiçbiri yoksa None.

    Kaynaklar: /lol-lobby/v2/lobby/matchmaking/search-state (errors + lowPriorityData; sıraya girmeye çalışınca dolar),
    /lol-leaver-buster/v1/notifications, /lol-leaver-buster/v1/ranked-restriction, /lol-player-behavior/v1/ban.
    """
    out = {}
    me = lcu.get("/lol-summoner/v1/current-summoner") or {}
    my_sid = me.get("summonerId")
    names = {m.get("summonerId"): m.get("name") for m in members or [] if m.get("summonerId")}

    def who(sid):
        return {"mine": bool(sid) and sid == my_sid, "name": "" if sid == my_sid else (names.get(sid) or "")}

    ss = lcu.get("/lol-lobby/v2/lobby/matchmaking/search-state") or {}
    errors = [e for e in ss.get("errors") or [] if (e.get("penaltyTimeRemaining") or 0) > 0]
    if errors:
        e = max(errors, key=lambda e: e.get("penaltyTimeRemaining") or 0)
        out["queueLockout"] = {"seconds": int(round(e["penaltyTimeRemaining"])), "reason": e.get("errorType") or "",
                               **who(e.get("penalizedSummonerId"))}
    lp = ss.get("lowPriorityData") or {}
    if (lp.get("penaltyTimeRemaining") or 0) > 0:
        ids = lp.get("penalizedSummonerIds") or []
        out["lowPriority"] = {"seconds": int(round(lp["penaltyTimeRemaining"])),
                              "total": int(round(lp.get("penaltyTime") or 0)), "reason": lp.get("reason") or "",
                              "mine": my_sid in ids, "names": [names[i] for i in ids if i in names and i != my_sid]}
    rr = lcu.get("/lol-leaver-buster/v1/ranked-restriction") or {}
    if (rr.get("punishedGamesRemaining") or 0) > 0:
        out["rankedRestriction"] = {"games": int(rr["punishedGamesRemaining"])}
    notes = [n for n in lcu.get("/lol-leaver-buster/v1/notifications") or [] if n.get("type") in LEAVER_WARNINGS]
    if notes:
        out["warnings"] = [{"type": n.get("type"), "games": n.get("punishedGamesRemaining") or 0} for n in notes]
    ban = lcu.get("/lol-player-behavior/v1/ban") or {}
    if ban.get("isPermaBan") or (ban.get("timeUntilBanExpires") or 0) > 0:
        out["ban"] = {"permanent": bool(ban.get("isPermaBan")),
                      "seconds": int((ban.get("timeUntilBanExpires") or 0) / 1000), "reason": ban.get("reason") or ""}
    return out or None


def lobby_members(lb, gc, is_custom):
    """Lobi üyeleri: ad, profil simgesi, roller. Özel oyunlarda iki takım (100/200), botlar dahil."""
    me = (lb.get("localMember") or {}).get("puuid")
    if is_custom and (gc.get("customTeam100") or gc.get("customTeam200")):
        src = [(m, 100) for m in gc.get("customTeam100") or []] + [(m, 200) for m in gc.get("customTeam200") or []]
    else:
        src = [(m, None) for m in lb.get("members") or []]
    out = []
    for m, team in src:
        bot = bool(m.get("isBot"))
        champ = m.get("botChampionId") or 0
        out.append({
            "name": (champ_name_of(champ) if champ else "Bot") if bot else member_name(m),
            "icon": m.get("summonerIconId") or 0,
            "bot": bot,
            "champion": champ,
            "team": team,
            "puuid": m.get("puuid") or "",
            "summonerId": m.get("summonerId") or 0,
            "botUuid": m.get("botUuid") or m.get("botId") or "",
            "internalName": m.get("summonerInternalName") or "",
            "difficulty": m.get("botDifficulty") if bot else "",
            "botPosition": m.get("botPosition") or "",
            "isMe": bool(me) and m.get("puuid") == me,
            "isLeader": bool(m.get("isLeader")),
            # Lobiye davet edebilir mi (lider bunu açıp kapatabilir: member_invite)
            "canInvite": bool(m.get("isLeader") or m.get("allowedInviteOthers")),
            "pos1": m.get("firstPositionPreference") or "",
            "pos2": m.get("secondPositionPreference") or "",
        })
    return out


def build_state():
    try:
        phase = difflog.note_phase(lcu.get("/lol-gameflow/v1/gameflow-phase"))
    except LCUOffline:
        difflog.note_phase(None)
        st = {"connected": False}
        # Telefondan League başlatıldıysa: Riot Client açılıyor / oturum bekleniyor / League açılıyor.
        stage = LAUNCHER.stage()
        if stage:
            st["launch"] = {"stage": stage}
        return st

    LAUNCHER.reset_stage()
    st = {"connected": True, "phase": phase or "None",
          "locale": client_locale(),
          "autopilot": {"enabled": _auto.get("enabled"), "last": _auto_events[0] if _auto_events else None,
                        "firstPicks": autopilot.first_picks(_auto)}}

    me = lcu.get("/lol-summoner/v1/current-summoner") or {}
    st["summoner"] = {
        "name": me.get("gameName") or me.get("displayName") or "",
        "tag": me.get("tagLine") or "",
        "icon": me.get("profileIconId") or 0,
    }
    try:
        st["social"] = social_summary()
    except LCUOffline:
        raise
    except Exception:
        st["social"] = {"unread": 0, "invites": []}

    if phase in ("Lobby", "Matchmaking", "ReadyCheck"):
        lb = lcu.get("/lol-lobby/v2/lobby")
        if lb:
            gc = lb.get("gameConfig") or {}
            lm = lb.get("localMember") or {}
            is_custom = bool(gc.get("isCustom"))
            if is_custom:
                (qname, qcode), qparams = custom_label(gc), None
            else:
                qname, qcode, qparams = queue_label(gc.get("queueId"))
            st["lobby"] = {
                "queueId": gc.get("queueId"),
                "queueName": qname,
                "queueNameCode": qcode,      # ad sunucuda üretildiyse dolu (ör. custom_sr), yoksa None
                "queueNameParams": qparams,
                "isCustom": is_custom,
                # Özel oyunda seçim türü ve değiştirilebilecek türler (lider değiştirebilir)
                "pickType": custom_pick_type(gc) if is_custom else None,
                "tft": is_tft_mode(gc.get("gameMode")),  # TFT: rol seçimi ve şampiyon seçimi yok, lobi 8 kişi
                "pickTypes": CUSTOM_PRESETS[custom_preset_of(gc)]["pickTypes"] if custom_preset_of(gc) else [],
                "showPositions": bool(gc.get("showPositionSelector")),  # istemci özel oyunda da açabiliyor
                # Swiftplay: rol tercihi yerine iki slot (rol + şampiyon); seçilebilir şampiyonlar da gelir
                "quickPlay": bool(gc.get("showQuickPlaySlotSelection")),
                "pos1": lm.get("firstPositionPreference") or "",
                "pos2": lm.get("secondPositionPreference") or "",
                "isLeader": True if lm.get("isLeader") is None else bool(lm.get("isLeader")),
                # Bu sunucu üye komutlarını (member_kick / member_promote / member_invite) biliyor
                "memberActions": True,
                # Özel oyunda diğer takıma geçme komutunu (custom_switch_team) biliyor
                "switchTeam": True,
                "maxSize": gc.get("maxLobbySize") or 5,
                "chatId": lb.get("multiUserChatId") or "",  # lobi sohbet odasının kimliği
                # Sıraya girmeye engel durumlar (ör. aynı birincil rol). canStartActivity bunlarda bile True kalabiliyor.
                "restrictions": [{"code": r.get("restrictionCode") or "", "puuids": r.get("puuids") or [],
                                  "args": r.get("restrictionArgs") or {}} for r in lb.get("restrictions") or []]
                                + not_ready_restriction(lb, phase),
                # İstemci rolleri burada büyük harfle veriyor (MIDDLE); boşsa seçilmemiş
                "members": lobby_members(lb, gc, is_custom),
                "maxTeam": gc.get("maxTeamSize") or 5,
            }
            if st["lobby"]["quickPlay"]:
                st["lobby"]["slots"] = [{**{k: v for k, v in sl.items() if k != "perks"}, **quickplay_rune(sl["perks"])}
                                        for sl in quickplay_slots(lm.get("playerSlots") or lcu.get(QP_SLOTS_PATH))]
                st["lobby"]["slotChampions"] = quickplay_champions()
                # Öncelikli (az bulunan) roller: Swiftplay'de seçimlerden biri bunlardan olmalı
                # (QPPlayerScarcePositionCoverageRestriction).
                st["lobby"]["scarcePositions"] = [p for p in lb.get("scarcePositions") or [] if p in QP_ROLES]

    if phase == "Matchmaking":
        sr = lcu.get("/lol-matchmaking/v1/search") or {}
        st["search"] = {
            "timeInQueue": int(sr.get("timeInQueue") or 0),
            "estimate": int(sr.get("estimatedQueueTime") or 0),
        }

    if phase in ("None", "Lobby", "Matchmaking"):
        pen = penalty_state((st.get("lobby") or {}).get("members"))
        if pen:
            st["penalty"] = pen

    if phase == "ReadyCheck":
        rc = lcu.get("/lol-matchmaking/v1/ready-check") or {}
        st["readyCheck"] = {
            "response": rc.get("playerResponse") or "None",
            "timer": int(rc.get("timer") or 0),
        }

    if phase == "ChampSelect":
        st["champSelect"] = champ_select_state()

    if phase in ("GameStart", "InProgress", "Reconnect"):
        st["game"] = game_status()
        st["game"]["tft"] = is_tft_mode(current_game_mode())
    else:
        reset_loading_timer()

    return st


# ---------------------------------------------------------------------------
# Telefondan gelen komutlar
# ---------------------------------------------------------------------------
POSITIONS = {"TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY", "FILL", "UNSELECTED"}

# Swiftplay (hızlı oyun) lobisi: rol tercihi yerine iki "slot" seçilir; her slot bir rol + o rolde
# oynanacak şampiyon. İstemci her slota kendi önerdiği rünleri ve büyüleri koyar; biz de aynısını yaparız.
QP_SLOTS_PATH = "/lol-lobby/v1/lobby/members/localMember/player-slots"
QP_ROLES = ("TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY")
QP_SPELLS = {"TOP": (12, 4), "JUNGLE": (11, 4), "MIDDLE": (14, 4), "BOTTOM": (7, 4), "UTILITY": (14, 4)}
QP_SLOT_COUNT = 2


def _int(v):
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def quickplay_slots(raw):
    """İstemcinin slot listesi → [{position, championId, skinId, spell1, spell2}] (her zaman 2 slot)."""
    out = []
    for sl in (raw if isinstance(raw, list) else [])[:QP_SLOT_COUNT]:
        sl = sl if isinstance(sl, dict) else {}
        pos = str(sl.get("positionPreference") or "").upper()
        out.append({"position": pos if pos in QP_ROLES else "", "championId": max(0, _int(sl.get("championId"))),
                    "skinId": max(0, _int(sl.get("skinId"))), "spell1": max(0, _int(sl.get("spell1"))),
                    "spell2": max(0, _int(sl.get("spell2"))), "perks": str(sl.get("perks") or "")})
    while len(out) < QP_SLOT_COUNT:
        out.append({"position": "", "championId": 0, "skinId": 0, "spell1": 0, "spell2": 0, "perks": ""})
    return out


def quickplay_rune(perks):
    """Slotun rünleri (istemcinin metin biçimi) → kartta gösterilecek ana rün ve ikincil ağaç simgeleri."""
    try:
        p = json.loads(perks) if perks else {}
    except ValueError:
        p = {}
    p = p if isinstance(p, dict) else {}
    ids = p.get("perkIds") if isinstance(p.get("perkIds"), list) else []
    info = perk_info() if ids or p.get("perkSubStyle") else {}
    key, sub = (ids[0] if ids else 0), p.get("perkSubStyle") or 0
    return {"keystone": (info.get(key) or {}).get("name", ""), "keystoneIcon": (info.get(key) or {}).get("icon", ""),
            "secondaryIcon": (info.get(sub) or {}).get("icon", "")}


_qp_owned = {"at": 0.0, "ids": []}


def quickplay_champions():
    """Swiftplay'de seçilebilecek şampiyonlar: sahip olunanlar, ücretsiz rotasyon ve kiralıklar (30 sn önbellek)."""
    now = time.time()
    if now - _qp_owned["at"] > 30 or not _qp_owned["ids"]:
        ids = []
        for c in lcu.get("/lol-champions/v1/owned-champions-minimal") or []:
            own = c.get("ownership") or {}
            if (own.get("owned") or c.get("freeToPlay") or (own.get("rental") or {}).get("rented")) and _int(c.get("id")) > 0:
                ids.append(_int(c.get("id")))
        _qp_owned.update(at=now, ids=sorted(set(ids)))
    return list(_qp_owned["ids"])


def _qp_spells(slot, pos):
    """Rol değişince büyüler: boşsa rolün varsayılanı; ormana Çarp eklenir, ormandan çıkınca Çarp atılır."""
    s1, s2 = slot["spell1"], slot["spell2"]
    if not s1 or not s2 or s1 == s2:
        return QP_SPELLS[pos]
    has_smite = autopilot.SMITE in (s1, s2)
    if pos == "JUNGLE" and not has_smite:
        return QP_SPELLS["JUNGLE"]
    if pos != "JUNGLE" and has_smite:
        return QP_SPELLS[pos]
    return s1, s2


def _qp_perks(cid, pos):
    """İstemcinin bu şampiyon + rol için önerdiği rünler (istemcinin kendi slot biçiminde, metin)."""
    if not cid or not pos:
        return ""
    perks = lcu.get(f"/lol-perks/v1/quick-play-selections/champion/{cid}/position/{pos}")
    return perks if isinstance(perks, str) else ""


def set_quickplay_slot(a):
    """Swiftplay slotu değiştir: `index` (0/1), `position`, `championId`, `runes` ("recommended", rün sayfası
    kimliği ya da {perkIds, primaryStyleId, subStyleId}) ve/veya `spells` ([büyü1, büyü2]).

    Diğer slotta aynı rol varsa iki slotun rolleri yer değiştirir (istemci de böyle yapar); aynı şampiyon
    iki slotta olamaz. Değişen slota istemcinin önerdiği rünler ve role uygun büyüler konur."""
    index = a["index"]  # eksikse KeyError → 400 BAD_REQUEST
    if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < QP_SLOT_COUNT:
        return 400, err("INVALID_SLOT", "Geçersiz slot")
    pos = a.get("position")
    cid = a.get("championId")
    runes = a.get("runes")
    spells = a.get("spells")
    if pos is None and cid is None and runes is None and spells is None:
        return 400, err("BAD_REQUEST", "Rol, şampiyon, rün ya da büyü gerekli")
    if isinstance(runes, dict):
        ids, ps, ss = runes.get("perkIds"), runes.get("primaryStyleId"), runes.get("subStyleId")
        if not (isinstance(ids, list) and 1 <= len(ids) <= 12 and all(isinstance(x, int) and not isinstance(x, bool) for x in ids)
                and all(isinstance(x, int) and not isinstance(x, bool) and x > 0 for x in (ps, ss))):
            return 400, err("INVALID_RUNES", "Geçersiz rünler")
    elif runes is not None and runes != "recommended" and (isinstance(runes, bool) or not isinstance(runes, int)):
        return 400, err("INVALID_RUNES", "Geçersiz rün sayfası")
    if spells is not None and not (isinstance(spells, list) and len(spells) == 2
                                   and all(isinstance(x, int) and not isinstance(x, bool) and x > 0 for x in spells)
                                   and spells[0] != spells[1]):
        return 400, err("INVALID_SPELLS", "Geçersiz büyüler")
    if pos is not None and pos not in QP_ROLES:
        return 400, err("INVALID_POSITION", "Geçersiz rol")
    if cid is not None and (isinstance(cid, bool) or not isinstance(cid, int) or cid <= 0):
        return 400, err("INVALID_CHAMPION", "Geçersiz şampiyon")
    slots = quickplay_slots(lcu.get(QP_SLOTS_PATH))
    me, other = slots[index], slots[1 - index]
    changed = set()
    if pos is not None and pos != me["position"]:
        if other["position"] == pos:
            other["position"] = me["position"]
            changed.add(1 - index)
        me["position"] = pos
        changed.add(index)
    if cid is not None and cid != me["championId"]:
        if cid == other["championId"]:
            return 400, err("SLOT_CHAMPION_TAKEN", "Bu şampiyon diğer slotta seçili")
        if cid not in quickplay_champions():
            return 400, err("CHAMPION_NOT_OWNED", "Bu şampiyon sende yok")
        me["championId"], me["skinId"] = cid, cid * 1000
        changed.add(index)
    for i in changed:
        sl = slots[i]
        if sl["position"]:
            sl["spell1"], sl["spell2"] = _qp_spells(sl, sl["position"])
        sl["perks"] = _qp_perks(sl["championId"], sl["position"])
    # Oyuncunun kendi seçtiği rün sayfası / büyüler (şampiyon ve rol değişikliğinden sonra uygulanır)
    if runes == "recommended":
        me["perks"] = _qp_perks(me["championId"], me["position"])
    elif isinstance(runes, dict):  # önerilen sayfalardan biri ya da düzenlenmiş rünler
        me["perks"] = json.dumps({"perkIds": runes["perkIds"], "perkStyle": runes["primaryStyleId"],
                                  "perkSubStyle": runes["subStyleId"]}, separators=(",", ":"))
    elif runes is not None:
        page = next((p for p in lcu.get("/lol-perks/v1/pages") or [] if p.get("id") == runes), None)
        if not page or not page.get("selectedPerkIds"):
            return 404, err("RUNE_PAGE_NOT_FOUND", "Rün sayfası bulunamadı")
        me["perks"] = json.dumps({"perkIds": page["selectedPerkIds"], "perkStyle": page.get("primaryStyleId"),
                                  "perkSubStyle": page.get("subStyleId")}, separators=(",", ":"))
    if spells is not None:
        me["spell1"], me["spell2"] = spells
    body = [{"championId": sl["championId"], "skinId": sl["skinId"], "positionPreference": sl["position"] or "UNSELECTED",
             "perks": sl["perks"], "spell1": sl["spell1"], "spell2": sl["spell2"]} for sl in slots]
    return lcu.request("PUT", QP_SLOTS_PATH, body)



def quit_champ_select():
    """Özel oyunda şampiyon seçimini iptal eder; herkes lobiye döner.

    Sadece istemci "Çık" düğmesini gösteriyorsa (`showQuitButton`) izin verilir: eşleşmeli maçta
    seçimden çıkmak oyundan kaçmak sayılır, onu yapmıyoruz."""
    s = lcu.get("/lol-champ-select/v1/session")
    if not s or not s.get("showQuitButton"):
        return 409, err("QUIT_NOT_ALLOWED", "Bu şampiyon seçiminden çıkılamaz")
    return lcu.request("POST", "/lol-lobby/v1/lobby/custom/cancel-champ-select")


def create_custom_lobby(p, pick="blind"):
    return lcu.request("POST", "/lol-lobby/v2/lobby", {
        "isCustom": True,
        "queueId": PICK_QUEUES.get(p["key"], {}).get(pick, p["queueId"]),
        "customGameLobby": {
            "lobbyName": f"League Remote {secrets.randbelow(9000) + 1000}",
            "lobbyPassword": secrets.token_urlsafe(6),  # yabancılar katılmasın
            "configuration": {
                "gameMode": p["gameMode"],
                "mapId": p["mapId"],
                "teamSize": p["teamSize"],
                "mutators": {"id": PICK_TYPES.get(pick, PICK_TYPES["blind"])},
                "spectatorPolicy": "NotAllowed",
                "gameMutator": "",
                "gameServerRegion": "",
            },
        },
    })


CUSTOM_START_WAIT = 3.0  # sn: özel oyun başlat dendikten sonra aşamanın Lobby'den çıkması için beklenen süre


def start_custom():
    """Özel oyunu başlatır.

    İstemci isteği 2xx ile kabul edip oyunu başlatmayabiliyor (ör. turnuva seçiminde rakip takım boşken):
    aşama Lobby'de kalır, telefon da "başladı" sanıp bekler. Aşama kısa sürede değişmezse hata döner.
    Aşama okunamıyorsa (istemci yanıt vermiyor) hüküm verilmez, istemcinin yanıtı olduğu gibi iletilir."""
    status, data = lcu.request("POST", "/lol-lobby/v1/lobby/custom/start-champ-select")
    if status >= 400:
        return status, data
    stuck = isinstance(data, dict) and data.get("success") is False
    deadline = time.monotonic() + CUSTOM_START_WAIT
    while not stuck:
        phase = lcu.get("/lol-gameflow/v1/gameflow-phase")
        if phase != "Lobby":
            return status, data  # başladı (ya da aşama okunamadı)
        if time.monotonic() >= deadline:
            stuck = True
            break
        time.sleep(0.25)
    return 409, err("CUSTOM_START_FAILED", "İstemci oyunu başlatmadı. İki takımın da hazır olduğunu kontrol et.")


def change_pick_type(pick):
    """Özel lobinin seçim türünü değiştirir: istemci kurulu lobide değiştirmediği için lobi aynı
    modla yeniden açılır ve botlar geri eklenir. Diğer oyuncular lobiden çıkar (telefon önceden uyarır)."""
    lb = lcu.get("/lol-lobby/v2/lobby") or {}
    gc = lb.get("gameConfig") or {}
    key = custom_preset_of(gc)
    if not key:
        return 409, err("NOT_CUSTOM_LOBBY", "Özel oyun lobisinde değilsin")
    if not (lb.get("localMember") or {}).get("isLeader"):
        return 403, err("NOT_LEADER", "Yalnızca lobi lideri değiştirebilir")
    preset = CUSTOM_PRESETS[key]
    if pick not in preset["pickTypes"]:
        return 400, err("UNKNOWN_PICK_TYPE", "Bu modda bu seçim türü yok")
    old = custom_pick_type(gc) or "blind"
    if pick == old:
        return 200, {"botsMissing": 0}
    bots = [(m, team) for team in ("100", "200") for m in gc.get(f"customTeam{team}") or [] if m.get("isBot")]
    status, data = lcu.request("DELETE", "/lol-lobby/v2/lobby")
    if status >= 400:
        return status, data
    status, data = create_custom_lobby(preset, pick)
    if status >= 400:
        create_custom_lobby(preset, old)  # lobisiz kalma
        return status, data
    missing = 0
    for m, team in bots:
        position = (m.get("botPosition") or "").upper()
        params = {"championId": m.get("botChampionId") or 0, "botDifficulty": m.get("botDifficulty") or "RSINTERMEDIATE",
                  "teamId": team, "position": position if position in BOT_LANES else "MIDDLE", "botUuid": ""}
        if lcu.request("POST", "/lol-lobby/v1/lobby/custom/bots", params)[0] >= 400:
            missing += 1
    return 200, {"botsMissing": missing}


def custom_switch_team():
    """Özel oyunda kendini diğer takıma geçirir (istemci tek yönlü değiştirme yapar: 100 ↔ 200)."""
    lb = lcu.get("/lol-lobby/v2/lobby")
    if not lb:
        return 409, err("NOT_IN_LOBBY", "Lobide değilsin")
    gc = lb.get("gameConfig") or {}
    if not gc.get("isCustom"):
        return 409, err("NOT_CUSTOM_LOBBY", "Özel oyun lobisinde değilsin")
    lm = lb.get("localMember") or {}
    teams = {t: [m for m in gc.get(f"customTeam{t}") or [] if isinstance(m, dict)] for t in (100, 200)}

    def is_me(m):
        return (lm.get("puuid") and m.get("puuid") == lm.get("puuid")) or \
            (lm.get("summonerId") and m.get("summonerId") == lm.get("summonerId"))

    size = gc.get("maxTeamSize") or 5
    mine = next((t for t, ms in teams.items() if any(is_me(m) for m in ms)), None)
    if mine is not None:
        target = 200 if mine == 100 else 100
    else:  # izleyici ya da takımı bilinmiyor: yeri olan ilk takıma geç
        target = next((t for t in (100, 200) if len(teams[t]) < size), 100)
    if len(teams[target]) >= size:
        return 409, err("TEAM_FULL", "Diğer takım dolu", team=target)
    # İstemcinin kendi "Takıma katıl" düğmesi hedef takımı adıyla gönderir: TEAM1 (mavi) / TEAM2 (kırmızı).
    return lcu.request("POST", f"/lol-lobby/v2/lobby/team/TEAM{1 if target == 100 else 2}")


def invite(summoner_id):
    """Lobiye davet. İstemci yetkisiz ya da başarısız daveti 200 ile ve "Error" durumuyla döndürür;
    o yüzden önce yetkiye, sonra yanıttaki davetin durumuna bakılır."""
    lb = lcu.get("/lol-lobby/v2/lobby")
    if isinstance(lb, dict):
        lm = lb.get("localMember") or {}
        if lm and not (lm.get("isLeader") or lm.get("allowedInviteOthers")):
            return 403, err("NO_INVITE_PERMISSION", "Davet etme iznin yok")
    status, data = lcu.request("POST", "/lol-lobby/v2/lobby/invitations", [{"toSummonerId": summoner_id}])
    if status < 400 and isinstance(data, list):
        mine = [i for i in data if isinstance(i, dict) and i.get("toSummonerId") == summoner_id] or data
        if any(isinstance(i, dict) and i.get("state") == "Error" for i in mine):
            return 409, err("INVITE_FAILED", "Davet gönderilemedi")
    return status, data


MEMBER_OPS = {"member_kick": "kick", "member_promote": "promote"}


def lobby_member_action(a):
    """Lider, lobideki başka bir oyuncuyu atar, liderliği ona verir ya da davet yetkisini açar/kapatır."""
    sid = int(a["summonerId"])
    if a["type"] == "member_invite":
        op = {"grant": "grant-invite", "revoke": "revoke-invite"}.get(a.get("op"))
        if not op:
            return 400, err("INVALID_OP", "Geçersiz işlem")
    else:
        op = MEMBER_OPS[a["type"]]
    lb = lcu.get("/lol-lobby/v2/lobby")
    if not lb:
        return 409, err("NOT_IN_LOBBY", "Lobide değilsin")
    lm = lb.get("localMember") or {}
    if not lm.get("isLeader"):
        return 403, err("NOT_LEADER", "Yalnızca lobi lideri yapabilir")
    gc = lb.get("gameConfig") or {}
    others = [m for m in (lb.get("members") or []) + (gc.get("customTeam100") or []) + (gc.get("customTeam200") or [])
              if isinstance(m, dict) and not m.get("isBot") and m.get("summonerId")
              and not (lm.get("puuid") and m.get("puuid") == lm.get("puuid"))]
    if sid <= 0 or sid == lm.get("summonerId") or not any(m.get("summonerId") == sid for m in others):
        return 404, err("MEMBER_NOT_FOUND", "Bu oyuncu lobide değil")
    return lcu.request("POST", f"/lol-lobby/v2/lobby/members/{sid}/{op}")


def do_action(a):
    t = a.get("type")
    if t == "create_lobby":
        return lcu.request("POST", "/lol-lobby/v2/lobby", {"queueId": int(a["queueId"])})
    if t == "create_custom":
        p = CUSTOM_PRESETS.get(a.get("preset"))
        if not p:
            return 400, err("UNKNOWN_CUSTOM_MODE", "Bilinmeyen özel mod")
        pick = a.get("pickType") or "blind"
        if pick != "blind" and pick not in p["pickTypes"]:
            return 400, err("UNKNOWN_PICK_TYPE", "Bu modda bu seçim türü yok")
        return create_custom_lobby(p, pick)
    if t == "change_pick_type":
        return change_pick_type(a.get("pickType"))
    if t == "start_custom":
        return start_custom()
    if t == "leave_lobby":
        return lcu.request("DELETE", "/lol-lobby/v2/lobby")
    if t == "quit_champselect":
        return quit_champ_select()
    if t == "positions":
        p1, p2 = a.get("first", "UNSELECTED"), a.get("second", "UNSELECTED")
        if p1 not in POSITIONS or p2 not in POSITIONS:
            return 400, err("INVALID_POSITION", "Geçersiz rol")
        return lcu.request(
            "PUT",
            "/lol-lobby/v2/lobby/members/localMember/position-preferences",
            {"firstPreference": p1, "secondPreference": p2},
        )
    if t == "set_slot":
        return set_quickplay_slot(a)
    if t == "search_start":
        return lcu.request("POST", "/lol-lobby/v2/lobby/matchmaking/search")
    if t == "search_cancel":
        return lcu.request("DELETE", "/lol-lobby/v2/lobby/matchmaking/search")
    if t == "accept":
        return lcu.request("POST", "/lol-matchmaking/v1/ready-check/accept")
    if t == "decline":
        return lcu.request("POST", "/lol-matchmaking/v1/ready-check/decline")
    if t == "hover":
        aid, cid = int(a["actionId"]), int(a["championId"])
        return lcu.request("PATCH", f"/lol-champ-select/v1/session/actions/{aid}", {"championId": cid})
    if t == "lock":
        aid, cid = int(a["actionId"]), int(a["championId"])
        # Not: ".../actions/{id}/complete" adresi 204 döndürüp hiçbir şey yapmıyor.
        # Şampiyonu ve "tamamlandı" bilgisini tek istekte göndermek çalışıyor.
        return lcu.request(
            "PATCH", f"/lol-champ-select/v1/session/actions/{aid}",
            {"championId": cid, "completed": True},
        )
    if t == "bench_swap":
        return bench_swap(int(a["championId"]))
    if t == "reroll":
        return reroll()
    if t == "spells":
        s1, s2 = int(a["spell1"]), int(a["spell2"])
        mode, _ = current_map()
        allowed = {s["id"] for s in spells_for_mode(mode)}
        if s1 not in allowed or s2 not in allowed or s1 == s2:
            return 400, err("SPELLS_NOT_ALLOWED", "Bu büyüler bu modda seçilemez")
        return lcu.request("PATCH", "/lol-champ-select/v1/session/my-selection",
                           {"spell1Id": s1, "spell2Id": s2})
    if t == "rune_page":
        return lcu.request("PUT", "/lol-perks/v1/currentpage", int(a["pageId"]))
    if t == "apply_runes":
        return apply_recommended(a)
    if t == "save_page":
        return save_page(a)
    if t == "skin":
        return set_skin(int(a["skinId"]))
    if t == "bot_add":
        return bot_add(a)
    if t == "bot_remove":
        return bot_remove(a)
    if t == "bot_update":
        return bot_update(a)
    if t == "autopilot_save":
        return save_autopilot(a.get("settings") or {})
    if t == "send_message":
        body = a.get("body")
        if body is not None and not isinstance(body, str):
            raise ValueError("geçersiz mesaj")
        return send_message(_required_id(a, "conversationId"), body, bool(a.get("group")))
    if t == "invite":
        return invite(int(a["summonerId"]))
    if t == "invite_answer":
        op = a.get("op")
        if op not in ("accept", "decline"):
            return 400, err("INVALID_OP", "Geçersiz işlem")
        inv = quote(_required_id(a, "invitationId"), safe="")
        return lcu.request("POST", f"/lol-lobby/v2/received-invitations/{inv}/{op}")
    if t == "swap":
        kind, op, sid = a.get("kind"), a.get("op"), int(a["id"])
        if kind not in SWAP_PATHS or op not in SWAP_OPS:
            return 400, err("INVALID_SWAP", "Geçersiz değişim isteği")
        return lcu.request("POST", f"/lol-champ-select/v1/session/{SWAP_PATHS[kind]}/{sid}/{op}")
    if t == "custom_switch_team":
        return custom_switch_team()
    if t in ("member_kick", "member_promote", "member_invite"):
        return lobby_member_action(a)
    if t == "play_again":
        return lcu.request("POST", "/lol-lobby/v2/play-again")
    return 400, err("UNKNOWN_COMMAND", f"Bilinmeyen komut: {t}", type=str(t))


# ---------------------------------------------------------------------------
# Eşleştirme (QR) ve masaüstü sayfası
# ---------------------------------------------------------------------------
SERVER_NAME = pairing.computer_name()
LOCAL_IPS = ("127.0.0.1", "::1")
# Masaüstü sayfasının dosyaları: sadece bu bilgisayardan açılır
DESKTOP_FILES = ("desktop.html", "desktop.js", "desktop.css", "desktop-icon.png")
PHONE_WINDOW = 10  # sn: bu süre içinde /api/state soran her uzak IP bir "bağlı telefon"

_hosts_cache = {"at": 0.0, "hosts": []}
_qr_cache = {"url": None, "svg": None}
_phones_lock = threading.Lock()


def lan_hosts(max_age=15):
    """Yerel ağ adresleri (arayüz taraması pahalı değil ama her istekte de gerekmiyor)."""
    now = time.time()
    if now - _hosts_cache["at"] > max_age:
        _hosts_cache.update(at=now, hosts=pairing.lan_hosts())
    return list(_hosts_cache["hosts"])


def pair_url():
    return pairing.pair_url(lan_hosts(), PORT, ACCESS_KEY, SERVER_NAME)


# Aynı anda tek telefon: son PHONE_WINDOW sn içinde istek gönderen uzak cihaz "bağlı telefon"dur; başka bir
# cihaz o sürede gelirse PHONE_BUSY (409) alır. Bu bilgisayardaki tarayıcı sayılmaz. Bilgisayarda onaylanan
# yeni eşleşme eski telefonun yerini alır.
_phone = {"ip": None, "seen": 0.0, "name": None, "web": False}
# Bilgisayardan "Bağlantıyı kes" denen ya da onaylı yeni telefonla yer değiştiren cihazlar: kendiliğinden geri
# bağlanamaz (PHONE_KICKED); bilgisayarda yeniden izin verilince ya da Kumanda yeniden açılınca açılır.
_kicked = set()


def device_from_headers(headers):
    """(ad, web mi): uygulama `X-Kumanda-Device` gönderir; tarayıcıda ad User-Agent'tan tahmin edilir."""
    name = (headers.get("X-Kumanda-Device") or "").strip()
    if name:
        return discovery.PairRequests.clean_name(name), False
    ua = headers.get("User-Agent") or ""
    for needle, label in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"),
                          ("Windows", "Windows"), ("Macintosh", "Mac"), ("Linux", "Linux")):
        if needle in ua:
            return label, True
    return None, True


def claim_phone(ip, name=None, web=False, now=None, force=False):
    """[ip]'yi bağlı telefon yapar; başka bir telefon bağlıysa onun adını döner (istek reddedilir)."""
    if ip in LOCAL_IPS or ip in lan_hosts():  # bu bilgisayarın kendisi (LAN adresiyle açılan tarayıcı dahil)
        return None
    now = now or time.time()
    with _phones_lock:
        cur = _phone["ip"]
        replaced = False
        if force:
            _kicked.discard(ip)
            if cur and cur != ip and now - _phone["seen"] <= PHONE_WINDOW:
                _kicked.add(cur)  # yerini yeni telefona bıraktı
                replaced = True
        if cur and cur != ip and not force and now - _phone["seen"] <= PHONE_WINDOW:
            return _phone["name"] or "?"
        if cur != ip or name:
            _phone.update(name=name or (_phone["name"] if cur == ip else None), web=web)
        _phone.update(ip=ip, seen=now)
    if replaced:
        PUSH.devices.clear()  # yerini bırakan telefon bildirim de almasın (yeni telefon kendisi kaydolur)
    return None


def phone_kicked(ip):
    with _phones_lock:
        return ip in _kicked


def disconnect_phone():
    """Bilgisayardan "Bağlantıyı kes": bağlı telefon düşer ve izin istemeden geri bağlanamaz."""
    with _phones_lock:
        if _phone["ip"]:
            _kicked.add(_phone["ip"])
        _phone.update(ip=None, seen=0.0, name=None, web=False)
    PUSH.devices.clear()  # bağlantısı kesilen telefona bildirim de gitmesin


def pending_pair_requests(now=None):
    """Bekleyen istekler; bağlı başka bir telefon varsa onun adı `replaces` (izin verilirse bağlantısı kesilir)."""
    now = now or time.time()
    with _phones_lock:
        active = _phone["ip"] if _phone["ip"] and now - _phone["seen"] <= PHONE_WINDOW else None
        name = _phone["name"]
    items = PAIR_REQUESTS.pending()
    for r in items:
        r["replaces"] = (name or "?") if active and active != r["ip"] else None
    return items


def connected_phone(now=None):
    """Bağlı telefon {name, web} ya da None."""
    now = now or time.time()
    with _phones_lock:
        if not _phone["ip"] or now - _phone["seen"] > PHONE_WINDOW:
            return None
        return {"name": _phone["name"], "web": _phone["web"]}


def note_phone(ip, now=None):
    """Geriye uyumluluk (testler): adsız telefon olarak kaydeder."""
    claim_phone(ip, now=now)


def phone_count(now=None):
    return 1 if connected_phone(now) else 0


def push_host():
    """Bildirimdeki `kumanda.host`: telefonun bu sunucuya ulaşacağı ip:port."""
    hosts = lan_hosts()
    return f"{hosts[0]}:{PORT}" if hosts else None


PUSH_ERRORS = {
    "PUSH_BAD_IDS": "Key ID ve Team ID 10 karakter olmalı (büyük harf ve rakam)",
    "PUSH_BAD_KEY_FILE": "Anahtar dosyası geçersiz (.p8 bekleniyor)",
    "PUSH_NEED_KEY_FILE": "Önce .p8 anahtar dosyasını seç",
    "PUSH_DEPS_MISSING": "Bildirim bileşenleri eksik (pip install -r requirements.txt)",
    "PUSH_NOT_CONFIGURED": "Bildirim anahtarı yok",
    "PUSH_NO_DEVICES": "Kayıtlı cihaz yok",
}


def push_register(body):
    try:
        reg = push_mod.normalize_registration(body)
    except push_mod.RegistrationError as e:
        return 400, err("PUSH_INVALID_REGISTRATION", "Geçersiz bildirim kaydı", field=e.field)
    dropped = PUSH.devices.register(reg, exclusive=True)  # aynı anda tek telefon: yalnızca bu cihaz bildirim alır
    print(f"  bildirim: cihaz kaydedildi ({reg['name'] or 'adsız'}, {reg['platform']}, {reg['env']})"
          + (f"; önceki {dropped} kayıt silindi" if dropped else ""))
    return 200, {"ok": True, "configured": PUSH.configured_for(reg)}


def push_presence(body):
    """Telefon: {token, appState: foreground|background|closed, liveActivity?}. Kayıt yoksa 404.
    `state` da `appState` yerine kabul edilir."""
    body = body if isinstance(body, dict) else {}
    token = push_mod.normalize_token(body.get("token"))
    la = body.get("liveActivity")
    try:
        state = body.get("appState", body.get("state"))
        found = PUSH.devices.set_presence(token, state, la if isinstance(la, bool) else None)
    except push_mod.RegistrationError as e:
        return 400, err("PUSH_INVALID_REGISTRATION", "Geçersiz bildirim kaydı", field=e.field)
    if not found:
        return 404, err("PUSH_NOT_REGISTERED", "Bu cihaz kayıtlı değil")
    return 200, {"ok": True}


def _client_running():
    """League istemcisi (LCU) şu an açık mı? Başarısız arama önbelleği atlanır."""
    lcu._discover_retry_at = 0
    return lcu.discover() is not None


LAUNCHER = launcher_mod.Launcher(_client_running)

# Sırada / şampiyon seçiminde / oyundayken bilgisayar boşta kalınca uykuya geçmesin.
KEEP_AWAKE = awake_mod.KeepAwake(lambda: difflog.note_phase(lcu.get("/lol-gameflow/v1/gameflow-phase")),
                                 backend=awake_mod.default_backend())


def client_launch():
    """Telefon: istemci kapalıysa Riot Client üzerinden League'i başlatır."""
    t0 = time.monotonic()
    try:
        status = LAUNCHER.launch()
    except OSError as e:
        print(f"  League istemcisi başlatılamadı: {e}")
        telemetry.count("client.launch_fail")
        telemetry.event("action", "client_launch", "500 CLIENT_LAUNCH_FAILED", context={"code": "CLIENT_LAUNCH_FAILED"})
        return 500, err("CLIENT_LAUNCH_FAILED", "League istemcisi başlatılamadı")
    ms = (time.monotonic() - t0) * 1000
    telemetry.count(f"client.launch.{re.sub(r'[^a-z0-9_]', '_', str(status).lower())[:20] or 'x'}", ms)
    telemetry.trail("action", f"client_launch {status} {int(ms)}ms")
    return 200, {"ok": status != launcher_mod.NOT_FOUND, "status": status}


def push_unregister(body):
    token = push_mod.normalize_token((body or {}).get("token"))
    if not token:
        return 400, err("PUSH_INVALID_REGISTRATION", "Geçersiz bildirim kaydı", field="token")
    PUSH.devices.remove(token=token)
    return 200, {"ok": True}


def push_save_config(body):
    """Masaüstünden: {keyId, teamId, p8?}. p8 dosyanın metni; hiçbir yere yazdırılmaz."""
    pem = body.get("p8")
    if pem is not None and (not isinstance(pem, str) or len(pem) > 16 * 1024):
        return 400, err("PUSH_BAD_KEY_FILE", PUSH_ERRORS["PUSH_BAD_KEY_FILE"])
    try:
        PUSH.config.save(body.get("keyId"), body.get("teamId"), pem)
    except apns.ConfigError as e:
        return 400, err(e.code, PUSH_ERRORS.get(e.code, e.code))
    PUSH.sender.tokens.clear()
    PUSH.sender.last_error = None
    print("  bildirim: APNs anahtarı kaydedildi")
    return 200, PUSH.desktop_status()


def push_send_test():
    if not PUSH.configured():
        code = "PUSH_DEPS_MISSING" if apns.deps_missing() else "PUSH_NOT_CONFIGURED"
        return 400, err(code, PUSH_ERRORS[code])
    if not len(PUSH.devices):
        return 400, err("PUSH_NO_DEVICES", PUSH_ERRORS["PUSH_NO_DEVICES"])
    results = PUSH.send_test()
    return 200, {"results": results, "status": PUSH.desktop_status()}


def desktop_info():
    """Masaüstü sayfasının gösterdiği her şey (QR, adres, durum)."""
    hosts = lan_hosts()
    url = pairing.pair_url(hosts, PORT, ACCESS_KEY, SERVER_NAME)
    if _qr_cache["url"] != url:
        _qr_cache.update(url=url, svg=pairing.qr_svg(url))
    try:
        phase = lcu.get("/lol-gameflow/v1/gameflow-phase", timeout=2) or "None"
        connected = True
    except LCUOffline:
        phase, connected = None, False
    return {
        "name": SERVER_NAME, "hosts": hosts, "port": PORT, "key": ACCESS_KEY,
        "pairUrl": url, "qrSvg": _qr_cache["svg"],
        "connected": connected, "phase": phase, "phones": phone_count(), "phone": connected_phone(),
        "summoner": hello_summoner() if connected else None,
        "pairRequests": pending_pair_requests(),
        "pushUi": push_ui_visible(),
        "version": server_version(),
        "update": updater.status() if updater is not None else None,
    }


def push_ui_visible():
    """Masaüstü penceresindeki "Bildirimler" (APNs anahtarı) bölümü yalnız geliştiriciye gösterilir.

    Normal kullanıcının Apple geliştirici anahtarı yoktur; bölüm onun için anlamsız. Anahtar zaten
    kurulduysa ya da KUMANDA_DEV=1 ile açıldıysa görünür.
    """
    return PUSH.config.is_set() or os.environ.get("KUMANDA_DEV") == "1"


# ---------------------------------------------------------------------------
# Yerel ağda bulunma ve onaylı eşleşme (kumanda_discovery)
# ---------------------------------------------------------------------------
PAIR_REQUESTS = discovery.PairRequests()
_advertiser = None


def start_discovery():
    """Bonjour duyurusunu (bir kez) başlatır. make_server'dan ayrı: testler ağda duyuru yapmasın."""
    global _advertiser
    if _advertiser is None and discovery.available():
        _advertiser = discovery.make_advertiser(SERVER_NAME, PORT, server_version(), lan_hosts).start()
    return _advertiser


def hello_summoner():
    """İstemcide oturum açmış oyuncunun Riot ID'si ve profil simgesi; istemci kapalıysa None.

    Eşleşmeden önce telefonda "hangi bilgisayar kimin" diye gösterilir. Aynı ağdaki herkes görebilir:
    yalnız istemcinin arkadaş listesinde zaten herkese açık olan ad ve simge verilir.
    """
    try:
        me = lcu.get("/lol-summoner/v1/current-summoner", timeout=2) or {}
    except LCUOffline:
        return None
    name = me.get("gameName") or me.get("displayName") or ""
    if not name:
        return None
    return {"name": name, "tag": me.get("tagLine") or "", "icon": me.get("profileIconId") or 0}


def hello():
    """Kod istemeyen tanıtım: telefon bulduğu adresin Kumanda olduğunu, bilgisayarın adını ve (istemci açıksa)
    oturumdaki oyuncuyu öğrenir. Erişim kodu içermez."""
    return {"app": "kumanda", "name": SERVER_NAME, "version": server_version(), "pairRequest": True,
            "minAppVersion": MIN_APP_VERSION, "summoner": hello_summoner()}


def hello_icon():
    """Oturumdaki oyuncunun profil simgesi (yalnız o; başka görsele kodsuz erişim yok)."""
    s = hello_summoner()
    return asset(f"/lol-game-data/assets/v1/profile-icons/{s['icon']}.jpg") if s and s["icon"] else None


# Masaüstü uygulaması bağlar (kumanda_update.Updater); kaynaktan çalışırken None.
updater = None


# Telefonun "hemen güncelle" isteği arasındaki en kısa süre kumanda_update.REQUEST_COOLDOWN'da (GitHub'ı yormasın).
def desktop_update_status():
    """Telefon için güncelleme durumu: idle | checking | downloading | ready | installing | available | error,
    ya da kendini güncelleyemeyen kopyada (kaynaktan çalışıyor, KUMANDA_NO_UPDATE) "unsupported"."""
    if updater is None:
        return {"state": "unsupported", "version": None}
    return updater.status()


def desktop_update_request():
    """POST /api/update/check: telefondaki uygulama daha yeni bir masaüstü istiyor. Olağan 2 saatlik GitHub
    denetimini öne alır; telefondan hiçbir şey (adres, sürüm) almaz, yalnız yayımlanmış en son sürümü kurar."""
    if updater is None:
        return 200, {"ok": True, "started": False, **desktop_update_status()}
    started = updater.request_check()
    if started:
        print("  güncelleme: telefon istedi, hemen denetleniyor")
    return 200, {"ok": True, "started": started, **desktop_update_status()}


def update_gate():
    """Güncelleme kurulabilir mi kararı için (oyun aşaması, telefon bağlı mı)."""
    try:
        phase = lcu.get("/lol-gameflow/v1/gameflow-phase", timeout=2) or "None"
    except LCUOffline:
        phase = None  # istemci kapalı: kurmak güvenli
    except Exception:  # noqa: BLE001 - aşama bilinmiyor: telefon bağlıysa bekle
        phase = "Unknown"
    return phase, connected_phone() is not None


# Masaüstü uygulaması bağlar: yeni eşleşme isteğinde pencereyi (tepsideyse) açıp öne getirir.
on_pair_request = None


def other_phone_connected(ip, now=None):
    """Bu bilgisayara [ip] dışında bağlı (son PHONE_WINDOW içinde görülmüş) bir telefon var mı."""
    now = now or time.time()
    with _phones_lock:
        return bool(_phone["ip"]) and _phone["ip"] != ip and now - _phone["seen"] <= PHONE_WINDOW


def pair_request_create(body, ip, authed=False):
    """Eşleşme isteği. Bağlı başka telefon yoksa hemen onaylanır (telefon ilk yoklamada erişim kodunu alır);
    varsa bilgisayarda izin sorulur ve izin verilirse eski telefonun bağlantısı kesilir. Kod karşılaştırması yok.
    [authed]: istek doğru erişim koduyla geldi (eşleşmiş telefon)."""
    created = PAIR_REQUESTS.create(body.get("device"), ip, takeover=authed)
    if not created:
        return 429, err("PAIR_BUSY", "Bekleyen çok fazla eşleşme isteği var")
    rid, code = created
    device = pair_request_device(rid)
    if not other_phone_connected(ip):
        PAIR_REQUESTS.decide(rid, True)
        print(f"  eşleşme: {device} bağlandı (bağlı başka telefon yoktu)")
        return 201, {"id": rid, "code": code, "name": SERVER_NAME, "ttl": discovery.PAIR_REQUEST_TTL,
                     "takeover": authed, "approved": True}
    print(f"  eşleşme: {device} bağlanmak istiyor (bağlı telefonun yerine)")
    if on_pair_request is not None:
        try:
            on_pair_request()
        except Exception:  # noqa: BLE001 - pencere gösterilemese de istek geçerli; masaüstü sorgusu gösterir
            pass
    return 201, {"id": rid, "code": code, "name": SERVER_NAME, "ttl": discovery.PAIR_REQUEST_TTL, "takeover": authed}


def pair_request_device(rid):
    return next((r["device"] for r in PAIR_REQUESTS.pending() if r["id"] == rid), "?")


# ---------------------------------------------------------------------------
# Web sunucusu
# ---------------------------------------------------------------------------
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
}


ERROR_LOG_MAX = 256 * 1024


def log_handler_error(method, path):
    """Uçtaki beklenmeyen hatayı DATA_DIR/error.log'a ekler (büyüyünce baştan başlar). Sorgu dizesi
    (erişim kodu) yazılmaz."""
    import traceback
    detail = traceback.format_exc()
    print(f"  hata: {method} {path}\n{detail}", file=sys.stderr)
    telemetry.current_exception("handler", context={"route": telemetry.route_name(method, path)})
    try:
        log = os.path.join(DATA_DIR, "error.log")
        mode = "w" if os.path.exists(log) and os.path.getsize(log) > ERROR_LOG_MAX else "a"
        with open(log, mode, encoding="utf-8") as f:
            f.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} {server_version()} ({sys.platform}) {method} {path}\n{detail}\n")
    except OSError:
        pass


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # Terminali her istekle doldurmayalım.

    def _send(self, code, body, ctype="application/json", cache="no-store"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode()
        self._responded = True
        t0 = getattr(self, "_t0", None)
        if t0 is not None:
            ms = (time.monotonic() - t0) * 1000
            difflog.note_request(self.command, urlparse(self.path).path, code, ms,
                                 self.client_address[0] if self.client_address else "")
            telemetry.note_request("api", self.command, urlparse(self.path).path, ms, ok=code < 500)
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass  # Telefon isteği yarıda bıraktı (ör. sayfa değişti); sorun değil.

    def _authed(self, qs):
        key = self.headers.get("X-Key") or qs.get("k", [""])[0]
        # Baytlarla karşılaştır: str hâlinde ASCII dışı karakter compare_digest'te TypeError (500) veriyordu
        return bool(key) and secrets.compare_digest(key.encode("utf-8", "replace"), ACCESS_KEY.encode("utf-8"))

    def _phone_ok(self):
        """Tek telefon kuralı; başka bir telefon bağlıysa 409 gönderir ve False döner."""
        ip = self.client_address[0]
        if phone_kicked(ip):
            telemetry.count("phone.kicked_refused")
            self._send(409, err("PHONE_KICKED", "Bağlantı bilgisayardan kesildi"))
            return False
        name, web = device_from_headers(self.headers)
        busy = claim_phone(ip, name, web)
        if busy is None:
            return True
        self._send(409, err("PHONE_BUSY", f"Başka bir telefon bağlı: {busy}", device=busy))
        return False

    def _from_local(self):
        return self.client_address[0] in LOCAL_IPS

    def _desktop_ok(self):
        """Masaüstü uçları: kod istemez ama sadece bu bilgisayardan. Host başlığı (DNS rebinding)
        ve özel başlık (başka sitelerin form/fetch ile tetiklemesi) da denetlenir."""
        host = (self.headers.get("Host") or "").lower()
        host = host[1:host.index("]")] if host.startswith("[") and "]" in host else host.split(":")[0]
        return (self._from_local() and host in ("127.0.0.1", "localhost", "::1")
                and self.headers.get("X-Kumanda-Desktop") == "1")

    def _json_body(self, max_len=64 * 1024):
        """JSON gövde (dict). Bozuk veya çok büyükse ValueError."""
        raw = getattr(self, "_raw_body", b"")
        if len(raw) > max_len:
            raise ValueError("body too large")
        body = json.loads(raw or b"{}")
        if not isinstance(body, dict):
            raise ValueError("body must be an object")
        return body

    def _desktop(self, method, path):
        if not self._desktop_ok():
            return self._send(403, err("LOCAL_ONLY", "Sadece bu bilgisayardan kullanılabilir"))
        if path.startswith("/api/desktop/push"):
            return self._desktop_push(method, path)
        if method == "GET" and path == "/api/desktop/info":
            if self.headers.get("X-Kumanda-Visible") == "1":
                note_demand()  # pencere görünür: istemci açılırsa durum satırı çabuk değişsin
            return self._send(200, desktop_info())
        if method == "POST" and path == "/api/desktop/pair-decide":
            try:
                body = self._json_body()
            except (ValueError, TypeError):
                return self._send(400, err("BAD_REQUEST", "Hatalı istek"))
            if not PAIR_REQUESTS.decide(str(body.get("id") or ""), bool(body.get("allow"))):
                return self._send(404, err("PAIR_EXPIRED", "İstek bulunamadı ya da süresi doldu"))
            print("  eşleşme: " + ("izin verildi" if body.get("allow") else "reddedildi"))
            return self._send(200, desktop_info())
        if method == "POST" and path == "/api/desktop/phone-disconnect":
            disconnect_phone()
            print("  telefonun bağlantısı kesildi")
            return self._send(200, desktop_info())
        if path == "/api/desktop/telemetry":
            # Hata raporları / performans özetleri anahtarları (masaüstü sayfası → Tanılama).
            if method == "POST":
                try:
                    body = self._json_body()
                except (ValueError, TypeError):
                    return self._send(400, err("BAD_REQUEST", "Hatalı istek"))
                pick = lambda k: bool(body[k]) if isinstance(body.get(k), bool) else None  # noqa: E731
                return self._send(200, telemetry.configure(errors=pick("errors"), perf=pick("perf")))
            return self._send(200, telemetry.status())
        if method == "POST" and path == "/api/desktop/rotate-key":
            rotate_access_key()
            return self._send(200, desktop_info())
        return self._send(404, err("NOT_FOUND", "Bulunamadı"))

    def _desktop_push(self, method, path):
        if method == "GET" and path == "/api/desktop/push":
            return self._send(200, PUSH.desktop_status())
        if method != "POST":
            return self._send(404, err("NOT_FOUND", "Bulunamadı"))
        try:
            body = self._json_body()
        except (ValueError, TypeError):
            return self._send(400, err("BAD_REQUEST", "Hatalı istek"))
        if path == "/api/desktop/push/config":
            return self._send(*push_save_config(body))
        if path == "/api/desktop/push/clear":
            PUSH.config.clear()
            PUSH.sender.tokens.clear()
            PUSH.sender.last_error = None
            print("  bildirim: APNs anahtarı kaldırıldı")
            return self._send(200, PUSH.desktop_status())
        if path == "/api/desktop/push/test":
            return self._send(*push_send_test())
        if path == "/api/desktop/push/remove-device":
            PUSH.devices.remove(dev_id=str(body.get("id") or "") or None)
            return self._send(200, PUSH.desktop_status())
        return self._send(404, err("NOT_FOUND", "Bulunamadı"))

    MAX_BODY = 64 * 1024

    def _note_lang(self):
        lang = self.headers.get("X-Kumanda-Lang") or parse_qs(urlparse(self.path).query).get("lang", [None])[0]
        _request_lang.set(lang[:16] if lang else None)

    def do_GET(self):
        self._t0 = time.monotonic()
        self._responded = False
        self._note_lang()
        self._guarded(self._do_get)

    def do_POST(self):
        self._t0 = time.monotonic()
        self._responded = False
        self._note_lang()
        # Gövdeyi baştan oku: yanıt gövde okunmadan gönderilip bağlantı kapanırsa Windows bağlantıyı
        # sıfırlar (RST) ve telefon yanıtı (ör. 409, 401) değil "sunucuya ulaşılamadı" görür.
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self.close_connection = True
            return self._send(400, err("BAD_REQUEST", "Hatalı istek"))
        if length > self.MAX_BODY:
            self.close_connection = True
            return self._send(413, err("BAD_REQUEST", "Hatalı istek"))
        self._raw_body = self.rfile.read(length) if length > 0 else b""
        self._guarded(self._do_post)

    def _guarded(self, handler):
        """Uç işlenirken beklenmeyen hata: bağlantıyı yanıtsız koparmak yerine 500 gönder ve
        ayrıntıyı veri klasöründeki error.log'a yaz (pencereli Windows paketinde konsol yok)."""
        try:
            handler()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception:  # noqa: BLE001
            log_handler_error(self.command, urlparse(self.path).path)
            if not getattr(self, "_responded", False):
                self._send(500, {"ok": False, "status": 500, "code": "INTERNAL"})

    def _do_get(self):
        u = urlparse(self.path)
        qs = parse_qs(u.query)

        if u.path.startswith("/api/desktop/"):
            return self._desktop("GET", u.path)

        if u.path == "/api/hello":
            return self._send(200, hello())
        if u.path == "/api/hello/icon":
            data = hello_icon()
            if data is None:
                return self._send(404, err("ASSET_NOT_FOUND", "Görsel yok"))
            return self._send(200, data, "image/jpeg", "max-age=300")
        if u.path == "/api/pair-request":
            rid = qs.get("id", [""])[0]
            res = PAIR_REQUESTS.status(rid, self.client_address[0], lambda: ACCESS_KEY)
            if res.get("status") == "approved":
                # Bilgisayarda onaylandı: bu telefon eski bağlı telefonun yerini alır.
                claim_phone(self.client_address[0], *device_from_headers(self.headers), force=True)
            return self._send(200, res)

        if u.path.startswith(("/api/", "/icon/")) or u.path == "/asset":
            if not self._authed(qs):
                return self._send(401, err("BAD_KEY", "Erişim kodu hatalı"))
            if u.path.startswith("/api/") and not self._phone_ok():
                return
            try:
                if u.path == "/api/state":
                    note_api_use()
                    st = build_state()
                    st["serverName"] = SERVER_NAME
                    st["serverVersion"] = server_version()
                    st["minAppVersion"] = MIN_APP_VERSION
                    st["desktopUpdate"] = desktop_update_status()
                    return self._send(200, st)
                if u.path == "/api/push/status":
                    return self._send(200, PUSH.public_status())
                if u.path == "/api/pair-info":
                    return self._send(200, pairing.pair_info(SERVER_NAME, lan_hosts(), PORT))
                if u.path == "/api/champions":
                    return self._send(200, champions())
                if u.path == "/api/queues":
                    return self._send(200, mode_list())
                if u.path == "/api/spells":
                    # ?mode=CLASSIC: Otomatik mod rolleri yalnız Sihirdar Vadisi'nde geçerli; istemcide
                    # o an hangi mod seçili olursa olsun Vadi büyüleri listelenir.
                    mode = (qs.get("mode") or [""])[0].upper()
                    if not re.fullmatch(r"[A-Z0-9_]{1,32}", mode):
                        mode = current_map()[0]
                    return self._send(200, spells_for_mode(mode))
                if u.path == "/api/runes":
                    # ?champion=103&position=MIDDLE: şampiyon seçimi dışında (lobi, otomatik mod) öneriler
                    cid = (qs.get("champion") or [""])[0]
                    pos = (qs.get("position") or [""])[0].upper()
                    cid = int(cid) if cid.isdigit() and 0 < int(cid) < 100000 else None
                    pos = pos if pos in QP_ROLES else None
                    return self._send(200, runes_state(cid, pos))
                if u.path == "/api/autopilot":
                    return self._send(200, autopilot_state())
                if u.path == "/api/bots":
                    return self._send(200, available_bots())
                if u.path == "/api/recent-players":
                    return self._send(200, recent_players())
                if u.path == "/api/friends":
                    return self._send(200, friends_state())
                if u.path == "/api/conversations":
                    return self._send(200, conversations_state())
                if u.path == "/api/messages":
                    cid = qs.get("id", [""])[0]
                    if not cid:
                        return self._send(400, err("NO_CONVERSATION", "Sohbet seçilmedi"))
                    return self._send(200, messages_state(cid))
                if u.path == "/api/skins":
                    return self._send(200, skins_state())
                if u.path == "/api/rune-tree":
                    return self._send(200, rune_tree())
                if u.path == "/api/analysis":
                    test = qs.get("test", [""])[0]
                    return self._send(200, analysis_state(test if test.isdigit() else None))
                if u.path == "/asset":
                    p = qs.get("p", [""])[0]
                    # Sadece oyun görsellerine izin ver, istemcinin diğer adreslerine değil.
                    if not p.startswith("/lol-game-data/assets/") or ".." in p or "?" in p:
                        return self._send(400, err("INVALID_PATH", "Geçersiz yol"))
                    data = asset(p)
                    if data is None:
                        return self._send(404, err("ASSET_NOT_FOUND", "Görsel yok"))
                    ctype = "image/jpeg" if p.lower().endswith((".jpg", ".jpeg")) else "image/png"
                    return self._send(200, data, ctype, "max-age=86400")
                m = re.fullmatch(r"/icon/(\d+)", u.path)
                if m:
                    png = champion_icon(int(m.group(1)))
                    if png is None:
                        return self._send(404, err("ICON_NOT_FOUND", "Simge yok"))
                    return self._send(200, png, "image/png", "max-age=86400")
            except LCUOffline:
                return self._send(503, err("CLIENT_NOT_FOUND", "League istemcisi bulunamadı"))
            return self._send(404, err("NOT_FOUND", "Bulunamadı"))

        # Statik dosyalar: masaüstü penceresinin sayfası (yalnız bu bilgisayardan) ve onun kullandığı yazı tipi, stil,
        # dil dosyaları. Kök adres, kaldırılan tarayıcı arayüzünün yerine uygulamayı gösteren kısa bir sayfadır.
        # Bunlarda gizli bilgi yok, kod gerekmez.
        rel = "index.html" if u.path in ("", "/") else u.path.lstrip("/")
        if rel in DESKTOP_FILES and not self._from_local():
            return self._send(404, b"Not found", "text/plain")
        path = os.path.realpath(os.path.join(WEB_DIR, rel))
        if not path.startswith(os.path.realpath(WEB_DIR) + os.sep) or not os.path.isfile(path):
            return self._send(404, b"Not found", "text/plain")
        with open(path, "rb") as f:
            data = f.read()
        ctype = CONTENT_TYPES.get(os.path.splitext(path)[1], "application/octet-stream")
        return self._send(200, data, ctype)

    def _do_post(self):
        u = urlparse(self.path)
        if u.path.startswith("/api/desktop/"):
            return self._desktop("POST", u.path)
        if u.path == "/api/pair-request":
            try:
                body = self._json_body(max_len=4096)
            except (ValueError, TypeError):
                return self._send(400, err("BAD_REQUEST", "Hatalı istek"))
            return self._send(*pair_request_create(body, self.client_address[0], authed=self._authed(parse_qs(u.query))))
        if u.path not in ("/api/action", "/api/push/register", "/api/push/unregister", "/api/push/presence",
                          "/api/client/launch", "/api/update/check"):
            return self._send(404, err("NOT_FOUND", "Bulunamadı"))
        if not self._authed(parse_qs(u.query)):
            return self._send(401, err("BAD_KEY", "Erişim kodu hatalı"))
        if u.path in ("/api/action", "/api/client/launch", "/api/push/register", "/api/update/check") \
                and not self._phone_ok():
            return
        if u.path == "/api/update/check":
            return self._send(*desktop_update_request())  # gövde okunmaz: telefondan adres/sürüm alınmaz
        if u.path == "/api/client/launch":
            return self._send(*client_launch())
        if u.path.startswith("/api/push/"):
            try:
                body = self._json_body()
            except (ValueError, TypeError):
                return self._send(400, err("BAD_REQUEST", "Hatalı istek"))
            fn = {"/api/push/register": push_register, "/api/push/presence": push_presence}.get(u.path, push_unregister)
            return self._send(*fn(body))
        t0 = time.monotonic()
        body = {}
        try:
            body = json.loads(self._raw_body or b"{}")
            if not isinstance(body, dict):
                raise ValueError("body must be an object")
            before = OUTCOME.before(body) if _outcome_wanted() else None
            status, data = do_action(body)
            if 200 <= status < 300 and _outcome_wanted():
                OUTCOME.schedule(body, before)
        except LCUOffline:
            _note_command(body, 503, "CLIENT_NOT_FOUND", t0)
            return self._send(503, {"ok": False, "message": "League istemcisi bulunamadı", "code": "CLIENT_NOT_FOUND"})
        except (KeyError, ValueError, TypeError):
            _note_command(body if isinstance(body, dict) else {}, 400, "BAD_REQUEST", t0)
            return self._send(400, {"ok": False, "message": "Hatalı istek", "code": "BAD_REQUEST"})
        ok = 200 <= status < 300
        message = data.get("message") if isinstance(data, dict) else None
        spells_note = data.get("spells") if isinstance(data, dict) else None
        _note_command(body, status, data.get("code") if isinstance(data, Err) else None, t0,
                      lcu_message=None if ok or isinstance(data, Err) else message)
        print(f"  komut: {str(body.get('type')):<14} → {status}{'' if ok else '  ' + str(message)}")
        res = {"ok": ok, "status": status, "message": message, "spells": spells_note,
               # Sadece sunucunun kendi ürettiği mesajlarda dolu; istemci (LCU) mesajlarında None
               "code": data.get("code") if isinstance(data, Err) else None}
        if ok and isinstance(data, dict) and "botsMissing" in data:
            res["botsMissing"] = data["botsMissing"]  # change_pick_type: geri eklenemeyen bot sayısı
        if isinstance(data, Err):
            if data.get("params"):
                res["params"] = data["params"]
            if data.get("spellsCode"):
                res["spellsCode"] = data["spellsCode"]
                res["spellsParams"] = data.get("spellsParams") or {}
        return self._send(200, res)


def _outcome_wanted():
    """Komut sonucu denetimi yalnız hata raporları açıkken yapılır (kapalıyken istemciye ek istek gitmez)."""
    st = telemetry.state()
    return bool(st is not None and st.url and st.enabled("errors"))


def _report_unexpected(name, expected, observed, after_ms):
    """İstemci komuta "tamam" dedi ama beklenen sonuç görülmedi: "action" raporu (yalnız kısa durum kodları)."""
    name = re.sub(r"[^a-z0-9_]", "_", name.lower())[:32] or "x"
    telemetry.trail("result", f"{name} unexpected {observed}")
    telemetry.count("cmd.unexpected")
    telemetry.event("action", name, "200 UNEXPECTED_RESULT",
                    context={"action": name, "status": 200, "code": "UNEXPECTED_RESULT",
                             "expected": expected, "observed": observed, "after_ms": after_ms})


OUTCOME = outcome.Checker(lambda path: lcu.get(path), lambda *a: _report_unexpected(*a))


def _note_command(body, status, code, t0, lcu_message=None):
    """Telemetri: telefondan gelen komut adımlara yazılır; başarısızsa (çökme olmasa da) "action" raporu gider.
    Komut adı ve kod dışında gövdeden hiçbir şey alınmaz (şampiyon/oyuncu kimliği, metin yok)."""
    name = re.sub(r"[^a-z0-9_]", "_", str(body.get("type") or "?").lower())[:32] or "x"
    ms = int((time.monotonic() - t0) * 1000)
    ok = 200 <= status < 300
    code = re.sub(r"[^A-Z0-9_]", "", str(code or ""))[:40] or "-"
    telemetry.trail("result", f"{name} {status} {code} {ms}ms")
    telemetry.count("cmd.ok" if ok else "cmd.fail", ms)
    if not ok:
        ctx = {"action": name, "status": status, "code": code, "ms": ms}
        if lcu_message:
            ctx["lcu_message"] = str(lcu_message)[:200]  # istemcinin kendi hata metni (temizlenir)
        telemetry.event("action", name, f"{status} {code}", context=ctx)


def telemetry_secrets():
    """Values that must never reach an error report: the access key and the client's password, and the names
    that show up in log lines and can identify a person: the computer's name and the phone's device name
    ("Alex's iPhone"). Very short names are left alone (they would blank out ordinary words)."""
    names = [SERVER_NAME, _phone.get("name")] + [d.get("name") for d in PUSH.devices.all()]
    return [ACCESS_KEY, lcu_password()] + sorted({n for n in names if isinstance(n, str) and len(n.strip()) >= 4},
                                                 key=len, reverse=True)


_autopilot_started = False


def make_server(port=None, host="0.0.0.0", background=True):
    """HTTP sunucusunu kurar ve otomatik mod döngüsünü (bir kez) başlatır. serve_forever çağırana kalır.

    background=False: süreç geneline dokunan hiçbir şey yapılmaz; ne arka plan döngüleri (otomatik mod,
    analiz, uyku engeli) ne de tanı günlüğü (stdout/stderr bağlama, özet iş parçacığı). Testler için: bu
    döngüler modül genelindeki lcu/_auto/PUSH'u her saniye okur; test süreci boyunca yaşayıp başka
    testlerin sahte istemcisine istek atarlar (ör. fazladan bir "kabul" POST'u)."""
    global PORT, _autopilot_started
    if port:
        PORT = int(port)
    if background:
        difflog.install(DATA_DIR, secrets=[ACCESS_KEY],
                        header=f"{server_version()} {sys.platform} python {sys.version.split()[0]} port {PORT}")
        # Hata raporları / performans özetleri (kumanda_telemetry). Sunucu adresi yoksa hiçbir şey göndermez.
        telemetry.install(DATA_DIR, server_version() or "0.0.0", secrets=telemetry_secrets,
                          log_lines=difflog.recent)
        telemetry.set_context_provider(lambda: {"phase": str(difflog.current_phase() or "-")[:40]})
    server = ThreadingHTTPServer((host, PORT), Handler)
    server.daemon_threads = True
    if background and not _autopilot_started:
        _autopilot_started = True
        threading.Thread(target=autopilot_loop, name="autopilot", daemon=True).start()
        threading.Thread(target=analysis_loop, name="analysis", daemon=True).start()
        threading.Thread(target=KEEP_AWAKE.run, args=(time.sleep,), name="keep-awake", daemon=True).start()
    return server


def push_banner():
    missing = apns.deps_missing()
    if missing:
        return f"kapalı (eksik paket: {', '.join(missing)})"
    if not PUSH.config.is_set():
        return "APNs anahtarı yok (--apns-key, --apns-key-id, --apns-team-id)"
    return f"hazır, {len(PUSH.devices)} iPhone kayıtlı"


def print_banner(qr=True):
    hosts = lan_hosts()
    ip = hosts[0] if hosts else "127.0.0.1"
    url = pair_url()
    print()
    print("  LoL Kumanda çalışıyor")
    print("  ─────────────────────")
    print(f"  Bilgisayar:    {SERVER_NAME}")
    print(f"  Adres:         {ip}:{PORT}")
    print(f"  Eşleştirme:    {url}")
    print(f"  Bildirimler:   {push_banner()}")
    print()
    if qr and pairing.qr_terminal(url):
        print("  Kumanda uygulamasında bu QR kodu tarayın.")
    elif qr:
        print("  (QR için: pip install -r requirements.txt)")
    print("  Telefon ve bilgisayar aynı Wi-Fi'da olmalı. Durdurmak için Ctrl+C.")
    print()


def configure_apns_cli(key_path, key_id, team_id):
    """--apns-* bayrakları: yapılandırmayı kaydeder (anahtar verilmezse eskisi kalır)."""
    try:
        if key_path:
            PUSH.config.save_from_file(os.path.expanduser(key_path), key_id, team_id)
        else:
            PUSH.config.save(key_id, team_id)
    except apns.ConfigError as e:
        print(f"  Bildirim anahtarı kaydedilemedi: {PUSH_ERRORS.get(e.code, e.code)} [{e.code}]")
        return False
    missing = apns.deps_missing()
    print(f"  Bildirim anahtarı kaydedildi ({PUSH.config.summary()['keyId']}).")
    if missing:
        print(f"  Uyarı: bildirim göndermek için eksik paketler: {', '.join(missing)} (pip install -r requirements.txt)")
    return True


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="LoL Kumanda sunucusu (penceresiz)")
    ap.add_argument("--port", type=int, default=PORT, help="dinlenecek port (varsayılan: PORT ortam değişkeni veya 8765)")
    ap.add_argument("--no-qr", action="store_true", help="terminale QR kodu çizme")
    ap.add_argument("--apns-key", metavar="PATH", help="iPhone bildirimleri: App Store Connect'ten indirilen .p8 anahtarı "
                    "(veri klasörüne kopyalanır)")
    ap.add_argument("--apns-key-id", metavar="ID", help="APNs anahtarının Key ID'si (10 karakter)")
    ap.add_argument("--apns-team-id", metavar="ID", help="Apple Developer Team ID (10 karakter)")
    args = ap.parse_args(argv)
    if args.apns_key or args.apns_key_id or args.apns_team_id:
        if not configure_apns_cli(args.apns_key, args.apns_key_id, args.apns_team_id):
            return 2
    server = make_server(args.port)
    start_discovery()
    print_banner(qr=not args.no_qr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n  Kapatıldı.")


if __name__ == "__main__":
    sys.exit(main())
