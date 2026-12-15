"""Kumanda — bildirim cihaz kayıtları ve gönderim servisi.

iPhone uygulaması APNs cihaz belirtecini, Android uygulaması FCM kayıt belirtecini (`platform: android`; yalnızca
push rölesi üzerinden gönderilir, relay/fcm.ts) `POST /api/push/register` ile kaydeder; kayıtlar veri
klasöründe `push_devices.json` (0600) dosyasında durur. `PushService` olay tespitinden gelen
olayları ilgili cihazlara (olay tercihine göre) APNs göndericisine kuyruklar.

Kimin neyi alacağı uygulamanın durumuna bağlıdır (`POST /api/push/presence`):

| uygulama                                   | gönderilen                                  |
|--------------------------------------------|---------------------------------------------|
| ön planda                                  | hiçbir şey (uygulama kendisi gösterir)       |
| arka planda, Live Activity açık            | yalnızca Live Activity (Dynamic Island)      |
| arka planda, Live Activity kapalı          | yalnızca bildirim                            |
| kapalı / bilinmiyor / PRESENCE_LEASE aşıldı | hiçbir şey                                 |
| durumunu hiç bildirmemiş (eski uygulama)   | eskisi gibi: bildirim + Live Activity       |

iOS, kaydırılıp kapatılan (askıdaki) uygulamaya haber vermez; bu yüzden "arka planda" durumu
PRESENCE_LEASE süresi sonra kendiliğinden düşer. Uygulama her öne gelişinde durumu yeniler.
"""

import hashlib
import json
import os
import re
import threading
import time

import kumanda_apns as apns
from kumanda_push_events import EVENTS, OPT_IN_EVENTS, READY_CHECK_TTL

DEVICES_NAME = "push_devices.json"
TOKEN_RE = re.compile(r"^[0-9a-f]{64,512}$")  # Apple: length varies (simulator: 128 bytes)
FCM_TOKEN_RE = re.compile(r"^[A-Za-z0-9_:\-]{100,4096}$")  # Firebase: büyük/küçük harf duyarlı, biçimi belgelenmemiş
PLATFORMS = ("ios", "android")
BUNDLE_RE = re.compile(r"^[A-Za-z0-9.\-]{1,155}$")
MAX_DEVICES = 20
APP_STATES = ("foreground", "background", "closed")
PRESENCE_LEASE = 6 * 3600  # sn: arka plana geçtikten bu kadar sonra uygulama kapanmış sayılır
DEFAULT_BUNDLE = "com.duhanayan.kumanda"


class RegistrationError(ValueError):
    def __init__(self, field):
        super().__init__(field)
        self.field = field


def device_id(token):
    """Belirteci açığa çıkarmadan cihazı anmak için kısa kimlik (masaüstü listesi)."""
    return hashlib.sha256(token.encode()).hexdigest()[:12]


def normalize_token(raw):
    """Gelen belirteç: boşluklar atılır; APNs (onaltılık) belirteci küçük harfe çevrilir, FCM'inki olduğu gibi kalır."""
    token = str(raw or "").strip().replace(" ", "")
    return token.lower() if re.fullmatch(r"[0-9a-fA-F]+", token) else token


def valid_token(dev):
    """Kayıttaki belirteç platformuna uygun mu (dosyadan okurken)."""
    token = str(dev.get("token", ""))
    return bool(FCM_TOKEN_RE.match(token) if dev.get("platform") == "android" else TOKEN_RE.match(token))


def normalize_registration(body):
    """İstek gövdesini doğrular → kayıt. Hatalıysa RegistrationError(alan)."""
    if not isinstance(body, dict):
        raise RegistrationError("body")
    platform = body.get("platform")
    if platform not in PLATFORMS:
        raise RegistrationError("platform")
    android = platform == "android"
    token = normalize_token(body.get("token"))
    if not (FCM_TOKEN_RE if android else TOKEN_RE).match(token):
        raise RegistrationError("token")
    # FCM'de ortam yok: Android kaydı her zaman "production".
    env = "production" if android else (body.get("env") or "production")
    if env not in apns.HOSTS:
        raise RegistrationError("env")
    bundle = body.get("bundleId") or DEFAULT_BUNDLE
    if not isinstance(bundle, str) or not BUNDLE_RE.match(bundle):
        raise RegistrationError("bundleId")
    raw_events = body.get("events")
    if raw_events is None:
        raw_events = {}
    if not isinstance(raw_events, dict):
        raise RegistrationError("events")
    events = {e: bool(raw_events.get(e, e not in OPT_IN_EVENTS)) for e in EVENTS}
    name = body.get("name")
    name = str(name).strip()[:64] if name else ""
    reg = {"platform": platform, "token": token, "env": env, "bundleId": bundle, "events": events, "name": name,
           "liveActivity": body.get("liveActivity", True) is not False}
    state = body.get("appState")
    if state is not None:
        if state not in APP_STATES:
            raise RegistrationError("appState")
        reg["appState"] = state
    # Live Activity belirteçleri (isteğe bağlı): etkinliğin güncelleme belirteci ve push-to-start (iOS 17.2+)
    # Android'de ayrı belirteç yok: süren bildirim (Live Activity karşılığı) cihaz belirtecine gider.
    for field in ("activityToken", "activityStartToken"):
        raw = None if android else body.get(field)
        if raw in (None, ""):
            reg[field] = ""
            continue
        val = str(raw).strip().lower().replace(" ", "")
        if not TOKEN_RE.match(val):
            raise RegistrationError(field)
        reg[field] = val
    return reg


# Live Activity aşaması → yerine geçecek uyarı bildirimi (etkinlik gönderilemezse)
ACTIVITY_FALLBACK = {"found": "ready_check", "ban": "ban_turn", "pick": "pick_turn", "started": "game_start"}


class DeviceRegistry:
    def __init__(self, data_dir, clock=time.time):
        self.path = os.path.join(data_dir, DEVICES_NAME)
        self.data_dir = data_dir
        self.clock = clock
        self._lock = threading.Lock()
        self._devices = self._load()

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
            devs = d.get("devices") if isinstance(d, dict) else None
            return [x for x in devs or [] if isinstance(x, dict) and valid_token(x)]
        except (OSError, ValueError):
            return []

    def _save(self):
        os.makedirs(self.data_dir, exist_ok=True)
        apns._private_write(self.path, json.dumps({"devices": self._devices}, indent=2, ensure_ascii=False).encode())

    def all(self):
        with self._lock:
            return [dict(d) for d in self._devices]

    def __len__(self):
        with self._lock:
            return len(self._devices)

    def register(self, reg, exclusive=False):
        """Aynı belirteç yeniden kaydolursa günceller. En eski kayıt MAX_DEVICES aşılınca düşer.
        `exclusive`: bilgisayara aynı anda tek telefon bağlıdır; diğer kayıtlar (eski telefonlar, aynı telefonun
        yeniden kurulumdan kalan belirteçleri) silinir. Silinen kayıt sayısını döner."""
        now = int(self.clock())
        if "appState" in reg:
            reg = {**reg, "appStateAt": now}
        with self._lock:
            dropped = 0
            if exclusive:
                keep = [d for d in self._devices if d["token"] == reg["token"]]
                dropped = len(self._devices) - len(keep)
                self._devices = keep
            old = next((d for d in self._devices if d["token"] == reg["token"]), None)
            if old:
                old.update(reg, updatedAt=now)
            else:
                self._devices.append({**reg, "registeredAt": now, "updatedAt": now})
                self._devices.sort(key=lambda d: d.get("updatedAt", 0))
                del self._devices[:-MAX_DEVICES]
            self._save()
            return dropped

    def set_presence(self, token, state, live_activity=None):
        """Uygulama ön plana / arka plana geçti ya da kapandı. Kayıt yoksa False."""
        if state not in APP_STATES:
            raise RegistrationError("appState")
        now = int(self.clock())
        with self._lock:
            dev = next((d for d in self._devices if d["token"] == token), None)
            if dev is None:
                return False
            dev["appState"], dev["appStateAt"] = state, now
            if live_activity is not None:
                dev["liveActivity"] = bool(live_activity)
            self._save()
            return True

    def clear_activity_token(self, token):
        """Biten/eskiyen etkinlik belirtecini kayıtlardan siler."""
        with self._lock:
            changed = False
            for d in self._devices:
                if d.get("activityToken") == token:
                    d["activityToken"] = ""
                    changed = True
            if changed:
                self._save()
            return changed

    def clear(self):
        """Tüm kayıtları siler (telefonun bağlantısı kesildi / erişim kodu yenilendi). Silinen sayı."""
        with self._lock:
            n = len(self._devices)
            if n:
                self._devices = []
                self._save()
            return n

    def remove(self, token=None, dev_id=None):
        with self._lock:
            before = len(self._devices)
            self._devices = [d for d in self._devices
                             if not (d["token"] == token or (dev_id and device_id(d["token"]) == dev_id))]
            changed = len(self._devices) != before
            if changed:
                self._save()
            return changed


class PushService:
    """Kayıtlar + APNs yapılandırması + gönderici. Sunucuda tek örnek."""

    def __init__(self, data_dir, host_fn=lambda: None, transport_factory=None, log=print, **sender_kw):
        self.config = apns.ApnsConfig(data_dir)
        self.devices = DeviceRegistry(data_dir)
        self.host_fn = host_fn
        self.log = log
        self.sender = apns.ApnsSender(self.config, on_dead_token=self._dead_token,
                                      transport_factory=transport_factory, log=log, **sender_kw)
        self.sender.on_dead_activity_token = self.devices.clear_activity_token
        self._started = set()  # bu döngüde push-to-start gönderilen cihazlar (belirteç)
        self._android_live = set()  # bu döngüde süren bildirimi gösterilen Android cihazlar (belirteç)
        self._activity_phase = None  # son gönderilen Live Activity aşaması (uyarıyı bir kez vermek için)
        self._activity_last = None  # son gönderilen içerik (eski uygulamaya "oyun başladı" yerine bu gider)

    def _dead_token(self, token):
        self.devices.remove(token=token)

    def delivery(self, dev, now=None):
        """Bu cihaza ne gönderilir: "activity" (Live Activity), "alert" (bildirim), "both" ya da None.

        Uygulama durumunu hiç bildirmemiş cihaz (1.6.0 ve öncesi uygulama) eski davranışı korur: bildirim her
        zaman, Live Activity açık ve belirteci varsa o da ("both")."""
        la = dev.get("liveActivity") is not False and (
            dev.get("platform") == "android" or bool(dev.get("activityToken") or dev.get("activityStartToken")))
        if "appState" not in dev:
            return "both" if la else "alert"
        now = self.devices.clock() if now is None else now
        if dev.get("appState") != "background" or now - (dev.get("appStateAt") or 0) > PRESENCE_LEASE:
            return None
        return "activity" if la else "alert"

    # --- durum ---
    def local_key(self):
        """Geliştiricinin kendi APNs anahtarı kayıtlı ve bağımlılıklar kurulu."""
        return not apns.deps_missing() and self.config.is_set()

    def configured(self):
        """Gönderim mümkün: yerel anahtar ya da Kumanda push rölesi."""
        return self.local_key() or self.sender.relay() is not None

    def configured_for(self, reg):
        """Bu kayda gönderilebilir mi: Android yalnızca röleyle (FCM), iOS röle ya da yerel APNs anahtarıyla."""
        if reg.get("platform") == "android":
            return self.sender.relay() is not None
        return self.configured()

    def active(self):
        """Olay tespiti çalışmalı mı (gönderilecek biri var mı)?"""
        return len(self.devices) > 0 and self.configured()

    def public_status(self):
        """GET /api/push/status (telefon): belirteç yok."""
        return {"configured": self.configured(),
                "devices": [{"name": d.get("name") or "", "platform": d["platform"], "events": d["events"]}
                            for d in self.devices.all()]}

    def desktop_status(self):
        """Masaüstü penceresi: anahtar içeriği değil sadece kimlikler."""
        return {
            "configured": self.configured(),
            "via": "key" if self.local_key() else ("relay" if self.configured() else None),
            "depsMissing": apns.deps_missing(),
            **self.config.summary(),
            "devices": [{"id": device_id(d["token"]), "name": d.get("name") or "", "platform": d["platform"],
                         "env": d["env"], "events": d["events"], "updatedAt": d.get("updatedAt"),
                         # Telefonda canlı etkinlikler kapalıysa (uygulama bildirir) belirteç olsa da kapalı.
                         "liveActivity": d.get("liveActivity") is not False
                         and bool(d.get("activityToken") or d.get("activityStartToken"))}
                        for d in self.devices.all()],
            "lastError": self.sender.last_error,
            "lastOk": self.sender.last_ok,
        }

    # --- gönderim ---
    def notify(self, ev):
        """Tespit edilen olayı isteyen cihazlara kuyruklar (bekletmez). Kuyruklanan sayı."""
        if not self.configured():
            return 0
        host = self.host_fn()
        n = 0
        for dev in self.devices.all():
            if not dev["events"].get(ev["event"], True) or self.delivery(dev) not in ("alert", "both"):
                continue
            self.sender.submit(apns.Notification(dev, ev["event"], ev["dedupe"], host, auto=ev.get("auto"),
                                                 seconds=ev.get("seconds"), expires_in=ev.get("expiresIn") or 30))
            n += 1
        if n:
            self.log(f"  bildirim: {ev['event']}{' (otomatik)' if ev.get('auto') else ''} → {n} cihaz")
        return n

    def send_test(self, timeout=15.0):
        """PUSH_TEST'i tüm cihazlara gönderir ve sonuçları bekler (HTTP iş parçacığında çağrılır)."""
        devs = self.devices.all()
        results, lock, done = [], threading.Lock(), threading.Event()
        if not devs:
            return results

        def finish(dev):
            def cb(res):
                with lock:
                    results.append({"id": device_id(dev["token"]), "name": dev.get("name") or "", **res})
                    if len(results) == len(devs):
                        done.set()
            return cb

        host = self.host_fn()
        stamp = str(int(time.time()))
        for dev in devs:
            self.sender.submit(apns.Notification(dev, apns.TEST_EVENT, stamp, host,
                                                 expires_in=apns.TEST_TTL, done=finish(dev)))
        done.wait(timeout)
        with lock:
            out = list(results)
        seen = {r["id"] for r in out}
        out += [{"id": device_id(d["token"]), "name": d.get("name") or "", "ok": False, "status": None,
                 "reason": "Timeout"} for d in devs if device_id(d["token"]) not in seen]
        return out

    # --- Live Activity ---
    def activity_wanted(self):
        """Live Activity alacak ya da bitirilmesi gereken etkinliği olan bir cihaz var mı?"""
        return bool(self._android_live) or any(
            d.get("activityToken") or self.delivery(d) in ("activity", "both") for d in self.devices.all())

    def _fallback(self, dev, state, host):
        """Uyarılı etkinlik gönderimi başarısız olursa (belirteç eskimiş, röle reddetti, ağ) aynı olayın
        bildirimini gönderen geri çağrı: oyuncu maç bulunduğunu / sırasını yine öğrensin."""
        event = ACTIVITY_FALLBACK.get((state or {}).get("phase"))
        if not event or not dev["events"].get(event, True):
            return None

        def done(result):
            if result.get("ok"):
                return
            deadline = state.get("deadline")
            secs = max(0, int(deadline - self.devices.clock())) if isinstance(deadline, (int, float)) else None
            self.log(f"  bildirim: Live Activity gönderilemedi, yerine {event} bildirimi")
            self.sender.submit(apns.Notification(
                dev, event, f"la-{state.get('since')}-{deadline}", host, auto=state.get("auto"),
                seconds=None if event == "ready_check" else secs,
                expires_in=READY_CHECK_TTL if event == "ready_check" else 30))
        return done
    def end_orphan_activities(self, now=None):
        """Bu çalışmanın bilmediği etkinlikleri bitirir: etkinlik gerektirmeyen bir aşamadayken hâlâ güncelleme
        belirteci kayıtlı cihaz (masaüstü yeniden başladı, bitiş gönderilemedi...). Yoksa telefondaki etkinlik
        saatlerce sayıp durur. Belirteç silinir: her etkinlik için bir kez. Kuyruklanan sayı."""
        if not self.configured():
            return 0
        t = int(self.devices.clock() if now is None else now)
        state = {"phase": "queue", "since": t, "queue": "", "champion": "", "auto": False}
        n = 0
        for dev in self.devices.all():
            tok = dev.get("activityToken")
            if not tok:
                continue
            self.sender.submit(apns.ActivityNote(dev, tok, "end", state, self.host_fn() or "", dismiss_now=True))
            self.devices.clear_activity_token(tok)
            n += 1
        return n

    def activity(self, change):
        """ActivityTracker çıktısını (("update"|"end", state)) cihazlara iletir. Kuyruklanan sayı.
        Güncelleme belirteci olan cihaza update/end; olmayana (iOS 17.2+) bir kez push-to-start."""
        if not change or not self.configured():
            return 0
        kind, state = change
        host = self.host_fn() or ""
        # Oyuncuyu bekleyen aşamaya (maç bulundu, ban/pick sırası) yeni geçildiyse etkinlik "uyarı" ile güncellenir.
        phase = (state or {}).get("phase") if kind != "end" else None
        alert = phase in apns.ACTIVITY_ALERTS and phase != self._activity_phase
        self._activity_phase = phase
        started = kind == "end" and (state or {}).get("phase") == "started"
        last = self._activity_last
        self._activity_last = dict(state) if kind == "update" and state else None
        n = 0
        for dev in self.devices.all():
            if dev.get("platform") == "android":
                n += self._activity_android(dev, kind, state, host, alert, started)
                continue
            # Bitiş her zaman gider (eski etkinlik ekranda kalmasın); başlatma / güncelleme yalnızca arka plandaki,
            # Live Activity'si açık cihaza.
            if kind != "end" and self.delivery(dev) not in ("activity", "both"):
                continue
            tok, start_tok = dev.get("activityToken"), dev.get("activityStartToken")
            done = self._fallback(dev, state, host) if alert and not started else None
            if tok and started:
                # Oyun başladı. Durumunu bildirmeyen eski uygulama (1.6.0) bu aşamayı bilmez: son içerikle biter.
                # Arka plandaki cihaza önce uyarılı güncelleme (bitişte uyarı verilemez), sonra bitiş; öndeki
                # uygulama bunu kendisi gösterir.
                if "appState" not in dev:
                    self.sender.submit(apns.ActivityNote(dev, tok, "end", last or state, host))
                else:
                    if self.delivery(dev) in ("activity", "both"):
                        self.sender.submit(apns.ActivityNote(dev, tok, "update", state, host, alert=True,
                                                             done=self._fallback(dev, state, host)))
                    self.sender.submit(apns.ActivityNote(dev, tok, "end", state, host))
                self.devices.clear_activity_token(tok)
                n += 1
            elif tok:
                self.sender.submit(apns.ActivityNote(dev, tok, kind, state, host, alert=alert, done=done))
                if kind == "end":
                    self.devices.clear_activity_token(tok)
                n += 1
            elif kind == "update" and start_tok and dev["token"] not in self._started:
                self._started.add(dev["token"])
                self.sender.submit(apns.ActivityNote(dev, start_tok, "start", state, host, alert=alert, done=done))
                n += 1
        if kind == "end":
            self._started.clear()
            self._android_live.clear()
        return n

    def _activity_android(self, dev, kind, state, host, alert, started):
        """Android: iOS'taki Live Activity yerine uygulamanın süren bildirimi, cihaz belirtecine (FCM). Belirteç
        başına güncelleme her seferinde gider (push-to-start yok); bitiş yalnızca bu döngüde güncelleme almış
        cihaza. Kuyruklanan sayı."""
        tok = dev["token"]
        wanted = self.delivery(dev) in ("activity", "both")
        if kind == "update" and wanted:
            done = self._fallback(dev, state, host) if alert else None
            self.sender.submit(apns.ActivityNote(dev, tok, "update", state, host, alert=alert, done=done))
            self._android_live.add(tok)
            return 1
        if kind == "end" and tok in self._android_live:
            if started and wanted:
                # Oyun başladı: önce uyarılı güncelleme ("Oyun başladı" sesi), sonra bitiş (bildirim 1 dk kalır).
                self.sender.submit(apns.ActivityNote(dev, tok, "update", state, host, alert=True,
                                                     done=self._fallback(dev, state, host)))
            self.sender.submit(apns.ActivityNote(dev, tok, "end", state, host))
            return 1
        return 0
