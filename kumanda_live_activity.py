"""Kumanda — iPhone Live Activity (kilit ekranı / Dynamic Island) durumu (saf mantık, LCU'ya dokunmaz).

Otomatik mod döngüsü saniyede bir oyun akışını okur; bu modül o anlık görüntülerden etkinliğin içerik
durumunu üretir ve yalnızca görünür bir şey değiştiğinde yeni durum verir. Durum alanları iOS widget
eklentisindeki `KumandaActivityAttributes.ContentState` ile ve relay/main.ts'deki doğrulamayla aynıdır:

| phase        | ne zaman                                              | deadline                  |
|--------------|-------------------------------------------------------|---------------------------|
| `queue`      | aşama `Matchmaking` (since = sıraya giriş)            | yok                       |
| `found`      | `ReadyCheck`, benim yanıtım `None`                    | kabul süresinin sonu      |
| `accepted`   | `ReadyCheck`, kabul ettim                             | yok                       |
| (biter)      | `ReadyCheck`, reddettim                               |                           |
| `ban`/`pick` | şampiyon seçiminde sıra bende                         | seçim sayacının sonu      |
| `waiting`    | şampiyon seçimi, sıra başkasında                      | sayaç (varsa)             |
| `locked`     | şampiyonum kilitli, seçim sürüyor                     | sayaç (varsa)             |
| `finalizing` | son aşama (kostüm, rün düzenleme)                     | sayaç                     |
| `started`    | oyun başladı (yalnızca bitişte, uyarıyla)             | yok                       |

Oyun başlayınca (`GameStart`/`InProgress`/`Reconnect`) etkinlik `started` içeriğiyle biter; lobiye dönülünce
son içerikle biter (`end`). Gizli bilgi yok:
yalnızca oyuncunun kendi sırası, kendi şampiyonu ve istemcinin zaten gösterdiği sayaçlar.
"""

import time

import kumanda_push_events as push_events

PHASES = ("queue", "found", "accepted", "ban", "pick", "waiting", "locked", "finalizing", "started")
IN_GAME = ("GameStart", "InProgress", "Reconnect")
READY_CHECK_SECONDS = 12


def my_champion_id(session):
    session = session or {}
    me = session.get("localPlayerCellId")
    mine = next((p for p in session.get("myTeam") or [] if p.get("cellId") == me), {})
    return int(mine.get("championId") or 0)


def my_pick_locked(session):
    me = (session or {}).get("localPlayerCellId")
    for group in (session or {}).get("actions") or []:
        for a in group or []:
            if a.get("actorCellId") == me and a.get("type") == "pick" and a.get("completed"):
                return True
    return False


class ActivityTracker:
    """`update(...)` → `None` (değişiklik yok), `("update", state)` ya da `("end", state)`."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.state = None  # en son gönderilen durum
        self.queue_since = None

    def _deadline(self, session, now):
        secs = push_events.timer_seconds((session or {}).get("timer"), now)
        return int(now) + secs if secs > 0 else None

    def compute(self, phase, ready_check=None, session=None, search=None, queue="", champ_name=None,
                auto=False, now=None):
        """O anki durum ya da etkinlik olmaması gerekiyorsa None."""
        now = time.time() if now is None else now
        champ_name = champ_name or (lambda cid: "")
        if phase == "Matchmaking":
            in_queue = (search or {}).get("timeInQueue")
            if isinstance(in_queue, (int, float)) and in_queue >= 0:
                self.queue_since = int(now - in_queue)
            elif self.queue_since is None:
                self.queue_since = int(now)
            return {"phase": "queue", "since": self.queue_since, "queue": queue, "champion": "", "auto": auto}
        if phase in ("ReadyCheck", "ChampSelect") and self.queue_since is None:
            self.queue_since = int(now)  # sıra görülmeden başladıysa (özel oyun vb.) sabitle
        if phase == "ReadyCheck":
            rc = ready_check or {}
            since = self.queue_since
            if rc.get("playerResponse") == "Accepted":
                return {"phase": "accepted", "since": since, "queue": queue, "champion": "", "auto": auto}
            if rc.get("playerResponse") == "Declined":
                # Declined: the player left the queue; "Match found" with Accept must not stay on the Lock Screen.
                self.queue_since = None
                return None
            timer = rc.get("timer")
            left = READY_CHECK_SECONDS - (timer if isinstance(timer, (int, float)) else 0)
            return {"phase": "found", "since": since, "queue": queue, "champion": "", "auto": auto,
                    "deadline": int(now + max(0, left))}
        if phase == "ChampSelect" and session:
            since = self.queue_since
            cid = my_champion_id(session)
            champion = champ_name(cid) if cid else ""
            deadline = self._deadline(session, now)
            timer_phase = (session.get("timer") or {}).get("phase")
            turns = push_events.my_turn_actions(session)
            if turns:
                kind = "ban" if turns[0]["type"] == "ban" else "pick"
                st = {"phase": kind, "since": since, "queue": queue, "champion": champion if kind == "pick" else "",
                      "auto": auto}
            elif timer_phase == "FINALIZATION":
                st = {"phase": "finalizing", "since": since, "queue": queue, "champion": champion, "auto": auto}
            elif my_pick_locked(session):
                st = {"phase": "locked", "since": since, "queue": queue, "champion": champion, "auto": auto}
            else:
                st = {"phase": "waiting", "since": since, "queue": queue, "champion": "", "auto": auto}
            if deadline:
                st["deadline"] = deadline
            return st
        if phase in ("ChampSelect", "Matchmaking", "ReadyCheck"):
            return self.state  # oturum henüz okunamadı: durumu koru
        self.queue_since = None
        return None

    @staticmethod
    def _same(a, b):
        """Görünür fark yoksa aynı say (sayacın 2 sn'den az kayması güncelleme gerektirmez)."""
        if a is None or b is None:
            return a is b
        keys = ("phase", "queue", "champion", "auto", "since")
        if any(a.get(k) != b.get(k) for k in keys):
            return False
        da, db = a.get("deadline"), b.get("deadline")
        if (da is None) != (db is None):
            return False
        return da is None or abs(da - db) <= 2

    def update(self, phase, **kw):
        new = self.compute(phase, **kw)
        old = self.state
        if new is None:
            self.state = None
            if old and phase in IN_GAME:
                started = {k: v for k, v in old.items() if k != "deadline"}
                started["phase"] = "started"
                return ("end", started)
            return ("end", dict(old)) if old else None
        if self._same(old, new):
            return None
        self.state = new
        return ("update", dict(new))
