"""Kumanda - bildirim olaylarının tespiti (saf mantık, LCU'ya dokunmaz).

Otomatik mod döngüsü (server.autopilot_loop) saniyede bir oyun akışı aşamasını, maç kabul
durumunu ve şampiyon seçimi oturumunu okur; bu modül o anlık görüntülerden bildirim
olaylarını üretir. Android uygulamasındaki arka plan servisi aynı kuralları uygular
(sözleşme: docs/API.md → Bildirimler).

| olay          | ne zaman                                                            | tekrar anahtarı        |
|---------------|---------------------------------------------------------------------|------------------------|
| `ready_check` | aşama `ReadyCheck` oldu ve benim yanıtım `None`                      | aşamaya giriş zamanı   |
| `ban_turn`    | benim `ban` eylemim `isInProgress`, tamamlanmamış, PLANNING değil    | eylem kimliği          |
| `pick_turn`   | aynısı `pick` için                                                  | eylem kimliği          |
| `game_start`  | sıradan / maç kabulünden / seçimden oyuna (`GameStart`…) geçildi     | geçiş zamanı           |

Eylem kimlikleri her şampiyon seçiminde baştan başladığı için görülenler oturum (gameId)
değişince sıfırlanır. Otomatik mod olayı kendisi halledecekse yine bildirilir ama `auto=True`
olur (`*_AUTO` gövdesi).
"""

import time

import kumanda_autopilot as auto_settings

READY_CHECK = "ready_check"
BAN_TURN = "ban_turn"
PICK_TURN = "pick_turn"
GAME_START = "game_start"
EVENTS = (READY_CHECK, BAN_TURN, PICK_TURN, GAME_START)
# Kayıtta belirtilmezse kapalı olan olaylar: bunları bilmeyen eski uygulamada metin (yerelleştirme) yok.
OPT_IN_EVENTS = (GAME_START,)
PRE_GAME = ("Matchmaking", "ReadyCheck", "ChampSelect")
IN_GAME = ("GameStart", "InProgress", "Reconnect")
GAME_START_TTL = 60

READY_CHECK_TTL = 15  # sn: maç kabul ekranı ~12 sn açık kalır
MIN_TURN_TTL = 10


class PushEvent(dict):
    """{event, dedupe, auto, seconds, expiresIn}. dict olduğu için JSON'a/loglara kolay girer."""

    @property
    def event(self):
        return self["event"]


def timer_seconds(timer, now=None):
    """Şampiyon seçimi sayacında kalan saniye (server.time_left ile aynı hesap)."""
    timer = timer or {}
    if timer.get("isInfinite"):
        return 0
    left = timer.get("adjustedTimeLeftInPhase") or 0
    stamp = timer.get("internalNowInEpochMs")
    if stamp:
        left -= (time.time() if now is None else now) * 1000 - stamp
    return max(0, int(left / 1000))


def my_turn_actions(session):
    """Sıranın bende olduğu (devam eden, tamamlanmamış) ban/pick eylemleri. PLANNING'de boş."""
    if not session:
        return []
    if (session.get("timer") or {}).get("phase") == "PLANNING":
        return []  # gösterme (intent) aşaması: sıra değil
    me = session.get("localPlayerCellId")
    out = []
    for group in session.get("actions") or []:
        for a in group or []:
            if a.get("actorCellId") != me or a.get("completed") or not a.get("isInProgress"):
                continue
            if a.get("type") in ("ban", "pick") and a.get("id") is not None:
                out.append(a)
    return out


def my_position(session):
    """Seçimde bana atanan rol ("MIDDLE"…); rol atanmayan modlarda ""."""
    session = session or {}
    me = session.get("localPlayerCellId")
    mine = next((p for p in session.get("myTeam") or [] if p.get("cellId") == me), {})
    return str(mine.get("assignedPosition") or "").upper()


def autopilot_handles(event, settings, position=None):
    """Otomatik mod bu olayı kendisi halledecek mi (ayarlara ve atanan role göre)?"""
    settings = settings or {}
    if event == READY_CHECK:  # otomatik kabul, otomatik moddan bağımsız
        return bool(settings.get("autoAccept"))
    if not settings.get("enabled"):
        return False
    if "roles" in settings:
        picks, bans = auto_settings.lists_for(settings, position)
    else:  # eski tek listeli ayarlar
        picks, bans = settings.get("picks"), settings.get("bans")
    if event == BAN_TURN:
        return bool(bans)
    if event == PICK_TURN:
        return bool(picks)
    return False


class EventDetector:
    """Ardışık anlık görüntülerden yeni olayları çıkarır; aynı olayı iki kez vermez."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.phase = None
        self.ready_since = None  # ReadyCheck'e giriş zamanı (tekrar anahtarı)
        self.ready_sent = None
        self.session = None
        self.seen_actions = set()

    def update(self, phase, ready_check=None, session=None, autopilot=None, now=None):
        """Bir döngü adımı. `phase`: gameflow aşaması (istemci kapalıysa None), `ready_check`:
        /lol-matchmaking/v1/ready-check, `session`: /lol-champ-select/v1/session,
        `autopilot`: otomatik mod ayarları. Yeni olayların listesini döndürür."""
        now = time.time() if now is None else now
        events = []

        # --- Maç bulundu ---
        if phase == "ReadyCheck":
            if self.phase != "ReadyCheck" or self.ready_since is None:
                self.ready_since = int(now)
            rc = ready_check or {}
            if rc.get("playerResponse") == "None" and self.ready_sent != self.ready_since:
                self.ready_sent = self.ready_since
                events.append(PushEvent(event=READY_CHECK, dedupe=str(self.ready_since),
                                        auto=autopilot_handles(READY_CHECK, autopilot),
                                        seconds=None, expiresIn=READY_CHECK_TTL))
        else:
            self.ready_since = None

        # --- Yasaklama / seçim sırası ---
        if phase == "ChampSelect" and session:
            sid = session.get("gameId") or session.get("id")
            if sid != self.session:
                self.session, self.seen_actions = sid, set()
            for a in my_turn_actions(session):
                if a["id"] in self.seen_actions:
                    continue
                self.seen_actions.add(a["id"])
                kind = BAN_TURN if a["type"] == "ban" else PICK_TURN
                secs = timer_seconds(session.get("timer"), now)
                events.append(PushEvent(event=kind, dedupe=str(a["id"]),
                                        auto=autopilot_handles(kind, autopilot, my_position(session)),
                                        seconds=secs, expiresIn=max(MIN_TURN_TTL, secs)))
        elif phase != "ChampSelect":
            # Seçimden çıkıldı (ör. biri kaçtı): yeni seçim aynı gameId ile gelse de baştan say
            self.session, self.seen_actions = None, set()

        # --- Oyun başladı (yalnızca maç öncesinden geçişte; yeniden bağlanma ya da açılışta oyunda olmak sayılmaz) ---
        if phase in IN_GAME and self.phase in PRE_GAME:
            events.append(PushEvent(event=GAME_START, dedupe=str(int(now)), auto=False, seconds=None,
                                    expiresIn=GAME_START_TTL))

        self.phase = phase
        return events
