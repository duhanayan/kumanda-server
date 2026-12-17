"""Kumanda - Apple Push Notification service (APNs) gönderici.

- Kimlik: .p8 anahtarıyla ES256 JWT (token tabanlı), 45 dk önbellekli (Apple: 20–60 dk).
- Taşıma: HTTP/2 (httpx[http2]); cihazın `env`ine göre api.sandbox.push.apple.com veya api.push.apple.com.
- Gönderim arka planda tek bir iş parçacığında, sırayla ve zaman aşımlı yapılır; LCU döngüsünü hiç bekletmez.

İki yol var:
- Röle (varsayılan): yerel anahtar yoksa bildirimler Kumanda push rölesine (`KUMANDA_PUSH_RELAY`,
  varsayılan https://push.leagueremote.com; "off" kapatır) düz HTTPS ile gider. Röle durumsuzdur, hiçbir şey
  saklamaz ve yükü kendi sabit sözlüğünden kurar (relay/main.ts). Ek paket gerektirmez.
- Yerel anahtar: geliştirici kendi .p8 anahtarını kaydederse doğrudan APNs'e gider. Bunun için
  httpx[http2] ve cryptography gerekir; yoksa `deps_missing()` eksikleri söyler.

Özel anahtarın içeriği hiçbir zaman loglanmaz, API'de dönmez.
"""

import base64
import functools
import importlib.util
import json
import os
import queue
import re
import ssl
import threading
import time
import urllib.error
import urllib.request

HOSTS = {"sandbox": "https://api.sandbox.push.apple.com", "production": "https://api.push.apple.com"}
TOKEN_TTL = 45 * 60  # sn: ≤ 50 dk önbellek; Apple 60 dk'dan eskiyi reddeder, 20 dk'dan sık yenilemeyi de sevmez
ID_RE = re.compile(r"^[A-Z0-9]{10}$")
CONFIG_NAME = "apns.json"
KEY_COPY_NAME = "apns_key.p8"

# Sözleşmedeki yerelleştirme anahtarları (iOS uygulamasının Localizable.strings'i)
LOC = {
    "ready_check": ("PUSH_READY_CHECK_TITLE", "PUSH_READY_CHECK_BODY", "PUSH_READY_CHECK_BODY_AUTO"),
    "ban_turn": ("PUSH_BAN_TURN_TITLE", "PUSH_BAN_TURN_BODY", "PUSH_BAN_TURN_BODY_AUTO"),
    "pick_turn": ("PUSH_PICK_TURN_TITLE", "PUSH_PICK_TURN_BODY", "PUSH_PICK_TURN_BODY_AUTO"),
    "push_test": ("PUSH_TEST_TITLE", "PUSH_TEST_BODY", "PUSH_TEST_BODY"),
    "game_start": ("PUSH_GAME_START_TITLE", "PUSH_GAME_START_BODY", "PUSH_GAME_START_BODY"),
}
CATEGORIES = {"ready_check": "READY_CHECK", "ban_turn": "TURN", "pick_turn": "TURN"}
# Uygulamaya gömülü sesler (kumanda-app ios/Runner/Sounds). Sesi olmayan eski uygulamada iOS varsayılan sesi çalar.
SOUNDS = {"ready_check": "kumanda_match.caf", "ban_turn": "kumanda_ban.caf", "pick_turn": "kumanda_pick.caf",
          "push_test": "kumanda_match.caf"}
TEST_EVENT = "push_test"
TEST_TTL = 5 * 60
DEFAULT_RELAY = "https://push.leagueremote.com"


def relay_url():
    """Röle adresi ya da None (KUMANDA_PUSH_RELAY=off). Yalnızca https (yerel test için http://localhost)."""
    raw = os.environ.get("KUMANDA_PUSH_RELAY", DEFAULT_RELAY).strip().rstrip("/")
    if raw.lower() in ("", "off", "0", "false", "no"):
        return None
    if raw.startswith("https://") or raw.startswith("http://localhost") or raw.startswith("http://127.0.0.1"):
        return raw
    return None


# ---------------------------------------------------------------------------
# Bağımlılıklar
# ---------------------------------------------------------------------------
@functools.lru_cache(maxsize=1)
def _deps_missing():
    return tuple(name for name in ("httpx", "h2", "cryptography") if importlib.util.find_spec(name) is None)


def deps_missing():
    """Eksik Python paketleri (boş liste = hazır). Süreç boyunca bir kez bakılır."""
    return list(_deps_missing())


# ---------------------------------------------------------------------------
# JWT (ES256)
# ---------------------------------------------------------------------------
def _b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def load_private_key(pem):
    """PEM (.p8) → P-256 özel anahtar. Geçersizse ValueError."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    if isinstance(pem, str):
        pem = pem.encode()
    try:
        key = serialization.load_pem_private_key(pem, password=None)
    except Exception as e:  # içeriği mesaja koymuyoruz
        raise ValueError("not a PEM private key") from e
    if not isinstance(key, ec.EllipticCurvePrivateKey) or key.curve.name != "secp256r1":
        raise ValueError("not a P-256 key")
    return key


def make_jwt(private_key, key_id, team_id, iat=None):
    """APNs sağlayıcı belirteci: header {alg: ES256, kid}, claims {iss: teamId, iat}."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

    header = {"alg": "ES256", "kid": key_id}
    claims = {"iss": team_id, "iat": int(time.time() if iat is None else iat)}
    signing_input = (_b64url(json.dumps(header, separators=(",", ":")).encode()) + "."
                     + _b64url(json.dumps(claims, separators=(",", ":")).encode()))
    der = private_key.sign(signing_input.encode(), ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)  # JOSE: DER değil, 32+32 bayt r||s
    return signing_input + "." + _b64url(r.to_bytes(32, "big") + s.to_bytes(32, "big"))


class TokenCache:
    def __init__(self, ttl=TOKEN_TTL, clock=time.time):
        self.ttl, self.clock = ttl, clock
        self._token, self._at, self._ident = None, 0.0, None
        self._lock = threading.Lock()

    def get(self, private_key, key_id, team_id, force=False):
        with self._lock:
            now = self.clock()
            ident = (id(private_key), key_id, team_id)
            if force or self._token is None or ident != self._ident or now - self._at >= self.ttl:
                self._token, self._at, self._ident = make_jwt(private_key, key_id, team_id, now), now, ident
            return self._token

    def clear(self):
        with self._lock:
            self._token, self._ident = None, None


# ---------------------------------------------------------------------------
# Yük ve başlıklar
# ---------------------------------------------------------------------------
def build_payload(event, host, auto=False, seconds=None):
    title, body, body_auto = LOC[event]
    loc_key = body_auto if auto else body
    args = [str(int(seconds))] if (seconds is not None and not auto and event in ("ban_turn", "pick_turn")) else []
    aps = {
        "alert": {"title-loc-key": title, "loc-key": loc_key, "loc-args": args},
        "sound": SOUNDS.get(event, "default"),
        # Oyun başladı bilgi amaçlı: Odak modunu delmez.
        "interruption-level": "active" if event in (TEST_EVENT, "game_start") else "time-sensitive",
        "thread-id": "kumanda",
    }
    if event in CATEGORIES:
        aps["category"] = CATEGORIES[event]
    return {"aps": aps, "kumanda": {"event": event, "host": host}}


def build_headers(event, dedupe, bundle_id, jwt, expires_in, now=None):
    now = int(time.time() if now is None else now)
    return {
        "authorization": f"bearer {jwt}",
        "apns-push-type": "alert",
        "apns-priority": "10",
        "apns-topic": bundle_id,
        "apns-collapse-id": f"{event}-{dedupe}"[:64],
        "apns-expiration": str(now + int(expires_in)),
    }


ACTIVITY_EVENTS = ("start", "update", "end")


ACTIVITY_ALERTS = {"found": "READY_CHECK", "ban": "BAN_TURN", "pick": "PICK_TURN", "started": "GAME_START"}
STARTED_DISMISS = 60  # sn: "Oyun başladı" kilit ekranında bu kadar kalır


def activity_stale_date(state, now):
    """İçerik ne zamana kadar geçerli (iOS sonra "güncellenmiyor" gösterir, sayaç durur): sayaçlı aşamada
    sayacın bitişinden 30 sn sonra, kabul edildi'de 1 dk, diğerlerinde 30 dk. relay/main.ts ve uygulamadaki
    LiveActivityBridge.staleDate ile aynı kural."""
    t = int(now)
    deadline = (state or {}).get("deadline")
    if isinstance(deadline, (int, float)):
        return max(int(deadline), t) + 30
    return t + (60 if (state or {}).get("phase") == "accepted" else 30 * 60)


def build_activity_payload(event, state, host="", now=None, alert=False, dismiss_now=False):
    """Live Activity yükü (relay/main.ts buildActivity ile aynı). `alert`: oyuncuyu bekleyen aşamaya
    geçildi; Dynamic Island açılır, kilit ekranı yanar (sessiz: ayrı uyarı bildirimi zaten çalıyor)."""
    t = int(time.time() if now is None else now)
    aps = {"timestamp": t, "event": event, "content-state": state}
    name = ACTIVITY_ALERTS.get((state or {}).get("phase"))
    if alert and name:
        deadline = state.get("deadline")
        left = max(0, int(deadline) - t) if isinstance(deadline, (int, float)) else 0
        started = state.get("phase") == "started"
        body = f"PUSH_{name}_BODY_AUTO" if state.get("auto") and not started else f"PUSH_{name}_BODY"
        aps["alert"] = {"title": {"loc-key": f"PUSH_{name}_TITLE"}, "body": {"loc-key": body, "loc-args": [str(left)]}}
        if started:
            aps["alert"]["sound"] = "default"  # oyun başladı için ayrı bildirim yok: etkinlik kendisi çalar
    if event == "end":
        started = (state or {}).get("phase") == "started"
        aps["dismissal-date"] = t if dismiss_now else t + (STARTED_DISMISS if started else 30)
    else:
        aps["stale-date"] = activity_stale_date(state, t)
    if event == "start":
        aps["attributes-type"] = "KumandaActivityAttributes"
        aps["attributes"] = {"host": host or ""}
    return {"aps": aps}


def build_activity_headers(event, bundle_id, jwt, now=None):
    t = int(time.time() if now is None else now)
    return {
        "authorization": f"bearer {jwt}",
        "apns-push-type": "liveactivity",
        "apns-priority": "5" if event == "update" else "10",
        "apns-topic": f"{bundle_id}.push-type.liveactivity",
        "apns-expiration": str(t + 120),
    }


def is_dead_token(status, reason):
    """Cihaz belirteci artık geçersiz: kaydı silinmeli."""
    return status == 410 or (status == 400 and reason == "BadDeviceToken")


# ---------------------------------------------------------------------------
# Yapılandırma (veri klasöründe apns.json + anahtarın 0600 kopyası)
# ---------------------------------------------------------------------------
class ConfigError(ValueError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _private_write(path, data):
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


class ApnsConfig:
    def __init__(self, data_dir):
        self.data_dir = data_dir
        self.path = os.path.join(data_dir, CONFIG_NAME)
        self._lock = threading.Lock()
        self._key = None  # yüklenmiş özel anahtar (önbellek)
        self._key_src = None

    def read(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def key_path(self, cfg=None):
        cfg = self.read() if cfg is None else cfg
        p = cfg.get("keyPath")
        if p and os.path.isfile(p):
            return p
        # Veri klasörü taşındıysa kopyayı yanında ara
        local = os.path.join(self.data_dir, KEY_COPY_NAME)
        return local if os.path.isfile(local) else None

    def summary(self):
        cfg = self.read()
        return {"keyId": cfg.get("keyId"), "teamId": cfg.get("teamId"), "hasKey": bool(self.key_path(cfg))}

    def is_set(self):
        s = self.summary()
        return bool(s["keyId"] and s["teamId"] and s["hasKey"])

    def credentials(self):
        """(private_key, key_id, team_id) ya da None. Anahtar dosyası değişmedikçe bir kez okunur."""
        cfg = self.read()
        path = self.key_path(cfg)
        if not (path and cfg.get("keyId") and cfg.get("teamId")):
            return None
        with self._lock:
            src = (path, os.path.getmtime(path))
            if self._key is None or self._key_src != src:
                with open(path, "rb") as f:
                    self._key = load_private_key(f.read())
                self._key_src = src
            return self._key, cfg["keyId"], cfg["teamId"]

    def save(self, key_id=None, team_id=None, pem=None):
        """Anahtarı ve kimlikleri kaydeder. pem None ise var olan anahtar kalır.
        Hata: ConfigError(code) - PUSH_BAD_IDS, PUSH_BAD_KEY_FILE, PUSH_NEED_KEY_FILE, PUSH_DEPS_MISSING."""
        cur = self.read()
        key_id = str(key_id if key_id is not None else cur.get("keyId") or "").strip().upper()
        team_id = str(team_id if team_id is not None else cur.get("teamId") or "").strip().upper()
        if not ID_RE.match(key_id) or not ID_RE.match(team_id):
            raise ConfigError("PUSH_BAD_IDS")
        if pem is not None:
            if "cryptography" in deps_missing():
                raise ConfigError("PUSH_DEPS_MISSING")
            if isinstance(pem, str):
                pem = pem.encode()
            try:
                load_private_key(pem)
            except ValueError:
                raise ConfigError("PUSH_BAD_KEY_FILE") from None
            os.makedirs(self.data_dir, exist_ok=True)
            _private_write(os.path.join(self.data_dir, KEY_COPY_NAME), pem.strip() + b"\n")
        elif not self.key_path(cur):
            raise ConfigError("PUSH_NEED_KEY_FILE")
        cfg = {"keyId": key_id, "teamId": team_id, "keyPath": os.path.join(self.data_dir, KEY_COPY_NAME)}
        _private_write(self.path, json.dumps(cfg, indent=2).encode())
        with self._lock:
            self._key = None
        return self.summary()

    def save_from_file(self, path, key_id, team_id):
        try:
            with open(path, "rb") as f:
                pem = f.read(64 * 1024)
        except OSError:
            raise ConfigError("PUSH_BAD_KEY_FILE") from None
        return self.save(key_id, team_id, pem)

    def clear(self):
        for name in (CONFIG_NAME, KEY_COPY_NAME):
            try:
                os.remove(os.path.join(self.data_dir, name))
            except OSError:
                pass
        with self._lock:
            self._key = None


# ---------------------------------------------------------------------------
# HTTP/2 taşıma
# ---------------------------------------------------------------------------
class HttpxTransport:
    """httpx ile HTTP/2. Sadece gönderici iş parçacığından kullanılır."""

    def __init__(self, timeout=10.0):
        import httpx
        self._httpx = httpx
        self._client = httpx.Client(http2=True, timeout=httpx.Timeout(timeout, connect=5.0))

    def post(self, url, headers, body):
        """→ (status, reason | None). Ağ hatasında OSError."""
        try:
            r = self._client.post(url, headers=headers, content=body)
        except self._httpx.HTTPError as e:
            raise OSError(type(e).__name__) from e
        reason = None
        if r.status_code != 200:
            try:
                reason = (r.json() or {}).get("reason")
            except ValueError:
                reason = None
        return r.status_code, reason

    def close(self):
        self._client.close()


def relay_ssl_context():
    """Paketlenmiş uygulama (PyInstaller) sistemin sertifika deposunu göremeyebilir; varsa certifi'nin paketi
    kullanılır. Yoksa röleye HTTPS bağlantısı CERTIFICATE_VERIFY_FAILED ile düşer."""
    try:
        import certifi  # noqa: PLC0415

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:  # noqa: BLE001
        return ssl.create_default_context()


class RelayTransport:
    """Röleye düz HTTPS (urllib). Röle {status, reason} döner: APNs'in sonucu."""

    def __init__(self, base, timeout=10.0, context=None):
        self.base, self.timeout = base, timeout
        self.context = context or relay_ssl_context()

    def post(self, path, payload):
        """→ (status, reason | None). Ağ hatasında OSError."""
        req = urllib.request.Request(self.base + path, data=json.dumps(payload, separators=(",", ":")).encode(),
                                     headers={"content-type": "application/json", "user-agent": "kumanda-desktop"},
                                     method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self.context) as r:  # noqa: S310
                body = r.read(4096)
        except urllib.error.HTTPError as e:
            body = e.read(4096)
            try:
                d = json.loads(body or b"{}")
            except ValueError:
                d = {}
            if "status" in d:  # röle APNs'e ulaştı, APNs reddetti
                return int(d.get("status") or 0), d.get("reason") or None
            return e.code, d.get("error") or "Relay"
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            try:  # telemetri: röleye ulaşılamıyor (aynıları sayaçla tek rapor)
                import kumanda_telemetry
                kumanda_telemetry.event("relay", "RelayUnreachable", type(e).__name__)
            except Exception:  # noqa: BLE001
                pass
            raise OSError("RelayUnreachable") from e
        try:
            d = json.loads(body or b"{}")
        except ValueError:
            d = {}
        return int(d.get("status") or 200), d.get("reason") or None

    def close(self):
        pass


# ---------------------------------------------------------------------------
# Gönderici
# ---------------------------------------------------------------------------
class Notification:
    kind = "alert"

    def __init__(self, device, event, dedupe, host, auto=False, seconds=None, expires_in=60, done=None):
        self.device, self.event, self.dedupe, self.host = device, event, dedupe, host
        self.auto, self.seconds, self.expires_in, self.done = auto, seconds, expires_in, done


class ActivityNote:
    """Live Activity gönderimi: `token` etkinliğin güncelleme belirteci (update/end) ya da
    push-to-start belirteci (start)."""
    kind = "activity"

    def __init__(self, device, token, event, state, host="", done=None, alert=False, dismiss_now=False):
        self.device, self.token, self.event, self.state, self.host, self.done = device, token, event, state, host, done
        self.alert = alert
        self.dismiss_now = dismiss_now  # bitişte hemen kaldır (yetim etkinlik: gösterecek son durum yok)


class ApnsSender:
    """Kuyruktan sırayla gönderir. `on_dead_token(token)`: belirteç silinmeli.
    `transport_factory()`: HttpxTransport benzeri nesne (testlerde sahte)."""

    QUEUE_MAX = 100
    RETRY_DELAY = 2.0

    def __init__(self, config, on_dead_token=None, transport_factory=None, clock=time.time, sleep=time.sleep, log=print,
                 relay_factory=None, relay=relay_url):
        self.config = config
        self.on_dead_token = on_dead_token or (lambda token: None)
        self.transport_factory = transport_factory or HttpxTransport
        self.relay = relay  # () → adres | None
        self.relay_factory = relay_factory or RelayTransport
        self.on_dead_activity_token = lambda token: None
        self._relay_t = None
        self.tokens = TokenCache(clock=clock)
        self.clock, self.sleep, self.log = clock, sleep, log
        self.queue = queue.Queue(self.QUEUE_MAX)
        self.last_error = None  # {"status", "reason", "time"}
        self.last_ok = None
        self._transport = None
        self._thread = None
        self._lock = threading.Lock()

    # --- dış arayüz (her iş parçacığından) ---
    def submit(self, note):
        """Bekletmez. Kuyruk doluysa bildirimi bırakır (False)."""
        self._ensure_thread()
        try:
            self.queue.put_nowait(note)
            return True
        except queue.Full:
            self.log("  bildirim: kuyruk dolu, atlandı")
            if note.done:
                note.done({"ok": False, "status": None, "reason": "QueueFull"})
            return False

    def _ensure_thread(self):
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="kumanda-apns", daemon=True)
                self._thread.start()

    def _run(self):
        while True:
            note = self.queue.get()
            try:
                result = self.deliver(note)
            except Exception as e:  # gönderici hiçbir zaman ölmesin
                result = {"ok": False, "status": None, "reason": type(e).__name__}
                self._error(None, type(e).__name__)
            if note.done:
                try:
                    note.done(result)
                except Exception:
                    pass

    # --- tek bildirim (senkron; testler doğrudan çağırır) ---
    def _error(self, status, reason):
        self.last_error = {"status": status, "reason": reason, "time": int(self.clock())}

    def _transport_get(self):
        if self._transport is None:
            self._transport = self.transport_factory()
        return self._transport

    def _transport_reset(self):
        t, self._transport = self._transport, None
        if t is not None:
            try:
                t.close()
            except Exception:
                pass

    def uses_relay(self):
        """Yerel anahtar yoksa ve röle kapatılmadıysa röle kullanılır."""
        return self.config.credentials() is None and self.relay() is not None

    def _relay_request(self, note):
        dev = note.device
        # Android (FCM): röle aynı istekleri `platform: android` ile Firebase'e gönderir; ses uygulamanın kanalında.
        android = {"platform": "android"} if dev.get("platform") == "android" else {}
        if note.kind == "activity":
            body = {**android, "token": note.token, "env": dev.get("env") or "production", "event": note.event,
                    "state": note.state, "host": note.host or ""}
            if getattr(note, "alert", False):
                body["alert"] = True
            if getattr(note, "dismiss_now", False):
                body["dismiss"] = int(self.clock())
            return "/v1/activity", body
        payload = {**android, "token": dev["token"], "env": dev.get("env") or "production", "event": note.event,
                   "auto": bool(note.auto), "host": note.host or "", "dedupe": str(note.dedupe)[:40]}
        if not android:
            payload["sound"] = SOUNDS.get(note.event, "default")
        if note.seconds is not None:
            payload["seconds"] = max(0, min(600, int(note.seconds)))
        return "/v1/notify", payload

    def _direct_request(self, note, creds):
        """→ (url, headers_fn(jwt), body)."""
        dev = note.device
        base = HOSTS.get(dev.get("env"), HOSTS["production"])
        if note.kind == "activity":
            body = build_activity_payload(note.event, note.state, note.host, self.clock(),
                                          alert=getattr(note, "alert", False),
                                          dismiss_now=getattr(note, "dismiss_now", False))
            return (f"{base}/3/device/{note.token}",
                    lambda jwt: build_activity_headers(note.event, dev.get("bundleId"), jwt, self.clock()), body)
        body = build_payload(note.event, note.host, note.auto, note.seconds)
        return (f"{base}/3/device/{dev['token']}",
                lambda jwt: build_headers(note.event, note.dedupe, dev.get("bundleId"), jwt, note.expires_in,
                                          self.clock()), body)

    def deliver(self, note):
        # Android cihazlar yalnızca röle üzerinden (FCM anahtarı rölede); yerel APNs anahtarı onlar için kullanılmaz.
        creds = None if note.device.get("platform") == "android" else self.config.credentials()
        base = None if creds else self.relay()
        if creds is None and base is None:
            return {"ok": False, "status": None, "reason": "NotConfigured"}
        if creds is None:
            if self._relay_t is None or self._relay_t.base != base:
                self._relay_t = self.relay_factory(base)
            path, payload = self._relay_request(note)
            send = lambda force: self._relay_t.post(path, payload)  # noqa: E731
        else:
            key, key_id, team_id = creds
            url, headers_fn, body = self._direct_request(note, creds)
            body = json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode()
            send = lambda force: self._transport_get().post(  # noqa: E731
                url, headers_fn(self.tokens.get(key, key_id, team_id, force=force)), body)
        return self._deliver_with_retry(note, send, via_relay=creds is None)

    def _deliver_with_retry(self, note, send, via_relay):
        dev = note.device
        label = note.event if note.kind == "alert" else f"live activity {note.event}"
        force = False
        for attempt in range(2):  # en fazla bir yeniden deneme
            try:
                status, reason = send(force)
            except OSError as e:
                if not via_relay:
                    self._transport_reset()
                self._error(None, str(e) or "NetworkError")
                if attempt == 1:
                    cause = getattr(e.__cause__, "reason", None) or e.__cause__ or e
                    self.log(f"  bildirim: {'röleye' if via_relay else 'APNs’e'} ulaşılamadı ({cause})")
                if attempt == 0:
                    self.sleep(self.RETRY_DELAY)
                    continue
                return {"ok": False, "status": None, "reason": str(e) or "NetworkError"}
            name = dev.get("name") or "?"
            if status == 200:
                self.last_ok, self.last_error = int(self.clock()), None
                self.log(f"  bildirim: {label} → {name}")
                return {"ok": True, "status": 200, "reason": None}
            if is_dead_token(status, reason):
                if note.kind == "activity" and dev.get("platform") != "android":
                    # etkinlik bitti/belirteç eskidi: cihaz kaydı kalsın (Android'de belirteç cihazın kendisi)
                    self.on_dead_activity_token(note.token)
                    return {"ok": False, "status": status, "reason": reason or "Unregistered", "removed": True}
                self.log(f"  bildirim: {name} cihazı artık geçersiz ({status} {reason}), kaldırıldı")
                self.on_dead_token(dev["token"])
                return {"ok": False, "status": status, "reason": reason or "Unregistered", "removed": True}
            if status == 403:
                self._error(status, reason)
                if via_relay:
                    self.log(f"  bildirim: röle APNs kimlik hatası (403 {reason})")
                    return {"ok": False, "status": status, "reason": reason}
                self.log(f"  bildirim: APNs kimlik hatası (403 {reason}) - Key ID / Team ID / .p8 anahtarını kontrol et")
                if reason == "ExpiredProviderToken" and attempt == 0:
                    force = True
                    continue
                return {"ok": False, "status": status, "reason": reason}
            self._error(status, reason)
            self.log(f"  bildirim: APNs hatası ({status} {reason})")
            if status in (429, 500, 503) and attempt == 0:
                self.sleep(self.RETRY_DELAY)
                continue
            return {"ok": False, "status": status, "reason": reason}
        return {"ok": False, "status": None, "reason": "RetryFailed"}
