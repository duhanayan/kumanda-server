"""League Remote - iPhone Live Activity (lock screen / Dynamic Island) state (pure logic, does not touch the LCU).

The autopilot loop reads the gameflow once a second; this module turns those snapshots into the activity's
content state and only returns a new state when something visible changes. The state fields match
`KumandaActivityAttributes.ContentState` in the iOS widget extension and the validation in relay/main.ts:

| phase        | when                                                  | deadline                  |
|--------------|-------------------------------------------------------|---------------------------|
| `queue`      | phase `Matchmaking` (since = queue entry)             | none                      |
| `found`      | `ReadyCheck`, my response `None`                      | end of the accept timer   |
| `accepted`   | `ReadyCheck`, I accepted                              | none                      |
| (ends)       | `ReadyCheck`, I declined                              |                           |
| `ban`/`pick` | my turn in champ select                               | end of the pick timer     |
| `waiting`    | champ select, someone else's turn                     | timer (if any)            |
| `locked`     | my champion is locked, select still running           | timer (if any)            |
| `finalizing` | final phase (skins, rune edits)                       | timer                     |
| `loading`    | loading screen, after an activity was running         | none                      |
| `started`    | game started (only at the end, with an alert)         | none                      |

The server reports `GameLoading` over the loading screen: the activity then shows `loading` (only phones whose app
says it knows that phase get it, see `PushService.activity`; for the others the last state stays). When the match
really starts (client phase `GameStart`/`InProgress`/`Reconnect`) the activity ends with `started` content; back in
the lobby it ends with the last content (`end`). No hidden info:
only the player's own turn, own champion and the timers the client already shows.
"""

import time

import kumanda_push_events as push_events

PHASES = ("queue", "found", "accepted", "ban", "pick", "waiting", "locked", "finalizing", "loading", "started")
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
    """`update(...)` → `None` (no change), `("update", state)` or `("end", state)`."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.state = None  # last state sent
        self.queue_since = None

    def _deadline(self, session, now):
        secs = push_events.timer_seconds((session or {}).get("timer"), now)
        return int(now) + secs if secs > 0 else None

    def compute(self, phase, ready_check=None, session=None, search=None, queue="", champ_name=None,
                auto=False, now=None):
        """The current state, or None if there should be no activity."""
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
            self.queue_since = int(now)  # started without a queue being seen (custom game etc.): pin it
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
        if phase == push_events.LOADING:
            # Loading screen: its own step, but only as the next step of a running activity (a desktop started while
            # the game loads shows nothing). Champion and queue stay as they were.
            old = self.state
            if not old:
                return None
            return {"phase": "loading", "since": old.get("since"), "queue": old.get("queue", ""),
                    "champion": old.get("champion", ""), "auto": auto}
        if phase in ("ChampSelect", "Matchmaking", "ReadyCheck"):
            return self.state  # session not readable yet: keep the state
        self.queue_since = None
        return None

    @staticmethod
    def _same(a, b):
        """Treat as equal if nothing visible differs (a timer drift under 2 s needs no update)."""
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
