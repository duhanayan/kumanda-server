"""League Remote - push device registrations and the sending service.

The iPhone app registers its APNs device token, the Android app its FCM registration token (`platform: android`;
sent only through the push relay, relay/fcm.ts) with `POST /api/push/register`; registrations live in
`push_devices.json` (0600) in the data folder. `PushService` queues the events from event detection
to the matching devices (by event preference) on the APNs sender.

Who gets what depends on the app's state (`POST /api/push/presence`):

| app                                        | sent                                        |
|--------------------------------------------|---------------------------------------------|
| foreground                                 | nothing (the app shows it itself)           |
| background, Live Activity on               | Live Activity only (Dynamic Island); also   |
|                                            | the notification until the phone confirms   |
|                                            | a running activity (update token)           |
| background, Live Activity off              | notification only                           |
| closed / unknown / PRESENCE_LEASE expired  | nothing                                     |
| never reported its state (old app)         | as before: notification + Live Activity     |

iOS does not notify an app that is swiped away (suspended), so the "background" state expires by itself
after PRESENCE_LEASE. The app renews its state every time it comes to the foreground.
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
FCM_TOKEN_RE = re.compile(r"^[A-Za-z0-9_:\-]{100,4096}$")  # Firebase: case-sensitive, format undocumented
PLATFORMS = ("ios", "android")
BUNDLE_RE = re.compile(r"^[A-Za-z0-9.\-]{1,155}$")
MAX_DEVICES = 20
APP_STATES = ("foreground", "background", "closed")
PRESENCE_LEASE = 6 * 3600  # s: this long after going to background the app counts as closed
DEFAULT_BUNDLE = "com.duhanayan.kumanda"


class RegistrationError(ValueError):
    def __init__(self, field):
        super().__init__(field)
        self.field = field


def device_id(token):
    """A short id to name the device without exposing the token (desktop list)."""
    return hashlib.sha256(token.encode()).hexdigest()[:12]


def normalize_token(raw):
    """Incoming token: spaces removed; an APNs (hex) token is lowercased, an FCM token stays as is."""
    token = str(raw or "").strip().replace(" ", "")
    return token.lower() if re.fullmatch(r"[0-9a-fA-F]+", token) else token


def valid_token(dev):
    """Whether the stored token fits its platform (when reading from file)."""
    token = str(dev.get("token", ""))
    return bool(FCM_TOKEN_RE.match(token) if dev.get("platform") == "android" else TOKEN_RE.match(token))


def normalize_registration(body):
    """Validates the request body → registration. RegistrationError(field) if invalid."""
    if not isinstance(body, dict):
        raise RegistrationError("body")
    platform = body.get("platform")
    if platform not in PLATFORMS:
        raise RegistrationError("platform")
    android = platform == "android"
    token = normalize_token(body.get("token"))
    if not (FCM_TOKEN_RE if android else TOKEN_RE).match(token):
        raise RegistrationError("token")
    # FCM has no environments: Android registrations are always "production".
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
           "liveActivity": body.get("liveActivity", True) is not False,
           # The app knows the Live Activity phase "loading" (app 1.7.3 and later say so). An older widget shows a
           # phase it does not know as "Champion select", so it never gets that phase.
           "loadingPhase": body.get("loadingPhase") is True}
    state = body.get("appState")
    if state is not None:
        if state not in APP_STATES:
            raise RegistrationError("appState")
        reg["appState"] = state
    # Live Activity tokens (optional): the activity's update token and push-to-start (iOS 17.2+)
    # Android has no separate token: the ongoing notification (Live Activity equivalent) goes to the device token.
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


# Live Activity phase → fallback alert notification (if the activity cannot be sent)
# s: on an iPhone the end of the activity follows the alerting "Game started" update this much later. An ended activity
# leaves the Dynamic Island at once, so with both sent together the alert closed before it could be read.
STARTED_END_DELAY = 3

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
        """Updates if the same token registers again. The oldest entry drops past MAX_DEVICES.
        `exclusive`: only one phone is connected to the computer at a time; other entries (old phones, tokens left
        from a reinstall of the same phone) are removed. Returns the number removed."""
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
        """The app went to foreground / background or closed. False if not registered."""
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
        """Removes an ended/stale activity token from the registrations."""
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
        """Removes all registrations (phone disconnected / access key renewed). Returns the number removed."""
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


def _later(seconds, fn):
    t = threading.Timer(seconds, fn)
    t.daemon = True
    t.start()


class PushService:
    """Registrations + APNs config + sender. A single instance in the server."""

    def __init__(self, data_dir, host_fn=lambda: None, transport_factory=None, log=print, **sender_kw):
        self.config = apns.ApnsConfig(data_dir)
        self.devices = DeviceRegistry(data_dir)
        self.host_fn = host_fn
        self.log = log
        self.sender = apns.ApnsSender(self.config, on_dead_token=self._dead_token,
                                      transport_factory=transport_factory, log=log, **sender_kw)
        self.sender.on_dead_activity_token = self.devices.clear_activity_token
        self.later = _later  # (seconds, function): runs it after the wait; tests put a direct call here
        self._started = set()  # devices sent a push-to-start in this cycle (token)
        self._android_live = set()  # Android devices showing the ongoing notification in this cycle (token)
        self._activity_phase = None  # last Live Activity phase sent (to alert only once)
        self._activity_last = None  # last content sent (old apps get this instead of "game started")

    def _dead_token(self, token):
        self.devices.remove(token=token)

    def delivery(self, dev, now=None):
        """What this device gets: "activity" (Live Activity), "alert" (notification), "both" or None.

        A device that never reported its app state (app 1.6.0 and older) keeps the old behavior: always the
        notification, plus the Live Activity if it is on and has a token ("both")."""
        la = dev.get("liveActivity") is not False and (
            dev.get("platform") == "android" or bool(dev.get("activityToken") or dev.get("activityStartToken")))
        if "appState" not in dev:
            return "both" if la else "alert"
        now = self.devices.clock() if now is None else now
        if dev.get("appState") != "background" or now - (dev.get("appStateAt") or 0) > PRESENCE_LEASE:
            return None
        return "activity" if la else "alert"

    def alert_wanted(self, dev, now=None):
        """Does this device get the notification for an event? Also when it should get a Live Activity but none is
        confirmed running on the phone (no update token yet): a push-to-start can be dropped by iOS without an
        error (seen on an iPhone 11, iOS 18), and an app in the background may not get to report the new token.
        Without this the player would get nothing for match found / their turn."""
        kind = self.delivery(dev, now)
        if kind in ("alert", "both"):
            return True
        return kind == "activity" and dev.get("platform") != "android" and not dev.get("activityToken")

    # --- status ---
    def local_key(self):
        """The developer's own APNs key is saved and the dependencies are installed."""
        return not apns.deps_missing() and self.config.is_set()

    def configured(self):
        """Sending is possible: a local key or the League Remote push relay."""
        return self.local_key() or self.sender.relay() is not None

    def configured_for(self, reg):
        """Can this registration be reached: Android only via the relay (FCM), iOS via the relay or a local APNs key."""
        if reg.get("platform") == "android":
            return self.sender.relay() is not None
        return self.configured()

    def active(self):
        """Should event detection run (is there anyone to send to)?"""
        return len(self.devices) > 0 and self.configured()

    def public_status(self):
        """GET /api/push/status (phone): no tokens."""
        return {"configured": self.configured(),
                "devices": [{"name": d.get("name") or "", "platform": d["platform"], "events": d["events"]}
                            for d in self.devices.all()]}

    def desktop_status(self):
        """Desktop window: only ids, never the key content."""
        return {
            "configured": self.configured(),
            "via": "key" if self.local_key() else ("relay" if self.configured() else None),
            "depsMissing": apns.deps_missing(),
            **self.config.summary(),
            "devices": [{"id": device_id(d["token"]), "name": d.get("name") or "", "platform": d["platform"],
                         "env": d["env"], "events": d["events"], "updatedAt": d.get("updatedAt"),
                         # Off if Live Activities are off on the phone (the app reports it), even with a token.
                         "liveActivity": d.get("liveActivity") is not False
                         and bool(d.get("activityToken") or d.get("activityStartToken"))}
                        for d in self.devices.all()],
            "lastError": self.sender.last_error,
            "lastOk": self.sender.last_ok,
        }

    # --- sending ---
    def notify(self, ev):
        """Queues a detected event for the devices that want it (non-blocking). Returns the number queued."""
        if not self.configured():
            return 0
        host = self.host_fn()
        n = 0
        for dev in self.devices.all():
            if not dev["events"].get(ev["event"], True) or not self.alert_wanted(dev):
                continue
            self.sender.submit(apns.Notification(dev, ev["event"], ev["dedupe"], host, auto=ev.get("auto"),
                                                 seconds=ev.get("seconds"), expires_in=ev.get("expiresIn") or 30))
            n += 1
        if n:
            self.log(f"  push: {ev['event']}{' (auto)' if ev.get('auto') else ''} → {n} devices")
        return n

    def send_test(self, timeout=15.0):
        """Sends PUSH_TEST to all devices and waits for the results (called on the HTTP thread)."""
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
        """Is there a device that will get a Live Activity or has one that must be ended?"""
        return bool(self._android_live) or any(
            d.get("activityToken") or self.delivery(d) in ("activity", "both") for d in self.devices.all())

    def _fallback(self, dev, state, host):
        """Callback that sends the same event as a notification if an alerting activity send fails (stale token,
        relay rejected, network): the player still learns about the match found / their turn."""
        event = ACTIVITY_FALLBACK.get((state or {}).get("phase"))
        if not event or not dev["events"].get(event, True):
            return None

        def done(result):
            if result.get("ok"):
                return
            deadline = state.get("deadline")
            secs = max(0, int(deadline - self.devices.clock())) if isinstance(deadline, (int, float)) else None
            self.log(f"  push: Live Activity failed, sending {event} notification instead")
            self.sender.submit(apns.Notification(
                dev, event, f"la-{state.get('since')}-{deadline}", host, auto=state.get("auto"),
                seconds=None if event == "ready_check" else secs,
                expires_in=READY_CHECK_TTL if event == "ready_check" else 30))
        return done
    def end_orphan_activities(self, now=None):
        """Ends activities this run does not know about: a device that still has an update token while in a phase that
        needs no activity (desktop restarted, end failed to send...). Otherwise the phone's activity keeps counting
        for hours. The token is removed: once per activity. Returns the number queued."""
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
        """Forwards ActivityTracker output (("update"|"end", state)) to devices. Returns the number queued.
        update/end to devices with an update token; one push-to-start (iOS 17.2+) to those without."""
        if not change or not self.configured():
            return 0
        kind, state = change
        host = self.host_fn() or ""
        # On entering a phase that waits for the player (match found, ban/pick turn) the update carries an alert.
        phase = (state or {}).get("phase") if kind != "end" else None
        alert = phase in apns.ACTIVITY_ALERTS and phase != self._activity_phase
        # Another phase than the one on the phone's screen must not wait (priority 10 / FCM HIGH); a timer that
        # moved inside the same phase may (the phone counts by itself).
        urgent = kind == "update" and phase != self._activity_phase
        self._activity_phase = phase
        started = kind == "end" and (state or {}).get("phase") == "started"
        last = self._activity_last
        if phase != "loading":  # what an app without that phase last saw (it gets this at the end, see below)
            self._activity_last = dict(state) if kind == "update" and state else None
        n = 0
        for dev in self.devices.all():
            if phase == "loading" and not dev.get("loadingPhase"):
                continue  # an app that does not know the loading step keeps its last state, as before
            if dev.get("platform") == "android":
                n += self._activity_android(dev, kind, state, host, alert, started, urgent)
                continue
            # The end always goes out (no stale activity left on screen); start / update only to a device in the
            # background with Live Activities on.
            if kind != "end" and self.delivery(dev) not in ("activity", "both"):
                continue
            tok, start_tok = dev.get("activityToken"), dev.get("activityStartToken")
            done = self._fallback(dev, state, host) if alert and not started else None
            if tok and started:
                # Game started. The old app (1.6.0) that does not report its state does not know this phase: end with
                # the last content. A background device first gets an alerting update (an end cannot alert), then the
                # end; a foreground app shows it itself.
                if "appState" not in dev:
                    self.sender.submit(apns.ActivityNote(dev, tok, "end", last or state, host))
                else:
                    end = apns.ActivityNote(dev, tok, "end", state, host)
                    if self.delivery(dev) in ("activity", "both"):
                        self.sender.submit(apns.ActivityNote(dev, tok, "update", state, host, alert=True,
                                                             done=self._fallback(dev, state, host)))
                        self.later(STARTED_END_DELAY, lambda end=end: self.sender.submit(end))
                    else:
                        self.sender.submit(end)
                self.devices.clear_activity_token(tok)
                n += 1
            elif tok:
                # An end that is not "game started" (queue left, declined, back in the lobby) is dismissed at once:
                # with the default 30 s the lock screen showed "In queue" and a running stopwatch after a cancel.
                self.sender.submit(apns.ActivityNote(dev, tok, kind, state, host, alert=alert, done=done,
                                                     urgent=urgent, dismiss_now=kind == "end"))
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

    def _activity_android(self, dev, kind, state, host, alert, started, urgent=False):
        """Android: the app's ongoing notification instead of the iOS Live Activity, to the device token (FCM).
        Updates go out every time (no push-to-start); the end only to a device that got an update in this cycle.
        Returns the number queued."""
        tok = dev["token"]
        wanted = self.delivery(dev) in ("activity", "both")
        if kind == "update" and wanted:
            done = self._fallback(dev, state, host) if alert else None
            # The first update a phone gets in this cycle is urgent too: it creates the notification.
            self.sender.submit(apns.ActivityNote(dev, tok, "update", state, host, alert=alert, done=done,
                                                 urgent=urgent or tok not in self._android_live))
            self._android_live.add(tok)
            return 1
        if kind == "end" and tok in self._android_live:
            if started and wanted:
                # Game started: first an alerting update ("Game started" sound), then the end (stays 1 min).
                self.sender.submit(apns.ActivityNote(dev, tok, "update", state, host, alert=True,
                                                     done=self._fallback(dev, state, host)))
            self.sender.submit(apns.ActivityNote(dev, tok, "end", state, host))
            return 1
        return 0
