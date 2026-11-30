"""Kumanda — bildirim cihaz kayıtları ve gönderim servisi.

iPhone uygulaması APNs cihaz belirtecini `POST /api/push/register` ile kaydeder; kayıtlar veri
klasöründe `push_devices.json` (0600) dosyasında durur. `PushService` olay tespitinden gelen
olayları ilgili cihazlara (olay tercihine göre) APNs göndericisine kuyruklar.
"""

import hashlib
import json
import os
import re
import threading
import time

import kumanda_apns as apns
from kumanda_push_events import EVENTS

DEVICES_NAME = "push_devices.json"
TOKEN_RE = re.compile(r"^[0-9a-f]{64,200}$")
BUNDLE_RE = re.compile(r"^[A-Za-z0-9.\-]{1,155}$")
MAX_DEVICES = 20
DEFAULT_BUNDLE = "com.duhanayan.kumanda"


class RegistrationError(ValueError):
    def __init__(self, field):
        super().__init__(field)
        self.field = field


def device_id(token):
    """Belirteci açığa çıkarmadan cihazı anmak için kısa kimlik (masaüstü listesi)."""
    return hashlib.sha256(token.encode()).hexdigest()[:12]


def normalize_registration(body):
    """İstek gövdesini doğrular → kayıt. Hatalıysa RegistrationError(alan)."""
    if not isinstance(body, dict):
        raise RegistrationError("body")
    platform = body.get("platform")
    if platform != "ios":
        raise RegistrationError("platform")
    token = str(body.get("token") or "").strip().lower().replace(" ", "")
    if not TOKEN_RE.match(token):
        raise RegistrationError("token")
    env = body.get("env") or "production"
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
    events = {e: bool(raw_events.get(e, True)) for e in EVENTS}
    name = body.get("name")
    name = str(name).strip()[:64] if name else ""
    return {"platform": platform, "token": token, "env": env, "bundleId": bundle, "events": events, "name": name}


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
            return [x for x in devs or [] if isinstance(x, dict) and TOKEN_RE.match(str(x.get("token", "")))]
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

    def register(self, reg):
        """Aynı belirteç yeniden kaydolursa günceller. En eski kayıt MAX_DEVICES aşılınca düşer."""
        now = int(self.clock())
        with self._lock:
            old = next((d for d in self._devices if d["token"] == reg["token"]), None)
            if old:
                old.update(reg, updatedAt=now)
            else:
                self._devices.append({**reg, "registeredAt": now, "updatedAt": now})
                self._devices.sort(key=lambda d: d.get("updatedAt", 0))
                del self._devices[:-MAX_DEVICES]
            self._save()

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

    def __init__(self, data_dir, host_fn=lambda: None, transport_factory=None, log=print):
        self.config = apns.ApnsConfig(data_dir)
        self.devices = DeviceRegistry(data_dir)
        self.host_fn = host_fn
        self.log = log
        self.sender = apns.ApnsSender(self.config, on_dead_token=self._dead_token,
                                      transport_factory=transport_factory, log=log)

    def _dead_token(self, token):
        self.devices.remove(token=token)

    # --- durum ---
    def configured(self):
        """APNs anahtarı kayıtlı ve bağımlılıklar kurulu."""
        return not apns.deps_missing() and self.config.is_set()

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
            "depsMissing": apns.deps_missing(),
            **self.config.summary(),
            "devices": [{"id": device_id(d["token"]), "name": d.get("name") or "", "platform": d["platform"],
                         "env": d["env"], "events": d["events"], "updatedAt": d.get("updatedAt")}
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
            if not dev["events"].get(ev["event"], True):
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
