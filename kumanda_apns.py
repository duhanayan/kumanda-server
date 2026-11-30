"""Kumanda — Apple Push Notification service (APNs) gönderici.

- Kimlik: .p8 anahtarıyla ES256 JWT (token tabanlı), 45 dk önbellekli (Apple: 20–60 dk).
- Taşıma: HTTP/2 (httpx[http2]); cihazın `env`ine göre api.sandbox.push.apple.com veya api.push.apple.com.
- Gönderim arka planda tek bir iş parçacığında, sırayla ve zaman aşımlı yapılır; LCU döngüsünü hiç bekletmez.

Bağımlılıklar (httpx[http2], cryptography) isteğe bağlıdır: yoksa `deps_missing()` eksikleri
söyler ve bildirim "yapılandırılmamış" sayılır; `python3 server.py` yine açılır.

Özel anahtarın içeriği hiçbir zaman loglanmaz, API'de dönmez.
"""

import base64
import functools
import importlib.util
import json
import os
import queue
import re
import threading
import time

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
}
CATEGORIES = {"ready_check": "READY_CHECK", "ban_turn": "TURN", "pick_turn": "TURN"}
TEST_EVENT = "push_test"
TEST_TTL = 5 * 60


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
        "sound": "default",
        "interruption-level": "active" if event == TEST_EVENT else "time-sensitive",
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
        Hata: ConfigError(code) — PUSH_BAD_IDS, PUSH_BAD_KEY_FILE, PUSH_NEED_KEY_FILE, PUSH_DEPS_MISSING."""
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


# ---------------------------------------------------------------------------
# Gönderici
# ---------------------------------------------------------------------------
class Notification:
    def __init__(self, device, event, dedupe, host, auto=False, seconds=None, expires_in=60, done=None):
        self.device, self.event, self.dedupe, self.host = device, event, dedupe, host
        self.auto, self.seconds, self.expires_in, self.done = auto, seconds, expires_in, done


class ApnsSender:
    """Kuyruktan sırayla gönderir. `on_dead_token(token)`: belirteç silinmeli.
    `transport_factory()`: HttpxTransport benzeri nesne (testlerde sahte)."""

    QUEUE_MAX = 100
    RETRY_DELAY = 2.0

    def __init__(self, config, on_dead_token=None, transport_factory=None, clock=time.time, sleep=time.sleep, log=print):
        self.config = config
        self.on_dead_token = on_dead_token or (lambda token: None)
        self.transport_factory = transport_factory or HttpxTransport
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

    def deliver(self, note):
        creds = self.config.credentials()
        if creds is None:
            return {"ok": False, "status": None, "reason": "NotConfigured"}
        key, key_id, team_id = creds
        dev = note.device
        url = f"{HOSTS.get(dev.get('env'), HOSTS['production'])}/3/device/{dev['token']}"
        body = json.dumps(build_payload(note.event, note.host, note.auto, note.seconds),
                          separators=(",", ":"), ensure_ascii=False).encode()
        force = False
        for attempt in range(2):  # en fazla bir yeniden deneme
            jwt = self.tokens.get(key, key_id, team_id, force=force)
            headers = build_headers(note.event, note.dedupe, dev.get("bundleId"), jwt, note.expires_in, self.clock())
            try:
                status, reason = self._transport_get().post(url, headers, body)
            except OSError as e:
                self._transport_reset()
                self._error(None, str(e) or "NetworkError")
                if attempt == 0:
                    self.sleep(self.RETRY_DELAY)
                    continue
                return {"ok": False, "status": None, "reason": str(e) or "NetworkError"}
            name = dev.get("name") or "?"
            if status == 200:
                self.last_ok, self.last_error = int(self.clock()), None
                self.log(f"  bildirim: {note.event} → {name}")
                return {"ok": True, "status": 200, "reason": None}
            if is_dead_token(status, reason):
                self.log(f"  bildirim: {name} cihazı artık geçersiz ({status} {reason}), kaldırıldı")
                self.on_dead_token(dev["token"])
                return {"ok": False, "status": status, "reason": reason or "Unregistered", "removed": True}
            if status == 403:
                self._error(status, reason)
                self.log(f"  bildirim: APNs kimlik hatası (403 {reason}) — Key ID / Team ID / .p8 anahtarını kontrol et")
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
